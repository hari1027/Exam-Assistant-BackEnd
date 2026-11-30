"""Free-tier LLM client: Gemini first, Groq as backup.

Ported from the PDF translator project. It never relies on a fixed model name:
it asks each provider which models exist, ranks them, and switches model when
one is retired, out of free quota or failing. Every call returns parsed JSON.
"""

import base64
import json
import logging
import re
import threading
import time
from collections import deque
from datetime import UTC, datetime, timedelta

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    BadRequestError,
    NotFoundError,
    OpenAI,
    RateLimitError,
)

log = logging.getLogger("exam_assistant.ai")
if not log.handlers:  # timings show up in the terminal running streamlit
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)

MAX_WAIT = 40  # never sit on one model's rate limit longer than this; switch instead
PACE_MAX_WAIT = 20  # pacing: wait up to this long for a model's per-minute slot, else switch
REST_RATE_LIMIT = 65  # a model that hit its per-minute limit rests this long (seconds)
REST_OVERLOADED = 30  # a model that answered 503 "overloaded" rests this long
BUSY_MAX_WAIT = 180  # when EVERY model is briefly resting (busy servers), wait up to this long
SHORT_REST = 600  # rests up to this long are "busy" (worth waiting for), longer ones are quota
REQUEST_TIMEOUT = 75  # seconds; answers normally take 8-30 s, a hung request is given up
REST_UNUSABLE = 24 * 3600  # retired / unsupported models: retried after a day


def seconds_until_daily_reset() -> float:
    """Free-tier daily quotas reset at midnight Pacific time (about 1:30 PM in India)."""
    try:
        from zoneinfo import ZoneInfo

        now = datetime.now(ZoneInfo("America/Los_Angeles"))
    except Exception:  # no time-zone data (e.g. Windows without tzdata): Pacific Standard
        now = datetime.now(UTC) - timedelta(hours=8)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=5, microsecond=0)
    return max(60.0, (tomorrow - now).total_seconds())


class Cooldowns:
    """Models resting until a time: "in" is true only while the rest lasts, so an
    exhausted model is skipped by every later request until its quota comes back."""

    def __init__(self):
        self._until: dict[str, float] = {}
        self._lock = threading.Lock()

    def add(self, model: str, seconds: float = REST_UNUSABLE) -> None:
        with self._lock:
            self._until[model] = max(self._until.get(model, 0.0), time.time() + seconds)

    def __contains__(self, model: object) -> bool:
        with self._lock:
            until = self._until.get(str(model))
            if until is None:
                return False
            if until <= time.time():
                del self._until[str(model)]
                return False
            return True

    def resting(self) -> dict[str, float]:
        """Model -> seconds of rest left (for logs and tests)."""
        now = time.time()
        with self._lock:
            return {m: round(u - now) for m, u in self._until.items() if u > now}


class QuotaExhausted(RuntimeError):
    """Daily free quota is used up: retrying is pointless, use the backup provider."""


PROVIDERS = {
    "Google Gemini (recommended)": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "default_model": "auto",  # pick the best model that exists right now
        "secret": "GEMINI_API_KEY",
        "family": "gemini",
        "exclude": [
            "latest",  # "gemini-flash-latest" etc. are other names for listed models
            "image",
            "tts",
            "live",
            "embed",
            "audio",
            "vision",
            "learnlm",
            "gemma",
            "aqa",
            "imagen",
            "veo",
            "robotics",
            "computer-use",
            "native",
            "nano",
        ],
        "vision_same_model": True,  # Gemini Flash reads images itself
        "fast_mode": {"reasoning_effort": "low"},  # less "thinking" = much faster
        "key_page": "https://aistudio.google.com/apikey",
    },
    "Groq (Llama)": {
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "auto",
        "secret": "GROQ_API_KEY",
        "family": "groq",
        # good multilingual models, best first (any of them may be retired later)
        "favourites": [
            "openai/gpt-oss-120b",
            "moonshotai/kimi-k2-instruct-0905",
            "moonshotai/kimi-k2-instruct",
            "llama-3.3-70b-versatile",
            "qwen/qwen3-32b",
            "openai/gpt-oss-20b",
        ],
        "exclude": [
            "whisper",
            "guard",
            "tts",
            "playai",
            "orpheus",
            "compound",
            "prompt",
            "safeguard",
            "distil",
            "allam",
            "8b",
            "instant",
        ],
        "vision_same_model": False,
        "vision_hints": [
            "vision",
            "llama-4",
            "scout",
            "maverick",
            "-vl",
            "vl-",
            "llava",
            "pixtral",
            "gemma-3",
        ],
        "fast_mode": {"reasoning_effort": "low"},  # dropped automatically if unsupported
        "key_page": "https://console.groq.com/keys",
        # Groq's free tier allows about 8,000 tokens a minute: larger requests (writing
        # paper questions with book passages, ~13,000) can only fail there, so skip them.
        "max_request_tokens": 6000,
    },
}


class LLM:
    """JSON chat with automatic model discovery, quota-aware model switching,
    rate-limit waits and JSON repair. Never relies on a fixed model name."""

    def __init__(self, provider: str, api_key: str, model: str = "auto"):
        self.name = provider
        self.cfg = PROVIDERS[provider]
        # max_retries=0: we handle retries ourselves (the SDK's hidden retries add up)
        self.client = OpenAI(
            api_key=api_key, base_url=self.cfg["base_url"], max_retries=0, timeout=REQUEST_TIMEOUT
        )
        self.extra = dict(self.cfg["fast_mode"])
        self.on_wait = lambda msg: None  # the app shows waits on the loading screen
        self.model = None if (model or "auto").lower() == "auto" else model
        self.vision_model = None
        # Shared by every request (one client per provider): exhausted models stay resting.
        self.dead, self.vision_dead, self.ok = Cooldowns(), Cooldowns(), set()
        self._calls: dict[str, deque] = {}  # model -> times of its recent requests (pacing)
        self.last_problem = ""
        self._pace_lock = threading.Lock()
        self.no_json_mode = set()  # models whose strict JSON mode keeps failing
        self._ids = None

    # ---------------------------------------------------------- model choice
    def _model_ids(self) -> list[str]:
        if self._ids is None:
            self._ids = [m.id.removeprefix("models/") for m in self.client.models.list()]
            log.info(f"{self.name}: {len(self._ids)} models available")
            try:
                log.info(f"{self.name}: order for questions: {', '.join(self._ranked()[:10])}")
                log.info(
                    f"{self.name}: order for sample papers and review: "
                    f"{', '.join(self._ranked(quality=True)[:6])}"
                )
            except Exception:  # logging only
                pass
        return self._ids

    def _ranked(self, quality: bool = False) -> list[str]:
        """Models in the order to try them. Gemini: Flash Lite first (on the free tier it
        allows about 25x more requests a day than full Flash); with quality=True (reading
        sample papers, the final review) full Flash first. GEMINI_MODELS overrides both."""
        ids = [i for i in self._model_ids() if not any(x in i.lower() for x in self.cfg["exclude"])]
        if self.cfg["family"] == "gemini":

            def key(i: str):
                low = i.lower()
                m = re.search(r"gemini-(\d+(?:\.\d+)?)", low)
                version = float(m.group(1)) if m else (99.0 if "latest" in low else 0.0)
                if "flash" in low:
                    lite = "lite" in low
                    tier = (1 if lite else 0) if quality else (0 if lite else 1)
                else:
                    tier = 2 if "pro" in low else 3
                unstable = any(t in low for t in ("preview", "exp", "-0", "-1"))
                return (tier, unstable, -version, low)

            ranked = sorted((i for i in ids if "gemini" in i.lower()), key=key)
            from app.core.config import settings

            wanted = [w.strip().lower() for w in settings.gemini_models.split(",") if w.strip()]
            if wanted:  # the school's own order, by name or the start of a name
                first = []
                for w in wanted:
                    first += [i for i in ranked if i.lower().startswith(w) and i not in first]
                ranked = first + [i for i in ranked if i not in first]
            return ranked
        fav = [f for f in self.cfg.get("favourites", []) if f in ids]
        return fav + sorted(i for i in ids if i not in fav)

    def _text_model(self, quality: bool = False) -> str:
        if self.model is not None and self.model not in self.dead:  # a fixed model was asked for
            return self.model
        choices = [i for i in self._ranked(quality) if i not in self.dead]
        if not choices:
            raise QuotaExhausted("no working model is left on this provider (all are resting)")
        return choices[0]

    def _rpm(self, model: str) -> int:
        """The free tier's requests per minute, roughly, by kind of model."""
        low = model.lower()
        if self.cfg["family"] != "gemini":
            return 30
        if "gemma" in low:
            return 30
        return 15 if "lite" in low else 5

    def _pace(self, model: str, vision: bool) -> bool:
        """Keeps each model under its per-minute limit. Waits for a free slot when it is
        close; when the wait would be long and another model is free, rests this one
        and returns False so the caller picks the other model."""
        with self._pace_lock:
            calls = self._calls.setdefault(model, deque())
            now = time.time()
            while calls and now - calls[0] > 60:
                calls.popleft()
            if len(calls) < self._rpm(model):
                calls.append(now)
                return True
            wait = 60 - (now - calls[0]) + 0.5
        others = [i for i in self._ranked() if i not in self.dead and i != model]
        if wait > PACE_MAX_WAIT and others and not vision:
            self.dead.add(model, wait)
            log.info(f"{self.name}: {model} is busy for {wait:.0f}s, using another model")
            return False
        log.info(f"{self.name}: pacing {model}, waiting {wait:.0f}s")
        self.on_wait(f"Keeping within the free-tier limit, waiting {wait:.0f}s...")
        time.sleep(wait)
        with self._pace_lock:
            self._calls[model].append(time.time())
        return True

    def _vision_for(self) -> str:
        if self.cfg["vision_same_model"]:  # Gemini reads pages itself: the strongest model
            return self._text_model(quality=True)
        if self.vision_model is not None and self.vision_model in self.vision_dead:
            self.vision_model = None
        if self.vision_model is None:
            ids = self._model_ids()
            hints = self.cfg.get("vision_hints", [])
            named = [i for i in ids if any(h in i.lower() for h in hints)]
            others = [i for i in self._ranked(quality=True) if i not in named]
            for m in [i for i in named + others if i not in self.vision_dead][:6]:
                if self._accepts_images(m):
                    self.vision_model = m
                    log.info(f"{self.name}: using {m} for reading pages")
                    break
                self.vision_dead.add(m)
            else:
                raise RuntimeError("no vision model is available for reading scanned pages")
        return self.vision_model

    def _accepts_images(self, model: str) -> bool:
        import pymupdf as fitz

        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 16, 16), False)
        pix.set_rect(pix.irect, (255, 255, 255))
        url = "data:image/jpeg;base64," + base64.b64encode(pix.tobytes("jpeg")).decode()
        try:
            self.client.chat.completions.create(
                model=model,
                max_tokens=5,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Reply OK."},
                            {"type": "image_url", "image_url": {"url": url}},
                        ],
                    }
                ],
            )
            return True
        except Exception:
            return False

    def _drop(
        self, model: str, vision: bool, why: str, detail: str = "", seconds: float = REST_UNUSABLE
    ) -> None:
        """Rests a model for a while (until its quota returns, a minute, a day...);
        every request skips it meanwhile and picks another one."""
        if vision and not self.cfg["vision_same_model"]:
            self.vision_dead.add(model, seconds)
            self.vision_model = None
        else:
            self.dead.add(model, seconds)
        log.info(f"{self.name}: {model} {why}, trying another model")
        self.on_wait(f"{model} {why}, switching model...")
        self.last_problem = f"{why}" + (f". Details: {detail}" if detail else "")

    def _pick(self, quality: bool, vision: bool, waited_busy: list[float]) -> str:
        """The model for the next try. When every model is resting only briefly (Google's
        free servers are busy, or per-minute limits), waits for the first one to come
        back, up to BUSY_MAX_WAIT in total, instead of giving up."""
        while True:
            try:
                return self._vision_for() if vision else self._text_model(quality)
            except (QuotaExhausted, RuntimeError):
                rests = (
                    self.vision_dead if vision and not self.cfg["vision_same_model"] else self.dead
                ).resting()
                short = [s for s in rests.values() if 0 < s <= SHORT_REST]
                if not short or waited_busy[0] >= BUSY_MAX_WAIT:
                    raise QuotaExhausted(
                        "Google's free AI models are all busy or used up right now"
                        + (f" ({self.last_problem})" if self.last_problem else "")
                        + ". Please try again in a few minutes."
                    ) from None
                wait = min(min(short) + 1, BUSY_MAX_WAIT - waited_busy[0])
                log.info(f"{self.name}: every model is busy, waiting {wait:.0f}s")
                self.on_wait(f"Google's free AI servers are busy, retrying in {wait:.0f}s...")
                time.sleep(wait)
                waited_busy[0] += wait

    # ---------------------------------------------------------- the call
    def json_chat(
        self, system: str, user: str, image_jpeg: bytes | None = None, quality: bool = False
    ) -> dict:
        vision = image_jpeg is not None
        if vision:
            b64 = base64.b64encode(image_jpeg).decode()
            content = [
                {"type": "text", "text": user},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ]
        else:
            content = user
        use_json, bad_json, delay, waited, net = True, 0, 5, 0.0, 0
        waited_busy = [0.0]
        for _ in range(60):
            model = self._pick(quality, vision, waited_busy)
            if not self._pace(model, vision):
                continue  # this model is busy for a while: the next loop picks another
            kind = "vision" if vision else "text"
            args = dict(
                model=model,
                temperature=0.2,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": content},
                ],
                **self.extra,
            )
            if use_json and model not in self.no_json_mode:
                args["response_format"] = {"type": "json_object"}
            start = time.time()
            try:
                resp = self.client.chat.completions.create(**args)
                self.ok.add(model)
                log.info(f"{self.name} | {model} | {kind} request: {time.time() - start:.1f}s")
                text = resp.choices[0].message.content or ""
                try:
                    return _parse_json(text)
                except ValueError:
                    bad_json += 1
                    log.info(f"{self.name}: answer was not valid JSON (attempt {bad_json})")
                    if bad_json >= 2:
                        raise  # the pipeline splits the work into smaller parts
                    continue
            except NotFoundError:
                self._drop(model, vision, "is not available (retired or renamed)")
                delay, waited = 5, 0.0
            except BadRequestError as e:
                m = str(e).lower()
                if self.extra and "reasoning" in m:
                    log.info(f"{self.name}: {model} does not accept fast mode, turning it off")
                    self.extra = {}
                elif "json" in m or "failed_generation" in m:
                    # usually a long answer got cut off: retry without strict JSON mode
                    bad_json += 1
                    if model not in self.no_json_mode:
                        log.info(f"{self.name}: JSON mode failed on {model}, using plain mode")
                        self.no_json_mode.add(model)
                    if bad_json >= 2:
                        raise ValueError("answer was cut off (too much text in one request)") from e
                elif any(
                    k in m
                    for k in (
                        "decommission",
                        "deprecat",
                        "not supported",
                        "does not support",
                        "no longer",
                        "image",
                    )
                ):
                    self._drop(model, vision, "cannot be used")
                    delay, waited = 5, 0.0
                else:
                    raise
            except RateLimitError as e:
                msg = str(e)
                wait = _suggested_wait(msg) or delay
                fresh = model not in self.ok  # failed on its very first request
                if _is_daily_quota(msg) or fresh or waited + wait > MAX_WAIT:
                    per_minute = _is_per_minute(msg)
                    # Refused on its very first request, and not a per-minute limit: this model
                    # has no free tier (0 / 0 on the dashboard) - don't try it again today.
                    daily = _is_daily_quota(msg) or (fresh and not per_minute)
                    why = (
                        "has no free quota left today" if daily else "keeps hitting the rate limit"
                    )
                    # Daily quota: rest until Google's reset; per-minute limit: rest a minute.
                    rest = seconds_until_daily_reset() if daily else max(REST_RATE_LIMIT, wait)
                    self._drop(model, vision, why, _short(msg), seconds=rest)
                    delay, waited = 5, 0.0
                    continue
                log.info(f"{self.name}: rate limited, waiting {wait:.0f}s")
                self.on_wait(f"Free-tier limit reached, waiting {wait:.0f}s...")
                time.sleep(wait)
                waited += wait
                delay = min(delay * 2, 30)
            except APITimeoutError:
                # The model hung (no answer in REQUEST_TIMEOUT): rest it, use another one.
                self._drop(model, vision, "did not answer in time", seconds=REST_OVERLOADED)
            except APIConnectionError:
                net += 1
                log.info(f"{self.name}: network problem, retrying")
                if net >= 3:
                    raise
                time.sleep(3)
            except APIStatusError as e:
                if e.status_code >= 500:
                    # 503 = overloaded right now: rest it briefly and switch straight away;
                    # if every model is busy, _pick waits for the first to come back.
                    self._drop(
                        model,
                        vision,
                        f"is overloaded (error {e.status_code})",
                        seconds=REST_OVERLOADED,
                    )
                    continue
                raise
        raise RuntimeError("Too many failed attempts. Wait a minute and try again.")

    def stream_text(self, system: str, user: str, quality: bool = False):
        """Yields the answer piece by piece as the model writes it (plain text, no JSON).

        Model problems before the first piece (retired, out of quota, rate limited)
        switch to another model, as json_chat does. After text has started, an
        error is raised: half an answer can't be continued on another model."""
        started = False
        waited_busy = [0.0]
        for _ in range(30):
            model = self._pick(quality, False, waited_busy)
            if not self._pace(model, False):
                continue
            try:
                stream = self.client.chat.completions.create(
                    model=model,
                    temperature=0.3,
                    stream=True,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    **self.extra,
                )
                for chunk in stream:
                    piece = chunk.choices[0].delta.content if chunk.choices else None
                    if piece:
                        started = True
                        yield piece
                self.ok.add(model)
                log.info(f"{self.name} | {model} | streamed answer")
                return
            except NotFoundError:
                if started:
                    raise
                self._drop(model, False, "is not available (retired or renamed)")
            except BadRequestError as e:
                if started:
                    raise
                if self.extra and "reasoning" in str(e).lower():
                    self.extra = {}
                    continue
                raise
            except RateLimitError as e:
                if started:
                    raise
                daily = _is_daily_quota(str(e))
                why = "has no free quota left today" if daily else "is rate limited"
                rest = seconds_until_daily_reset() if daily else REST_RATE_LIMIT
                self._drop(model, False, why, _short(str(e)), seconds=rest)
            except APIStatusError as e:
                if started or e.status_code < 500:
                    raise
                self._drop(
                    model, False, f"is overloaded (error {e.status_code})", seconds=REST_OVERLOADED
                )
        raise QuotaExhausted("Too many failed attempts to start an answer.")


def _is_per_minute(msg: str) -> bool:
    m = msg.lower().replace(" ", "")
    return any(k in m for k in ("perminute", "per_minute", "requestsperminute", "rpm", "tpm"))


def _is_daily_quota(msg: str) -> bool:
    m = msg.lower().replace(" ", "")
    if re.search(r"limit\W*0\b", m):  # "limit: 0" = this model has no free quota at all
        return True
    return any(
        k in m
        for k in ("perday", "per_day", "requestsperday", "daily", "rpd", "tokensperday", "tpd")
    )


def _short(msg: str) -> str:
    """The provider's own explanation, without the long JSON around it."""
    m = re.search(r"['\"]message['\"]\s*:\s*['\"](.+?)['\"]\s*[,}]", msg, re.S)
    text = (m.group(1) if m else msg).replace("\\n", " ").strip()
    return text[:220] + ("..." if len(text) > 220 else "")


def _suggested_wait(msg: str) -> float | None:
    """Gemini says retryDelay: '37s'; Groq says 'try again in 7.5s'."""
    for pat in (r"retry[_ ]?delay\W*(\d+(?:\.\d+)?)s", r"try again in (?:(\d+)m)?(\d+(?:\.\d+)?)s"):
        m = re.search(pat, msg, re.I)
        if m:
            nums = [g for g in m.groups() if g]
            secs = float(nums[-1]) + (float(nums[0]) * 60 if len(nums) == 2 else 0)
            return min(secs + 1, 60)
    return None


def _parse_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            return json.loads(match.group(0))
        raise ValueError("Model did not return valid JSON") from None


_CLIENTS: dict[tuple[str, str], "LLM"] = {}
_CLIENTS_LOCK = threading.Lock()


def estimated_tokens(*texts: str) -> int:
    """A rough token count: about 4 bytes of UTF-8 per token (Tamil letters take 3 bytes,
    so Tamil text counts as more tokens per letter, as it does for the models)."""
    return sum(len(t.encode("utf-8")) for t in texts if t) // 4


def _too_big_for(llm: "LLM", *texts: str) -> bool:
    limit = llm.cfg.get("max_request_tokens")
    if limit and estimated_tokens(*texts) > limit:
        log.info(f"{llm.name}: skipped, the request is too large for its free tier")
        return True
    return False


def available_llms() -> list["LLM"]:
    """One SHARED client per provider whose API key is set, Gemini first. Shared, so that
    a model found exhausted by one request stays resting for every later request."""
    from app.core.config import settings

    keys = {
        "Google Gemini (recommended)": settings.gemini_api_key,
        "Groq (Llama)": settings.groq_api_key,
    }
    out = []
    with _CLIENTS_LOCK:
        for name, key in keys.items():
            if not key:
                continue
            if (name, key) not in _CLIENTS:
                _CLIENTS[(name, key)] = LLM(name, key, "auto")
            out.append(_CLIENTS[(name, key)])
    return out


def reset_clients() -> None:
    """Forgets the shared clients (tests; or after changing keys)."""
    with _CLIENTS_LOCK:
        _CLIENTS.clear()


def ask_json(
    system: str, user: str, image_jpeg: bytes | None = None, quality: bool = False
) -> dict:
    """Tries each configured provider in turn until one answers. quality=True prefers the
    strongest models (reading sample papers, the final review); otherwise the models with
    the most free quota come first."""
    clients = available_llms()
    if not clients:
        raise QuotaExhausted("No AI provider is configured. Add GEMINI_API_KEY to backend/.env.")
    last: Exception | None = None
    for llm in clients:
        if last is not None and _too_big_for(llm, system, user):
            continue  # keep Gemini's error: it explains what actually happened
        try:
            return llm.json_chat(system, user, image_jpeg, quality=quality)
        except QuotaExhausted as exc:
            last = exc
        except Exception as exc:  # network, provider error: try the next provider
            log.info(f"{llm.name} failed: {exc}")
            last = exc
    raise QuotaExhausted(
        str(last) if isinstance(last, QuotaExhausted) else f"The AI could not answer: {last}"
    )


def stream_text(system: str, user: str):
    """Streams an answer from the first provider that can start one."""
    clients = available_llms()
    if not clients:
        raise QuotaExhausted("No AI provider is configured. Add GEMINI_API_KEY to backend/.env.")
    last: Exception | None = None
    for llm in clients:
        if last is not None and _too_big_for(llm, system, user):
            continue
        started = False
        try:
            for piece in llm.stream_text(system, user):
                started = True
                yield piece
            return
        except Exception as exc:
            if started:
                raise  # the answer was already appearing: don't restart it elsewhere
            log.info(f"{llm.name} could not start an answer: {exc}")
            last = exc
    raise QuotaExhausted(f"Every AI provider failed. Last error: {last}")


def as_object(data, list_key: str) -> dict:
    """AI answers don't always have the shape asked for. This accepts:
    - the object asked for: {"questions": [...]}
    - a bare list: [...]                       -> {"questions": [...]}
    - the list under another name: {"items": [...]} -> {"questions": [...]}
    - a list wrapped in a list: [{"questions": [...]}]
    and always returns a dict whose list_key holds only objects (dicts)."""
    if isinstance(data, list):
        if len(data) == 1 and isinstance(data[0], dict) and isinstance(data[0].get(list_key), list):
            data = data[0]
        else:
            data = {list_key: data}
    if not isinstance(data, dict):
        return {list_key: []}
    items = data.get(list_key)
    if not isinstance(items, list):
        items = next(
            (
                v
                for v in data.values()
                if isinstance(v, list) and v and all(isinstance(x, dict) for x in v)
            ),
            [],
        )
    return {**data, list_key: [x for x in items if isinstance(x, dict)]}
