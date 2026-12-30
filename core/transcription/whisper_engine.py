import os
import sys
import json
import time
import shutil
import tempfile
import threading
import subprocess
import logging
from typing import Dict, Any, List, Optional

from core.transcription.audio_activity import load_speech_envelope, speech_mask, refine_word_timings

logger = logging.getLogger(__name__)

# Speed/accuracy presets for fanless Apple Silicon (override with WHISPER_PROFILE or WHISPER_MODEL)
WHISPER_PROFILES = {
    "FAST": "mlx-community/whisper-tiny-mlx",
    "BALANCED": "mlx-community/whisper-small-mlx",
    "ACCURATE": "mlx-community/whisper-large-v3-turbo",
}
DEFAULT_WHISPER_PROFILE = "BALANCED"

# Bump when the normalized transcript format/timing logic changes (invalidates cached transcripts)
TRANSCRIPT_FORMAT_VERSION = 2

# Registry of running transcription subprocesses (used for cancellation)
_registry_lock = threading.Lock()
_active_processes: Dict[str, subprocess.Popen] = {}


def terminate_process_for_project(project_id: str):
    with _registry_lock:
        proc = _active_processes.get(project_id)
    if proc and proc.poll() is None:
        try:
            proc.kill()
            proc.wait(timeout=5)
            logger.info(f"Terminated transcription subprocess for project {project_id}")
        except Exception as e:
            logger.warning(f"Failed to terminate transcription subprocess for {project_id}: {e}")


class TranscriptValidationError(RuntimeError):
    """Raised when word timestamps are missing or unusable. Never papered over with fake timing."""


def get_whisper_settings() -> Dict[str, str]:
    """Resolve the active profile/model/language from the environment."""
    profile = os.getenv("WHISPER_PROFILE", DEFAULT_WHISPER_PROFILE).strip().upper()
    if profile not in WHISPER_PROFILES:
        profile = DEFAULT_WHISPER_PROFILE
    model = os.getenv("WHISPER_MODEL", "").strip() or WHISPER_PROFILES[profile]
    language = os.getenv("WHISPER_LANGUAGE", "id").strip().lower() or "id"
    return {"profile": profile, "model": model, "language": language}


def validate_words(words: List[Dict[str, Any]], duration: float = 0.0) -> Dict[str, int]:
    """
    Sanity-check word timestamps before they drive captions:
    words exist, start < end, monotonically increasing, inside the source duration.
    Raises TranscriptValidationError with a clear message instead of silently inventing timing.
    """
    if not words:
        raise TranscriptValidationError(
            "Transcript has no word timestamps. Captions cannot be generated without them."
        )

    zero_length = 0
    reversed_words = 0
    out_of_order = 0
    out_of_range = 0
    prev_start = -1.0
    for w in words:
        start, end = float(w["start"]), float(w["end"])
        if end < start:
            reversed_words += 1
        elif end == start:
            zero_length += 1
        if start < prev_start - 0.01:
            out_of_order += 1
        prev_start = max(prev_start, start)
        if start < 0 or (duration > 0 and end > duration + 1.0):
            out_of_range += 1

    stats = {
        "words": len(words),
        "zero_length": zero_length,
        "reversed": reversed_words,
        "out_of_order": out_of_order,
        "out_of_range": out_of_range,
    }
    problems = []
    if reversed_words:
        problems.append(f"{reversed_words} word(s) end before they start")
    if out_of_order:
        problems.append(f"{out_of_order} word(s) are not in increasing time order")
    if out_of_range:
        problems.append(f"{out_of_range} word(s) fall outside the audio duration ({duration:.1f}s)")
    if zero_length > max(3, 0.05 * len(words)):
        problems.append(f"{zero_length} of {len(words)} words have zero duration")
    if problems:
        raise TranscriptValidationError("Invalid word timestamps from Whisper: " + "; ".join(problems) + ".")
    return stats


def normalize_transcript(raw: Dict[str, Any]) -> Dict[str, Any]:
    """
    Convert raw mlx-whisper output (words nested in segments[].words, with tokens/probabilities)
    into the single format the whole app reads:
      segments[] = {id, start, end, text, words[]},  words[] = {word, start, end}
    """
    segments: List[Dict[str, Any]] = []
    all_words: List[Dict[str, Any]] = []
    for seg in raw.get("segments", []):
        seg_words: List[Dict[str, Any]] = []
        for w in seg.get("words", []) or []:
            text = str(w.get("word", "")).strip()
            if not text or "start" not in w or "end" not in w:
                continue
            start, end = round(float(w["start"]), 2), round(float(w["end"]), 2)
            # Whisper splits reduplicated words ("rata-rata") into "rata" + "-rata": rejoin them
            if text.startswith("-") and seg_words and start - seg_words[-1]["end"] < 0.3:
                seg_words[-1]["word"] += text
                seg_words[-1]["end"] = max(seg_words[-1]["end"], end)
                continue
            if end <= start:
                end = round(start + 0.08, 2)
            seg_words.append({"word": text, "start": start, "end": end})
        seg_text = str(seg.get("text", "")).strip()
        if not seg_text and not seg_words:
            continue
        segments.append({
            "id": len(segments),
            "start": round(float(seg.get("start", 0.0)), 2),
            "end": round(float(seg.get("end", 0.0)), 2),
            "text": seg_text,
            "words": seg_words,
        })
        all_words.extend(seg_words)
    return {
        "text": str(raw.get("text", "")).strip(),
        "language": raw.get("language"),
        "segments": segments,
        "words": all_words,
    }


class LocalTranscriptionEngine:
    """
    Apple Silicon M1 optimized transcription engine using mlx-whisper.
    Produces full text, segment timestamps, and word-level timestamps.
    """

    def __init__(self, model_name: Optional[str] = None, storage_dir: Optional[str] = None):
        # None = resolve from WHISPER_PROFILE / WHISPER_MODEL at transcription time
        self.model_name = model_name
        self.storage_dir = storage_dir or os.path.join(os.getcwd(), "storage", "transcripts")
        os.makedirs(self.storage_dir, exist_ok=True)

    def extract_audio(self, video_path: str, output_audio_path: str) -> str:
        """
        Extract clean 16kHz mono audio stream via FFmpeg without loading video into RAM.
        """
        os.makedirs(os.path.dirname(output_audio_path), exist_ok=True)
        if os.path.exists(output_audio_path) and os.path.getsize(output_audio_path) > 1000:
            logger.info(f"Reusing existing extracted audio: {output_audio_path}")
            return output_audio_path

        cmd = [
            "ffmpeg", "-y",
            "-i", video_path,
            "-vn",
            "-acodec", "pcm_s16le",
            "-ar", "16000",
            "-ac", "1",
            output_audio_path
        ]
        logger.info(f"Extracting audio: {' '.join(cmd)}")
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"FFmpeg audio extraction failed: {result.stderr}")
        return output_audio_path

    @staticmethod
    def _audio_duration(audio_path: str) -> float:
        cmd = [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            audio_path,
        ]
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            return float(res.stdout.strip()) if res.returncode == 0 else 0.0
        except Exception as e:
            logger.warning(f"ffprobe failed for {audio_path}: {e}")
            return 0.0

    def transcribe(self, audio_path: str, project_id: str, language: Optional[str] = None) -> Dict[str, Any]:
        """
        Transcribe audio via an isolated subprocess running mlx-whisper and return the normalized
        transcript: {text, language, model, duration, segments[], words[{word,start,end}]}.
        Cached per project; the cache is reused only if it was made with the same model + language.
        """
        settings = get_whisper_settings()
        model_name = self.model_name or settings["model"]
        language = (language or settings["language"]).lower()

        cache_path = os.path.join(self.storage_dir, f"{project_id}.json")
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                if (
                    cached.get("format_version") == TRANSCRIPT_FORMAT_VERSION
                    and cached.get("model") == model_name
                    and cached.get("language_requested") == language
                    and cached.get("words")
                ):
                    validate_words(cached["words"], float(cached.get("duration") or 0.0))
                    logger.info(
                        f"Reusing cached transcript for {project_id} "
                        f"(model={model_name}, language={language}, words={len(cached['words'])})"
                    )
                    return cached
                logger.info(
                    f"Cached transcript for {project_id} was made with different settings "
                    f"(model={cached.get('model')}, language={cached.get('language_requested')}); re-transcribing."
                )
            except TranscriptValidationError as e:
                logger.warning(f"Cached transcript for {project_id} is invalid, re-transcribing: {e}")
            except Exception as e:
                logger.warning(f"Failed to load cached transcript, re-transcribing: {e}")

        audio_duration = self._audio_duration(audio_path)
        logger.info(
            f"Starting mlx-whisper for {project_id}: model={model_name}, language={language}, "
            f"audio={audio_duration:.1f}s"
        )

        # Timeout scales with audio length; generous minimum covers a first-time model download
        min_timeout = int(os.getenv("WHISPER_MIN_TIMEOUT_SECONDS", "900"))
        multiplier = float(os.getenv("WHISPER_TIMEOUT_MULTIPLIER", "2.0"))
        max_timeout = int(os.getenv("WHISPER_MAX_TIMEOUT_SECONDS", "7200"))
        timeout_seconds = max(min_timeout, min(audio_duration * multiplier, max_timeout))

        tmp_dir = tempfile.mkdtemp(prefix="whisper_")
        tmp_output = os.path.join(tmp_dir, f"{project_id}.json")
        script_path = os.path.join(os.path.dirname(__file__), "run_mlx_whisper.py")
        cmd = [sys.executable, script_path, audio_path, model_name, tmp_output, language]

        started = time.monotonic()
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        with _registry_lock:
            _active_processes[project_id] = proc
        try:
            try:
                _, stderr = proc.communicate(timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                raise RuntimeError(
                    f"TRANSCRIPTION_TIMEOUT: mlx-whisper ({model_name}) did not finish within "
                    f"{timeout_seconds:.0f}s for {audio_duration:.0f}s of audio."
                )
            if proc.returncode != 0:
                if proc.returncode < 0:
                    raise RuntimeError("TRANSCRIPTION_CANCELLED: the transcription process was stopped.")
                tail = (stderr or "").strip().splitlines()[-3:]
                raise RuntimeError(f"mlx-whisper failed: {' | '.join(tail) or 'unknown error'}")

            try:
                with open(tmp_output, "r", encoding="utf-8") as f:
                    raw = json.load(f)
            except Exception as e:
                raise RuntimeError(f"Failed to parse transcription result: {e}")
        finally:
            with _registry_lock:
                _active_processes.pop(project_id, None)
            shutil.rmtree(tmp_dir, ignore_errors=True)

        elapsed = time.monotonic() - started
        transcript = normalize_transcript(raw)
        word_stats = validate_words(transcript["words"], audio_duration)

        # Tighten word boundaries to the audio that is actually voiced (captions must not lead speech)
        refine_stats: Dict[str, int] = {}
        try:
            mask = speech_mask(load_speech_envelope(audio_path))
            refined, refine_stats = refine_word_timings(transcript["words"], mask)
            validate_words(refined, audio_duration)
            by_identity = iter(refined)
            for seg in transcript["segments"]:
                seg["words"] = [next(by_identity) for _ in seg["words"]]
            transcript["words"] = refined
        except TranscriptValidationError:
            raise
        except Exception as e:
            logger.warning(f"Audio-based word timing refinement skipped: {e}")

        transcript.update({
            "project_id": project_id,
            "format_version": TRANSCRIPT_FORMAT_VERSION,
            "model": model_name,
            "language_requested": language,
            "duration": round(audio_duration, 2),
            "transcription_seconds": round(elapsed, 1),
        })

        logger.info(
            f"Transcription done for {project_id}: model={model_name}, language={transcript.get('language')} "
            f"(requested {language}), segments={len(transcript['segments'])}, words={word_stats['words']}, "
            f"zero_length_words={word_stats['zero_length']}, audio={audio_duration:.1f}s, "
            f"time={elapsed:.1f}s ({audio_duration / max(elapsed, 0.1):.1f}x realtime), "
            f"timing_refinement={refine_stats}"
        )

        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(transcript, f, ensure_ascii=False, indent=1)

        return transcript
