import io
import os
import re
import logging
from functools import lru_cache
from typing import List, Dict, Any, Tuple

from core.captions.caption_generator import OUTPUT_SIZES

logger = logging.getLogger(__name__)

HOOK_FONT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "Poppins-Bold.ttf")

# --- Timing (seconds from the clip start). The hook is shown once, at the very start.
HOOK_IN = 0.25        # slide + fade in
HOOK_OUT = 0.30       # slide + fade out
HOOK_DURATION = 4.0   # fully gone at this time; captions are hidden until then
# The banner slides in from / out to the left by this share of the frame width
HOOK_SLIDE_RATIO = 0.05

# --- Look, in pixels on a 1080px-wide frame: one white box per line, black bold uppercase text,
# an orange bracket hugging the left side of the block.
FONT_SIZE = 36
MIN_FONT_SIZE = 26
BOX_HEIGHT_RATIO = 1.30     # white box height / font size
BOX_PAD_X_RATIO = 0.32      # padding left and right of the text / font size
LINE_GAP = 4                # gap between the white boxes
MAX_LINES = 3
MAX_BOX_WIDTH_RATIO = 0.78  # widest white box / frame width
BRACKET_COLOR = (238, 152, 58, 255)
BRACKET_STROKE = 7
BRACKET_OFFSET = 25         # bracket's outer left edge sits this far left of the boxes
BRACKET_ARM = 52            # length of the top and bottom arms
BRACKET_MARGIN_Y = 18       # bracket extends this far above and below the boxes
BRACKET_RADIUS = 9
STRIP_HEIGHT_REF = 280      # transparent strip height; fits three lines plus the bracket
SUPERSAMPLE = 2             # drawn at 2x and scaled down for smooth edges


class HookOverlay:
    """
    Opening hook banner (the Gemini candidate's hook, not a caption). Rendered as a transparent
    PNG strip by one renderer for both the browser preview and the FFmpeg export; the animation
    is described by `timing()` so both sides move it with the same numbers.
    """

    @staticmethod
    @lru_cache(maxsize=64)
    def _font(size: int):
        from PIL import ImageFont
        try:
            return ImageFont.truetype(HOOK_FONT_PATH, size)
        except Exception:
            logger.warning(f"Hook font missing at {HOOK_FONT_PATH}; using the default font")
            return ImageFont.load_default()

    @staticmethod
    def timing() -> Dict[str, float]:
        return {
            "in": HOOK_IN,
            "out": HOOK_OUT,
            "out_start": round(HOOK_DURATION - HOOK_OUT, 3),
            "duration": HOOK_DURATION,
            "slide": HOOK_SLIDE_RATIO,
        }

    @classmethod
    def strip_geometry(cls, frame_width: int, frame_height: int) -> Dict[str, int]:
        """Size and vertical position of the hook strip: centred on the frame."""
        ref = min(frame_width, frame_height) / 1080.0
        strip_height = int(round(STRIP_HEIGHT_REF * ref))
        y = int(round(frame_height / 2 - strip_height / 2))
        return {"width": frame_width, "height": strip_height, "y": max(0, y)}

    @classmethod
    def layout(cls, text: str, frame_width: int, frame_height: int) -> Dict[str, Any]:
        """
        Break the hook into at most three uppercase lines, preferring breaks after sentence
        punctuation ("70% SAHAM, 30% CASH!" / "STRATEGI AGRESIF ..."). Long hooks shrink the font.
        """
        ref = min(frame_width, frame_height) / 1080.0
        clean = " ".join(str(text).split()).upper()
        phrases = [p for p in re.split(r"(?<=[:!?.])\s+", clean) if p]

        def wrap(size: int) -> Tuple[List[str], int]:
            font = cls._font(size)
            limit = frame_width * MAX_BOX_WIDTH_RATIO - 2 * size * BOX_PAD_X_RATIO
            lines: List[str] = []
            for phrase in phrases:
                words = phrase.split(" ")
                wrapped: List[str] = []
                current = ""
                for word in words:
                    candidate = f"{current} {word}".strip()
                    if current and font.getlength(candidate) > limit:
                        wrapped.append(current)
                        current = word
                    else:
                        current = candidate
                if current:
                    wrapped.append(current)
                if len(wrapped) == 2:
                    # Balance the two halves instead of leaving one word alone on the second line
                    cuts = [(" ".join(words[:c]), " ".join(words[c:])) for c in range(1, len(words))]
                    wrapped = list(min(cuts, key=lambda pair: max(font.getlength(pair[0]), font.getlength(pair[1]))))
                lines.extend(wrapped)
            # Merge neighbouring short lines while they fit together
            merged: List[str] = []
            for line in lines:
                if merged and font.getlength(f"{merged[-1]} {line}") <= limit and len(lines) > 2:
                    merged[-1] = f"{merged[-1]} {line}"
                else:
                    merged.append(line)
            widest = max((int(round(font.getlength(l))) for l in merged), default=0)
            return merged, widest

        size = max(8, int(round(FONT_SIZE * ref)))
        min_size = max(8, int(round(MIN_FONT_SIZE * ref)))
        lines, widest = wrap(size)
        while len(lines) > MAX_LINES and size > min_size:
            size -= 1
            lines, widest = wrap(size)
        return {"lines": lines[:MAX_LINES], "font_size": size, "text_width": widest}

    @classmethod
    def render_strip(cls, text: str, frame_width: int, frame_height: int):
        """Transparent strip with the banner block centred in it (and so centred in the frame)."""
        from PIL import Image, ImageDraw

        geometry = cls.strip_geometry(frame_width, frame_height)
        layout = cls.layout(text, frame_width, frame_height)
        s = SUPERSAMPLE
        ref = min(frame_width, frame_height) / 1080.0 * s
        size = layout["font_size"] * s
        font = cls._font(size)
        lines = layout["lines"]

        box_h = int(round(size * BOX_HEIGHT_RATIO))
        pad_x = int(round(size * BOX_PAD_X_RATIO))
        gap = int(round(LINE_GAP * ref))
        offset = int(round(BRACKET_OFFSET * ref))
        box_widths = [int(round(font.getlength(line))) + 2 * pad_x for line in lines]
        block_w = offset + max(box_widths, default=0)
        block_h = len(lines) * box_h + (len(lines) - 1) * gap

        canvas_w, canvas_h = frame_width * s, geometry["height"] * s
        img = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        if not lines:
            return img.resize((frame_width, geometry["height"]))
        draw = ImageDraw.Draw(img)
        left = int(round((canvas_w - block_w) / 2))   # bracket's outer left edge
        box_left = left + offset
        top = int(round((canvas_h - block_h) / 2))

        # Orange bracket: the left part of a rounded outline around the block
        margin_y = int(round(BRACKET_MARGIN_Y * ref))
        arm = int(round(BRACKET_ARM * ref))
        outline = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        ImageDraw.Draw(outline).rounded_rectangle(
            (left, top - margin_y, left + arm * 3, top + block_h + margin_y),
            radius=int(round(BRACKET_RADIUS * ref)), outline=BRACKET_COLOR, width=int(round(BRACKET_STROKE * ref)),
        )
        bracket_box = (left, 0, left + arm, canvas_h)
        img.paste(outline.crop(bracket_box), bracket_box)

        cap_height = -font.getbbox("H", anchor="ls")[1]
        for i, (line, box_w) in enumerate(zip(lines, box_widths)):
            y = top + i * (box_h + gap)
            draw.rectangle((box_left, y, box_left + box_w, y + box_h), fill=(255, 255, 255, 255))
            draw.text((box_left + pad_x, y + box_h / 2 + cap_height / 2), line,
                      font=font, anchor="ls", fill=(0, 0, 0, 255))
        return img.resize((frame_width, geometry["height"]), Image.LANCZOS)

    @classmethod
    def render_strip_png(cls, text: str, aspect: str) -> bytes:
        """PNG bytes of the hook strip at export resolution (used by the live preview)."""
        out_w, out_h = OUTPUT_SIZES.get(aspect, OUTPUT_SIZES["9:16"])
        buffer = io.BytesIO()
        cls.render_strip(text, out_w, out_h).save(buffer, format="PNG")
        return buffer.getvalue()

    @classmethod
    def render_export_overlay(cls, text: str, output_path: str, video_width: int, video_height: int) -> Dict[str, Any]:
        """Write the hook strip PNG for the FFmpeg export. Returns the overlay description."""
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        cls.render_strip(text, video_width, video_height).save(output_path)
        geometry = cls.strip_geometry(video_width, video_height)
        return {
            "path": output_path,
            "x": 0,
            "y": geometry["y"],
            "slide_px": int(round(HOOK_SLIDE_RATIO * video_width)),
            **cls.timing(),
        }

    @staticmethod
    def hide_captions_during_hook(overlays: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Captions stay hidden until the hook is completely gone, then continue on their own
        timestamps: cards that end before then are dropped, a card in progress shows its remainder.
        """
        visible: List[Dict[str, Any]] = []
        for overlay in overlays:
            start = max(float(overlay["start"]), HOOK_DURATION)
            if float(overlay["end"]) - start < 0.03:
                continue
            visible.append({**overlay, "start": round(start, 3)})
        return visible
