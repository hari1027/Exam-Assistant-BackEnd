"""School setup tables. Every one of them is school-owned (row-level security)."""

import uuid
from datetime import date

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    SmallInteger,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.mixins import IdMixin, SchoolOwnedMixin, TimestampMixin

STUDENT_STATUSES = ("active", "left")


class AcademicYear(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    __tablename__ = "academic_years"
    __table_args__ = (UniqueConstraint("school_id", "name"),)

    name: Mapped[str] = mapped_column(String(20))  # e.g. 2026-27
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False)


class Section(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    """A class for one year, e.g. Standard 7, section B, in 2026-27."""

    __tablename__ = "sections"
    __table_args__ = (
        UniqueConstraint("academic_year_id", "standard", "name"),
        CheckConstraint("standard BETWEEN 1 AND 12", name="standard"),
    )

    academic_year_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("academic_years.id", ondelete="CASCADE"), index=True
    )
    standard: Mapped[int] = mapped_column(SmallInteger)
    name: Mapped[str] = mapped_column(String(10))  # A, B, C ...

    academic_year: Mapped[AcademicYear] = relationship()


class Subject(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    __tablename__ = "subjects"
    __table_args__ = (
        UniqueConstraint("school_id", "standard", "name"),
        CheckConstraint("standard BETWEEN 1 AND 12", name="standard"),
    )

    standard: Mapped[int] = mapped_column(SmallInteger)
    name: Mapped[str] = mapped_column(String(80))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Student(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    __tablename__ = "students"
    __table_args__ = (
        UniqueConstraint("section_id", "roll_number"),
        CheckConstraint(f"status IN {STUDENT_STATUSES}", name="status"),
    )

    section_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("sections.id", ondelete="CASCADE"), index=True
    )
    roll_number: Mapped[str] = mapped_column(String(20))
    full_name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(10), default="active")
    parent_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), unique=True
    )

    section: Mapped[Section] = relationship()


class TeachingAssignment(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    """Teacher teaches a subject to a section. One teacher per subject per section."""

    __tablename__ = "teaching_assignments"
    __table_args__ = (UniqueConstraint("section_id", "subject_id"),)

    section_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("sections.id", ondelete="CASCADE"), index=True
    )
    subject_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("subjects.id", ondelete="CASCADE"), index=True
    )
    teacher_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )


class ClassTeacherAssignment(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    """One class teacher per section (and so per year, since sections belong to a year)."""

    __tablename__ = "class_teacher_assignments"
    __table_args__ = (UniqueConstraint("section_id"),)

    section_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("sections.id", ondelete="CASCADE"), index=True
    )
    teacher_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
