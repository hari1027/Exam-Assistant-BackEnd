"""Phase 5: results, dashboards, mark lists, report cards and the parent view."""

import io

import pymupdf as fitz
import pytest
from openpyxl import load_workbook

from app.analytics.results import StudentResult, SubjectResult, rank_by_class
from app.services import accounts
from tests.conftest import auth, login
from tests.test_marks import save, students
from tests.test_marks import world as marks_world  # noqa: F401  (the fixture)

MARKS = {  # roll: (Science out of 60, English out of 50); "AB" = absent
    "1": (54, 45),
    "2": (30, 25),
    "3": ("AB", 40),
    "10": (18, 30),
}


@pytest.fixture
def school(client, marks_world):  # noqa: F811
    w = marks_world
    w.assign("7-A", "English", "murugan")
    w.class_teacher("7-A", "murugan")
    w.english = w.post(
        "/api/school/exams",
        {
            "exam_type": "quarterly",
            "standard": 7,
            "subject_id": w.subject(7, "English"),
            "max_marks": 50,
        },
    )
    ids = students(client, w, "7-A")

    def entry(roll, value):
        return (
            {"student_id": ids[roll], "absent": True}
            if value == "AB"
            else {"student_id": ids[roll], "marks": value}
        )

    save(client, w, w.teacher("kavitha"), "7-A", [entry(r, v[0]) for r, v in MARKS.items()])
    english = client.put(
        f"/api/school/exams/{w.english['id']}/marks",
        headers=w.teacher("murugan"),
        json={
            "section_id": w.section("7-A"),
            "entries": [entry(r, v[1]) for r, v in MARKS.items()],
        },
    )
    assert english.status_code == 200, english.text
    return w


def get(client, who, path, **params):
    got = client.get(f"/api/school/analytics{path}", headers=who, params=params)
    assert got.status_code == 200, got.text
    return got.json()


# ------------------------------------------------------------------ the calculations
def test_ranks_share_places_on_ties():
    def st(roll, marks):
        s = StudentResult(
            student_id=roll, roll_number=roll, full_name=roll, section_id="7-A", section_label="7-A"
        )
        s.subjects = [
            SubjectResult(subject_id="s", subject="S", exam_id="e", max_marks=100, marks=marks)
        ]
        return s

    group = [st("a", 90), st("b", 80), st("c", 80), st("d", 70)]
    rank_by_class(group)
    assert [s.rank for s in group] == [1, 2, 2, 4]


def test_class_mark_list_totals_ranks_and_results(client, school):
    got = get(
        client, school.teacher("murugan"), f"/class/{school.section('7-A')}", exam_type="quarterly"
    )
    rows = {r["roll_number"]: r for r in got["rows"]}
    assert (rows["1"]["total"], rows["1"]["total_max"], rows["1"]["percent"]) == (99, 110, 90.0)
    assert [rows[r]["rank"] for r in ("1", "2", "10", "3")] == [1, 2, 3, 4]
    assert [rows[r]["result"] for r in ("1", "2", "10", "3")] == ["Pass", "Pass", "Fail", "Fail"]
    science = next(s for s in got["subjects"] if s["subject"] == "Science")
    assert (science["appeared"], science["absent"], science["passed"]) == (3, 1, 2)
    assert science["pass_percent"] == 66.7 and science["average_percent"] == 56.7
    reasons = {r["roll_number"]: r["reason"] for r in got["support"]}
    assert set(reasons) == {"3", "10"} and "Science" in reasons["3"]


# ------------------------------------------------------------------ the principal
def test_school_dashboard(client, school):
    got = get(client, school.admin, "/school", exam_type="quarterly")
    assert got["cards"]["students"] == 6  # 4 in 7-A, 2 in 7-B
    assert got["cards"]["absent"] == 1
    classes = {c["class"]: c for c in got["by_class"]}
    assert classes["7-A"]["entered"] == 8 and classes["7-B"]["entered"] == 0
    pending = {(p["class"], p["subject"]): p["teacher"] for p in got["pending"]}
    assert pending[("7-B", "Science")] == "Murugan"
    assert pending[("7-B", "English")] == "Not assigned"
    assert got["top"][0]["roll_number"] == "1" and got["top"][0]["percent"] == 90.0
    assert sum(b["count"] for b in got["bands"]) == 7  # every mark entered (not the absentee)


def test_only_the_principal_sees_the_school_dashboard(client, school):
    got = client.get(
        "/api/school/analytics/school",
        params={"exam_type": "quarterly"},
        headers=school.teacher("kavitha"),
    )
    assert got.status_code == 403


def test_trend_across_exams(client, school):
    half = school.post(
        "/api/school/exams",
        {
            "exam_type": "half_yearly",
            "standard": 7,
            "subject_id": school.subject(7, "Science"),
            "max_marks": 100,
        },
    )
    ids = students(client, school, "7-A")
    client.put(
        f"/api/school/exams/{half['id']}/marks",
        headers=school.teacher("kavitha"),
        json={
            "section_id": school.section("7-A"),
            "entries": [{"student_id": i, "marks": 80} for i in ids.values()],
        },
    )
    got = get(
        client,
        school.admin,
        "/trend",
        standard=7,
        section_id=school.section("7-A"),
        subject_id=school.subject(7, "Science"),
    )
    assert [p["exam_type"] for p in got["points"]] == ["quarterly", "half_yearly"]
    assert got["points"][1]["pass_percent"] == 100.0
    # a teacher sees the trend for their own subject and class only
    assert (
        client.get(
            "/api/school/analytics/trend",
            headers=school.teacher("kavitha"),
            params={"standard": 7, "section_id": school.section("7-B")},
        ).status_code
        == 403
    )


# ------------------------------------------------------------------ teachers
def test_subject_teacher_sees_their_classes(client, school):
    got = get(client, school.teacher("kavitha"), "/teacher", exam_type="quarterly")
    assert [(c["class"], c["subject"]) for c in got["classes"]] == [("7-A", "Science")]
    failed = {f["roll_number"]: f for f in got["classes"][0]["failed_students"]}
    assert set(failed) == {"3", "10"} and failed["3"]["absent"] is True


def test_only_the_class_teacher_and_principal_see_the_class_list(client, school):
    url = f"/api/school/analytics/class/{school.section('7-A')}"
    assert (
        client.get(
            url, params={"exam_type": "quarterly"}, headers=school.teacher("kavitha")
        ).status_code
        == 403
    )
    assert (
        client.get(url, params={"exam_type": "quarterly"}, headers=school.admin).status_code == 200
    )


def test_mark_list_excel_and_report_cards(client, school):
    murugan, section = school.teacher("murugan"), school.section("7-A")
    excel = client.get(
        f"/api/school/analytics/class/{section}/excel",
        headers=murugan,
        params={"exam_type": "quarterly"},
    )
    ws = load_workbook(io.BytesIO(excel.content))["Mark list"]
    assert [c.value for c in ws[2]][:4] == [
        "Roll number",
        "Student name",
        "English (50)",
        "Science (60)",
    ]
    row = {ws.cell(r, 1).value: [c.value for c in ws[r]] for r in range(3, ws.max_row + 1)}
    assert row["3"][3] == "AB" and row["1"][-2:] == [1, "Pass"]

    cards = client.get(
        f"/api/school/analytics/class/{section}/report-cards",
        headers=murugan,
        params={"exam_type": "quarterly"},
    )
    doc = fitz.open(stream=cards.content, filetype="pdf")
    assert doc.page_count == 4  # one page per student
    text = doc[0].get_text()
    assert "Report card" in text and "Rank in class" in text
    one = client.get(
        f"/api/school/analytics/class/{section}/report-cards",
        headers=murugan,
        params={"exam_type": "quarterly", "student_id": students(client, school, "7-A")["1"]},
    )
    assert fitz.open(stream=one.content, filetype="pdf").page_count == 1


# ------------------------------------------------------------------ parents
def test_a_parent_sees_their_child_with_class_averages_and_rank(client, school, monkeypatch):
    issued = []
    original = accounts.reset_password
    monkeypatch.setattr(
        accounts, "reset_password", lambda uid: issued.append(original(uid)) or issued[-1]
    )
    client.post(
        f"/api/school/sections/{school.section('7-A')}/parent-slips",
        headers=school.admin,
        json={"student_ids": [students(client, school, "7-A")["1"]]},
    )
    child = next(
        s
        for s in client.get(
            f"/api/school/sections/{school.section('7-A')}/students", headers=school.admin
        ).json()["items"]
        if s["roll_number"] == "1"
    )
    first = login(client, child["parent_username"], issued[-1])
    client.post(
        "/api/auth/change-password",
        headers=auth(first["access_token"]),
        json={"current_password": issued[-1], "new_password": "Parent123"},
    )
    parent = auth(login(client, child["parent_username"], "Parent123")["access_token"])

    got = get(client, parent, "/my-child")
    assert got["student"]["roll_number"] == "1"
    exam = got["exams"][0]
    assert (exam["rank"], exam["class_size"], exam["result"]) == (1, 4, "Pass")
    science = next(s for s in exam["subjects"] if s["subject"] == "Science")
    assert science["marks"] == 54 and science["class_average"] == 34.0  # (54 + 30 + 18) / 3
    assert "full_name" not in str(exam["subjects"])  # no other child's details
    card = client.get(
        "/api/school/analytics/my-child/report-card",
        headers=parent,
        params={"exam_type": "quarterly"},
    )
    assert fitz.open(stream=card.content, filetype="pdf").page_count == 1
    # a parent can't open the class list
    assert (
        client.get(
            f"/api/school/analytics/class/{school.section('7-A')}",
            headers=parent,
            params={"exam_type": "quarterly"},
        ).status_code
        == 403
    )
