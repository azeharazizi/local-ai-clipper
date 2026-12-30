import os
import json
import time
import asyncio
import logging
from typing import Optional

from sqlalchemy.orm import Session
from apps.api.database import SessionLocal, Project, Transcript, ClipCandidateModel
from apps.api.sse_manager import sse_manager
from core.ingestion.downloader import MediaIngestion
from core.transcription.whisper_engine import LocalTranscriptionEngine, get_whisper_settings
from core.ai.gemini_provider import GeminiProvider
from core.ai.social_caption import SocialCaptionWriter, CAPTION_BACKGROUND_BUDGET_SECONDS
from core.face_tracking.tracker import FaceTracker
from core.cropping.cropper import SmartCropper
from core.captions.caption_generator import CaptionGenerator, CaptionValidationError
from core.face_tracking.tracker import TRACKER_VERSION
from core.transcription.audio_activity import load_speech_envelope, speech_mask

logger = logging.getLogger(__name__)

class SequentialPipelineQueue:
    """
    Sequential processing queue optimized for MacBook Air M1 fanless thermal management.
    Runs one heavy job at a time to prevent CPU throttling.
    """

    def __init__(self):
        self._queue = asyncio.Queue()
        self._worker_task: Optional[asyncio.Task] = None
        self._ingestion = MediaIngestion()
        self._transcriber = LocalTranscriptionEngine()
        self._tracker = FaceTracker()
        self._cropper = SmartCropper()
        self._captioner = CaptionGenerator()

    def start_worker(self):
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._worker_loop())

    async def _worker_loop(self):
        while True:
            job_data = await self._queue.get()
            try:
                await self._process_pipeline(job_data)
            except Exception as e:
                logger.error(f"Error in pipeline job {job_data.get('project_id')}: {e}", exc_info=True)
            finally:
                self._queue.task_done()

    @staticmethod
    def audio_path_for(project_id: str) -> str:
        return os.path.join(os.getcwd(), "storage", "audio", f"{project_id}.wav")

    def _speech_mask(self, project_id: str):
        """Speech-activity mask of the project's audio (None when the audio file is not available)."""
        path = self.audio_path_for(project_id)
        if not os.path.exists(path):
            return None
        try:
            return speech_mask(load_speech_envelope(path))
        except Exception as e:
            logger.warning(f"Could not compute speech activity for {project_id}: {e}")
            return None

    def _analyse_clip(self, project_id: str, video_path: str, start: float, end: float, words, mask):
        """Active-speaker analysis for one clip, cached on disk (keyed by clip range + tracker version)."""
        cache_dir = os.path.join(os.getcwd(), "storage", "tracking_cache")
        os.makedirs(cache_dir, exist_ok=True)
        cache_path = os.path.join(cache_dir, f"{project_id}_{start:.2f}_{end:.2f}_v{TRACKER_VERSION}.json")
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        analysis = self._tracker.track_clip_segment(video_path, start, end, speech_mask=mask, words=words)
        try:
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump(analysis, f)
        except Exception as e:
            logger.warning(f"Could not cache tracking result: {e}")
        return analysis

    def build_crop_keyframes(self, project_id: str, video_path: str, start: float, end: float, words=None, mask=None):
        """
        AI crop path (active speaker + smooth camera) for one clip. Blocking: call via asyncio.to_thread.
        Returns (keyframes, stats). Falls back to a centred crop only when no face can be tracked.
        """
        if mask is None:
            mask = self._speech_mask(project_id)
        clip_words = [w for w in (words or []) if w["end"] >= start - 1.0 and w["start"] <= end + 1.0]
        analysis = self._analyse_clip(project_id, video_path, start, end, clip_words, mask)
        keyframes = self._cropper.build_keyframes(analysis, start, end)
        stats = dict(analysis.get("stats", {}))
        stats["keyframes"] = len(keyframes)
        logger.info(f"Active-speaker crop for {project_id} [{start:.2f}-{end:.2f}]: {stats}")
        return keyframes, stats

    def build_caption_cards(self, words, start: float, end: float):
        """Caption cards from word timestamps, validated. Auto-heals minor Whisper anomalies."""
        cards = self._captioner.generate_caption_cards(words, start, end)
        if not cards:
            raise CaptionValidationError(
                f"No word timestamps found between {start:.2f}s and {end:.2f}s, so captions cannot be generated."
            )
        problems = self._captioner.validate_caption_cards(cards, start, end)
        if problems:
            logger.warning(f"Caption timing warnings for clip {start:.2f}-{end:.2f}s: {'; '.join(problems[:5])}")
            fatal = [p for p in problems if "missing start/end" in p or "outside the clip" in p]
            if fatal:
                raise CaptionValidationError(
                    f"Caption timing validation failed for clip {start:.2f}-{end:.2f}s: " + "; ".join(fatal[:5])
                )
        return cards

    async def write_social_captions(self, db: Session, project: Project, words, api_key: Optional[str] = None):
        """
        Write the AI post caption for every clip of the project (YouTube and local uploads alike),
        from the clip transcript, hook and title already in the database. A failure never fails
        the project: the real error is logged and stored on the clip so the UI can show it.
        """
        clips = db.query(ClipCandidateModel).filter(ClipCandidateModel.project_id == project.id).all()
        pending = [c for c in clips if not (c.social_caption or "").strip()]
        if not pending:
            return
        writer = SocialCaptionWriter(api_key=api_key)
        results = await asyncio.gather(
            *[
                writer.write_caption(
                    words, c.start_time, c.end_time, c.hook or "", project.title or "",
                    budget=CAPTION_BACKGROUND_BUDGET_SECONDS
                )
                for c in pending
            ],
            return_exceptions=True
        )
        for clip, result in zip(pending, results):
            if isinstance(result, Exception):
                logger.error(f"Caption generation failed for {clip.id}: {result}")
                clip.social_caption_error = str(result)[-400:]
            else:
                clip.social_caption = result
                clip.social_caption_error = ""
        db.commit()
        failed = sum(1 for r in results if isinstance(r, Exception))
        logger.info(f"Post captions for {project.id}: {len(results) - failed} written, {failed} failed.")

    async def enqueue_project(self, project_id: str, custom_gemini_key: Optional[str] = None):
        self.start_worker()
        await self._queue.put({"project_id": project_id, "api_key": custom_gemini_key})

    async def _process_pipeline(self, job: dict):
        project_id = job["project_id"]
        custom_key = job.get("api_key")

        db: Session = SessionLocal()
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            db.close()
            return

        try:
            # Fresh run (also used by Retry): clear any previous failure
            project.status = "processing"
            project.error_message = None
            db.commit()

            # 1. DOWNLOADING (if YouTube)
            if project.source_type == "youtube" and not os.path.exists(project.file_path):
                project.stage = "Downloading"
                project.job_state = "DOWNLOADING"
                project.progress = 10.0
                db.commit()
                await sse_manager.broadcast(project_id, "Downloading", 10.0, "Starting YouTube download...")

                loop = asyncio.get_running_loop()
                last_db_time = 0.0

                def on_download_progress(percent_done: float, status_msg: str):
                    nonlocal last_db_time
                    now = time.time()
                    overall_progress = round(10.0 + (percent_done / 100.0) * 15.0, 1)
                    asyncio.run_coroutine_threadsafe(
                        sse_manager.broadcast(project_id, "Downloading", overall_progress, status_msg),
                        loop
                    )
                    if now - last_db_time >= 1.5 or percent_done >= 100.0:
                        last_db_time = now
                        try:
                            project.progress = overall_progress
                            db.commit()
                        except Exception:
                            pass

                # Run in a thread so the API (progress, media, project list) stays responsive
                info = await asyncio.to_thread(
                    self._ingestion.download_youtube, project.source_url, project_id, on_download_progress
                )
                project.file_path = info["file_path"]
                project.title = info["title"]
                project.duration = info["duration"]
                project.progress = 25.0
                db.commit()
                # Check for cancellation before proceeding
                db.refresh(project)
                if project.job_state == "CANCELLING":
                    project.job_state = "CANCELLED"
                    project.status = "cancelled"
                    db.commit()
                    await sse_manager.broadcast(project_id, "Cancelled", 0.0, "Job was cancelled after download.")
                    return

            # Local uploads: bring MOV/MKV/WebM (or non-H.264 video) to the same H.264/AAC MP4 a
            # YouTube download is, so every later step treats both sources identically.
            if project.source_type == "local":
                if not project.file_path or not os.path.exists(project.file_path):
                    raise FileNotFoundError("The uploaded video file is missing from storage. Please upload it again.")
                project.stage = "Preparing Video"
                project.progress = 15.0
                db.commit()
                await sse_manager.broadcast(project_id, "Preparing Video", 15.0, "Preparing the uploaded video (H.264/AAC MP4)...")
                project.file_path = await asyncio.to_thread(self._ingestion.prepare_local_video, project.file_path)
                db.commit()

            # Store the real video dimensions/duration (YouTube downloads are not always 1920x1080)
            probe = self._ingestion.probe_video(project.file_path)
            if probe.get("width") and probe.get("height"):
                project.width = probe["width"]
                project.height = probe["height"]
            if probe.get("duration") and not project.duration:
                project.duration = round(probe["duration"], 2)
            db.commit()

            # 2. EXTRACTING AUDIO
            project.stage = "Extracting Audio"
            project.progress = 25.0
            db.commit()
            await sse_manager.broadcast(project_id, "Extracting Audio", 25.0, "Extracting 16kHz mono audio stream...")

            audio_path = self.audio_path_for(project_id)
            os.makedirs(os.path.dirname(audio_path), exist_ok=True)
            await asyncio.to_thread(self._transcriber.extract_audio, project.file_path, audio_path)
            # Update job_state after extraction
            project.job_state = "EXTRACTING_AUDIO"
            db.commit()
            # Check for cancellation before transcription
            db.refresh(project)
            if project.job_state == "CANCELLING":
                project.job_state = "CANCELLED"
                project.status = "cancelled"
                db.commit()
                await sse_manager.broadcast(project_id, "Cancelled", 0.0, "Job was cancelled before transcription.")
                return

            # 3. TRANSCRIBING (Apple Silicon M1 mlx-whisper)
            project.stage = "Transcribing"
            project.progress = 40.0
            project.job_state = "TRANSCRIBING"
            db.commit()
            whisper_cfg = get_whisper_settings()
            await sse_manager.broadcast(
                project_id, "Transcribing", 40.0,
                f"Transcribing locally with Whisper ({whisper_cfg['profile']}, language={whisper_cfg['language']})..."
            )

            # Run transcription (run in threadpool to keep event loop responsive)
            transcript_data = await asyncio.to_thread(
                self._transcriber.transcribe,
                audio_path,
                project_id
            )

            # Save or update transcript in DB
            db_transcript = db.query(Transcript).filter(Transcript.project_id == project_id).first()
            if not db_transcript:
                db_transcript = Transcript(
                    project_id=project_id,
                    full_text=transcript_data.get("text", ""),
                    segments_json=json.dumps(transcript_data.get("segments", [])),
                    words_json=json.dumps(transcript_data.get("words", [])),
                    language=transcript_data.get("language") or transcript_data.get("language_requested")
                )
                db.add(db_transcript)
            else:
                db_transcript.full_text = transcript_data.get("text", "")
                db_transcript.segments_json = json.dumps(transcript_data.get("segments", []))
                db_transcript.words_json = json.dumps(transcript_data.get("words", []))
                db_transcript.language = transcript_data.get("language") or transcript_data.get("language_requested")
            db.commit()
            # Cancel check after transcription
            db.refresh(project)
            if project.job_state == "CANCELLING":
                project.job_state = "CANCELLED"
                project.status = "cancelled"
                db.commit()
                await sse_manager.broadcast(project_id, "Cancelled", 0.0, "Job was cancelled after transcription.")
                return

            # 4. ANALYZING WITH GEMINI (Viral short detection)
            project.stage = "Analyzing with Gemini"
            project.job_state = "ANALYZING"
            project.progress = 65.0
            db.commit()
            await sse_manager.broadcast(project_id, "Analyzing with Gemini", 65.0, "Detecting high-cuan, tension, and viral hooks...")

            gemini_provider = GeminiProvider(api_key=custom_key)

            async def on_gemini_status(message: str):
                # Surface retries/fallbacks to the UI (SSE + polled project stage)
                project.stage = "Analyzing with Gemini (retrying)"
                db.commit()
                await sse_manager.broadcast(project_id, project.stage, 65.0, message)

            try:
                candidates = await gemini_provider.analyze_viral_clips(
                    transcript_data,
                    status_callback=on_gemini_status
                )
            except Exception as ai_err:
                # Never fabricate clips: fail the job with a clear message (Retry reuses the cached transcript)
                raise RuntimeError(f"Gemini analysis failed: {ai_err}") from ai_err

            # Cancel check after analysis
            db.refresh(project)
            if project.job_state == "CANCELLING":
                project.job_state = "CANCELLED"
                project.status = "cancelled"
                db.commit()
                await sse_manager.broadcast(project_id, "Cancelled", 0.0, "Job was cancelled after analysis.")
                return
            # Clear old clips and store new candidates
            db.query(ClipCandidateModel).filter(ClipCandidateModel.project_id == project_id).delete()
            for cand in candidates:
                clip_model = ClipCandidateModel(
                    id=f"{project_id}-{cand.id or 'clip'}",
                    project_id=project_id,
                    start_time=cand.start,
                    end_time=cand.end,
                    duration=cand.duration,
                    category=cand.category,
                    hook=cand.hook,
                    opening_sentence=cand.opening_sentence,
                    closing_sentence=cand.closing_sentence,
                    viral_score=cand.viral_score,
                    score_breakdown_json=json.dumps(cand.score_breakdown.model_dump() if cand.score_breakdown else {}),
                    reason=cand.reason,
                    comment_potential=cand.comment_potential,
                    must_post_first=cand.must_post_first,
                    selected=cand.must_post_first,
                    text_overlay=cand.text_overlay,
                    short_caption=cand.short_caption
                )
                db.add(clip_model)
            db.commit()

            # 5-7. ACTIVE SPEAKER, SMART CROP & CAPTIONS for every candidate (so all clips can be previewed/exported)
            words = transcript_data.get("words", [])
            mask = await asyncio.to_thread(self._speech_mask, project_id)
            total = len(candidates)
            for idx, cand in enumerate(candidates):
                project.stage = f"Detecting Faces ({idx + 1}/{total})"
                project.job_state = "FACE_TRACKING"
                project.progress = round(80.0 + 18.0 * idx / max(total, 1), 1)
                db.commit()
                await sse_manager.broadcast(
                    project_id, project.stage, project.progress,
                    f"Active speaker tracking, smart crop and captions for clip {idx + 1}/{total}..."
                )

                try:
                    crop_keyframes, _ = await asyncio.to_thread(
                        self.build_crop_keyframes, project_id, project.file_path, cand.start, cand.end, words, mask
                    )
                except Exception as track_err:
                    # Tracking is best-effort: the clip stays usable with a centred crop (logged, not hidden)
                    logger.error(f"Active speaker tracking failed for {cand.id}, using centred crop: {track_err}", exc_info=True)
                    crop_keyframes = self._cropper.center_keyframes(
                        project.width or 1920, project.height or 1080, cand.start
                    )

                # Captions come straight from the word timestamps; invalid timing fails loudly
                caption_cards = self.build_caption_cards(words, cand.start, cand.end)

                clip_db = db.query(ClipCandidateModel).filter(
                    ClipCandidateModel.id == f"{project_id}-{cand.id or 'clip'}"
                ).first()
                if clip_db:
                    clip_db.crop_keyframes_json = json.dumps(crop_keyframes)
                    clip_db.ai_crop_keyframes_json = clip_db.crop_keyframes_json
                    clip_db.captions_json = json.dumps(caption_cards)
                    db.commit()

                # Cancel check after each clip
                db.refresh(project)
                if project.job_state == "CANCELLING":
                    project.job_state = "CANCELLED"
                    project.status = "cancelled"
                    db.commit()
                    await sse_manager.broadcast(project_id, "Cancelled", 0.0, "Job was cancelled during face tracking.")
                    return

            # 8. AI POST CAPTIONS for every clip, so they are there when the project opens
            project.stage = "Writing Captions"
            project.progress = 96.0
            db.commit()
            await sse_manager.broadcast(project_id, "Writing Captions", 96.0, "Writing AI post captions for each clip...")
            await self.write_social_captions(db, project, words, custom_key)

            # FINAL READY STATE
            project.stage = "Ready"
            project.job_state = "COMPLETED"
            project.status = "ready"
            project.progress = 100.0
            db.commit()
            await sse_manager.broadcast(
                project_id,
                "Ready",
                100.0,
                "Pipeline completed successfully! Ready to preview and export.",
                {"clip_count": len(candidates)}
            )

        except Exception as e:
            logger.error(f"Pipeline error for project {project_id}: {e}", exc_info=True)
            db.rollback()
            project.job_state = "FAILED"
            project.status = "failed"
            project.stage = "Error"
            project.error_message = str(e)
            db.commit()
            await sse_manager.broadcast(project_id, "Error", 0.0, f"Error: {str(e)}")
        finally:
            db.close()

pipeline_queue = SequentialPipelineQueue()
