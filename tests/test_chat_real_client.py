"""The chatbot through the REAL AI client, against a local fake Gemini server.

Skipped unless that server runs on port 8099 (see /tmp/fake_gemini.py in development).
"""

import pytest

from app.ai import llm
from app.core.config import settings
from app.library.worker import run_pending_jobs
from tests.conftest import auth, login, make_user
from tests.test_library import upload
from tests.test_school import SchoolWorld


def test_chat_through_real_client(client, monkeypatch):
    import socket

    if socket.socket().connect_ex(("127.0.0.1", 8099)) != 0:
        pytest.skip("fake Gemini server not running")
    monkeypatch.setitem(
        llm.PROVIDERS["Google Gemini (recommended)"], "base_url", "http://127.0.0.1:8099/"
    )
    monkeypatch.setattr(settings, "gemini_api_key", "fake-key")
    make_user("owner", master=True)
    owner = auth(login(client, "owner")["access_token"])
    book = upload(client, owner).json()
    run_pending_jobs()
    world = SchoolWorld(client, "SVM01")
    world.assign("7-A", "Science", "kavitha")
    teacher = world.teacher("kavitha")
    thread = client.post(
        "/api/school/chat/threads", headers=teacher, json={"textbook_id": book["id"]}
    ).json()
    r = client.post(
        f"/api/school/chat/threads/{thread['id']}/messages",
        headers=teacher,
        json={"content": "say me how many chapters are there"},
    )
    print("STATUS", r.status_code, r.text[:400])
    assert r.status_code == 200


def test_streaming_through_real_client(client, monkeypatch):
    import json
    import socket

    if socket.socket().connect_ex(("127.0.0.1", 8099)) != 0:
        pytest.skip("fake Gemini server not running")
    monkeypatch.setitem(
        llm.PROVIDERS["Google Gemini (recommended)"], "base_url", "http://127.0.0.1:8099/"
    )
    monkeypatch.setattr(settings, "gemini_api_key", "fake-key")
    make_user("owner", master=True)
    owner = auth(login(client, "owner")["access_token"])
    book = upload(client, owner).json()
    run_pending_jobs()
    world = SchoolWorld(client, "SVM01")
    world.assign("7-A", "Science", "kavitha")
    teacher = world.teacher("kavitha")
    thread = client.post(
        "/api/school/chat/threads", headers=teacher, json={"textbook_id": book["id"]}
    ).json()
    r = client.post(
        f"/api/school/chat/threads/{thread['id']}/messages/stream",
        headers=teacher,
        json={"content": "What is friction?"},
    )
    got = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    print("EVENTS", [e["type"] for e in got])
    assert [e["text"] for e in got if e["type"] == "delta"] == ["Friction ", "is a force ", "[1]."]
    assert got[-1]["type"] == "done" and got[-1]["exchange"]["answer"]["citations"][0]["n"] == 1
