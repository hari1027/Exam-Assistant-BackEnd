"""Exams and question-paper patterns (Phase 3)."""

import uuid
from datetime import date

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Date,
    ForeignKey,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.mixins import IdMixin, SchoolOwnedMixin, TimestampMixin

EXAM_TYPES = ("quarterly", "half_yearly", "annual")
DIFFICULTIES = ("easy", "medium", "hard")
# Share of the paper's marks from "book back" (end-of-unit exercise) questions.
BOOK_BACK_SHARE = {"easy": 0.9, "medium": 0.8, "hard": 0.7}


class ExamPattern(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    """The layout of a question paper: its parts, marks and choices.

    parts is a list of:
      {"label": "Part I", "title": "Choose the correct answer", "question_type": "mcq",
       "marks_each": 1, "printed": 10, "to_answer": 10, "choice": "all",
       "compulsory": [], "instructions": ""}
    choice: "all" (answer every question), "any" (answer to_answer of printed),
    or "either_or" (printed pairs, answer one of each pair).
    """

    __tablename__ = "exam_patterns"
    __table_args__ = (UniqueConstraint("school_id", "name"),)

    name: Mapped[str] = mapped_column(String(120))
    total_marks: Mapped[int] = mapped_column(SmallInteger)
    duration_minutes: Mapped[int] = mapped_column(SmallInteger, default=180)
    instructions: Mapped[str] = mapped_column(Text, default="")
    # As printed on the school's paper, e.g. "FIRST TERM - SUMMATIVE EXAM".
    exam_title: Mapped[str] = mapped_column(String(120), default="", server_default="")
    # continuous (1, 2, 3... through the paper) or per_part (each group starts at 1).
    numbering: Mapped[str] = mapped_column(
        String(12), default="continuous", server_default="continuous"
    )
    parts: Mapped[list] = mapped_column(JSON, default=list)
    source: Mapped[str] = mapped_column(String(20), default="custom")  # default, sample, custom
    sample_storage_key: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL")
    )


class Exam(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    """One subject's paper for one standard, e.g. Standard 7 Science, Quarterly 2026-27."""

    __tablename__ = "exams"
    __table_args__ = (
        UniqueConstraint("academic_year_id", "exam_type", "standard", "subject_id"),
        CheckConstraint(f"exam_type IN {EXAM_TYPES}", name="exam_type"),
        CheckConstraint(f"difficulty IN {DIFFICULTIES}", name="difficulty"),
        CheckConstraint("standard BETWEEN 1 AND 12", name="standard"),
    )

    academic_year_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("academic_years.id", ondelete="CASCADE"), index=True
    )
    exam_type: Mapped[str] = mapped_column(String(20))
    standard: Mapped[int] = mapped_column(SmallInteger)
    subject_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("subjects.id", ondelete="CASCADE"), index=True
    )
    exam_date: Mapped[date | None] = mapped_column(Date)
    textbook_ids: Mapped[list] = mapped_column(JSON, default=list)  # books in the portion
    portion_chapter_ids: Mapped[list] = mapped_column(JSON, default=list)  # chosen chapters
    # Share of the paper's marks from each book, e.g. Term 1 20 % and Term 2 80 %:
    # [{"textbook_id": "...", "percent": 20}, ...], adding up to 100.
    book_shares: Mapped[list] = mapped_column(JSON, default=list)
    # The exam's maximum marks when it has no pattern (marks entered by hand).
    max_marks: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    pattern_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("exam_patterns.id", ondelete="SET NULL")
    )
    difficulty: Mapped[str] = mapped_column(String(10), default="medium")
    paper_setter_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(20), default="scheduled")


PAPER_STATUSES = ("draft", "generating", "submitted", "approved", "returned")


class QuestionPaper(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    """The paper for one exam. The pattern is copied in when the paper is made, so
    later edits to the school's pattern never change a paper already prepared."""

    __tablename__ = "question_papers"
    __table_args__ = (
        UniqueConstraint("exam_id"),
        CheckConstraint(f"status IN {PAPER_STATUSES}", name="status"),
    )

    exam_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("exams.id", ondelete="CASCADE"))
    pattern: Mapped[dict] = mapped_column(JSON, default=dict)  # a copy of the exam's pattern
    status: Mapped[str] = mapped_column(String(20), default="draft")
    message: Mapped[str] = mapped_column(String(500), default="")  # progress or last error
    progress: Mapped[int] = mapped_column(SmallInteger, default=0)
    review_comment: Mapped[str] = mapped_column(Text, default="")  # the principal's note
    submitted_at: Mapped[date | None] = mapped_column(Date)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL")
    )


class PaperQuestion(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    """One question in a paper. A part has slots 1..printed; an either/or slot holds
    two questions, variant "a" and "b"."""

    __tablename__ = "paper_questions"

    paper_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("question_papers.id", ondelete="CASCADE"), index=True
    )
    part_index: Mapped[int] = mapped_column(SmallInteger)
    slot: Mapped[int] = mapped_column(SmallInteger)  # 1-based within the part
    variant: Mapped[str] = mapped_column(String(1), default="")  # "", "a" or "b"
    kind: Mapped[str] = mapped_column(String(10), default="lesson")  # book_back or lesson
    question_type: Mapped[str] = mapped_column(String(20))
    marks: Mapped[int] = mapped_column(SmallInteger)
    text: Mapped[str] = mapped_column(Text)
    options: Mapped[list] = mapped_column(JSON, default=list)  # MCQ options, or match pairs
    answer: Mapped[str] = mapped_column(Text, default="")
    marking_points: Mapped[list] = mapped_column(JSON, default=list)  # [{"point", "marks"}]
    chapter_id: Mapped[str] = mapped_column(String(64), default="")
    page: Mapped[int] = mapped_column(SmallInteger, default=0)
    difficulty: Mapped[str] = mapped_column(String(10), default="medium")


class PaperRevision(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    """A snapshot of every question before a change, so the change can be undone."""

    __tablename__ = "paper_revisions"

    paper_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("question_papers.id", ondelete="CASCADE"), index=True
    )
    label: Mapped[str] = mapped_column(String(200))  # what the change was
    questions: Mapped[list] = mapped_column(JSON, default=list)
    pattern: Mapped[dict] = mapped_column(JSON, default=dict)


class PaperMessage(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    """The setter's chat with the paper editor."""

    __tablename__ = "paper_messages"

    paper_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("question_papers.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(10))  # user or assistant
    content: Mapped[str] = mapped_column(Text)
