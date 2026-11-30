"""Login, sessions and passwords. Always runs on a platform session, because
it must find a user before anyone knows which school they belong to."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import (
    DUMMY_HASH,
    create_access_token,
    hash_password,
    hash_token,
    new_refresh_token,
    password_problem,
    verify_password,
)
from app.models import RefreshToken, School, SchoolMembership, Student, User
from app.services import audit

REUSE_GRACE = timedelta(seconds=20)  # two tabs refreshing at the same moment


class AuthError(Exception):
    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.message, self.status = message, status


@dataclass
class SessionTokens:
    access_token: str
    refresh_token: str
    user: User
    school_id: UUID | None


def _now() -> datetime:
    return datetime.now(UTC)


def active_memberships(db: Session, user_id: UUID) -> list[SchoolMembership]:
    """The user's active memberships in active schools, ordered by school name."""
    return list(
        db.scalars(
            select(SchoolMembership)
            .join(School)
            .where(
                SchoolMembership.user_id == user_id,
                SchoolMembership.is_active.is_(True),
                School.status == "active",
            )
            .order_by(School.name)
        )
    )


def roles_in_school(db: Session, user_id: UUID, school_id: UUID) -> list[str]:
    return sorted(m.role for m in active_memberships(db, user_id) if m.school_id == school_id)


def access_token_for(db: Session, user: User, school_id: UUID | None) -> str:
    roles = roles_in_school(db, user.id, school_id) if school_id else []
    student_id = None
    if "parent" in roles:
        student_id = db.scalar(select(Student.id).where(Student.parent_user_id == user.id))
    return create_access_token(
        user_id=user.id,
        school_id=school_id,
        roles=roles,
        is_master=user.is_master_admin,
        must_change_password=user.must_change_password,
        student_id=student_id,
    )


def _start_session(
    db: Session, user: User, school_id: UUID | None, user_agent: str
) -> SessionTokens:
    raw, hashed = new_refresh_token()
    db.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hashed,
            school_id=school_id,
            expires_at=_now() + timedelta(days=settings.refresh_token_days),
            user_agent=user_agent[:300],
        )
    )
    return SessionTokens(access_token_for(db, user, school_id), raw, user, school_id)


def login(
    db: Session, username: str, password: str, *, user_agent: str = "", ip: str = ""
) -> SessionTokens:
    user = db.scalar(select(User).where(User.username == username.strip().lower()))
    if user is None:
        verify_password(password, DUMMY_HASH)  # same time as a real check
        raise AuthError("Wrong username or password.")

    if user.locked_until and user.locked_until > _now():
        minutes = max(1, int((user.locked_until - _now()).total_seconds() // 60) + 1)
        raise AuthError(f"Too many failed attempts. Try again in {minutes} minutes.", 429)

    if not verify_password(password, user.password_hash):
        user.failed_logins += 1
        if user.failed_logins >= settings.login_max_failures:
            user.failed_logins = 0
            user.locked_until = _now() + timedelta(minutes=settings.lockout_minutes)
            audit.record(
                db,
                action="user.locked",
                entity_type="user",
                entity_id=user.id,
                actor_id=None,
                ip=ip,
            )
        db.commit()
        raise AuthError("Wrong username or password.")

    if not user.is_active:
        raise AuthError("This account is disabled. Contact your school office.", 403)

    memberships = active_memberships(db, user.id)
    if not user.is_master_admin and not memberships:
        raise AuthError("This account has no access to an active school.", 403)

    user.failed_logins, user.locked_until, user.last_login_at = 0, None, _now()
    school_id = None if user.is_master_admin else memberships[0].school_id
    tokens = _start_session(db, user, school_id, user_agent)
    db.commit()
    return tokens


def _valid_token(db: Session, raw: str) -> RefreshToken:
    token = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw or "")))
    if token is None:
        raise AuthError("Your session has ended. Please log in again.")
    if token.revoked_at is not None:
        if token.replaced_by and _now() - token.revoked_at > REUSE_GRACE:
            # An old, already-rotated token came back: it may have been stolen.
            # End every session of this user to be safe.
            revoke_all(db, token.user_id)
            audit.record(
                db,
                action="session.reuse_detected",
                entity_type="user",
                entity_id=token.user_id,
                actor_id=None,
            )
            db.commit()
        raise AuthError("Your session has ended. Please log in again.")
    if token.expires_at < _now():
        raise AuthError("Your session has expired. Please log in again.")
    return token


def refresh(db: Session, raw: str, *, user_agent: str = "") -> SessionTokens:
    """Swaps a refresh token for a new one (rotation) plus a new access token."""
    old = _valid_token(db, raw)
    user = db.get(User, old.user_id)
    if user is None or not user.is_active:
        raise AuthError("This account is disabled.", 403)
    school_id = old.school_id
    if school_id and not roles_in_school(db, user.id, school_id):
        raise AuthError("You no longer have access to this school.", 403)
    tokens = _start_session(db, user, school_id, user_agent)
    db.flush()
    new_id = db.scalar(
        select(RefreshToken.id).where(RefreshToken.token_hash == hash_token(tokens.refresh_token))
    )
    old.revoked_at, old.replaced_by = _now(), new_id
    db.commit()
    return tokens


def revoke_all(db: Session, user_id: UUID) -> None:
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=_now())
    )


def revoke_school_sessions(db: Session, school_id: UUID) -> None:
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.school_id == school_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=_now())
    )


def logout(db: Session, raw: str, *, everywhere: bool = False) -> None:
    token = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw or "")))
    if token:
        if everywhere:
            revoke_all(db, token.user_id)
        elif token.revoked_at is None:
            token.revoked_at = _now()
        db.commit()


def change_password(
    db: Session,
    user_id: UUID,
    current: str,
    new: str,
    *,
    school_id: UUID | None,
    user_agent: str = "",
) -> SessionTokens:
    user = db.get(User, user_id)
    if user is None or not verify_password(current, user.password_hash):
        raise AuthError("Your current password is not correct.", 400)
    if problem := password_problem(new):
        raise AuthError(problem, 400)
    if new == current:
        raise AuthError("Choose a password different from the current one.", 400)
    user.password_hash, user.must_change_password = hash_password(new), False
    revoke_all(db, user.id)  # sign out every other device
    tokens = _start_session(db, user, school_id, user_agent)
    audit.record(
        db,
        action="user.change_password",
        entity_type="user",
        entity_id=user.id,
        actor_id=user.id,
        school_id=school_id,
    )
    db.commit()
    return tokens


def switch_school(db: Session, user_id: UUID, raw: str, school_id: UUID) -> str:
    token = _valid_token(db, raw)
    if token.user_id != user_id:
        raise AuthError("Your session has ended. Please log in again.")
    user = db.get(User, user_id)
    if not roles_in_school(db, user_id, school_id):
        raise AuthError("You don't have access to that school.", 403)
    token.school_id = school_id
    db.commit()
    return access_token_for(db, user, school_id)
