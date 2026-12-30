import os
import json
import re
import time
import asyncio
import hashlib
from typing import List, Dict, Any, Optional, Callable, Awaitable
import logging

from core.ai.provider import AIProvider, ClipCandidate, ViralScoreBreakdown
from core.viral.prompts import SYSTEM_INSTRUCTION, USER_ANALYSIS_PROMPT_TEMPLATE, PROMPT_VERSION
from core.viral.alignment import ground_clip

logger = logging.getLogger(__name__)

DEFAULT_INSTRUCTIONS = (
    "Indonesian finance / stock market / trading content. Prioritize cuan, loss, buy/sell calls, "
    "predictions, controversy and emotional reactions over explanations."
)


class GeminiProvider(AIProvider):
    """
    Google Gemini implementation of AIProvider.
    Optimized for short-form viral detection, live trading, and Apple Silicon fanless workflow.
    """

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None, cache_dir: Optional[str] = None):
        if not api_key and not os.getenv("GEMINI_API_KEY"):
            try:
                from dotenv import load_dotenv
                load_dotenv()
            except ImportError:
                pass
        self.api_key = api_key or os.getenv("GEMINI_API_KEY", "").strip()
        self.model = model or os.getenv("GEMINI_MODEL", "gemini-3.5-flash").strip()
        self.last_model_used: Optional[str] = None
        self.cache_dir = cache_dir or os.path.join(os.getcwd(), "storage", "ai_cache")
        os.makedirs(self.cache_dir, exist_ok=True)

    def _get_cache_key(self, transcript_str: str, custom_instructions: str, model: str) -> str:
        payload = f"{transcript_str}|{custom_instructions}|{PROMPT_VERSION}|{model}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _get_cached_result(self, cache_key: str) -> Optional[List[ClipCandidate]]:
        cache_path = os.path.join(self.cache_dir, f"{cache_key}.json")
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return [ClipCandidate(**item) for item in data]
            except Exception as e:
                logger.warning(f"Failed to read cache {cache_key}: {e}")
        return None

    def _save_cache_result(self, cache_key: str, candidates: List[ClipCandidate]):
        cache_path = os.path.join(self.cache_dir, f"{cache_key}.json")
        try:
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump([c.model_dump() for c in candidates], f, indent=2)
        except Exception as e:
            logger.warning(f"Failed to save cache {cache_key}: {e}")

    async def test_connection(self) -> Dict[str, Any]:
        """Test API key connection against Gemini API."""
        if not self.api_key:
            return {"success": False, "error": "Gemini API key is not configured. Please enter your key in Settings."}

        try:
            # First try google-genai SDK
            try:
                from google import genai
                client = genai.Client(api_key=self.api_key)
                response = client.models.generate_content(
                    model=self.model,
                    contents="Say 'connected' in one word."
                )
                text = response.text or ""
                return {"success": True, "model": self.model, "response": text.strip()}
            except ImportError:
                # Fallback to google-generativeai
                import google.generativeai as genai_legacy
                genai_legacy.configure(api_key=self.api_key)
                model = genai_legacy.GenerativeModel(self.model)
                response = model.generate_content("Say 'connected' in one word.")
                return {"success": True, "model": self.model, "response": response.text.strip()}
        except Exception as e:
            error_str = str(e)
            if "API_KEY_INVALID" in error_str or "api_key" in error_str.lower() or "400" in error_str:
                return {"success": False, "error": "Gemini API key is invalid."}
            elif "RESOURCE_EXHAUSTED" in error_str or "429" in error_str:
                return {"success": False, "error": "Gemini rate limit exceeded. Please wait a moment and try again."}
            elif "NOT_FOUND" in error_str or "404" in error_str:
                return {"success": False, "error": f"Configured Gemini model '{self.model}' is not available for this key."}
            return {"success": False, "error": f"Failed to connect to Gemini: {error_str}"}

    def _clean_json_text(self, text: str) -> str:
        """Strip markdown fences and whitespace from raw model response."""
        text = text.strip()
        if text.startswith("```"):
            text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
            text = re.sub(r"\n?```$", "", text)
        return text.strip()

    def _repair_json(self, raw_text: str) -> Any:
        """Attempt multiple parsing strategies for structured JSON."""
        cleaned = self._clean_json_text(raw_text)
        try:
            return json.loads(cleaned)
        except Exception:
            pass

        # Match outer brackets [ ... ]
        array_match = re.search(r"\[[\s\S]*\]", cleaned)
        if array_match:
            try:
                return json.loads(array_match.group(0))
            except Exception:
                pass

        # Try repairing trailing commas or unbalanced brackets
        fixed = re.sub(r",\s*]", "]", cleaned)
        fixed = re.sub(r",\s*}", "}", fixed)
        try:
            return json.loads(fixed)
        except Exception as e:
            raise ValueError(f"Could not parse valid JSON from Gemini output: {e}\nRaw: {raw_text[:300]}")

    def _calculate_score(self, breakdown: Optional[ViralScoreBreakdown], raw_score: int) -> int:
        if not breakdown:
            return min(100, max(0, raw_score))
        weighted = (
            breakdown.hook_strength * 0.20 +
            breakdown.curiosity * 0.15 +
            breakdown.money_cuan * 0.15 +
            breakdown.tension * 0.15 +
            breakdown.surprise * 0.10 +
            breakdown.emotion * 0.10 +
            breakdown.debate_potential * 0.10 +
            breakdown.payoff * 0.05
        )
        return int(round(weighted))

    # Transient errors worth retrying (overload, rate limit, server/network hiccups)
    RETRYABLE_MARKERS = (
        "503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "500", "INTERNAL", "504",
        "DEADLINE_EXCEEDED", "high demand", "overloaded", "timed out", "timeout",
        "Connection", "disconnected"
    )

    def _generate_once(self, model: str, user_prompt: str) -> str:
        """Single blocking Gemini request. Returns the raw text response."""
        try:
            from google import genai
            from google.genai import types
            client = genai.Client(
                api_key=self.api_key,
                http_options=types.HttpOptions(timeout=int(os.getenv("GEMINI_REQUEST_TIMEOUT_SECONDS", "120")) * 1000)
            )
            response = client.models.generate_content(
                model=model,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_INSTRUCTION,
                    response_mime_type="application/json",
                    temperature=0.2
                )
            )
            return response.text or ""
        except ImportError:
            import google.generativeai as genai_legacy
            genai_legacy.configure(api_key=self.api_key)
            g_model = genai_legacy.GenerativeModel(
                model_name=model,
                system_instruction=SYSTEM_INSTRUCTION
            )
            response = g_model.generate_content(
                user_prompt,
                generation_config={"response_mime_type": "application/json", "temperature": 0.2}
            )
            return response.text or ""

    @staticmethod
    def _short_error(err: Exception) -> str:
        text = " ".join(str(err).split())
        match = re.search(r"'message': '([^']+)'", text)
        code = re.match(r"(\d{3} [A-Z_]+)", text)
        if match:
            message = match.group(1).rstrip(".")
            return f"{code.group(1)}: {message}" if code else message
        return text[:300].rstrip(".")

    async def _generate_with_retry(
        self,
        primary_model: str,
        user_prompt: str,
        status_callback: Optional[Callable[[str], Awaitable[None]]] = None
    ) -> str:
        """
        Call Gemini with exponential backoff on transient errors (503 high demand, 429, ...).
        If the configured model stays unavailable, try the Gemini fallback models from
        GEMINI_FALLBACK_MODELS. Raises a clear error when everything fails; never fabricates output.
        """
        max_attempts = max(1, int(os.getenv("GEMINI_MAX_RETRIES", "5")))
        base_delay = float(os.getenv("GEMINI_RETRY_BASE_SECONDS", "2"))
        fallbacks = [
            m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-flash-latest,gemini-flash-lite-latest").split(",")
            if m.strip() and m.strip() != primary_model
        ]
        # (model, attempts): full retry budget on the configured model, 2 tries per fallback
        plan = [(primary_model, max_attempts)] + [(m, 2) for m in fallbacks]

        async def notify(message: str):
            logger.warning(message)
            if status_callback:
                try:
                    await status_callback(message)
                except Exception:
                    pass

        # Overloaded models sometimes hang until the request timeout instead of failing fast,
        # so also cap the total time spent on one model before moving on.
        model_budget = float(os.getenv("GEMINI_RETRY_BUDGET_SECONDS", "150"))

        last_error = ""
        total_attempts = 0
        for model_idx, (model_name, attempts) in enumerate(plan):
            is_fallback = model_idx > 0
            if is_fallback:
                await notify(f"Gemini: {primary_model} unavailable, trying fallback model {model_name}...")
            model_started = time.monotonic()
            for attempt in range(1, attempts + 1):
                total_attempts += 1
                try:
                    raw = await asyncio.to_thread(self._generate_once, model_name, user_prompt)
                    if not raw.strip():
                        raise RuntimeError("500 INTERNAL: Gemini returned an empty response")
                    self.last_model_used = model_name
                    if is_fallback:
                        await notify(f"Gemini analysis completed with fallback model {model_name} ({primary_model} was unavailable).")
                    elif attempt > 1:
                        logger.info(f"Gemini analysis succeeded with {model_name} on attempt {attempt}.")
                    return raw
                except Exception as e:
                    err_msg = str(e)
                    last_error = self._short_error(e)
                    if "API_KEY_INVALID" in err_msg or "API key not valid" in err_msg:
                        raise ValueError("Gemini API key is invalid. Update it in Settings.")
                    if "PERMISSION_DENIED" in err_msg or "403" in err_msg:
                        raise ValueError(f"Gemini rejected the request (permission denied): {last_error}")
                    if "NOT_FOUND" in err_msg or "404" in err_msg:
                        if is_fallback:
                            break  # this fallback is not available for the key; try the next one
                        raise ValueError(f"Gemini model '{model_name}' is not available for this API key. Pick another model in Settings.")
                    if not any(marker in err_msg for marker in self.RETRYABLE_MARKERS):
                        raise RuntimeError(f"Gemini API request failed: {last_error}")
                    if time.monotonic() - model_started > model_budget:
                        break
                    if attempt < attempts:
                        delay = min(base_delay * (2 ** (attempt - 1)), 30.0)
                        await notify(
                            f"Gemini busy ({last_error[:80]}). Retry {attempt}/{attempts - 1} on {model_name} in {delay:.0f}s..."
                        )
                        await asyncio.sleep(delay)

        raise RuntimeError(
            f"Gemini is still unavailable after {total_attempts} attempts "
            f"(models tried: {', '.join(m for m, _ in plan)}). Last error: {last_error}. "
            "Please retry in a few minutes or choose another Gemini model in Settings."
        )

    @staticmethod
    def _format_transcript(transcript_data: Dict[str, Any]) -> str:
        """Transcript as prompt text: one "[start - end] text" line per segment."""
        segments = transcript_data.get("segments", [])
        if not segments and "text" in transcript_data:
            return transcript_data["text"]
        lines = []
        for seg in segments:
            start = seg.get("start", 0.0)
            end = seg.get("end", 0.0)
            text = seg.get("text", "").strip()
            lines.append(f"[{start:.2f} - {end:.2f}] {text}")
        return "\n".join(lines)

    def cache_path_for_transcript(self, transcript_data: Dict[str, Any]) -> str:
        """Where the analysis of this transcript is cached under the current model/prompt (used for cleanup)."""
        key = self._get_cache_key(self._format_transcript(transcript_data), DEFAULT_INSTRUCTIONS, self.model)
        return os.path.join(self.cache_dir, f"{key}.json")

    async def analyze_viral_clips(
        self,
        transcript_data: Dict[str, Any],
        model: Optional[str] = None,
        custom_instructions: Optional[str] = None,
        status_callback: Optional[Callable[[str], Awaitable[None]]] = None
    ) -> List[ClipCandidate]:
        if not self.api_key:
            raise ValueError("Gemini API key is missing. Please configure it in .env or Settings.")

        active_model = model or self.model
        instructions = custom_instructions or DEFAULT_INSTRUCTIONS
        transcript_text = self._format_transcript(transcript_data)

        # Check cache
        cache_key = self._get_cache_key(transcript_text, instructions, active_model)
        cached = self._get_cached_result(cache_key)
        if cached:
            logger.info("Returning cached viral analysis candidates.")
            return cached

        user_prompt = USER_ANALYSIS_PROMPT_TEMPLATE.format(
            transcript_text=transcript_text,
            custom_instructions=instructions
        )

        # Invoke Gemini API (with retry/backoff; raises a clear error if it keeps failing)
        raw_output = await self._generate_with_retry(active_model, user_prompt, status_callback)

        parsed_data = self._repair_json(raw_output)
        if not isinstance(parsed_data, list):
            if isinstance(parsed_data, dict) and "clips" in parsed_data:
                parsed_data = parsed_data["clips"]
            else:
                raise ValueError("Gemini did not return a valid list of candidate clips.")

        # Ground every proposed clip in the real transcript: timestamps are snapped onto word
        # timestamps, the start is moved onto the quoted hook line, and the quotes are replaced by
        # the words actually spoken. Clips that cannot be grounded are dropped, never patched up.
        words = transcript_data.get("words", [])
        candidates: List[ClipCandidate] = []
        dropped = 0
        for idx, item in enumerate(parsed_data):
            try:
                grounded = ground_clip(
                    words,
                    float(item.get("start", 0.0)),
                    float(item.get("end", 0.0)),
                    str(item.get("opening_sentence", "")),
                    str(item.get("closing_sentence", "")),
                )
                if not grounded:
                    dropped += 1
                    logger.warning(
                        f"Dropping Gemini clip {idx + 1}: could not be grounded in the transcript "
                        f"(start={item.get('start')}, end={item.get('end')})."
                    )
                    continue

                breakdown_dict = item.get("score_breakdown")
                breakdown = ViralScoreBreakdown(**breakdown_dict) if breakdown_dict else None
                computed_score = self._calculate_score(breakdown, int(item.get("viral_score", 70)))

                cand = ClipCandidate(
                    id=f"clip-{idx+1}",
                    start=grounded["start"],
                    end=grounded["end"],
                    duration=grounded["duration"],
                    category=str(item.get("category", "STORY")).upper(),
                    hook=str(item.get("hook", "Must-watch moment")),
                    opening_sentence=grounded["opening_sentence"],
                    closing_sentence=grounded["closing_sentence"],
                    viral_score=computed_score,
                    score_breakdown=breakdown,
                    reason=str(item.get("why_stop_scrolling") or item.get("reason") or ""),
                    comment_potential=str(item.get("comment_potential", "")),
                    text_overlay=str(item.get("text_overlay", "")),
                    short_caption=str(item.get("short_caption", "")),
                    opening_verified=grounded["opening_verified"],
                    closing_verified=grounded["closing_verified"],
                )
                candidates.append(cand)
            except Exception as parse_err:
                dropped += 1
                logger.warning(f"Skipping malformed clip item {idx}: {parse_err}")

        if not candidates:
            raise ValueError("Gemini returned no clip that could be matched to the transcript (20-60s, real timestamps).")

        # Rank by viral score, then drop clips that overlap a better one
        candidates.sort(key=lambda x: x.viral_score, reverse=True)
        selected: List[ClipCandidate] = []
        for cand in candidates:
            overlaps = any(
                min(cand.end, kept.end) - max(cand.start, kept.start) > 0.3 * min(cand.duration, kept.duration)
                for kept in selected
            )
            if not overlaps:
                selected.append(cand)

        # Top 5 viral clips, UI must clearly identify MUST POST FIRST (#1)
        top_candidates = selected[:5]
        top_candidates[0].must_post_first = True

        verified = sum(1 for c in top_candidates if c.opening_verified)
        logger.info(
            f"Gemini viral analysis ({self.last_model_used}): {len(parsed_data)} proposed, {dropped} dropped, "
            f"{len(top_candidates)} kept; opening quote found verbatim in {verified}/{len(top_candidates)}."
        )

        # Cache the result
        self._save_cache_result(cache_key, top_candidates)
        return top_candidates
