import os
import re
import json
import time
import logging
import subprocess
import urllib.parse
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional, Callable

logger = logging.getLogger(__name__)

# --- Source and licence. Every track is an instrumental by Kevin MacLeod, downloaded from
# incompetech.com and licensed Creative Commons Attribution 4.0: free to use in commercial
# content as long as the credit line is shown with the published video.
SOURCE_NAME = "incompetech.com"
SOURCE_PAGE = "https://incompetech.com/music/royalty-free/music.html"
DOWNLOAD_BASE = "https://incompetech.com/music/royalty-free/mp3-royaltyfree/"
ARTIST = "Kevin MacLeod"
LICENSE_NAME = "Creative Commons Attribution 4.0 (CC BY 4.0)"
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"

# (title, genre, mood, energy, intro, topics, description). The title is also the file name on
# incompetech. `intro` says whether the track is in full swing from the first second ("fast") or
# builds up ("slow"); short clips need a fast one.
GENRES = ["modern-finance", "upbeat", "chill", "suspense", "cinematic", "dramatic", "electronic"]
MOODS = ["calm", "reflective", "happy", "confident", "uplifting", "curious", "tense", "dramatic", "energetic", "serious"]
TOPICS = [
    "profit", "loss", "risk", "strategy", "opportunity", "warning", "crisis", "news", "macro",
    "education", "story", "motivation", "debate", "humor", "technology",
]
_TRACKS = [
    # modern finance: confident, business-like grooves
    ("Cool Vibes", "modern-finance", "confident", "medium", "fast", "strategy profit education", "smooth confident groove, smart money talk"),
    ("Inspired", "modern-finance", "uplifting", "medium", "slow", "motivation opportunity education", "hopeful and motivating, growth and opportunity"),
    ("Rising Tide", "modern-finance", "uplifting", "medium", "slow", "opportunity macro motivation", "building optimism, things getting better"),
    ("Getting it Done", "modern-finance", "confident", "high", "fast", "strategy profit motivation", "busy, productive, taking action"),
    ("Motivator", "modern-finance", "uplifting", "high", "fast", "motivation profit opportunity", "driving positive energy, go and do it"),
    ("Take a Chance", "modern-finance", "confident", "medium", "fast", "risk opportunity strategy", "bold but controlled, calculated bets"),
    ("Movement Proposition", "modern-finance", "serious", "high", "fast", "news macro strategy", "urgent and important, big-picture market moves"),
    # upbeat
    ("Easy Lemon", "upbeat", "happy", "medium", "fast", "education humor", "light and positive, good news and simple tips"),
    ("Carefree", "upbeat", "happy", "medium", "fast", "humor story", "cheerful ukulele, light-hearted and fun"),
    ("Life of Riley", "upbeat", "happy", "high", "fast", "profit humor", "happy and bouncy, wins and profit"),
    ("Wholesome", "upbeat", "happy", "high", "fast", "profit motivation", "bright feel-good energy, celebration"),
    ("Funkorama", "upbeat", "confident", "high", "fast", "profit debate", "funky and confident, bold claims and hype"),
    ("Feelin Good", "upbeat", "happy", "medium", "fast", "profit motivation", "relaxed feel-good groove"),
    ("Hyperfun", "upbeat", "happy", "high", "fast", "humor profit", "playful and very lively"),
    ("Protofunk", "upbeat", "confident", "high", "fast", "debate profit", "punchy funk, swagger and strong opinions"),
    ("Digital Lemonade", "upbeat", "happy", "high", "fast", "technology profit", "sparkly electro-pop, fresh and modern"),
    # chill
    ("Wallpaper", "chill", "calm", "low", "fast", "education strategy", "relaxed clean groove for explanations"),
    ("Deliberate Thought", "chill", "reflective", "low", "slow", "education story", "soft thoughtful pads for careful reasoning"),
    ("Clean Soul", "chill", "calm", "low", "fast", "story education", "warm mellow electric piano, friendly conversation"),
    ("Backbay Lounge", "chill", "calm", "medium", "fast", "story humor", "laid-back lounge jazz, casual chat"),
    ("Lobby Time", "chill", "calm", "low", "fast", "education humor", "easy bossa lounge, light small talk"),
    ("Floating Cities", "chill", "reflective", "low", "slow", "macro story", "airy ambient, big-picture musing"),
    ("At Rest", "chill", "reflective", "low", "slow", "story loss", "quiet piano, calm after the storm"),
    ("Dreamy Flashback", "chill", "reflective", "low", "slow", "story", "gentle nostalgic piano, looking back"),
    ("Perspectives", "chill", "reflective", "low", "slow", "story motivation", "pensive piano, lessons learned"),
    ("Sincerely", "chill", "reflective", "low", "slow", "story motivation", "heartfelt and sincere, emotional advice"),
    # suspense
    ("Investigations", "suspense", "curious", "medium", "fast", "debate warning story", "sneaky investigative, uncovering what really happened"),
    ("Thinking Music", "suspense", "curious", "low", "fast", "education debate", "quiet pizzicato, puzzling questions"),
    ("Sneaky Snitch", "suspense", "curious", "medium", "fast", "humor debate", "mischievous tiptoe, something fishy"),
    ("Decisions", "suspense", "tense", "medium", "slow", "risk loss", "moody suspense, hard choices"),
    ("The Complex", "suspense", "tense", "medium", "slow", "warning crisis risk", "dark pulsing tension, danger ahead"),
    ("Echoes of Time v2", "suspense", "tense", "low", "slow", "loss crisis", "brooding and serious, losses and crisis"),
    ("Corruption", "suspense", "tense", "medium", "slow", "warning debate crisis", "ominous, something is rotten"),
    ("Lightless Dawn", "suspense", "tense", "low", "slow", "crisis loss", "bleak and uneasy, bad outlook"),
    ("Hitman", "suspense", "tense", "high", "fast", "risk debate", "tight driving beat, high-stakes moves"),
    ("Killers", "suspense", "tense", "high", "fast", "risk warning", "relentless pulse, pressure building"),
    # cinematic
    ("Heroic Age", "cinematic", "uplifting", "high", "slow", "motivation opportunity macro", "grand heroic orchestra, big ambitions"),
    ("Five Armies", "cinematic", "dramatic", "high", "slow", "macro crisis debate", "epic orchestral clash, giants colliding"),
    ("Crossing the Chasm", "cinematic", "uplifting", "medium", "slow", "motivation story", "determined orchestral journey, overcoming"),
    ("Long Road Ahead", "cinematic", "reflective", "medium", "slow", "story loss motivation", "weary but resolute, a long way to go"),
    ("Evening Melodrama", "cinematic", "reflective", "low", "slow", "story loss", "bittersweet strings, emotional turn"),
    ("Hero Down", "cinematic", "reflective", "low", "slow", "loss crisis", "mournful, a big fall"),
    ("Prelude and Action", "cinematic", "dramatic", "high", "slow", "news macro crisis", "tense build into action, events unfolding"),
    ("Industrial Cinematic", "cinematic", "tense", "medium", "slow", "macro warning technology", "heavy industrial pulse, powerful forces"),
    # dramatic
    ("Impact Moderato", "dramatic", "dramatic", "high", "fast", "news crisis warning", "big dramatic percussion, shocking news"),
    ("Volatile Reaction", "dramatic", "dramatic", "high", "fast", "crisis risk news", "urgent driving action, market panic"),
    ("Stormfront", "dramatic", "dramatic", "high", "slow", "crisis warning", "gathering storm, trouble coming"),
    ("Black Vortex", "dramatic", "tense", "high", "fast", "crisis risk", "dark fast chase, spiralling down"),
    ("Clash Defiant", "dramatic", "dramatic", "high", "fast", "debate crisis", "aggressive confrontation, fighting back"),
    ("Hot Pursuit", "dramatic", "energetic", "high", "fast", "risk news", "fast chase, racing the market"),
    ("Cut and Run", "dramatic", "energetic", "high", "fast", "risk loss", "frantic escape, get out now"),
    ("Exit the Premises", "dramatic", "energetic", "high", "fast", "risk crisis", "tense fast electronic chase"),
    # electronic
    ("Newer Wave", "electronic", "energetic", "high", "fast", "technology strategy profit", "driving synth, momentum and fast trading"),
    ("Blip Stream", "electronic", "energetic", "high", "fast", "technology news", "busy electronic pulse, data and numbers"),
    ("Chill Wave", "electronic", "calm", "medium", "fast", "technology education", "steady electronic groove, modern and techy"),
    ("EDM Detection Mode", "electronic", "energetic", "high", "fast", "technology profit", "club energy, hype"),
    ("Electro Cabello", "electronic", "energetic", "high", "fast", "profit technology", "bouncy electro, quick wins"),
    ("Cyborg Ninja", "electronic", "tense", "high", "fast", "technology risk", "dark synth action, machines and algorithms"),
    ("Ouroboros", "electronic", "energetic", "high", "fast", "technology strategy", "hypnotic synth loop, cycles repeating"),
    ("Kick Shock", "electronic", "energetic", "high", "fast", "profit debate", "hard-hitting beat, bold statements"),
    ("Voxel Revolution", "electronic", "energetic", "high", "fast", "technology profit", "retro-digital drive, disruption"),
    ("Rocket", "electronic", "energetic", "high", "fast", "profit opportunity", "lift-off energy, prices flying"),
]


def _track(title: str, genre: str, mood: str, energy: str, intro: str, topics: str, description: str) -> Dict[str, Any]:
    return {
        "id": re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-"),
        "title": title,
        "artist": ARTIST,
        "genre": genre,
        "mood": mood,
        "energy": energy,
        "intro": intro,
        "topics": topics.split(),
        "description": description,
        "source": SOURCE_NAME,
        "source_url": DOWNLOAD_BASE + urllib.parse.quote(title) + ".mp3",
        "license": LICENSE_NAME,
        "license_url": LICENSE_URL,
        "credit": f'Music: "{title}" by {ARTIST} ({SOURCE_NAME}), licensed under CC BY 4.0 ({LICENSE_URL})',
    }


CATALOG: List[Dict[str, Any]] = [_track(*t) for t in _TRACKS]
CATALOG_BY_ID = {t["id"]: t for t in CATALOG}

DEFAULT_VOLUME = 0.5

# --- Mix. The rendered music file is at the loudest level the slider allows (volume 1.0): its
# average sits this far below the clip's average speech level before ducking. The speech itself
# is never processed.
MUSIC_BELOW_SPEECH_DB = 0.0
FADE_IN_SECONDS = 0.8
FADE_OUT_SECONDS = 1.5
# Ducking: the speaker's audio drives a compressor on the music, so the music drops while
# someone talks and eases back up in pauses.
DUCK_FILTER = "sidechaincompress=threshold=0.02:ratio=4:attack=15:release=500:knee=4:makeup=1"
# The speech is levelled to this average (for the ducking detector only) so quiet and loud
# recordings duck the music by the same amount
DUCK_SPEECH_REFERENCE_DB = -24.0
SAMPLE_RATE = 48000


# --- Download limits. A source that crawls is dropped quickly instead of being waited out.
USER_AGENT = "AIClipperLocal/1.0 (local video tool; music cache)"
MIN_SPEED_BYTES = 60 * 1024          # slower than this over the last window = too slow
SLOW_WINDOW_SECONDS = 6.0
DOWNLOAD_ATTEMPT_SECONDS = 30.0      # hard cap for one download from one source
MUSIC_BUDGET_SECONDS = 70.0          # total time to get any usable track, alternatives included
MAX_ALTERNATIVE_DOWNLOADS = 2
SLOW_SOURCE_MEMORY_SECONDS = 600.0   # how long a source that was too slow is tried second

Progress = Callable[[Dict[str, Any]], None]


def _no_progress(_: Dict[str, Any]) -> None:
    pass


class MusicUnavailableError(RuntimeError):
    """Background music could not be prepared (no internet, source down, bad file...)."""


def _mean_volume_db(args: List[str]) -> Optional[float]:
    """Average level (dBFS) of an ffmpeg input, via volumedetect. None if it has no audio."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats", *args, "-vn", "-af", "volumedetect", "-f", "null", "-"]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    match = re.search(r"mean_volume:\s*(-?[\d.]+) dB", res.stderr)
    return float(match.group(1)) if match else None


class MusicLibrary:
    """Downloads catalog tracks on first use and keeps them (with their licence record) in storage/music."""

    _incompetech_slow_until = 0.0  # monotonic time until which incompetech is tried second

    def __init__(self, music_dir: Optional[str] = None):
        self.music_dir = music_dir or os.path.join(os.getcwd(), "storage", "music")
        os.makedirs(self.music_dir, exist_ok=True)

    def track_path(self, track_id: str) -> str:
        return os.path.join(self.music_dir, f"{track_id}.mp3")

    def license_record(self, track_id: str) -> Optional[Dict[str, Any]]:
        path = os.path.join(self.music_dir, f"{track_id}.license.json")
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        return None

    def cached(self, track_id: str) -> Optional[Dict[str, Any]]:
        """The licence record (+ local path) of a track that is already on disk, else None."""
        record = self.license_record(track_id)
        if not record:
            return None
        path = os.path.join(self.music_dir, record.get("file") or f"{track_id}.mp3")
        if os.path.exists(path) and os.path.getsize(path) > 100_000:
            return {**record, "path": path}
        return None

    def _fetch(self, url: str, part_path: str, label: str, progress: Progress, total: int = 0,
               max_seconds: float = DOWNLOAD_ATTEMPT_SECONDS) -> None:
        """
        Download `url` to `part_path` with curl (system certificates), resuming a partial file.
        Reports progress, and gives up early when the source is too slow instead of waiting it out.
        Raises MusicUnavailableError; the partial file is kept for the next try.
        """
        header_path = part_path + ".headers"
        cmd = [
            "curl", "-fsSL", "-C", "-", "--connect-timeout", "8", "-A", USER_AGENT,
            "-D", header_path, "-o", part_path, url
        ]
        started = time.monotonic()
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        samples: List[tuple] = []  # (time, bytes) for the recent-speed check
        reason = ""
        try:
            while proc.poll() is None:
                time.sleep(0.4)
                now = time.monotonic() - started
                got = os.path.getsize(part_path) if os.path.exists(part_path) else 0
                if not total and os.path.exists(header_path):
                    with open(header_path, "r", errors="ignore") as f:
                        headers = f.read()
                    ranged = re.findall(r"(?im)^content-range:\s*bytes\s+\d+-\d+/(\d+)", headers)
                    plain = re.findall(r"(?im)^content-length:\s*(\d+)", headers)
                    total = int(ranged[-1]) if ranged else (int(plain[-1]) if plain else 0)
                progress({"stage": "downloading", "label": label, "received": got, "total": total})
                samples.append((now, got))
                window = [s for s in samples if s[0] >= now - SLOW_WINDOW_SECONDS]
                if now >= SLOW_WINDOW_SECONDS and (got - window[0][1]) / SLOW_WINDOW_SECONDS < MIN_SPEED_BYTES:
                    speed = (got - window[0][1]) / SLOW_WINDOW_SECONDS / 1024
                    reason = f"too slow ({speed:.0f} KB/s)"
                elif now > max_seconds:
                    reason = f"not finished after {max_seconds:.0f}s"
                if reason:
                    proc.kill()
                    break
            proc.wait(timeout=5)
        finally:
            if os.path.exists(header_path):
                os.remove(header_path)
        if reason:
            raise MusicUnavailableError(reason)
        if proc.returncode != 0:
            detail = (proc.stderr.read() or "").strip()[-140:] if proc.stderr else ""
            raise MusicUnavailableError(detail or f"curl exit {proc.returncode}")

    def _commons_mirror(self, title: str) -> Optional[Dict[str, Any]]:
        """Cached front of `_commons_lookup`: a track's mirror metadata is looked up once, not per download."""
        cache_path = os.path.join(self.music_dir, "commons_mirrors.json")
        cache: Dict[str, Any] = {}
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    cache = json.load(f)
            except Exception:
                cache = {}
        entry = cache.get(title)
        # A found mirror is kept for a month; "not on Commons" is re-checked after a day
        if entry and time.time() - entry["checked"] < (30 if entry["mirror"] else 1) * 86400:
            return entry["mirror"]
        mirror, answered = self._commons_lookup(title)
        if answered:
            cache[title] = {"mirror": mirror, "checked": time.time()}
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump(cache, f, indent=1)
        return mirror

    def _commons_lookup(self, title: str):
        """
        Look the same recording up on Wikimedia Commons (fast CDN). Only a file by Kevin MacLeod
        whose licence metadata is CC BY / CC0 / public domain is accepted; its licence is recorded
        exactly as Commons states it. Returns (mirror or None, whether Commons answered).
        """
        query = urllib.parse.quote(f'intitle:"{title}" "{ARTIST}" filetype:audio')
        url = (
            "https://commons.wikimedia.org/w/api.php?action=query&format=json&generator=search"
            f"&gsrnamespace=6&gsrlimit=6&gsrsearch={query}&prop=imageinfo&iiprop=url|size|mime|extmetadata"
            "&iiextmetadatafilter=LicenseShortName|Artist|LicenseUrl"
        )
        res = subprocess.run(
            ["curl", "-fsS", "-m", "10", "-A", USER_AGENT, url], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        try:
            pages = json.loads(res.stdout).get("query", {}).get("pages", {}).values()
        except Exception:
            logger.warning(f"Wikimedia Commons lookup failed for {title}: {(res.stderr or res.stdout)[:120]}")
            return None, False
        wanted = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
        best = None
        for page in pages:
            info = (page.get("imageinfo") or [{}])[0]
            meta = info.get("extmetadata", {})
            license_name = meta.get("LicenseShortName", {}).get("value", "")
            artist = re.sub(r"<[^>]+>", "", meta.get("Artist", {}).get("value", ""))
            name = re.sub(r"\.(mp3|ogg|oga|opus)$", "", page.get("title", "").replace("File:", ""), flags=re.I)
            # "<Title> (ISRC ...)", "Kevin MacLeod - <Title>", "<Title> by Kevin MacLeod": the full track only
            core = re.sub(r"\(isrc[^)]*\)|kevin macleod|\bby\b|\(macleod, kevin\)", " ", name.lower())
            core = re.sub(r"[^a-z0-9]+", " ", core).strip()
            legal = bool(re.match(r"(?i)^(cc by \d|cc0|public domain)", license_name)) and not re.search(
                r"(?i)-(sa|nc|nd)", license_name
            )
            if core != wanted or ARTIST.lower() not in artist.lower() or not legal:
                continue
            candidate = {
                "url": info.get("url", "").split("?")[0],
                "page": info.get("descriptionurl", ""),
                "size": int(info.get("size") or 0),
                "ext": ".mp3" if info.get("mime") == "audio/mpeg" else ".ogg",
                "license": license_name,
                "license_url": meta.get("LicenseUrl", {}).get("value", ""),
            }
            if candidate["url"] and (best is None or (candidate["ext"] == ".mp3" and best["ext"] != ".mp3")):
                best = candidate
        return best, True

    def download(self, track_id: str, progress: Progress = _no_progress, deadline: Optional[float] = None) -> Dict[str, Any]:
        """
        Download one catalog track: incompetech.com first, then the same recording on Wikimedia
        Commons if incompetech is slow or down. Returns the licence record of the copy actually saved.
        """
        track = CATALOG_BY_ID.get(track_id)
        if not track:
            raise MusicUnavailableError(f"Unknown music track '{track_id}'.")
        failures: List[str] = []

        def remaining() -> float:
            return DOWNLOAD_ATTEMPT_SECONDS if deadline is None else deadline - time.monotonic()

        def finish(part: str, ext: str, source: Dict[str, Any]) -> Dict[str, Any]:
            loudness = _mean_volume_db(["-t", "120", "-i", part])
            if loudness is None:
                os.remove(part)
                raise MusicUnavailableError("the downloaded file is not valid audio")
            filename = f"{track_id}{ext}"
            os.replace(part, os.path.join(self.music_dir, filename))
            for leftover in (f"{track_id}.incompetech.part", f"{track_id}.commons.part"):
                leftover_path = os.path.join(self.music_dir, leftover)
                if os.path.exists(leftover_path):
                    os.remove(leftover_path)
            record = {
                **track, **source, "file": filename, "mean_volume_db": loudness,
                "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            with open(os.path.join(self.music_dir, f"{track_id}.license.json"), "w", encoding="utf-8") as f:
                json.dump(record, f, indent=2)
            logger.info(f"Downloaded music track {track['title']} from {record['source']} ({record['license']})")
            return {**record, "path": os.path.join(self.music_dir, filename)}

        def from_incompetech() -> Dict[str, Any]:
            part = os.path.join(self.music_dir, f"{track_id}.incompetech.part")
            try:
                self._fetch(track["source_url"], part, f"{track['title']} ({SOURCE_NAME})", progress,
                            max_seconds=min(DOWNLOAD_ATTEMPT_SECONDS, remaining()))
            except MusicUnavailableError as e:
                if "too slow" in str(e):
                    # Remember it, so the next tracks go to the mirror first instead of waiting again
                    MusicLibrary._incompetech_slow_until = time.monotonic() + SLOW_SOURCE_MEMORY_SECONDS
                raise
            return finish(part, ".mp3", {})

        def from_commons() -> Dict[str, Any]:
            progress({"stage": "searching", "label": f"{track['title']} (Wikimedia Commons)", "received": 0, "total": 0})
            mirror = self._commons_mirror(track["title"])
            if not mirror:
                raise MusicUnavailableError("no matching file")
            part = os.path.join(self.music_dir, f"{track_id}.commons.part")
            self._fetch(mirror["url"], part, f"{track['title']} (Wikimedia Commons)", progress,
                        total=mirror["size"], max_seconds=min(DOWNLOAD_ATTEMPT_SECONDS, remaining()))
            return finish(part, mirror["ext"], {
                "source": "Wikimedia Commons",
                "source_url": mirror["url"],
                "source_page": mirror["page"],
                "license": mirror["license"],
                "license_url": mirror["license_url"],
                "credit": (
                    f'Music: "{track["title"]}" by {ARTIST}, via Wikimedia Commons, '
                    f'licensed under {mirror["license"]} ({mirror["license_url"]})'
                ),
            })

        # The composer's own site first, the same recording on Wikimedia Commons second -
        # the other way round while incompetech has just proven too slow.
        sources = [(SOURCE_NAME, from_incompetech), ("Wikimedia Commons", from_commons)]
        if time.monotonic() < MusicLibrary._incompetech_slow_until:
            sources.reverse()
        for name, fetch in sources:
            if remaining() < 4:
                failures.append(f"{name}: no time left")
                continue
            try:
                return fetch()
            except MusicUnavailableError as e:
                failures.append(f"{name}: {e}")
                logger.warning(f"Music download {track['title']} from {name} failed: {e}")
        raise MusicUnavailableError("; ".join(failures))

    def acquire(self, track_id: str, progress: Progress = _no_progress) -> Dict[str, Any]:
        """
        Get a usable track on disk within MUSIC_BUDGET_SECONDS. The wanted track is used if it is
        cached or downloads in time; otherwise the closest alternative (same mood, then same
        energy and genre; tracks already on disk first) is used instead of waiting. The returned record has
        "substituted_for" set to the wanted title when an alternative was used.
        Raises MusicUnavailableError (with every source's reason) if nothing could be obtained.
        """
        wanted = CATALOG_BY_ID.get(track_id)
        if not wanted:
            raise MusicUnavailableError(f"Unknown music track '{track_id}'.")
        hit = self.cached(track_id)
        if hit:
            return hit

        deadline = time.monotonic() + MUSIC_BUDGET_SECONDS
        failures: List[str] = []
        try:
            return self.download(track_id, progress, deadline)
        except MusicUnavailableError as e:
            failures.append(f"\"{wanted['title']}\": {e}")

        def closeness(t: Dict[str, Any]) -> int:
            return (
                (0 if t["genre"] == wanted["genre"] else 1)
                + (0 if t["mood"] == wanted["mood"] else 2)
                + (0 if t["energy"] == wanted["energy"] else 1)
            )

        alternatives = sorted((t for t in CATALOG if t["id"] != track_id), key=closeness)
        # An equally good alternative that is already on disk beats any download
        for alt in alternatives:
            hit = self.cached(alt["id"])
            if hit and closeness(alt) <= 1:
                return {**hit, "substituted_for": wanted["title"]}
        for alt in alternatives[:MAX_ALTERNATIVE_DOWNLOADS]:
            if deadline - time.monotonic() < 8:
                break
            try:
                return {**self.download(alt["id"], progress, deadline), "substituted_for": wanted["title"]}
            except MusicUnavailableError as e:
                failures.append(f"\"{alt['title']}\": {e}")
        # Last resort: anything already on disk
        for alt in alternatives:
            hit = self.cached(alt["id"])
            if hit:
                return {**hit, "substituted_for": wanted["title"]}
        raise MusicUnavailableError(
            "No music could be downloaded right now (" + " | ".join(failures)[:600] + "). "
            "Check the internet connection and press Retry, or export without music."
        )

    def ensure_track(self, track_id: str) -> Dict[str, Any]:
        """The track's licence record with its local path, downloading it (no substitution) if needed."""
        return self.cached(track_id) or self.download(track_id)

    def render_clip_music(
        self, track_id: str, source_video: str, start: float, end: float, output_path: str
    ) -> str:
        """
        Render the music bed for one clip as a WAV: looped/cut to the clip length, levelled against
        the clip's speech, faded in and out, and ducked by the speaker's audio. The preview plays
        this file and the export mixes this same file, so both sound the same.
        """
        record = self.ensure_track(track_id)
        duration = round(end - start, 3)
        clip_input = ["-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", source_video]
        speech_db = _mean_volume_db(clip_input)
        if speech_db is None:
            raise MusicUnavailableError("This clip has no audio track to mix music with.")
        gain_db = (speech_db - MUSIC_BELOW_SPEECH_DB) - record["mean_volume_db"]
        detector_gain = max(0.1, min(10 ** ((DUCK_SPEECH_REFERENCE_DB - speech_db) / 20), 16.0))
        fmt = f"aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo"
        fade_out_start = max(0.0, duration - FADE_OUT_SECONDS)
        graph = (
            f"[0:a:0]{fmt}[speech];"
            f"[1:a:0]{fmt},atrim=0:{duration},volume={gain_db:.2f}dB,"
            f"afade=t=in:st=0:d={FADE_IN_SECONDS},afade=t=out:st={fade_out_start:.3f}:d={FADE_OUT_SECONDS}[music];"
            f"[music][speech]{DUCK_FILTER}:level_sc={detector_gain:.3f}[out]"
        )
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        tmp = output_path + ".tmp.wav"
        cmd = [
            "ffmpeg", "-y", "-v", "error", *clip_input,
            "-stream_loop", "-1", "-i", record["path"],
            "-filter_complex", graph, "-map", "[out]", "-t", f"{duration:.3f}",
            "-c:a", "pcm_s16le", tmp
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0 or not os.path.exists(tmp):
            raise MusicUnavailableError(f"FFmpeg could not prepare the music track: {res.stderr.strip()[-300:]}")
        os.replace(tmp, output_path)
        return output_path
