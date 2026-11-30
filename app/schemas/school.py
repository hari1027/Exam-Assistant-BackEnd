from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.standards import STANDARD_MAX, STANDARD_MIN
from app.schemas.admin import USERNAME_PATTERN

Standard = Field(ge=STANDARD_MIN, le=STANDARD_MAX)


class SchoolInfo(BaseModel):
    id: UUID
    name: str
    code: str
    address: str
    city: str


# ------------------------------------------------------------------ years


class YearIn(BaseModel):
    name: str = Field(pattern=r"^\d{4}-\d{2}$", description="For example 2026-27")
    start_date: date
    end_date: date

    @model_validator(mode="after")
    def dates_in_order(self):
        if self.end_date <= self.start_date:
            raise ValueError("The end date must be after the start date.")
        return self


class YearOut(BaseModel):
    id: UUID
    name: str
    start_date: date
    end_date: date
    is_current: bool


# ------------------------------------------------------------------ sections, subjects


class SectionsIn(BaseModel):
    academic_year_id: UUID
    standard: int = Standard
    names: list[str] = Field(min_length=1, max_length=26)

    @field_validator("names")
    @classmethod
    def clean(cls, names: list[str]) -> list[str]:
        cleaned = [n.strip().upper() for n in names if n.strip()]
        if not cleaned or any(len(n) > 10 for n in cleaned):
            raise ValueError("Section names must be 1 to 10 characters, for example A, B, C.")
        return list(dict.fromkeys(cleaned))  # remove duplicates, keep order


class SectionRename(BaseModel):
    name: str = Field(min_length=1, max_length=10)


class SectionOut(BaseModel):
    id: UUID
    academic_year_id: UUID
    standard: int
    name: str
    label: str  # e.g. "7-B"
    student_count: int = 0
    class_teacher_id: UUID | None = None
    class_teacher_name: str | None = None


class SubjectIn(BaseModel):
    standard: int = Standard
    name: str = Field(min_length=2, max_length=80)


class SubjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    is_active: bool | None = None


class SubjectOut(BaseModel):
    id: UUID
    standard: int
    name: str
    is_active: bool


# ------------------------------------------------------------------ teachers


class TeacherIn(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN)
    full_name: str = Field(min_length=2, max_length=200)

    @field_validator("username", mode="before")
    @classmethod
    def lower(cls, v: str) -> str:
        return str(v).strip().lower()


class TeacherUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=200)
    is_active: bool | None = None


class TeacherOut(BaseModel):
    id: UUID
    username: str
    full_name: str
    is_active: bool
    must_change_password: bool
    last_login_at: datetime | None
    subjects_taught: int = 0
    class_teacher_of: str | None = None


class TeacherOption(BaseModel):
    id: UUID
    full_name: str
    class_teacher_of: str | None = None  # this year's class, e.g. 7-A


# ------------------------------------------------------------------ assignments


class AssignmentItem(BaseModel):
    section_id: UUID
    subject_id: UUID
    teacher_id: UUID | None  # None removes the assignment


class AssignmentsIn(BaseModel):
    items: list[AssignmentItem] = Field(max_length=2000)


class AssignmentGrid(BaseModel):
    academic_year_id: UUID
    sections: list[SectionOut]
    subjects: list[SubjectOut]
    teachers: list[TeacherOut]
    assignments: list[AssignmentItem]


class ClassTeacherItem(BaseModel):
    section_id: UUID
    teacher_id: UUID | None


class ClassTeachersIn(BaseModel):
    items: list[ClassTeacherItem] = Field(max_length=500)


class MyClass(BaseModel):
    section_id: UUID
    label: str


class MySubject(BaseModel):
    section_id: UUID
    section_label: str
    subject_id: UUID
    subject_name: str


class MyWork(BaseModel):
    academic_year: YearOut | None
    teaching: list[MySubject]
    class_teacher_of: MyClass | None


# ------------------------------------------------------------------ students


class StudentIn(BaseModel):
    roll_number: str = Field(min_length=1, max_length=20)
    full_name: str = Field(min_length=2, max_length=200)

    @field_validator("roll_number", "full_name")
    @classmethod
    def strip(cls, v: str) -> str:
        return v.strip()


class StudentUpdate(BaseModel):
    roll_number: str | None = Field(default=None, min_length=1, max_length=20)
    full_name: str | None = Field(default=None, min_length=2, max_length=200)
    status: str | None = Field(default=None, pattern=r"^(active|left)$")


class StudentOut(BaseModel):
    id: UUID
    section_id: UUID
    roll_number: str
    full_name: str
    status: str
    parent_username: str | None
    parent_has_logged_in: bool


class ImportResult(BaseModel):
    created: int
    errors: list[str]  # e.g. "Line 4: roll number 12 is already used"


class SlipsRequest(BaseModel):
    student_ids: list[UUID] | None = None  # None = every student in the section
    include_active_parents: bool = False  # also reset parents who set their own password


# ------------------------------------------------------------------ audit


class AuditChange(BaseModel):
    field: str
    before: str | None
    after: str | None


class AuditEntry(BaseModel):
    id: UUID
    created_at: datetime
    action: str
    category: str  # e.g. "student", "teacher"
    summary: str  # plain-language description, e.g. "Added student Arun (roll 12) to 7-A"
    actor_name: str
    actor_username: str | None
    ip_address: str
    changes: list[AuditChange]
