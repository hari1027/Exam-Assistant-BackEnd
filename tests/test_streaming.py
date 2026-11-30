"""Answers that appear word by word (Server-Sent Events)."""

import json

from app.ai.llm import QuotaExhausted
from app.api.school import library as chat_api
from tests.test_library import _teacher_thread, owner, ready_book  # noqa: F401  (fixtures)


def events(response) -> list[dict]:
    return [
        json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
    ]


def stream_url(thread) -> str:
    return f"/api/school/chat/threads/{thread['id']}/messages/stream"


def test_the_answer_streams_then_is_saved_with_sources(client, ready_book, monkeypatch):  # noqa: F811
    teacher, thread = _teacher_thread(client, ready_book)
    pieces = ["A force is ", "a push or a pull [1]. ", "Friction opposes motion [2][9]."]
    monkeypatch.setattr(chat_api, "stream_text", lambda system, user: iter(pieces))
    r = client.post(stream_url(thread), headers=teacher, json={"content": "What is a force?"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    got = events(r)
    assert [e["text"] for e in got if e["type"] == "delta"] == pieces
    done = got[-1]
    assert done["type"] == "done"
    answer = done["exchange"]["answer"]
    assert answer["content"] == "".join(pieces).strip()
    assert [c["n"] for c in answer["citations"]] == [1, 2]  # [9] was never given: dropped
    saved = client.get(f"/api/school/chat/threads/{thread['id']}", headers=teacher).json()
    assert [m["role"] for m in saved["messages"]] == ["user", "assistant"]
    assert saved["title"] == "What is a force?"


def test_a_failed_answer_reports_an_error_and_saves_nothing(client, ready_book, monkeypatch):  # noqa: F811
    teacher, thread = _teacher_thread(client, ready_book)

    def broken(system, user):
        raise QuotaExhausted("no free quota left")
        yield  # pragma: no cover  (makes this a generator)

    monkeypatch.setattr(chat_api, "stream_text", broken)
    got = events(
        client.post(stream_url(thread), headers=teacher, json={"content": "What is matter?"})
    )
    assert got == [
        {
            "type": "error",
            "message": "The AI assistant is unavailable right now. no free quota left",
        }
    ]
    saved = client.get(f"/api/school/chat/threads/{thread['id']}", headers=teacher).json()
    assert saved["messages"] == []


def test_the_streamed_prompt_asks_for_plain_text(client, ready_book, monkeypatch):  # noqa: F811
    teacher, thread = _teacher_thread(client, ready_book)
    seen = {}

    def capture(system, user):
        seen["system"], seen["user"] = system, user
        yield "OK"

    monkeypatch.setattr(chat_api, "stream_text", capture)
    client.post(stream_url(thread), headers=teacher, json={"content": "5 MCQs from chapter 2"})
    assert "plain text (not JSON)" in seen["system"]
    assert "Make exactly 5 questions" in seen["user"]
