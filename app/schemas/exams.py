from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.standards import STANDARD_MAX, STANDARD_MIN

QuestionType = Literal[
    "mcq", "fill_blank", "true_false", "match", "one_word", "short", "long", "custom"
]


class PatternPart(BaseModel):
    label: str = Field(default="", max_length=20)  # as printed: "I", "IX a"; empty = Part I...
    section: str = Field(default="", max_length=40)  # e.g. "Section A"
    title: str = Field(min_length=1, max_length=200)
    question_type: QuestionType
    marks_each: int = Field(ge=1, le=20)
    printed: int = Field(ge=1, le=60)
    to_answer: int = Field(ge=1, le=60)
    choice: Literal["all", "any", "either_or"] = "all"
    options: int = Field(default=4, ge=2, le=5)  # choices per multiple-choice question
    example: str = Field(default="", max_length=600)  # a real item: new questions copy its format
    layout: Literal["list", "passage", "pairs"] = "list"
    option_style: Literal["(a)", "a.", "a)", "அ)"] = "(a)"
    compulsory: list[int] = Field(default_factory=list, max_length=20)
    instructions: str = Field(default="", max_length=300)
    # Different marks per question, as printed ("3 + 2 = 5"): one entry per printed question.
    marks_list: list[int] = Field(default_factory=list, max_length=60)
    # Different kinds of item in one group ("State True or False", "Circle the odd one").
    item_kinds: list[str] = Field(default_factory=list, max_length=60)
    subparts: bool = False  # items have lettered sub-parts (a. b. / அ) ஆ))
    map_places: int = Field(default=0, ge=0, le=20)  # places listed in a map question
    marks_text: str = Field(default="", max_length=40)  # the marks as printed: "5 x 1 = 5"


class PatternIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    total_marks: int = Field(ge=5, le=300)
    duration_minutes: int = Field(default=180, ge=15, le=300)
    instructions: str = Field(default="", max_length=1000)
    exam_title: str = Field(
        default="", max_length=120
    )  # as printed, e.g. FIRST TERM - SUMMATIVE EXAM
    numbering: Literal["continuous", "per_part"] = "continuous"
    parts: list[PatternPart] = Field(min_length=1, max_length=30)
    # The sample paper's own questions (read from it), so new papers don't copy them.
    sample_questions: list[str] = Field(default_factory=list, max_length=300)


class PatternOut(PatternIn):
    id: UUID
    source: str
    created_at: datetime
    marks_from_parts: int
    problems: list[str]


class PatternDraft(BaseModel):
    """A pattern not yet saved: the default, or one read from a sample paper."""

    pattern: PatternIn
    marks_from_parts: int
    problems: list[str]


class PatternOption(BaseModel):
    id: UUID
    name: str
    total_marks: int


class BookShare(BaseModel):
    """One book in the portion and its share of the paper's marks (all shares = 100 %)."""

    textbook_id: UUID
    percent: int = Field(ge=1, le=100)


class BookShareOut(BookShare):
    title: str = ""


class ExamIn(BaseModel):
    academic_year_id: UUID | None = None  # None = the current year
    exam_type: Literal["quarterly", "half_yearly", "annual"]
    standard: int = Field(ge=STANDARD_MIN, le=STANDARD_MAX)
    subject_id: UUID
    exam_date: date | None = None
    pattern_id: UUID | None = None
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    paper_setter_id: UUID | None = None
    textbook_ids: list[UUID] = Field(default_factory=list, max_length=6)
    portion_chapter_ids: list[UUID] = Field(default_factory=list, max_length=80)
    # Share of marks per book (e.g. Term 1 20 %, Term 2 80 %). When given, it decides the
    # books; when empty, the books in textbook_ids share the marks equally.
    book_shares: list[BookShare] = Field(default_factory=list, max_length=6)
    # Maximum marks when the exam has no pattern (marks entered by hand).
    max_marks: int | None = Field(default=None, ge=1, le=500)


class ExamUpdate(BaseModel):
    exam_date: date | None = None
    pattern_id: UUID | None = None
    difficulty: Literal["easy", "medium", "hard"] | None = None
    paper_setter_id: UUID | None = None
    textbook_ids: list[UUID] | None = None
    portion_chapter_ids: list[UUID] | None = None
    book_shares: list[BookShare] | None = None
    max_marks: int | None = Field(default=None, ge=1, le=500)


class ExamOut(BaseModel):
    id: UUID
    academic_year_id: UUID
    year_name: str
    exam_type: str
    standard: int
    subject_id: UUID
    subject_name: str
    exam_date: date | None
    pattern_id: UUID | None
    pattern_name: str | None
    total_marks: int | None
    difficulty: str
    book_back_percent: int  # share of marks from book back questions
    paper_setter_id: UUID | None
    paper_setter_name: str | None
    textbook_ids: list[UUID]
    portion_chapter_ids: list[UUID]
    book_shares: list[BookShareOut] = []
    max_marks: int | None = None  # set on the exam (used when there is no pattern)
    portion_labels: list[str]
    status: str
    created_at: datetime


class PortionChapter(BaseModel):
    id: UUID
    number: int
    title: str
    start_page: int
    end_page: int
    has_book_back: bool  # end-of-unit exercises were found


class PortionBook(BaseModel):
    id: UUID
    title: str
    term: int
    chapters: list[PortionChapter]


class SetterOption(BaseModel):
    id: UUID
    full_name: str
    sections: list[str]  # the classes of this standard they teach the subject in
