"""Teachers' conversations with the book chatbot (private to each teacher)."""

import uuid
from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.mixins import IdMixin, SchoolOwnedMixin, TimestampMixin


class ChatThread(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    __tablename__ = "chat_threads"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    textbook_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("textbooks.id", ondelete="CASCADE")
    )
    chapter_ids: Mapped[list] = mapped_column(JSON, default=list)  # empty = whole book
    title: Mapped[str] = mapped_column(String(200), default="New conversation")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ChatMessage(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    __tablename__ = "chat_messages"
    __table_args__ = (CheckConstraint("role IN ('user', 'assistant')", name="role"),)

    thread_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("chat_threads.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(10))
    content: Mapped[str] = mapped_column(Text)
    citations: Mapped[list] = mapped_column(JSON, default=list)  # [{n, chapter, page, text}]
