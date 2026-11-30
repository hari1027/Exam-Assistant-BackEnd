"""Passwords and tokens.

- Passwords are hashed with Argon2 (the current best practice).
- Access tokens: short-lived signed JWTs sent in the Authorization header.
- Refresh tokens: long random strings in an httpOnly cookie; only their
  SHA-256 hash is stored, so a database leak does not leak sessions.
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from pwdlib import PasswordHash

from app.core.config import settings

_hasher = PasswordHash.recommended()
_ALGORITHM = "HS256"
# No look-alike characters (0/O, 1/l/I), so printed passwords are easy to type.
_TEMP_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789"


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password, password_hash)
    except Exception:
        return False


# A real hash to compare against when the username doesn't exist, so a wrong
# username takes as long as a wrong password (no username guessing by timing).
DUMMY_HASH = hash_password("not-a-real-password-0")


def password_problem(password: str) -> str | None:
    """Returns why a new password is too weak, or None if it is fine."""
    if len(password) < 8:
        return "Use at least 8 characters."
    if not any(c.isalpha() for c in password) or not any(c.isdigit() for c in password):
        return "Use both letters and numbers."
    return None


def temporary_password(length: int = 10) -> str:
    while True:
        pw = "".join(secrets.choice(_TEMP_ALPHABET) for _ in range(length))
        if not password_problem(pw):
            return pw


def create_access_token(
    *,
    user_id: UUID,
    school_id: UUID | None,
    roles: list[str],
    is_master: bool,
    must_change_password: bool,
    student_id: UUID | None = None,
) -> str:
    now = datetime.now(UTC)
    claims = {
        "type": "access",
        "sub": str(user_id),
        "sid": str(school_id) if school_id else None,
        "roles": roles,
        "mst": is_master,
        "pwd": must_change_password,
        "stu": str(student_id) if student_id else None,
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_minutes),
    }
    return jwt.encode(claims, settings.secret_key, algorithm=_ALGORITHM)


def decode_access_token(token: str) -> dict:
    """Raises jwt.PyJWTError if the token is invalid, expired or not an access token."""
    claims = jwt.decode(token, settings.secret_key, algorithms=[_ALGORITHM])
    if claims.get("type") != "access":
        raise jwt.InvalidTokenError("not an access token")
    return claims


def new_refresh_token() -> tuple[str, str]:
    """Returns (token for the cookie, hash for the database)."""
    token = secrets.token_urlsafe(48)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
