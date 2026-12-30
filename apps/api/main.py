import os
import time
import uuid
import json
import asyncio
import logging
from typing import Optional, List
from urllib.parse import quote
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse, StreamingResponse, Response
from sse_starlette.sse import EventSourceResponse
from sqlalchemy.orm import Session
from dotenv import load_dotenv

# Load local environment
load_dotenv()

from apps.api.database import init_db, get_db, Project, Transcript, ClipCandidateModel, ExportRecord
from apps.api.sse_manager import sse_manager
from apps.api.queue.job_queue import pipeline_queue
from apps.api.project_storage import collect_project_paths, delete_paths, is_valid_project_id
from apps.api.social import router as social_router
from core.ai.gemini_provider import GeminiProvider
from core.ai.social_caption import SocialCaptionWriter
from core.captions.caption_generator import CaptionGenerator
from core.captions.hook_overlay import HookOverlay
from core.captions.cta_overlay import CtaOverlay
from core.audio.background_music import (
    MusicLibrary, MusicUnavailableError, CATALOG, CATALOG_BY_ID, DEFAULT_VOLUME
)
from core.audio.music_selection import MusicProfiler, score_tracks, load_trends, TRENDS_SOURCE
from core.rendering.ffmpeg_exporter import FFmpegExporter
from core.ingestion.downloader import MediaIngestion
from core.cropping.cropper import SmartCropper
from core.transcription.whisper_engine import (
    WHISPER_PROFILES, get_whisper_settings, validate_words, TranscriptValidationError
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("ai_clipper_api")

# Initialize database schema
init_db()

app = FastAPI(
    title="Local AI Clipper API",
    version="1.1.0",
    description="Production-grade AI Video Clipper optimized for Apple Silicon macOS"
)

# Allow CORS for Next.js web application
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(social_router)

ingestion = MediaIngestion()
exporter = FFmpegExporter(use_videotoolbox=os.getenv("USE_VIDEOTOOLBOX", "true").lower() == "true")
captioner = CaptionGenerator()
music_library = MusicLibrary()

@app.on_event("startup")
async def startup_event():
    pipeline_queue.start_worker()
    logger.info("Local AI Clipper backend started successfully.")

@app.get("/api/health")
def health_check():
    return {
        "status": "healthy",
        "platform": "macOS Apple Silicon",
        "videotoolbox": exporter.use_videotoolbox,
        "model": os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    }

# ----------------- SETTINGS & GEMINI CONFIG -----------------

@app.get("/api/settings")
def get_settings():
    raw_key = os.getenv("GEMINI_API_KEY", "")
    masked_key = f"{raw_key[:4]}...{raw_key[-4:]}" if len(raw_key) > 8 else ("Configured" if raw_key else "")
    return {
        "gemini_api_key_configured": bool(raw_key),
        "gemini_api_key_masked": masked_key,
        "gemini_model": os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
        "whisper_profile": get_whisper_settings()["profile"],
        "whisper_model": get_whisper_settings()["model"],
        "whisper_language": get_whisper_settings()["language"],
        "whisper_profiles": WHISPER_PROFILES
    }

@app.post("/api/settings/test-connection")
async def test_gemini_connection(payload: dict):
    api_key = payload.get("api_key") or os.getenv("GEMINI_API_KEY", "")
    model = payload.get("model") or os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    provider = GeminiProvider(api_key=api_key, model=model)
    result = await provider.test_connection()
    return result

@app.post("/api/settings/save")
def save_settings(payload: dict):
    api_key = payload.get("api_key", "").strip()
    model = payload.get("model", "gemini-2.5-flash").strip()
    whisper_profile = str(payload.get("whisper_profile") or "").strip().upper()
    if whisper_profile not in WHISPER_PROFILES:
        whisper_profile = ""

    env_path = os.path.join(os.getcwd(), ".env")
    lines = []
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            lines = f.readlines()

    updated_key = False
    updated_model = False
    updated_whisper = False
    new_lines = []
    for line in lines:
        if line.startswith("GEMINI_API_KEY="):
            if api_key:
                new_lines.append(f"GEMINI_API_KEY={api_key}\n")
            else:
                new_lines.append(line)
            updated_key = True
        elif line.startswith("GEMINI_MODEL="):
            new_lines.append(f"GEMINI_MODEL={model}\n")
            updated_model = True
        elif line.startswith("WHISPER_PROFILE=") and whisper_profile:
            new_lines.append(f"WHISPER_PROFILE={whisper_profile}\n")
            updated_whisper = True
        else:
            new_lines.append(line)

    if not updated_key and api_key:
        new_lines.append(f"GEMINI_API_KEY={api_key}\n")
    if not updated_model:
        new_lines.append(f"GEMINI_MODEL={model}\n")
    if whisper_profile and not updated_whisper:
        if new_lines and not new_lines[-1].endswith("\n"):
            new_lines[-1] += "\n"
        new_lines.append(f"WHISPER_PROFILE={whisper_profile}\n")

    with open(env_path, "w", encoding="utf-8") as f:
        f.writelines(new_lines)

    if api_key:
        os.environ["GEMINI_API_KEY"] = api_key
    os.environ["GEMINI_MODEL"] = model
    if whisper_profile:
        os.environ["WHISPER_PROFILE"] = whisper_profile

    return {"success": True, "message": "Settings updated successfully."}

@app.get("/api/settings/models")
def get_available_models():
    api_key = os.getenv("GEMINI_API_KEY", "")
    if not api_key:
        return {"models": []}
    try:
        from google import genai
        client = genai.Client(api_key=api_key)
        models = []
        for m in client.models.list():
            # Check supported actions/methods depending on SDK version
            name = getattr(m, "name", "") or ""
            actions = getattr(m, "supported_actions", None) or getattr(m, "supported_generation_methods", None) or []
            if "generateContent" in actions:
                # Return just the model ID (e.g. "gemini-2.0-flash") not "models/gemini-2.0-flash"
                model_id = name.replace("models/", "") if name.startswith("models/") else name
                if model_id:
                    models.append(model_id)
        # Sort: prefer flash models first, then pro, then others
        def sort_key(n):
            n_lower = n.lower()
            if "flash" in n_lower:
                return (0, n_lower)
            elif "pro" in n_lower:
                return (1, n_lower)
            return (2, n_lower)
        models.sort(key=sort_key)
        return {"models": models}
    except Exception as e:
        logger.error(f"Failed to list Gemini models: {e}")
        return {"models": [], "error": str(e)}


# ----------------- PROJECTS & INGESTION -----------------

@app.get("/api/projects")
def list_projects(db: Session = Depends(get_db)):
    projects = db.query(Project).order_by(Project.created_at.desc()).all()
    results = []
    for p in projects:
        clip_count = db.query(ClipCandidateModel).filter(ClipCandidateModel.project_id == p.id).count()
        results.append({
            "id": p.id,
            "title": p.title,
            "source_type": p.source_type,
            "status": p.status,
            "stage": p.stage,
            "progress": p.progress,
            "duration": p.duration,
            "clip_count": clip_count,
            "created_at": p.created_at.isoformat() if p.created_at else None
        })
    return results

@app.post("/api/projects/import-youtube")
async def import_youtube(payload: dict, db: Session = Depends(get_db)):
    url = payload.get("url", "").strip()
    if not url or not MediaIngestion.is_valid_youtube_url(url):
        raise HTTPException(status_code=400, detail="Invalid YouTube URL.")

    # Guard against concurrent heavy jobs
    heavy_states = ["DOWNLOADING", "EXTRACTING_AUDIO", "TRANSCRIBING", "ANALYZING", "FACE_TRACKING", "CROPPING", "CAPTIONS", "EXPORTING"]
    active = db.query(Project).filter(Project.job_state.in_(heavy_states)).first()
    if active:
        raise HTTPException(status_code=400, detail="Another video is currently processing.")

    project_id = f"proj-{uuid.uuid4().hex[:8]}"
    project = Project(
        id=project_id,
        title="Importing YouTube Video...",
        source_type="youtube",
        source_url=url,
        file_path=os.path.join(os.getcwd(), "storage", "uploads", f"{project_id}.mp4"),
        status="processing",
        job_state="QUEUED",
        stage="Queued",
        progress=5.0
    )
    db.add(project)
    db.commit()

    await pipeline_queue.enqueue_project(project_id)
    return {"project_id": project_id, "status": "queued"}

@app.post("/api/projects/upload-video")
async def upload_local_video(
    file: UploadFile = File(...),
    db: Session = Depends(get_db)
):
    # Guard against concurrent heavy jobs
    heavy_states = ["DOWNLOADING", "EXTRACTING_AUDIO", "TRANSCRIBING", "ANALYZING", "FACE_TRACKING", "CROPPING", "CAPTIONS", "EXPORTING"]
    active = db.query(Project).filter(Project.job_state.in_(heavy_states)).first()
    if active:
        raise HTTPException(status_code=400, detail="Another video is currently processing.")

    project_id = f"proj-{uuid.uuid4().hex[:8]}"
    try:
        MediaIngestion.validate_upload_name(file.filename or "")
        # Streamed to storage in chunks (never held in RAM), then checked with ffprobe
        file_info = await asyncio.to_thread(ingestion.save_upload_stream, file.filename, file.file, project_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Upload failed for {file.filename}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Could not save the uploaded video: {e}")

    project = Project(
        id=project_id,
        title=file_info["title"],
        source_type="local",
        file_path=file_info["file_path"],
        duration=file_info["duration"],
        width=file_info["width"],
        height=file_info["height"],
        status="processing",
        job_state="QUEUED",
        stage="Queued",
        progress=5.0
    )
    db.add(project)
    db.commit()

    await pipeline_queue.enqueue_project(project_id)
    return {"project_id": project_id, "status": "queued"}

def _export_url(output_path: str, created_at=None) -> str:
    """Browser URL of an exported file, with a cache-buster so a re-export is never served stale."""
    rel_path = os.path.relpath(os.path.abspath(output_path), os.getcwd()).replace(os.sep, "/")
    version = int(created_at.timestamp()) if created_at else int(time.time())
    return f"/api/media/{quote(rel_path)}?v={version}"


def _source_size(project: Project):
    probe = ingestion.probe_video(project.file_path) if project.file_path else {}
    return int(probe.get("width") or project.width or 1920), int(probe.get("height") or project.height or 1080)


def _transcript_words(db: Session, project_id: str):
    transcript = db.query(Transcript).filter(Transcript.project_id == project_id).first()
    if not transcript:
        return []
    try:
        return json.loads(transcript.words_json or "[]")
    except Exception:
        return []


async def _ensure_ai_crop(db: Session, project: Project, clip: ClipCandidateModel):
    """AI crop path of a clip; generated on demand (and stored) when the clip has none yet."""
    if clip.ai_crop_keyframes_json:
        keyframes = json.loads(clip.ai_crop_keyframes_json)
        # Older projects stored one keyframe per frame without a focus point: regenerate those
        if keyframes and keyframes[0].get("focus_x") is not None:
            return keyframes
    if not project.file_path or not os.path.exists(project.file_path):
        raise FileNotFoundError("Source video file is missing on disk. Re-import the video.")
    keyframes, _ = await asyncio.to_thread(
        pipeline_queue.build_crop_keyframes,
        project.id, project.file_path, clip.start_time, clip.end_time, _transcript_words(db, project.id)
    )
    clip.ai_crop_keyframes_json = json.dumps(keyframes)
    db.commit()
    return keyframes


@app.get("/api/projects/{project_id}")
def get_project_details(project_id: str, db: Session = Depends(get_db)):
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")

    clips = db.query(ClipCandidateModel).filter(ClipCandidateModel.project_id == project_id).order_by(ClipCandidateModel.viral_score.desc()).all()
    transcript = db.query(Transcript).filter(Transcript.project_id == project_id).first()

    # Latest finished export per clip (so download links survive reloads and polling)
    latest_exports = {}
    for rec in db.query(ExportRecord).filter(ExportRecord.project_id == project_id).order_by(ExportRecord.created_at.asc()).all():
        if rec.output_path and os.path.exists(rec.output_path):
            latest_exports[rec.clip_id] = {
                "url": _export_url(rec.output_path, rec.created_at),
                "aspect_ratio": rec.aspect_ratio,
                "resolution": rec.resolution,
            }

    # Relative media URL (absolute paths break behind the Next.js proxy)
    media_url = None
    if project.file_path and os.path.exists(project.file_path):
        rel_path = os.path.relpath(os.path.abspath(project.file_path), os.getcwd())
        if not rel_path.startswith(".."):
            media_url = "/api/media/" + quote(rel_path.replace(os.sep, "/"))

    return {
        "id": project.id,
        "title": project.title,
        "source_type": project.source_type,
        "source_url": project.source_url,
        "file_path": project.file_path,
        "media_url": media_url,
        "job_state": project.job_state,
        "duration": project.duration,
        "width": project.width,
        "height": project.height,
        "status": project.status,
        "stage": project.stage,
        "progress": project.progress,
        "error_message": project.error_message,
        "clips": [
            {
                "id": c.id,
                "start": c.start_time,
                "end": c.end_time,
                "duration": c.duration,
                "category": c.category,
                "hook": c.hook,
                "opening_sentence": c.opening_sentence,
                "closing_sentence": c.closing_sentence,
                "viral_score": c.viral_score,
                "score_breakdown": json.loads(c.score_breakdown_json) if c.score_breakdown_json else {},
                "reason": c.reason,
                "comment_potential": c.comment_potential,
                "must_post_first": c.must_post_first,
                "text_overlay": c.text_overlay or "",
                "short_caption": c.short_caption or "",
                "social_caption": c.social_caption or "",
                "social_caption_error": c.social_caption_error or "",
                "music": _music_view(c),
                "crop_keyframes": json.loads(c.crop_keyframes_json) if c.crop_keyframes_json else [],
                "captions": json.loads(c.captions_json) if c.captions_json else [],
                "export": latest_exports.get(c.id)
            }
            for c in clips
        ],
        "has_transcript": transcript is not None
    }

def _gemini_cache_file(db: Session, project_id: str) -> Optional[str]:
    """
    The Gemini analysis cache file of this project, or None when it does not exist or is shared.
    The cache is keyed by transcript content, so two imports of the same video share one file:
    it is only removed when no other project still uses it.
    """
    def cache_path(transcript: Transcript) -> Optional[str]:
        try:
            segments = json.loads(transcript.segments_json or "[]")
            return GeminiProvider().cache_path_for_transcript({"segments": segments, "text": transcript.full_text})
        except Exception:
            return None

    own = db.query(Transcript).filter(Transcript.project_id == project_id).first()
    own_path = cache_path(own) if own else None
    if not own_path or not os.path.isfile(own_path):
        return None
    for other in db.query(Transcript).filter(Transcript.project_id != project_id).all():
        if cache_path(other) == own_path:
            return None
    return own_path


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str, db: Session = Depends(get_db)):
    """
    Permanently delete a project: its files on disk first, then its database rows.
    Storage paths are derived from the project id on the server; no path is accepted from the client.
    If a file cannot be removed the database record is kept, so the delete can simply be retried.
    """
    if not is_valid_project_id(project_id):
        raise HTTPException(status_code=400, detail="Invalid project id.")
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    if project.status in ("processing", "cancelling"):
        raise HTTPException(
            status_code=409,
            detail="This project is still processing. Wait until it finishes or fails before deleting it."
        )
    from core.rendering.ffmpeg_exporter import _ffmpeg_processes
    running_export = _ffmpeg_processes.get(project_id)
    if running_export is not None and running_export.poll() is None:
        raise HTTPException(status_code=409, detail="An export of this project is still running. Try again when it is done.")

    try:
        paths = collect_project_paths(project_id)
        cache_file = _gemini_cache_file(db, project_id)
        if cache_file:
            paths.append({"path": cache_file, "category": "gemini cache"})
        result = delete_paths(paths)
    except Exception as e:
        logger.error(f"Delete failed for project {project_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Could not delete project files: {e}")

    if result["errors"]:
        logger.error(f"Project {project_id} not deleted, some files could not be removed: {result['errors']}")
        raise HTTPException(
            status_code=500,
            detail="Some project files could not be removed, so the project was kept: " + "; ".join(result["errors"][:3])
        )

    # Files are gone: now remove the project and (via cascade) its transcript, clips and export records
    db.delete(project)
    db.commit()
    logger.info(
        f"Deleted project {project_id}: {result['deleted']} file(s)/folder(s), "
        f"{result['freed_bytes'] / 1_048_576:.1f} MB freed, {result['categories']}"
    )
    return {
        "success": True,
        "project_id": project_id,
        "deleted_items": result["deleted"],
        "freed_bytes": result["freed_bytes"],
        "categories": result["categories"]
    }

@app.post("/api/projects/{project_id}/retry")
async def retry_project(project_id: str, db: Session = Depends(get_db)):
    """Re-run the pipeline for a failed project. Downloaded video, audio and transcript are reused."""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    if project.status in ("processing", "cancelling"):
        raise HTTPException(status_code=400, detail="Project is already processing.")

    project.status = "processing"
    project.job_state = "QUEUED"
    project.stage = "Queued"
    project.progress = 5.0
    project.error_message = None
    db.commit()

    await pipeline_queue.enqueue_project(project_id)
    return {"project_id": project_id, "status": "queued"}

@app.post("/api/projects/{project_id}/cancel")
async def cancel_project(project_id: str, db: Session = Depends(get_db)):
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found.")
    # Define cancellable heavy states
    cancellable_states = ["QUEUED", "DOWNLOADING", "EXTRACTING_AUDIO", "TRANSCRIBING", "ANALYZING", "FACE_TRACKING", "CROPPING", "CAPTIONS", "EXPORTING"]
    if project.job_state not in cancellable_states:
        raise HTTPException(status_code=400, detail="Project is not in a cancellable state.")
    # Mark as cancelling
    project.job_state = "CANCELLING"
    project.status = "cancelling"
    db.commit()
    # Attempt to terminate any running subprocesses (whisper, ffmpeg, yt-dlp, etc.)
    try:
        from core.transcription.whisper_engine import terminate_process_for_project
        from core.rendering.ffmpeg_exporter import terminate_ffmpeg_for_project
        from core.ingestion.downloader import terminate_download_for_project
        terminate_download_for_project(project_id)
        terminate_process_for_project(project_id)
        terminate_ffmpeg_for_project(project_id)
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Failed to terminate subprocess for project {project_id}: {e}")
    # Notify via SSE
    await sse_manager.broadcast(project_id, "Cancelling", 0.0, "Cancellation requested.")
    return {"project_id": project_id, "status": "cancelling"}

# ----------------- REALTIME SSE PROGRESS -----------------

@app.get("/api/projects/{project_id}/events")
async def project_events(project_id: str, request: Request):
    queue = await sse_manager.subscribe(project_id)

    async def event_generator():
        try:
            while True:
                if await request.is_disconnected():
                    break
                data = await queue.get()
                yield {"data": data}
        finally:
            await sse_manager.unsubscribe(project_id, queue)

    return EventSourceResponse(event_generator())

# ----------------- MANUAL REFRAME & CAPTIONS -----------------

@app.post("/api/projects/{project_id}/clips/{clip_id}/reframe")
def save_reframe(project_id: str, clip_id: str, payload: dict, db: Session = Depends(get_db)):
    """
    Manual reframe. The user's framing is stored as one locked position for the whole clip and
    always wins: nothing in the pipeline overwrites it until "Reset to AI" is used.
    """
    project = db.query(Project).filter(Project.id == project_id).first()
    clip = db.query(ClipCandidateModel).filter(ClipCandidateModel.id == clip_id, ClipCandidateModel.project_id == project_id).first()
    if not project or not clip:
        raise HTTPException(status_code=404, detail="Clip candidate not found.")

    # Keep the AI path so it can be restored later
    if not clip.ai_crop_keyframes_json and clip.crop_keyframes_json:
        clip.ai_crop_keyframes_json = clip.crop_keyframes_json

    if payload.get("focus_x") is not None and payload.get("focus_y") is not None:
        src_w, src_h = _source_size(project)
        focus_x = max(0.0, min(float(payload["focus_x"]), float(src_w)))
        focus_y = max(0.0, min(float(payload["focus_y"]), float(src_h)))
        keyframes = SmartCropper().manual_keyframes(focus_x, focus_y, src_w, src_h, clip.start_time)
    elif payload.get("keyframes") is not None:
        keyframes = payload["keyframes"]
    else:
        raise HTTPException(status_code=400, detail="Provide focus_x and focus_y for the manual framing.")

    clip.crop_keyframes_json = json.dumps(keyframes)
    db.commit()
    return {"success": True, "clip_id": clip_id, "keyframes": keyframes, "manual": True}

@app.post("/api/projects/{project_id}/clips/{clip_id}/reframe/reset")
async def reset_reframe(project_id: str, clip_id: str, db: Session = Depends(get_db)):
    """Reset to AI: drop the manual framing and restore the AI active-speaker crop path."""
    project = db.query(Project).filter(Project.id == project_id).first()
    clip = db.query(ClipCandidateModel).filter(ClipCandidateModel.id == clip_id, ClipCandidateModel.project_id == project_id).first()
    if not project or not clip:
        raise HTTPException(status_code=404, detail="Clip candidate not found.")
    try:
        keyframes = await _ensure_ai_crop(db, project, clip)
    except Exception as e:
        logger.error(f"Reset to AI failed for {clip_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Could not restore the AI crop: {e}")
    clip.crop_keyframes_json = json.dumps(keyframes)
    db.commit()
    return {"success": True, "clip_id": clip_id, "keyframes": keyframes, "manual": False}

@app.post("/api/projects/{project_id}/clips/{clip_id}/captions")
def save_captions(project_id: str, clip_id: str, payload: dict, db: Session = Depends(get_db)):
    clip = db.query(ClipCandidateModel).filter(ClipCandidateModel.id == clip_id, ClipCandidateModel.project_id == project_id).first()
    if not clip:
        raise HTTPException(status_code=404, detail="Clip candidate not found.")

    captions = payload.get("captions")
    if captions is not None:
        clip.captions_json = json.dumps(captions)
        db.commit()

    return {"success": True, "clip_id": clip_id}

# ----------------- AUTO BACKGROUND MUSIC -----------------

def _music_path(clip_id: str) -> str:
    return os.path.join(os.getcwd(), "storage", "previews", f"{clip_id}_music.wav")

def _music_state(clip: ClipCandidateModel) -> dict:
    state = {"enabled": False, "volume": DEFAULT_VOLUME, "track": None, "reason": "", "selected_by": "", "error": ""}
    if clip.music_json:
        try:
            state.update(json.loads(clip.music_json))
        except Exception:
            pass
    return state

def _music_view(clip: ClipCandidateModel) -> dict:
    """Music settings for the UI, plus the URL of the prepared (ducked) music bed if it exists."""
    state = _music_state(clip)
    path = _music_path(clip.id)
    ready = bool(state["enabled"] and state["track"] and not state["error"] and os.path.exists(path))
    state["ready"] = ready
    state["url"] = f"/api/media/storage/previews/{quote(os.path.basename(path))}?v={int(os.path.getmtime(path))}" if ready else None
    return state

# Live progress of music preparation per clip, polled by the UI: {"stage", "label", "received", "total"}
_music_progress: dict = {}

async def _prepare_music(db: Session, project: Project, clip: ClipCandidateModel, repick: bool = False) -> dict:
    """
    Make the clip's music bed ready: let the AI pick a track (once, or again on `repick`), download
    it if needed, and render the ducked/faded bed. On failure the reason is stored in state["error"]
    and nothing is fabricated; the clip simply has no music until it works.
    """
    state = _music_state(clip)
    clip_id = clip.id

    def report(update: dict):
        _music_progress[clip_id] = update

    try:
        if not project.file_path or not os.path.exists(project.file_path):
            raise MusicUnavailableError("Source video file is missing on disk.")
        track = CATALOG_BY_ID.get((state.get("track") or {}).get("id", ""))
        rendered_for = state.get("rendered_track")
        if repick or not track:
            report({"stage": "picking", "label": "AI is choosing a track", "received": 0, "total": 0})
            words = _transcript_words(db, project.id)
            clip_text = " ".join(
                str(w.get("word", "")).strip() for w in words
                if w["start"] >= clip.start_time - 0.01 and w["end"] <= clip.end_time + 0.01
            )
            scores = json.loads(clip.score_breakdown_json) if clip.score_breakdown_json else {}
            duration = clip.end_time - clip.start_time
            # The clip's music profile is worked out once and kept; a re-pick reuses it
            profile = state.get("profile")
            if not profile or profile.get("profiled_by") != "gemini":  # a rule-based profile is retried with Gemini
                trends = await asyncio.to_thread(load_trends, music_library.music_dir)
                profile = await MusicProfiler().profile(
                    clip_text, clip.hook or "", clip.category or "", duration, scores, trends
                )
                state["profile"] = profile
            # A re-pick moves on to the next best track instead of returning the same one
            tried = list(state.get("tried") or [])
            if repick and track and track["id"] not in tried:
                tried.append(track["id"])
            used: dict = {}
            for other in db.query(ClipCandidateModel).filter(
                ClipCandidateModel.project_id == project.id, ClipCandidateModel.id != clip.id
            ).all():
                other_id = (_music_state(other).get("track") or {}).get("id")
                if other_id:
                    used[other_id] = used.get(other_id, 0) + 1
            on_disk = {t["id"] for t in CATALOG if music_library.cached(t["id"])}
            ranking = score_tracks(profile, duration, used, on_disk, seed=clip.id, exclude=set(tried))
            if not ranking:
                tried = []
                ranking = score_tracks(profile, duration, used, on_disk, seed=clip.id)
            track = CATALOG_BY_ID[ranking[0]["id"]]
            state.update(
                tried=tried,
                reason=profile.get("reason", ""),
                selected_by=profile.get("profiled_by", ""),
                match={"score": ranking[0]["score"], "parts": ranking[0]["parts"],
                       "runners_up": [r["title"] for r in ranking[1:4]]},
                trend_source=TRENDS_SOURCE if profile.get("trend_reference") else "",
            )
        state["track"] = {"id": track["id"], "title": track["title"]}

        # Get a real file on disk: cached copy, a download, or the closest alternative if the
        # source is too slow. Nothing below runs (and nothing is reported ready) without one.
        record = await asyncio.to_thread(music_library.acquire, track["id"], report)
        state["track"] = {k: record.get(k, "") for k in (
            "id", "title", "artist", "genre", "mood", "energy", "source", "source_url", "license", "license_url", "credit"
        )}
        # Tags always come from the current catalog (a file cached earlier may carry older ones)
        state["track"].update({k: CATALOG_BY_ID[record["id"]][k] for k in ("genre", "mood", "energy")})
        state["substituted_for"] = record.get("substituted_for", "")
        if rendered_for != record["id"] or not os.path.exists(_music_path(clip.id)):
            report({"stage": "mixing", "label": f"Fitting {record['title']} to the clip", "received": 0, "total": 0})
            await asyncio.to_thread(
                music_library.render_clip_music,
                record["id"], project.file_path, clip.start_time, clip.end_time, _music_path(clip.id)
            )
            state["rendered_track"] = record["id"]
        state["error"] = ""
    except MusicUnavailableError as e:
        logger.warning(f"Background music unavailable for {clip.id}: {e}")
        state["error"] = str(e)
    except Exception as e:
        logger.error(f"Background music failed for {clip.id}: {e}", exc_info=True)
        state["error"] = f"Background music could not be prepared: {e}"
    finally:
        _music_progress.pop(clip_id, None)
    clip.music_json = json.dumps(state)
    db.commit()
    return state

@app.get("/api/projects/{project_id}/clips/{clip_id}/music/status")
def clip_music_status(project_id: str, clip_id: str):
    """What the music preparation for this clip is doing right now (null when idle)."""
    return {"progress": _music_progress.get(clip_id)}

@app.get("/api/music/library")
def music_library_catalog():
    """The music catalog with source and licence of every track."""
    return {"tracks": CATALOG}

@app.post("/api/projects/{project_id}/clips/{clip_id}/music")
async def update_clip_music(project_id: str, clip_id: str, payload: dict, db: Session = Depends(get_db)):
    """Toggle Auto Music, set its volume, or ask for another track ({"repick": true} / {"track_id": ...})."""
    project = db.query(Project).filter(Project.id == project_id).first()
    clip = db.query(ClipCandidateModel).filter(ClipCandidateModel.id == clip_id, ClipCandidateModel.project_id == project_id).first()
    if not project or not clip:
        raise HTTPException(status_code=404, detail="Project or clip not found.")

    state = _music_state(clip)
    if "enabled" in payload:
        state["enabled"] = bool(payload["enabled"])
    if "volume" in payload:
        state["volume"] = max(0.0, min(float(payload["volume"]), 1.0))
    if payload.get("track_id") in CATALOG_BY_ID:
        state["track"] = {"id": payload["track_id"]}
        state.update(selected_by="manual", reason="")
    clip.music_json = json.dumps(state)
    db.commit()

    if state["enabled"]:
        await _prepare_music(db, project, clip, repick=bool(payload.get("repick")))
    return {"success": True, "clip_id": clip_id, "music": _music_view(clip)}

# ----------------- AI POST CAPTION -----------------

@app.post("/api/projects/{project_id}/clips/{clip_id}/social-caption/generate")
async def generate_social_caption(project_id: str, clip_id: str, db: Session = Depends(get_db)):
    """Write the post caption for one clip with Gemini, from the clip's own transcript and hook."""
    project = db.query(Project).filter(Project.id == project_id).first()
    clip = db.query(ClipCandidateModel).filter(ClipCandidateModel.id == clip_id, ClipCandidateModel.project_id == project_id).first()
    if not project or not clip:
        raise HTTPException(status_code=404, detail="Project or clip not found.")
    try:
        caption = await SocialCaptionWriter().write_caption(
            _transcript_words(db, project_id), clip.start_time, clip.end_time, clip.hook or "", project.title or ""
        )
    except Exception as e:
        logger.error(f"Caption generation failed for {clip_id}: {e}", exc_info=True)
        clip.social_caption_error = str(e)[-400:]
        db.commit()
        raise HTTPException(status_code=400 if isinstance(e, ValueError) else 502, detail=str(e)[-400:])
    clip.social_caption = caption
    clip.social_caption_error = ""
    db.commit()
    return {"success": True, "clip_id": clip_id, "caption": caption}

@app.post("/api/projects/{project_id}/clips/{clip_id}/social-caption")
def save_social_caption(project_id: str, clip_id: str, payload: dict, db: Session = Depends(get_db)):
    """Save the (edited) post caption."""
    clip = db.query(ClipCandidateModel).filter(ClipCandidateModel.id == clip_id, ClipCandidateModel.project_id == project_id).first()
    if not clip:
        raise HTTPException(status_code=404, detail="Clip candidate not found.")
    clip.social_caption = str(payload.get("caption", ""))
    db.commit()
    return {"success": True, "clip_id": clip_id}

@app.get("/api/captions/render")
def render_caption_preview(text: str = "", preset: str = "clean", aspect: str = "9:16", scale: float = 1.0):
    """
    One caption rendered as a transparent PNG strip by the exact renderer the export uses,
    so the live preview and the exported MP4 always match (font size, wrapping, position).
    """
    if not text.strip():
        raise HTTPException(status_code=400, detail="text is required")
    png = captioner.render_strip_png(text[:200], preset, aspect, scale)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

@app.get("/api/captions/layout")
def caption_layout(aspect: str = "9:16"):
    """Where the caption strip sits inside the output frame (fractions of the frame)."""
    from core.captions.caption_generator import OUTPUT_SIZES
    aspect = aspect if aspect in OUTPUT_SIZES else "9:16"
    out_w, out_h = OUTPUT_SIZES[aspect]
    geometry = captioner.strip_geometry(aspect, out_w, out_h)
    return {"aspect": aspect, "top": geometry["y"] / out_h, "height": geometry["height"] / out_h}

@app.get("/api/hook/render")
def render_hook_preview(text: str = "", aspect: str = "9:16"):
    """The opening hook banner as a transparent PNG strip, from the renderer the export uses."""
    if not text.strip():
        raise HTTPException(status_code=400, detail="text is required")
    png = HookOverlay.render_strip_png(text[:200], aspect)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

@app.get("/api/hook/layout")
def hook_layout(aspect: str = "9:16"):
    """Where the hook strip sits in the frame (fractions) and how it is animated (seconds)."""
    from core.captions.caption_generator import OUTPUT_SIZES
    aspect = aspect if aspect in OUTPUT_SIZES else "9:16"
    out_w, out_h = OUTPUT_SIZES[aspect]
    geometry = HookOverlay.strip_geometry(out_w, out_h)
    return {
        "aspect": aspect,
        "top": geometry["y"] / out_h,
        "height": geometry["height"] / out_h,
        **HookOverlay.timing(),
    }

@app.get("/api/cta/render")
def render_cta_preview(aspect: str = "9:16"):
    """The lower-third CTA as a transparent PNG strip, from the renderer the export uses."""
    png = CtaOverlay.render_strip_png(aspect)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-cache"})

@app.get("/api/cta/layout")
def cta_layout(aspect: str = "9:16"):
    """Where the CTA strip sits in the frame (fractions) and how long its fade-in takes (seconds)."""
    from core.captions.caption_generator import OUTPUT_SIZES
    aspect = aspect if aspect in OUTPUT_SIZES else "9:16"
    out_w, out_h = OUTPUT_SIZES[aspect]
    geometry = CtaOverlay.strip_geometry(out_w, out_h)
    return {
        "aspect": aspect,
        "top": geometry["y"] / out_h,
        "height": geometry["height"] / out_h,
        "fade": CtaOverlay.timing()["fade"],
    }

# ----------------- FFMPEG EXPORT -----------------

@app.post("/api/projects/{project_id}/clips/{clip_id}/export")
async def export_clip(
    project_id: str,
    clip_id: str,
    payload: dict = {},
    db: Session = Depends(get_db)
):
    project = db.query(Project).filter(Project.id == project_id).first()
    clip = db.query(ClipCandidateModel).filter(ClipCandidateModel.id == clip_id, ClipCandidateModel.project_id == project_id).first()
    if not project or not clip:
        raise HTTPException(status_code=404, detail="Project or clip not found.")

    preset_name = payload.get("caption_preset", "clean")
    aspect_ratio = payload.get("aspect_ratio", "9:16")
    if aspect_ratio not in SmartCropper.OUTPUT_RESOLUTIONS:
        aspect_ratio = "9:16"
    target_w, target_h = SmartCropper.OUTPUT_RESOLUTIONS[aspect_ratio]

    # Broadcast export starting
    await sse_manager.broadcast(project_id, "Rendering", 10.0, "Preparing FFmpeg export...")

    suffix = "" if aspect_ratio == "9:16" else "_" + aspect_ratio.replace(":", "x")
    output_filename = f"export_{project_id}_{clip_id}{suffix}.mp4"
    output_path = os.path.join(os.getcwd(), "storage", "exports", output_filename)

    # Cancel check before starting export
    db.refresh(project)
    if project.job_state == "CANCELLING":
        project.job_state = "CANCELLED"
        project.status = "cancelled"
        db.commit()
        await sse_manager.broadcast(project_id, "Cancelled", 0.0, "Job was cancelled before export.")
        raise HTTPException(status_code=409, detail="Export was cancelled.")

    try:
        if not project.file_path or not os.path.exists(project.file_path):
            raise FileNotFoundError("Source video file is missing on disk. Re-import the video.")
        src_w, src_h = _source_size(project)

        # --- Crop: the clip's own path (manual framing wins; otherwise the AI active-speaker path).
        # A clip without crop data gets it generated now instead of falling back to a static crop.
        crop_keyframes = json.loads(clip.crop_keyframes_json) if clip.crop_keyframes_json else []
        is_manual = any(k.get("manual_override") for k in crop_keyframes)
        if not crop_keyframes or (not is_manual and crop_keyframes[0].get("focus_x") is None):
            await sse_manager.broadcast(project_id, "Rendering", 20.0, "Tracking the active speaker for this clip...")
            crop_keyframes = await _ensure_ai_crop(db, project, clip)
            clip.crop_keyframes_json = json.dumps(crop_keyframes)
            db.commit()
        crop_path = SmartCropper.crop_path(
            crop_keyframes, src_w, src_h, aspect_ratio, clip.start_time, clip.end_time
        )

        # --- Captions: sanity-check the word timestamps they are built from, then the cards themselves
        words = _transcript_words(db, project_id)
        clip_words = [w for w in words if w["start"] >= clip.start_time - 0.01 and w["end"] <= clip.end_time + 0.01]
        if clip.captions_json is None:
            captions_data = pipeline_queue.build_caption_cards(words, clip.start_time, clip.end_time)
            clip.captions_json = json.dumps(captions_data)
            db.commit()
        else:
            captions_data = json.loads(clip.captions_json)
        if captions_data:
            validate_words(clip_words, float(project.duration or 0.0))
            # Edited cards may have lost their source words, but their timing must still be sane
            problems = captioner.validate_caption_cards(
                captions_data, clip.start_time, clip.end_time, require_source_words=False
            )
            if problems:
                raise ValueError("Caption timing is invalid: " + "; ".join(problems[:4]))

        # One timed transparent PNG per caption card, overlaid by FFmpeg
        overlay_dir = os.path.join(os.getcwd(), "storage", "previews", f"{clip_id}_captions")
        caption_overlays = await asyncio.to_thread(
            captioner.render_caption_overlays,
            captions_data,
            overlay_dir,
            preset_name,
            clip.start_time,
            clip.end_time,
            target_w,
            target_h,
            aspect_ratio
        )

        # Opening hook banner (the Gemini hook); captions stay hidden until it is gone
        hook_overlay = None
        if (clip.hook or "").strip():
            hook_overlay = await asyncio.to_thread(
                HookOverlay.render_export_overlay,
                clip.hook,
                os.path.join(os.getcwd(), "storage", "previews", f"{clip_id}_hook.png"),
                target_w,
                target_h
            )
            caption_overlays = HookOverlay.hide_captions_during_hook(caption_overlays)

        # Lower-third CTA: appears once the hook is gone and stays until the end
        cta_overlay = await asyncio.to_thread(
            CtaOverlay.render_export_overlay,
            os.path.join(os.getcwd(), "storage", "previews", f"{clip_id}_cta.png"),
            target_w,
            target_h,
            hook_overlay is not None
        )

        # Auto background music: the same prepared bed the preview plays. If it cannot be
        # prepared (no internet, source down) the export continues without music and says so.
        music_track = None
        music_report = {"enabled": False, "applied": False, "message": ""}
        if _music_state(clip)["enabled"]:
            music_state = await _prepare_music(db, project, clip)
            music_report["enabled"] = True
            if music_state["error"]:
                music_report["message"] = f"Exported without music: {music_state['error']}"
            else:
                music_track = {"path": _music_path(clip_id), "gain": music_state["volume"]}
                music_report.update(
                    applied=True, track=music_state["track"]["title"], credit=music_state["track"]["credit"]
                )

        await sse_manager.broadcast(project_id, "Exporting", 40.0, "Encoding with Apple Silicon VideoToolbox...")

        # Run FFmpeg in a thread so the API stays responsive during the encode
        export_result = await asyncio.to_thread(
            exporter.export_short,
            project_id=project_id,
            source_video=project.file_path,
            start_time=clip.start_time,
            end_time=clip.end_time,
            crop_rect=crop_path[0],
            output_path=output_path,
            caption_overlays=caption_overlays,
            crop_path=crop_path,
            hook_overlay=hook_overlay,
            cta_overlay=cta_overlay,
            music_track=music_track,
            target_resolution=(target_w, target_h)
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Export failed for {clip_id}: {e}", exc_info=True)
        await sse_manager.broadcast(project_id, "Export Error", 0.0, f"Export failed: {e}")
        raise HTTPException(status_code=500, detail=f"Export failed: {str(e)[-600:]}")

    # Record export in database
    export_id = f"exp-{uuid.uuid4().hex[:8]}"
    rec = ExportRecord(
        id=export_id,
        project_id=project_id,
        clip_id=clip_id,
        output_path=output_path,
        aspect_ratio=aspect_ratio,
        resolution=export_result["resolution"],
        file_size_bytes=export_result["file_size_bytes"],
        status="completed"
    )
    db.add(rec)
    db.commit()

    await sse_manager.broadcast(project_id, "Exporting", 100.0, "Video exported successfully!")

    return {
        "success": True,
        "export_id": export_id,
        "download_url": _export_url(output_path),
        "aspect_ratio": aspect_ratio,
        "caption_count": len(caption_overlays),
        "music": music_report,
        "crop": {
            "mode": "manual" if is_manual else "active_speaker",
            "keyframes": len(crop_keyframes),
            "moves": len(crop_path) - 1
        },
        "details": export_result
    }

# ----------------- STREAM LOCAL MEDIA -----------------

@app.get("/api/media/{file_path:path}")
def serve_media(file_path: str, request: Request):
    # Resolve the path and only serve files that live inside the storage directory
    storage_root = os.path.realpath(os.path.join(os.getcwd(), "storage"))
    if file_path.startswith('/'):
        abs_path = os.path.realpath(file_path)
    else:
        abs_path = os.path.realpath(os.path.join(os.getcwd(), file_path))
    if not abs_path.startswith(storage_root + os.sep):
        raise HTTPException(status_code=403, detail="Access to this path is not allowed.")
    if not os.path.isfile(abs_path):
        raise HTTPException(status_code=404, detail="Media file not found.")

    # Determine mime type (basic handling)
    mime_types = {
        ".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm", ".mkv": "video/x-matroska",
        ".wav": "audio/wav",
    }
    mime_type = mime_types.get(os.path.splitext(abs_path)[1].lower(), "application/octet-stream")

    # Support HTTP Range requests for seeking
    range_header = request.headers.get('range')
    file_size = os.path.getsize(abs_path)
    if range_header:
        try:
            range_val = range_header.strip().lower().replace('bytes=', '')
            start_str, end_str = range_val.split('-')
            start = int(start_str) if start_str else 0
            end = int(end_str) if end_str else file_size - 1
        except Exception:
            start, end = 0, file_size - 1
        start = max(0, min(start, file_size - 1))
        end = max(start, min(end, file_size - 1))
        length = end - start + 1

        def iterfile():
            with open(abs_path, 'rb') as f:
                f.seek(start)
                remaining = length
                chunk_size = 8192 * 8
                while remaining > 0:
                    chunk = f.read(min(chunk_size, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

        headers = {
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
            "Content-Type": mime_type,
        }
        return StreamingResponse(iterfile(), media_type=mime_type, status_code=206, headers=headers)
    else:
        return FileResponse(abs_path, media_type=mime_type)
