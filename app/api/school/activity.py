"""The school's activity log: searchable, filterable and paginated."""

from datetime import date, datetime, time, timedelta

from fastapi import APIRouter
from sqlalchemy import Text, cast, or_, select

from app.core.deps import SchoolAdmin, SchoolDb
from app.core.pagination import Page, Paging, like, paginate
from app.models import AuditLog, School, User
from app.schemas.school import AuditChange, AuditEntry
from app.services.audit_text import changes, describe, entity_labels, teacher_names

router = APIRouter(tags=["activity log"])

CATEGORIES = {
    "teacher": ("teacher.",),
    "student": ("student.", "parent."),
    "class": ("section.", "class_teachers.", "assignments."),
    "subject": ("subject.",),
    "year": ("year.",),
    "account": ("user.", "school_admin."),
    "marks": ("marks.",),
}


@router.get("/audit", response_model=Page[AuditEntry])
def audit_log(
    admin: SchoolAdmin,
    db: SchoolDb,
    paging: Paging,
    q: str = "",
    category: str = "",
    date_from: date | None = None,
    date_to: date | None = None,
):
    query = (
        select(AuditLog, User)
        .outerjoin(User, AuditLog.actor_user_id == User.id)
        .where(AuditLog.school_id == admin.school_id)
    )
    if category in CATEGORIES:
        query = query.where(or_(*[AuditLog.action.startswith(p) for p in CATEGORIES[category]]))
    if date_from:
        query = query.where(AuditLog.created_at >= datetime.combine(date_from, time.min))
    if date_to:
        query = query.where(
            AuditLog.created_at < datetime.combine(date_to + timedelta(days=1), time.min)
        )
    if q.strip():
        pattern = like(q)
        query = query.where(
            or_(
                AuditLog.action.ilike(pattern),
                User.full_name.ilike(pattern),
                User.username.ilike(pattern),
                cast(AuditLog.after, Text).ilike(pattern),
                cast(AuditLog.before, Text).ilike(pattern),
            )
        )
    query = query.order_by(AuditLog.created_at.desc())

    # The labels for one page are looked up together, after paginating.
    page = paginate(db, query, paging, lambda row: row)
    entries = [log for log, _ in page.items]
    labels, teachers = entity_labels(db, entries), teacher_names(db, entries)
    school_name = db.scalar(select(School.name).where(School.id == admin.school_id))

    def to_out(row) -> AuditEntry:
        log, actor = row
        actor_name = (
            actor.full_name if actor else ("App owner" if log.actor_user_id else school_name)
        )
        return AuditEntry(
            id=log.id,
            created_at=log.created_at,
            action=log.action,
            category=next(
                (c for c, prefixes in CATEGORIES.items() if log.action.startswith(prefixes)),
                "other",
            ),
            summary=describe(log, labels, actor_name),
            actor_name=actor_name,
            actor_username=actor.username if actor else None,
            ip_address=log.ip_address or "",
            changes=[AuditChange(**c) for c in changes(log, teachers)],
        )

    return Page(
        items=[to_out(r) for r in page.items],
        total=page.total,
        page=page.page,
        page_size=page.page_size,
        pages=page.pages,
    )
