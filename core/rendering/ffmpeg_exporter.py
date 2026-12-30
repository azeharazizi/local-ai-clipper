import os
import tempfile
import subprocess
import logging
from typing import Dict, Any, List, Optional

logger = logging.getLogger(__name__)

# Registry for active ffmpeg export subprocesses
import threading
_ffmpeg_registry_lock = globals().setdefault('_ffmpeg_registry_lock', threading.Lock())
_ffmpeg_processes = globals().setdefault('_ffmpeg_processes', {})

def register_ffmpeg_process(project_id: str, proc: subprocess.Popen):
    with _ffmpeg_registry_lock:
        _ffmpeg_processes[project_id] = proc

def unregister_ffmpeg_process(project_id: str):
    with _ffmpeg_registry_lock:
        _ffmpeg_processes.pop(project_id, None)

def terminate_ffmpeg_for_project(project_id: str):
    with _ffmpeg_registry_lock:
        proc = _ffmpeg_processes.get(project_id)
        if proc and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=5)
                logger.info(f"Terminated ffmpeg subprocess for project {project_id}")
            except Exception as e:
                logger.warning(f"Failed to terminate ffmpeg subprocess for {project_id}: {e}")
            finally:
                _ffmpeg_processes.pop(project_id, None)

class FFmpegExporter:
    """
    Apple Silicon M1 hardware-accelerated video exporter.
    Uses h264_videotoolbox to maximize performance on fanless Mac.
    """

    def __init__(self, use_videotoolbox: bool = True):
        self.use_videotoolbox = use_videotoolbox

    def export_short(
        self,
        project_id: str,
        source_video: str,
        start_time: float,
        end_time: float,
        crop_rect: Dict[str, int],
        output_path: str,
        subtitle_overlay_path: Optional[str] = None,
        ass_subtitle_path: Optional[str] = None,
        target_resolution: tuple = (1080, 1920),
        fps: int = 30,
        caption_overlays: Optional[List[Dict[str, Any]]] = None,
        crop_path: Optional[List[Dict[str, Any]]] = None,
        hook_overlay: Optional[Dict[str, Any]] = None,
        cta_overlay: Optional[Dict[str, Any]] = None,
        music_track: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Export cropped, subbed vertical video clip.
        crop_rect: {"x": int, "y": int, "width": int, "height": int}
        caption_overlays: [{"path", "x", "y", "start", "end"}] timed PNG overlays,
        with start/end in seconds relative to the clip start.
        crop_path: [{"t", "x", "y", "width", "height"}] animated crop (t = seconds from clip start).
        When given it replaces crop_rect: the crop window follows the active speaker.
        hook_overlay: {"path", "x", "y", "slide_px", "in", "out", "out_start", "duration"} opening
        hook banner: slides + fades in at the clip start and out again before `duration`.
        music_track: {"path", "gain"} background music already cut, faded and ducked for this clip
        (a WAV starting at the clip start); mixed under the untouched original audio at `gain`.
        cta_overlay: {"path", "x", "y", "start", "fade"} lower-third call to action: fades in at
        `start` (seconds from the clip start) and stays until the end.
        """
        if not os.path.exists(source_video):
            raise FileNotFoundError(f"Source video not found: {source_video}")

        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        target_w, target_h = target_resolution
        duration = end_time - start_time

        cw = crop_rect.get("width", target_w)
        ch = crop_rect.get("height", target_h)
        cx = crop_rect.get("x", 0)
        cy = crop_rect.get("y", 0)

        # Static full-clip overlay (legacy) first, then the timed caption cards
        overlays: List[Dict[str, Any]] = []
        if subtitle_overlay_path and os.path.exists(subtitle_overlay_path):
            overlays.append({"path": subtitle_overlay_path, "x": 0, "y": 0})
        overlays.extend(o for o in (caption_overlays or []) if os.path.exists(o.get("path", "")))

        inputs = [
            "-ss", str(round(start_time, 2)),
            "-to", str(round(end_time, 2)),
            "-i", source_video,
        ]
        # Animated crop: the crop filter is steered frame-accurately through a sendcmd script.
        # It runs on the source frames (before fps conversion) so cuts land on the exact frame.
        cmd_file = None
        crop_filter = f"crop={cw}:{ch}:{cx}:{cy}"
        if crop_path:
            first = crop_path[0]
            cw, ch, cx, cy = first["width"], first["height"], first["x"], first["y"]
            crop_filter = f"crop={cw}:{ch}:{cx}:{cy}"
            moves = [p for p in crop_path[1:] if p["t"] > 0]
            if moves:
                handle, cmd_file = tempfile.mkstemp(prefix="crop_", suffix=".cmd")
                with os.fdopen(handle, "w") as f:
                    for p in moves:
                        f.write(f"{p['t']:.4f} crop x {int(p['x'])}, crop y {int(p['y'])};\n")
                crop_filter = f"sendcmd=f='{cmd_file}',{crop_filter}"

        graph = f"[0:v]{crop_filter},scale={target_w}:{target_h},fps={fps}[v0]"
        for i, ov in enumerate(overlays, start=1):
            inputs += ["-i", ov["path"]]
            enable = ""
            if "start" in ov and "end" in ov:
                enable = f":enable='between(t,{ov['start']:.2f},{ov['end']:.2f})'"
            graph += f";[v{i-1}][{i}:v]overlay={int(ov.get('x', 0))}:{int(ov.get('y', 0))}{enable}[v{i}]"
        last = f"v{len(overlays)}"
        index = len(overlays)
        if cta_overlay and os.path.exists(cta_overlay.get("path", "")):
            cta = cta_overlay
            index += 1
            inputs += ["-loop", "1", "-framerate", str(fps), "-t", f"{duration + 0.5:.2f}", "-i", cta["path"]]
            graph += (
                f";[{index}:v]format=rgba,fade=t=in:st={cta['start']}:d={cta['fade']}:alpha=1[cta]"
                f";[{last}][cta]overlay={int(cta.get('x', 0))}:{int(cta.get('y', 0))}"
                f":eof_action=pass:enable='gte(t,{cta['start']})'[vcta]"
            )
            last = "vcta"
        if hook_overlay and os.path.exists(hook_overlay.get("path", "")):
            hk = hook_overlay
            index += 1
            inputs += ["-loop", "1", "-framerate", str(fps), "-t", f"{hk['duration'] + 0.2:.2f}", "-i", hk["path"]]
            # Same motion as the preview: quadratic slide from/to the left, linear fade
            x_expr = (
                f"{int(hk.get('x', 0))}"
                f"-{hk['slide_px']}*pow(1-min(t/{hk['in']}\\,1)\\,2)"
                f"-{hk['slide_px']}*pow(max((t-{hk['out_start']})/{hk['out']}\\,0)\\,2)"
            )
            graph += (
                f";[{index}:v]format=rgba,fade=t=in:st=0:d={hk['in']}:alpha=1,"
                f"fade=t=out:st={hk['out_start']}:d={hk['out']}:alpha=1[hook]"
                f";[{last}][hook]overlay=x={x_expr}:y={int(hk.get('y', 0))}"
                f":eof_action=pass:enable='lt(t,{hk['duration']})'[vhook]"
            )
            last = "vhook"
        graph += f";[{last}]format=yuv420p[outv]"

        # Audio: the original track as-is, or the original plus the prepared music bed
        audio_map = "0:a?"
        if music_track and os.path.exists(music_track.get("path", "")):
            index += 1
            inputs += ["-i", music_track["path"]]
            graph += (
                f";[0:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[voice]"
                f";[{index}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"volume={float(music_track.get('gain', 1.0)):.3f}[bgm]"
                # normalize=0 keeps the voice at its original level; the limiter only catches rare peaks
                f";[voice][bgm]amix=inputs=2:duration=first:normalize=0,"
                f"alimiter=limit=0.97:level=0:latency=1[aout]"
            )
            audio_map = "[aout]"

        # Encode to a temporary file first so a failed export never leaves a broken MP4 behind
        base, ext = os.path.splitext(output_path)
        tmp_path = f"{base}.tmp{ext or '.mp4'}"

        def build_cmd(vcodec_args: List[str]) -> List[str]:
            return [
                "ffmpeg", "-y",
                *inputs,
                "-filter_complex", graph,
                "-map", "[outv]",
                "-map", audio_map,
                *vcodec_args,
                "-tag:v", "avc1",
                "-r", str(fps),
                "-c:a", "aac",
                "-b:a", "192k",
                "-ar", "48000",
                "-ac", "2",
                "-movflags", "+faststart",
                tmp_path
            ]

        def run(cmd: List[str]):
            logger.info(f"Running export: {' '.join(cmd[:12])} ... ({len(overlays)} overlays)")
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            register_ffmpeg_process(project_id, proc)
            try:
                _, stderr = proc.communicate()
            finally:
                unregister_ffmpeg_process(project_id)
            return proc.returncode, stderr or ""

        vcodec = "h264_videotoolbox" if self.use_videotoolbox else "libx264"
        software_args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-profile:v", "high"]
        vcodec_args = (
            ["-c:v", vcodec, "-b:v", "6500k", "-profile:v", "high", "-allow_sw", "1"]
            if self.use_videotoolbox else software_args
        )

        try:
            returncode, stderr = run(build_cmd(vcodec_args))
            # returncode < 0 means the process was killed (cancellation): do not retry
            if returncode > 0 and self.use_videotoolbox:
                logger.warning(f"VideoToolbox export failed, retrying with libx264: {stderr[-400:]}")
                vcodec = "libx264"
                returncode, stderr = run(build_cmd(software_args))
        finally:
            if cmd_file and os.path.exists(cmd_file):
                os.remove(cmd_file)

        if returncode != 0:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise RuntimeError(f"FFmpeg export error: {stderr.strip()[-600:]}")

        if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) < 1000:
            raise RuntimeError("Export finished but output file is invalid or empty.")
        # Run ffprobe to ensure file is a valid media container
        probe_cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", tmp_path]
        probe_res = subprocess.run(probe_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if probe_res.returncode != 0:
            os.remove(tmp_path)
            raise RuntimeError(f"ffprobe validation failed: {probe_res.stderr}")
        # Rename temporary file atomically to final destination
        os.replace(tmp_path, output_path)

        file_size = os.path.getsize(output_path)
        return {
            "output_path": output_path,
            "duration": round(duration, 2),
            "file_size_bytes": file_size,
            "resolution": f"{target_w}x{target_h}",
            "fps": fps,
            "encoder": vcodec
        }
