"""Test setup. Tests need a real PostgreSQL (row-level security only exists there).

Set TEST_DATABASE_URL to the OWNER connection of a SEPARATE, throwaway database,
for example a second free Supabase project. The tests WIPE that database.
"""

import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def _from_env_file(key: str) -> str:
    env = Path(__file__).resolve().parent.parent / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    return ""


TEST_URL = os.environ.get("TEST_DATABASE_URL") or _from_env_file("TEST_DATABASE_URL")
if not TEST_URL:
    pytest.exit("Set TEST_DATABASE_URL (a separate throwaway PostgreSQL database) to run tests.", 2)

_main = {_from_env_file("MIGRATION_DATABASE_URL"), _from_env_file("DATABASE_URL")}
if TEST_URL in _main:
    pytest.exit("TEST_DATABASE_URL must NOT be your main database: the tests wipe it.", 2)

owner_url = make_url(TEST_URL)
# Supabase's pooler uses "role.projectref" usernames; keep the project part.
suffix = owner_url.username.split(".", 1)[1] if "." in owner_url.username else ""
APP_PASSWORD = "testapppassword123"
TEST_ROLE = "app_user_test"  # never the real app_user, which is shared by the whole server
app_url = owner_url.set(
    username=f"{TEST_ROLE}.{suffix}" if suffix else TEST_ROLE, password=APP_PASSWORD
)
os.environ["APP_DB_ROLE"] = TEST_ROLE

os.environ["MIGRATION_DATABASE_URL"] = owner_url.render_as_string(hide_password=False)
os.environ["DATABASE_URL"] = app_url.render_as_string(hide_password=False)
os.environ["SECRET_KEY"] = "test-secret-key-that-is-long-enough-for-hs256-0123456789"
os.environ["LOGIN_RATE_PER_IP"] = "1000"
# Phase 2: no network in tests. Word-hashing embeddings, Qdrant in memory,
# files in a temporary folder, and jobs run by the tests themselves.
os.environ["EMBEDDER"] = "hash"
os.environ["QDRANT_PATH"] = ":memory:"
os.environ["QDRANT_URL"] = ""
os.environ["WORKER_ENABLED"] = "false"
os.environ["GEMINI_API_KEY"] = ""
os.environ["GROQ_API_KEY"] = ""
import tempfile  # noqa: E402

os.environ["STORAGE_DIR"] = tempfile.mkdtemp(prefix="exam-test-storage-")

from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from alembic import command  # noqa: E402
from app.api.auth import login_limiter  # noqa: E402
from app.core.database import platform_session  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.main import app  # noqa: E402
from app.models import School, SchoolMembership, User  # noqa: E402

owner_engine = create_engine(os.environ["MIGRATION_DATABASE_URL"])
TABLES = [
    "chat_messages",
    "chat_threads",
    "chapters",
    "textbooks",
    "jobs",
    "audit_log",
    "refresh_tokens",
    "class_teacher_assignments",
    "teaching_assignments",
    "students",
    "subjects",
    "sections",
    "academic_years",
    "school_memberships",
    "users",
    "schools",
]


@pytest.fixture(scope="session", autouse=True)
def database():
    with owner_engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    command.upgrade(Config(str(Path(__file__).resolve().parent.parent / "alembic.ini")), "head")
    with owner_engine.begin() as conn:
        conn.execute(text(f"ALTER ROLE {TEST_ROLE} LOGIN PASSWORD '{APP_PASSWORD}'"))
    yield


@pytest.fixture(autouse=True)
def clean_tables():
    with owner_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(TABLES)} CASCADE"))
    login_limiter.reset()
    yield


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


# ------------------------------------------------------------------ builders


def make_school(code: str, name: str | None = None, status: str = "active") -> School:
    with platform_session() as db:
        school = School(name=name or f"School {code}", code=code, status=status)
        db.add(school)
        db.commit()
        return school


def make_user(
    username: str,
    password: str = "Passw0rd!",
    *,
    master: bool = False,
    must_change: bool = False,
    active: bool = True,
) -> User:
    with platform_session() as db:
        user = User(
            username=username,
            full_name=username.title(),
            password_hash=hash_password(password),
            is_master_admin=master,
            must_change_password=must_change,
            is_active=active,
        )
        db.add(user)
        db.commit()
        return user


def add_member(user: User, school: School, role: str) -> None:
    with platform_session() as db:
        db.add(SchoolMembership(user_id=user.id, school_id=school.id, role=role))
        db.commit()


def login(client: TestClient, username: str, password: str = "Passw0rd!") -> dict:
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


FETCH = {"X-Requested-With": "fetch"}
