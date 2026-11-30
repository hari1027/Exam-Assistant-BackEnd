"""Marks entry (Phase 4): subject teachers enter, change and clear their students'
marks for an exam, by hand or from an Excel sheet. The principal can view them.

Who may edit: only the teacher assigned to teach the exam's subject in that section
(the year's teaching assignments). Class teachers see their own class's marks in every
subject, and the principal sees every section, both read-only.
"""

import io
import re
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response, UploadFile, status
from sqlalchemy import func, select

from app.core.deps import ActiveUser, SchoolDb, client_ip
from app.models import (
    AcademicYear,
    ClassTeacherAssignment,
    Exam,
    ExamPattern,
    Section,
    Student,
    Subject,
    TeachingAssignment,
    User,
)
from app.models.marks import PASS_PERCENT, ExamMark
from app.papers.export import EXAM_NAMES
from app.schemas.marks import (
    MarkableExam,
    MarkRow,
    MarkSheet,
    MarksSave,
    MarksUploadResult,
    SectionProgress,
)
from app.services import audit
from app.services.access import label

router = APIRouter()

ABSENT_WORDS = {"ab", "a", "absent", "abs"}
MAX_UPLOAD_ROWS = 200


# ------------------------------------------------------------------ helpers
def _exam(db, exam_id: UUID) -> Exam:
    exam = db.get(Exam, exam_id)
    if exam is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Exam not found.")
    return exam


def max_marks_of(db, exam: Exam) -> int | None:
    """The exam's maximum: its pattern's total, else the maximum marks set on the exam."""
    if exam.pattern_id and (pattern := db.get(ExamPattern, exam.pattern_id)) is not None:
        return pattern.total_marks
    return exam.max_marks


def _title(db, exam: Exam) -> str:
    year = db.get(AcademicYear, exam.academic_year_id)
    subject = db.get(Subject, exam.subject_id)
    return (
        f"{EXAM_NAMES.get(exam.exam_type, exam.exam_type)} {year.name if year else ''}, "
        f"Standard {exam.standard} {subject.name if subject else ''}"
    )


def _sections(db, user, exam: Exam) -> list[tuple[Section, bool]]:
    """The sections this user may see for the exam, and whether they may edit each.
    - The subject's teacher: the classes they teach this subject in (editable).
    - A class teacher: their own class, every subject (view only).
    - The principal: every class (view only)."""
    sections = db.scalars(
        select(Section)
        .where(Section.academic_year_id == exam.academic_year_id)
        .where(Section.standard == exam.standard)
        .order_by(Section.name)
    ).all()
    taught: set = set()
    class_of: set = set()
    if user.has_role("teacher"):
        taught = set(
            db.scalars(
                select(TeachingAssignment.section_id).where(
                    TeachingAssignment.subject_id == exam.subject_id,
                    TeachingAssignment.teacher_user_id == user.id,
                )
            )
        )
        class_of = set(
            db.scalars(
                select(ClassTeacherAssignment.section_id).where(
                    ClassTeacherAssignment.teacher_user_id == user.id
                )
            )
        )
    if user.has_role("school_admin"):
        return [(s, s.id in taught) for s in sections]
    return [(s, s.id in taught) for s in sections if s.id in taught or s.id in class_of]


def _section_for(db, user, exam: Exam, section_id: UUID) -> tuple[Section, bool]:
    for section, can_edit in _sections(db, user, exam):
        if section.id == section_id:
            return section, can_edit
    raise HTTPException(
        status.HTTP_403_FORBIDDEN,
        "You can see marks only for the classes you teach this subject in, or your own class.",
    )


def _require_edit(can_edit: bool) -> None:
    if not can_edit:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Only the subject's teacher for this class can enter or change these marks.",
        )


def _require_max(db, exam: Exam) -> int:
    maximum = max_marks_of(db, exam)
    if not maximum:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This exam has no maximum marks yet. Ask the principal to choose a pattern or "
            "set the maximum marks on the exam.",
        )
    return maximum


def _students(db, section: Section) -> list[Student]:
    return list(
        db.scalars(
            select(Student)
            .where(Student.section_id == section.id, Student.status == "active")
            .order_by(func.length(Student.roll_number), Student.roll_number)
        )
    )


def _check_mark(value: float, maximum: int) -> str | None:
    """Why a mark can't be saved, or None if it is fine (half marks are allowed)."""
    if value < 0:
        return "a mark can't be negative"
    if value > maximum:
        return f"{_fmt(value)} is more than the maximum ({maximum})"
    if round(value * 2) != value * 2:
        return f"{_fmt(value)}: only whole or half marks (e.g. 42 or 42.5)"
    return None


def _fmt(value: float | Decimal | None) -> str:
    if value is None:
        return ""
    v = float(value)
    return str(int(v)) if v == int(v) else f"{v:.1f}"


def _sheet(db, exam: Exam, section: Section, can_edit: bool) -> MarkSheet:
    maximum = _require_max(db, exam)
    marks = {
        m.student_id: m
        for m in db.scalars(
            select(ExamMark).where(ExamMark.exam_id == exam.id, ExamMark.section_id == section.id)
        )
    }
    names = {}
    for m in marks.values():
        if m.entered_by and m.entered_by not in names:
            names[m.entered_by] = getattr(db.get(User, m.entered_by), "full_name", "")
    rows = []
    for st in _students(db, section):
        m = marks.get(st.id)
        rows.append(
            MarkRow(
                student_id=st.id,
                roll_number=st.roll_number,
                full_name=st.full_name,
                marks=float(m.marks) if m and m.marks is not None else None,
                absent=bool(m and m.absent),
                entered_by_name=names.get(m.entered_by, "") if m else "",
                updated_at=m.updated_at if m else None,
            )
        )
    subject = db.get(Subject, exam.subject_id)
    return MarkSheet(
        exam_id=exam.id,
        title=_title(db, exam),
        subject_name=subject.name if subject else "",
        section_id=section.id,
        section_label=label(section),
        max_marks=maximum,
        pass_percent=PASS_PERCENT,
        can_edit=can_edit,
        rows=rows,
    )


def _save_one(db, user, exam: Exam, section: Section, student_id: UUID, value, absent: bool):
    """Saves (or, with no mark and not absent, clears) one student's mark."""
    existing = db.scalar(
        select(ExamMark).where(ExamMark.exam_id == exam.id, ExamMark.student_id == student_id)
    )
    if value is None and not absent:
        if existing is not None:
            db.delete(existing)
        return
    if existing is None:
        existing = ExamMark(
            school_id=user.school_id, exam_id=exam.id, student_id=student_id, section_id=section.id
        )
        db.add(existing)
    existing.absent = absent
    existing.marks = None if absent else Decimal(str(value))
    existing.entered_by = user.id


# ------------------------------------------------------------------ endpoints
@router.get("/marks/exams", response_model=list[MarkableExam])
def markable_exams(
    user: ActiveUser,
    db: SchoolDb,
    academic_year_id: UUID | None = None,
):
    """Exams this user can mark (teachers: their subject in their classes) or view
    (the principal: every exam), with each section's progress."""
    query = select(Exam).order_by(Exam.standard, Exam.exam_date)
    if academic_year_id:
        query = query.where(Exam.academic_year_id == academic_year_id)
    else:
        current = db.scalar(select(AcademicYear).where(AcademicYear.is_current.is_(True)))
        if current is not None:
            query = query.where(Exam.academic_year_id == current.id)
    out = []
    for exam in db.scalars(query):
        sections = _sections(db, user, exam)
        if not sections:
            continue
        subject = db.get(Subject, exam.subject_id)
        progress = []
        for section, can_edit in sections:
            students = db.scalar(
                select(func.count(Student.id)).where(
                    Student.section_id == section.id, Student.status == "active"
                )
            )
            entered = db.scalar(
                select(func.count(ExamMark.id)).where(
                    ExamMark.exam_id == exam.id, ExamMark.section_id == section.id
                )
            )
            progress.append(
                SectionProgress(
                    section_id=section.id,
                    label=label(section),
                    students=students or 0,
                    entered=entered or 0,
                    can_edit=can_edit,
                )
            )
        out.append(
            MarkableExam(
                exam_id=exam.id,
                title=_title(db, exam),
                exam_type=exam.exam_type,
                standard=exam.standard,
                subject_name=subject.name if subject else "",
                exam_date=exam.exam_date,
                max_marks=max_marks_of(db, exam),
                sections=progress,
            )
        )
    return out


@router.get("/exams/{exam_id}/marks", response_model=MarkSheet)
def mark_sheet(exam_id: UUID, user: ActiveUser, db: SchoolDb, section_id: UUID):
    exam = _exam(db, exam_id)
    section, can_edit = _section_for(db, user, exam, section_id)
    return _sheet(db, exam, section, can_edit)


@router.put("/exams/{exam_id}/marks", response_model=MarkSheet)
def save_marks(exam_id: UUID, body: MarksSave, user: ActiveUser, request: Request, db: SchoolDb):
    """Saves the given students' marks (all of the class or only some). A student sent
    with no mark and not absent has their mark cleared. Nothing is saved if any entry
    is wrong, so the sheet never ends up half-saved."""
    exam = _exam(db, exam_id)
    section, can_edit = _section_for(db, user, exam, body.section_id)
    _require_edit(can_edit)
    maximum = _require_max(db, exam)
    roll = {s.id: s.roll_number for s in _students(db, section)}
    problems = []
    for e in body.entries:
        if e.student_id not in roll:
            problems.append("A student is not in this class.")
        elif e.absent and e.marks is not None:
            problems.append(f"Roll {roll[e.student_id]}: either a mark or Absent, not both.")
        elif e.marks is not None and (why := _check_mark(e.marks, maximum)):
            problems.append(f"Roll {roll[e.student_id]}: {why}.")
    if problems:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, " ".join(problems[:10]))
    for e in body.entries:
        _save_one(db, user, exam, section, e.student_id, e.marks, e.absent)
    audit.record(
        db,
        action="marks.save",
        entity_type="exam",
        entity_id=exam.id,
        actor_id=user.id,
        school_id=user.school_id,
        ip=client_ip(request),
        after={
            "exam": _title(db, exam),
            "class": label(section),
            "students": len(body.entries),
            "absent": sum(1 for e in body.entries if e.absent),
            "cleared": sum(1 for e in body.entries if e.marks is None and not e.absent),
        },
    )
    db.commit()
    return _sheet(db, exam, section, can_edit)


@router.delete("/exams/{exam_id}/marks", response_model=MarkSheet)
def clear_marks(
    exam_id: UUID,
    user: ActiveUser,
    request: Request,
    db: SchoolDb,
    section_id: UUID,
    student_id: UUID | None = None,
):
    """Clears one student's mark, or (without student_id) the whole class's marks."""
    exam = _exam(db, exam_id)
    section, can_edit = _section_for(db, user, exam, section_id)
    _require_edit(can_edit)
    query = select(ExamMark).where(ExamMark.exam_id == exam.id, ExamMark.section_id == section.id)
    if student_id:
        query = query.where(ExamMark.student_id == student_id)
    cleared = 0
    for m in db.scalars(query):
        db.delete(m)
        cleared += 1
    audit.record(
        db,
        action="marks.clear",
        entity_type="exam",
        entity_id=exam.id,
        actor_id=user.id,
        school_id=user.school_id,
        ip=client_ip(request),
        after={"exam": _title(db, exam), "class": label(section), "cleared": cleared},
    )
    db.commit()
    return _sheet(db, exam, section, can_edit)


@router.get("/exams/{exam_id}/marks/excel")
def marks_excel(exam_id: UUID, user: ActiveUser, db: SchoolDb, section_id: UUID):
    """An Excel sheet of the class, with any marks already saved, to fill in and upload."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    exam = _exam(db, exam_id)
    section, can_edit = _section_for(db, user, exam, section_id)
    sheet = _sheet(db, exam, section, can_edit)
    book = Workbook()
    ws = book.active
    ws.title = "Marks"
    ws.append(["Roll number", "Student name", f"Marks (out of {sheet.max_marks})"])
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="DDEBF7")
    for r in sheet.rows:
        ws.append([r.roll_number, r.full_name, "AB" if r.absent else _fmt(r.marks) or None])
    ws.column_dimensions["A"].width = 14
    ws.column_dimensions["B"].width = 34
    ws.column_dimensions["C"].width = 18
    ws.freeze_panes = "A2"
    hint = DataValidation(type="custom", formula1="TRUE", allow_blank=True)
    hint.prompt = f"Enter 0 to {sheet.max_marks} (half marks allowed), or AB for Absent."
    hint.promptTitle = "Marks"
    ws.add_data_validation(hint)
    hint.add(f"C2:C{len(sheet.rows) + 1}")
    notes = book.create_sheet("How to fill")
    for line in (
        [sheet.title],
        [f"Class {sheet.section_label}, maximum {sheet.max_marks} marks."],
        [""],
        ["Fill the Marks column: a number (half marks like 42.5 are fine), or AB for Absent."],
        ["Leave a cell empty to keep that student's mark as it is."],
        ["Don't change the Roll number column: it is how each row is matched to a student."],
        ["Then upload this file on the marks page."],
    ):
        notes.append(line)
    notes.column_dimensions["A"].width = 90
    data = io.BytesIO()
    book.save(data)
    name = re.sub(r"[^A-Za-z0-9-]+", "-", f"marks-{sheet.section_label}-{sheet.subject_name}")
    return Response(
        data.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name.strip("-")}.xlsx"'},
    )


@router.post("/exams/{exam_id}/marks/excel", response_model=MarksUploadResult)
async def upload_marks_excel(
    exam_id: UUID,
    file: UploadFile,
    user: ActiveUser,
    request: Request,
    db: SchoolDb,
    section_id: UUID,
):
    """Saves the marks from a filled Excel sheet (or CSV). Rows are matched by roll
    number; empty cells are left unchanged; good rows are saved and bad rows listed."""
    exam = _exam(db, exam_id)
    section, can_edit = _section_for(db, user, exam, section_id)
    _require_edit(can_edit)
    maximum = _require_max(db, exam)
    raw = await file.read(2_000_000)
    rows = _read_rows(raw, file.filename or "")
    header_at = next(
        (i for i, r in enumerate(rows[:10]) if any("roll" in str(c).lower() for c in r)), None
    )
    if header_at is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Couldn't find the heading row with 'Roll number'. Use the downloaded sheet.",
        )
    header = [str(c or "").strip().lower() for c in rows[header_at]]
    roll_col = next(i for i, h in enumerate(header) if "roll" in h)
    mark_col = next((i for i, h in enumerate(header) if "mark" in h), None)
    if mark_col is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Couldn't find the 'Marks' column. Use the downloaded sheet.",
        )
    by_roll = {s.roll_number.strip().lower(): s for s in _students(db, section)}
    saved, errors = 0, []
    for n, row in enumerate(rows[header_at + 1 :], start=header_at + 2):
        if n - header_at - 1 > MAX_UPLOAD_ROWS:
            errors.append(f"Stopped after {MAX_UPLOAD_ROWS} rows.")
            break
        roll = _cell(row, roll_col)
        value = _cell(row, mark_col)
        if not roll and not value:
            continue  # empty line
        student = by_roll.get(roll.lower())
        if student is None:
            errors.append(f"Row {n}: roll number {roll or '(empty)'} is not in {label(section)}.")
            continue
        if not value:
            continue  # left empty: unchanged
        if value.lower() in ABSENT_WORDS:
            _save_one(db, user, exam, section, student.id, None, True)
            saved += 1
            continue
        try:
            number = float(value)
        except ValueError:
            errors.append(f"Row {n}: '{value}' is not a mark (use a number, or AB for Absent).")
            continue
        if why := _check_mark(number, maximum):
            errors.append(f"Row {n}: {why}.")
            continue
        _save_one(db, user, exam, section, student.id, number, False)
        saved += 1
    audit.record(
        db,
        action="marks.upload",
        entity_type="exam",
        entity_id=exam.id,
        actor_id=user.id,
        school_id=user.school_id,
        ip=client_ip(request),
        after={
            "exam": _title(db, exam),
            "class": label(section),
            "saved": saved,
            "errors": len(errors),
        },
    )
    db.commit()
    return MarksUploadResult(saved=saved, errors=errors)


def _cell(row: list, index: int) -> str:
    if index >= len(row) or row[index] is None:
        return ""
    value = row[index]
    if isinstance(value, float) and value == int(value):
        value = int(value)  # Excel stores 42 as 42.0
    return str(value).strip()


def _read_rows(raw: bytes, filename: str) -> list[list]:
    """The rows of an uploaded .xlsx (first sheet) or .csv file."""
    if raw[:2] == b"PK":  # an .xlsx file is a zip
        from openpyxl import load_workbook

        try:
            book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except Exception:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "This Excel file couldn't be read."
            ) from None
        return [list(r) for r in book.worksheets[0].iter_rows(values_only=True)]
    if filename.lower().endswith((".xls",)):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Old .xls files aren't supported: save it as .xlsx (Excel Workbook) and try again.",
        )
    import csv

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Upload the Excel sheet (.xlsx), or a CSV saved as UTF-8.",
        ) from None
    return [list(r) for r in csv.reader(io.StringIO(text))]
