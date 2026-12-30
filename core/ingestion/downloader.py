import os
import re
import json
import time
import shutil
import threading
import subprocess
import logging
from typing import Dict, Any, Optional, Callable

logger = logging.getLogger(__name__)

# Registry of active yt-dlp download processes (used for instant cancellation)
_download_registry_lock = threading.Lock()
_active_downloads: Dict[str, subprocess.Popen] = {}


def terminate_download_for_project(project_id: str):
    """Terminate any active yt-dlp download process for the project."""
    with _download_registry_lock:
        proc = _active_downloads.get(project_id)
    if proc and proc.poll() is None:
        try:
            proc.kill()
            proc.wait(timeout=5)
            logger.info(f"Terminated yt-dlp download subprocess for project {project_id}")
        except Exception as e:
            logger.warning(f"Failed to terminate download subprocess for {project_id}: {e}")


def find_node_path() -> Optional[str]:
    """Find Node.js executable on the system to empower yt-dlp JS challenge solver."""
    node_bin = shutil.which("node")
    if node_bin and os.path.exists(node_bin):
        return node_bin

    candidates = [
        "/opt/homebrew/bin/node",
        "/usr/local/bin/node",
    ]
    nvm_dir = os.path.expanduser("~/.nvm/versions/node")
    if os.path.exists(nvm_dir):
        try:
            for version in sorted(os.listdir(nvm_dir), reverse=True):
                cand = os.path.join(nvm_dir, version, "bin", "node")
                if os.path.exists(cand):
                    candidates.insert(0, cand)
        except Exception:
            pass

    for c in candidates:
        if os.path.exists(c) and os.access(c, os.X_OK):
            return c
    return None

class MediaIngestion:
    """
    Handles YouTube downloads via yt-dlp and local video validation & storage.
    Ensures streamed processing to avoid loading entire videos into RAM.
    """

    def __init__(self, upload_dir: Optional[str] = None):
        self.upload_dir = upload_dir or os.path.join(os.getcwd(), "storage", "uploads")
        os.makedirs(self.upload_dir, exist_ok=True)

    @staticmethod
    def is_valid_youtube_url(url: str) -> bool:
        youtube_regex = (
            r'(https?://)?(www\.)?'
            r'(youtube|youtu|youtube-nocookie)\.(com|be)/'
            r'(watch\?v=|embed/|v/|.+\?v=)?([^&=%\?]{11})'
        )
        return bool(re.match(youtube_regex, url.strip()))

    def download_youtube(
        self,
        url: str,
        project_id: str,
        progress_callback: Optional[Callable[[float, str], None]] = None
    ) -> Dict[str, Any]:
        if not self.is_valid_youtube_url(url):
            raise ValueError("Invalid YouTube URL. Please provide a standard YouTube video link.")

        output_template = os.path.join(self.upload_dir, f"{project_id}.%(ext)s")
        
        yt_dlp_bin = os.path.join(os.getcwd(), "venv", "bin", "yt-dlp")
        if not os.path.exists(yt_dlp_bin):
            yt_dlp_bin = "yt-dlp"

        node_bin = find_node_path()

        # Build optimized command with challenge solver and concurrent fragment downloads
        cmd = [
            yt_dlp_bin,
            "--no-playlist",
            "-N", "4",
            "--newline",
            "--remote-components", "ejs:github",
        ]
        if node_bin:
            cmd.extend(["--js-runtimes", f"node:{node_bin}"])

        # Format selector: Prioritize up to 1080p AVC1 (H.264) + AAC MP4
        cmd.extend([
            "-f", (
                "bestvideo[vcodec^=avc1][height<=1080]+bestaudio[ext=m4a]/"
                "best[vcodec^=avc1][ext=mp4]/"
                "bestvideo[ext=mp4][height<=1080]+bestaudio[ext=m4a]/"
                "bestvideo[height<=1080]+bestaudio/"
                "best[ext=mp4]/best"
            ),
            "--merge-output-format", "mp4",
            "-o", output_template,
            "--write-info-json",
            url
        ])

        logger.info(f"Downloading YouTube video: {url} (command: {' '.join(cmd)})")
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            universal_newlines=True
        )

        with _download_registry_lock:
            _active_downloads[project_id] = process

        progress_regex = re.compile(
            r'\[download\]\s+(\d+(?:\.\d+)?)%\s+of\s+~?([^\s]+)\s+at\s+([^\s]+)\s+ETA\s+([^\s]+)'
        )
        percent_regex = re.compile(r'\[download\]\s+(\d+(?:\.\d+)?)%')
        last_callback_time = 0.0
        output_lines = []

        try:
            if process.stdout:
                for raw_line in process.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    output_lines.append(line)
                    if len(output_lines) > 200:
                        output_lines.pop(0)

                    if progress_callback:
                        now = time.time()
                        match = progress_regex.search(line)
                        if match:
                            percent = float(match.group(1))
                            total_size = match.group(2)
                            speed = match.group(3)
                            eta = match.group(4)
                            if now - last_callback_time >= 0.3 or percent >= 100.0:
                                last_callback_time = now
                                progress_callback(
                                    percent,
                                    f"Downloading video: {percent:.0f}% of {total_size} ({speed}, ETA {eta})"
                                )
                        else:
                            pmatch = percent_regex.search(line)
                            if pmatch and (now - last_callback_time >= 0.5):
                                percent = float(pmatch.group(1))
                                last_callback_time = now
                                progress_callback(percent, f"Downloading video: {percent:.0f}%")

            process.wait()
        finally:
            with _download_registry_lock:
                _active_downloads.pop(project_id, None)

        if process.returncode != 0:
            error_details = "\n".join(output_lines[-10:])
            logger.error(f"yt-dlp failed (code {process.returncode}): {error_details}")
            raise RuntimeError(f"YouTube download failed: {error_details[:300]}")

        target_mp4 = os.path.join(self.upload_dir, f"{project_id}.mp4")
        if not os.path.exists(target_mp4):
            # Find matching file with any extension
            files = [f for f in os.listdir(self.upload_dir) if f.startswith(project_id) and not f.endswith(".json")]
            if files:
                target_mp4 = os.path.join(self.upload_dir, files[0])
            else:
                raise FileNotFoundError("Downloaded video file could not be located on disk.")

        # Read info json if present
        info_json_path = os.path.join(self.upload_dir, f"{project_id}.info.json")
        title = "YouTube Video"
        duration = 0.0
        if os.path.exists(info_json_path):
            try:
                with open(info_json_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                    title = meta.get("title", title)
                    duration = float(meta.get("duration", 0.0))
            except Exception:
                pass

        return {
            "project_id": project_id,
            "title": title,
            "duration": duration,
            "file_path": target_mp4,
            "source": "youtube",
            "source_url": url
        }

    def save_local_file(self, source_filename: str, file_bytes: bytes, project_id: str) -> Dict[str, Any]:
        """Save an uploaded local video file in chunks without RAM spikes."""
        ext = os.path.splitext(source_filename)[1].lower() or ".mp4"
        if ext not in [".mp4", ".mov", ".mkv", ".webm"]:
            raise ValueError(f"Unsupported file format '{ext}'. Supported formats: MP4, MOV, MKV, WebM.")

        target_file = os.path.join(self.upload_dir, f"{project_id}{ext}")
        with open(target_file, "wb") as f:
            f.write(file_bytes)

        probe = self.probe_video(target_file)

        return {
            "project_id": project_id,
            "title": source_filename,
            "duration": round(probe.get("duration", 0.0), 2),
            "file_path": target_file,
            "width": probe.get("width", 1920),
            "height": probe.get("height", 1080),
            "source": "local"
        }

    SUPPORTED_UPLOAD_EXTENSIONS = (".mp4", ".mov", ".mkv", ".webm")

    @classmethod
    def validate_upload_name(cls, source_filename: str) -> str:
        """Return the lower-case extension of an uploaded file, or raise a clear ValueError."""
        ext = os.path.splitext(source_filename or "")[1].lower()
        if ext not in cls.SUPPORTED_UPLOAD_EXTENSIONS:
            raise ValueError(
                f"Unsupported file format '{ext or 'unknown'}'. Supported formats: MP4, MOV, MKV, WebM."
            )
        return ext

    def save_upload_stream(self, source_filename: str, source, project_id: str) -> Dict[str, Any]:
        """
        Stream an uploaded video (a file-like object) to storage in chunks, then check that it
        really is a video with an audio track. Invalid files are removed and raise ValueError.
        """
        ext = self.validate_upload_name(source_filename)
        target_file = os.path.join(self.upload_dir, f"{project_id}{ext}")
        with open(target_file, "wb") as f:
            shutil.copyfileobj(source, f, 4 * 1024 * 1024)

        try:
            if os.path.getsize(target_file) == 0:
                raise ValueError("The uploaded file is empty.")
            streams = self.probe_streams(target_file)
            if not streams.get("vcodec"):
                raise ValueError(
                    f"'{source_filename}' is not a readable video file (no video stream found). "
                    "It may be corrupt or only partly uploaded."
                )
            if not streams.get("acodec"):
                raise ValueError(
                    f"'{source_filename}' has no audio track, so it cannot be transcribed."
                )
        except ValueError:
            os.remove(target_file)
            raise

        return {
            "project_id": project_id,
            "title": os.path.splitext(os.path.basename(source_filename))[0] or source_filename,
            "duration": round(streams.get("duration", 0.0), 2),
            "file_path": target_file,
            "width": streams.get("width", 1920),
            "height": streams.get("height", 1080),
            "source": "local"
        }

    @staticmethod
    def probe_streams(video_path: str) -> Dict[str, Any]:
        """{duration, width, height, vcodec, acodec} of a media file via ffprobe (missing keys = not present)."""
        cmd = [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration:stream=codec_type,codec_name,width,height",
            "-of", "json", video_path
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        info: Dict[str, Any] = {}
        if res.returncode != 0:
            return info
        data = json.loads(res.stdout or "{}")
        try:
            info["duration"] = float(data.get("format", {}).get("duration"))
        except (TypeError, ValueError):
            pass
        for stream in data.get("streams", []):
            if stream.get("codec_type") == "video" and "vcodec" not in info and stream.get("width"):
                info.update(vcodec=stream.get("codec_name", ""), width=int(stream["width"]), height=int(stream["height"]))
            elif stream.get("codec_type") == "audio" and "acodec" not in info:
                info["acodec"] = stream.get("codec_name", "")
        return info

    def prepare_local_video(self, video_path: str) -> str:
        """
        Bring an uploaded video to what a YouTube download looks like: H.264 + AAC in an MP4, so
        the browser preview, tracking, crop and export treat it exactly the same. An MP4 that is
        already H.264/AAC is left untouched; H.264/AAC in MOV/MKV is re-wrapped without re-encoding;
        anything else (HEVC, VP9, AV1, ...) is transcoded once. Returns the path to use.
        """
        streams = self.probe_streams(video_path)
        base, ext = os.path.splitext(video_path)
        h264, aac = streams.get("vcodec") == "h264", streams.get("acodec") == "aac"
        if ext.lower() == ".mp4" and h264 and aac:
            return video_path

        target = f"{base}.mp4"
        tmp = f"{base}.prepared.tmp.mp4"
        common = ["ffmpeg", "-y", "-v", "error", "-i", video_path, "-map", "0:v:0", "-map", "0:a:0"]
        audio = ["-c:a", "copy"] if aac else ["-c:a", "aac", "-b:a", "192k"]
        tail = ["-movflags", "+faststart", tmp]
        if h264:
            attempts = [common + ["-c:v", "copy"] + audio + tail]
        else:
            attempts = [
                common + ["-c:v", "h264_videotoolbox", "-b:v", "8000k", "-allow_sw", "1", "-pix_fmt", "yuv420p"] + audio + tail,
                common + ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"] + audio + tail,
            ]
        error = ""
        for cmd in attempts:
            logger.info(f"Preparing uploaded video: {' '.join(cmd)}")
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if res.returncode == 0 and os.path.exists(tmp) and os.path.getsize(tmp) > 1000:
                os.replace(tmp, target)
                if os.path.abspath(video_path) != os.path.abspath(target):
                    os.remove(video_path)
                return target
            error = res.stderr.strip()[-400:]
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError(f"Could not convert the uploaded video to MP4 (H.264/AAC): {error}")

    @staticmethod
    def probe_video(video_path: str) -> Dict[str, Any]:
        """Return real {duration, width, height, vcodec} of a video via ffprobe (empty dict on failure)."""
        probe_cmd = [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "format=duration:stream=width,height,codec_name",
            "-of", "json",
            video_path
        ]
        info: Dict[str, Any] = {}
        try:
            res = subprocess.run(probe_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if res.returncode == 0:
                data = json.loads(res.stdout)
                duration = data.get("format", {}).get("duration")
                if duration is not None:
                    info["duration"] = float(duration)
                for stream in data.get("streams", []):
                    if "width" in stream and "height" in stream:
                        info["width"] = int(stream["width"])
                        info["height"] = int(stream["height"])
                        info["vcodec"] = stream.get("codec_name", "")
                        break
        except Exception as e:
            logger.warning(f"ffprobe warning: {e}")
        return info
