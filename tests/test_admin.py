from tests.conftest import add_member, auth, login, make_school, make_user


def owner_token(client) -> str:
    make_user("owner", master=True)
    return login(client, "owner")["access_token"]


def test_only_the_master_admin_can_use_admin_endpoints(client):
    school = make_school("S1")
    add_member(make_user("principal"), school, "school_admin")
    token = login(client, "principal")["access_token"]
    for path in ["/api/admin/overview", "/api/admin/schools", "/api/admin/school-admins"]:
        assert client.get(path, headers=auth(token)).status_code == 403
    assert client.get("/api/admin/schools").status_code == 401


def test_create_and_update_schools(client):
    token = owner_token(client)
    created = client.post(
        "/api/admin/schools",
        headers=auth(token),
        json={"name": "Sri Vidya Matric School", "code": "svm01", "city": "Madurai"},
    )
    assert created.status_code == 201 and created.json()["code"] == "SVM01"
    duplicate = client.post(
        "/api/admin/schools", headers=auth(token), json={"name": "Another", "code": "SVM01"}
    )
    assert duplicate.status_code == 409

    school_id = created.json()["id"]
    updated = client.patch(
        f"/api/admin/schools/{school_id}", headers=auth(token), json={"city": "Chennai"}
    )
    assert updated.json()["city"] == "Chennai"
    assert client.get("/api/admin/schools", headers=auth(token)).json()["total"] == 1


def test_school_admin_lifecycle(client):
    token = owner_token(client)
    a = client.post(
        "/api/admin/schools", headers=auth(token), json={"name": "School A", "code": "A1"}
    ).json()
    b = client.post(
        "/api/admin/schools", headers=auth(token), json={"name": "School B", "code": "B1"}
    ).json()

    created = client.post(
        "/api/admin/school-admins",
        headers=auth(token),
        json={"username": "Principal.Rani", "full_name": "Rani K", "school_ids": [a["id"]]},
    )
    assert created.status_code == 201
    temp = created.json()["temporary_password"]
    assert created.json()["username"] == "principal.rani"

    first = login(client, "principal.rani", temp)
    assert first["me"]["must_change_password"] is True
    assert first["me"]["roles"] == ["school_admin"]

    linked = client.put(
        f"/api/admin/school-admins/{created.json()['user_id']}/schools",
        headers=auth(token),
        json={"school_ids": [a["id"], b["id"]]},
    )
    assert {s["code"] for s in linked.json()["schools"]} == {"A1", "B1"}

    reset = client.post(
        f"/api/admin/school-admins/{created.json()['user_id']}/reset-password", headers=auth(token)
    )
    assert reset.json()["temporary_password"] != temp
    old = client.post("/api/auth/login", json={"username": "principal.rani", "password": temp})
    assert old.status_code == 401


def test_overview_counts(client):
    token = owner_token(client)
    school = make_school("S1")
    add_member(make_user("t1"), school, "teacher")
    add_member(make_user("p1"), school, "school_admin")
    body = client.get("/api/admin/overview", headers=auth(token)).json()
    assert body["schools_active"] == 1 and body["teachers"] == 1 and body["school_admins"] == 1


def test_suspend_school_ends_sessions(client):
    token = owner_token(client)
    school = make_school("S1")
    add_member(make_user("t1"), school, "teacher")
    teacher_client_token = login(client.__class__(client.app), "t1")["access_token"]
    assert (
        client.post(f"/api/admin/schools/{school.id}/suspend", headers=auth(token)).json()["status"]
        == "suspended"
    )
    assert client.get("/api/auth/me", headers=auth(teacher_client_token)).status_code == 401
