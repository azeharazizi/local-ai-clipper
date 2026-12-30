import wave
import logging
from typing import Dict, Any, List, Tuple

import numpy as np

logger = logging.getLogger(__name__)

HOP_SECONDS = 0.01


def load_speech_envelope(wav_path: str, hop: float = HOP_SECONDS) -> np.ndarray:
    """
    Short-time energy (dB) of a 16-bit PCM WAV, one value per `hop` seconds.
    Read in blocks so long recordings never need a float copy of the whole file.
    """
    with wave.open(wav_path, "rb") as wf:
        if wf.getsampwidth() != 2:
            raise ValueError(f"Expected 16-bit PCM audio, got sample width {wf.getsampwidth()}")
        rate = wf.getframerate()
        channels = wf.getnchannels()
        hop_samples = max(1, int(rate * hop))
        block_frames = hop_samples * 6000  # ~60s per block
        chunks: List[np.ndarray] = []
        while True:
            raw = wf.readframes(block_frames)
            if not raw:
                break
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
            if channels > 1:
                samples = samples.reshape(-1, channels).mean(axis=1)
            usable = (len(samples) // hop_samples) * hop_samples
            if usable == 0:
                continue
            frames = samples[:usable].reshape(-1, hop_samples)
            rms = np.sqrt((frames ** 2).mean(axis=1)) + 1.0
            chunks.append(20.0 * np.log10(rms / 32768.0))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32)


def speech_mask(envelope_db: np.ndarray) -> np.ndarray:
    """Boolean mask of frames that carry speech-level energy (adaptive threshold)."""
    if len(envelope_db) == 0:
        return np.zeros(0, dtype=bool)
    floor = float(np.percentile(envelope_db, 10))
    loud = float(np.percentile(envelope_db, 95))
    threshold = max(floor + 8.0, loud - 30.0)
    # 30ms smoothing so single-frame dips inside a syllable do not count as silence
    kernel = np.ones(3, dtype=np.float32) / 3.0
    smoothed = np.convolve(envelope_db, kernel, mode="same")
    return smoothed > threshold


def voiced_ratio(mask: np.ndarray, start: float, end: float, hop: float = HOP_SECONDS) -> float:
    a = max(0, int(start / hop))
    b = min(len(mask), int(np.ceil(end / hop)))
    if b <= a:
        return 0.0
    return float(mask[a:b].mean())


def refine_word_timings(
    words: List[Dict[str, Any]],
    mask: np.ndarray,
    hop: float = HOP_SECONDS,
    max_lead_silence: float = 0.12,
    max_tail_silence: float = 0.20,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """
    Whisper's alignment often attaches a pause to the neighbouring word, so a word can "start"
    while nobody is speaking yet. Tighten each word to the audio that is actually voiced inside
    its own [start, end] span. Timings are only ever moved inwards, never invented:
    a word with no voiced audio in its span is left untouched and counted.
    """
    stats = {"trimmed_start": 0, "trimmed_end": 0, "unvoiced": 0, "capped_long": 0}
    refined: List[Dict[str, Any]] = []
    for w in words:
        start, end = float(w["start"]), float(w["end"])
        a = max(0, int(start / hop))
        b = min(len(mask), int(np.ceil(end / hop)))
        new_start, new_end = start, end
        if b > a:
            voiced = np.flatnonzero(mask[a:b])
            if len(voiced) == 0:
                stats["unvoiced"] += 1
            else:
                first_voiced = (a + int(voiced[0])) * hop
                last_voiced = (a + int(voiced[-1]) + 1) * hop
                if first_voiced - start > max_lead_silence:
                    new_start = max(start, first_voiced - 0.03)
                    stats["trimmed_start"] += 1
                if end - last_voiced > max_tail_silence:
                    new_end = min(end, last_voiced + 0.05)
                    stats["trimmed_end"] += 1
                if new_end - new_start < 0.05:
                    new_start, new_end = start, end
        # No single word is spoken for this long: Whisper stretched it over a pause/laughter.
        # Cut the tail so its caption does not linger (again only moving inwards).
        max_duration = max(1.2, 0.18 * len(str(w.get("word", ""))))
        if new_end - new_start > max_duration:
            new_end = new_start + max_duration
            stats["capped_long"] += 1
        refined.append({**w, "start": round(new_start, 2), "end": round(new_end, 2)})
    return refined, stats
