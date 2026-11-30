"""Students of a class, their parent logins, CSV import and printable login slips.

Parent passwords are never stored or shown on screen: "print login slips"
creates fresh temporary passwords and puts them straight into the PDF.
"""

import csv
import io
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response, UploadFile, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.core.deps import ActiveUser, SchoolDb, client_ip
from app.core.pagination import Page, Paging, like, paginate
from app.models import School, Section, Student, User
from app.schemas.school import ImportResult, SlipsRequest, StudentIn, StudentOut, StudentUpdate
from app.services import accounts, audit
from app.services.access import (
    get_section,
    label,
    not_found,
    require_manage_students,
    require_view_students,
)
from app.services.slips import Slip, build_slips_pdf

router = APIRouter(tags=["students"])
MAX_IMPORT_ROWS = 200


def _out(student: Student, parent: User | None) -> StudentOut:
    return StudentOut(
        id=student.id,
        section_id=student.section_id,
        roll_number=student.roll_number,
        full_name=student.full_name,
        status=student.status,
        parent_username=parent.username if parent else None,
        parent_has_logged_in=bool(parent and not parent.must_change_password),
    )


def _student_or_404(db, student_id: UUID) -> Student:
    student = db.get(Student, student_id)
    if student is None:
        raise not_found("Student")
    return student


def _add_student(db, school: School, section: Section, roll: str, name: str) -> Student:
    """Creates the student and their parent login. Raises ValueError on a used roll number."""
    if db.scalar(
        select(Student.id).where(Student.section_id == section.id, Student.roll_number == roll)
    ):
        raise ValueError(f"roll number {roll} is already used in {label(section)}")
    username = accounts.new_parent_username(school.code)
    parent_id, _ = accounts.create_member(school.id, "parent", username, f"Parent of {name}")
    student = Student(
        school_id=school.id,
        section_id=section.id,
        roll_number=roll,
        full_name=name,
        parent_user_id=parent_id,
    )
    db.add(student)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        accounts.delete_user(parent_id)  # undo the half-made login
        raise ValueError(f"roll number {roll} is already used in {label(section)}") from None
    return student


@router.get("/sections/{section_id}/students", response_model=Page[StudentOut])
def list_students(
    section_id: UUID,
    user: ActiveUser,
    db: SchoolDb,
    paging: Paging,
    q: str = "",
    status_: Literal["active", "left", "all"] = Query("active", alias="status"),
    parent: Literal["logged_in", "not_logged_in", ""] = "",
):
    section = get_section(db, section_id)
    require_view_students(db, user, section)
    can_see_logins = user.has_role("school_admin") or _is_ct(db, user, section)
    query = (
        select(Student, User)
        .outerjoin(User, Student.parent_user_id == User.id)
        .where(Student.section_id == section.id)
    )
    if status_ != "all":
        query = query.where(Student.status == status_)
    if q.strip():
        pattern = like(q)
        query = query.where(
            or_(Student.full_name.ilike(pattern), Student.roll_number.ilike(pattern))
        )
    if parent and can_see_logins:
        query = query.where(User.must_change_password.is_(parent == "not_logged_in"))
    # Natural order for roll numbers: 2 before 10.
    query = query.order_by(func.length(Student.roll_number), Student.roll_number)
    return paginate(db, query, paging, lambda row: _out(row[0], row[1] if can_see_logins else None))


def _is_ct(db, user, section) -> bool:
    try:
        require_manage_students(db, user, section)
        return True
    except HTTPException:
        return False


@router.post("/sections/{section_id}/students", response_model=StudentOut, status_code=201)
def add_student(
    section_id: UUID, body: StudentIn, user: ActiveUser, request: Request, db: SchoolDb
):
    section = get_section(db, section_id)
    require_manage_students(db, user, section)
    school = db.get(School, user.school_id)
    try:
        student = _add_student(db, school, section, body.roll_number, body.full_name)
    except ValueError as err:
        raise HTTPException(status.HTTP_409_CONFLICT, str(err).capitalize() + ".") from None
    audit.record(
        db,
        action="student.create",
        entity_type="student",
        entity_id=student.id,
        actor_id=user.id,
        school_id=user.school_id,
        ip=client_ip(request),
        after={"class": label(section), "roll": body.roll_number, "name": body.full_name},
    )
    db.commit()
    return _out(student, db.get(User, student.parent_user_id))


@router.post("/sections/{section_id}/students/import", response_model=ImportResult)
async def import_students(
    section_id: UUID, file: UploadFile, user: ActiveUser, request: Request, db: SchoolDb
):
    """CSV with a header row: roll_number,full_name. Good rows are added; bad rows are listed."""
    section = get_section(db, section_id)
    require_manage_students(db, user, section)
    raw = await file.read(200_000)
    try:
        text = raw.decode("utf-8-sig")  # Excel adds a BOM to UTF-8 CSVs
    except UnicodeDecodeError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Save the file as CSV UTF-8 and try again."
        ) from None
    reader = csv.DictReader(io.StringIO(text))
    headers = {h.strip().lower() for h in (reader.fieldnames or [])}
    if not {"roll_number", "full_name"} <= headers:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "The first row must be the headings: roll_number,full_name",
        )

    school = db.get(School, user.school_id)
    created, errors = 0, []
    for line_no, row in enumerate(reader, start=2):
        if line_no - 1 > MAX_IMPORT_ROWS:
            errors.append(f"Stopped after {MAX_IMPORT_ROWS} students. Import the rest separately.")
            break
        row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        roll, name = row.get("roll_number", ""), row.get("full_name", "")
        if not roll and not name:
            continue  # blank line
        if not roll or len(roll) > 20 or len(name) < 2 or len(name) > 200:
            errors.append(f"Line {line_no}: needs a roll number and a full name.")
            continue
        try:
            _add_student(db, school, section, roll, name)
            db.commit()
            created += 1
        except ValueError as err:
            errors.append(f"Line {line_no}: {err}.")
    audit.record(
        db,
        action="student.import",
        entity_type="student",
        actor_id=user.id,
        school_id=user.school_id,
        ip=client_ip(request),
        after={"class": label(section), "created": created, "errors": len(errors)},
    )
    db.commit()
    return ImportResult(created=created, errors=errors)


@router.patch("/students/{student_id}", response_model=StudentOut)
def update_student(
    student_id: UUID, body: StudentUpdate, user: ActiveUser, request: Request, db: SchoolDb
):
    student = _student_or_404(db, student_id)
    require_manage_students(db, user, db.get(Section, student.section_id))
    changes = body.model_dump(exclude_none=True)
    before = {k: getattr(student, k) for k in changes}
    for key, value in changes.items():
        setattr(student, key, value.strip() if isinstance(value, str) else value)
    audit.record(
        db,
        action="student.update",
        entity_type="student",
        entity_id=student.id,
        actor_id=user.id,
        school_id=user.school_id,
        before=before,
        after=changes,
        ip=client_ip(request),
    )
    try:
        db.commit()
    except IntegrityError:
        raise HTTPException(status.HTTP_409_CONFLICT, "That roll number is already used.") from None
    return _out(student, db.get(User, student.parent_user_id) if student.parent_user_id else None)


@router.post("/sections/{section_id}/parent-slips")
def parent_slips(
    section_id: UUID, body: SlipsRequest, user: ActiveUser, request: Request, db: SchoolDb
):
    """Creates fresh temporary passwords and returns them as printable slips (PDF).

    Parents who already chose their own password are skipped, unless
    include_active_parents is true (for example, a parent forgot it)."""
    section = get_section(db, section_id)
    require_manage_students(db, user, section)
    query = (
        select(Student, User)
        .join(User, Student.parent_user_id == User.id)
        .where(Student.section_id == section.id, Student.status == "active")
    )
    if body.student_ids is not None:
        query = query.where(Student.id.in_(body.student_ids))
    rows = sorted(db.execute(query).all(), key=lambda r: (len(r[0].roll_number), r[0].roll_number))

    slips = []
    for student, parent in rows:
        if not parent.must_change_password and not body.include_active_parents:
            continue
        password = accounts.reset_password(parent.id)
        slips.append(
            Slip(student.full_name, label(section), student.roll_number, parent.username, password)
        )
    if not slips:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Every selected parent has already set their own password. "
            "Choose 'include parents who logged in' to reset them.",
        )
    audit.record(
        db,
        action="parent.print_slips",
        entity_type="section",
        entity_id=section.id,
        actor_id=user.id,
        school_id=user.school_id,
        ip=client_ip(request),
        after={"class": label(section), "slips": len(slips)},
    )
    db.commit()
    school = db.get(School, user.school_id)
    pdf = build_slips_pdf(school.name, slips)
    filename = f"parent-logins-{label(section)}.pdf"
    return Response(
        pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )
