from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.standards import STANDARD_MAX, STANDARD_MIN


class ChapterOut(BaseModel):
    id: UUID
    number: int
    title: str
    start_page: int
    end_page: int
    chunk_count: int
    exercise_chunk_count: int = 0  # passages from the "book back" exercises


class TextbookOut(BaseModel):
    id: UUID
    title: str
    standard: int
    subject: str
    term: int
    source_filename: str
    file_size: int
    page_count: int
    chunk_count: int
    ocr_pages: int
    status: str
    progress: int
    message: str
    created_at: datetime
    updated_at: datetime
    chapter_count: int = 0


class TextbookDetail(TextbookOut):
    chapters: list[ChapterOut]


class TextbookUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=200)
    standard: int | None = Field(default=None, ge=STANDARD_MIN, le=STANDARD_MAX)
    subject: str | None = Field(default=None, min_length=2, max_length=80)
    term: int | None = Field(default=None, ge=0, le=3)


class PageText(BaseModel):
    page: int
    text: str


# ------------------------------------------------------------------ teachers


class LibraryBook(BaseModel):
    id: UUID
    title: str
    standard: int
    subject: str
    term: int
    chapters: list[ChapterOut]


class ThreadIn(BaseModel):
    textbook_id: UUID
    chapter_ids: list[UUID] = Field(default_factory=list, max_length=60)


class Citation(BaseModel):
    n: int
    chapter_number: int
    chapter_title: str
    page: int
    text: str


class MessageOut(BaseModel):
    id: UUID
    role: str
    content: str
    citations: list[Citation]
    created_at: datetime


class ThreadOut(BaseModel):
    id: UUID
    title: str
    textbook_id: UUID
    textbook_title: str
    chapter_ids: list[UUID]
    chapter_labels: list[str]
    created_at: datetime
    updated_at: datetime


class ThreadDetail(ThreadOut):
    messages: list[MessageOut]


class QuestionIn(BaseModel):
    content: str = Field(min_length=2, max_length=2000)


class Exchange(BaseModel):
    """The teacher's question and the assistant's answer, as saved."""

    question: MessageOut
    answer: MessageOut
    found: bool
