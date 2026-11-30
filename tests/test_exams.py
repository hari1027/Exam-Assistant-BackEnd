"""Phase 3A part 1: book back detection, patterns and the exam schedule."""

import io

import pymupdf as fitz
import pytest

from app.library import vectors
from app.library.chunking import split_exercises
from app.library.worker import run_pending_jobs
from app.papers import patterns as rules
from tests.books import sample_textbook
from tests.conftest import auth, login, make_user
from tests.test_library import upload
from tests.test_school import SchoolWorld

# ------------------------------------------------------------------ book back questions


def test_exercises_are_split_from_the_lesson():
    pages = [(1, "Lesson text"), (2, "More lesson"), (3, "Last ideas\nEVALUATION\nI. Choose")]
    lesson, exercise = split_exercises(pages)
    assert lesson[-1] == (3, "Last ideas") and exercise[0][1].startswith("EVALUATION")
    # An "Evaluation" box early in a chapter is not the end-of-unit exercise.
    early = [(1, "Evaluation\nquick check"), (2, "lesson"), (3, "lesson")]
    assert split_exercises(early)[1] == []


@pytest.fixture
def owner(client):
    make_user("owner", master=True)
    return auth(login(client, "owner")["access_token"])


@pytest.fixture
def book(client, owner):
    created = upload(client, owner, sample_textbook(exercises=True)).json()
    run_pending_jobs()
    return client.get(f"/api/admin/library/textbooks/{created['id']}", headers=owner).json()


def test_book_back_passages_are_tagged(book):
    assert all(c["exercise_chunk_count"] >= 1 for c in book["chapters"])
    hits = vectors.chapter_passages(book["id"], [c["id"] for c in book["chapters"]], limit=100)
    kinds = {h.passage.kind for h in hits}
    assert kinds == {"lesson", "exercise"}
    assert all(
        "EVALUATION" in h.passage.text or "Choose" in h.passage.text
        for h in hits
        if h.passage.kind == "exercise"
    )


# ------------------------------------------------------------------ patterns


def test_default_pattern_adds_up():
    pattern = rules.normalize(rules.DEFAULT_PATTERN)
    assert sum(rules.part_marks(p) for p in pattern["parts"]) == 100
    assert rules.problems(pattern) == []
    assert [p["label"] for p in pattern["parts"]][:3] == ["Part I", "Part II", "Part III"]


def test_pattern_rules():
    bad = rules.normalize(
        {
            "name": "x",
            "total_marks": 50,
            "parts": [
                {
                    "title": "Answer any",
                    "question_type": "short",
                    "marks_each": 2,
                    "printed": 5,
                    "to_answer": 5,
                    "choice": "any",
                }
            ],
        }
    )
    issues = " ".join(rules.problems(bad))
    assert "fewer questions are answered" in issues and "add up to 10 marks" in issues
    either = rules.normalize(
        {
            "total_marks": 20,
            "parts": [
                {
                    "title": "Long",
                    "question_type": "long",
                    "marks_each": 10,
                    "printed": 2,
                    "to_answer": 1,
                    "choice": "either_or",
                }
            ],
        }
    )
    assert either["parts"][0]["to_answer"] == 2  # either/or: one answer per pair


@pytest.fixture
def world(client):
    return SchoolWorld(client, "SVM01")


def test_pattern_crud(client, world):
    draft = client.get("/api/school/patterns/default", headers=world.admin).json()
    assert draft["problems"] == [] and draft["marks_from_parts"] == 100
    created = client.post("/api/school/patterns", headers=world.admin, json=draft["pattern"])
    assert created.status_code == 201, created.text
    pattern = created.json()
    wrong = {**draft["pattern"], "total_marks": 90}
    assert (
        client.post(
            "/api/school/patterns", headers=world.admin, json={**wrong, "name": "Other"}
        ).status_code
        == 422
    )
    renamed = client.put(
        f"/api/school/patterns/{pattern['id']}",
        headers=world.admin,
        json={**draft["pattern"], "name": "Our 100 mark paper"},
    ).json()
    assert renamed["name"] == "Our 100 mark paper"
    listing = client.get("/api/school/patterns?q=our", headers=world.admin).json()
    assert listing["total"] == 1
    teacher = world.teacher("kavitha")
    assert client.get("/api/school/patterns", headers=teacher).status_code == 403


def test_pattern_from_a_sample_paper(client, world, monkeypatch):
    seen = {}

    def fake_ai(system, user, image_jpeg=None, **_):
        seen["image"] = image_jpeg is not None
        return {
            "header": {"total_marks": 50, "time": "2 hours"},
            "groups": [
                {
                    "numeral": "I",
                    "title": "Choose the correct answer",
                    "marks": "10 x 1 = 10",
                    "items": 10,
                    "options": 4,
                },
                {"numeral": "II", "title": "Answer any five", "marks": "5 x 4 = 20", "items": 7},
                {
                    "numeral": "III",
                    "title": "Answer in detail (either or)",
                    "marks": "2 x 10 = 20",
                    "items": 2,
                },
            ],
        }

    monkeypatch.setattr("app.ai.llm.ask_json", fake_ai)
    doc = fitz.open()
    page = doc.new_page()
    text = "QUARTERLY EXAMINATION Standard 7 Science  Marks 50\n"
    text += "I. Choose the correct answer 10 x 1 = 10\n"
    text += "\n".join(
        f"{n}. Which of these statements about the lesson is correct?" for n in range(1, 20)
    )
    page.insert_textbox(fitz.Rect(40, 40, 560, 820), text, fontsize=9)
    r = client.post(
        "/api/school/patterns/from-sample",
        headers=world.admin,
        files={"file": ("quarterly.pdf", doc.tobytes(), "application/pdf")},
    )
    assert r.status_code == 200, r.text
    draft = r.json()
    assert draft["marks_from_parts"] == 50 and draft["problems"] == [], draft
    assert draft["pattern"]["duration_minutes"] == 120
    assert draft["pattern"]["parts"][1]["choice"] == "any"
    assert draft["pattern"]["parts"][2]["choice"] == "either_or"
    assert seen["image"] is False  # a digital paper: its text is read, no picture needed

    photo = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 400, 600), False)
    photo.set_rect(photo.irect, (240, 240, 240))
    r = client.post(
        "/api/school/patterns/from-sample",
        headers=world.admin,
        files={"file": ("photo.jpg", photo.tobytes("jpeg"), "image/jpeg")},
    )
    assert r.status_code == 200 and seen["image"] is True
    assert (
        client.post(
            "/api/school/patterns/from-sample",
            headers=world.admin,
            files={"file": ("notes.txt", b"hello", "text/plain")},
        ).status_code
        == 422
    )


# ------------------------------------------------------------------ exams


def test_exam_schedule_with_portion_setter_and_difficulty(client, world, book):
    world.assign("7-A", "Science", "kavitha")
    science = world.subject(7, "Science")
    pattern = client.post(
        "/api/school/patterns",
        headers=world.admin,
        json=client.get("/api/school/patterns/default", headers=world.admin).json()["pattern"],
    ).json()

    books = client.get(
        f"/api/school/exams/portion-options?standard=7&subject_id={science}", headers=world.admin
    ).json()
    assert [b["id"] for b in books] == [book["id"]]
    assert all(c["has_book_back"] for c in books[0]["chapters"])
    setters = client.get(
        f"/api/school/exams/setter-options?standard=7&subject_id={science}", headers=world.admin
    ).json()
    assert [(s["full_name"], s["sections"]) for s in setters] == [("Kavitha", ["7-A"])]

    first_two = [c["id"] for c in book["chapters"][:2]]
    body = {
        "exam_type": "quarterly",
        "standard": 7,
        "subject_id": science,
        "pattern_id": pattern["id"],
        "difficulty": "hard",
        "paper_setter_id": setters[0]["id"],
        "textbook_ids": [book["id"]],
        "portion_chapter_ids": first_two,
        "exam_date": "2026-09-20",
    }
    created = client.post("/api/school/exams", headers=world.admin, json=body)
    assert created.status_code == 201, created.text
    exam = created.json()
    assert exam["book_back_percent"] == 70 and exam["total_marks"] == 100
    assert exam["portion_labels"] == ["Chapter 1: Measurement", "Chapter 2: Forces and Motion"]

    assert client.post("/api/school/exams", headers=world.admin, json=body).status_code == 409
    not_teaching = {**body, "exam_type": "annual", "paper_setter_id": world.teachers["murugan"]}
    assert (
        client.post("/api/school/exams", headers=world.admin, json=not_teaching).status_code == 422
    )
    wrong_std = {**body, "exam_type": "annual", "subject_id": world.subject(6, "Science")}
    assert client.post("/api/school/exams", headers=world.admin, json=wrong_std).status_code == 422

    easy = client.patch(
        f"/api/school/exams/{exam['id']}", headers=world.admin, json={"difficulty": "easy"}
    ).json()
    assert easy["book_back_percent"] == 90
    listing = client.get("/api/school/exams?exam_type=quarterly", headers=world.admin).json()
    assert listing["total"] == 1

    other = SchoolWorld(client, "ABC02")
    assert client.get("/api/school/exams", headers=other.admin).json()["total"] == 0
    assert (
        client.patch(
            f"/api/school/exams/{exam['id']}", headers=other.admin, json={"difficulty": "easy"}
        ).status_code
        == 404
    )
    assert (
        client.delete(f"/api/school/patterns/{pattern['id']}", headers=world.admin).status_code
        == 409
    )  # used by the exam
    assert io  # imported for clarity of file handling above
