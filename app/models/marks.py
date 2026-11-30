"""Marks: each student's mark in an exam, entered by the subject's teacher."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Numeric,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.mixins import IdMixin, SchoolOwnedMixin, TimestampMixin

PASS_PERCENT = 35  # Tamil Nadu: 35 % to pass


class ExamMark(IdMixin, TimestampMixin, SchoolOwnedMixin, Base):
    """One student's result in one exam: a mark (half marks allowed), or Absent."""

    __tablename__ = "exam_marks"
    __table_args__ = (
        UniqueConstraint("exam_id", "student_id"),
        CheckConstraint(
            "(absent AND marks IS NULL) OR (NOT absent AND marks IS NOT NULL AND marks >= 0)",
            name="mark_or_absent",
        ),
    )

    exam_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("students.id", ondelete="CASCADE"), index=True
    )
    section_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("sections.id", ondelete="CASCADE"), index=True
    )
    marks: Mapped[Decimal | None] = mapped_column(Numeric(5, 1), nullable=True)
    absent: Mapped[bool] = mapped_column(Boolean, default=False)
    entered_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
