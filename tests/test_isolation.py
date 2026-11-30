"""Row-level security, tested directly in the database: even code that forgets
a filter can never read or write another school's rows."""

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from app.core.database import SessionLocal, check_rls_safety, school_session
from app.models import RefreshToken, School, SchoolMembership, User
from tests.conftest import add_member, login, make_school, make_user


@pytest.fixture
def two_schools():
    a, b = make_school("A1"), make_school("B1")
    add_member(make_user("teacher.a"), a, "teacher")
    add_member(make_user("teacher.b"), b, "teacher")
    return a, b


def test_app_role_cannot_bypass_rls():
    assert check_rls_safety() is None


def test_a_school_session_sees_only_its_own_rows(two_schools):
    a, b = two_schools
    with school_session(a.id) as db:
        assert [s.code for s in db.scalars(select(School))] == ["A1"]
        assert [u.username for u in db.scalars(select(User))] == ["teacher.a"]
        assert {m.school_id for m in db.scalars(select(SchoolMembership))} == {a.id}
        # Even asking for school B's row by id returns nothing.
        assert db.get(School, b.id) is None


def test_scope_survives_commits(two_schools):
    a, _ = two_schools
    with school_session(a.id) as db:
        db.scalars(select(School)).all()
        db.commit()  # a new transaction starts: the scope must be applied again
        assert [s.code for s in db.scalars(select(School))] == ["A1"]


def test_writing_into_another_school_is_refused(two_schools):
    a, b = two_schools
    teacher_a = make_user("intruder")
    with school_session(a.id) as db:
        db.add(SchoolMembership(user_id=teacher_a.id, school_id=b.id, role="teacher"))
        with pytest.raises(ProgrammingError, match="row-level security"):
            db.commit()


def test_an_unscoped_session_sees_nothing(two_schools):
    with SessionLocal() as db:
        assert db.scalars(select(School)).all() == []
        assert db.scalars(select(SchoolMembership)).all() == []
        assert db.execute(text("SELECT count(*) FROM users")).scalar() == 0


def test_login_sessions_are_invisible_to_school_code(client, two_schools):
    a, _ = two_schools
    login(client, "teacher.a")
    with school_session(a.id) as db:
        assert db.scalars(select(RefreshToken)).all() == []
