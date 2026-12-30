import logging
from typing import List, Dict, Any, Optional, Tuple

logger = logging.getLogger(__name__)


class SmartCropper:
    """
    Turns the active-speaker analysis into a smooth virtual-camera path and into crop rectangles
    for 9:16, 1:1 or 16:9.

    Keyframes store the *focus point* (where the camera looks, in source pixels) over time:
      {time, focus_x, focus_y, x, y, width, height, aspect, speaker, cut, manual_override}
    The crop rectangle for any aspect ratio is derived from the focus point with `rect_for_focus`,
    and positions between keyframes are linearly interpolated. The browser preview implements the
    exact same two rules, which is what keeps preview and export identical.
    """

    ASPECT_RATIOS = {
        "9:16": (9, 16),
        "1:1": (1, 1),
        "16:9": (16, 9)
    }

    OUTPUT_RESOLUTIONS = {
        "9:16": (1080, 1920),
        "1:1": (1080, 1080),
        "16:9": (1920, 1080)
    }

    # Where the speaker's face centre sits inside the crop, from the top (leaves headroom above the head)
    HEADROOM = 0.42
    # Camera behaviour (fractions of the 9:16 crop width)
    DEAD_ZONE = 0.15         # the speaker may move this far before the camera follows
    FOLLOW_ALPHA = 0.22      # easing per tracking sample while following
    PAN_SECONDS = 0.5        # pan duration when the speaker changes inside one shot
    SIMPLIFY_PIXELS = 3.0    # keyframe simplification tolerance

    def __init__(self, target_aspect: str = "9:16"):
        self.target_aspect = target_aspect if target_aspect in self.ASPECT_RATIOS else "9:16"

    # ------------------------------------------------------------------ geometry (mirrored in the preview)

    @classmethod
    def crop_size(cls, video_width: int, video_height: int, aspect: str) -> Tuple[int, int]:
        ar_w, ar_h = cls.ASPECT_RATIOS.get(aspect, (9, 16))
        if (video_width / video_height) > (ar_w / ar_h):
            crop_h = video_height
            crop_w = int(round(crop_h * (ar_w / ar_h)))
        else:
            crop_w = video_width
            crop_h = int(round(crop_w * (ar_h / ar_w)))
        return min(crop_w, video_width), min(crop_h, video_height)

    @classmethod
    def rect_for_focus(
        cls, focus_x: float, focus_y: float, video_width: int, video_height: int, aspect: str
    ) -> Dict[str, int]:
        """Crop rectangle that frames the focus point: centred horizontally, with headroom vertically."""
        crop_w, crop_h = cls.crop_size(video_width, video_height, aspect)
        x = int(round(max(0.0, min(focus_x - crop_w / 2.0, video_width - crop_w))))
        y = int(round(max(0.0, min(focus_y - cls.HEADROOM * crop_h, video_height - crop_h))))
        return {"x": x, "y": y, "width": crop_w, "height": crop_h}

    @classmethod
    def keyframe_focus(cls, keyframe: Dict[str, Any]) -> Tuple[float, float]:
        """Focus point of a keyframe (older keyframes only stored the 9:16 rectangle)."""
        if keyframe.get("focus_x") is not None and keyframe.get("focus_y") is not None:
            return float(keyframe["focus_x"]), float(keyframe["focus_y"])
        return (
            float(keyframe["x"]) + float(keyframe["width"]) / 2.0,
            float(keyframe["y"]) + cls.HEADROOM * float(keyframe["height"]),
        )

    @classmethod
    def focus_at(cls, keyframes: List[Dict[str, Any]], time: float) -> Tuple[float, float]:
        """Linear interpolation of the focus point at `time` (clamped to the first/last keyframe)."""
        if time <= float(keyframes[0]["time"]):
            return cls.keyframe_focus(keyframes[0])
        if time >= float(keyframes[-1]["time"]):
            return cls.keyframe_focus(keyframes[-1])
        lo, hi = 0, len(keyframes) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if float(keyframes[mid]["time"]) <= time:
                lo = mid
            else:
                hi = mid
        t0, t1 = float(keyframes[lo]["time"]), float(keyframes[hi]["time"])
        x0, y0 = cls.keyframe_focus(keyframes[lo])
        x1, y1 = cls.keyframe_focus(keyframes[hi])
        # A cut keyframe is a step: hold the previous framing until the exact cut time
        if keyframes[hi].get("cut") or t1 <= t0:
            return x0, y0
        a = (time - t0) / (t1 - t0)
        return x0 + (x1 - x0) * a, y0 + (y1 - y0) * a

    @classmethod
    def crop_path(
        cls,
        keyframes: List[Dict[str, Any]],
        video_width: int,
        video_height: int,
        aspect: str,
        clip_start: float,
        clip_end: float,
        rate: float = 60.0,
    ) -> List[Dict[str, Any]]:
        """
        Crop rectangle over time for the exporter: [{"t" (seconds from clip start), x, y, width, height}].
        Sampled on a fine grid plus the exact time of every cut, so the framing switches on the
        same source frame as the picture. Consecutive identical positions are dropped.
        """
        duration = max(0.0, clip_end - clip_start)
        times = {round(i / rate, 4) for i in range(int(duration * rate) + 1)}
        for k in keyframes:
            if k.get("cut") and clip_start < float(k["time"]) < clip_end:
                times.add(round(float(k["time"]) - clip_start, 4))
        path: List[Dict[str, Any]] = []
        for t in sorted(times):
            # +0.5ms so a sample placed on a cut reads the framing after the cut
            fx, fy = cls.focus_at(keyframes, clip_start + t + 0.0005)
            rect = cls.rect_for_focus(fx, fy, video_width, video_height, aspect)
            if path and path[-1]["x"] == rect["x"] and path[-1]["y"] == rect["y"]:
                continue
            path.append({"t": t, **rect})
        return path

    def _keyframe(self, time, fx, fy, video_width, video_height, speaker=None, cut=False, manual=False):
        rect = self.rect_for_focus(fx, fy, video_width, video_height, "9:16")
        return {
            "time": round(float(time), 3),
            "focus_x": round(float(fx), 1),
            "focus_y": round(float(fy), 1),
            "x": rect["x"], "y": rect["y"], "width": rect["width"], "height": rect["height"],
            "aspect": "9:16",
            "speaker": speaker,
            "cut": bool(cut),
            "manual_override": bool(manual),
        }

    def center_keyframes(self, video_width: int, video_height: int, clip_start: float = 0.0) -> List[Dict[str, Any]]:
        """Static centred framing (used when no face could be tracked)."""
        _, crop_h = self.crop_size(video_width, video_height, "9:16")
        focus_y = (video_height - crop_h) / 2.0 + self.HEADROOM * crop_h
        return [self._keyframe(clip_start, video_width / 2.0, focus_y, video_width, video_height)]

    def manual_keyframes(
        self, focus_x: float, focus_y: float, video_width: int, video_height: int, clip_start: float
    ) -> List[Dict[str, Any]]:
        """A user-chosen framing: one locked position for the whole clip that the AI never moves."""
        return [self._keyframe(clip_start, focus_x, focus_y, video_width, video_height, manual=True)]

    # ------------------------------------------------------------------ camera path from tracking

    def build_keyframes(self, analysis: Dict[str, Any], clip_start: float, clip_end: float) -> List[Dict[str, Any]]:
        """
        Smooth camera path that follows the active speaker:
        - hard cuts in the source are followed instantly (the framing jumps with the picture),
        - inside a shot the camera rests until the speaker leaves a dead zone, then eases after them,
        - when the speaker changes inside a shot the camera pans over PAN_SECONDS.
        """
        width, height = int(analysis["video_width"]), int(analysis["video_height"])
        fps = float(analysis.get("fps") or 30.0)
        crop_w, crop_h = self.crop_size(width, height, "9:16")
        samples = [dict(s) for s in analysis.get("focus", [])]
        if not any(s.get("x") is not None for s in samples):
            return self.center_keyframes(width, height, clip_start)

        # Fill samples without a face: hold the last known position (or the next one at the very start)
        last = None
        for s in samples:
            if s.get("x") is None:
                if last is not None:
                    s["x"], s["y"] = last["x"], last["y"]
            else:
                last = s
        nxt = None
        for s in reversed(samples):
            if s.get("x") is None:
                if nxt is not None:
                    s["x"], s["y"] = nxt["x"], nxt["y"]
            else:
                nxt = s

        # Segments: same shot and same speaker
        segments: List[List[Dict[str, Any]]] = []
        for s in samples:
            if segments and segments[-1][-1]["shot"] == s["shot"] and segments[-1][-1].get("track") == s.get("track"):
                segments[-1].append(s)
            else:
                segments.append([s])

        def median(values: List[float]) -> float:
            ordered = sorted(values)
            return ordered[len(ordered) // 2]

        dead_x, dead_y = self.DEAD_ZONE * crop_w, self.DEAD_ZONE * crop_h
        sample_dt = float(analysis.get("sample_dt") or 0.125)
        settle = max(1, int(round(1.0 / sample_dt)))
        cuts = sorted(float(c) for c in analysis.get("cuts", []))

        nodes: List[Dict[str, Any]] = []  # {t, x, y, speaker, cut}
        prev_end: Optional[Tuple[float, float]] = None
        prev_shot = None
        for seg in segments:
            cam_x = median([s["x"] for s in seg[:settle]])
            cam_y = median([s["y"] for s in seg[:settle]])
            moving_x = moving_y = False
            path = []
            for s in seg:
                if abs(s["x"] - cam_x) > dead_x:
                    moving_x = True
                if moving_x:
                    cam_x += (s["x"] - cam_x) * self.FOLLOW_ALPHA
                    if abs(s["x"] - cam_x) < 0.3 * dead_x:
                        moving_x = False
                if abs(s["y"] - cam_y) > dead_y:
                    moving_y = True
                if moving_y:
                    cam_y += (s["y"] - cam_y) * self.FOLLOW_ALPHA
                    if abs(s["y"] - cam_y) < 0.3 * dead_y:
                        moving_y = False
                path.append((cam_x, cam_y))

            is_cut = prev_shot is not None and seg[0]["shot"] != prev_shot
            seg_start = float(seg[0]["t"])
            if is_cut:
                # Use the exact cut frame so the framing changes on the same frame as the picture
                near = [c for c in cuts if seg_start - 1.5 * sample_dt <= c <= seg_start + 0.001]
                cut_time = near[-1] if near else seg_start
                if prev_end is not None:
                    nodes.append({"t": cut_time - 1.0 / fps, "x": prev_end[0], "y": prev_end[1],
                                  "speaker": nodes[-1]["speaker"] if nodes else None, "cut": False})
                nodes.append({"t": cut_time, "x": path[0][0], "y": path[0][1],
                              "speaker": seg[0].get("track"), "cut": True})

            for s, (px, py) in zip(seg, path):
                t = float(s["t"])
                if is_cut and t <= nodes[-1]["t"]:
                    continue
                x, y = px, py
                if not is_cut and prev_end is not None and t - seg_start < self.PAN_SECONDS:
                    # Speaker changed inside the shot: smoothstep pan from the previous framing
                    a = (t - seg_start) / self.PAN_SECONDS
                    a = a * a * (3.0 - 2.0 * a)
                    x = prev_end[0] + (px - prev_end[0]) * a
                    y = prev_end[1] + (py - prev_end[1]) * a
                nodes.append({"t": t, "x": x, "y": y, "speaker": s.get("track"), "cut": False})

            prev_end = path[-1]
            prev_shot = seg[0]["shot"]

        nodes.sort(key=lambda n: n["t"])
        simplified = self._simplify(nodes)

        # Trim to the clip range with exact boundary keyframes
        raw = [self._keyframe(n["t"], n["x"], n["y"], width, height, n["speaker"], n["cut"]) for n in simplified]
        start_focus = self.focus_at(raw, clip_start)
        end_focus = self.focus_at(raw, clip_end)
        inside = [k for k in raw if clip_start < k["time"] < clip_end]
        first_speaker = next((k["speaker"] for k in raw if k["time"] >= clip_start), raw[-1]["speaker"])
        keyframes = [self._keyframe(clip_start, start_focus[0], start_focus[1], width, height, first_speaker)]
        keyframes += inside
        keyframes.append(self._keyframe(clip_end, end_focus[0], end_focus[1], width, height,
                                        inside[-1]["speaker"] if inside else first_speaker))
        return keyframes

    def _simplify(self, nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Drop keyframes that linear interpolation already reproduces (never across a cut)."""
        if len(nodes) <= 2:
            return nodes
        keep = [False] * len(nodes)
        keep[0] = keep[-1] = True
        for i, n in enumerate(nodes):
            if n["cut"]:
                keep[i] = True
                if i > 0:
                    keep[i - 1] = True

        def reduce(lo: int, hi: int):
            if hi - lo < 2:
                return
            t0, t1 = nodes[lo]["t"], nodes[hi]["t"]
            worst, worst_i = 0.0, None
            for i in range(lo + 1, hi):
                a = 0.0 if t1 <= t0 else (nodes[i]["t"] - t0) / (t1 - t0)
                dev = max(
                    abs(nodes[i]["x"] - (nodes[lo]["x"] + (nodes[hi]["x"] - nodes[lo]["x"]) * a)),
                    abs(nodes[i]["y"] - (nodes[lo]["y"] + (nodes[hi]["y"] - nodes[lo]["y"]) * a)),
                )
                if dev > worst:
                    worst, worst_i = dev, i
            if worst_i is not None and worst > self.SIMPLIFY_PIXELS:
                keep[worst_i] = True
                reduce(lo, worst_i)
                reduce(worst_i, hi)

        anchors = [i for i, k in enumerate(keep) if k]
        for lo, hi in zip(anchors, anchors[1:]):
            reduce(lo, hi)
        return [n for n, k in zip(nodes, keep) if k]
