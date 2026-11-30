"""Reading a textbook into the library: PDF -> page texts -> chapters -> passages -> vectors.

Runs inside the background worker. Progress is saved as it goes, so the
library screen can show "Reading page 45 of 180". Page texts are kept in
storage, so detecting chapters again later doesn't re-read the PDF.
"""

import json
import logging
import uuid
from collections.abc import Callable

import pymupdf as fitz
from sqlalchemy import delete

from app.core.database import platform_session
from app.library import vectors
from app.library.chapters import detect
from app.library.chunking import chunk_chapter_with_exercises
from app.library.embeddings import get_embedder
from app.library.reader import read_page
from app.library.storage import get_storage
from app.models import Chapter, Textbook

log = logging.getLogger("exam_assistant.library")
Progress = Callable[[int, str], None]


def pages_key(textbook_id) -> str:
    return f"library/{textbook_id}/pages.json"


def load_pages(textbook_id) -> tuple[list[str], list[list]]:
    """The saved page texts and bookmarks. (Older uploads saved just the pages.)"""
    data = json.loads(get_storage().get(pages_key(textbook_id)))
    if isinstance(data, list):
        return data, []
    return data.get("pages", []), data.get("toc", [])


def _save_chapters(textbook_id, pages: list[str], toc: list[list]) -> tuple[int, str]:
    chapters, how = detect(toc, pages)
    log.info("textbook %s: %d chapters from the %s", textbook_id, len(chapters), how)
    with platform_session() as db:
        db.execute(delete(Chapter).where(Chapter.textbook_id == textbook_id))
        for ch in chapters:
            db.add(
                Chapter(
                    textbook_id=textbook_id,
                    number=ch.number,
                    title=ch.title,
                    start_page=ch.start_page,
                    end_page=ch.end_page,
                )
            )
        db.commit()
    return len(chapters), how


def _update(textbook_id, **fields) -> None:
    with platform_session() as db:
        book = db.get(Textbook, textbook_id)
        for key, value in fields.items():
            setattr(book, key, value)
        db.commit()


def ingest_textbook(textbook_id: uuid.UUID, progress: Progress) -> str:
    storage = get_storage()
    with platform_session() as db:
        book = db.get(Textbook, textbook_id)
        storage_key = book.storage_key
    _update(textbook_id, status="processing", progress=1, message="Opening the PDF...")

    doc = fitz.open(stream=storage.get(storage_key), filetype="pdf")
    total = len(doc)
    pages, methods = [], []
    for n, page in enumerate(doc):
        fonts = [f[3] for f in doc.get_page_fonts(n)]
        text, method = read_page(page, fonts)
        pages.append(text)
        methods.append(method)
        if n % 5 == 0 or n == total - 1:
            percent = 2 + int(58 * (n + 1) / total)
            progress(percent, f"Reading page {n + 1} of {total}")
            _update(textbook_id, progress=percent, message=f"Reading page {n + 1} of {total}")
    toc = doc.get_toc(simple=True)
    doc.close()
    ocr_pages = sum(m in ("tesseract", "vision") for m in methods)
    storage.put(pages_key(textbook_id), json.dumps(pages).encode(), "application/json")

    chapters, how = detect(toc, pages)
    with platform_session() as db:
        db.execute(delete(Chapter).where(Chapter.textbook_id == textbook_id))
        for ch in chapters:
            db.add(
                Chapter(
                    textbook_id=textbook_id,
                    number=ch.number,
                    title=ch.title,
                    start_page=ch.start_page,
                    end_page=ch.end_page,
                )
            )
        book = db.get(Textbook, textbook_id)
        book.page_count, book.ocr_pages = total, ocr_pages
        db.commit()

    passages = index_textbook(textbook_id, pages, progress)
    unreadable = methods.count("none")
    summary = (
        f"Read {total} pages ({ocr_pages} with OCR). Found {len(chapters)} chapters "
        f"from the {how}. {passages} passages ready for search."
    )
    if unreadable:
        summary += f" {unreadable} pages had no readable text (pictures or blank pages)."
    _update(textbook_id, status="ready", progress=100, message=summary)
    return summary


def index_textbook(textbook_id: uuid.UUID, pages: list[str], progress: Progress) -> int:
    """Chunks every chapter, embeds the passages and replaces them in Qdrant."""
    with platform_session() as db:
        book = db.get(Textbook, textbook_id)
        meta = {"standard": book.standard, "subject": book.subject, "term": book.term}
        chapters = [(c.id, c.number, c.title, c.start_page, c.end_page) for c in book.chapters]

    passages: list[vectors.Passage] = []
    per_chapter: dict = {}
    for chapter_id, number, title, start, end in chapters:
        chapter_pages = [(p, pages[p - 1]) for p in range(start, min(end, len(pages)) + 1)]
        chunks = chunk_chapter_with_exercises(chapter_pages)
        per_chapter[chapter_id] = (len(chunks), sum(c.kind == "exercise" for c in chunks))
        passages += [
            vectors.Passage(
                text=c.text,
                textbook_id=str(textbook_id),
                chapter_id=str(chapter_id),
                chapter_number=number,
                chapter_title=title,
                page=c.page,
                kind=c.kind,
                **meta,
            )
            for c in chunks
        ]

    _update(textbook_id, progress=62, message=f"Preparing {len(passages)} passages for search...")
    embedder = get_embedder()
    vecs: list[list[float]] = []
    batch = 64
    for start in range(0, len(passages), batch):
        part = passages[start : start + batch]
        vecs += embedder.passages([f"{p.chapter_title}. {p.text}" for p in part])
        percent = 62 + int(33 * min(len(passages), start + batch) / max(1, len(passages)))
        progress(percent, f"Preparing passages for search ({len(vecs)} of {len(passages)})")
        _update(
            textbook_id,
            progress=percent,
            message=f"Preparing passages for search ({len(vecs)} of {len(passages)})",
        )

    vectors.replace_textbook(str(textbook_id), passages, vecs)
    with platform_session() as db:
        for chapter in db.get(Textbook, textbook_id).chapters:
            chapter.chunk_count, chapter.exercise_chunk_count = per_chapter.get(chapter.id, (0, 0))
        db.get(Textbook, textbook_id).chunk_count = len(passages)
        db.commit()
    return len(passages)


def reindex_textbook(textbook_id: uuid.UUID, progress: Progress) -> str:
    """After chapters were corrected: re-chunk from the saved page texts."""
    _update(textbook_id, status="processing", progress=60, message="Updating chapters...")
    pages, _ = load_pages(textbook_id)
    count = index_textbook(textbook_id, pages, progress)
    summary = f"Chapters updated. {count} passages ready for search."
    _update(textbook_id, status="ready", progress=100, message=summary)
    return summary


def redetect_chapters(textbook_id: uuid.UUID, progress: Progress) -> str:
    """Finds the chapters again from the saved page text, then re-indexes."""
    _update(textbook_id, status="processing", progress=55, message="Finding the chapters again...")
    pages, toc = load_pages(textbook_id)
    count, how = _save_chapters(textbook_id, pages, toc)
    passages = index_textbook(textbook_id, pages, progress)
    summary = f"Found {count} chapters from the {how}. {passages} passages ready for search."
    _update(textbook_id, status="ready", progress=100, message=summary)
    return summary
