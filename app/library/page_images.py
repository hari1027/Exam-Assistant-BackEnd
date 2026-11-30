"""Pictures of textbook pages, rendered from the original PDF.

A rendered page is saved in storage, so the next request for it is instant.
The PDF itself is kept in memory for the last few books, because rendering
page after page (flicking through the preview) would otherwise download the
whole PDF from storage every time.
"""

from collections import OrderedDict
from threading import Lock

import pymupdf as fitz

from app.library.storage import get_storage

WIDTHS = (800, 1400)  # preview size, and a sharper size for zooming in
_pdfs: OrderedDict[str, bytes] = OrderedDict()
_lock = Lock()
KEEP_BOOKS = 3


def _pdf_bytes(textbook_id: str, storage_key: str) -> bytes:
    with _lock:
        if textbook_id in _pdfs:
            _pdfs.move_to_end(textbook_id)
            return _pdfs[textbook_id]
    data = get_storage().get(storage_key)
    with _lock:
        _pdfs[textbook_id] = data
        while len(_pdfs) > KEEP_BOOKS:
            _pdfs.popitem(last=False)
    return data


def image_key(textbook_id, page: int, width: int) -> str:
    return f"library/{textbook_id}/page-images/{page}-{width}.jpg"


def page_image(textbook_id, storage_key: str, page: int, width: int) -> bytes:
    """A JPEG of one page (1-based), `width` pixels wide."""
    storage = get_storage()
    key = image_key(textbook_id, page, width)
    try:
        return storage.get(key)
    except Exception:
        pass  # not rendered yet
    with fitz.open(stream=_pdf_bytes(str(textbook_id), storage_key), filetype="pdf") as doc:
        pdf_page = doc[page - 1]
        zoom = width / pdf_page.rect.width
        pix = pdf_page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        data = pix.tobytes("jpeg", jpg_quality=82)
    try:
        storage.put(key, data, "image/jpeg")
    except Exception:
        pass  # caching is a bonus; the picture is still returned
    return data


def forget_book(textbook_id) -> None:
    """Drops the cached PDF and rendered pages (after deleting or replacing a book)."""
    with _lock:
        _pdfs.pop(str(textbook_id), None)
    try:
        get_storage().delete_prefix(f"library/{textbook_id}/page-images")
    except Exception:
        pass
