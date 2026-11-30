"""Phase 1B: school setup, teachers, assignments, students and parent logins."""

import pytest

from app.services import accounts
from tests.conftest import FETCH, add_member, auth, login, make_school, make_user

YEAR = {"name": "2026-27", "start_date": "2026-06-01", "end_date": "2027-04-30"}


class SchoolWorld:
    """A school set up through the API: year, 7-A and 7-B, subjects, two teachers."""

    def __init__(self, client, code: str):
        self.client = client
        self.school = make_school(code)
        add_member(make_user(f"principal.{code.lower()}"), self.school, "school_admin")
        self.admin = auth(login(client, f"principal.{code.lower()}")["access_token"])
        self.year = self.post("/api/school/years", YEAR)
        self.sections = {
            s["label"]: s
            for s in self.post(
                "/api/school/sections",
                {"academic_year_id": self.year["id"], "standard": 7, "names": ["A", "B"]},
            )
        }
        self.subjects = {
            (s["standard"], s["name"]): s for s in self.post("/api/school/subjects/defaults", {})
        }
        self.teachers = {}
        for name in ("kavitha", "murugan"):
            username = f"{name}.{code.lower()}"
            created = self.post(
                "/api/school/teachers", {"username": username, "full_name": name.title()}
            )
            self.teachers[name] = created["user_id"]
            self.set_password(username, created["temporary_password"])

    def post(self, path, body, headers=None):
        response = self.client.post(path, json=body, headers=headers or self.admin)
        assert response.status_code in (200, 201), response.text
        return response.json()

    def set_password(self, username, temp):
        token = login(self.client, username, temp)["access_token"]
        r = self.client.post(
            "/api/auth/change-password",
            headers=auth(token),
            json={"current_password": temp, "new_password": "Teacher123"},
        )
        assert r.status_code == 200

    def teacher(self, name) -> dict:
        code = self.school.code.lower()
        return auth(login(self.client, f"{name}.{code}", "Teacher123")["access_token"])

    def section(self, label) -> str:
        return self.sections[label]["id"]

    def subject(self, std, name) -> str:
        return self.subjects[(std, name)]["id"]

    def assign(self, label, subject, teacher):
        r = self.client.put(
            "/api/school/assignments",
            headers=self.admin,
            json={
                "items": [
                    {
                        "section_id": self.section(label),
                        "subject_id": self.subject(7, subject),
                        "teacher_id": self.teachers[teacher],
                    }
                ]
            },
        )
        assert r.status_code == 200, r.text

    def class_teacher(self, label, teacher):
        r = self.client.put(
            "/api/school/class-teachers",
            headers=self.admin,
            json={
                "items": [{"section_id": self.section(label), "teacher_id": self.teachers[teacher]}]
            },
        )
        assert r.status_code == 204, r.text


@pytest.fixture
def world(client):
    return SchoolWorld(client, "SVM01")


def test_first_year_becomes_current_and_defaults_cover_standards_6_to_12(world):
    assert world.year["is_current"] is True
    assert {std for std, _ in world.subjects} == set(range(6, 13))
    assert (7, "Social Science") in world.subjects and (10, "Science") in world.subjects
    assert (12, "Physics") in world.subjects and (11, "Accountancy") in world.subjects
    assert not any(std < 6 for std, _ in world.subjects)


def test_standards_below_6_and_above_12_are_refused(world, client):
    def add(std):
        return client.post(
            "/api/school/sections",
            headers=world.admin,
            json={"academic_year_id": world.year["id"], "standard": std, "names": ["A"]},
        )

    for std in (5, 13):
        assert add(std).status_code == 422, std
    made = add(12)
    assert made.status_code in (200, 201), made.text
    assert made.json()[0]["label"] == "12-A"


def test_year_start_assignments_and_my_work(world, client):
    world.assign("7-A", "Science", "kavitha")
    world.assign("7-B", "Science", "kavitha")
    world.assign("7-A", "English", "murugan")
    world.class_teacher("7-A", "murugan")

    grid = client.get("/api/school/assignments", headers=world.admin).json()
    assert len(grid["assignments"]) == 3
    work = client.get("/api/school/my-work", headers=world.teacher("murugan")).json()
    assert work["class_teacher_of"]["label"] == "7-A"
    assert [(t["section_label"], t["subject_name"]) for t in work["teaching"]] == [
        ("7-A", "English")
    ]

    teachers = {
        t["full_name"]: t
        for t in client.get("/api/school/teachers", headers=world.admin).json()["items"]
    }
    assert teachers["Kavitha"]["subjects_taught"] == 2
    assert teachers["Murugan"]["class_teacher_of"] == "7-A"


def test_assignment_rules(world, client):
    wrong_standard = client.put(
        "/api/school/assignments",
        headers=world.admin,
        json={
            "items": [
                {
                    "section_id": world.section("7-A"),
                    "subject_id": world.subject(6, "Science"),
                    "teacher_id": world.teachers["kavitha"],
                }
            ]
        },
    )
    assert wrong_standard.status_code == 422 and "can't be taught" in wrong_standard.text

    world.class_teacher("7-A", "kavitha")
    second_class = client.put(
        "/api/school/class-teachers",
        headers=world.admin,
        json={
            "items": [{"section_id": world.section("7-B"), "teacher_id": world.teachers["kavitha"]}]
        },
    )
    assert second_class.status_code == 422 and "only one class" in second_class.text


def test_teachers_cannot_use_admin_setup(world, client):
    teacher = world.teacher("kavitha")
    assert client.get("/api/school/teachers", headers=teacher).status_code == 403
    assert client.get("/api/school/assignments", headers=teacher).status_code == 403
    assert client.post("/api/school/years", json=YEAR, headers=teacher).status_code == 403
    assert client.get("/api/school/sections", headers=teacher).status_code == 200  # read is fine


def test_deactivated_teacher_loses_access_immediately(world, client):
    teacher = world.teacher("kavitha")
    assert client.get("/api/school/my-work", headers=teacher).status_code == 200
    client.patch(
        f"/api/school/teachers/{world.teachers['kavitha']}",
        headers=world.admin,
        json={"is_active": False},
    )
    assert client.get("/api/school/my-work", headers=teacher).status_code == 401


def test_class_teacher_manages_only_their_own_class(world, client):
    world.class_teacher("7-A", "murugan")
    world.assign("7-B", "Science", "kavitha")
    ct, subject_teacher = world.teacher("murugan"), world.teacher("kavitha")
    student = {"roll_number": "1", "full_name": "Arun Kumar"}

    assert (
        client.post(
            f"/api/school/sections/{world.section('7-A')}/students", json=student, headers=ct
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/school/sections/{world.section('7-B')}/students", json=student, headers=ct
        ).status_code
        == 403
    )
    # A subject teacher can see the class list but not change it, and sees no logins.
    assert (
        client.post(
            f"/api/school/sections/{world.section('7-B')}/students",
            json=student,
            headers=subject_teacher,
        ).status_code
        == 403
    )
    world.post(f"/api/school/sections/{world.section('7-B')}/students", student)
    seen = client.get(
        f"/api/school/sections/{world.section('7-B')}/students", headers=subject_teacher
    ).json()["items"]
    assert seen[0]["full_name"] == "Arun Kumar" and seen[0]["parent_username"] is None
    assert (
        client.get(
            f"/api/school/sections/{world.section('7-A')}/students", headers=subject_teacher
        ).status_code
        == 403
    )  # doesn't teach 7-A


def test_duplicate_roll_numbers_and_natural_order(world, client):
    url = f"/api/school/sections/{world.section('7-A')}/students"
    for roll in ["10", "2", "1"]:
        world.post(url, {"roll_number": roll, "full_name": f"Student {roll}"})
    duplicate = client.post(
        url, json={"roll_number": "2", "full_name": "Someone"}, headers=world.admin
    )
    assert duplicate.status_code == 409
    rolls = [s["roll_number"] for s in client.get(url, headers=world.admin).json()["items"]]
    assert rolls == ["1", "2", "10"]


def test_csv_import_adds_good_rows_and_lists_bad_ones(world, client):
    world.post(
        f"/api/school/sections/{world.section('7-A')}/students",
        {"roll_number": "3", "full_name": "Already Here"},
    )
    csv_text = (
        "\ufeffroll_number,full_name\n1,Anitha R\n2,Bala S\n3,Duplicate\n,No Roll\n\n4,Deepa M\n"
    )
    r = client.post(
        f"/api/school/sections/{world.section('7-A')}/students/import",
        headers=world.admin,
        files={"file": ("class.csv", csv_text, "text/csv")},
    )
    assert r.status_code == 200
    assert r.json()["created"] == 3
    assert len(r.json()["errors"]) == 2  # the duplicate roll 3 and the missing roll
    bad_headers = client.post(
        f"/api/school/sections/{world.section('7-A')}/students/import",
        headers=world.admin,
        files={"file": ("x.csv", "a,b\n1,2", "text/csv")},
    )
    assert bad_headers.status_code == 422


def test_parent_login_slips_and_parent_access(world, client, monkeypatch):
    url = f"/api/school/sections/{world.section('7-A')}/students"
    student = world.post(url, {"roll_number": "5", "full_name": "Priya V"})

    issued = []
    original = accounts.reset_password
    monkeypatch.setattr(
        accounts, "reset_password", lambda uid: issued.append(original(uid)) or issued[-1]
    )
    slips = client.post(
        f"/api/school/sections/{world.section('7-A')}/parent-slips", headers=world.admin, json={}
    )
    assert slips.status_code == 200 and slips.headers["content-type"] == "application/pdf"
    assert slips.content.startswith(b"%PDF")

    parent = login(client, student["parent_username"], issued[-1])
    assert parent["me"]["roles"] == ["parent"] and parent["me"]["must_change_password"]
    changed = client.post(
        "/api/auth/change-password",
        headers=auth(parent["access_token"]),
        json={"current_password": issued[-1], "new_password": "Parent123"},
    )
    assert changed.status_code == 200

    # The parent now chose their own password: slips skip them unless asked.
    again = client.post(
        f"/api/school/sections/{world.section('7-A')}/parent-slips", headers=world.admin, json={}
    )
    assert again.status_code == 409
    forced = client.post(
        f"/api/school/sections/{world.section('7-A')}/parent-slips",
        headers=world.admin,
        json={"include_active_parents": True},
    )
    assert forced.status_code == 200
    # Parents cannot use any school setup endpoint.
    parent_token = auth(login(client, student["parent_username"], issued[-1])["access_token"])
    assert client.get(url, headers=parent_token).status_code == 403


def test_another_school_cannot_touch_this_school(world, client):
    other = SchoolWorld(client, "ABC02")
    student = world.post(
        f"/api/school/sections/{world.section('7-A')}/students",
        {"roll_number": "1", "full_name": "Arun"},
    )
    a_section = world.section("7-A")

    # School B's admin, using school A's ids:
    assert (
        client.get(f"/api/school/sections/{a_section}/students", headers=other.admin).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/school/students/{student['id']}",
            json={"full_name": "Hacked"},
            headers=other.admin,
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/school/teachers/{world.teachers['kavitha']}",
            json={"is_active": False},
            headers=other.admin,
        ).status_code
        == 404
    )
    hijack = client.put(
        "/api/school/assignments",
        headers=other.admin,
        json={
            "items": [
                {
                    "section_id": other.section("7-A"),
                    "subject_id": other.subject(7, "Science"),
                    "teacher_id": world.teachers["kavitha"],
                }
            ]
        },
    )
    assert hijack.status_code == 422  # school A's teacher is unknown in school B
    assert (
        client.post(
            f"/api/school/sections/{a_section}/parent-slips", json={}, headers=other.admin
        ).status_code
        == 404
    )
    # And school B's lists show nothing of school A.
    labels = {s["label"] for s in client.get("/api/school/sections", headers=other.admin).json()}
    assert labels == {"7-A", "7-B"}
    names = {
        t["full_name"]
        for t in client.get("/api/school/teachers", headers=other.admin).json()["items"]
    }
    assert names == {"Kavitha", "Murugan"} and len(names) == 2


def test_retiring_a_subject_clears_its_teachers(world, client):
    world.assign("7-A", "Science", "kavitha")
    client.patch(
        f"/api/school/subjects/{world.subject(7, 'Science')}",
        headers=world.admin,
        json={"is_active": False},
    )
    grid = client.get("/api/school/assignments", headers=world.admin).json()
    assert grid["assignments"] == []


def test_audit_log_records_setup_changes(world, client):
    world.assign("7-A", "Science", "kavitha")
    actions = {
        e["action"] for e in client.get("/api/school/audit", headers=world.admin).json()["items"]
    }
    assert {"year.create", "section.create", "teacher.create", "assignments.save"} <= actions


def test_switching_school_never_shows_the_other_schools_data(client):
    a, b = make_school("A1"), make_school("B1")
    principal = make_user("principal")
    add_member(principal, a, "school_admin")
    add_member(principal, b, "school_admin")
    token = login(client, "principal")["access_token"]
    client.post("/api/school/years", json=YEAR, headers=auth(token))  # created in school A
    switched = client.post(
        "/api/auth/switch-school", headers={**auth(token), **FETCH}, json={"school_id": str(b.id)}
    ).json()["access_token"]
    assert client.get("/api/school/years", headers=auth(switched)).json()["items"] == []
