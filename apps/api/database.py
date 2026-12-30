import logging
logger = logging.getLogger(__name__)
import os
import json
from datetime import datetime
from typing import Optional, List, Dict, Any

from sqlalchemy import (
    create_engine, Column, String, Float, Integer, Text, Boolean, DateTime, ForeignKey
)
from sqlalchemy.orm import declarative_base, sessionmaker, relationship, Session

DB_PATH = os.path.join(os.getcwd(), "storage", "ai_clipper.db")
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

DATABASE_URL = f"sqlite:///{DB_PATH}"

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

class Project(Base):
    __tablename__ = "projects"

    id = Column(String, primary_key=True, index=True)
    title = Column(String, nullable=False, default="Untitled Video")
    source_type = Column(String, default="local") # youtube or local
    source_url = Column(String, nullable=True)
    file_path = Column(String, nullable=False)
    duration = Column(Float, default=0.0)
    width = Column(Integer, default=1920)
    height = Column(Integer, default=1080)
    # High‑level status (created, processing, ready, failed, cancelled, interrupted)
    status = Column(String, default="created")
    # Detailed state machine for heavy pipeline
    job_state = Column(String, default="QUEUED")
    stage = Column(String, default="idle")
    progress = Column(Float, default=0.0)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    transcript = relationship("Transcript", back_populates="project", uselist=False, cascade="all, delete-orphan")
    clips = relationship("ClipCandidateModel", back_populates="project", cascade="all, delete-orphan")
    exports = relationship("ExportRecord", back_populates="project", cascade="all, delete-orphan")

class Transcript(Base):
    __tablename__ = "transcripts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(String, ForeignKey("projects.id"), unique=True, index=True)
    full_text = Column(Text, nullable=False)
    segments_json = Column(Text, nullable=False, default="[]")
    words_json = Column(Text, nullable=False, default="[]")
    language = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    project = relationship("Project", back_populates="transcript")

class ClipCandidateModel(Base):
    __tablename__ = "clip_candidates"

    id = Column(String, primary_key=True, index=True)
    project_id = Column(String, ForeignKey("projects.id"), index=True)
    start_time = Column(Float, nullable=False)
    end_time = Column(Float, nullable=False)
    duration = Column(Float, nullable=False)
    category = Column(String, default="ENTRY")
    hook = Column(Text, nullable=False)
    opening_sentence = Column(Text, default="")
    closing_sentence = Column(Text, default="")
    viral_score = Column(Integer, default=0)
    score_breakdown_json = Column(Text, default="{}")
    reason = Column(Text, default="")
    comment_potential = Column(Text, default="")
    must_post_first = Column(Boolean, default=False)
    crop_keyframes_json = Column(Text, nullable=True) # Crop path in use (AI or manual)
    ai_crop_keyframes_json = Column(Text, nullable=True) # Untouched AI crop path, for "Reset to AI"
    text_overlay = Column(Text, default="") # Suggested on-screen headline
    short_caption = Column(Text, default="") # Suggested post caption
    captions_json = Column(Text, nullable=True) # Subtitle cards
    social_caption = Column(Text, default="") # AI-written post caption (editable)
    social_caption_error = Column(Text, default="") # Why the last caption generation failed, if it did
    music_json = Column(Text, nullable=True) # Auto background music: {enabled, volume, track, reason, error}
    selected = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    project = relationship("Project", back_populates="clips")

class ExportRecord(Base):
    __tablename__ = "exports"

    id = Column(String, primary_key=True, index=True)
    project_id = Column(String, ForeignKey("projects.id"), index=True)
    clip_id = Column(String, nullable=False)
    output_path = Column(String, nullable=False)
    aspect_ratio = Column(String, default="9:16")
    resolution = Column(String, default="1080x1920")
    file_size_bytes = Column(Integer, default=0)
    status = Column(String, default="completed")
    created_at = Column(DateTime, default=datetime.utcnow)

    project = relationship("Project", back_populates="exports")

class SocialAccount(Base):
    """One connected social media account per platform. Tokens are stored encrypted only."""
    __tablename__ = "social_accounts"

    platform = Column(String, primary_key=True) # tiktok, instagram, threads or youtube
    status = Column(String, default="not_connected") # not_connected, connected or expired
    account_id = Column(String, nullable=True) # The platform's own id of the account
    username = Column(String, nullable=True)
    granted_scopes_json = Column(Text, default="[]") # Scopes the platform confirmed
    token_expires_at = Column(DateTime, nullable=True)
    encrypted_tokens = Column(Text, nullable=True) # Access/refresh token, encrypted (see social_tokens.py)
    connected_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class PublishJob(Base):
    """One attempt to publish an exported clip to one platform."""
    __tablename__ = "publish_jobs"

    id = Column(String, primary_key=True, index=True)
    project_id = Column(String, index=True)
    clip_id = Column(String, index=True)
    platform = Column(String, nullable=False)
    status = Column(String, default="ready") # ready, uploading, published or failed
    caption = Column(Text, default="") # The caption that was sent
    remote_id = Column(String, nullable=True) # Post id returned by the platform
    remote_url = Column(String, nullable=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

def init_db():
    Base.metadata.create_all(bind=engine)

    # Additive migration: add columns introduced after the database was created (never drops data)
    with engine.begin() as conn:
        existing = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(clip_candidates)")}
        for column, ddl in [
            ("ai_crop_keyframes_json", "TEXT"),
            ("text_overlay", "TEXT DEFAULT ''"),
            ("short_caption", "TEXT DEFAULT ''"),
            ("social_caption", "TEXT DEFAULT ''"),
            ("social_caption_error", "TEXT DEFAULT ''"),
            ("music_json", "TEXT"),
        ]:
            if column not in existing:
                conn.exec_driver_sql(f"ALTER TABLE clip_candidates ADD COLUMN {column} {ddl}")
                logger.info(f"Database migrated: added clip_candidates.{column}")

        existing = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(social_accounts)")}
        if "encrypted_tokens" not in existing:
            conn.exec_driver_sql("ALTER TABLE social_accounts ADD COLUMN encrypted_tokens TEXT")
            logger.info("Database migrated: added social_accounts.encrypted_tokens")

    # Jobs do not survive a backend restart; mark them failed so they can be retried
    # and do not block new imports forever.
    db = SessionLocal()
    try:
        stale = db.query(Project).filter(Project.status.in_(["processing", "cancelling"])).all()
        for p in stale:
            p.status = "failed"
            p.job_state = "FAILED"
            p.stage = "Error"
            p.error_message = "Processing was interrupted by a backend restart. Click Retry to resume."
        if stale:
            db.commit()
            logger.info(f"Marked {len(stale)} interrupted project(s) as failed.")
    finally:
        db.close()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
