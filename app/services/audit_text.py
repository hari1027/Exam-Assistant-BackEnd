"""Turns raw audit entries into plain-language descriptions and change lists."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AcademicYear, AuditLog, Section, Student, Subject, User

FIELD_NAMES = {
    "full_name": "Name",
    "is_active": "Active",
    "roll_number": "Roll no.",
    "status": "Status",
    "name": "Name",
    "label": "Class",
    "username": "Username",
    "standard": "Standard",
}


def _fmt(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, list):
        return ", ".join(map(str, value))
    return str(value)


def entity_labels(db: Session, entries: list[AuditLog]) -> dict[str, str]:
    """Names for the people and things the entries point to, looked up in one go."""
    ids: dict[str, set] = {}
    for e in entries:
        if e.entity_id:
            ids.setdefault(e.entity_type, set()).add(e.entity_id)
    labels: dict[str, str] = {}

    def uuids(kind: str) -> list[UUID]:
        out = []
        for raw in ids.get(kind, ()):
            try:
                out.append(UUID(raw))
            except ValueError:
                pass
        return out

    for u in db.scalars(select(User).where(User.id.in_(uuids("user")))):
        labels[str(u.id)] = u.full_name
    for s in db.scalars(select(Student).where(Student.id.in_(uuids("student")))):
        labels[str(s.id)] = f"{s.full_name} (roll {s.roll_number})"
    for s in db.scalars(select(Section).where(Section.id.in_(uuids("section")))):
        labels[str(s.id)] = f"{s.standard}-{s.name}"
    for s in db.scalars(select(Subject).where(Subject.id.in_(uuids("subject")))):
        labels[str(s.id)] = f"{s.name} (Standard {s.standard})"
    for y in db.scalars(select(AcademicYear).where(AcademicYear.id.in_(uuids("academic_year")))):
        labels[str(y.id)] = y.name
    return labels


def teacher_names(db: Session, entries: list[AuditLog]) -> dict[str, str]:
    """Teacher ids saved inside class-teacher entries, turned into names."""
    raw = {
        str(v)
        for e in entries
        if e.action == "class_teachers.save"
        for v in ((e.after or {}).get("classes") or {}).values()
        if v
    }
    try:
        wanted = [UUID(x) for x in raw]
    except ValueError:
        wanted = []
    return {str(u.id): u.full_name for u in db.scalars(select(User).where(User.id.in_(wanted)))}


def describe(e: AuditLog, labels: dict[str, str], actor: str) -> str:
    a, b = e.after or {}, e.before or {}
    target = labels.get(e.entity_id) or a.get("full_name") or a.get("name") or "a record"
    texts = {
        "teacher.create": f"Added teacher {a.get('full_name')} ({a.get('username')})",
        "teacher.update": f"Changed teacher {target}",
        "teacher.reset_password": f"Reset the password of teacher {target}",
        "student.create": (
            f"Added student {a.get('name')} (roll {a.get('roll')}) to {a.get('class')}"
        ),
        "student.update": f"Changed student {target}",
        "student.import": (
            f"Imported {a.get('created', 0)} students into {a.get('class')}"
            + (f"; {a['errors']} rows skipped" if a.get("errors") else "")
        ),
        "parent.print_slips": f"Printed {a.get('slips')} parent login slips for {a.get('class')}",
        "marks.save": (
            f"Saved marks for {a.get('students', 0)} students in {a.get('class')}, {a.get('exam')}"
            + (f" ({a['absent']} absent)" if a.get("absent") else "")
            + (f"; cleared {a['cleared']}" if a.get("cleared") else "")
        ),
        "marks.clear": f"Cleared {a.get('cleared', 0)} marks in {a.get('class')}, {a.get('exam')}",
        "marks.upload": (
            f"Uploaded marks from Excel for {a.get('class')}, {a.get('exam')}: "
            f"{a.get('saved', 0)} saved"
            + (f", {a['errors']} rows not saved" if a.get("errors") else "")
        ),
        "assignments.save": (
            f"Saved subject teachers for {a.get('year')} ({a.get('cells_changed', 0)} changes)"
        ),
        "class_teachers.save": f"Saved class teachers for {a.get('year')}",
        "section.create": (
            f"Added classes {', '.join(a.get('classes') or []) or '(none new)'} in {a.get('year')}"
        ),
        "section.rename": f"Renamed class {b.get('label')} to {a.get('label')}",
        "section.delete": f"Removed class {b.get('label')}",
        "subject.create": f"Added subject {a.get('name')} for Standard {a.get('standard')}",
        "subject.update": f"Changed subject {target}",
        "subject.add_defaults": f"Added {a.get('added', 0)} Tamil Nadu subjects",
        "year.create": f"Added academic year {a.get('name')}",
        "year.make_current": f"Made {a.get('name')} the current year",
        "school_admin.create": (
            f"App owner added school admin {a.get('full_name')} ({a.get('username')})"
        ),
        "school_admin.update": f"App owner changed school admin {target}",
        "school_admin.set_schools": f"App owner changed which schools {target} manages",
        "school_admin.reset_password": f"App owner reset the password of {target}",
        "user.change_password": f"{actor} changed their own password",
    }
    return texts.get(e.action, e.action.replace("_", " ").replace(".", ": "))


def changes(e: AuditLog, teachers: dict[str, str]) -> list[dict]:
    a, b = e.after or {}, e.before or {}
    if e.action == "class_teachers.save":
        return [
            {
                "field": f"Class {cls}",
                "before": None,
                "after": teachers.get(str(tid), "Unknown teacher") if tid else "No class teacher",
            }
            for cls, tid in sorted((a.get("classes") or {}).items())
        ]
    if not b:  # creations: the details are already in the summary
        return []
    return [
        {
            "field": FIELD_NAMES.get(k, k.replace("_", " ").capitalize()),
            "before": _fmt(b.get(k)),
            "after": _fmt(a.get(k)),
        }
        for k in sorted(set(a) | set(b))
        if b.get(k) != a.get(k)
    ]
