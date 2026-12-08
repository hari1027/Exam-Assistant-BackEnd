"""Question-paper patterns and the exam schedule (school admin)."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from app.ai.llm import QuotaExhausted
from app.core.deps import SchoolAdmin, SchoolDb, client_ip
from app.core.pagination import Page, Paging, like, paginate
from app.core.standards import STANDARD_MAX, STANDARD_MIN
from app.models import (
    AcademicYear,
    Chapter,
    Exam,
    ExamPattern,
    Section,
    Subject,
    TeachingAssignment,
    Textbook,
    User,
)
from app.models.exams import BOOK_BACK_SHARE
from app.papers import patterns as rules
from app.schemas.exams import (
    BookShareOut,
    ExamIn,
    ExamOut,
    ExamUpdate,
    PatternDraft,
    PatternIn,
    PatternOption,
    PatternOut,
    PortionBook,
    PortionChapter,
    SetterOption,
)
from app.services import audit
from app.services.access import label, not_found, year_or_current

router = APIRouter(tags=["exams and patterns"])
MAX_SAMPLE_MB = 20


# ------------------------------------------------------------------ patterns


def _checked(body: PatternIn) -> dict:
    pattern = rules.normalize(body.model_dump())
    if issues := rules.problems(pattern):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, " ".join(issues))
    return pattern


def _pattern_out(p: ExamPattern) -> PatternOut:
    data = {
        "name": p.name,
        "total_marks": p.total_marks,
        "duration_minutes": p.duration_minutes,
        "instructions": p.instructions,
        "exam_title": p.exam_title,
        "numbering": p.numbering,
        "parts": p.parts,
    }
    return PatternOut(
        **data,
        id=p.id,
        source=p.source,
        created_at=p.created_at,
        marks_from_parts=sum(rules.part_marks(x) for x in p.parts),
        problems=rules.problems(rules.normalize(data)),
    )


def _draft(pattern: dict) -> PatternDraft:
    return PatternDraft(
        pattern=PatternIn(**pattern),
        marks_from_parts=sum(rules.part_marks(x) for x in pattern["parts"]),
        problems=rules.problems(pattern),
    )


@router.get("/patterns", response_model=Page[PatternOut])
def list_patterns(_: SchoolAdmin, db: SchoolDb, paging: Paging, q: str = ""):
    query = select(ExamPattern).order_by(ExamPattern.name)
    if q.strip():
        query = query.where(ExamPattern.name.ilike(like(q)))
    return paginate(db, query, paging, _pattern_out)


@router.get("/patterns/options", response_model=list[PatternOption])
def pattern_options(_: SchoolAdmin, db: SchoolDb):
    return [
        PatternOption(id=p.id, name=p.name, total_marks=p.total_marks)
        for p in db.scalars(select(ExamPattern).order_by(ExamPattern.name))
    ]


@router.get("/patterns/default", response_model=PatternDraft)
def default_pattern(_: SchoolAdmin):
    """The standard starting pattern, to save as it is or adjust first."""
    return _draft(rules.normalize(rules.DEFAULT_PATTERN))


@router.post("/patterns/from-sample", response_model=PatternDraft)
async def pattern_from_sample(_: SchoolAdmin, file: UploadFile):
    """Reads the pattern of an uploaded sample paper (PDF or photo). Nothing is
    saved: the draft is shown for checking, then saved with POST /patterns."""
    data = await file.read(MAX_SAMPLE_MB * 1024 * 1024 + 1)
    if len(data) > MAX_SAMPLE_MB * 1024 * 1024:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE, f"The file is larger than {MAX_SAMPLE_MB} MB."
        )
    try:
        pattern = await run_in_threadpool(rules.read_sample, data, file.filename or "sample paper")
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    except QuotaExhausted as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, f"The AI is unavailable right now. {exc}"
        ) from None
    except Exception as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"Could not read the sample paper: {exc}"
        ) from None
    if not pattern["parts"]:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "No question parts were found in this file. Try a clearer photo.",
        )
    return _draft(pattern)


@router.post("/patterns", response_model=PatternOut, status_code=201)
def create_pattern(body: PatternIn, admin: SchoolAdmin, request: Request, db: SchoolDb):
    pattern = _checked(body)
    row = ExamPattern(
        school_id=admin.school_id,
        created_by=admin.id,
        source="custom",
        **{
            k: pattern[k]
            for k in (
                "name",
                "total_marks",
                "duration_minutes",
                "instructions",
                "exam_title",
                "numbering",
                "parts",
            )
        },
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"A pattern named {body.name} exists."
        ) from None
    audit.record(
        db,
        action="pattern.create",
        entity_type="pattern",
        entity_id=row.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        ip=client_ip(request),
        after={"name": row.name, "total_marks": row.total_marks, "parts": len(row.parts)},
    )
    db.commit()
    return _pattern_out(row)


@router.put("/patterns/{pattern_id}", response_model=PatternOut)
def update_pattern(
    pattern_id: UUID, body: PatternIn, admin: SchoolAdmin, request: Request, db: SchoolDb
):
    row = db.get(ExamPattern, pattern_id)
    if row is None:
        raise not_found("Pattern")
    pattern = _checked(body)
    before = {"name": row.name, "total_marks": row.total_marks, "parts": len(row.parts)}
    for key in (
        "name",
        "total_marks",
        "duration_minutes",
        "instructions",
        "exam_title",
        "numbering",
        "parts",
    ):
        setattr(row, key, pattern[key])
    audit.record(
        db,
        action="pattern.update",
        entity_type="pattern",
        entity_id=row.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        before=before,
        ip=client_ip(request),
        after={"name": row.name, "total_marks": row.total_marks, "parts": len(row.parts)},
    )
    try:
        db.commit()
    except IntegrityError:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"A pattern named {body.name} exists."
        ) from None
    return _pattern_out(row)


@router.delete("/patterns/{pattern_id}", status_code=204)
def delete_pattern(pattern_id: UUID, admin: SchoolAdmin, request: Request, db: SchoolDb):
    row = db.get(ExamPattern, pattern_id)
    if row is None:
        raise not_found("Pattern")
    if db.scalar(select(Exam.id).where(Exam.pattern_id == row.id)):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This pattern is used by an exam. Choose another pattern there first.",
        )
    audit.record(
        db,
        action="pattern.delete",
        entity_type="pattern",
        entity_id=row.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        before={"name": row.name},
        ip=client_ip(request),
    )
    db.delete(row)
    db.commit()


# ------------------------------------------------------------------ portion and setters


def _subject(db, subject_id: UUID, standard: int) -> Subject:
    subject = db.get(Subject, subject_id)
    if subject is None:
        raise not_found("Subject")
    if subject.standard != standard:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{subject.name} is a Standard {subject.standard} subject.",
        )
    return subject


def _matching_books(db, standard: int, subject: Subject) -> list[Textbook]:
    books = db.scalars(
        select(Textbook)
        .where(Textbook.standard == standard, Textbook.status == "ready")
        .order_by(Textbook.term, Textbook.title)
    )
    return [b for b in books if b.subject.strip().lower() == subject.name.strip().lower()]


@router.get("/exams/portion-options", response_model=list[PortionBook])
def portion_options(
    subject_id: UUID,
    _: SchoolAdmin,
    db: SchoolDb,
    standard: int = Query(ge=STANDARD_MIN, le=STANDARD_MAX),
):
    """The library books for this standard and subject, with their chapters."""
    subject = _subject(db, subject_id, standard)
    return [
        PortionBook(
            id=b.id,
            title=b.title,
            term=b.term,
            chapters=[
                PortionChapter(
                    id=c.id,
                    number=c.number,
                    title=c.title,
                    start_page=c.start_page,
                    end_page=c.end_page,
                    has_book_back=c.exercise_chunk_count > 0,
                )
                for c in b.chapters
            ],
        )
        for b in _matching_books(db, standard, subject)
    ]


def _setters(db, year_id: UUID, standard: int, subject: Subject) -> list[SetterOption]:
    rows = db.execute(
        select(User, Section)
        .join(TeachingAssignment, TeachingAssignment.teacher_user_id == User.id)
        .join(Section, TeachingAssignment.section_id == Section.id)
        .where(
            Section.academic_year_id == year_id,
            Section.standard == standard,
            TeachingAssignment.subject_id == subject.id,
        )
        .order_by(User.full_name)
    ).all()
    found: dict = {}
    for user, section in rows:
        found.setdefault(user.id, SetterOption(id=user.id, full_name=user.full_name, sections=[]))
        found[user.id].sections.append(label(section))
    return list(found.values())


@router.get("/exams/setter-options", response_model=list[SetterOption])
def setter_options(
    subject_id: UUID,
    _: SchoolAdmin,
    db: SchoolDb,
    standard: int = Query(ge=STANDARD_MIN, le=STANDARD_MAX),
    academic_year_id: UUID | None = None,
):
    """Teachers who teach this subject in this standard: the possible paper setters."""
    year = year_or_current(db, academic_year_id)
    return _setters(db, year.id, standard, _subject(db, subject_id, standard))


# ------------------------------------------------------------------ exams


def _exam_out(db, e: Exam) -> ExamOut:
    year = db.get(AcademicYear, e.academic_year_id)
    subject = db.get(Subject, e.subject_id)
    pattern = db.get(ExamPattern, e.pattern_id) if e.pattern_id else None
    setter = db.get(User, e.paper_setter_id) if e.paper_setter_id else None
    chapters = (
        db.scalars(
            select(Chapter).where(Chapter.id.in_([UUID(c) for c in e.portion_chapter_ids]))
        ).all()
        if e.portion_chapter_ids
        else []
    )
    by_id = {str(c.id): c for c in chapters}
    labels = [
        f"Chapter {by_id[c].number}: {by_id[c].title}" for c in e.portion_chapter_ids if c in by_id
    ]
    return ExamOut(
        id=e.id,
        academic_year_id=e.academic_year_id,
        year_name=year.name if year else "",
        exam_type=e.exam_type,
        standard=e.standard,
        subject_id=e.subject_id,
        subject_name=subject.name if subject else "",
        exam_date=e.exam_date,
        pattern_id=e.pattern_id,
        pattern_name=pattern.name if pattern else None,
        total_marks=pattern.total_marks if pattern else None,
        difficulty=e.difficulty,
        book_back_percent=round(BOOK_BACK_SHARE[e.difficulty] * 100),
        paper_setter_id=e.paper_setter_id,
        paper_setter_name=setter.full_name if setter else None,
        textbook_ids=e.textbook_ids,
        portion_chapter_ids=e.portion_chapter_ids,
        book_shares=[
            BookShareOut(
                textbook_id=sh["textbook_id"],
                percent=sh["percent"],
                title=getattr(db.get(Textbook, UUID(sh["textbook_id"])), "title", ""),
            )
            for sh in (e.book_shares or equal_shares(e.textbook_ids))
        ],
        max_marks=e.max_marks,
        portion_labels=labels,
        status=e.status,
        created_at=e.created_at,
    )


def _check_exam(
    db,
    year_id: UUID,
    standard: int,
    subject: Subject,
    pattern_id,
    setter_id,
    textbook_ids: list[UUID],
    chapter_ids: list[UUID],
) -> None:
    if pattern_id and db.get(ExamPattern, pattern_id) is None:
        raise not_found("Pattern")
    if setter_id and setter_id not in {s.id for s in _setters(db, year_id, standard, subject)}:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"The paper setter must teach {subject.name} in Standard {standard}.",
        )
    books = {b.id: b for b in _matching_books(db, standard, subject)}
    if unknown := [t for t in textbook_ids if t not in books]:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{len(unknown)} chosen books are not {subject.name} books for Standard {standard}.",
        )
    allowed = {c.id for t in textbook_ids for c in books[t].chapters}
    if stray := [c for c in chapter_ids if c not in allowed]:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{len(stray)} chosen chapters are not in the chosen books.",
        )


def equal_shares(book_ids: list) -> list[dict]:
    """Books sharing the marks equally (one book = 100 %)."""
    if not book_ids:
        return []
    base, extra = divmod(100, len(book_ids))
    return [
        {"textbook_id": str(b), "percent": base + (1 if i < extra else 0)}
        for i, b in enumerate(book_ids)
    ]


def _resolve_shares(shares, textbook_ids) -> tuple[list[UUID], list[dict]]:
    """The exam's books and their shares: from book_shares when given (they must add up
    to exactly 100 %, each book once), else the listed books at equal shares."""
    if shares:
        ids = [s.textbook_id for s in shares]
        if len(set(ids)) != len(ids):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "A book is listed twice in the portion."
            )
        total = sum(s.percent for s in shares)
        if total != 100:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                f"The books' shares add up to {total} %: they must add up to 100 %.",
            )
        return ids, [{"textbook_id": str(s.textbook_id), "percent": s.percent} for s in shares]
    return list(textbook_ids), equal_shares(textbook_ids)


@router.get("/exams", response_model=Page[ExamOut])
def list_exams(
    _: SchoolAdmin,
    db: SchoolDb,
    paging: Paging,
    academic_year_id: UUID | None = None,
    exam_type: Literal["quarterly", "half_yearly", "annual", ""] = "",
    standard: int | None = Query(None, ge=STANDARD_MIN, le=STANDARD_MAX),
    q: str = "",
):
    year = year_or_current(db, academic_year_id)
    query = (
        select(Exam)
        .join(Subject, Exam.subject_id == Subject.id)
        .where(Exam.academic_year_id == year.id)
    )
    if exam_type:
        query = query.where(Exam.exam_type == exam_type)
    if standard:
        query = query.where(Exam.standard == standard)
    if q.strip():
        query = query.where(or_(Subject.name.ilike(like(q))))
    query = query.order_by(Exam.exam_type, Exam.standard, Subject.name)
    return paginate(db, query, paging, lambda e: _exam_out(db, e))


@router.post("/exams", response_model=ExamOut, status_code=201)
def create_exam(body: ExamIn, admin: SchoolAdmin, request: Request, db: SchoolDb):
    year = year_or_current(db, body.academic_year_id)
    subject = _subject(db, body.subject_id, body.standard)
    book_ids, shares = _resolve_shares(body.book_shares, body.textbook_ids)
    _check_exam(
        db,
        year.id,
        body.standard,
        subject,
        body.pattern_id,
        body.paper_setter_id,
        book_ids,
        body.portion_chapter_ids,
    )
    exam = Exam(
        school_id=admin.school_id,
        academic_year_id=year.id,
        exam_type=body.exam_type,
        standard=body.standard,
        subject_id=subject.id,
        exam_date=body.exam_date,
        pattern_id=body.pattern_id,
        difficulty=body.difficulty,
        paper_setter_id=body.paper_setter_id,
        textbook_ids=[str(t) for t in book_ids],
        portion_chapter_ids=[str(c) for c in body.portion_chapter_ids],
        book_shares=shares,
        max_marks=body.max_marks,
    )
    names = (year.name, subject.name)  # read before a failed save makes them unreadable
    db.add(exam)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"There is already a {body.exam_type.replace('_', '-')} exam for "
            f"Standard {body.standard} {names[1]} in {names[0]}.",
        ) from None
    audit.record(
        db,
        action="exam.create",
        entity_type="exam",
        entity_id=exam.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        ip=client_ip(request),
        after={
            "exam": body.exam_type,
            "standard": body.standard,
            "subject": subject.name,
            "difficulty": body.difficulty,
        },
    )
    db.commit()
    return _exam_out(db, exam)


@router.patch("/exams/{exam_id}", response_model=ExamOut)
def update_exam(
    exam_id: UUID, body: ExamUpdate, admin: SchoolAdmin, request: Request, db: SchoolDb
):
    exam = db.get(Exam, exam_id)
    if exam is None:
        raise not_found("Exam")
    changes = body.model_dump(exclude_unset=True)
    subject = db.get(Subject, exam.subject_id)
    if "book_shares" in changes or "textbook_ids" in changes:
        book_ids, shares = _resolve_shares(
            body.book_shares, changes.get("textbook_ids", [UUID(t) for t in exam.textbook_ids])
        )
        changes["textbook_ids"], changes["book_shares"] = book_ids, shares
    textbooks = changes.get("textbook_ids", [UUID(t) for t in exam.textbook_ids])
    chapters = changes.get("portion_chapter_ids", [UUID(c) for c in exam.portion_chapter_ids])
    _check_exam(
        db,
        exam.academic_year_id,
        exam.standard,
        subject,
        changes.get("pattern_id", exam.pattern_id),
        changes.get("paper_setter_id", exam.paper_setter_id),
        textbooks,
        chapters,
    )
    before = {k: str(getattr(exam, k)) for k in changes}
    for key, value in changes.items():
        if key in ("textbook_ids", "portion_chapter_ids"):
            value = [str(v) for v in value or []]
        setattr(exam, key, value)
    audit.record(
        db,
        action="exam.update",
        entity_type="exam",
        entity_id=exam.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        before=before,
        after={k: str(v) for k, v in changes.items()},
        ip=client_ip(request),
    )
    db.commit()
    return _exam_out(db, exam)


@router.delete("/exams/{exam_id}", status_code=204)
def delete_exam(exam_id: UUID, admin: SchoolAdmin, request: Request, db: SchoolDb):
    exam = db.get(Exam, exam_id)
    if exam is None:
        raise not_found("Exam")
    audit.record(
        db,
        action="exam.delete",
        entity_type="exam",
        entity_id=exam.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        ip=client_ip(request),
        before={"exam": exam.exam_type, "standard": exam.standard},
    )
    db.delete(exam)
    db.commit()
