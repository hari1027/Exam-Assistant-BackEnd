from uuid import UUID

from sqlalchemy.orm import Session

from app.models import AuditLog


def record(
    db: Session,
    *,
    action: str,
    entity_type: str,
    entity_id: object = "",
    actor_id: UUID | None,
    school_id: UUID | None = None,
    before: dict | None = None,
    after: dict | None = None,
    ip: str = "",
) -> None:
    """Adds an audit entry to the current transaction (saved with the change itself)."""
    db.add(
        AuditLog(
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id or ""),
            actor_user_id=actor_id,
            school_id=school_id,
            before=before,
            after=after,
            ip_address=ip,
        )
    )
