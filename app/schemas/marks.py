"""Marks entered by subject teachers (Phase 4)."""

from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel, Field


class SectionProgress(BaseModel):
    section_id: UUID
    label: str  # e.g. "7-A"
    students: int
    entered: int  # students with a mark or Absent
    can_edit: bool  # only the section's subject teacher


class MarkableExam(BaseModel):
    """An exam a teacher marks (or the principal views), with each section's progress."""

    exam_id: UUID
    title: str  # e.g. "Quarterly Examination - Standard 7 Science"
    exam_type: str
    standard: int
    subject_name: str
    exam_date: date | None
    max_marks: int | None  # None: the exam has no pattern and no maximum marks yet
    sections: list[SectionProgress]


class MarkRow(BaseModel):
    student_id: UUID
    roll_number: str
    full_name: str
    marks: float | None
    absent: bool
    entered_by_name: str = ""
    updated_at: datetime | None = None


class MarkSheet(BaseModel):
    exam_id: UUID
    title: str
    subject_name: str
    section_id: UUID
    section_label: str
    max_marks: int
    pass_percent: int
    can_edit: bool
    rows: list[MarkRow]


class MarkEntry(BaseModel):
    """One student's mark to save. marks=None and absent=False clears the student's mark."""

    student_id: UUID
    marks: float | None = Field(default=None, ge=0)
    absent: bool = False


class MarksSave(BaseModel):
    section_id: UUID
    entries: list[MarkEntry] = Field(min_length=1, max_length=200)


class MarksUploadResult(BaseModel):
    saved: int
    errors: list[str]  # e.g. "Row 7: 85 is more than the maximum (60)."
