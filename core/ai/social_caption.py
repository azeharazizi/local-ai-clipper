import os
import re
import time
import asyncio
import logging
from typing import List, Dict, Any

from core.ai.gemini_provider import GeminiProvider

logger = logging.getLogger(__name__)

# Appended verbatim by code to every caption; the model never writes or edits this part.
MANDATORY_FOOTER = (
    "Disclaimer: Konten ini hanya bersifat edukatif dan bukan rekomendasi beli atau jual saham. "
    "Semua keputusan investasi sepenuhnya ada di tangan pembeli. Investasi saham mengandung risiko, "
    "pastikan sudah melakukan riset sendiri sebelum berinvestasi.\n\n"
    "Kalau konten ini bermanfaat, ada lebih banyak lagi yang bisa kamu pelajari. "
    "Daftar kelas edukasi di onboarding.sucorsekuritas.com atau klik link di bio.\n\n"
    "#SucorSekuritas #SahamIndonesia #BEXpertWithSucor #BernardWijaya17"
)

# --- Speed. A caption is one small request, so it goes to the fastest (lite) Gemini model first
# and never waits through the long retry/backoff schedule the viral analysis uses.
CAPTION_MODEL = "gemini-flash-lite-latest"       # override with GEMINI_CAPTION_MODEL
CAPTION_BACKUP_MODELS = ["gemini-3.5-flash-lite"]  # then the model configured in Settings
CAPTION_REQUEST_TIMEOUT_SECONDS = 20.0           # usually ~2s; Gemini sometimes needs 10s+ (API minimum is 10s)
CAPTION_BUDGET_SECONDS = 30.0                    # Generate button: no new attempt is started after this
CAPTION_BACKGROUND_BUDGET_SECONDS = 60.0         # end of the pipeline: patient enough to try every model

CAPTION_SYSTEM_INSTRUCTION = """Kamu copywriter akun edukasi saham Indonesia. Tulis caption IG Reels/TikTok/Shorts untuk satu clip.
- Pakai HANYA isi TRANSCRIPT. Jangan mengarang fakta, angka, nama saham, nama orang, prediksi, atau rekomendasi beli/jual.
- Kalau menyebut angka atau nama, tulis persis seperti di transcript; jangan dibulatkan atau diganti ("10 triliunan" bukan "belasan triliun").
- Bahasa Indonesia conversational dan natural, 1-3 emoji. Tanpa hashtag, tanpa disclaimer.
- Kalimat pembuka harus kalimat baru yang memancing penasaran dari isi transcript; jangan menyalin HOOK.
Contoh style: "AI booming, tapi saham yang kecipratan cuannya ternyata bisa dari komoditas Indonesia?! 🤖🔥 Dari kebutuhan energi, lahan, infrastruktur sampai batu bara, nikel, dan copper. Kalau tren AI terus berkembang, sektor mana yang paling menarik buat kamu pantau? 👇"
Balas JSON: {"hook": "kalimat pembuka yang bikin berhenti scroll", "paragraphs": ["1-2 paragraf singkat poin utama clip"], "question": "pertanyaan pemancing komentar, atau kosong kalau tidak relevan"}"""

CAPTION_USER_PROMPT = """JUDUL VIDEO: {title}
HOOK: {hook}
TRANSCRIPT:
{clip}"""


def _words_text(words: List[Dict[str, Any]], start: float, end: float) -> str:
    return " ".join(
        str(w.get("word", "")).strip()
        for w in words
        if float(w.get("start", -1)) >= start - 0.01 and float(w.get("end", -1)) <= end + 0.01
    ).strip()


def _clean(text: Any) -> str:
    """One tidy paragraph: no hashtags, no disclaimer the model added on its own."""
    text = re.sub(r"#\w+", "", str(text or ""))
    lines = [l.strip() for l in text.splitlines() if l.strip() and not l.strip().lower().startswith("disclaimer")]
    return re.sub(r"[ \t]{2,}", " ", " ".join(lines)).strip().strip('"').strip()


def assemble_caption(hook: str, paragraphs: List[str], question: str) -> str:
    """Hook, body, closing question, then the mandatory footer exactly as written."""
    parts = [_clean(hook)] + [_clean(p) for p in paragraphs[:2]] + [_clean(question)]
    return "\n\n".join([p for p in parts if p] + [MANDATORY_FOOTER])


class SocialCaptionWriter(GeminiProvider):
    """
    Writes the post caption for one clip with the existing Gemini key. Built for latency: only the
    clip's own transcript, hook and title are sent, to the fastest model, with one attempt per
    model instead of the analysis pipeline's retry/backoff.
    """

    def _models(self) -> List[str]:
        chain = [os.getenv("GEMINI_CAPTION_MODEL", "").strip() or CAPTION_MODEL, *CAPTION_BACKUP_MODELS, self.model]
        return list(dict.fromkeys(m for m in chain if m))

    def _generate_once(self, model: str, user_prompt: str, timeout: float = CAPTION_REQUEST_TIMEOUT_SECONDS) -> str:
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=self.api_key, http_options=types.HttpOptions(timeout=int(timeout * 1000)))
        response = client.models.generate_content(
            model=model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=CAPTION_SYSTEM_INSTRUCTION,
                response_mime_type="application/json",
                temperature=0.7,
                max_output_tokens=800,
            )
        )
        return response.text or ""

    async def write_caption(
        self,
        words: List[Dict[str, Any]],
        start: float,
        end: float,
        hook: str,
        title: str = "",
        budget: float = CAPTION_BUDGET_SECONDS,
    ) -> str:
        if not self.api_key:
            raise ValueError("Gemini API key is missing. Please configure it in .env or Settings.")
        clip_text = _words_text(words, start, end)
        if not clip_text:
            raise ValueError("This clip has no transcript, so a caption cannot be written for it.")
        prompt = CAPTION_USER_PROMPT.format(title=title or "-", hook=hook or "-", clip=clip_text)

        started = time.monotonic()
        last_error = ""
        for model in self._models():
            if last_error and time.monotonic() - started > budget:
                break
            try:
                raw = await asyncio.to_thread(self._generate_once, model, prompt)
                data = self._repair_json(raw)
                if isinstance(data, list) and data:
                    data = data[0]
                if not isinstance(data, dict) or not str(data.get("hook", "")).strip():
                    raise RuntimeError("Gemini returned no usable caption")
            except Exception as e:
                last_error = self._short_error(e)
                if "API_KEY_INVALID" in str(e) or "API key not valid" in str(e):
                    raise ValueError("Gemini API key is invalid. Update it in Settings.")
                logger.warning(f"Caption: {model} failed after {time.monotonic() - started:.1f}s ({last_error[:120]}); trying the next model")
                continue

            self.last_model_used = model
            logger.info(f"Caption written by {model} in {time.monotonic() - started:.1f}s")
            paragraphs = data.get("paragraphs") or []
            if isinstance(paragraphs, str):
                paragraphs = [paragraphs]
            return assemble_caption(data["hook"], [str(p) for p in paragraphs], data.get("question", ""))

        raise RuntimeError(f"Gemini could not write the caption right now ({last_error}). Please try again.")
