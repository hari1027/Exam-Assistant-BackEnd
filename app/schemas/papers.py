from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel, Field


class QuestionOut(BaseModel):
    id: UUID
    number: int  # through the whole paper (used in the chat: "question 7")
    display_number: int  # as printed: restarts in each part when the paper does
    variant: str
    part_index: int
    slot: int
    kind: str  # book_back or lesson
    question_type: str
    marks: int
    text: str
    options: list
    answer: str
    marking_points: list
    chapter_label: str
    page: int
    difficulty: str


class PartOut(BaseModel):
    label: str
    section: str = ""
    options: int = 4
    option_style: str = "(a)"
    layout: str = "list"
    passage: str = ""
    example: str = ""
    title: str
    question_type: str
    marks_each: int
    marks_text: str = ""  # the heading's marks as printed, e.g. "3 + 2 = 5"
    printed: int
    to_answer: int
    choice: str
    marks: int
    questions: list[QuestionOut]


class Issue(BaseModel):
    level: str  # error (blocks submitting) or warning
    message: str
    question_id: UUID | None = None


class ChatLine(BaseModel):
    role: str
    content: str
    created_at: datetime


class BookSplit(BaseModel):
    """A book's share of the paper: asked for (percent) and actual."""

    textbook_id: str
    title: str
    percent: int
    target_marks: float
    marks: float
    actual_percent: int


class PaperOut(BaseModel):
    id: UUID
    exam_id: UUID
    title: str  # e.g. "Quarterly Examination 2026-27, Standard 7 Science"
    exam_type: str
    standard: int
    subject_name: str
    exam_date: date | None
    difficulty: str
    book_back_target: int  # percent of marks
    book_back_actual: int
    total_marks: int
    marks_actual: int  # what the questions on the paper add up to now
    duration_minutes: int
    instructions: str
    exam_title: str
    numbering: str
    status: str
    message: str
    progress: int
    review_comment: str
    setter_name: str | None
    parts: list[PartOut]
    issues: list[Issue]
    can_edit: bool
    can_review: bool
    can_download: bool
    last_change: str | None  # what Undo would undo
    chat: list[ChatLine]
    book_split: list[BookSplit] = []  # marks per book, when the exam has several


class MyExam(BaseModel):
    exam_id: UUID
    title: str
    exam_date: date | None
    paper_id: UUID | None
    status: str  # not_started, generating, draft, submitted, returned, approved
    ready_to_generate: bool  # the exam has a pattern and a portion
    missing: str  # what the principal still needs to set, if anything


class PaperListItem(BaseModel):
    id: UUID
    exam_id: UUID
    title: str
    setter_name: str | None
    status: str
    submitted_at: date | None


class RegenerateIn(BaseModel):
    mode: str = Field(default="different", pattern="^(different|harder|easier)$")
    instruction: str = Field(default="", max_length=300)


class QuestionEdit(BaseModel):
    text: str | None = Field(default=None, min_length=2, max_length=2000)
    options: list[str] | None = Field(default=None, max_length=6)
    answer: str | None = Field(default=None, max_length=3000)
    marking_points: list[dict] | None = None


class ChatIn(BaseModel):
    message: str = Field(min_length=2, max_length=1000)


class ChatReply(BaseModel):
    reply: str
    changes: list[str]
    paper: PaperOut


class ReturnIn(BaseModel):
    comment: str = Field(min_length=3, max_length=2000)
