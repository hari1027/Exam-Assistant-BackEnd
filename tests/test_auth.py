from app.services import auth as auth_service
from tests.conftest import FETCH, add_member, auth, login, make_school, make_user


def test_master_admin_logs_in_without_a_school(client):
    make_user("owner", master=True)
    body = login(client, "owner")
    assert body["me"]["is_master_admin"] is True
    assert body["me"]["school_id"] is None
    assert "ea_refresh" in client.cookies


def test_wrong_password_and_unknown_user_get_the_same_message(client):
    make_user("asha")
    wrong = client.post("/api/auth/login", json={"username": "asha", "password": "nope12345"})
    unknown = client.post("/api/auth/login", json={"username": "nobody", "password": "nope12345"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["detail"] == unknown.json()["detail"]


def test_username_is_case_insensitive(client):
    school = make_school("S1")
    add_member(make_user("teacher1"), school, "teacher")
    login(client, "  Teacher1 ")


def test_account_locks_after_five_failures(client):
    school = make_school("S1")
    add_member(make_user("ravi"), school, "teacher")
    for _ in range(5):
        client.post("/api/auth/login", json={"username": "ravi", "password": "wrong123"})
    locked = client.post("/api/auth/login", json={"username": "ravi", "password": "Passw0rd!"})
    assert locked.status_code == 429
    assert "Try again" in locked.json()["detail"]


def test_user_without_an_active_school_cannot_log_in(client):
    school = make_school("S1", status="suspended")
    add_member(make_user("meena"), school, "school_admin")
    response = client.post("/api/auth/login", json={"username": "meena", "password": "Passw0rd!"})
    assert response.status_code == 403


def test_disabled_user_cannot_log_in(client):
    school = make_school("S1")
    add_member(make_user("old", active=False), school, "teacher")
    response = client.post("/api/auth/login", json={"username": "old", "password": "Passw0rd!"})
    assert response.status_code == 403


def test_refresh_rotates_and_needs_the_fetch_header(client):
    make_user("owner", master=True)
    login(client, "owner")
    assert client.post("/api/auth/refresh").status_code == 403  # no header
    first = client.cookies.get("ea_refresh")
    response = client.post("/api/auth/refresh", headers=FETCH)
    assert response.status_code == 200
    assert client.cookies.get("ea_refresh") != first


def test_reused_old_refresh_token_ends_every_session(client, monkeypatch):
    from datetime import timedelta

    monkeypatch.setattr(auth_service, "REUSE_GRACE", timedelta(seconds=-1))
    make_user("owner", master=True)
    login(client, "owner")
    stolen = client.cookies.get("ea_refresh")
    assert client.post("/api/auth/refresh", headers=FETCH).status_code == 200
    current = client.cookies.get("ea_refresh")

    client.cookies.clear()
    client.cookies.set("ea_refresh", stolen)
    assert client.post("/api/auth/refresh", headers=FETCH).status_code == 401  # theft detected
    client.cookies.clear()
    client.cookies.set("ea_refresh", current)
    assert client.post("/api/auth/refresh", headers=FETCH).status_code == 401  # all ended


def test_logout_ends_the_session(client):
    make_user("owner", master=True)
    login(client, "owner")
    raw = client.cookies.get("ea_refresh")
    assert client.post("/api/auth/logout", headers=FETCH).status_code == 204
    client.cookies.clear()
    client.cookies.set("ea_refresh", raw)
    assert client.post("/api/auth/refresh", headers=FETCH).status_code == 401


def test_temporary_password_must_be_changed_first(client):
    make_user("owner", master=True, must_change=True)
    token = login(client, "owner")["access_token"]
    blocked = client.get("/api/admin/overview", headers=auth(token))
    assert blocked.status_code == 403 and "Change your password" in blocked.json()["detail"]

    weak = client.post(
        "/api/auth/change-password",
        headers=auth(token),
        json={"current_password": "Passw0rd!", "new_password": "onlyletters"},
    )
    assert weak.status_code == 422 or weak.status_code == 400
    changed = client.post(
        "/api/auth/change-password",
        headers=auth(token),
        json={"current_password": "Passw0rd!", "new_password": "NewPass123"},
    )
    assert changed.status_code == 200
    new_token = changed.json()["access_token"]
    assert client.get("/api/admin/overview", headers=auth(new_token)).status_code == 200


def test_switch_school_only_to_linked_schools(client):
    a, b, c = make_school("A1"), make_school("B1"), make_school("C1")
    principal = make_user("principal")
    add_member(principal, a, "school_admin")
    add_member(principal, b, "school_admin")
    body = login(client, "principal")
    assert {s["school_id"] for s in body["me"]["schools"]} == {str(a.id), str(b.id)}
    token = body["access_token"]

    ok = client.post(
        "/api/auth/switch-school", headers={**auth(token), **FETCH}, json={"school_id": str(b.id)}
    )
    assert ok.status_code == 200 and ok.json()["me"]["school_id"] == str(b.id)
    denied = client.post(
        "/api/auth/switch-school", headers={**auth(token), **FETCH}, json={"school_id": str(c.id)}
    )
    assert denied.status_code == 403


def test_suspending_a_school_cuts_off_its_users_immediately(client):
    school = make_school("S1")
    add_member(make_user("teacher1"), school, "teacher")
    token = login(client, "teacher1")["access_token"]
    assert client.get("/api/auth/me", headers=auth(token)).status_code == 200

    from app.core.database import platform_session
    from app.models import School

    with platform_session() as db:
        db.get(School, school.id).status = "suspended"
        db.commit()
    assert client.get("/api/auth/me", headers=auth(token)).status_code == 401


def test_garbage_token_is_rejected(client):
    assert client.get("/api/auth/me", headers=auth("not-a-token")).status_code == 401
