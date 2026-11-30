"""Phase 2: the textbook library, the worker, and the book chatbot."""

import uuid

import pytest

from app.library import assistant, vectors
from app.library.embeddings import get_embedder
from app.library.storage import get_storage
from app.library.worker import run_pending_jobs
from tests.books import sample_textbook
from tests.conftest import auth, login, make_user
from tests.test_school import SchoolWorld


@pytest.fixture
def owner(client):
    make_user("owner", master=True)
    return auth(login(client, "owner")["access_token"])


def upload(client, owner, data=None, **fields):
    form = {
        "title": "Science Std 7 Term I",
        "standard": "7",
        "subject": "Science",
        "term": "1",
        **fields,
    }
    return client.post(
        "/api/admin/library/textbooks",
        headers=owner,
        data=form,
        files={"file": ("science7.pdf", data or sample_textbook(), "application/pdf")},
    )


def test_upload_read_and_search(client, owner):
    created = upload(client, owner)
    assert created.status_code == 201, created.text
    book = created.json()
    assert book["status"] == "queued" and book["page_count"] == 10

    assert run_pending_jobs() == 1
    detail = client.get(f"/api/admin/library/textbooks/{book['id']}", headers=owner).json()
    assert detail["status"] == "ready", detail["message"]
    assert [c["title"] for c in detail["chapters"]] == [
        "Measurement",
        "Forces and Motion",
        "Matter Around Us",
    ]
    assert detail["chunk_count"] > 0 and "bookmarks" in detail["message"]

    friction = detail["chapters"][1]["id"]
    hits = vectors.search(get_embedder().query("friction opposes motion"), book["id"], None)
    assert hits[0].passage.chapter_id == friction
    only_ch1 = vectors.search(
        get_embedder().query("friction"), book["id"], [detail["chapters"][0]["id"]]
    )
    assert all(h.passage.chapter_id == detail["chapters"][0]["id"] for h in only_ch1)

    page = client.get(f"/api/admin/library/textbooks/{book['id']}/pages/2", headers=owner).json()
    assert "Measurement" in page["text"]


def test_headings_are_used_when_there_are_no_bookmarks(client, owner):
    book = upload(client, owner, sample_textbook(bookmarks=False)).json()
    run_pending_jobs()
    detail = client.get(f"/api/admin/library/textbooks/{book['id']}", headers=owner).json()
    assert len(detail["chapters"]) == 3 and "headings" in detail["message"]


def test_upload_checks(client, owner):
    not_pdf = client.post(
        "/api/admin/library/textbooks",
        headers=owner,
        data={"title": "X book", "standard": "7", "subject": "Science"},
        files={"file": ("notes.pdf", b"hello", "application/pdf")},
    )
    assert not_pdf.status_code == 422
    world = SchoolWorld(client, "SVM01")
    assert upload(client, world.admin).status_code == 403  # only the app owner
    assert client.get("/api/admin/library/textbooks", headers=world.admin).status_code == 403


def test_a_damaged_file_fails_with_a_message(client, owner):
    book = upload(client, owner).json()
    get_storage().put(f"library/{book['id']}/source.pdf", b"%PDF-broken", "application/pdf")
    run_pending_jobs()
    detail = client.get(f"/api/admin/library/textbooks/{book['id']}", headers=owner).json()
    assert detail["status"] == "failed" and "Could not read the book" in detail["message"]


def test_delete_removes_search_passages(client, owner):
    book = upload(client, owner).json()
    run_pending_jobs()
    assert (
        client.delete(f"/api/admin/library/textbooks/{book['id']}", headers=owner).status_code
        == 204
    )
    assert vectors.search(get_embedder().query("force"), book["id"], None) == []


def test_interrupted_jobs_are_picked_up_again(client, owner):
    from app.core.database import platform_session
    from app.library.worker import _recover_interrupted
    from app.models import Job

    upload(client, owner)
    with platform_session() as db:
        job = db.query(Job).one()
        job.status, job.attempts = "running", 1
        db.commit()
    _recover_interrupted()
    assert run_pending_jobs() == 1


# ------------------------------------------------------------------ the chatbot


@pytest.fixture
def ready_book(client, owner):
    book = upload(client, owner).json()
    run_pending_jobs()
    return client.get(f"/api/admin/library/textbooks/{book['id']}", headers=owner).json()


def fake_ai(answer="A force is a push or a pull [1]. Friction opposes motion [2].", used=(1, 2)):
    calls = []

    def ask_json(system, user, image_jpeg=None):
        calls.append(user)
        return {"answer": answer, "used": list(used), "found": True}

    return ask_json, calls


def test_teachers_see_only_books_for_their_subjects(client, ready_book):
    world = SchoolWorld(client, "SVM01")
    world.assign("7-A", "Science", "kavitha")
    world.assign("7-A", "English", "murugan")
    science = client.get("/api/school/library/textbooks", headers=world.teacher("kavitha")).json()
    english = client.get("/api/school/library/textbooks", headers=world.teacher("murugan")).json()
    assert [b["id"] for b in science] == [ready_book["id"]] and english == []
    assert (
        client.post(
            "/api/school/chat/threads",
            headers=world.teacher("murugan"),
            json={"textbook_id": ready_book["id"]},
        ).status_code
        == 404
    )
    assert client.get("/api/school/library/textbooks", headers=world.admin).status_code == 403


def test_chat_answers_with_citations_from_the_chosen_chapter(client, ready_book, monkeypatch):
    world = SchoolWorld(client, "SVM01")
    world.assign("7-A", "Science", "kavitha")
    teacher = world.teacher("kavitha")
    forces = ready_book["chapters"][1]
    thread = client.post(
        "/api/school/chat/threads",
        headers=teacher,
        json={"textbook_id": ready_book["id"], "chapter_ids": [forces["id"]]},
    ).json()
    assert thread["chapter_labels"] == ["Chapter 2: Forces and Motion"]

    ask_json, calls = fake_ai()
    monkeypatch.setattr(assistant, "ask_json", ask_json)
    r = client.post(
        f"/api/school/chat/threads/{thread['id']}/messages",
        headers=teacher,
        json={"content": "What is friction?"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["found"] is True
    assert [c["n"] for c in body["answer"]["citations"]] == [1, 2]
    assert all(c["chapter_title"] == "Forces and Motion" for c in body["answer"]["citations"])
    passages = calls[0].split("Passages from the book:")[1]
    assert "Forces and Motion" in passages and "Matter Around Us" not in passages

    # A follow-up carries the conversation; the thread is named after the first question.
    client.post(
        f"/api/school/chat/threads/{thread['id']}/messages",
        headers=teacher,
        json={"content": "simpler please"},
    )
    assert "What is friction?" in calls[1]
    detail = client.get(f"/api/school/chat/threads/{thread['id']}", headers=teacher).json()
    assert detail["title"] == "What is friction?" and len(detail["messages"]) == 4
    listing = client.get("/api/school/chat/threads", headers=teacher).json()
    assert listing["total"] == 1


def test_invented_citation_numbers_are_dropped(client, ready_book, monkeypatch):
    world = SchoolWorld(client, "SVM01")
    world.assign("7-A", "Science", "kavitha")
    teacher = world.teacher("kavitha")
    thread = client.post(
        "/api/school/chat/threads", headers=teacher, json={"textbook_id": ready_book["id"]}
    ).json()
    monkeypatch.setattr(assistant, "ask_json", fake_ai(used=(1, 99, "x", 1))[0])
    body = client.post(
        f"/api/school/chat/threads/{thread['id']}/messages",
        headers=teacher,
        json={"content": "What is matter?"},
    ).json()
    assert [c["n"] for c in body["answer"]["citations"]] == [1]


def test_no_ai_configured_gives_a_clear_error_and_saves_nothing(client, ready_book):
    world = SchoolWorld(client, "SVM01")
    world.assign("7-A", "Science", "kavitha")
    teacher = world.teacher("kavitha")
    thread = client.post(
        "/api/school/chat/threads", headers=teacher, json={"textbook_id": ready_book["id"]}
    ).json()
    r = client.post(
        f"/api/school/chat/threads/{thread['id']}/messages",
        headers=teacher,
        json={"content": "What is force?"},
    )
    assert r.status_code == 503 and "GEMINI_API_KEY" in r.text
    assert (
        client.get(f"/api/school/chat/threads/{thread['id']}", headers=teacher).json()["messages"]
        == []
    )


def test_conversations_are_private(client, ready_book, monkeypatch):
    world = SchoolWorld(client, "SVM01")
    world.assign("7-A", "Science", "kavitha")
    world.assign("7-B", "Science", "murugan")
    thread = client.post(
        "/api/school/chat/threads",
        headers=world.teacher("kavitha"),
        json={"textbook_id": ready_book["id"]},
    ).json()
    # Another teacher in the same school:
    assert (
        client.get(
            f"/api/school/chat/threads/{thread['id']}", headers=world.teacher("murugan")
        ).status_code
        == 404
    )
    # A teacher in another school, even teaching the same subject:
    other = SchoolWorld(client, "ABC02")
    other.assign("7-A", "Science", "kavitha")
    assert (
        client.get(
            f"/api/school/chat/threads/{thread['id']}", headers=other.teacher("kavitha")
        ).status_code
        == 404
    )
    assert (
        client.get("/api/school/chat/threads", headers=other.teacher("kavitha")).json()["total"]
        == 0
    )
    assert uuid.UUID(thread["id"])


def test_the_chatbot_gets_the_book_outline(client, ready_book, monkeypatch):
    world = SchoolWorld(client, "SVM01")
    world.assign("7-A", "Science", "kavitha")
    teacher = world.teacher("kavitha")
    thread = client.post(
        "/api/school/chat/threads", headers=teacher, json={"textbook_id": ready_book["id"]}
    ).json()
    ask_json, calls = fake_ai(answer="The book has 3 chapters.", used=())
    monkeypatch.setattr(assistant, "ask_json", ask_json)
    r = client.post(
        f"/api/school/chat/threads/{thread['id']}/messages",
        headers=teacher,
        json={"content": "How many chapters are there?"},
    )
    assert r.status_code == 200
    assert "Book outline" in calls[0]
    for number, title in enumerate(("Measurement", "Forces and Motion", "Matter Around Us"), 1):
        assert f"Chapter {number}: {title}" in calls[0]
    assert "(none needed)" in calls[0]  # a structure question needs no passages


def test_an_ai_failure_is_reported_clearly(client, ready_book, monkeypatch):
    world = SchoolWorld(client, "SVM01")
    world.assign("7-A", "Science", "kavitha")
    teacher = world.teacher("kavitha")
    thread = client.post(
        "/api/school/chat/threads", headers=teacher, json={"textbook_id": ready_book["id"]}
    ).json()

    def broken(system, user, image_jpeg=None):
        raise ConnectionError("network unreachable")

    monkeypatch.setattr(assistant, "ask_json", broken)
    r = client.post(
        f"/api/school/chat/threads/{thread['id']}/messages",
        headers=teacher,
        json={"content": "What is friction?"},
    )
    assert r.status_code == 502 and "ConnectionError: network unreachable" in r.text


def test_detect_chapters_again_without_rereading(client, owner, monkeypatch):
    from app.library import chapters as chapter_mod

    book = upload(client, owner, sample_textbook(bookmarks=False)).json()
    run_pending_jobs()
    monkeypatch.setattr(
        chapter_mod,
        "_ai",
        lambda system, user: {
            "chapters": [
                {"number": 1, "title": "First half", "start_page": 2},
                {"number": 2, "title": "Second half", "start_page": 6},
            ]
        },
    )
    r = client.post(f"/api/admin/library/textbooks/{book['id']}/detect-chapters", headers=owner)
    assert r.status_code == 200 and r.json()["status"] == "queued"
    run_pending_jobs()
    detail = client.get(f"/api/admin/library/textbooks/{book['id']}", headers=owner).json()
    assert detail["status"] == "ready"
    assert [c["title"] for c in detail["chapters"]] == ["First half", "Second half"]


def test_page_images_render_cache_and_permissions(client, ready_book, owner):
    import io

    import pymupdf as fitz

    from app.library.page_images import image_key

    url = f"/api/admin/library/textbooks/{ready_book['id']}/pages/2/image"
    first = client.get(url, headers=owner)
    assert first.status_code == 200 and first.headers["content-type"] == "image/jpeg"
    assert "private" in first.headers["cache-control"]
    picture = fitz.Pixmap(io.BytesIO(first.content).getvalue())
    assert picture.width == 800
    # Saved after the first render, so the second request reads it from storage.
    assert get_storage().get(image_key(ready_book["id"], 2, 800)) == first.content
    assert client.get(url, headers=owner).content == first.content
    assert client.get(url + "?width=1400", headers=owner).status_code == 200
    assert client.get(url + "?width=333", headers=owner).status_code == 422
    assert client.get(url.replace("/pages/2/", "/pages/99/"), headers=owner).status_code == 404

    world = SchoolWorld(client, "SVM01")
    world.assign("7-A", "Science", "kavitha")
    world.assign("7-A", "English", "murugan")
    teacher_url = f"/api/school/library/textbooks/{ready_book['id']}/pages/2/image"
    assert client.get(teacher_url, headers=world.teacher("kavitha")).status_code == 200
    assert client.get(teacher_url, headers=world.teacher("murugan")).status_code == 404
    assert client.get(url, headers=world.admin).status_code == 403  # admin route: app owner only

    client.delete(f"/api/admin/library/textbooks/{ready_book['id']}", headers=owner)
    with pytest.raises(FileNotFoundError):
        get_storage().get(image_key(ready_book["id"], 2, 800))


def _teacher_thread(client, ready_book, chapter_ids=()):
    world = SchoolWorld(client, "SVM01")
    world.assign("7-A", "Science", "kavitha")
    teacher = world.teacher("kavitha")
    thread = client.post(
        "/api/school/chat/threads",
        headers=teacher,
        json={"textbook_id": ready_book["id"], "chapter_ids": list(chapter_ids)},
    ).json()
    return teacher, thread


def _ask(client, teacher, thread, text):
    r = client.post(
        f"/api/school/chat/threads/{thread['id']}/messages", headers=teacher, json={"content": text}
    )
    assert r.status_code == 200, r.text
    return r.json()


def _passages_part(prompt: str) -> str:
    return prompt.split("Passages from the book:")[1].split("Conversation so far:")[0]


def test_mcqs_from_a_named_chapter_read_that_whole_chapter(client, ready_book, monkeypatch):
    teacher, thread = _teacher_thread(client, ready_book)
    ask_json, calls = fake_ai(
        answer="1. What is a force?\n(a) A push or pull\nAnswer: (a) [1]", used=(1,)
    )
    monkeypatch.setattr(assistant, "ask_json", ask_json)
    _ask(client, teacher, thread, "give 5 choose the correct answer questions from chapter 2")
    passages = _passages_part(calls[0])
    assert "Chapter 2: Forces and Motion" in passages
    assert "Chapter 1:" not in passages and "Chapter 3:" not in passages
    assert "Make exactly 5 questions" in calls[0] and "(a) ..." in calls[0]

    _ask(client, teacher, thread, "give 5 more")  # follow-up: still chapter 2, still questions
    assert "Chapter 1:" not in _passages_part(calls[1]) and "Make exactly 5" in calls[1]


def test_a_greeting_gets_a_friendly_reply_without_searching(client, ready_book, monkeypatch):
    teacher, thread = _teacher_thread(client, ready_book)
    ask_json, calls = fake_ai(answer="Hello! I can make questions or summaries.", used=())
    monkeypatch.setattr(assistant, "ask_json", ask_json)
    body = _ask(client, teacher, thread, "hi")
    assert "Passages from the book" not in calls[0] and "Reply briefly and warmly" in calls[0]
    assert body["answer"]["citations"] == []


def test_a_conversation_stays_inside_its_chosen_chapters(client, ready_book, monkeypatch):
    matter = ready_book["chapters"][2]["id"]
    teacher, thread = _teacher_thread(client, ready_book, [matter])
    ask_json, calls = fake_ai()
    monkeypatch.setattr(assistant, "ask_json", ask_json)
    _ask(client, teacher, thread, "make 5 questions from chapter 1")
    passages = _passages_part(calls[0])
    assert "Chapter 3: Matter Around Us" in passages and "Chapter 1:" not in passages
