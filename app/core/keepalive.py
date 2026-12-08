"""Keeps slow saves alive behind Cloudflare.

Cloudflare closes a request with error 524 when the server sends nothing for 100
seconds. Reading a sample paper, reviewing a paper or rewriting questions can take
longer than that when the free AI models are busy.

For any request that is not a GET: if the app has not answered within WAIT seconds,
this sends "200 OK" with the header X-Keep-Alive: 1 and then a space every BEAT
seconds (spaces before JSON are allowed), and finally the app's real JSON. An error
answer is sent as its JSON with "_status" added (for example {"detail": ..., "_status":
422}); the frontend (src/lib/api.ts) turns that back into the normal error.
Quick answers, and answers that stream by themselves (paths ending in /stream),
are passed through unchanged.
"""

import asyncio
import json
import logging

log = logging.getLogger("uvicorn.error")

SLOW_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class KeepAlive:
    def __init__(self, app, wait: float = 15.0, beat: float = 10.0):
        self.app, self.wait, self.beat = app, wait, beat

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope["method"] not in SLOW_METHODS
            or scope["path"].endswith("/stream")
        ):
            await self.app(scope, receive, send)
            return

        messages: asyncio.Queue = asyncio.Queue()
        task = asyncio.ensure_future(self.app(scope, receive, messages.put))

        async def next_message(timeout):
            """The app's next message; None on timeout; raises the app's error."""
            if not messages.empty():
                return messages.get_nowait()
            getter = asyncio.ensure_future(messages.get())
            done, _ = await asyncio.wait(
                {getter, task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            if getter in done:
                return getter.result()
            getter.cancel()
            if task in done:
                if not messages.empty():
                    return messages.get_nowait()
                task.result()  # raises what the app raised
                raise RuntimeError("The app ended without an answer.")
            return None

        first = await next_message(self.wait)
        if first is not None:  # a quick answer: pass it through as it is
            message = first
            await send(message)
            while not _is_last(message):
                message = await next_message(None)
                await send(message)
            await _settle(task)
            return

        gone = False

        async def safe_send(message):
            nonlocal gone
            if gone:
                return
            try:
                await send(message)
            except Exception:  # the browser went away; let the work finish anyway
                gone = True

        await safe_send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"cache-control", b"no-store"),
                    (b"x-keep-alive", b"1"),
                ],
            }
        )
        await safe_send({"type": "http.response.body", "body": b" ", "more_body": True})

        status, chunks = 500, []
        while True:
            try:
                message = await next_message(self.beat)
            except Exception:
                log.exception("request failed while being kept alive")
                status = 500
                chunks = [b'{"detail": "The server had a problem. Try again in a moment."}']
                break
            if message is None:
                await safe_send({"type": "http.response.body", "body": b" ", "more_body": True})
            elif message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    break

        body = b"".join(chunks)
        if status >= 400:
            try:
                data = json.loads(body)
            except ValueError:
                data = None
            if not isinstance(data, dict):
                data = {"detail": body.decode(errors="replace") or None}
            data["_status"] = status
            body = json.dumps(data).encode()
        await safe_send({"type": "http.response.body", "body": body, "more_body": False})
        await _settle(task)


def _is_last(message) -> bool:
    return message["type"] == "http.response.body" and not message.get("more_body", False)


async def _settle(task) -> None:
    try:
        await task
    except Exception:
        log.exception("request failed after answering")
