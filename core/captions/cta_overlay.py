import io
import os
import logging
from functools import lru_cache
from typing import Dict, Any

from core.captions.caption_generator import OUTPUT_SIZES
from core.captions.hook_overlay import HOOK_DURATION

logger = logging.getLogger(__name__)

FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")

# --- Text
CTA_LINES = ["DAFTAR SEKARANG DI", "ONBOARDING.SUCORSEKURITAS.COM"]
CTA_SOURCE = "Source: Sucor Sekuritas on YouTube"

# --- Timing: appears the moment the opening hook is gone and stays until the clip ends
CTA_FADE = 0.25

# --- Look. The strip starts at this share of the frame height (lower-left third);
# everything else is in pixels on a 1080px-wide frame, measured from the strip's top-left.
STRIP_TOP_RATIO = 0.72
STRIP_HEIGHT_REF = 200
BAR_COLOR = (226, 35, 40, 255)
BAR_X, BAR_WIDTH, BAR_TOP, BAR_BOTTOM = 112, 20, 24, 94
TEXT_X = 148
TEXT_SIZE = 36
TEXT_CENTERS_Y = [42, 76]       # vertical centre of each CTA line
SOURCE_X = 125
SOURCE_SIZE = 35
SOURCE_CENTER_Y = 150
SOURCE_COLOR = (226, 226, 226, 220)
SHADOW_ALPHA = 110
SUPERSAMPLE = 2


class CtaOverlay:
    """
    Lower-third call to action: red bar + two bold white lines, with a lighter source credit
    below. One renderer feeds both the browser preview and the FFmpeg export.
    """

    @staticmethod
    @lru_cache(maxsize=16)
    def _font(name: str, size: int):
        from PIL import ImageFont
        try:
            return ImageFont.truetype(os.path.join(FONT_DIR, name), size)
        except Exception:
            logger.warning(f"CTA font {name} is missing; using the default font")
            return ImageFont.load_default()

    @staticmethod
    def timing(has_hook: bool = True) -> Dict[str, float]:
        return {"start": HOOK_DURATION if has_hook else 0.0, "fade": CTA_FADE}

    @classmethod
    def strip_geometry(cls, frame_width: int, frame_height: int) -> Dict[str, int]:
        ref = min(frame_width, frame_height) / 1080.0
        strip_height = int(round(STRIP_HEIGHT_REF * ref))
        y = min(int(round(STRIP_TOP_RATIO * frame_height)), frame_height - strip_height)
        return {"width": frame_width, "height": strip_height, "y": y}

    @classmethod
    def render_strip(cls, frame_width: int, frame_height: int):
        from PIL import Image, ImageDraw, ImageFilter

        geometry = cls.strip_geometry(frame_width, frame_height)
        k = min(frame_width, frame_height) / 1080.0 * SUPERSAMPLE
        size = (frame_width * SUPERSAMPLE, geometry["height"] * SUPERSAMPLE)
        bold = cls._font("Poppins-Bold.ttf", int(round(TEXT_SIZE * k)))
        regular = cls._font("Poppins-Regular.ttf", int(round(SOURCE_SIZE * k)))

        def draw_text(draw, fill_main, fill_source):
            for line, center_y in zip(CTA_LINES, TEXT_CENTERS_Y):
                baseline = center_y * k - bold.getbbox("H", anchor="ls")[1] / 2
                draw.text((TEXT_X * k, baseline), line, font=bold, anchor="ls", fill=fill_main)
            baseline = SOURCE_CENTER_Y * k - regular.getbbox("H", anchor="ls")[1] / 2
            draw.text((SOURCE_X * k, baseline), CTA_SOURCE, font=regular, anchor="ls", fill=fill_source)

        # Soft shadow so the white text stays readable on bright footage
        shadow = Image.new("RGBA", size, (0, 0, 0, 0))
        draw_text(ImageDraw.Draw(shadow), (0, 0, 0, SHADOW_ALPHA), (0, 0, 0, SHADOW_ALPHA))
        img = shadow.filter(ImageFilter.GaussianBlur(3 * k))

        draw = ImageDraw.Draw(img)
        draw.rectangle((BAR_X * k, BAR_TOP * k, (BAR_X + BAR_WIDTH) * k, BAR_BOTTOM * k), fill=BAR_COLOR)
        text = Image.new("RGBA", size, (0, 0, 0, 0))
        draw_text(ImageDraw.Draw(text), (255, 255, 255, 255), SOURCE_COLOR)
        img.alpha_composite(text)
        return img.resize((frame_width, geometry["height"]), Image.LANCZOS)

    @classmethod
    def render_strip_png(cls, aspect: str) -> bytes:
        """PNG bytes of the CTA strip at export resolution (used by the live preview)."""
        out_w, out_h = OUTPUT_SIZES.get(aspect, OUTPUT_SIZES["9:16"])
        buffer = io.BytesIO()
        cls.render_strip(out_w, out_h).save(buffer, format="PNG")
        return buffer.getvalue()

    @classmethod
    def render_export_overlay(
        cls, output_path: str, video_width: int, video_height: int, has_hook: bool = True
    ) -> Dict[str, Any]:
        """Write the CTA strip PNG for the FFmpeg export. Returns the overlay description."""
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        cls.render_strip(video_width, video_height).save(output_path)
        geometry = cls.strip_geometry(video_width, video_height)
        return {"path": output_path, "x": 0, "y": geometry["y"], **cls.timing(has_hook)}
