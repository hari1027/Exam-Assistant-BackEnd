"""School info, academic years, sections (classes) and subjects."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.core.deps import ActiveUser, SchoolAdmin, SchoolDb, client_ip
from app.core.pagination import Page, Paging, like, paginate
from app.models import (
    AcademicYear,
    ClassTeacherAssignment,
    School,
    Section,
    Student,
    Subject,
    TeachingAssignment,
    User,
)
from app.schemas.school import (
    SchoolInfo,
    SectionOut,
    SectionRename,
    SectionsIn,
    SubjectIn,
    SubjectOut,
    SubjectUpdate,
    YearIn,
    YearOut,
)
from app.services import audit
from app.services.access import get_section, label, not_found, year_or_current

router = APIRouter(tags=["school setup"])

# Tamil Nadu State Board (Samacheer Kalvi), English medium. Schools can edit these.
DEFAULT_SUBJECTS = {
    **{
        std: ["Tamil", "English", "Mathematics", "Science", "Social Science"]
        for std in range(6, 11)
    },
    # Higher Secondary: the usual group subjects; schools remove the ones they don't offer.
    **{
        std: [
            "Tamil",
            "English",
            "Mathematics",
            "Physics",
            "Chemistry",
            "Biology",
            "Botany",
            "Zoology",
            "Computer Science",
            "Computer Applications",
            "Accountancy",
            "Commerce",
            "Economics",
            "Business Mathematics and Statistics",
            "History",
        ]
        for std in (11, 12)
    },
}


@router.get("/info", response_model=SchoolInfo)
def school_info(user: ActiveUser, db: SchoolDb):
    s = db.get(School, user.school_id)
    return SchoolInfo(id=s.id, name=s.name, code=s.code, address=s.address, city=s.city)


# ------------------------------------------------------------------ academic years


def _year_out(y: AcademicYear) -> YearOut:
    return YearOut(
        id=y.id, name=y.name, start_date=y.start_date, end_date=y.end_date, is_current=y.is_current
    )


@router.get("/years", response_model=Page[YearOut])
def list_years(_: ActiveUser, db: SchoolDb, paging: Paging, q: str = ""):
    query = select(AcademicYear).order_by(AcademicYear.start_date.desc())
    if q.strip():
        query = query.where(AcademicYear.name.ilike(like(q)))
    return paginate(db, query, paging, _year_out)


@router.get("/years/options", response_model=list[YearOut])
def year_options(_: ActiveUser, db: SchoolDb):
    """Every year, newest first, for year pickers."""
    return [
        _year_out(y)
        for y in db.scalars(select(AcademicYear).order_by(AcademicYear.start_date.desc()))
    ]


@router.post("/years", response_model=YearOut, status_code=201)
def create_year(body: YearIn, admin: SchoolAdmin, request: Request, db: SchoolDb):
    if db.scalar(select(AcademicYear).where(AcademicYear.name == body.name)):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Year {body.name} already exists.")
    first = db.scalar(select(func.count()).select_from(AcademicYear)) == 0
    year = AcademicYear(school_id=admin.school_id, is_current=first, **body.model_dump())
    db.add(year)
    db.flush()
    audit.record(
        db,
        action="year.create",
        entity_type="academic_year",
        entity_id=year.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        after={"name": body.name},
        ip=client_ip(request),
    )
    db.commit()
    return _year_out(year)


@router.post("/years/{year_id}/make-current", response_model=YearOut)
def make_current(year_id: UUID, admin: SchoolAdmin, request: Request, db: SchoolDb):
    year = db.get(AcademicYear, year_id)
    if year is None:
        raise not_found("Academic year")
    db.execute(update(AcademicYear).values(is_current=False))
    year.is_current = True
    audit.record(
        db,
        action="year.make_current",
        entity_type="academic_year",
        entity_id=year.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        after={"name": year.name},
        ip=client_ip(request),
    )
    db.commit()
    return _year_out(year)


# ------------------------------------------------------------------ sections


def section_out(db, section: Section) -> SectionOut:
    students = db.scalar(
        select(func.count())
        .select_from(Student)
        .where(Student.section_id == section.id, Student.status == "active")
    )
    ct = db.execute(
        select(User.id, User.full_name)
        .join(ClassTeacherAssignment, ClassTeacherAssignment.teacher_user_id == User.id)
        .where(ClassTeacherAssignment.section_id == section.id)
    ).first()
    return SectionOut(
        id=section.id,
        academic_year_id=section.academic_year_id,
        standard=section.standard,
        name=section.name,
        label=label(section),
        student_count=students or 0,
        class_teacher_id=ct[0] if ct else None,
        class_teacher_name=ct[1] if ct else None,
    )


@router.get("/sections", response_model=list[SectionOut])
def list_sections(
    _: ActiveUser, db: SchoolDb, academic_year_id: UUID | None = None, standard: int | None = None
):
    year = year_or_current(db, academic_year_id)
    query = select(Section).where(Section.academic_year_id == year.id)
    if standard:
        query = query.where(Section.standard == standard)
    return [section_out(db, s) for s in db.scalars(query.order_by(Section.standard, Section.name))]


@router.post("/sections", response_model=list[SectionOut], status_code=201)
def create_sections(body: SectionsIn, admin: SchoolAdmin, request: Request, db: SchoolDb):
    year = year_or_current(db, body.academic_year_id)
    existing = set(
        db.scalars(
            select(Section.name).where(
                Section.academic_year_id == year.id, Section.standard == body.standard
            )
        )
    )
    created = []
    for name in body.names:
        if name not in existing:
            section = Section(
                school_id=admin.school_id,
                academic_year_id=year.id,
                standard=body.standard,
                name=name,
            )
            db.add(section)
            created.append(section)
    db.flush()
    audit.record(
        db,
        action="section.create",
        entity_type="section",
        actor_id=admin.id,
        school_id=admin.school_id,
        ip=client_ip(request),
        after={"year": year.name, "classes": [label(s) for s in created]},
    )
    db.commit()
    return [section_out(db, s) for s in created]


@router.patch("/sections/{section_id}", response_model=SectionOut)
def rename_section(
    section_id: UUID, body: SectionRename, admin: SchoolAdmin, request: Request, db: SchoolDb
):
    section = get_section(db, section_id)
    before = label(section)
    section.name = body.name.strip().upper()
    audit.record(
        db,
        action="section.rename",
        entity_type="section",
        entity_id=section.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        before={"label": before},
        after={"label": label(section)},
        ip=client_ip(request),
    )
    try:
        db.commit()
    except IntegrityError:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{label(section)} already exists.") from None
    return section_out(db, section)


@router.delete("/sections/{section_id}", status_code=204)
def delete_section(section_id: UUID, admin: SchoolAdmin, request: Request, db: SchoolDb):
    section = get_section(db, section_id)
    if db.scalar(select(func.count()).select_from(Student).where(Student.section_id == section.id)):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This class has students. Move or remove them first."
        )
    audit.record(
        db,
        action="section.delete",
        entity_type="section",
        entity_id=section.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        before={"label": label(section)},
        ip=client_ip(request),
    )
    db.delete(section)
    db.commit()


# ------------------------------------------------------------------ subjects


def _subject_out(s: Subject) -> SubjectOut:
    return SubjectOut(id=s.id, standard=s.standard, name=s.name, is_active=s.is_active)


@router.get("/subjects", response_model=list[SubjectOut])
def list_subjects(_: ActiveUser, db: SchoolDb, standard: int | None = None):
    query = select(Subject)
    if standard:
        query = query.where(Subject.standard == standard)
    return [_subject_out(s) for s in db.scalars(query.order_by(Subject.standard, Subject.name))]


@router.post("/subjects", response_model=SubjectOut, status_code=201)
def create_subject(body: SubjectIn, admin: SchoolAdmin, request: Request, db: SchoolDb):
    name = body.name.strip()
    if db.scalar(select(Subject).where(Subject.standard == body.standard, Subject.name == name)):
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"{name} already exists for Standard {body.standard}."
        )
    subject = Subject(school_id=admin.school_id, standard=body.standard, name=name)
    db.add(subject)
    db.flush()
    audit.record(
        db,
        action="subject.create",
        entity_type="subject",
        entity_id=subject.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        after={"standard": body.standard, "name": name},
        ip=client_ip(request),
    )
    db.commit()
    return _subject_out(subject)


@router.post("/subjects/defaults", response_model=list[SubjectOut], status_code=201)
def add_default_subjects(admin: SchoolAdmin, request: Request, db: SchoolDb):
    """Adds the standard Tamil Nadu subjects for Standards 6 to 12 (skips existing ones)."""
    existing = {(s.standard, s.name) for s in db.scalars(select(Subject))}
    created = [
        Subject(school_id=admin.school_id, standard=std, name=name)
        for std, names in DEFAULT_SUBJECTS.items()
        for name in names
        if (std, name) not in existing
    ]
    db.add_all(created)
    audit.record(
        db,
        action="subject.add_defaults",
        entity_type="subject",
        actor_id=admin.id,
        school_id=admin.school_id,
        after={"added": len(created)},
        ip=client_ip(request),
    )
    db.commit()
    return [_subject_out(s) for s in created]


@router.patch("/subjects/{subject_id}", response_model=SubjectOut)
def update_subject(
    subject_id: UUID, body: SubjectUpdate, admin: SchoolAdmin, request: Request, db: SchoolDb
):
    subject = db.get(Subject, subject_id)
    if subject is None:
        raise not_found("Subject")
    changes = body.model_dump(exclude_none=True)
    before = {k: getattr(subject, k) for k in changes}
    for key, value in changes.items():
        setattr(subject, key, value.strip() if isinstance(value, str) else value)
    if changes.get("is_active") is False:  # a retired subject keeps no teachers
        db.execute(
            TeachingAssignment.__table__.delete().where(TeachingAssignment.subject_id == subject.id)
        )
    audit.record(
        db,
        action="subject.update",
        entity_type="subject",
        entity_id=subject.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        before=before,
        after=changes,
        ip=client_ip(request),
    )
    try:
        db.commit()
    except IntegrityError:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "That subject name is already used."
        ) from None
    return _subject_out(subject)
