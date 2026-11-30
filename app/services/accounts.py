"""Creating and changing user accounts from school screens.

Login accounts are platform data (a username is unique across the whole app),
so these functions use a platform session. Every function takes the school_id
from the caller's verified token and the caller must already have checked,
through a school-scoped session, that the person belongs to that school.
"""

import secrets
from uuid import UUID

from sqlalchemy import select

from app.core.database import platform_session
from app.core.security import hash_password, temporary_password
from app.models import SchoolMembership, User
from app.services.auth import revoke_all


class UsernameTaken(Exception):
    pass


def username_exists(username: str) -> bool:
    with platform_session() as db:
        return db.scalar(select(User.id).where(User.username == username)) is not None


def create_member(school_id: UUID, role: str, username: str, full_name: str) -> tuple[UUID, str]:
    """Creates a login plus its membership in the school. Returns (user id, temporary password)."""
    password = temporary_password()
    with platform_session() as db:
        if db.scalar(select(User.id).where(User.username == username)):
            raise UsernameTaken(username)
        user = User(
            username=username,
            full_name=full_name,
            password_hash=hash_password(password),
            must_change_password=True,
        )
        db.add(user)
        db.flush()
        db.add(SchoolMembership(user_id=user.id, school_id=school_id, role=role))
        db.commit()
        return user.id, password


def new_parent_username(school_code: str) -> str:
    """For example svm01-482913: the school code plus six random digits."""
    while True:
        candidate = f"{school_code.lower()}-{secrets.randbelow(900000) + 100000}"
        if not username_exists(candidate):
            return candidate


def delete_user(user_id: UUID) -> None:
    """Undo for a half-finished create (for example, the student row failed)."""
    with platform_session() as db:
        if user := db.get(User, user_id):
            db.delete(user)
            db.commit()


def reset_password(user_id: UUID) -> str:
    password = temporary_password()
    with platform_session() as db:
        user = db.get(User, user_id)
        user.password_hash, user.must_change_password = hash_password(password), True
        user.failed_logins, user.locked_until = 0, None
        revoke_all(db, user.id)
        db.commit()
    return password


def rename(user_id: UUID, full_name: str) -> None:
    with platform_session() as db:
        db.get(User, user_id).full_name = full_name
        db.commit()
