"""Server-side search, filters and pagination, and the readable activity log."""

from tests.conftest import auth, login, make_user
from tests.test_school import SchoolWorld


def test_pagination_search_and_page_clamping(client):
    make_user("owner", master=True)
    token = auth(login(client, "owner")["access_token"])
    for i in range(23):
        client.post(
            "/api/admin/schools",
            headers=token,
            json={
                "name": f"School {i:02d}",
                "code": f"S{i:02d}",
                "city": "Madurai" if i % 2 else "Chennai",
            },
        )

    first = client.get("/api/admin/schools", headers=token).json()
    assert (first["total"], first["pages"], len(first["items"])) == (23, 3, 10)
    last = client.get("/api/admin/schools?page=3", headers=token).json()
    assert len(last["items"]) == 3
    past_end = client.get("/api/admin/schools?page=99", headers=token).json()
    assert past_end["page"] == 3  # clamped to the last page

    madurai = client.get("/api/admin/schools?q=madurai", headers=token).json()
    assert madurai["total"] == 11
    by_code = client.get("/api/admin/schools?q=S07", headers=token).json()
    assert [s["code"] for s in by_code["items"]] == ["S07"]
    wildcard = client.get("/api/admin/schools?q=%25", headers=token).json()
    assert wildcard["total"] == 0  # a typed % is matched literally, not as "everything"

    school = by_code["items"][0]
    client.post(f"/api/admin/schools/{school['id']}/suspend", headers=token)
    suspended = client.get("/api/admin/schools?status=suspended", headers=token).json()
    assert [s["code"] for s in suspended["items"]] == ["S07"]
    assert client.get("/api/admin/schools?page_size=500", headers=token).status_code == 422
    assert len(client.get("/api/admin/schools/options", headers=token).json()) == 23


def test_school_tables_filter_on_the_server(client):
    world = SchoolWorld(client, "SVM01")
    world.class_teacher("7-A", "kavitha")
    url = f"/api/school/sections/{world.section('7-A')}/students"
    for roll, name in [("1", "Anitha"), ("2", "Bala"), ("3", "Chitra")]:
        world.post(url, {"roll_number": roll, "full_name": name})
    left = client.get(url + "?q=bala", headers=world.admin).json()["items"][0]
    client.patch(f"/api/school/students/{left['id']}", headers=world.admin, json={"status": "left"})

    active = client.get(url, headers=world.admin).json()
    assert active["total"] == 2
    assert client.get(url + "?status=left", headers=world.admin).json()["total"] == 1
    assert client.get(url + "?status=all&q=3", headers=world.admin).json()["total"] == 1
    assert client.get(url + "?parent=logged_in", headers=world.admin).json()["total"] == 0

    teachers = client.get("/api/school/teachers?class_teacher=yes", headers=world.admin).json()
    assert [t["full_name"] for t in teachers["items"]] == ["Kavitha"]
    assert client.get("/api/school/teachers?q=muru", headers=world.admin).json()["total"] == 1
    assert len(client.get("/api/school/teachers/options", headers=world.admin).json()) == 2

    ct = client.get("/api/school/class-teachers?assigned=no", headers=world.admin).json()
    assert [s["label"] for s in ct["items"]] == ["7-B"]
    assert client.get("/api/school/class-teachers?q=7-a", headers=world.admin).json()["total"] == 1
    assert len(client.get("/api/school/years/options", headers=world.admin).json()) == 1


def test_activity_log_reads_like_sentences(client):
    world = SchoolWorld(client, "SVM01")
    url = f"/api/school/sections/{world.section('7-A')}/students"
    student = world.post(url, {"roll_number": "12", "full_name": "Arun Kumar"})
    client.patch(
        f"/api/school/students/{student['id']}", headers=world.admin, json={"full_name": "Arun K"}
    )
    world.class_teacher("7-A", "murugan")

    log = client.get("/api/school/audit?category=student", headers=world.admin).json()
    summaries = [e["summary"] for e in log["items"]]
    assert "Added student Arun Kumar (roll 12) to 7-A" in summaries
    change = next(e for e in log["items"] if e["action"] == "student.update")["changes"]
    assert change == [{"field": "Name", "before": "Arun Kumar", "after": "Arun K"}]

    ct = client.get("/api/school/audit?category=class", headers=world.admin).json()["items"]
    saved = next(e for e in ct if e["action"] == "class_teachers.save")
    assert {"field": "Class 7-A", "before": None, "after": "Murugan"} in saved["changes"]

    found = client.get("/api/school/audit?q=Arun", headers=world.admin).json()
    assert found["total"] >= 2
    assert found["items"][0]["actor_username"] == "principal.svm01"
