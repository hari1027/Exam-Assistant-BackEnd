"""Question papers: generating, editing (actions and chat), approval and download."""

from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from sqlalchemy import select

from app.ai.llm import QuotaExhausted
from app.core.deps import ActiveUser, SchoolAdmin, SchoolDb, Teacher, client_ip
from app.core.pagination import Page, Paging, paginate
from app.library.worker import enqueue
from app.models import (
    AcademicYear,
    Chapter,
    Exam,
    ExamPattern,
    PaperMessage,
    PaperQuestion,
    PaperRevision,
    QuestionPaper,
    School,
    Subject,
    User,
)
from app.models.exams import BOOK_BACK_SHARE
from app.papers import export
from app.papers import patterns as rules
from app.papers.generate import numbering
from app.papers.workspace import (
    book_split,
    chat_edit,
    check,
    fill_missing,
    paper_marks,
    questions_of,
    regenerate,
    snapshot,
    undo,
)
from app.schemas.papers import (
    ChatIn,
    ChatLine,
    ChatReply,
    Issue,
    MyExam,
    PaperListItem,
    PaperOut,
    PartOut,
    QuestionEdit,
    QuestionOut,
    RegenerateIn,
    ReturnIn,
)
from app.services import audit
from app.services.access import current_year, not_found

router = APIRouter(tags=["question papers"])
EDITABLE = ("draft", "returned")


def _title(db, exam: Exam) -> str:
    year = db.get(AcademicYear, exam.academic_year_id)
    subject = db.get(Subject, exam.subject_id)
    return (
        f"{export.EXAM_NAMES[exam.exam_type]} {year.name if year else ''}, "
        f"Standard {exam.standard} {subject.name if subject else ''}"
    )


def _load(db, user, paper_id: UUID) -> tuple[QuestionPaper, Exam]:
    paper = db.get(QuestionPaper, paper_id)
    exam = db.get(Exam, paper.exam_id) if paper else None
    if paper is None or exam is None:
        raise not_found("Question paper")
    if not (user.has_role("school_admin") or exam.paper_setter_id == user.id):
        raise not_found("Question paper")  # other teachers don't learn it exists
    return paper, exam


def _require_edit(user, paper: QuestionPaper, exam: Exam) -> None:
    if exam.paper_setter_id != user.id:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only the paper setter can change the paper."
        )
    if paper.status not in EDITABLE:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "generating": "The paper is still being written. Wait a moment.",
                "submitted": "The paper is with the principal for approval.",
                "approved": "The paper is approved and can no longer be changed.",
            }.get(paper.status, "The paper can't be changed now."),
        )


def _paper_out(db, user, paper: QuestionPaper, exam: Exam) -> PaperOut:
    numbers = numbering(paper.pattern) if paper.pattern.get("parts") else {}
    per_part = paper.pattern.get("numbering") == "per_part"
    questions = questions_of(db, paper)
    chapter_ids = {q.chapter_id for q in questions if q.chapter_id}
    chapters = (
        {
            str(c.id): f"Chapter {c.number}: {c.title}"
            for c in db.scalars(
                select(Chapter).where(Chapter.id.in_([UUID(c) for c in chapter_ids]))
            )
        }
        if chapter_ids
        else {}
    )
    parts = []
    for i, part in enumerate(paper.pattern.get("parts", [])):
        parts.append(
            PartOut(
                **{
                    k: part[k]
                    for k in (
                        "label",
                        "title",
                        "question_type",
                        "marks_each",
                        "printed",
                        "to_answer",
                        "choice",
                    )
                },
                section=part.get("section", ""),
                options=int(part.get("options") or 4),
                option_style=part.get("option_style", "(a)"),
                layout=part.get("layout", "list"),
                passage=part.get("passage", ""),
                example=part.get("example", ""),
                marks=rules.part_marks(part),
                marks_text=rules.marks_heading(part),
                questions=[
                    QuestionOut(
                        id=q.id,
                        number=numbers.get((q.part_index, q.slot), 0),
                        display_number=q.slot
                        if per_part
                        else numbers.get((q.part_index, q.slot), 0),
                        variant=q.variant,
                        part_index=q.part_index,
                        slot=q.slot,
                        kind=q.kind,
                        question_type=q.question_type,
                        marks=q.marks,
                        text=q.text,
                        options=q.options,
                        answer=q.answer,
                        marking_points=q.marking_points,
                        chapter_label=chapters.get(q.chapter_id, ""),
                        page=q.page,
                        difficulty=q.difficulty,
                    )
                    for q in questions
                    if q.part_index == i
                ],
            )
        )
    share = BOOK_BACK_SHARE.get(exam.difficulty, 0.8)
    counted = [q for q in questions if q.variant in ("", "a")]
    total = sum(q.marks for q in counted) or 1
    issues = check(db, paper, exam.portion_chapter_ids, share) if paper.pattern.get("parts") else []
    last = db.scalar(
        select(PaperRevision.label)
        .where(PaperRevision.paper_id == paper.id)
        .order_by(PaperRevision.created_at.desc())
        .limit(1)
    )
    setter = db.get(User, exam.paper_setter_id) if exam.paper_setter_id else None
    chat = db.scalars(
        select(PaperMessage)
        .where(PaperMessage.paper_id == paper.id)
        .order_by(PaperMessage.created_at)
        .limit(200)
    )
    is_setter, is_admin = exam.paper_setter_id == user.id, user.has_role("school_admin")
    return PaperOut(
        id=paper.id,
        exam_id=exam.id,
        title=_title(db, exam),
        exam_type=exam.exam_type,
        standard=exam.standard,
        subject_name=getattr(db.get(Subject, exam.subject_id), "name", ""),
        exam_date=exam.exam_date,
        difficulty=exam.difficulty,
        book_back_target=round(100 * share),
        book_back_actual=round(
            100 * sum(q.marks for q in counted if q.kind == "book_back") / total
        ),
        total_marks=paper.pattern.get("total_marks", 0),
        marks_actual=paper_marks(paper.pattern, questions) if paper.pattern.get("parts") else 0,
        duration_minutes=paper.pattern.get("duration_minutes", 180),
        instructions=paper.pattern.get("instructions", ""),
        exam_title=paper.pattern.get("exam_title", ""),
        numbering=paper.pattern.get("numbering", "continuous"),
        status=paper.status,
        message=paper.message,
        progress=paper.progress,
        review_comment=paper.review_comment,
        setter_name=setter.full_name if setter else None,
        parts=parts,
        issues=[Issue(**i) for i in issues],
        book_split=book_split(db, paper) if paper.pattern.get("parts") else [],
        can_edit=is_setter and paper.status in EDITABLE,
        can_review=is_admin and paper.status == "submitted",
        can_download=(is_admin and paper.status in ("submitted", "approved"))
        or (is_setter and paper.status == "approved"),
        last_change=last if is_setter and paper.status in EDITABLE else None,
        chat=[ChatLine(role=m.role, content=m.content, created_at=m.created_at) for m in chat],
    )


def _question(db, paper: QuestionPaper, question_id: UUID) -> PaperQuestion:
    q = db.get(PaperQuestion, question_id)
    if q is None or q.paper_id != paper.id:
        raise not_found("Question")
    return q


def _ai_errors(fn):
    try:
        return fn()
    except QuotaExhausted as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, f"The AI is unavailable right now. {exc}"
        ) from None
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None


# ------------------------------------------------------------------ the setter's list


@router.get("/my-papers", response_model=list[MyExam])
def my_papers(user: Teacher, db: SchoolDb):
    year = current_year(db)
    if year is None:
        return []
    exams = db.scalars(
        select(Exam)
        .where(Exam.paper_setter_id == user.id, Exam.academic_year_id == year.id)
        .order_by(Exam.exam_date.nulls_last(), Exam.standard)
    )
    out = []
    for exam in exams:
        paper = db.scalar(select(QuestionPaper).where(QuestionPaper.exam_id == exam.id))
        missing = ", ".join(
            x
            for x, ok in (
                ("the pattern", exam.pattern_id),
                ("the portion", exam.portion_chapter_ids),
            )
            if not ok
        )
        out.append(
            MyExam(
                exam_id=exam.id,
                title=_title(db, exam),
                exam_date=exam.exam_date,
                paper_id=paper.id if paper else None,
                status=paper.status if paper else "not_started",
                ready_to_generate=not missing,
                missing=missing,
            )
        )
    return out


@router.post("/exams/{exam_id}/paper", response_model=PaperOut, status_code=201)
def generate(exam_id: UUID, user: Teacher, request: Request, db: SchoolDb):
    """Writes (or rewrites) the whole paper in the background; poll GET /papers/{id}."""
    exam = db.get(Exam, exam_id)
    if exam is None or exam.paper_setter_id != user.id:
        raise not_found("Exam")
    pattern = db.get(ExamPattern, exam.pattern_id) if exam.pattern_id else None
    if pattern is None or not exam.portion_chapter_ids:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Ask the principal to set the pattern and the portion first.",
        )
    paper = db.scalar(select(QuestionPaper).where(QuestionPaper.exam_id == exam.id))
    if paper and paper.status not in EDITABLE:
        _require_edit(user, paper, exam)
    if paper is None:
        paper = QuestionPaper(school_id=user.school_id, exam_id=exam.id)
        db.add(paper)
        db.flush()
    else:
        snapshot(db, paper, "Writing the whole paper again")
    paper.pattern = rules.normalize(
        {
            "name": pattern.name,
            "total_marks": pattern.total_marks,
            "duration_minutes": pattern.duration_minutes,
            "instructions": pattern.instructions,
            "exam_title": pattern.exam_title,
            "numbering": pattern.numbering,
            "parts": pattern.parts,
        }
    )
    paper.status, paper.progress, paper.message = "generating", 0, "Waiting to start..."
    enqueue(
        db,
        "generate_paper",
        {"paper_id": str(paper.id), "school_id": str(user.school_id)},
        school_id=user.school_id,
    )
    audit.record(
        db,
        action="paper.generate",
        entity_type="paper",
        entity_id=paper.id,
        actor_id=user.id,
        school_id=user.school_id,
        ip=client_ip(request),
        after={"exam": _title(db, exam)},
    )
    db.commit()
    return _paper_out(db, user, paper, exam)


@router.get("/papers/{paper_id}", response_model=PaperOut)
def get_paper(paper_id: UUID, user: ActiveUser, db: SchoolDb):
    paper, exam = _load(db, user, paper_id)
    return _paper_out(db, user, paper, exam)


# ------------------------------------------------------------------ changing questions


def _change(db, user, paper_id, label: str, change) -> PaperOut:
    paper, exam = _load(db, user, paper_id)
    _require_edit(user, paper, exam)
    snapshot(db, paper, label)
    _ai_errors(lambda: change(paper))
    db.commit()
    return _paper_out(db, user, paper, exam)


@router.post("/papers/{paper_id}/questions/{question_id}/regenerate", response_model=PaperOut)
def regenerate_question(
    paper_id: UUID, question_id: UUID, body: RegenerateIn, user: Teacher, db: SchoolDb
):
    words = {
        "different": "A different question",
        "harder": "A harder question",
        "easier": "An easier question",
    }[body.mode]
    return _change(
        db,
        user,
        paper_id,
        words,
        lambda p: regenerate(db, p, _question(db, p, question_id), body.mode, body.instruction),
    )


@router.patch("/papers/{paper_id}/questions/{question_id}", response_model=PaperOut)
def edit_question(
    paper_id: UUID, question_id: UUID, body: QuestionEdit, user: Teacher, db: SchoolDb
):
    def apply(p):
        q = _question(db, p, question_id)
        if body.marking_points is not None and q.marks >= 2:
            try:
                total = sum(float(x["marks"]) for x in body.marking_points)
            except (KeyError, TypeError, ValueError):
                raise ValueError("Each marking point needs its marks.") from None
            if abs(total - q.marks) > 0.01:
                raise ValueError(
                    f"The marking points add up to {total:g}; this question is "
                    f"worth {q.marks} marks."
                )
        for key, value in body.model_dump(exclude_none=True).items():
            setattr(q, key, value)

    return _change(db, user, paper_id, "Edited a question by hand", apply)


@router.delete("/papers/{paper_id}/questions/{question_id}", response_model=PaperOut)
def remove_question(paper_id: UUID, question_id: UUID, user: Teacher, db: SchoolDb):
    return _change(
        db, user, paper_id, "Removed a question", lambda p: db.delete(_question(db, p, question_id))
    )


@router.post("/papers/{paper_id}/fill-missing", response_model=PaperOut)
def fill(paper_id: UUID, user: Teacher, db: SchoolDb):
    return _change(db, user, paper_id, "Filled the empty places", lambda p: fill_missing(db, p))


@router.post("/papers/{paper_id}/review", response_model=ChatReply)
def review(paper_id: UUID, user: Teacher, db: SchoolDb):
    """An AI review of the whole paper; corrections that pass the checks are applied."""
    from app.papers.review import review_paper

    paper, exam = _load(db, user, paper_id)
    _require_edit(user, paper, exam)
    snapshot(db, paper, "The AI review's corrections")
    subject = getattr(db.get(Subject, exam.subject_id), "name", "")
    done = _ai_errors(lambda: review_paper(db, paper, exam.standard, subject))
    reply = (
        f"The review corrected {len(done)} question(s)."
        if done
        else "The review found nothing to correct."
    )
    db.add(
        PaperMessage(
            school_id=user.school_id,
            paper_id=paper.id,
            role="assistant",
            content=reply + ("\n" + "\n".join(f"- {d}" for d in done) if done else ""),
        )
    )
    if not done:  # nothing changed: no undo step
        db.delete(
            db.scalar(
                select(PaperRevision)
                .where(PaperRevision.paper_id == paper.id)
                .order_by(PaperRevision.created_at.desc())
                .limit(1)
            )
        )
    db.commit()
    return ChatReply(reply=reply, changes=done, paper=_paper_out(db, user, paper, exam))


@router.post("/papers/{paper_id}/undo", response_model=PaperOut)
def undo_change(paper_id: UUID, user: Teacher, db: SchoolDb):
    paper, exam = _load(db, user, paper_id)
    _require_edit(user, paper, exam)
    if undo(db, paper) is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "There is nothing to undo.")
    db.commit()
    return _paper_out(db, user, paper, exam)


@router.post("/papers/{paper_id}/chat", response_model=ChatReply)
def chat(paper_id: UUID, body: ChatIn, user: Teacher, db: SchoolDb):
    """The setter describes a change ("replace Q7 with a harder one"); it's applied."""
    paper, exam = _load(db, user, paper_id)
    _require_edit(user, paper, exam)
    snapshot(db, paper, f"Chat: {body.message[:120]}")
    reply, changes = _ai_errors(lambda: chat_edit(db, paper, body.message))
    db.add(
        PaperMessage(school_id=user.school_id, paper_id=paper.id, role="user", content=body.message)
    )
    summary = reply + ("\n" + "\n".join(f"- {c}" for c in changes) if changes else "")
    db.add(
        PaperMessage(
            school_id=user.school_id,
            paper_id=paper.id,
            role="assistant",
            content=summary.strip() or "Done.",
        )
    )
    if not changes:  # nothing changed: no point keeping an undo step
        db.delete(
            db.scalar(
                select(PaperRevision)
                .where(PaperRevision.paper_id == paper.id)
                .order_by(PaperRevision.created_at.desc())
                .limit(1)
            )
        )
    db.commit()
    return ChatReply(reply=reply, changes=changes, paper=_paper_out(db, user, paper, exam))


# ------------------------------------------------------------------ approval


@router.post("/papers/{paper_id}/submit", response_model=PaperOut)
def submit(paper_id: UUID, user: Teacher, request: Request, db: SchoolDb):
    paper, exam = _load(db, user, paper_id)
    _require_edit(user, paper, exam)
    errors = [
        i["message"]
        for i in check(db, paper, exam.portion_chapter_ids, BOOK_BACK_SHARE[exam.difficulty])
        if i["level"] == "error"
    ]
    if errors:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Fix these first: " + " ".join(errors[:5])
        )
    paper.status, paper.submitted_at = "submitted", date.today()
    audit.record(
        db,
        action="paper.submit",
        entity_type="paper",
        entity_id=paper.id,
        actor_id=user.id,
        school_id=user.school_id,
        ip=client_ip(request),
        after={"exam": _title(db, exam)},
    )
    db.commit()
    return _paper_out(db, user, paper, exam)


@router.get("/papers", response_model=Page[PaperListItem])
def list_papers(
    admin: SchoolAdmin,
    db: SchoolDb,
    paging: Paging,
    status_: Literal["submitted", "approved", "returned", "draft", ""] = Query("", alias="status"),
):
    query = select(QuestionPaper).order_by(QuestionPaper.submitted_at.desc().nulls_last())
    if status_:
        query = query.where(QuestionPaper.status == status_)

    def item(p: QuestionPaper) -> PaperListItem:
        exam = db.get(Exam, p.exam_id)
        setter = db.get(User, exam.paper_setter_id) if exam.paper_setter_id else None
        return PaperListItem(
            id=p.id,
            exam_id=exam.id,
            title=_title(db, exam),
            setter_name=setter.full_name if setter else None,
            status=p.status,
            submitted_at=p.submitted_at,
        )

    return paginate(db, query, paging, item)


def _review(db, admin, paper_id: UUID) -> tuple[QuestionPaper, Exam]:
    paper, exam = _load(db, admin, paper_id)
    if paper.status != "submitted":
        raise HTTPException(status.HTTP_409_CONFLICT, "Only a submitted paper can be reviewed.")
    return paper, exam


@router.post("/papers/{paper_id}/approve", response_model=PaperOut)
def approve(paper_id: UUID, admin: SchoolAdmin, request: Request, db: SchoolDb):
    paper, exam = _review(db, admin, paper_id)
    paper.status, paper.reviewed_by, paper.review_comment = "approved", admin.id, ""
    audit.record(
        db,
        action="paper.approve",
        entity_type="paper",
        entity_id=paper.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        ip=client_ip(request),
        after={"exam": _title(db, exam)},
    )
    db.commit()
    return _paper_out(db, admin, paper, exam)


@router.post("/papers/{paper_id}/return", response_model=PaperOut)
def return_paper(
    paper_id: UUID, body: ReturnIn, admin: SchoolAdmin, request: Request, db: SchoolDb
):
    paper, exam = _review(db, admin, paper_id)
    paper.status, paper.reviewed_by, paper.review_comment = "returned", admin.id, body.comment
    audit.record(
        db,
        action="paper.return",
        entity_type="paper",
        entity_id=paper.id,
        actor_id=admin.id,
        school_id=admin.school_id,
        ip=client_ip(request),
        after={"exam": _title(db, exam), "comment": body.comment},
    )
    db.commit()
    return _paper_out(db, admin, paper, exam)


@router.get("/papers/{paper_id}/download")
def download(
    paper_id: UUID,
    user: ActiveUser,
    db: SchoolDb,
    format: Literal["pdf", "docx"] = "pdf",
    answer_key: bool = False,
):
    paper, exam = _load(db, user, paper_id)
    out = _paper_out(db, user, paper, exam)
    if not out.can_download:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "The paper can be downloaded after the principal approves it.",
        )
    year = db.get(AcademicYear, exam.academic_year_id)
    header = export.Header(
        school=db.get(School, user.school_id).name,
        exam_type=exam.exam_type,
        exam_title=paper.pattern.get("exam_title", ""),
        numbering=paper.pattern.get("numbering", "continuous"),
        year=year.name if year else "",
        standard=exam.standard,
        subject=out.subject_name,
        total_marks=out.total_marks,
        duration_minutes=out.duration_minutes,
        instructions=out.instructions,
    )
    parts = export.layout(paper.pattern, questions_of(db, paper))
    maker = export.to_pdf if format == "pdf" else export.to_docx
    data = maker(header, parts, answer_key, str(paper.id))
    name = (
        f"Std{exam.standard}-{out.subject_name}-{exam.exam_type}"
        f"{'-answer-key' if answer_key else ''}.{format}"
    ).replace(" ", "-")
    media = (
        "application/pdf"
        if format == "pdf"
        else ("application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    )
    return Response(
        data,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )
