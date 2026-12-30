import os
import bisect
import logging
from typing import List, Dict, Any, Optional

import cv2
import numpy as np

logger = logging.getLogger(__name__)

MODELS_DIR = os.path.join(os.path.dirname(__file__), "models")
YUNET_MODEL = os.path.join(MODELS_DIR, "face_detection_yunet_2023mar.onnx")
LANDMARKER_MODEL = os.path.join(MODELS_DIR, "face_landmarker.task")

# Bump when the analysis logic changes (invalidates cached tracking results)
TRACKER_VERSION = 3


class FaceTracker:
    """
    Lightweight active-speaker tracking for Apple Silicon (CPU only, no GPU/cloud).

    Per clip (never the whole video):
      1. hard cuts are found on every decoded frame (each shot is analysed on its own),
      2. faces are detected ~8x/s with YuNet and linked into tracks by position (temporal continuity),
      3. each face gets lip landmarks (MediaPipe FaceLandmarker); mouth *movement* is measured, not face size,
      4. mouth movement only counts while speech is present (audio energy + transcript word timing),
      5. the speaker is switched with hysteresis: a new speaker must dominate for a minimum time.
    """

    SAMPLE_FPS = 8.0
    DETECT_WIDTH = 640
    CUT_THRESHOLD = 24.0          # mean abs luma difference (0-255) between consecutive frames
    MIN_FACE_HEIGHT_RATIO = 0.04  # ignore faces smaller than 4% of the frame height

    ACTIVITY_WINDOW = 0.75        # seconds of mouth movement averaged into a speaking score
    MIN_ACTIVITY = 0.004          # below this a mouth is considered still
    DOMINANCE_RATIO = 1.35        # speaker must out-move the runner-up by this factor
    MIN_HOLD_SECONDS = 1.0        # a challenger must win this long before the crop switches
    MIN_SWITCH_INTERVAL = 1.6     # never switch more often than this

    def __init__(self):
        self._detector = None
        self._landmarker = None

    # ------------------------------------------------------------------ models

    def _ensure_models(self, frame_width: int, frame_height: int):
        for path in (YUNET_MODEL, LANDMARKER_MODEL):
            if not os.path.exists(path):
                raise FileNotFoundError(
                    f"Face model missing: {path}. Run scripts/setup.sh to download the face models."
                )
        det_h = int(round(self.DETECT_WIDTH * frame_height / frame_width))
        if self._detector is None:
            self._detector = cv2.FaceDetectorYN.create(YUNET_MODEL, "", (self.DETECT_WIDTH, det_h), 0.6, 0.3, 50)
        else:
            self._detector.setInputSize((self.DETECT_WIDTH, det_h))
        if self._landmarker is None:
            from mediapipe.tasks import python as mp_python
            from mediapipe.tasks.python import vision
            self._landmarker = vision.FaceLandmarker.create_from_options(
                vision.FaceLandmarkerOptions(
                    base_options=mp_python.BaseOptions(model_asset_path=LANDMARKER_MODEL),
                    num_faces=1,
                    min_face_detection_confidence=0.3,
                )
            )
        return det_h

    def _mouth_openness(self, frame: np.ndarray, box: List[float]) -> Optional[float]:
        """Inner-lip gap relative to face height (None when landmarks cannot be found)."""
        import mediapipe as mp
        h, w = frame.shape[:2]
        x, y, bw, bh = box
        pad = 0.35
        x0, y0 = int(max(0, x - bw * pad)), int(max(0, y - bh * pad))
        x1, y1 = int(min(w, x + bw * (1 + pad))), int(min(h, y + bh * (1 + pad)))
        if x1 - x0 < 24 or y1 - y0 < 24:
            return None
        crop = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2RGB)
        result = self._landmarker.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(crop)))
        if not result.face_landmarks:
            return None
        pts = result.face_landmarks[0]
        face_height = abs(pts[10].y - pts[152].y)
        if face_height < 1e-6:
            return None
        return float(abs(pts[13].y - pts[14].y) / face_height)

    # ------------------------------------------------------------------ analysis

    def track_clip_segment(
        self,
        video_path: str,
        start_time: float,
        end_time: float,
        buffer_seconds: float = 0.5,
        speech_mask: Optional[np.ndarray] = None,
        mask_hop: float = 0.01,
        words: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Analyse [start_time - buffer, end_time + buffer] and return who is speaking when:
          {video_width, video_height, fps, cuts[], focus[{t,x,y,track,shot}], speaker_segments[], tracks{}, stats{}}
        `focus` is the active speaker's face centre per sample (source pixels).
        """
        if not os.path.exists(video_path):
            raise FileNotFoundError(f"Video file not found: {video_path}")
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            raise RuntimeError(f"Could not open video file: {video_path}")

        try:
            fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            duration = total_frames / fps if fps > 0 else 0.0
            det_h = self._ensure_models(width, height)
            scale = width / self.DETECT_WIDTH

            proc_start = max(0.0, start_time - buffer_seconds)
            proc_end = end_time + buffer_seconds
            if duration > 0:
                proc_end = min(duration, proc_end)
            start_frame = int(proc_start * fps)
            end_frame = int(proc_end * fps)
            step = max(1, int(round(fps / self.SAMPLE_FPS)))
            sample_dt = step / fps

            cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)

            samples: List[Dict[str, Any]] = []
            cuts: List[float] = []
            shot = 0
            prev_tiny = None
            tracks: Dict[int, Dict[str, Any]] = {}
            live: List[int] = []  # track ids alive in the current shot
            next_track = 0

            frame_idx = start_frame
            while frame_idx <= end_frame:
                ok, frame = cap.read()
                if not ok:
                    break
                t = frame_idx / fps

                # 1) Hard-cut detection on every frame (cheap 64x36 luma difference)
                tiny = cv2.cvtColor(cv2.resize(frame, (64, 36), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
                if prev_tiny is not None and float(cv2.absdiff(tiny, prev_tiny).mean()) > self.CUT_THRESHOLD:
                    cuts.append(round(t, 3))
                    shot += 1
                    live = []
                prev_tiny = tiny

                # 2) Face detection + lip landmarks on sampled frames
                if (frame_idx - start_frame) % step == 0:
                    small = cv2.resize(frame, (self.DETECT_WIDTH, det_h), interpolation=cv2.INTER_AREA)
                    _, detections = self._detector.detect(small)
                    faces = []
                    for det in (detections if detections is not None else []):
                        x, y, bw, bh = [float(v) * scale for v in det[:4]]
                        if bh < self.MIN_FACE_HEIGHT_RATIO * height:
                            continue
                        faces.append({"box": [x, y, bw, bh], "cx": x + bw / 2.0, "cy": y + bh / 2.0, "w": bw, "h": bh})

                    # Link detections to existing tracks of this shot by position
                    assigned = set()
                    for face in sorted(faces, key=lambda f: -f["h"]):
                        best, best_dist = None, None
                        for tid in live:
                            if tid in assigned:
                                continue
                            tr = tracks[tid]
                            if t - tr["last_t"] > 1.5:
                                continue
                            dist = ((face["cx"] - tr["cx"]) ** 2 + (face["cy"] - tr["cy"]) ** 2) ** 0.5
                            if dist < 0.9 * max(face["w"], tr["w"]) and (best_dist is None or dist < best_dist):
                                best, best_dist = tid, dist
                        if best is None:
                            best = next_track
                            next_track += 1
                            tracks[best] = {"shot": shot, "first_t": t, "points": []}
                            live.append(best)
                        assigned.add(best)
                        tr = tracks[best]
                        tr.update({"cx": face["cx"], "cy": face["cy"], "w": face["w"], "h": face["h"], "last_t": t})
                        mouth = self._mouth_openness(frame, face["box"])
                        tr["points"].append({"t": t, "cx": face["cx"], "cy": face["cy"], "h": face["h"], "mouth": mouth})
                        face["track"] = best

                    samples.append({"t": t, "shot": shot, "tracks": [f["track"] for f in faces]})

                frame_idx += 1
        finally:
            cap.release()

        return self._decide_speakers(
            samples, tracks, cuts, sample_dt, width, height, fps, speech_mask, mask_hop, words
        )

    # ------------------------------------------------------------------ speaker decision

    def _decide_speakers(self, samples, tracks, cuts, sample_dt, width, height, fps, speech_mask, mask_hop, words):
        word_starts = [float(w["start"]) for w in (words or [])]
        word_ends = [float(w["end"]) for w in (words or [])]

        def speech_active(t: float) -> bool:
            """Speech is present when the audio is voiced and (if we have a transcript) a word is being said."""
            audio_ok = True
            if speech_mask is not None and len(speech_mask):
                a = max(0, int((t - sample_dt / 2) / mask_hop))
                b = min(len(speech_mask), int((t + sample_dt / 2) / mask_hop) + 1)
                audio_ok = b > a and float(speech_mask[a:b].mean()) > 0.4
            word_ok = True
            if word_starts:
                i = bisect.bisect_right(word_starts, t + 0.2) - 1
                word_ok = i >= 0 and word_ends[i] >= t - 0.2
            return audio_ok and word_ok

        # Mouth-movement score per track: mean |d(openness)| over a short window, only during speech
        window = max(2, int(round(self.ACTIVITY_WINDOW / sample_dt)))
        activity: Dict[int, Dict[float, float]] = {}
        position: Dict[int, Dict[float, Dict[str, float]]] = {}
        for tid, tr in tracks.items():
            pts = tr["points"]
            deltas = []
            for i, p in enumerate(pts):
                prev = pts[i - 1] if i > 0 else None
                if (
                    prev is None or p["mouth"] is None or prev["mouth"] is None
                    or p["t"] - prev["t"] > 2.5 * sample_dt or not speech_active(p["t"])
                ):
                    deltas.append(0.0)
                else:
                    deltas.append(abs(p["mouth"] - prev["mouth"]))
            scores = {}
            for i, p in enumerate(pts):
                lo = max(0, i - window // 2)
                hi = min(len(pts), i + window // 2 + 1)
                scores[p["t"]] = float(np.mean(deltas[lo:hi]))
            activity[tid] = scores
            position[tid] = {p["t"]: p for p in pts}
            tr["mean_activity"] = float(np.mean(list(scores.values()))) if scores else 0.0
            tr["landmark_rate"] = (
                sum(1 for p in pts if p["mouth"] is not None) / len(pts) if pts else 0.0
            )

        hold_samples = max(1, int(round(self.MIN_HOLD_SECONDS / sample_dt)))
        focus: List[Dict[str, Any]] = []
        segments: List[Dict[str, Any]] = []
        switches = 0
        multi_face_samples = 0

        shots: Dict[int, List[Dict[str, Any]]] = {}
        for s in samples:
            shots.setdefault(s["shot"], []).append(s)

        last_focus_x = width / 2.0
        for shot_id in sorted(shots):
            shot_samples = shots[shot_id]
            shot_tracks = sorted({tid for s in shot_samples for tid in s["tracks"]})
            # Ignore blips: a track must be visible in at least 20% of the shot (or 4 samples)
            min_visible = max(2, min(4, len(shot_samples)), int(0.2 * len(shot_samples)))
            stable = [tid for tid in shot_tracks if len(tracks[tid]["points"]) >= min_visible] or shot_tracks

            def winner_at(t: float) -> Optional[int]:
                scored = sorted(((activity[tid].get(t, 0.0), tid) for tid in stable), reverse=True)
                if not scored or scored[0][0] < self.MIN_ACTIVITY:
                    return None
                if len(scored) > 1 and scored[0][0] < self.DOMINANCE_RATIO * scored[1][0]:
                    return None
                return scored[0][1]

            winners = [winner_at(s["t"]) for s in shot_samples]

            # Initial speaker of the shot: whoever moves their mouth most in its first seconds
            current: Optional[int] = None
            if stable:
                head = [w for w in winners[: max(hold_samples * 2, 1)] if w is not None]
                if head:
                    current = max(set(head), key=head.count)
                elif any(tracks[tid]["mean_activity"] > 0 for tid in stable):
                    current = max(stable, key=lambda tid: tracks[tid]["mean_activity"])
                else:
                    # Nobody visibly speaks: stay with the face closest to where we were looking
                    current = min(stable, key=lambda tid: abs(tracks[tid]["points"][0]["cx"] - last_focus_x))

            # Hysteresis: a challenger must be the winner for MIN_HOLD_SECONDS in a row, and switches
            # are rate-limited. The switch is back-dated to when the challenger started talking.
            assigned: List[Optional[int]] = [current] * len(shot_samples)
            last_switch_index = 0
            run_track, run_start = None, 0
            for i, w in enumerate(winners):
                if w is not None and w != current:
                    if w != run_track:
                        run_track, run_start = w, i
                    if (
                        i - run_start + 1 >= hold_samples
                        and (run_start - last_switch_index) * sample_dt >= self.MIN_SWITCH_INTERVAL
                    ):
                        current = w
                        for j in range(run_start, i + 1):
                            assigned[j] = current
                        last_switch_index = run_start
                        switches += 1
                        run_track = None
                elif w == current:
                    run_track = None
                assigned[i] = current

            last_pos: Dict[int, Dict[str, float]] = {}
            for s, tid in zip(shot_samples, assigned):
                if len([x for x in s["tracks"] if x in stable]) > 1:
                    multi_face_samples += 1
                point = None
                if tid is not None:
                    p = position[tid].get(s["t"])
                    if p is not None:
                        last_pos[tid] = p
                    p = last_pos.get(tid)
                    if p is None:  # speaker not seen yet in this shot: use its first known position
                        p = tracks[tid]["points"][0]
                    point = {"t": round(s["t"], 3), "x": round(p["cx"], 1), "y": round(p["cy"], 1),
                             "face_h": round(p["h"], 1), "track": tid, "shot": shot_id}
                    last_focus_x = p["cx"]
                else:
                    point = {"t": round(s["t"], 3), "x": None, "y": None, "face_h": None, "track": None, "shot": shot_id}
                focus.append(point)
                if segments and segments[-1]["track"] == tid and segments[-1]["shot"] == shot_id:
                    segments[-1]["end"] = round(s["t"] + sample_dt, 3)
                else:
                    segments.append({"start": round(s["t"], 3), "end": round(s["t"] + sample_dt, 3),
                                     "track": tid, "shot": shot_id})

        track_summary = {
            str(tid): {
                "shot": tr["shot"],
                "samples": len(tr["points"]),
                "mean_x": round(float(np.mean([p["cx"] for p in tr["points"]])), 1),
                "mean_activity": round(tr.get("mean_activity", 0.0), 5),
                "landmark_rate": round(tr.get("landmark_rate", 0.0), 2),
            }
            for tid, tr in tracks.items() if tr["points"]
        }
        stats = {
            "samples": len(samples),
            "shots": len(shots),
            "cuts": len(cuts),
            "tracks": len(track_summary),
            "multi_face_samples": multi_face_samples,
            "speaker_switches_within_shot": switches,
            "samples_without_face": sum(1 for f in focus if f["track"] is None),
        }
        # Per-sample speaking scores (kept small: used for diagnostics/tests, not by the cropper)
        debug_scores = [
            {"t": round(s["t"], 3), "shot": s["shot"],
             "scores": {str(tid): round(activity[tid].get(s["t"], 0.0), 4) for tid in s["tracks"]}}
            for s in samples
        ]
        return {
            "version": TRACKER_VERSION,
            "debug_scores": debug_scores,
            "video_width": width,
            "video_height": height,
            "fps": fps,
            "sample_dt": round(sample_dt, 4),
            "cuts": cuts,
            "focus": focus,
            "speaker_segments": segments,
            "tracks": track_summary,
            "stats": stats,
        }
