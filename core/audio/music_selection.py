import os
import json
import time
import random
import asyncio
import logging
import subprocess
from typing import List, Dict, Any, Optional

from core.ai.gemini_provider import GeminiProvider
from core.ai.social_caption import CAPTION_MODEL, CAPTION_BACKUP_MODELS
from core.audio.background_music import CATALOG, GENRES, MOODS, TOPICS, USER_AGENT

logger = logging.getLogger(__name__)

# --- Trend reference. The songs most played in Indonesia right now (iTunes chart: titles, artists
# and genres only). They are copyrighted, so they are never downloaded or used; they only tell
# the AI which vibe is popular, and a legal catalog track with a similar vibe is chosen instead.
TRENDS_URL = "https://itunes.apple.com/id/rss/topsongs/limit=25/json"
TRENDS_SOURCE = "iTunes Top Songs Indonesia"
TRENDS_MAX_AGE_SECONDS = 12 * 3600

# --- Scoring weights (points)
W_MOOD_PRIMARY, W_MOOD_SECONDARY, W_MOOD_RELATED = 26, 18, 10
W_GENRE = [30, 16, 8]            # the clip's 1st / 2nd / 3rd genre choice
W_ENERGY_EXACT, W_ENERGY_NEAR = 15, 6
W_TOPIC, W_TOPIC_MAX = 5, 15
W_DURATION = 10
W_TREND = 6
W_ON_DISK = 2                    # no download needed
PENALTY_USED_IN_PROJECT = 22     # per other clip of the same project already using the track
PENALTY_GENRE_IN_PROJECT = 5     # per other clip of the same project already using the genre
JITTER = 3.0                     # small per-clip tie-breaker so equal matches do not always resolve the same way

RELATED_MOODS = {
    "calm": {"reflective", "serious"}, "reflective": {"calm"}, "happy": {"confident", "uplifting"},
    "confident": {"happy", "uplifting", "energetic"}, "uplifting": {"happy", "confident"},
    "curious": {"tense", "serious"}, "tense": {"curious", "dramatic", "serious"},
    "dramatic": {"tense", "energetic"}, "energetic": {"confident", "dramatic"}, "serious": {"tense", "calm"},
}
ENERGY_LEVELS = ["low", "medium", "high"]


def load_trends(music_dir: str) -> List[Dict[str, str]]:
    """Top songs in Indonesia as [{"title", "artist", "genre"}], cached on disk. [] when unavailable."""
    cache_path = os.path.join(music_dir, "trends_id.json")
    cached: Dict[str, Any] = {}
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                cached = json.load(f)
        except Exception:
            cached = {}
    if cached and time.time() - cached.get("fetched", 0) < TRENDS_MAX_AGE_SECONDS:
        return cached["songs"]
    res = subprocess.run(
        ["curl", "-fsS", "-m", "6", "-A", USER_AGENT, TRENDS_URL], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        songs = [
            {
                "title": e["im:name"]["label"],
                "artist": e["im:artist"]["label"],
                "genre": e["category"]["attributes"]["label"],
            }
            for e in json.loads(res.stdout)["feed"]["entry"]
        ]
    except Exception:
        logger.warning(f"Trend reference unavailable ({(res.stderr or 'bad response').strip()[:100]})")
        return cached.get("songs", [])  # a stale list is still a usable reference
    os.makedirs(music_dir, exist_ok=True)
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump({"source": TRENDS_SOURCE, "fetched": time.time(), "songs": songs}, f, ensure_ascii=False, indent=1)
    return songs


# Indonesian/English cue words per genre for the rule-based profile (word stems, lower case)
GENRE_CUES = {
    "upbeat": ["cuan", "untung", "profit", "naik", "terbang", "meledak", "bagger", "dividen", "bonus", "peluang", "rally"],
    "suspense": ["hati-hati", "rawan", "jangan", "bahaya", "waspada", "jebakan", "fomo", "curiga", "rahasia", "bongkar", "kenapa"],
    "cinematic": ["pemerintah", "negara", "ekonomi", "ihsg", "global", "dunia", "krisis", "sejarah", "perjalanan", "konglomerat", "fiskal"],
    "dramatic": ["hancur", "ambrol", "anjlok", "jebol", "rugi", "bangkrut", "parah", "panik", "crash", "nyungsep", "boncos", "cut loss"],
    "electronic": ["ai", "teknologi", "digital", "data", "algoritma", "robot", "kripto", "crypto", "chip", "momentum", "scalping"],
    "chill": ["mental", "prinsip", "sabar", "tenang", "belajar", "pengalaman", "nasihat", "disiplin", "psikologi", "mindset"],
    "modern-finance": ["strategi", "portofolio", "portfolio", "margin", "valuasi", "blue chip", "alokasi", "target", "analisa", "fundamental"],
}
GENRE_MOODS = {
    "upbeat": (["happy", "confident"], ["profit", "opportunity"]),
    "suspense": (["tense", "curious"], ["warning", "risk"]),
    "cinematic": (["serious", "dramatic"], ["macro", "story"]),
    "dramatic": (["dramatic", "tense"], ["crisis", "loss"]),
    "electronic": (["energetic", "confident"], ["technology", "opportunity"]),
    "chill": (["reflective", "calm"], ["education", "motivation"]),
    "modern-finance": (["confident", "serious"], ["strategy", "education"]),
}


def profile_from_rules(
    category: str, score_breakdown: Optional[Dict[str, Any]], duration: float, hook: str = "", clip_text: str = ""
) -> Dict[str, Any]:
    """
    Music profile without Gemini: genres are ranked by cue words in the hook (counted three times)
    and the transcript, energy comes from the clip's analysis scores. Used only when Gemini
    cannot be reached, and labelled as such.
    """
    import re as _re
    scores = score_breakdown or {}
    tension, emotion, surprise = (int(scores.get(k, 0) or 0) for k in ("tension", "emotion", "surprise"))
    hook_l, text_l = f" {hook.lower()} ", f" {clip_text.lower()} "

    def hits(text: str, cue: str) -> int:
        return len(_re.findall(r"(?<![a-z])" + _re.escape(cue), text))

    points = {
        genre: sum(3 * hits(hook_l, cue) + hits(text_l, cue) for cue in cues) for genre, cues in GENRE_CUES.items()
    }
    category = (category or "").upper()
    if category in ("CUT_LOSS", "SELL"):
        points["dramatic"] += 2
    elif category in ("CUAN", "ENTRY"):
        points["upbeat"] += 2
    elif category in ("STORY", "EMOTION"):
        points["chill"] += 2
    genres = sorted(GENRE_CUES, key=lambda g: points[g], reverse=True)[:3]
    if points[genres[0]] == 0:
        genres = ["modern-finance", "chill", "suspense"]
    moods, topics = GENRE_MOODS[genres[0]]
    drive = max(tension, emotion, surprise)
    energy = "high" if drive >= 88 else "low" if drive < 70 else "medium"
    if genres[0] == "chill" and energy == "high":
        energy = "medium"
    return {
        "moods": moods, "energy": energy, "genres": genres, "topics": topics + GENRE_MOODS[genres[1]][1][:1],
        "trend_vibe": "", "trend_reference": "", "reason": "dipilih dari kata kunci hook/transcript dan skor analisis clip",
        "profiled_by": "rules",
    }


def score_tracks(
    profile: Dict[str, Any],
    duration: float,
    used_in_project: Optional[Dict[str, int]] = None,
    on_disk: Optional[set] = None,
    seed: str = "",
    exclude: Optional[set] = None,
) -> List[Dict[str, Any]]:
    """
    Rank every catalog track for a clip. Returns [{"id", "title", "score", "parts": {...}}] best
    first. `parts` shows where the points came from (mood, genre, energy, topic, duration, trend,
    variety), so a choice can be explained.
    """
    used_in_project = used_in_project or {}
    genre_use: Dict[str, int] = {}
    for used_id, count in used_in_project.items():
        used_track = next((t for t in CATALOG if t["id"] == used_id), None)
        if used_track:
            genre_use[used_track["genre"]] = genre_use.get(used_track["genre"], 0) + count
    on_disk = on_disk or set()
    exclude = exclude or set()
    moods = [m for m in profile.get("moods", []) if m in MOODS][:2]
    genres = [g for g in profile.get("genres", []) if g in GENRES][:3]
    topics = {t for t in profile.get("topics", []) if t in TOPICS}
    energy = profile.get("energy") if profile.get("energy") in ENERGY_LEVELS else "medium"
    rng = random.Random(seed)

    ranked = []
    for track in CATALOG:
        if track["id"] in exclude:
            continue
        parts: Dict[str, float] = {}
        if moods and track["mood"] == moods[0]:
            parts["mood"] = W_MOOD_PRIMARY
        elif len(moods) > 1 and track["mood"] == moods[1]:
            parts["mood"] = W_MOOD_SECONDARY
        elif moods and track["mood"] in RELATED_MOODS.get(moods[0], set()):
            parts["mood"] = W_MOOD_RELATED
        if track["genre"] in genres:
            parts["genre"] = W_GENRE[genres.index(track["genre"])]
        gap = abs(ENERGY_LEVELS.index(track["energy"]) - ENERGY_LEVELS.index(energy))
        if gap <= 1:
            parts["energy"] = W_ENERGY_EXACT if gap == 0 else W_ENERGY_NEAR
        overlap = len(topics & set(track["topics"]))
        if overlap:
            parts["topic"] = min(W_TOPIC * overlap, W_TOPIC_MAX)
        # Duration: a short clip has no time for a slow build-up; a long one can take either
        if duration < 30:
            parts["duration"] = W_DURATION if track["intro"] == "fast" else 0
        elif duration < 45:
            parts["duration"] = W_DURATION if track["intro"] == "fast" else W_DURATION * 0.5
        else:
            parts["duration"] = W_DURATION * 0.7
        if profile.get("trend_vibe") and track["genre"] == profile["trend_vibe"]:
            parts["trend"] = W_TREND
        if track["id"] in on_disk:
            parts["on_disk"] = W_ON_DISK
        variety = (
            -PENALTY_USED_IN_PROJECT * used_in_project.get(track["id"], 0)
            - PENALTY_GENRE_IN_PROJECT * genre_use.get(track["genre"], 0)
        )
        if variety:
            parts["variety"] = variety
        score = sum(parts.values()) + rng.uniform(0, JITTER)
        ranked.append({"id": track["id"], "title": track["title"], "score": round(score, 1), "parts": parts})
    ranked.sort(key=lambda r: r["score"], reverse=True)
    return ranked


PROFILE_SYSTEM_INSTRUCTION = f"""You describe the background music that fits a short Indonesian finance / stock-market video clip.
Judge the clip by what is said and how it is said (topic, emotion, pace). Different clips must get clearly different profiles;
do not fall back on the same safe answer.

Genres and when they fit:
- upbeat: good news, wins, profit, optimism, jokes, light tips
- suspense: something is off, a question hanging, quiet warnings, "what really happened"
- cinematic: big picture, the economy or government, grand stories, life journeys, rise and fall
- dramatic: shock, panic, crash, urgent danger, heated confrontation
- electronic: technology, AI, data, fast trading, momentum, modern hype
- chill: calm explanation, reflection, personal advice, mindset
- modern-finance: ONLY neutral strategy or portfolio talk that fits none of the above better

Energy: low = slow, thoughtful delivery; high = fast, excited, alarmed or hyped; medium only when it is truly in between.

Reply with JSON only:
{{
  "moods": [primary, secondary] chosen from {MOODS},
  "energy": "low" | "medium" | "high",
  "genres": exactly 3, best first, chosen from {GENRES},
  "topics": up to 4 chosen from {TOPICS},
  "trend_vibe": the one genre from the list above closest to the vibe of a currently popular song in the reference list that would also suit this clip (mellow pop or ballad -> chill, dance or energetic pop -> upbeat or electronic, soundtrack -> cinematic), else "",
  "trend_reference": "<title - artist>" of that popular song, else "",
  "reason": "one short sentence in Indonesian explaining the choice"
}}
The popular songs are copyrighted references only; never suggest using them."""


class MusicProfiler(GeminiProvider):
    """Asks the existing Gemini setup (fast lite model first) what kind of music a clip calls for."""

    def _generate_once(self, model: str, user_prompt: str) -> str:
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=self.api_key, http_options=types.HttpOptions(timeout=20000))
        response = client.models.generate_content(
            model=model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=PROFILE_SYSTEM_INSTRUCTION,
                response_mime_type="application/json",
                temperature=0.4,
                max_output_tokens=400,
            )
        )
        return response.text or ""

    async def profile(
        self,
        clip_text: str,
        hook: str,
        category: str,
        duration: float,
        score_breakdown: Optional[Dict[str, Any]] = None,
        trends: Optional[List[Dict[str, str]]] = None,
    ) -> Dict[str, Any]:
        """Returns {"moods", "energy", "genres", "topics", "trend_vibe", "trend_reference", "reason", "profiled_by"}."""
        fallback = profile_from_rules(category, score_breakdown, duration, hook, clip_text)
        if not self.api_key:
            return {**fallback, "reason": fallback["reason"] + " (Gemini API key belum diatur)"}

        trend_lines = "\n".join(f"- {s['title']} - {s['artist']} ({s['genre']})" for s in (trends or [])[:20]) or "-"
        prompt = (
            f"CLIP CATEGORY: {category or '-'}\nCLIP LENGTH: {duration:.0f}s\nHOOK: {hook or '-'}\n"
            f"TRANSCRIPT:\n{clip_text[:4000]}\n\nPOPULAR IN INDONESIA NOW (reference only):\n{trend_lines}"
        )
        models = list(dict.fromkeys(
            [os.getenv("GEMINI_CAPTION_MODEL", "").strip() or CAPTION_MODEL, *CAPTION_BACKUP_MODELS]
        ))
        started = time.monotonic()
        last_error = ""
        for model in models:
            try:
                data = self._repair_json(await asyncio.to_thread(self._generate_once, model, prompt))
                if isinstance(data, list) and data:
                    data = data[0]
                moods = [m for m in (data.get("moods") or []) if m in MOODS]
                genres = [g for g in (data.get("genres") or []) if g in GENRES]
                if not moods or not genres:
                    raise RuntimeError(f"Gemini returned no usable music profile: {str(data)[:120]}")
                logger.info(f"Music profile by {model} in {time.monotonic() - started:.1f}s: {moods} {genres}")
                trend_vibe = data.get("trend_vibe") if data.get("trend_vibe") in GENRES else ""
                return {
                    "moods": moods[:2],
                    "energy": data.get("energy") if data.get("energy") in ENERGY_LEVELS else "medium",
                    "genres": genres[:3],
                    "topics": [t for t in (data.get("topics") or []) if t in TOPICS][:4],
                    "trend_vibe": trend_vibe,
                    "trend_reference": str(data.get("trend_reference") or "").strip() if trend_vibe else "",
                    "reason": str(data.get("reason") or "").strip(),
                    "profiled_by": "gemini",
                }
            except Exception as e:
                last_error = self._short_error(e)
                logger.warning(f"Music profile: {model} failed ({last_error[:120]})")
                if "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e):
                    break  # rate limit is per key, the backup model would hit it too
        logger.warning(f"Music profile fell back to rules: {last_error}")
        return {**fallback, "reason": f"{fallback['reason']} (Gemini tidak tersedia: {last_error[:80]})"}
