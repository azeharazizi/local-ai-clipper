import re
import difflib
import logging
from typing import List, Dict, Any, Optional, Tuple

logger = logging.getLogger(__name__)

SENTENCE_END = ".?!"


def _norm(token: str) -> str:
    return re.sub(r"[^0-9a-zA-ZÀ-ÿ]+", "", str(token).lower())


def _tokens(text: str) -> List[str]:
    return [t for t in (_norm(part) for part in str(text).split()) if t]


def _is_sentence_end(word: Dict[str, Any]) -> bool:
    return str(word["word"]).rstrip("\"')")[-1:] in SENTENCE_END


def find_quote(
    words: List[Dict[str, Any]],
    quote: str,
    around: float,
    window: float = 15.0,
    use_tail: bool = False,
    max_tokens: int = 8,
) -> Optional[Tuple[int, int, float]]:
    """
    Locate `quote` in the transcript words near time `around`.
    Returns (first_word_index, last_word_index, score) or None when it is not really there.
    Only the first (or, with use_tail, the last) few tokens are matched: they pin the boundary.
    """
    q = _tokens(quote)
    if len(q) < 2:
        return None
    q = q[-max_tokens:] if use_tail else q[:max_tokens]

    candidates = [i for i, w in enumerate(words) if around - window <= float(w["start"]) <= around + window]
    if not candidates:
        return None
    lo = max(0, candidates[0] - len(q))
    hi = min(len(words), candidates[-1] + len(q) + 1)
    normalized = [_norm(w["word"]) for w in words[lo:hi]]

    best: Optional[Tuple[int, int, float]] = None
    best_key = (0.0, 0.0)
    for offset in range(0, len(normalized) - len(q) + 1):
        span = normalized[offset:offset + len(q)]
        score = difflib.SequenceMatcher(None, q, span, autojunk=False).ratio()
        if score < 0.6:
            continue
        first, last = lo + offset, lo + offset + len(q) - 1
        anchor = float(words[last]["end"]) if use_tail else float(words[first]["start"])
        key = (round(score, 3), -abs(anchor - around))
        if key > best_key:
            best_key = key
            best = (first, last, score)
    return best


def _nearest_boundary(words: List[Dict[str, Any]], time: float, want_start: bool, tolerance: float = 2.5) -> int:
    """Index of the word nearest to `time`, preferring a natural sentence boundary within `tolerance`."""
    key = "start" if want_start else "end"
    nearest = min(range(len(words)), key=lambda i: abs(float(words[i][key]) - time))
    natural = []
    for i, w in enumerate(words):
        if abs(float(w[key]) - time) > tolerance:
            continue
        if want_start:
            if i == 0 or _is_sentence_end(words[i - 1]) or float(w["start"]) - float(words[i - 1]["end"]) > 0.5:
                natural.append(i)
        else:
            if i == len(words) - 1 or _is_sentence_end(w) or float(words[i + 1]["start"]) - float(w["end"]) > 0.5:
                natural.append(i)
    if natural:
        return min(natural, key=lambda i: abs(float(words[i][key]) - time))
    return nearest


def _sentence_from(words: List[Dict[str, Any]], first: int, last_allowed: int, max_words: int = 24) -> str:
    out = []
    for i in range(first, min(last_allowed, first + max_words - 1) + 1):
        out.append(str(words[i]["word"]))
        if _is_sentence_end(words[i]):
            break
    return " ".join(out)


def _sentence_until(words: List[Dict[str, Any]], last: int, first_allowed: int, max_words: int = 24) -> str:
    out = [str(words[last]["word"])]
    for i in range(last - 1, max(first_allowed, last - max_words + 1) - 1, -1):
        if _is_sentence_end(words[i]):
            break
        out.append(str(words[i]["word"]))
    return " ".join(reversed(out))


def ground_clip(
    words: List[Dict[str, Any]],
    start: float,
    end: float,
    opening_sentence: str,
    closing_sentence: str,
    min_duration: float = 20.0,
    max_duration: float = 60.0,
) -> Optional[Dict[str, Any]]:
    """
    Ground an AI-proposed clip in the real transcript:
    - start/end are snapped onto real word timestamps (never mid-word, never invented),
    - when the quoted opening/closing sentence is found near the proposed time, the boundary moves
      exactly onto it (this is what puts the hook in the first seconds),
    - opening/closing sentences are replaced by the text actually spoken at those boundaries.
    Returns None when the clip cannot be grounded.
    """
    if not words:
        return None

    opening = find_quote(words, opening_sentence, start, use_tail=False)
    closing = find_quote(words, closing_sentence, end, use_tail=True)

    first = opening[0] if opening else _nearest_boundary(words, start, want_start=True)
    last = closing[1] if closing else _nearest_boundary(words, end, want_start=False)
    if last <= first:
        return None

    # Enforce the maximum length on a sentence boundary (keeps the opening hook intact)
    clip_start = float(words[first]["start"])
    if float(words[last]["end"]) - clip_start > max_duration + 0.5:
        limit = clip_start + max_duration
        inside = [i for i in range(first + 1, last + 1) if float(words[i]["end"]) <= limit]
        if not inside:
            return None
        sentence_ends = [i for i in inside if _is_sentence_end(words[i])]
        last = sentence_ends[-1] if sentence_ends and float(words[sentence_ends[-1]]["end"]) - clip_start >= min_duration else inside[-1]
        closing = None

    clip_end = float(words[last]["end"])
    duration = round(clip_end - clip_start, 2)
    if duration < min_duration:
        return None

    return {
        "start": round(clip_start, 2),
        "end": round(clip_end, 2),
        "duration": duration,
        "opening_sentence": _sentence_from(words, first, last),
        "closing_sentence": _sentence_until(words, last, first),
        "opening_verified": opening is not None,
        "closing_verified": closing is not None,
        "word_count": last - first + 1,
    }
