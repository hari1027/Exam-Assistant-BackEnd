"""Exams taking marks from several books in set shares (e.g. half-yearly: Term 1 20 %,
Term 2 80 %), and each book's chapters chosen separately."""

import pytest

from app.library.worker import run_pending_jobs
from app.papers import patterns as rules
from app.papers.generate import book_plan, chapter_for
from app.papers.patterns import slot_marks
from tests.books import sample_textbook
from tests.conftest import auth, login, make_user
from tests.test_library import upload
from tests.test_school import SchoolWorld


def marks_by_book(pattern, plan):
    out = {}
    for (p_index, slot), book in plan.items():
        out[book] = out.get(book, 0) + slot_marks(pattern["parts"][p_index], slot)
    return out


# ------------------------------------------------------------------ the planner
def test_a_20_80_split_follows_the_marks_and_spreads_across_sections():
    pattern = rules.normalize(rules.DEFAULT_PATTERN)
    total = sum(slot_marks(p, n) for p in pattern["parts"] for n in range(1, p["printed"] + 1))
    plan = book_plan(
        pattern, [{"textbook_id": "t1", "percent": 20}, {"textbook_id": "t2", "percent": 80}]
    )
    got = marks_by_book(pattern, plan)
    biggest = max(p["marks_each"] for p in pattern["parts"])
    assert abs(got["t1"] - total * 0.2) <= biggest  # as close as whole questions allow
    assert abs(got["t2"] - total * 0.8) <= biggest
    parts_with_term1 = {p for (p, _), b in plan.items() if b == "t1"}
    assert len(parts_with_term1) >= 3  # Term 1 questions in several sections, not just one


def test_three_books_30_30_40():
    pattern = rules.normalize(rules.DEFAULT_PATTERN)
    shares = [{"textbook_id": t, "percent": p} for t, p in (("t1", 30), ("t2", 30), ("t3", 40))]
    got = marks_by_book(pattern, book_plan(pattern, shares))
    total = sum(got.values())
    biggest = max(p["marks_each"] for p in pattern["parts"])
    for book, percent in (("t1", 30), ("t2", 30), ("t3", 40)):
        assert abs(got[book] - total * percent / 100) <= biggest


def test_one_book_needs_no_plan():
    pattern = rules.normalize(rules.DEFAULT_PATTERN)
    assert book_plan(pattern, [{"textbook_id": "t1", "percent": 100}]) == {}


def test_each_question_takes_a_chapter_from_its_own_book():
    ctx = {
        "book_plan": {(0, 1): "t1", (0, 2): "t2"},
        "chapters_by_book": {"t1": ["c1a", "c1b"], "t2": ["c2a"]},
        "chapters": ["c1a", "c1b", "c2a"],
    }
    assert chapter_for(ctx, 0, 1) in ("c1a", "c1b")
    assert chapter_for(ctx, 0, 2) == "c2a"
    assert chapter_for({"chapters": ["x"]}, 3, 4) == "x"  # no plan: any chapter of the portion


# ------------------------------------------------------------------ scheduling with shares
@pytest.fixture
def two_books(client):
    make_user("owner", master=True)
    owner = auth(login(client, "owner")["access_token"])
    term1 = upload(client, owner, sample_textbook(), title="Science Std 7 Term I", term="1").json()
    term2 = upload(client, owner, sample_textbook(), title="Science Std 7 Term II", term="2").json()
    run_pending_jobs()
    get = lambda b: client.get(f"/api/admin/library/textbooks/{b['id']}", headers=owner).json()  # noqa: E731
    return get(term1), get(term2)


def test_scheduling_an_exam_with_book_shares(client, two_books):
    term1, term2 = two_books
    world = SchoolWorld(client, "SVM01")
    science = world.subject(7, "Science")
    body = {
        "exam_type": "half_yearly",
        "standard": 7,
        "subject_id": science,
        "book_shares": [
            {"textbook_id": term1["id"], "percent": 20},
            {"textbook_id": term2["id"], "percent": 80},
        ],
        # each book's chapters listed separately; one Term 1 chapter left out
        "portion_chapter_ids": [c["id"] for c in term1["chapters"][:1]]
        + [c["id"] for c in term2["chapters"]],
    }
    made = client.post("/api/school/exams", headers=world.admin, json=body)
    assert made.status_code == 201, made.text
    exam = made.json()
    assert [(b["title"], b["percent"]) for b in exam["book_shares"]] == [
        ("Science Std 7 Term I", 20),
        ("Science Std 7 Term II", 80),
    ]
    assert set(exam["textbook_ids"]) == {term1["id"], term2["id"]}

    changed = client.patch(
        f"/api/school/exams/{exam['id']}",
        headers=world.admin,
        json={
            "book_shares": [
                {"textbook_id": term1["id"], "percent": 40},
                {"textbook_id": term2["id"], "percent": 60},
            ]
        },
    )
    assert [b["percent"] for b in changed.json()["book_shares"]] == [40, 60]


@pytest.mark.parametrize(
    "shares, message",
    [
        ([20, 70], "add up to 90 %"),
        ([60, 60], "add up to 120 %"),
    ],
)
def test_shares_must_add_up_to_100(client, two_books, shares, message):
    term1, term2 = two_books
    world = SchoolWorld(client, "SVM01")
    body = {
        "exam_type": "annual",
        "standard": 7,
        "subject_id": world.subject(7, "Science"),
        "book_shares": [
            {"textbook_id": term1["id"], "percent": shares[0]},
            {"textbook_id": term2["id"], "percent": shares[1]},
        ],
    }
    made = client.post("/api/school/exams", headers=world.admin, json=body)
    assert made.status_code == 422 and message in made.text


def test_a_book_cannot_be_listed_twice(client, two_books):
    term1, _ = two_books
    world = SchoolWorld(client, "SVM01")
    body = {
        "exam_type": "annual",
        "standard": 7,
        "subject_id": world.subject(7, "Science"),
        "book_shares": [
            {"textbook_id": term1["id"], "percent": 50},
            {"textbook_id": term1["id"], "percent": 50},
        ],
    }
    made = client.post("/api/school/exams", headers=world.admin, json=body)
    assert made.status_code == 422 and "listed twice" in made.text


def test_books_without_shares_split_equally(client, two_books):  # older screens, existing exams
    term1, term2 = two_books
    world = SchoolWorld(client, "SVM01")
    body = {
        "exam_type": "quarterly",
        "standard": 7,
        "subject_id": world.subject(7, "Science"),
        "textbook_ids": [term1["id"], term2["id"]],
    }
    exam = client.post("/api/school/exams", headers=world.admin, json=body).json()
    assert [b["percent"] for b in exam["book_shares"]] == [50, 50]
