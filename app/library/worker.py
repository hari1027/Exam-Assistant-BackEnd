"""The background worker: runs long jobs (reading textbooks) one at a time.

Jobs live in the database, so they survive a restart: a job that was running
when the server stopped is picked up again (up to 3 attempts).
"""

import logging
import threading
import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from app.core.config import settings
from app.core.database import platform_session
from app.models import Job, Textbook

log = logging.getLogger("exam_assistant.worker")
MAX_ATTEMPTS = 3


def _handlers():
    """Each handler takes (payload, progress) and returns a summary message."""
    from app.library.ingest import ingest_textbook, redetect_chapters, reindex_textbook
    from app.papers.generate import generate_paper_job

    def book(fn):
        return lambda payload, progress: fn(uuid.UUID(payload["textbook_id"]), progress)

    return {
        "ingest_textbook": book(ingest_textbook),
        "reindex_textbook": book(reindex_textbook),
        "redetect_chapters": book(redetect_chapters),
        "generate_paper": generate_paper_job,
    }


def enqueue(db, kind: str, payload: dict, school_id=None) -> Job:
    job = Job(kind=kind, payload=payload, school_id=school_id)
    db.add(job)
    return job


def _claim() -> uuid.UUID | None:
    with platform_session() as db:
        job = db.scalar(
            select(Job)
            .where(Job.status == "queued")
            .order_by(Job.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if job is None:
            return None
        job.status, job.started_at = "running", datetime.now(UTC)
        job.attempts += 1
        db.commit()
        return job.id


def _finish(job_id, status: str, message: str) -> None:
    with platform_session() as db:
        job = db.get(Job, job_id)
        job.status, job.message = status, message[:2000]
        job.progress = 100 if status == "done" else job.progress
        job.finished_at = datetime.now(UTC)
        db.commit()


def run_job(job_id: uuid.UUID) -> None:
    with platform_session() as db:
        job = db.get(Job, job_id)
        kind, payload = job.kind, dict(job.payload)
    handler = _handlers().get(kind)
    if handler is None:
        _finish(job_id, "failed", f"Unknown job type {kind}")
        return

    def progress(percent: int, message: str) -> None:
        with platform_session() as db:
            j = db.get(Job, job_id)
            j.progress, j.message = percent, message
            db.commit()

    try:
        log.info("job %s: %s %s", job_id, kind, payload)
        _finish(job_id, "done", handler(payload, progress))
    except Exception as exc:
        log.exception("job %s failed", job_id)
        message = f"{type(exc).__name__}: {exc}"
        _finish(job_id, "failed", message)
        _mark_failed(kind, payload, message)


def _mark_failed(kind: str, payload: dict, message: str) -> None:
    """Shows the failure on the thing the job was working on."""
    with platform_session() as db:
        if "textbook_id" in payload and (
            book := db.get(Textbook, uuid.UUID(payload["textbook_id"]))
        ):
            book.status, book.message = "failed", f"Could not read the book: {message}"[:500]
        if "paper_id" in payload:
            from app.models import QuestionPaper

            if paper := db.get(QuestionPaper, uuid.UUID(payload["paper_id"])):
                paper.status, paper.message = "draft", f"Generating stopped: {message}"[:500]
        db.commit()


def run_pending_jobs() -> int:
    """Runs every queued job now (the worker loop, and tests, call this)."""
    done = 0
    while (job_id := _claim()) is not None:
        run_job(job_id)
        done += 1
    return done


def _recover_interrupted() -> None:
    with platform_session() as db:
        for job in db.scalars(select(Job).where(Job.status == "running")):
            job.status = "queued" if job.attempts < MAX_ATTEMPTS else "failed"
            job.message = (
                "Restarted after the server stopped."
                if job.status == "queued"
                else "Stopped too many times."
            )
        db.commit()


_stop = threading.Event()


def _loop() -> None:
    _recover_interrupted()
    while not _stop.is_set():
        try:
            run_pending_jobs()
        except Exception:
            log.exception("worker loop error")
        _stop.wait(settings.worker_poll_seconds)


def start_worker() -> threading.Thread | None:
    if not settings.worker_enabled:
        return None
    thread = threading.Thread(target=_loop, name="job-worker", daemon=True)
    thread.start()
    log.info("background worker started")
    return thread


def stop_worker() -> None:
    _stop.set()
