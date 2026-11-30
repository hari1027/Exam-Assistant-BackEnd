"""Who may see or change which class. All queries run on a school-scoped
session, so they can only ever find rows of the caller's own school."""

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import CurrentUser
from app.models import AcademicYear, ClassTeacherAssignment, Section, TeachingAssignment


def not_found(what: str) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, f"{what} not found.")


def forbidden(message: str = "You don't have access to this class.") -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, message)


def label(section: Section) -> str:
    return f"{section.standard}-{section.name}"


def current_year(db: Session) -> AcademicYear | None:
    return db.scalar(select(AcademicYear).where(AcademicYear.is_current.is_(True)))


def year_or_current(db: Session, year_id: UUID | None) -> AcademicYear:
    year = db.get(AcademicYear, year_id) if year_id else current_year(db)
    if year is None:
        raise not_found("Academic year" if year_id else "A current academic year")
    return year


def get_section(db: Session, section_id: UUID) -> Section:
    section = db.get(Section, section_id)
    if section is None:  # also what another school's section id looks like
        raise not_found("Class")
    return section


def is_class_teacher(db: Session, user_id: UUID, section_id: UUID) -> bool:
    return (
        db.scalar(
            select(ClassTeacherAssignment.id).where(
                ClassTeacherAssignment.section_id == section_id,
                ClassTeacherAssignment.teacher_user_id == user_id,
            )
        )
        is not None
    )


def teaches(db: Session, user_id: UUID, section_id: UUID) -> bool:
    return (
        db.scalar(
            select(TeachingAssignment.id).where(
                TeachingAssignment.section_id == section_id,
                TeachingAssignment.teacher_user_id == user_id,
            )
        )
        is not None
    )


def require_manage_students(db: Session, user: CurrentUser, section: Section) -> None:
    """School admin, or the class teacher of this section."""
    if user.has_role("school_admin"):
        return
    if user.has_role("teacher") and is_class_teacher(db, user.id, section.id):
        return
    raise forbidden("Only the school admin or this class's class teacher can do this.")


def require_view_students(db: Session, user: CurrentUser, section: Section) -> None:
    """School admin, the class teacher, or a teacher who teaches this section."""
    if user.has_role("school_admin"):
        return
    if user.has_role("teacher") and (
        is_class_teacher(db, user.id, section.id) or teaches(db, user.id, section.id)
    ):
        return
    raise forbidden()
