"""Reusable FastAPI dependencies: who is calling, what may they do, and a
database session that can only see their own school.

Rule for every router: school data is read and written ONLY through
`SchoolDb`, never through a platform session.
"""

from collections.abc import Generator
from dataclasses import dataclass, field
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.database import get_db, get_platform_db, platform_session, school_session
from app.core.security import decode_access_token
from app.models import School, User
from app.services.auth import roles_in_school

DbSession = Annotated[Session, Depends(get_db)]
PlatformDb = Annotated[Session, Depends(get_platform_db)]

_bearer = HTTPBearer(auto_error=False)


@dataclass
class CurrentUser:
    id: UUID
    username: str
    full_name: str
    is_master: bool
    must_change_password: bool
    school_id: UUID | None = None
    roles: set[str] = field(default_factory=set)
    student_id: UUID | None = None

    def has_role(self, *roles: str) -> bool:
        return bool(self.roles.intersection(roles))


def _unauthorized(message: str = "Please log in.") -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, message, headers={"WWW-Authenticate": "Bearer"}
    )


def get_current_user(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentUser:
    """Checks the token AND the database on every request, so a disabled user,
    suspended school or removed role takes effect immediately."""
    if creds is None:
        raise _unauthorized()
    try:
        claims = decode_access_token(creds.credentials)
    except jwt.ExpiredSignatureError:
        raise _unauthorized("Your session expired.") from None
    except jwt.PyJWTError:
        raise _unauthorized() from None

    with platform_session() as db:
        user = db.get(User, UUID(claims["sub"]))
        if user is None or not user.is_active:
            raise _unauthorized("This account is disabled.")
        school_id = UUID(claims["sid"]) if claims.get("sid") else None
        roles: set[str] = set()
        if school_id:
            school = db.get(School, school_id)
            if school is None or school.status != "active":
                raise _unauthorized("This school's access is suspended.")
            roles = set(roles_in_school(db, user.id, school_id))
            if not roles:
                raise _unauthorized("You no longer have access to this school.")
        return CurrentUser(
            id=user.id,
            username=user.username,
            full_name=user.full_name,
            is_master=user.is_master_admin,
            must_change_password=user.must_change_password,
            school_id=school_id,
            roles=roles,
            student_id=UUID(claims["stu"]) if claims.get("stu") and "parent" in roles else None,
        )


AnyUser = Annotated[CurrentUser, Depends(get_current_user)]


def get_active_user(user: AnyUser) -> CurrentUser:
    """Like AnyUser, but blocks everything until a temporary password is changed."""
    if user.must_change_password:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Change your password first.")
    return user


ActiveUser = Annotated[CurrentUser, Depends(get_active_user)]


def require_master(user: ActiveUser) -> CurrentUser:
    if not user.is_master:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the app owner can do this.")
    return user


MasterAdmin = Annotated[CurrentUser, Depends(require_master)]


def require_roles(*roles: str):
    """Dependency factory: the user must hold one of these roles in their school."""

    def check(user: ActiveUser) -> CurrentUser:
        if not user.school_id or not user.has_role(*roles):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You don't have access to this.")
        return user

    return check


SchoolAdmin = Annotated[CurrentUser, Depends(require_roles("school_admin"))]
Teacher = Annotated[CurrentUser, Depends(require_roles("teacher"))]
Parent = Annotated[CurrentUser, Depends(require_roles("parent"))]


def get_school_db(user: ActiveUser) -> Generator[Session, None, None]:
    """A session that can only ever see the caller's own school (row-level security)."""
    if not user.school_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Choose a school first.")
    db = school_session(user.school_id)
    try:
        yield db
    finally:
        db.close()


SchoolDb = Annotated[Session, Depends(get_school_db)]


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    return (forwarded.split(",")[0].strip() or (request.client.host if request.client else ""))[:64]
