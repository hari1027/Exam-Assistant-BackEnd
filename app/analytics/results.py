"""Results from the marks teachers enter: one place that computes them, so every
dashboard, mark list, report card and parent view agrees.

An exam "season" is every subject's exam of one type (Quarterly, Half-yearly or
Annual) for one standard in one academic year, e.g. Std 7 Quarterly 2026-27.
"""

import uuid
from dataclasses import dataclass, field

from sqlalchemy import func, select

from app.models import Exam, Section, Student, Subject
from app.models.exams import EXAM_TYPES
from app.models.marks import PASS_PERCENT, ExamMark

BANDS = [("90-100", 90), ("75-89", 75), ("60-74", 60), ("35-59", 35), ("Below 35", 0)]


@dataclass
class SubjectResult:
    subject_id: uuid.UUID
    subject: str
    exam_id: uuid.UUID
    max_marks: int
    marks: float | None = None  # None: absent or not entered yet
    absent: bool = False

    @property
    def entered(self) -> bool:
        return self.absent or self.marks is not None

    @property
    def percent(self) -> float | None:
        return None if self.marks is None else round(100 * self.marks / self.max_marks, 1)

    @property
    def passed(self) -> bool | None:
        if not self.entered:
            return None
        return not self.absent and self.percent is not None and self.percent >= PASS_PERCENT


@dataclass
class StudentResult:
    student_id: uuid.UUID
    roll_number: str
    full_name: str
    section_id: uuid.UUID
    section_label: str
    subjects: list[SubjectResult] = field(default_factory=list)
    rank: int | None = None

    @property
    def entered(self) -> list[SubjectResult]:
        return [s for s in self.subjects if s.entered]

    @property
    def total(self) -> float:
        return sum(s.marks or 0 for s in self.entered)  # absent counts as 0

    @property
    def total_max(self) -> int:
        return sum(s.max_marks for s in self.entered)

    @property
    def percent(self) -> float | None:
        return round(100 * self.total / self.total_max, 1) if self.total_max else None

    @property
    def result(self) -> str:
        """Pass: every subject passed. Absent counts as not passed. Incomplete: marks
        are still being entered."""
        if not self.subjects or len(self.entered) < len(self.subjects):
            return "Incomplete"
        return "Pass" if all(s.passed for s in self.subjects) else "Fail"

    @property
    def failed_subjects(self) -> list[str]:
        return [s.subject for s in self.entered if s.passed is False]


@dataclass
class Season:
    year_id: uuid.UUID
    exam_type: str
    standard: int
    exams: list[Exam]
    subjects: list[tuple[uuid.UUID, str, int]]  # subject id, name, max marks
    students: list[StudentResult]


def exam_name(exam_type: str) -> str:
    return {
        "quarterly": "Quarterly Examination",
        "half_yearly": "Half-yearly Examination",
        "annual": "Annual Examination",
    }.get(exam_type, exam_type.replace("_", " ").title())


def _label(section: Section) -> str:
    return f"{section.standard}-{section.name}"


def load_season(
    db,
    year_id: uuid.UUID,
    exam_type: str,
    standard: int,
    section_ids: set[uuid.UUID] | None = None,
) -> Season:
    """Every student's results for one season (optionally only some classes)."""
    from app.api.school.marks import max_marks_of

    exams = []
    subjects = []
    for exam in db.scalars(
        select(Exam).where(
            Exam.academic_year_id == year_id,
            Exam.exam_type == exam_type,
            Exam.standard == standard,
        )
    ):
        maximum = max_marks_of(db, exam)
        subject = db.get(Subject, exam.subject_id)
        if maximum and subject is not None:
            exams.append(exam)
            subjects.append((subject.id, subject.name, maximum, exam.id))
    subjects.sort(key=lambda s: s[1])
    sections = {
        s.id: s
        for s in db.scalars(
            select(Section).where(Section.academic_year_id == year_id, Section.standard == standard)
        )
        if section_ids is None or s.id in section_ids
    }
    marks = {}
    if exams and sections:
        for m in db.scalars(
            select(ExamMark).where(
                ExamMark.exam_id.in_([e.id for e in exams]),
                ExamMark.section_id.in_(list(sections)),
            )
        ):
            marks[(m.exam_id, m.student_id)] = m
    students = []
    if sections:
        for st in db.scalars(
            select(Student)
            .where(Student.section_id.in_(list(sections)), Student.status == "active")
            .order_by(Student.section_id, func.length(Student.roll_number), Student.roll_number)
        ):
            result = StudentResult(
                student_id=st.id,
                roll_number=st.roll_number,
                full_name=st.full_name,
                section_id=st.section_id,
                section_label=_label(sections[st.section_id]),
            )
            for subject_id, name, maximum, exam_id in subjects:
                m = marks.get((exam_id, st.id))
                result.subjects.append(
                    SubjectResult(
                        subject_id=subject_id,
                        subject=name,
                        exam_id=exam_id,
                        max_marks=maximum,
                        marks=float(m.marks) if m and m.marks is not None else None,
                        absent=bool(m and m.absent),
                    )
                )
            students.append(result)
    rank_by_class(students)
    return Season(
        year_id=year_id,
        exam_type=exam_type,
        standard=standard,
        exams=exams,
        subjects=[(s[0], s[1], s[2]) for s in subjects],
        students=students,
    )


def rank_by_class(students: list[StudentResult]) -> None:
    """Class rank by overall percentage; equal percentages share a rank (1, 2, 2, 4).
    Only students with every subject entered are ranked."""
    by_class: dict[uuid.UUID, list[StudentResult]] = {}
    for s in students:
        s.rank = None
        if s.result != "Incomplete" and s.percent is not None:
            by_class.setdefault(s.section_id, []).append(s)
    for group in by_class.values():
        group.sort(key=lambda s: -(s.percent or 0))
        for i, s in enumerate(group):
            s.rank = i + 1 if i == 0 or s.percent != group[i - 1].percent else group[i - 1].rank


def stats(results: list[SubjectResult]) -> dict:
    """Pass %, average % (absentees excluded), highest, lowest and grade bands."""
    present = [r for r in results if r.marks is not None]
    percents = [r.percent for r in present if r.percent is not None]
    passed = sum(1 for r in present if r.passed)
    return {
        "students": len(results),
        "entered": sum(1 for r in results if r.entered),
        "appeared": len(present),
        "absent": sum(1 for r in results if r.absent),
        "passed": passed,
        "failed": len(present) - passed,
        "pass_percent": round(100 * passed / len(present), 1) if present else None,
        "average_percent": round(sum(percents) / len(percents), 1) if percents else None,
        "highest": max((r.marks for r in present), default=None),
        "lowest": min((r.marks for r in present), default=None),
        "bands": band_counts(percents),
    }


def band_counts(percents: list[float]) -> list[dict]:
    counts = {name: 0 for name, _ in BANDS}
    for p in percents:
        for name, low in BANDS:
            if p >= low:
                counts[name] += 1
                break
    return [{"band": name, "count": counts[name]} for name, _ in BANDS]


def subject_results(season: Season, subject_id: uuid.UUID, section_id=None) -> list:
    return [
        sr
        for st in season.students
        if section_id is None or st.section_id == section_id
        for sr in st.subjects
        if sr.subject_id == subject_id
    ]


def all_results(season: Season, section_id=None) -> list:
    return [
        sr
        for st in season.students
        if section_id is None or st.section_id == section_id
        for sr in st.subjects
    ]


def ordered_types(types: set[str]) -> list[str]:
    return [t for t in EXAM_TYPES if t in types]
