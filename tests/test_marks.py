"""Phase 4: subject teachers enter marks by hand or from Excel; the principal views them."""

import io

import pytest
from openpyxl import Workbook, load_workbook

from tests.test_school import SchoolWorld


@pytest.fixture
def world(client):
    w = SchoolWorld(client, "SVM01")
    for label, rolls in (("7-A", ["1", "2", "3", "10"]), ("7-B", ["1", "2"])):
        for roll in rolls:
            w.post(
                f"/api/school/sections/{w.section(label)}/students",
                {"roll_number": roll, "full_name": f"Student {label} {roll}"},
            )
    w.assign("7-A", "Science", "kavitha")  # kavitha teaches Science in 7-A only
    w.assign("7-B", "Science", "murugan")  # murugan teaches Science in 7-B
    w.exam = w.post(
        "/api/school/exams",
        {
            "exam_type": "quarterly",
            "standard": 7,
            "subject_id": w.subject(7, "Science"),
            "max_marks": 60,
        },
    )
    return w


def sheet(client, world, who, label):
    return client.get(
        f"/api/school/exams/{world.exam['id']}/marks",
        params={"section_id": world.section(label)},
        headers=who,
    )


def save(client, world, who, label, entries):
    return client.put(
        f"/api/school/exams/{world.exam['id']}/marks",
        headers=who,
        json={"section_id": world.section(label), "entries": entries},
    )


def students(client, world, label):
    rows = sheet(client, world, world.admin, label).json()["rows"]
    return {r["roll_number"]: r["student_id"] for r in rows}


# ------------------------------------------------------------------ who can do what
def test_each_teacher_marks_only_their_own_classes(client, world):
    kavitha = world.teacher("kavitha")
    exams = client.get("/api/school/marks/exams", headers=kavitha).json()
    assert len(exams) == 1 and exams[0]["max_marks"] == 60
    assert [(s["label"], s["can_edit"]) for s in exams[0]["sections"]] == [("7-A", True)]
    assert sheet(client, world, kavitha, "7-B").status_code == 403  # murugan's class
    assert (
        save(
            client,
            world,
            kavitha,
            "7-B",
            [{"student_id": students(client, world, "7-B")["1"], "marks": 40}],
        ).status_code
        == 403
    )


def test_the_principal_sees_every_class_but_cannot_change_marks(client, world):
    exams = client.get("/api/school/marks/exams", headers=world.admin).json()
    assert [(s["label"], s["can_edit"]) for s in exams[0]["sections"]] == [
        ("7-A", False),
        ("7-B", False),
    ]
    got = sheet(client, world, world.admin, "7-A").json()
    assert got["can_edit"] is False and [r["roll_number"] for r in got["rows"]] == [
        "1",
        "2",
        "3",
        "10",
    ]
    assert (
        save(
            client,
            world,
            world.admin,
            "7-A",
            [{"student_id": students(client, world, "7-A")["1"], "marks": 40}],
        ).status_code
        == 403
    )


def test_another_school_sees_nothing(client, world):
    other = SchoolWorld(client, "OTH01")
    assert client.get("/api/school/marks/exams", headers=other.admin).json() == []
    assert sheet(client, world, other.admin, "7-A").status_code in (403, 404)


# ------------------------------------------------------------------ entering marks
def test_save_some_students_absent_and_half_marks(client, world):
    kavitha, ids = world.teacher("kavitha"), students(client, world, "7-A")
    got = save(
        client,
        world,
        kavitha,
        "7-A",
        [
            {"student_id": ids["1"], "marks": 52},
            {"student_id": ids["2"], "marks": 42.5},
            {"student_id": ids["3"], "absent": True},
        ],
    )  # roll 10 not entered yet
    assert got.status_code == 200, got.text
    rows = {r["roll_number"]: r for r in got.json()["rows"]}
    assert rows["1"]["marks"] == 52 and rows["2"]["marks"] == 42.5
    assert rows["3"]["absent"] is True and rows["3"]["marks"] is None
    assert rows["10"]["marks"] is None and rows["10"]["absent"] is False
    assert rows["1"]["entered_by_name"] == "Kavitha"
    progress = client.get("/api/school/marks/exams", headers=kavitha).json()[0]["sections"][0]
    assert (progress["entered"], progress["students"]) == (3, 4)


def test_marks_can_be_changed_and_cleared(client, world):
    kavitha, ids = world.teacher("kavitha"), students(client, world, "7-A")
    save(
        client,
        world,
        kavitha,
        "7-A",
        [{"student_id": ids["1"], "marks": 30}, {"student_id": ids["2"], "marks": 20}],
    )
    save(client, world, kavitha, "7-A", [{"student_id": ids["1"], "marks": 35}])  # corrected
    rows = {r["roll_number"]: r for r in sheet(client, world, kavitha, "7-A").json()["rows"]}
    assert rows["1"]["marks"] == 35
    # clearing one student: send no mark, or use delete
    save(client, world, kavitha, "7-A", [{"student_id": ids["2"], "marks": None}])
    rows = {r["roll_number"]: r for r in sheet(client, world, kavitha, "7-A").json()["rows"]}
    assert rows["2"]["marks"] is None
    cleared = client.delete(
        f"/api/school/exams/{world.exam['id']}/marks",
        headers=kavitha,
        params={"section_id": world.section("7-A")},
    )  # whole class
    assert all(r["marks"] is None for r in cleared.json()["rows"])


@pytest.mark.parametrize(
    "entry, message",
    [
        ({"marks": 61}, "more than the maximum (60)"),
        ({"marks": 42.3}, "whole or half marks"),
        ({"marks": 40, "absent": True}, "either a mark or Absent"),
    ],
)
def test_wrong_marks_are_refused_and_nothing_is_saved(client, world, entry, message):
    kavitha, ids = world.teacher("kavitha"), students(client, world, "7-A")
    got = save(
        client,
        world,
        kavitha,
        "7-A",
        [{"student_id": ids["1"], "marks": 50}, {"student_id": ids["2"], **entry}],
    )
    assert got.status_code == 422 and message in got.text
    rows = {r["roll_number"]: r for r in sheet(client, world, kavitha, "7-A").json()["rows"]}
    assert rows["1"]["marks"] is None  # the good entry wasn't saved either


def test_an_exam_needs_a_maximum(client, world):
    exam = world.post(
        "/api/school/exams",
        {"exam_type": "annual", "standard": 7, "subject_id": world.subject(7, "Science")},
    )
    got = client.get(
        f"/api/school/exams/{exam['id']}/marks",
        headers=world.teacher("kavitha"),
        params={"section_id": world.section("7-A")},
    )
    assert got.status_code == 409 and "maximum marks" in got.text


# ------------------------------------------------------------------ Excel
def download(client, world, who, label):
    got = client.get(
        f"/api/school/exams/{world.exam['id']}/marks/excel",
        headers=who,
        params={"section_id": world.section(label)},
    )
    assert got.status_code == 200, got.text
    return load_workbook(io.BytesIO(got.content))


def upload(client, world, who, label, data, name="marks.xlsx"):
    return client.post(
        f"/api/school/exams/{world.exam['id']}/marks/excel",
        headers=who,
        params={"section_id": world.section(label)},
        files={"file": (name, data, "application/octet-stream")},
    )


def test_excel_download_fill_and_upload(client, world):
    kavitha, ids = world.teacher("kavitha"), students(client, world, "7-A")
    save(client, world, kavitha, "7-A", [{"student_id": ids["3"], "marks": 25}])
    book = download(client, world, kavitha, "7-A")
    ws = book["Marks"]
    assert [c.value for c in ws[1]] == ["Roll number", "Student name", "Marks (out of 60)"]
    assert [ws.cell(r, 1).value for r in range(2, 6)] == ["1", "2", "3", "10"]
    assert ws.cell(4, 3).value == "25"  # the saved mark is in the sheet
    ws.cell(2, 3).value = 48  # roll 1
    ws.cell(3, 3).value = "AB"  # roll 2 absent
    ws.cell(4, 3).value = None  # roll 3: left empty -> unchanged (25)
    ws.cell(5, 3).value = 70  # roll 10: too high
    ws.append(["99", "Not in class", 40])
    data = io.BytesIO()
    book.save(data)
    result = upload(client, world, kavitha, "7-A", data.getvalue()).json()
    assert result["saved"] == 2
    assert "Row 5: 70 is more than the maximum (60)." in result["errors"]
    assert any("roll number 99 is not in 7-A" in e for e in result["errors"])
    rows = {r["roll_number"]: r for r in sheet(client, world, kavitha, "7-A").json()["rows"]}
    assert rows["1"]["marks"] == 48 and rows["2"]["absent"] is True
    assert rows["3"]["marks"] == 25 and rows["10"]["marks"] is None


def test_a_csv_works_too_and_old_xls_files_are_explained(client, world):
    kavitha = world.teacher("kavitha")
    csv_data = b"Roll number,Student name,Marks\n1,A,33\n2,B,absent\n"
    assert upload(client, world, kavitha, "7-A", csv_data, "marks.csv").json()["saved"] == 2
    got = upload(client, world, kavitha, "7-A", b"\xd0\xcf\x11\xe0old", "marks.xls")
    assert got.status_code == 422 and ".xlsx" in got.text


def test_only_the_subject_teacher_can_upload(client, world):
    book = Workbook()
    book.active.append(["Roll number", "Marks"])
    data = io.BytesIO()
    book.save(data)
    assert upload(client, world, world.admin, "7-A", data.getvalue()).status_code == 403
    assert (
        upload(client, world, world.teacher("kavitha"), "7-B", data.getvalue()).status_code == 403
    )


def test_marks_activity_is_in_the_activity_log(client, world):
    kavitha, ids = world.teacher("kavitha"), students(client, world, "7-A")
    save(
        client,
        world,
        kavitha,
        "7-A",
        [{"student_id": ids["1"], "marks": 40}, {"student_id": ids["2"], "absent": True}],
    )
    log = client.get("/api/school/audit", params={"category": "marks"}, headers=world.admin).json()
    text = str(log)
    assert "Saved marks for 2 students in 7-A" in text and "(1 absent)" in text


# ------------------------------------------------------------------ class teachers view their class
def test_a_class_teacher_views_their_class_marks_in_every_subject(client, world):
    world.class_teacher("7-A", "murugan")  # murugan: class teacher of 7-A, Science teacher of 7-B
    murugan, ids = world.teacher("murugan"), students(client, world, "7-A")
    save(client, world, world.teacher("kavitha"), "7-A", [{"student_id": ids["1"], "marks": 44}])

    science = client.get("/api/school/marks/exams", headers=murugan).json()[0]
    assert [(s["label"], s["can_edit"]) for s in science["sections"]] == [
        ("7-A", False),
        ("7-B", True),
    ]
    seen = sheet(client, world, murugan, "7-A").json()
    assert seen["can_edit"] is False
    assert {r["roll_number"]: r["marks"] for r in seen["rows"]}["1"] == 44

    # view only: no saving, clearing or uploading in his class
    assert (
        save(client, world, murugan, "7-A", [{"student_id": ids["1"], "marks": 10}]).status_code
        == 403
    )
    assert (
        client.delete(
            f"/api/school/exams/{world.exam['id']}/marks",
            headers=murugan,
            params={"section_id": world.section("7-A")},
        ).status_code
        == 403
    )
    assert (
        upload(client, world, murugan, "7-A", b"Roll number,Marks\n1,5\n", "m.csv").status_code
        == 403
    )
    assert download(client, world, murugan, "7-A")["Marks"].cell(2, 3).value == "44"


def test_a_class_teacher_sees_subjects_they_do_not_teach_only_for_their_class(client, world):
    world.class_teacher("7-A", "murugan")
    english = world.post(
        "/api/school/exams",
        {
            "exam_type": "quarterly",
            "standard": 7,
            "subject_id": world.subject(7, "English"),
            "max_marks": 50,
        },
    )
    exams = {
        e["exam_id"]: e
        for e in client.get("/api/school/marks/exams", headers=world.teacher("murugan")).json()
    }
    assert [(s["label"], s["can_edit"]) for s in exams[english["id"]]["sections"]] == [
        ("7-A", False)
    ]
    other_class = client.get(
        f"/api/school/exams/{english['id']}/marks",
        headers=world.teacher("murugan"),
        params={"section_id": world.section("7-B")},
    )
    assert other_class.status_code == 403
