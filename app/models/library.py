"""The shared textbook library and background jobs.

Textbooks and chapters are shared by every school (State Board books are the
same everywhere): any signed-in session may READ them, only platform code
(the master admin's endpoints and the worker) may change them.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.mixins import IdMixin, TimestampMixin

TEXTBOOK_STATUSES = ("queued", "processing", "ready", "failed")
JOB_STATUSES = ("queued", "running", "done", "failed")


class Textbook(IdMixin, TimestampMixin, Base):
    __tablename__ = "textbooks"
    __table_args__ = (
        CheckConstraint("standard BETWEEN 1 AND 12", name="standard"),
        CheckConstraint("term BETWEEN 0 AND 3", name="term"),  # 0 = the whole year
        CheckConstraint(f"status IN {TEXTBOOK_STATUSES}", name="status"),
    )

    title: Mapped[str] = mapped_column(String(200))
    standard: Mapped[int] = mapped_column(SmallInteger, index=True)
    subject: Mapped[str] = mapped_column(String(80))  # matched to school subjects by name
    term: Mapped[int] = mapped_column(SmallInteger, default=0)
    source_filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(300))
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    ocr_pages: Mapped[int] = mapped_column(Integer, default=0)  # pages that needed OCR
    status: Mapped[str] = mapped_column(String(20), default="queued")
    progress: Mapped[int] = mapped_column(SmallInteger, default=0)  # 0 to 100
    message: Mapped[str] = mapped_column(String(500), default="")
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    chapters: Mapped[list["Chapter"]] = relationship(
        back_populates="textbook", cascade="all, delete-orphan", order_by="Chapter.number"
    )


class Chapter(IdMixin, TimestampMixin, Base):
    __tablename__ = "chapters"

    textbook_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("textbooks.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[int] = mapped_column(SmallInteger)
    title: Mapped[str] = mapped_column(String(300))
    start_page: Mapped[int] = mapped_column(Integer)  # 1-based, inclusive
    end_page: Mapped[int] = mapped_column(Integer)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    # Passages from the end-of-unit exercises ("book back" questions).
    exercise_chunk_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    textbook: Mapped[Textbook] = relationship(back_populates="chapters")


class Job(IdMixin, TimestampMixin, Base):
    """Long-running work done by the background worker, with progress."""

    __tablename__ = "jobs"
    __table_args__ = (CheckConstraint(f"status IN {JOB_STATUSES}", name="status"),)

    kind: Mapped[str] = mapped_column(String(40))  # e.g. ingest_textbook
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    progress: Mapped[int] = mapped_column(SmallInteger, default=0)
    message: Mapped[str] = mapped_column(Text, default="")
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0)
    school_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("schools.id", ondelete="CASCADE"), index=True
    )  # empty for library jobs
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
