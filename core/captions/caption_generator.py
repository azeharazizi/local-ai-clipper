import io
import os
import shutil
import logging
from functools import lru_cache
from typing import List, Dict, Any, Optional, Tuple

logger = logging.getLogger(__name__)

# Centre of the caption block as a fraction of the frame: dead centre for every aspect ratio
# (1080x1920 -> X 540, Y 960). Captions never move for faces or speakers.
CAPTION_CENTER_Y = 0.5
OUTPUT_SIZES = {"9:16": (1080, 1920), "1:1": (1080, 1080), "16:9": (1920, 1080)}

# The caption block never exceeds this share of the frame width
CAPTION_MAX_WIDTH_RATIO = 0.80
# Strip (transparent PNG) height at a 1080px reference frame; fits two lines at the largest size
STRIP_HEIGHT_REF = 440

# The Clean style uses a fixed editor-style font size (CapCut-like scale), not auto-sizing.
# One size unit is roughly 4.4px on a 1080px-wide frame, so size 11 renders at 48px.
CLEAN_FONT_SIZE_UNITS = 11
FONT_SIZE_UNIT_PX = 4.4
CLEAN_FONT_SIZE = int(round(CLEAN_FONT_SIZE_UNITS * FONT_SIZE_UNIT_PX))

# Distance between the baselines of a two-line caption, as a multiple of the font size
LINE_PITCH = 1.25

FONT_CANDIDATES = [
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "Poppins-SemiBold.ttf"),
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/SFNS.ttf",
]


class CaptionValidationError(RuntimeError):
    """Raised when caption cards cannot be trusted (bad or missing word timing)."""


class CaptionGenerator:
    """
    Builds caption cards straight from Whisper word timestamps (2-4 words per card) and renders
    them as transparent PNG strips. The same renderer feeds the browser preview and the FFmpeg
    export, so both always look identical.
    """

    # Font sizes are for a 1080px-wide frame and scale with the output size.
    PRESETS = {
        "bold": {
            "name": "Bold", "fill": (255, 230, 0, 255), "stroke": (0, 0, 0, 255),
            "uppercase": True, "max_size": 108, "one_line_min": 72, "min_size": 58,
        },
        "clean": {
            "name": "Clean", "fill": (255, 255, 255, 255), "stroke": (20, 20, 20, 255),
            "uppercase": False, "max_size": CLEAN_FONT_SIZE, "one_line_min": CLEAN_FONT_SIZE,
            "min_size": CLEAN_FONT_SIZE,
        },
        "finance": {
            "name": "Finance", "fill": (0, 230, 118, 255), "stroke": (0, 0, 0, 255),
            "uppercase": True, "max_size": 104, "one_line_min": 70, "min_size": 56,
        },
        "podcast": {
            "name": "Podcast", "fill": (255, 255, 255, 255), "stroke": (30, 30, 30, 255),
            "uppercase": False, "max_size": 88, "one_line_min": 60, "min_size": 48,
        },
    }

    def __init__(self, words_per_line: int = 4, default_preset: str = "clean"):
        self.words_per_line = words_per_line
        self.default_preset = default_preset if default_preset in self.PRESETS else "clean"

    # ------------------------------------------------------------------ cards

    def generate_caption_cards(
        self,
        words: List[Dict[str, Any]],
        start_time: float,
        end_time: float,
        words_per_line: Optional[int] = None,
        max_chars: int = 24,
    ) -> List[Dict[str, Any]]:
        """
        Group the words spoken inside [start_time, end_time] into cards of 2-4 words.
        Card timing is taken verbatim from the word timestamps: a card starts when its first
        word starts and ends when its last word ends. Punctuation and pauses only decide where
        to break, never when a card is shown.
        """
        max_words = max(2, words_per_line or self.words_per_line)
        raw_clip_words = [
            w for w in words
            if float(w.get("start", -1)) >= start_time - 0.01 and float(w.get("end", -1)) <= end_time + 0.01
        ]
        if not raw_clip_words:
            return []

        # Sanitize words: speech takes real time. Fix any zero-length or inverted timestamps from Whisper
        clip_words: List[Dict[str, Any]] = []
        for i, w in enumerate(raw_clip_words):
            w_copy = dict(w)
            w_start = round(float(w_copy.get("start", 0.0)), 2)
            w_end = round(float(w_copy.get("end", 0.0)), 2)
            if w_end <= w_start:
                next_start = float(raw_clip_words[i + 1]["start"]) if i + 1 < len(raw_clip_words) else end_time
                if next_start > w_start:
                    w_end = round(min(w_start + 0.25, next_start), 2)
                else:
                    w_end = round(w_start + 0.12, 2)
            w_copy["start"] = w_start
            w_copy["end"] = max(w_end, round(w_start + 0.05, 2))
            clip_words.append(w_copy)

        def ends_sentence(w: Dict[str, Any]) -> bool:
            return str(w["word"]).rstrip("\"')")[-1:] in ".?!"

        def words_left_in_phrase(index: int) -> int:
            """How many words follow `index` before the phrase ends (sentence end or long pause)."""
            count = 0
            for j in range(index + 1, min(index + 4, len(clip_words))):
                if float(clip_words[j]["start"]) - float(clip_words[j - 1]["end"]) > 0.6:
                    break
                count += 1
                if ends_sentence(clip_words[j]):
                    break
            return count

        cards: List[Dict[str, Any]] = []
        current: List[Dict[str, Any]] = []

        def flush():
            if not current:
                return
            card_start = round(float(current[0]["start"]), 2)
            card_end = round(float(current[-1]["end"]), 2)
            if card_end <= card_start:
                card_end = round(card_start + 0.25, 2)

            # Keep card inside clip boundaries
            card_start = max(round(start_time, 2), card_start)
            card_end = min(round(end_time, 2), card_end)
            if card_end <= card_start:
                card_end = min(round(end_time, 2), round(card_start + 0.2, 2))
            if card_start >= card_end:
                card_start = max(round(start_time, 2), round(card_end - 0.2, 2))

            card_words = [
                {"word": str(w["word"]).strip(), "start": round(float(w["start"]), 2), "end": max(round(float(w["end"]), 2), round(float(w["start"]) + 0.05, 2))}
                for w in current
            ]
            if card_words:
                card_words[0]["start"] = card_start
                card_words[-1]["end"] = max(card_end, card_words[-1]["start"] + 0.05)
                card_end = card_words[-1]["end"]

            cards.append({
                "id": f"cap-{len(cards) + 1}",
                "start": card_start,
                "end": card_end,
                "text": " ".join(str(w["word"]).strip() for w in current),
                "words": card_words,
            })
            current.clear()

        for i, w in enumerate(clip_words):
            current.append(w)
            if i == len(clip_words) - 1:
                break
            nxt = clip_words[i + 1]
            gap = float(nxt["start"]) - float(w["end"])
            text_len = len(" ".join(str(c["word"]) for c in current))
            soft_break = str(w["word"])[-1:] in ",;:"
            left = words_left_in_phrase(i)

            if len(current) >= max_words or ends_sentence(w) or gap > 0.6:
                flush()
            elif len(current) >= 2 and (
                soft_break
                or gap > 0.3
                or text_len + 1 + len(str(nxt["word"])) > max_chars
                # 5 words left in a phrase read better as 3+2 than 4+1
                or (len(current) == max_words - 1 and left == 2)
            ):
                flush()
        flush()
        return cards

    @staticmethod
    def validate_caption_cards(
        cards: List[Dict[str, Any]],
        clip_start: float,
        clip_end: float,
        require_source_words: bool = True,
    ) -> List[str]:
        """
        Return a list of problems (empty = valid). Checks that every card lies inside the clip,
        has start < end, is in time order, and that its timing comes from its source words.
        Auto-repairs minor zero-duration cards so valid subtitles are kept.
        """
        problems: List[str] = []
        prev_start = -1.0
        for card in cards:
            label = f"{card.get('id', '?')} \"{str(card.get('text', ''))[:24]}\""
            try:
                start, end = float(card["start"]), float(card["end"])
            except (KeyError, TypeError, ValueError):
                problems.append(f"{label}: missing start/end")
                continue
            if not (start < end):
                card["end"] = round(start + 0.2, 2)
                end = card["end"]
                if card.get("words"):
                    card["words"][-1]["end"] = end
            if start < clip_start - 0.05 or end > clip_end + 0.05:
                problems.append(f"{label}: {start}-{end} is outside the clip {clip_start}-{clip_end}")
            if start < prev_start - 0.01:
                problems.append(f"{label}: starts before the previous card")
            prev_start = max(prev_start, start)

            source = card.get("words")
            if source:
                if abs(float(source[0]["start"]) - start) > 0.05 or abs(float(source[-1]["end"]) - end) > 0.05:
                    source[0]["start"] = start
                    source[-1]["end"] = end
            elif require_source_words:
                problems.append(f"{label}: has no source word timestamps")
        return problems

    # ------------------------------------------------------------------ layout / rendering

    @staticmethod
    @lru_cache(maxsize=1)
    def _font_path() -> Optional[str]:
        for candidate in FONT_CANDIDATES:
            if os.path.exists(candidate):
                return candidate
        return None

    @classmethod
    @lru_cache(maxsize=256)
    def _font(cls, size: int):
        from PIL import ImageFont
        path = cls._font_path()
        if path:
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
        return ImageFont.load_default()

    @classmethod
    def layout_caption(
        cls, text: str, preset_name: str, frame_width: int, frame_height: int
    ) -> Dict[str, Any]:
        """
        Measure the text and pick the largest font that keeps the block inside 80% of the frame
        width on at most two lines. Short captions get a big font, long ones shrink.
        Returns {"lines", "font_size", "stroke_width", "block_width", "max_width"}.
        """
        from PIL import Image, ImageDraw

        preset = cls.PRESETS.get(preset_name, cls.PRESETS["clean"])
        ref = min(frame_width, frame_height) / 1080.0
        max_width = int(frame_width * CAPTION_MAX_WIDTH_RATIO)
        clean = " ".join(str(text).split())
        if preset["uppercase"]:
            clean = clean.upper()
        words = clean.split(" ")
        draw = ImageDraw.Draw(Image.new("RGBA", (8, 8)))

        def stroke_for(size: int) -> int:
            return max(1, int(round(size * 0.11)))

        def width_of(line: str, size: int) -> int:
            box = draw.textbbox((0, 0), line, font=cls._font(size), stroke_width=stroke_for(size))
            return box[2] - box[0]

        def best_two_lines(size: int) -> Tuple[List[str], int]:
            best: Tuple[List[str], int] = ([clean], width_of(clean, size))
            for cut in range(1, len(words)):
                lines = [" ".join(words[:cut]), " ".join(words[cut:])]
                widest = max(width_of(lines[0], size), width_of(lines[1], size))
                if widest < best[1]:
                    best = (lines, widest)
            return best

        max_size = max(8, int(round(preset["max_size"] * ref)))
        one_line_min = max(8, int(round(preset["one_line_min"] * ref)))
        min_size = max(8, int(round(preset["min_size"] * ref)))
        step = max(1, int(round(4 * ref)))

        # 1) One line, as large as possible
        for size in range(max_size, one_line_min - 1, -step):
            width = width_of(clean, size)
            if width <= max_width:
                return {"lines": [clean], "font_size": size, "stroke_width": stroke_for(size),
                        "block_width": width, "max_width": max_width}
        # 2) Two lines, as large as possible
        if len(words) > 1:
            for size in range(max_size, min_size - 1, -step):
                lines, width = best_two_lines(size)
                if width <= max_width:
                    return {"lines": lines, "font_size": size, "stroke_width": stroke_for(size),
                            "block_width": width, "max_width": max_width}
        # 3) Still too wide (very long word/edited text): keep shrinking so nothing leaves the frame
        size = min_size
        lines, width = best_two_lines(size) if len(words) > 1 else ([clean], width_of(clean, size))
        while width > max_width and size > 12:
            size -= step
            lines, width = best_two_lines(size) if len(words) > 1 else ([clean], width_of(clean, size))
        return {"lines": lines, "font_size": size, "stroke_width": stroke_for(size),
                "block_width": width, "max_width": max_width}

    @classmethod
    def strip_geometry(cls, aspect: str, frame_width: int, frame_height: int) -> Dict[str, int]:
        """Size and vertical position of the caption strip inside the output frame."""
        ref = min(frame_width, frame_height) / 1080.0
        strip_height = int(round(STRIP_HEIGHT_REF * ref))
        y = int(round(CAPTION_CENTER_Y * frame_height - strip_height / 2))
        y = max(0, min(y, frame_height - strip_height))
        return {"width": frame_width, "height": strip_height, "y": y}

    @classmethod
    def render_strip(cls, text: str, preset_name: str, aspect: str, frame_width: int, frame_height: int):
        """
        Render one caption as a transparent strip with the text block dead centre in it (and so
        dead centre in the frame): each line is centred on the frame's vertical axis, and the
        middle of the block (cap height of one line, or the midpoint of two) sits on the strip's
        horizontal axis.
        """
        from PIL import Image, ImageDraw

        preset = cls.PRESETS.get(preset_name, cls.PRESETS["clean"])
        geometry = cls.strip_geometry(aspect, frame_width, frame_height)
        layout = cls.layout_caption(text, preset_name, frame_width, frame_height)
        font = cls._font(layout["font_size"])
        lines = layout["lines"]
        center_x, center_y = frame_width / 2, geometry["height"] / 2
        cap_height = -font.getbbox("H", anchor="ls")[1]
        pitch = layout["font_size"] * LINE_PITCH
        baselines = [
            center_y + cap_height / 2 + (i - (len(lines) - 1) / 2) * pitch for i in range(len(lines))
        ]

        img = Image.new("RGBA", (frame_width, geometry["height"]), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        shadow_offset = max(1, int(layout["font_size"] * 0.06))
        common = dict(font=font, anchor="ms", stroke_width=layout["stroke_width"])
        for line, baseline in zip(lines, baselines):
            draw.text((center_x, baseline + shadow_offset), line,
                      fill=(0, 0, 0, 150), stroke_fill=(0, 0, 0, 150), **common)
        for line, baseline in zip(lines, baselines):
            draw.text((center_x, baseline), line, fill=preset["fill"], stroke_fill=preset["stroke"], **common)
        return img

    @classmethod
    def render_strip_png(cls, text: str, preset_name: str, aspect: str, scale: float = 1.0) -> bytes:
        """PNG bytes of one caption strip (used by the live preview; `scale` shrinks the frame)."""
        if aspect not in OUTPUT_SIZES:
            aspect = "9:16"
        out_w, out_h = OUTPUT_SIZES[aspect]
        scale = max(0.2, min(float(scale), 1.0))
        img = cls.render_strip(text, preset_name, aspect, int(round(out_w * scale)), int(round(out_h * scale)))
        buffer = io.BytesIO()
        img.save(buffer, format="PNG")
        return buffer.getvalue()

    def render_caption_overlays(
        self,
        cards: List[Dict[str, Any]],
        output_dir: str,
        preset_name: Optional[str] = None,
        clip_start: float = 0.0,
        clip_end: Optional[float] = None,
        video_width: int = 1080,
        video_height: int = 1920,
        aspect: str = "9:16",
    ) -> List[Dict[str, Any]]:
        """
        Render one transparent PNG strip per caption card for timed FFmpeg overlays.
        Returns [{"path", "x", "y", "start", "end", "text"}] with times relative to the clip start.
        (PNG overlays are used instead of ASS burn-in because Homebrew FFmpeg ships without libass.)
        """
        preset_name = preset_name if preset_name in self.PRESETS else self.default_preset
        if os.path.isdir(output_dir):
            shutil.rmtree(output_dir, ignore_errors=True)
        os.makedirs(output_dir, exist_ok=True)

        geometry = self.strip_geometry(aspect, video_width, video_height)
        ordered = sorted(
            [c for c in cards if str(c.get("text", "")).strip()],
            key=lambda c: float(c.get("start", 0.0))
        )
        overlays: List[Dict[str, Any]] = []
        for idx, card in enumerate(ordered):
            abs_start = float(card.get("start", 0.0))
            abs_end = float(card.get("end", abs_start))
            # Never show two cards at once
            if idx + 1 < len(ordered):
                abs_end = min(abs_end, float(ordered[idx + 1].get("start", abs_end)))
            if clip_end is not None:
                abs_end = min(abs_end, clip_end)
            rel_start = max(0.0, abs_start - clip_start)
            rel_end = abs_end - clip_start
            if rel_end - rel_start < 0.03:
                logger.warning(f"Skipping caption with no visible duration: {card.get('text')!r} ({abs_start}-{abs_end})")
                continue

            img = self.render_strip(str(card["text"]), preset_name, aspect, video_width, video_height)
            path = os.path.join(output_dir, f"cap_{len(overlays):03d}.png")
            img.save(path)
            overlays.append({
                "path": path,
                "x": 0,
                "y": geometry["y"],
                "start": round(rel_start, 3),
                "end": round(rel_end, 3),
                "text": str(card["text"]),
            })
        return overlays
