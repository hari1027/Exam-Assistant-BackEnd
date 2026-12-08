"""Slow saves send spaces first, so Cloudflare doesn't end them with error 524."""

import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from app.core.keepalive import KeepAlive


def make_app(delay: float) -> FastAPI:
    app = FastAPI()

    @app.post("/ok")
    async def ok():
        await asyncio.sleep(delay)
        return {"done": True}

    @app.post("/fails")
    async def fails():
        await asyncio.sleep(delay)
        raise HTTPException(422, "Could not read the sample paper.")

    @app.post("/crash")
    async def crash():
        await asyncio.sleep(delay)
        raise RuntimeError("boom")

    @app.delete("/gone", status_code=204)
    async def gone():
        await asyncio.sleep(delay)

    @app.post("/answer/stream")
    async def stream():
        await asyncio.sleep(delay)
        return {"streamed": True}

    @app.get("/slow-get")
    async def slow_get():
        await asyncio.sleep(delay)
        return {"get": True}

    app.add_middleware(KeepAlive, wait=0.05, beat=0.02)
    return app


async def call(app, method, path):
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path)


def run(coro):
    return asyncio.run(coro)


def test_quick_answers_are_unchanged():
    app = make_app(0)
    r = run(call(app, "POST", "/ok"))
    assert r.status_code == 200 and r.json() == {"done": True}
    assert "x-keep-alive" not in r.headers
    r = run(call(app, "POST", "/fails"))
    assert r.status_code == 422
    assert r.json()["detail"] == "Could not read the sample paper."


def test_slow_answer_sends_spaces_then_the_json():
    r = run(call(make_app(0.2), "POST", "/ok"))
    assert r.status_code == 200 and r.headers["x-keep-alive"] == "1"
    assert r.text.startswith("  ")  # the first space plus at least one beat
    assert json.loads(r.text) == {"done": True}


@pytest.mark.parametrize(
    ("path", "status", "detail"),
    [
        ("/fails", 422, "Could not read the sample paper."),
        ("/crash", 500, "The server had a problem. Try again in a moment."),
    ],
)
def test_slow_errors_carry_their_status(path, status, detail):
    r = run(call(make_app(0.2), "POST", path))
    assert r.status_code == 200 and r.headers["x-keep-alive"] == "1"
    body = json.loads(r.text)
    assert body["_status"] == status and body["detail"] == detail


def test_slow_empty_answer_is_only_spaces():
    r = run(call(make_app(0.2), "DELETE", "/gone"))
    assert r.headers["x-keep-alive"] == "1" and r.text.strip() == ""


def test_reads_are_never_changed():
    r = run(call(make_app(0.2), "GET", "/slow-get"))
    assert "x-keep-alive" not in r.headers and r.json() == {"get": True}


def test_streaming_answers_are_never_changed():
    r = run(call(make_app(0.2), "POST", "/answer/stream"))
    assert "x-keep-alive" not in r.headers and r.json() == {"streamed": True}
