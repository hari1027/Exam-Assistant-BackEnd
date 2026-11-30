"""Master admin: the shared textbook library."""

from typing import Literal
from uuid import UUID, uuid4

import pymupdf as fitz
from fastapi import APIRouter, Form, HTTPException, Query, Request, Response, UploadFile, status
from sqlalchemy import func, or_, select

from app.core.config import settings
from app.core.deps import MasterAdmin, PlatformDb, client_ip
from app.core.pagination import Page, Paging, like, paginate
from app.core.standards import STANDARD_MAX, STANDARD_MIN
from app.library import vectors
from app.library.ingest import load_pages, pages_key
from app.library.page_images import WIDTHS, forget_book
from app.library.page_images import page_image as render_page
from app.library.storage import get_storage
from app.library.worker import enqueue
from app.models import Chapter, Textbook
from app.schemas.library import (
    ChapterOut,
    PageText,
    TextbookDetail,
    TextbookOut,
    TextbookUpdate,
)
from app.services import audit

router = APIRouter(prefix="/admin/library", tags=["textbook library"])


def textbook_out(db, b: Textbook) -> TextbookOut:
    chapters = (
        db.scalar(select(func.count()).select_from(Chapter).where(Chapter.textbook_id == b.id)) or 0
    )
    return TextbookOut(
        id=b.id,
        title=b.title,
        standard=b.standard,
        subject=b.subject,
        term=b.term,
        source_filename=b.source_filename,
        file_size=b.file_size,
        page_count=b.page_count,
        chunk_count=b.chunk_count,
        ocr_pages=b.ocr_pages,
        status=b.status,
        progress=b.progress,
        message=b.message,
        created_at=b.created_at,
        updated_at=b.updated_at,
        chapter_count=chapters,
    )


def chapter_out(c: Chapter) -> ChapterOut:
    return ChapterOut(
        id=c.id,
        number=c.number,
        title=c.title,
        start_page=c.start_page,
        end_page=c.end_page,
        chunk_count=c.chunk_count,
        exercise_chunk_count=c.exercise_chunk_count,
    )


def _book_or_404(db, textbook_id: UUID) -> Textbook:
    book = db.get(Textbook, textbook_id)
    if book is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Textbook not found.")
    return book


def page_image_response(book: Textbook, page: int, width: int) -> Response:
    if not 1 <= page <= book.page_count:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such page.")
    if width not in WIDTHS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"width must be one of {', '.join(map(str, WIDTHS))}.",
        )
    try:
        data = render_page(book.id, book.storage_key, page, width)
    except Exception:
        raise HTTPException(status.HTTP_409_CONFLICT, "This page could not be shown.") from None
    # The browser keeps the picture for an hour; it's private to this signed-in user.
    return Response(
        data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"}
    )


def _detail(db, book: Textbook) -> TextbookDetail:
    return TextbookDetail(
        **textbook_out(db, book).model_dump(), chapters=[chapter_out(c) for c in book.chapters]
    )


def _busy(book: Textbook) -> None:
    if book.status in ("queued", "processing"):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This book is still being read. Wait until it is ready."
        )


@router.get("/textbooks", response_model=Page[TextbookOut])
def list_textbooks(
    _: MasterAdmin,
    db: PlatformDb,
    paging: Paging,
    q: str = "",
    standard: int | None = Query(None, ge=STANDARD_MIN, le=STANDARD_MAX),
    status_: Literal["queued", "processing", "ready", "failed", ""] = Query("", alias="status"),
):
    query = select(Textbook)
    if q.strip():
        pattern = like(q)
        query = query.where(
            or_(
                Textbook.title.ilike(pattern),
                Textbook.subject.ilike(pattern),
                Textbook.source_filename.ilike(pattern),
            )
        )
    if standard:
        query = query.where(Textbook.standard == standard)
    if status_:
        query = query.where(Textbook.status == status_)
    query = query.order_by(Textbook.standard, Textbook.subject, Textbook.term)
    return paginate(db, query, paging, lambda b: textbook_out(db, b))


@router.post("/textbooks", response_model=TextbookOut, status_code=201)
async def upload_textbook(
    admin: MasterAdmin,
    request: Request,
    db: PlatformDb,
    file: UploadFile,
    title: str = Form(min_length=2, max_length=200),
    standard: int = Form(ge=STANDARD_MIN, le=STANDARD_MAX),
    subject: str = Form(min_length=2, max_length=80),
    term: int = Form(0, ge=0, le=3),
):
    limit = settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"The file is larger than {settings.max_upload_mb} MB.",
        )
    if not data.startswith(b"%PDF"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "That file is not a PDF.")
    try:
        with fitz.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    "This PDF is password protected. Upload an unlocked copy.",
                )
            pages = len(doc)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "This PDF could not be opened. It may be damaged.",
        ) from None

    book_id = uuid4()
    key = f"library/{book_id}/source.pdf"
    get_storage().put(key, data, "application/pdf")
    book = Textbook(
        id=book_id,
        title=title.strip(),
        standard=standard,
        subject=subject.strip(),
        term=term,
        source_filename=(file.filename or "textbook.pdf")[:255],
        storage_key=key,
        file_size=len(data),
        page_count=pages,
        message="Waiting to be read...",
        uploaded_by=admin.id,
    )
    db.add(book)
    db.flush()
    enqueue(db, "ingest_textbook", {"textbook_id": str(book.id)})
    audit.record(
        db,
        action="textbook.upload",
        entity_type="textbook",
        entity_id=book.id,
        actor_id=admin.id,
        ip=client_ip(request),
        after={
            "title": book.title,
            "standard": standard,
            "subject": book.subject,
            "term": term,
            "pages": pages,
        },
    )
    db.commit()
    return textbook_out(db, book)


@router.get("/textbooks/{textbook_id}", response_model=TextbookDetail)
def textbook_detail(textbook_id: UUID, _: MasterAdmin, db: PlatformDb):
    return _detail(db, _book_or_404(db, textbook_id))


@router.patch("/textbooks/{textbook_id}", response_model=TextbookDetail)
def update_textbook(
    textbook_id: UUID, body: TextbookUpdate, admin: MasterAdmin, request: Request, db: PlatformDb
):
    book = _book_or_404(db, textbook_id)
    changes = body.model_dump(exclude_none=True)
    before = {k: getattr(book, k) for k in changes}
    for key, value in changes.items():
        setattr(book, key, value.strip() if isinstance(value, str) else value)
    reindex = book.status == "ready" and any(k in changes for k in ("standard", "subject", "term"))
    if reindex:  # the search index stores these too
        book.status, book.message = "queued", "Updating the search index..."
        enqueue(db, "reindex_textbook", {"textbook_id": str(book.id)})
    audit.record(
        db,
        action="textbook.update",
        entity_type="textbook",
        entity_id=book.id,
        actor_id=admin.id,
        before=before,
        after=changes,
        ip=client_ip(request),
    )
    db.commit()
    return _detail(db, book)


@router.get("/textbooks/{textbook_id}/pages/{page}", response_model=PageText)
def page_text(textbook_id: UUID, page: int, _: MasterAdmin, db: PlatformDb):
    """The text read from one page, shown in the page preview."""
    book = _book_or_404(db, textbook_id)
    if not 1 <= page <= book.page_count:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such page.")
    try:
        pages, _ = load_pages(book.id)
    except Exception:
        raise HTTPException(status.HTTP_409_CONFLICT, "This book hasn't been read yet.") from None
    return PageText(page=page, text=pages[page - 1] if page <= len(pages) else "")


@router.get("/textbooks/{textbook_id}/pages/{page}/image")
def page_image(textbook_id: UUID, page: int, _: MasterAdmin, db: PlatformDb, width: int = 800):
    """A picture of one page of the book, rendered from the original PDF."""
    book = _book_or_404(db, textbook_id)
    return page_image_response(book, page, width)


@router.post("/textbooks/{textbook_id}/detect-chapters", response_model=TextbookDetail)
def detect_chapters(textbook_id: UUID, admin: MasterAdmin, request: Request, db: PlatformDb):
    """Finds the chapters again from the text already read (no re-reading or OCR)."""
    book = _book_or_404(db, textbook_id)
    _busy(book)
    book.status, book.message = "queued", "Waiting to find the chapters again..."
    enqueue(db, "redetect_chapters", {"textbook_id": str(book.id)})
    audit.record(
        db,
        action="textbook.detect_chapters",
        entity_type="textbook",
        entity_id=book.id,
        actor_id=admin.id,
        ip=client_ip(request),
    )
    db.commit()
    return _detail(db, book)


@router.post("/textbooks/{textbook_id}/reprocess", response_model=TextbookDetail)
def reprocess(textbook_id: UUID, admin: MasterAdmin, request: Request, db: PlatformDb):
    """Reads the PDF again from the start (chapters are detected again too)."""
    book = _book_or_404(db, textbook_id)
    _busy(book)
    book.status, book.progress, book.message = "queued", 0, "Waiting to be read again..."
    enqueue(db, "ingest_textbook", {"textbook_id": str(book.id)})
    audit.record(
        db,
        action="textbook.reprocess",
        entity_type="textbook",
        entity_id=book.id,
        actor_id=admin.id,
        ip=client_ip(request),
    )
    db.commit()
    return _detail(db, book)


@router.delete("/textbooks/{textbook_id}", status_code=204)
def delete_textbook(textbook_id: UUID, admin: MasterAdmin, request: Request, db: PlatformDb):
    book = _book_or_404(db, textbook_id)
    _busy(book)
    vectors.delete_textbook(str(book.id))
    forget_book(book.id)
    storage = get_storage()
    for key in (book.storage_key, pages_key(book.id)):
        try:
            storage.delete(key)
        except Exception:
            pass
    audit.record(
        db,
        action="textbook.delete",
        entity_type="textbook",
        entity_id=book.id,
        actor_id=admin.id,
        before={"title": book.title},
        ip=client_ip(request),
    )
    db.delete(book)
    db.commit()
