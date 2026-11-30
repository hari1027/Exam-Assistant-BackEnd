"""Teachers, the year-start assignment grid, and class teachers."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import exists, func, or_, select

from app.core.deps import SchoolAdmin, SchoolDb, Teacher, client_ip
from app.core.pagination import Page, Paging, like, paginate
from app.core.standards import STANDARD_MAX, STANDARD_MIN
from app.models import (
    ClassTeacherAssignment,
    SchoolMembership,
    Section,
    Subject,
    TeachingAssignment,
    User,
)
from app.schemas.admin import TemporaryPassword
from app.schemas.school import (
    AssignmentGrid,
    AssignmentItem,
    AssignmentsIn,
    ClassTeachersIn,
    MyClass,
    MySubject,
    MyWork,
    SectionOut,
    SubjectOut,
    TeacherIn,
    TeacherOption,
    TeacherOut,
    TeacherUpdate,
    YearOut,
)
from app.services import accounts, audit
from app.services.access import current_year, label, not_found, year_or_current

router = APIRouter(tags=["teachers and assignments"])


# ------------------------------------------------------------------ teachers


def _teacher_membership(db, user_id: UUID) -> SchoolMembership:
    m = db.scalar(
        select(SchoolMembership).where(
            SchoolMembership.user_id == user_id, SchoolMembership.role == "teacher"
        )
    )
    if m is None:
        raise not_found("Teacher")
    return m


def _teacher_mapper(db, year_id: UUID | None):
    """Returns a function turning (user, membership active) rows into TeacherOut,
    with this year's subject counts and class-teacher classes looked up once."""
    taught, classes = {}, {}
    if year_id:
        taught = dict(
            db.execute(
                select(TeachingAssignment.teacher_user_id, func.count())
                .join(Section)
                .where(Section.academic_year_id == year_id)
                .group_by(TeachingAssignment.teacher_user_id)
            ).all()
        )
        classes = {
            ct.teacher_user_id: label(sec)
            for ct, sec in db.execute(
                select(ClassTeacherAssignment, Section)
                .join(Section)
                .where(Section.academic_year_id == year_id)
            ).all()
        }

    def to_out(row) -> TeacherOut:
        u, active = row
        return TeacherOut(
            id=u.id,
            username=u.username,
            full_name=u.full_name,
            is_active=active,
            must_change_password=u.must_change_password,
            last_login_at=u.last_login_at,
            subjects_taught=taught.get(u.id, 0),
            class_teacher_of=classes.get(u.id),
        )

    return to_out


def _teacher_query():
    return (
        select(User, SchoolMembership.is_active)
        .join(SchoolMembership, SchoolMembership.user_id == User.id)
        .where(SchoolMembership.role == "teacher")
    )


def _teachers(db, year_id: UUID | None) -> list[TeacherOut]:
    to_out = _teacher_mapper(db, year_id)
    return [to_out(r) for r in db.execute(_teacher_query().order_by(User.full_name)).all()]


@router.get("/teachers", response_model=Page[TeacherOut])
def list_teachers(
    _: SchoolAdmin,
    db: SchoolDb,
    paging: Paging,
    q: str = "",
    status_: Literal["active", "disabled", ""] = Query("", alias="status"),
    class_teacher: Literal["yes", "no", ""] = "",
):
    year = current_year(db)
    query = _teacher_query()
    if q.strip():
        pattern = like(q)
        query = query.where(or_(User.full_name.ilike(pattern), User.username.ilike(pattern)))
    if status_:
        query = query.where(SchoolMembership.is_active.is_(status_ == "active"))
    if class_teacher and year:
        is_ct = exists(
            select(ClassTeacherAssignment.id)
            .join(Section)
            .where(
                ClassTeacherAssignment.teacher_user_id == User.id,
                Section.academic_year_id == year.id,
            )
        )
        query = query.where(is_ct if class_teacher == "yes" else ~is_ct)
    return paginate(
        db, query.order_by(User.full_name), paging, _teacher_mapper(db, year.id if year else None)
    )


@router.get("/teachers/options", response_model=list[TeacherOption])
def teacher_options(_: SchoolAdmin, db: SchoolDb):
    """Active teachers, for pickers (not a table), with this year's class-teacher class."""
    year = current_year(db)
    classes = {}
    if year:
        classes = {
            ct.teacher_user_id: label(sec)
            for ct, sec in db.execute(
                select(ClassTeacherAssignment, Section)
                .join(Section)
                .where(Section.academic_year_id == year.id)
            ).all()
        }
    rows = db.scalars(
        select(User)
        .join(SchoolMembership, SchoolMembership.user_id == User.id)
        .where(SchoolMembership.role == "teacher", SchoolMembership.is_active.is_(True))
        .order_by(User.full_name)
    )
    return [
        TeacherOption(id=u.id, full_name=u.full_name, class_teacher_of=classes.get(u.id))
        for u in rows
    ]


@router.post("/teachers", response_model=TemporaryPassword, status_code=201)
def create_teacher(body: TeacherIn, admin: SchoolAdmin, request: Request, db: SchoolDb):
    try:
        user_id, password = accounts.create_member(
            admin.school_id, "teacher", body.username, body.full_name
        )
    except accounts.UsernameTaken:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Username {body.username} is taken. Try adding the school code.",
        ) from None
    audit.record(
        db,
        action="teacher.create",
        entity_type="user",
        entity_id=user_id,
        actor_id=admin.id,
        school_id=admin.school_id,
        after={"username": body.username, "full_name": body.full_name},
        ip=client_ip(request),
    )
    db.commit()
    return TemporaryPassword(user_id=user_id, username=body.username, temporary_password=password)


@router.patch("/teachers/{user_id}", response_model=TeacherOut)
def update_teacher(
    user_id: UUID, body: TeacherUpdate, admin: SchoolAdmin, request: Request, db: SchoolDb
):
    membership = _teacher_membership(db, user_id)  # proves the teacher is in this school
    changes = body.model_dump(exclude_none=True)
    before = {}
    if "full_name" in changes:
        before["full_name"] = db.scalar(select(User.full_name).where(User.id == user_id))
        accounts.rename(user_id, changes["full_name"])
    if "is_active" in changes:
        before["is_active"] = membership.is_active
        membership.is_active = changes["is_active"]  # takes effect on their next request
    audit.record(
        db,
        action="teacher.update",
        entity_type="user",
        entity_id=user_id,
        actor_id=admin.id,
        school_id=admin.school_id,
        before=before,
        after=changes,
        ip=client_ip(request),
    )
    db.commit()
    year = current_year(db)
    return next(t for t in _teachers(db, year.id if year else None) if t.id == user_id)


@router.post("/teachers/{user_id}/reset-password", response_model=TemporaryPassword)
def reset_teacher_password(user_id: UUID, admin: SchoolAdmin, request: Request, db: SchoolDb):
    _teacher_membership(db, user_id)
    password = accounts.reset_password(user_id)
    audit.record(
        db,
        action="teacher.reset_password",
        entity_type="user",
        entity_id=user_id,
        actor_id=admin.id,
        school_id=admin.school_id,
        ip=client_ip(request),
    )
    db.commit()
    username = db.scalar(select(User.username).where(User.id == user_id))
    return TemporaryPassword(user_id=user_id, username=username, temporary_password=password)


def _active_teacher_ids(db) -> set[UUID]:
    return set(
        db.scalars(
            select(SchoolMembership.user_id).where(
                SchoolMembership.role == "teacher", SchoolMembership.is_active.is_(True)
            )
        )
    )


# ------------------------------------------------------------------ assignment grid


@router.get("/assignments", response_model=AssignmentGrid)
def assignment_grid(_: SchoolAdmin, db: SchoolDb, academic_year_id: UUID | None = None):
    from app.api.school.setup import section_out

    year = year_or_current(db, academic_year_id)
    sections = list(
        db.scalars(
            select(Section)
            .where(Section.academic_year_id == year.id)
            .order_by(Section.standard, Section.name)
        )
    )
    subjects = db.scalars(
        select(Subject).where(Subject.is_active.is_(True)).order_by(Subject.standard, Subject.name)
    )
    rows = db.scalars(
        select(TeachingAssignment).join(Section).where(Section.academic_year_id == year.id)
    )
    return AssignmentGrid(
        academic_year_id=year.id,
        sections=[section_out(db, s) for s in sections],
        subjects=[
            SubjectOut(id=s.id, standard=s.standard, name=s.name, is_active=s.is_active)
            for s in subjects
        ],
        teachers=[t for t in _teachers(db, year.id) if t.is_active],
        assignments=[
            AssignmentItem(
                section_id=a.section_id, subject_id=a.subject_id, teacher_id=a.teacher_user_id
            )
            for a in rows
        ],
    )


@router.put("/assignments", response_model=AssignmentGrid)
def save_assignments(
    body: AssignmentsIn,
    admin: SchoolAdmin,
    request: Request,
    db: SchoolDb,
    academic_year_id: UUID | None = None,
):
    """Saves changed cells of the grid. teacher_id = null clears a cell."""
    year = year_or_current(db, academic_year_id)
    sections = {
        s.id: s for s in db.scalars(select(Section).where(Section.academic_year_id == year.id))
    }
    subjects = {s.id: s for s in db.scalars(select(Subject).where(Subject.is_active.is_(True)))}
    teachers = _active_teacher_ids(db)
    existing = {
        (a.section_id, a.subject_id): a
        for a in db.scalars(
            select(TeachingAssignment).where(TeachingAssignment.section_id.in_(sections))
        )
    }

    problems, changed = [], 0
    for item in body.items:
        section, subject = sections.get(item.section_id), subjects.get(item.subject_id)
        if section is None or subject is None:
            problems.append("A class or subject was not found in this year.")
            continue
        if subject.standard != section.standard:
            problems.append(
                f"{subject.name} (Standard {subject.standard}) can't be taught in {label(section)}."
            )
            continue
        if item.teacher_id and item.teacher_id not in teachers:
            problems.append(
                f"The teacher chosen for {label(section)} {subject.name} is not an active teacher."
            )
            continue
        current = existing.get((section.id, subject.id))
        if item.teacher_id is None and current:
            db.delete(current)
            changed += 1
        elif item.teacher_id and current and current.teacher_user_id != item.teacher_id:
            current.teacher_user_id = item.teacher_id
            changed += 1
        elif item.teacher_id and not current:
            db.add(
                TeachingAssignment(
                    school_id=admin.school_id,
                    section_id=section.id,
                    subject_id=subject.id,
                    teacher_user_id=item.teacher_id,
                )
            )
            changed += 1
    if problems:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, " ".join(sorted(set(problems))))
    audit.record(
        db,
        action="assignments.save",
        entity_type="teaching_assignment",
        actor_id=admin.id,
        school_id=admin.school_id,
        after={"year": year.name, "cells_changed": changed},
        ip=client_ip(request),
    )
    db.commit()
    return assignment_grid(admin, db, year.id)


# ------------------------------------------------------------------ class teachers


@router.get("/class-teachers", response_model=Page[SectionOut])
def list_class_teachers(
    _: SchoolAdmin,
    db: SchoolDb,
    paging: Paging,
    academic_year_id: UUID | None = None,
    q: str = "",
    standard: int | None = Query(None, ge=STANDARD_MIN, le=STANDARD_MAX),
    assigned: Literal["yes", "no", ""] = "",
):
    """Classes of the year with their class teacher, searchable and filterable."""
    from app.api.school.setup import section_out

    year = year_or_current(db, academic_year_id)
    query = select(Section).where(Section.academic_year_id == year.id)
    if standard:
        query = query.where(Section.standard == standard)
    if q.strip():
        query = query.where(func.concat(Section.standard, "-", Section.name).ilike(like(q)))
    if assigned:
        has = exists(
            select(ClassTeacherAssignment.id).where(ClassTeacherAssignment.section_id == Section.id)
        )
        query = query.where(has if assigned == "yes" else ~has)
    return paginate(
        db, query.order_by(Section.standard, Section.name), paging, lambda sec: section_out(db, sec)
    )


@router.put("/class-teachers", status_code=204)
def save_class_teachers(
    body: ClassTeachersIn,
    admin: SchoolAdmin,
    request: Request,
    db: SchoolDb,
    academic_year_id: UUID | None = None,
):
    """One class teacher per class, and one class per teacher, for the year."""
    year = year_or_current(db, academic_year_id)
    sections = {
        s.id: s for s in db.scalars(select(Section).where(Section.academic_year_id == year.id))
    }
    teachers = _active_teacher_ids(db)
    current = {
        ct.section_id: ct
        for ct in db.scalars(
            select(ClassTeacherAssignment).where(ClassTeacherAssignment.section_id.in_(sections))
        )
    }

    wanted = {sid: ct.teacher_user_id for sid, ct in current.items()}
    for item in body.items:
        if item.section_id not in sections:
            raise not_found("Class")
        if item.teacher_id and item.teacher_id not in teachers:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "A chosen class teacher is not an active teacher.",
            )
        wanted[item.section_id] = item.teacher_id
    chosen = [t for t in wanted.values() if t]
    if len(chosen) != len(set(chosen)):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "A teacher can be class teacher of only one class per year.",
        )

    for section_id, teacher_id in wanted.items():
        row = current.get(section_id)
        if teacher_id is None and row:
            db.delete(row)
        elif teacher_id and row:
            row.teacher_user_id = teacher_id
        elif teacher_id:
            db.add(
                ClassTeacherAssignment(
                    school_id=admin.school_id, section_id=section_id, teacher_user_id=teacher_id
                )
            )
    db.flush()
    audit.record(
        db,
        action="class_teachers.save",
        entity_type="class_teacher_assignment",
        actor_id=admin.id,
        school_id=admin.school_id,
        ip=client_ip(request),
        after={
            "year": year.name,
            "classes": {label(sections[s]): str(t) if t else None for s, t in wanted.items()},
        },
    )
    db.commit()


# ------------------------------------------------------------------ the teacher's own view


@router.get("/my-work", response_model=MyWork)
def my_work(user: Teacher, db: SchoolDb):
    year = current_year(db)
    if year is None:
        return MyWork(academic_year=None, teaching=[], class_teacher_of=None)
    rows = db.execute(
        select(TeachingAssignment, Section, Subject)
        .join(Section, TeachingAssignment.section_id == Section.id)
        .join(Subject, TeachingAssignment.subject_id == Subject.id)
        .where(TeachingAssignment.teacher_user_id == user.id, Section.academic_year_id == year.id)
        .order_by(Section.standard, Section.name, Subject.name)
    ).all()
    ct = db.scalar(
        select(Section)
        .join(ClassTeacherAssignment)
        .where(
            ClassTeacherAssignment.teacher_user_id == user.id, Section.academic_year_id == year.id
        )
    )
    return MyWork(
        academic_year=YearOut(
            id=year.id,
            name=year.name,
            start_date=year.start_date,
            end_date=year.end_date,
            is_current=year.is_current,
        ),
        teaching=[
            MySubject(
                section_id=s.id, section_label=label(s), subject_id=sub.id, subject_name=sub.name
            )
            for _, s, sub in rows
        ],
        class_teacher_of=MyClass(section_id=ct.id, label=label(ct)) if ct else None,
    )
