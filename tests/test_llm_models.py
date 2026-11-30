"""How the AI client spends the free tier: which model it picks, how it remembers
exhausted models, how it handles "overloaded" (503) and how it paces requests.
A stand-in Gemini service is used: no network."""

import httpx
import pytest
from openai import APIStatusError, RateLimitError

from app.ai import llm as llm_mod
from app.ai.llm import LLM, Cooldowns, available_llms, reset_clients, seconds_until_daily_reset

MODELS = [
    "gemini-3.8-flash",
    "gemini-3-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.1-pro",
    "gemma-4-31b-it",
    "gemini-3.1-flash-tts",
]
REQ = httpx.Request("POST", "https://gemini.test")


def rate_limited(daily: bool):
    text = "Quota exceeded for metric: generate_content_free_tier_requests, " + (
        "limit: 20, per day" if daily else "limit: 5, per minute. retryDelay: '30s'"
    )
    return RateLimitError(text, response=httpx.Response(429, request=REQ), body=None)


def overloaded():
    return APIStatusError(
        "The model is overloaded.", response=httpx.Response(503, request=REQ), body=None
    )


class FakeGemini:
    """Answers {"ok": model}; a model can be told to fail with an error, every time."""

    def __init__(self, failing=None):
        self.failing = failing or {}
        self.calls: list[str] = []
        self.models = self
        self.chat = self
        self.completions = self

    def list(self):
        return [type("M", (), {"id": f"models/{m}"}) for m in MODELS]

    def create(self, **args):
        self.calls.append(args["model"])
        if args["model"] in self.failing:
            raise self.failing[args["model"]]()
        msg = type("Msg", (), {"content": f'{{"ok": "{args["model"]}"}}'})
        return type("R", (), {"choices": [type("C", (), {"message": msg})]})


@pytest.fixture
def gemini(monkeypatch):
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)  # no real waiting in tests

    def make(failing=None):
        client = LLM("Google Gemini (recommended)", "test-key")
        client.client = FakeGemini(failing)
        return client

    return make


def test_flash_lite_first_for_everyday_work_full_flash_first_for_quality(gemini):
    client = gemini()
    assert client._ranked()[:2] == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    assert client._ranked(quality=True)[:2] == ["gemini-3.8-flash", "gemini-3-flash"]
    assert not any(x in client._ranked() for x in ("gemma-4-31b-it", "gemini-3.1-flash-tts"))


def test_the_school_can_set_its_own_order(gemini, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "gemini_models", "gemini-3-flash, gemini-3.1-flash-lite")
    assert gemini()._ranked()[:2] == ["gemini-3-flash", "gemini-3.1-flash-lite"]


def test_a_model_out_of_daily_quota_is_skipped_by_every_later_request(gemini):
    client = gemini({"gemini-3.5-flash-lite": lambda: rate_limited(daily=True)})
    assert client.json_chat("s", "u") == {"ok": "gemini-3.1-flash-lite"}
    assert client.json_chat("s", "u") == {"ok": "gemini-3.1-flash-lite"}
    assert client.client.calls.count("gemini-3.5-flash-lite") == 1  # tried once, then remembered
    assert client.dead.resting()["gemini-3.5-flash-lite"] > 60  # resting until the daily reset


def test_a_per_minute_limit_rests_the_model_about_a_minute(gemini):
    client = gemini({"gemini-3.5-flash-lite": lambda: rate_limited(daily=False)})
    assert client.json_chat("s", "u") == {"ok": "gemini-3.1-flash-lite"}
    assert 30 <= client.dead.resting()["gemini-3.5-flash-lite"] <= 70


def test_overloaded_503_switches_straight_away(gemini):
    client = gemini({"gemini-3.5-flash-lite": overloaded})
    assert client.json_chat("s", "u") == {"ok": "gemini-3.1-flash-lite"}
    assert client.client.calls == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]  # no retries


def test_reading_pages_uses_the_strongest_model(gemini):
    client = gemini()
    assert client.json_chat("s", "u", image_jpeg=b"\xff\xd8\xff") == {"ok": "gemini-3.8-flash"}


def test_quality_falls_back_to_lite_when_flash_is_used_up(gemini):
    daily = lambda: rate_limited(daily=True)  # noqa: E731
    client = gemini({"gemini-3.8-flash": daily, "gemini-3-flash": daily})
    assert client.json_chat("s", "u", quality=True) == {"ok": "gemini-3.5-flash-lite"}


def test_pacing_moves_on_instead_of_exceeding_the_per_minute_limit(gemini):
    client = gemini()
    answers = [client.json_chat("s", "u")["ok"] for _ in range(17)]
    assert answers[:15] == ["gemini-3.5-flash-lite"] * 15  # its 15 requests a minute
    assert set(answers[15:]) == {"gemini-3.1-flash-lite"}  # then the next model, no 429s


def test_rests_end_by_themselves():
    rests = Cooldowns()
    rests.add("m", 0.05)
    assert "m" in rests
    import time

    time.sleep(0.1)
    assert "m" not in rests


def test_the_daily_reset_is_within_a_day():
    assert 60 <= seconds_until_daily_reset() <= 25 * 3600


def test_one_shared_client_per_provider(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "gemini_api_key", "k1")
    monkeypatch.setattr(settings, "groq_api_key", "")
    reset_clients()
    first, second = available_llms(), available_llms()
    assert len(first) == 1 and first[0] is second[0]
    reset_clients()


# ------------------------------------------------------------------ busy servers, aliases, Groq
class Clock:
    """Fake time: sleeping moves the clock, so rests end without real waiting."""

    def __init__(self):
        self.now = 1_000_000.0
        self.slept = 0.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.slept += seconds


@pytest.fixture
def clocked(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(llm_mod, "time", clock)

    def make(failing=None):
        client = LLM("Google Gemini (recommended)", "test-key")
        client.client = FakeGemini(failing)
        return client, clock

    return make


def test_duplicate_latest_names_are_skipped(gemini):
    assert not any("latest" in m for m in gemini()._ranked())


def test_when_every_model_is_busy_it_waits_and_then_succeeds(clocked):
    busy_until = 1_000_000.0 + 40  # Google's servers are overloaded for 40 seconds

    def busy():
        if clock.now < busy_until:
            return overloaded()
        return None

    class Flaky(FakeGemini):
        def create(self, **args):
            if (error := busy()) is not None:
                self.calls.append(args["model"])
                raise error
            return super().create(**args)

    client, clock = clocked()
    client.client = Flaky()
    assert client.json_chat("s", "u") == {"ok": "gemini-3.5-flash-lite"}
    assert 30 <= clock.slept <= 120  # it waited for the servers instead of giving up


def test_busy_for_too_long_gives_a_clear_message(clocked):
    client, clock = clocked({m: overloaded for m in MODELS})
    with pytest.raises(llm_mod.QuotaExhausted, match="busy or used up right now"):
        client.json_chat("s", "u")
    assert clock.slept <= llm_mod.BUSY_MAX_WAIT + 1


def test_a_model_without_a_free_tier_rests_until_the_daily_reset(gemini):
    no_free_tier = lambda: RateLimitError(  # noqa: E731
        "Quota exceeded for this model.", response=httpx.Response(429, request=REQ), body=None
    )
    client = gemini({"gemini-3.5-flash-lite": no_free_tier})
    assert client.json_chat("s", "u") == {"ok": "gemini-3.1-flash-lite"}
    assert client.dead.resting()["gemini-3.5-flash-lite"] > 600  # not retried today


def test_a_hung_request_switches_model(gemini):
    from openai import APITimeoutError

    client = gemini({"gemini-3.5-flash-lite": lambda: APITimeoutError(request=REQ)})
    assert client.json_chat("s", "u") == {"ok": "gemini-3.1-flash-lite"}
    assert client.client.calls.count("gemini-3.5-flash-lite") == 1


def test_groq_is_skipped_for_requests_too_large_for_its_free_tier(monkeypatch):
    class Gemini:
        name, cfg = "Google Gemini (recommended)", {}

        def json_chat(self, *a, **k):
            raise llm_mod.QuotaExhausted("Google's free AI models are all busy right now.")

    class Groq:
        name, cfg = "Groq (Llama)", {"max_request_tokens": 6000}
        calls = 0

        def json_chat(self, *a, **k):
            Groq.calls += 1
            return {"ok": "groq"}

    monkeypatch.setattr(llm_mod, "available_llms", lambda: [Gemini(), Groq()])
    with pytest.raises(llm_mod.QuotaExhausted, match="busy"):
        llm_mod.ask_json("system", "book passage " * 3000)  # ~13,000 tokens
    assert Groq.calls == 0
    assert llm_mod.ask_json("system", "a short question") == {"ok": "groq"}
