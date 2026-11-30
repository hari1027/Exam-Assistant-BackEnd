"""Analytics and dashboards (Phase 5), computed from the marks teachers enter.

Who sees what (the same rules as marks entry):
- Principal: the whole school.
- Subject teacher: their subjects in the classes they teach.
- Class teacher: their own class, every subject (mark list, report cards).
- Parent: their own child, with class averages and their child's rank.
"""

import html
import io
import re
from uuid import UUID

import pymupdf as fitz
from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import select

from app.analytics.results import (
    BANDS,
    Season,
    all_results,
    exam_name,
    load_season,
    ordered_types,
    stats,
    subject_results,
)
from app.core.deps import ActiveUser, SchoolDb
from app.models import (
    AcademicYear,
    ClassTeacherAssignment,
    Exam,
    School,
    Section,
    Student,
    Subject,
    TeachingAssignment,
    User,
)
from app.models.marks import PASS_PERCENT

router = APIRouter(prefix="/analytics")


# ------------------------------------------------------------------ access
def _year(db, year_id: UUID | None) -> AcademicYear:
    year = (
        db.get(AcademicYear, year_id)
        if year_id
        else db.scalar(select(AcademicYear).where(AcademicYear.is_current.is_(True)))
    )
    if year is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No academic year found.")
    return year


def _admin(user) -> None:
    if not user.has_role("school_admin"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the principal can see this.")


def _taught(db, user, year_id: UUID) -> list[tuple[Section, Subject]]:
    """The (class, subject) pairs this teacher teaches in the year."""
    if not user.has_role("teacher"):
        return []
    pairs = []
    for a in db.scalars(
        select(TeachingAssignment).where(TeachingAssignment.teacher_user_id == user.id)
    ):
        section, subject = db.get(Section, a.section_id), db.get(Subject, a.subject_id)
        if section and subject and section.academic_year_id == year_id:
            pairs.append((section, subject))
    return sorted(pairs, key=lambda p: (p[0].standard, p[0].name, p[1].name))


def _class_section(db, user, section_id: UUID) -> Section:
    """A class whose full results this user may see: the principal, or its class teacher."""
    section = db.get(Section, section_id)
    if section is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Class not found.")
    if user.has_role("school_admin"):
        return section
    is_class_teacher = db.scalar(
        select(ClassTeacherAssignment.id).where(
            ClassTeacherAssignment.section_id == section_id,
            ClassTeacherAssignment.teacher_user_id == user.id,
        )
    )
    if not is_class_teacher:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only the class teacher and the principal see this class."
        )
    return section


def _label(section: Section) -> str:
    return f"{section.standard}-{section.name}"


def _season_types(db, year_id: UUID, standard: int | None = None) -> list[str]:
    query = select(Exam.exam_type).where(Exam.academic_year_id == year_id)
    if standard is not None:
        query = query.where(Exam.standard == standard)
    return ordered_types(set(db.scalars(query)))


# ------------------------------------------------------------------ shared pieces
def _student_out(s) -> dict:
    return {
        "student_id": str(s.student_id),
        "roll_number": s.roll_number,
        "full_name": s.full_name,
        "class": s.section_label,
        "total": s.total,
        "total_max": s.total_max,
        "percent": s.percent,
        "result": s.result,
        "rank": s.rank,
        "failed_subjects": s.failed_subjects,
    }


def _support(students) -> list[dict]:
    """Students who failed (or were absent in) one or more subjects."""
    out = [
        {**_student_out(s), "reason": "Failed / absent: " + ", ".join(s.failed_subjects)}
        for s in students
        if s.failed_subjects
    ]
    return sorted(out, key=lambda r: (-len(r["failed_subjects"]), r["percent"] or 0))


# ------------------------------------------------------------------ principal
@router.get("/options")
def options(user: ActiveUser, db: SchoolDb, year_id: UUID | None = None):
    """The exams with marks to analyse in the year (for the filters)."""
    year = _year(db, year_id)
    standards = sorted(
        set(db.scalars(select(Exam.standard).where(Exam.academic_year_id == year.id)))
    )
    return {
        "year_id": str(year.id),
        "year": year.name,
        "exam_types": [{"value": t, "label": exam_name(t)} for t in _season_types(db, year.id)],
        "standards": standards,
        "pass_percent": PASS_PERCENT,
        "bands": [b for b, _ in BANDS],
    }


@router.get("/school")
def school_dashboard(
    user: ActiveUser,
    db: SchoolDb,
    exam_type: str,
    year_id: UUID | None = None,
    standard: int | None = None,
):
    """The principal's dashboard for one exam (all standards, or one)."""
    _admin(user)
    year = _year(db, year_id)
    standards = (
        [standard]
        if standard
        else sorted(
            set(
                db.scalars(
                    select(Exam.standard).where(
                        Exam.academic_year_id == year.id, Exam.exam_type == exam_type
                    )
                )
            )
        )
    )
    seasons = [load_season(db, year.id, exam_type, std) for std in standards]
    everything = [r for s in seasons for r in all_results(s)]
    overall = stats(everything)
    students = [st for s in seasons for st in s.students]

    by_class, by_subject, pending = [], [], []
    for season in seasons:
        for section_id in dict.fromkeys(st.section_id for st in season.students):
            label = next(st.section_label for st in season.students if st.section_id == section_id)
            by_class.append({"class": label, **stats(all_results(season, section_id))})
        for subject_id, name, _max in season.subjects:
            by_subject.append(
                {
                    "subject": name,
                    "standard": season.standard,
                    **stats(subject_results(season, subject_id)),
                }
            )
            for section_id in dict.fromkeys(st.section_id for st in season.students):
                part = subject_results(season, subject_id, section_id)
                entered = sum(1 for r in part if r.entered)
                if entered < len(part):
                    section = db.get(Section, section_id)
                    teacher = db.scalar(
                        select(User.full_name)
                        .join(TeachingAssignment, TeachingAssignment.teacher_user_id == User.id)
                        .where(
                            TeachingAssignment.section_id == section_id,
                            TeachingAssignment.subject_id == subject_id,
                        )
                    )
                    pending.append(
                        {
                            "class": _label(section),
                            "subject": name,
                            "teacher": teacher or "Not assigned",
                            "entered": entered,
                            "students": len(part),
                        }
                    )
    complete = [s for s in students if s.result != "Incomplete" and s.percent is not None]
    top = sorted(complete, key=lambda s: -(s.percent or 0))[:10]
    return {
        "year": year.name,
        "exam": exam_name(exam_type),
        "standard": standard,
        "cards": {
            "entered_percent": round(100 * overall["entered"] / overall["students"], 1)
            if overall["students"]
            else None,
            "pass_percent": overall["pass_percent"],
            "average_percent": overall["average_percent"],
            "absent": overall["absent"],
            "students": len(students),
        },
        "bands": overall["bands"],
        "by_class": by_class,
        "by_subject": by_subject,
        "pending": pending,
        "top": [_student_out(s) for s in top],
        "support": _support(students)[:50],
    }


@router.get("/trend")
def trend(
    user: ActiveUser,
    db: SchoolDb,
    standard: int,
    year_id: UUID | None = None,
    section_id: UUID | None = None,
    subject_id: UUID | None = None,
):
    """Pass % and average % across the year's exams (Quarterly -> Half-yearly -> Annual),
    for a standard, a class and/or a subject. Teachers: their own subject or class."""
    year = _year(db, year_id)
    if not user.has_role("school_admin"):
        allowed = section_id is not None and (
            any(
                s.id == section_id and (subject_id is None or subj.id == subject_id)
                for s, subj in _taught(db, user, year.id)
            )
            or db.scalar(
                select(ClassTeacherAssignment.id).where(
                    ClassTeacherAssignment.section_id == section_id,
                    ClassTeacherAssignment.teacher_user_id == user.id,
                )
            )
        )
        if not allowed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You can't see this trend.")
    points = []
    for exam_type in _season_types(db, year.id, standard):
        season = load_season(db, year.id, exam_type, standard, {section_id} if section_id else None)
        results = subject_results(season, subject_id) if subject_id else all_results(season)
        s = stats(results)
        points.append(
            {
                "exam_type": exam_type,
                "exam": exam_name(exam_type),
                "pass_percent": s["pass_percent"],
                "average_percent": s["average_percent"],
            }
        )
    return {"points": points}


# ------------------------------------------------------------------ subject teacher
@router.get("/teacher")
def teacher_dashboard(user: ActiveUser, db: SchoolDb, exam_type: str, year_id: UUID | None = None):
    """For each class a teacher teaches a subject in: results, bands and who failed."""
    year = _year(db, year_id)
    out = []
    seasons: dict[int, Season] = {}
    for section, subject in _taught(db, user, year.id):
        if section.standard not in seasons:
            seasons[section.standard] = load_season(db, year.id, exam_type, section.standard)
        season = seasons[section.standard]
        if subject.id not in {s[0] for s in season.subjects}:
            continue  # no exam for this subject yet
        results = subject_results(season, subject.id, section.id)
        names = {st.student_id: st for st in season.students if st.section_id == section.id}
        failed = [
            {
                "roll_number": names[st_id].roll_number,
                "full_name": names[st_id].full_name,
                "marks": r.marks,
                "absent": r.absent,
            }
            for st_id in names
            for r in names[st_id].subjects
            if r.subject_id == subject.id and r.passed is False
        ]
        out.append(
            {
                "class": _label(section),
                "section_id": str(section.id),
                "subject": subject.name,
                "subject_id": str(subject.id),
                "standard": section.standard,
                "max_marks": next(s[2] for s in season.subjects if s[0] == subject.id),
                **stats(results),
                "failed_students": failed,
            }
        )
    return {"exam": exam_name(exam_type), "classes": out}


# ------------------------------------------------------------------ class mark list
def _class_season(db, user, section_id: UUID, exam_type: str) -> tuple[Section, Season]:
    section = _class_section(db, user, section_id)
    return section, load_season(
        db, section.academic_year_id, exam_type, section.standard, {section.id}
    )


@router.get("/class/{section_id}")
def class_results(section_id: UUID, user: ActiveUser, db: SchoolDb, exam_type: str):
    """The class mark list: every student x every subject, total, %, rank, result."""
    section, season = _class_season(db, user, section_id, exam_type)
    rows = []
    for st in season.students:
        rows.append(
            {
                **_student_out(st),
                "subjects": [
                    {
                        "subject_id": str(r.subject_id),
                        "marks": r.marks,
                        "absent": r.absent,
                        "percent": r.percent,
                        "passed": r.passed,
                    }
                    for r in st.subjects
                ],
            }
        )
    subjects = [
        {
            "subject_id": str(sid),
            "subject": name,
            "max_marks": maximum,
            **stats(subject_results(season, sid)),
        }
        for sid, name, maximum in season.subjects
    ]
    return {
        "class": _label(section),
        "exam": exam_name(exam_type),
        "exam_types": [
            {"value": t, "label": exam_name(t)}
            for t in _season_types(db, section.academic_year_id, section.standard)
        ],
        "pass_percent": PASS_PERCENT,
        "subjects": subjects,
        "rows": rows,
        "summary": stats(all_results(season)),
        "support": _support(season.students),
    }


@router.get("/my-classes")
def my_classes(user: ActiveUser, db: SchoolDb):
    """The classes whose mark list and report cards this user may open."""
    if user.has_role("school_admin"):
        year = _year(db, None)
        sections = db.scalars(
            select(Section)
            .where(Section.academic_year_id == year.id)
            .order_by(Section.standard, Section.name)
        ).all()
    else:
        sections = [
            db.get(Section, a.section_id)
            for a in db.scalars(
                select(ClassTeacherAssignment).where(
                    ClassTeacherAssignment.teacher_user_id == user.id
                )
            )
        ]
    return [{"section_id": str(s.id), "class": _label(s)} for s in sections if s]


def _fmt(value) -> str:
    if value is None:
        return ""
    v = float(value)
    return str(int(v)) if v == int(v) else f"{v:.1f}"


@router.get("/class/{section_id}/excel")
def class_excel(section_id: UUID, user: ActiveUser, db: SchoolDb, exam_type: str):
    """The class mark list as an Excel sheet."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    section, season = _class_season(db, user, section_id, exam_type)
    book = Workbook()
    ws = book.active
    ws.title = "Mark list"
    ws.append([f"{exam_name(exam_type)} - Class {_label(section)}"])
    ws["A1"].font = Font(bold=True, size=12)
    header = ["Roll number", "Student name"]
    header += [f"{name} ({maximum})" for _, name, maximum in season.subjects]
    header += ["Total", "Out of", "%", "Rank", "Result"]
    ws.append(header)
    for cell in ws[2]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="DDEBF7")
    for st in season.students:
        ws.append(
            [st.roll_number, st.full_name]
            + ["AB" if r.absent else (r.marks if r.marks is not None else "") for r in st.subjects]
            + [st.total, st.total_max, st.percent, st.rank or "", st.result]
        )
    ws.column_dimensions["B"].width = 30
    ws.freeze_panes = "C3"
    data = io.BytesIO()
    book.save(data)
    name = re.sub(r"[^A-Za-z0-9-]+", "-", f"mark-list-{_label(section)}-{exam_type}")
    return Response(
        data.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{name}.xlsx"'},
    )


# ------------------------------------------------------------------ report cards
REPORT_CSS = """
body { font-family: sans-serif; font-size: 10.5pt; }
h1 { font-size: 15pt; text-align: center; margin: 0; }
h2 { font-size: 12pt; text-align: center; margin: 2pt 0 10pt 0; }
table { border-collapse: collapse; width: 100%; }
td, th { border: 0.6pt solid #555; padding: 4pt 6pt; }
th { background-color: #e8eef7; }
.info td { border: none; padding: 2pt 0; }
.num { text-align: right; }
.sign td { border: none; padding-top: 40pt; text-align: center; }
"""


def _verdict(r) -> str:
    if r.absent:
        return "Absent"
    return {True: "Pass", False: "Fail"}.get(r.passed, "-")


def _report_card_html(school: str, exam: str, year: str, st, class_avg: dict, size: int) -> str:
    e = html.escape
    rows = "".join(
        f"<tr><td>{e(r.subject)}</td>"
        f"<td class='num'>{'AB' if r.absent else _fmt(r.marks) or '-'}</td>"
        f"<td class='num'>{r.max_marks}</td>"
        f"<td class='num'>{_fmt(r.percent) if r.percent is not None else '-'}</td>"
        f"<td>{_verdict(r)}</td>"
        f"<td class='num'>{_fmt(class_avg.get(r.subject_id))}</td></tr>"
        for r in st.subjects
    )
    rank = f"{st.rank} of {size}" if st.rank else "-"
    return f"""
<h1>{e(school)}</h1>
<h2>Report card: {e(exam)} {e(year)}</h2>
<table class="info">
<tr><td><b>Student:</b> {e(st.full_name)}</td><td><b>Roll number:</b> {e(st.roll_number)}</td></tr>
<tr><td><b>Class:</b> {e(st.section_label)}</td><td><b>Pass mark:</b> {PASS_PERCENT} %</td></tr>
</table>
<p></p>
<table>
<tr><th>Subject</th><th>Marks</th><th>Out of</th><th>%</th><th>Result</th>
<th>Class average</th></tr>
{rows}
<tr><th>Total</th><th class="num">{_fmt(st.total)}</th><th class="num">{st.total_max}</th>
<th class="num">{_fmt(st.percent)}</th><th>{e(st.result)}</th><th></th></tr>
</table>
<p><b>Rank in class:</b> {e(rank)}</p>
<table class="sign"><tr><td>Class teacher</td><td>Principal</td><td>Parent</td></tr></table>
"""


def _pdf(pages: list[str]) -> bytes:
    """One or more report cards, each starting on a new page (Tamil text works)."""
    buffer = io.BytesIO()
    writer = fitz.DocumentWriter(buffer)
    page, where = fitz.paper_rect("a4"), fitz.paper_rect("a4") + (45, 45, -45, -45)
    for body in pages:
        story = fitz.Story(html=body, user_css=REPORT_CSS)
        more = 1
        while more:
            device = writer.begin_page(page)
            more, _ = story.place(where)
            story.draw(device)
            writer.end_page()
    writer.close()
    return buffer.getvalue()


def _cards(db, user, season: Season, students, exam_type: str) -> bytes:
    school = getattr(db.get(School, user.school_id), "name", "")
    year = getattr(db.get(AcademicYear, season.year_id), "name", "")
    subject_ids = [sid for sid, _name, _max in season.subjects]
    pages = []
    for st in students:
        mates = [s for s in season.students if s.section_id == st.section_id]
        avg = {
            sid: _mean(
                [
                    r.marks
                    for s in mates
                    for r in s.subjects
                    if r.subject_id == sid and r.marks is not None
                ]
            )
            for sid in subject_ids
        }
        pages.append(_report_card_html(school, exam_name(exam_type), year, st, avg, len(mates)))
    return _pdf(pages or ["<p>No students in this class.</p>"])


def _mean(values: list) -> float | None:
    return round(sum(values) / len(values), 1) if values else None


@router.get("/class/{section_id}/report-cards")
def class_report_cards(
    section_id: UUID,
    user: ActiveUser,
    db: SchoolDb,
    exam_type: str,
    student_id: UUID | None = None,
):
    """Report cards for the class (or one student), one page each, as a PDF."""
    section, season = _class_season(db, user, section_id, exam_type)
    students = [s for s in season.students if student_id is None or s.student_id == student_id]
    data = _cards(db, user, season, students, exam_type)
    name = re.sub(r"[^A-Za-z0-9-]+", "-", f"report-cards-{_label(section)}-{exam_type}")
    return Response(
        data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{name}.pdf"'},
    )


# ------------------------------------------------------------------ parent
def _child(db, user) -> tuple[Student, Section]:
    if not user.has_role("parent") or not user.student_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This page is for parents.")
    student = db.get(Student, user.student_id)
    if student is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Student not found.")
    return student, db.get(Section, student.section_id)


@router.get("/my-child")
def my_child(user: ActiveUser, db: SchoolDb):
    """The child's results in every exam of the year, with class averages and rank."""
    student, section = _child(db, user)
    exams = []
    for exam_type in _season_types(db, section.academic_year_id, section.standard):
        season = load_season(
            db, section.academic_year_id, exam_type, section.standard, {section.id}
        )
        me = next((s for s in season.students if s.student_id == student.id), None)
        if me is None or not me.entered:
            continue  # nothing entered for this exam yet
        averages = {
            sid: _mean(
                [
                    r.marks
                    for s in season.students
                    for r in s.subjects
                    if r.subject_id == sid and r.marks is not None
                ]
            )
            for sid, _n, _m in season.subjects
        }
        exams.append(
            {
                "exam_type": exam_type,
                "exam": exam_name(exam_type),
                "subjects": [
                    {
                        "subject": r.subject,
                        "marks": r.marks,
                        "max_marks": r.max_marks,
                        "absent": r.absent,
                        "entered": r.entered,
                        "percent": r.percent,
                        "passed": r.passed,
                        "class_average": averages.get(r.subject_id),
                    }
                    for r in me.subjects
                ],
                "total": me.total,
                "total_max": me.total_max,
                "percent": me.percent,
                "result": me.result,
                "rank": me.rank,
                "class_size": len(season.students),
            }
        )
    return {
        "student": {
            "full_name": student.full_name,
            "roll_number": student.roll_number,
            "class": _label(section),
        },
        "pass_percent": PASS_PERCENT,
        "exams": exams,
    }


@router.get("/my-child/report-card")
def my_child_report_card(user: ActiveUser, db: SchoolDb, exam_type: str):
    student, section = _child(db, user)
    season = load_season(db, section.academic_year_id, exam_type, section.standard, {section.id})
    me = [s for s in season.students if s.student_id == student.id]
    data = _cards(db, user, season, me, exam_type)
    name = re.sub(r"[^A-Za-z0-9-]+", "-", f"report-card-{student.full_name}-{exam_type}")
    return Response(
        data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{name}.pdf"'},
    )
