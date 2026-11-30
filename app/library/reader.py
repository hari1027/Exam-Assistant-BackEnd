"""Reading text from each PDF page, with OCR for pages that have no usable text.

Order of preference, cheapest first:
1. The PDF's own text (instant, free) when it is present and not garbled.
2. Tesseract OCR, if it is installed on the machine (free, no API quota).
3. Gemini vision through the AI client (uses free-tier quota).
"""

import re
import shutil
import subprocess
import unicodedata

import pymupdf as fitz

from app.ai.llm import ask_json

LEGACY_FONTS = (
    "bamini",
    "kruti",
    "tscii",
    "vanavil",
    "shree",
    "devlys",
    "walkman",
    "chanakya",
    "amudham",
    "kalaham",
    "mylai",
    "senthamizh",
    "stmzh",
    "karthika",
    "nudi",
    "baraha",
    "aparna",
    "akruti",
    "sun-tommy",
    "kanchi",
)
INDIC = "\u0900-\u0dff"


# ------------------------------------------------------------------ garbled check


def garbled_reason(text: str, font_names: list[str]) -> str | None:
    """Returns why the extracted text is unreliable, or None if it looks fine."""
    for name in font_names:
        if any(legacy in name.lower() for legacy in LEGACY_FONTS):
            return f"uses a legacy non-Unicode font ({name.split('+')[-1]})"

    chars = [c for c in text if not c.isspace()]
    if len(chars) < 20:
        return None
    n = len(chars)

    bad = sum(1 for c in chars if c == "\ufffd" or unicodedata.category(c) in ("Co", "Cn", "Cc"))
    if bad / n > 0.02:
        return "has unreadable characters (missing font encoding)"

    indic = len(re.findall(f"[{INDIC}]", text))
    if indic > 20:
        # Indian scripts glued to Latin letters/symbols inside one word = broken shaping
        mixed = len(re.findall(f"[{INDIC}][A-Za-z\\\\^¦§¤|~`]|[A-Za-z\\\\^¦§¤|~`][{INDIC}]", text))
        # vowel signs can never start a word
        orphan_signs = sum(1 for w in text.split() if unicodedata.category(w[0]) in ("Mn", "Mc"))
        if (mixed + orphan_signs) / max(indic, 1) > 0.02:
            return "has broken Indian-script encoding"

    words = re.findall(r"\S{3,}", text)
    ascii_letters = [c for c in chars if c.isascii() and c.isalpha()]
    if words and len(ascii_letters) > 0.7 * n:
        # legacy fonts show up as Latin gibberish: "vd;dpd;", ",d le; dh ckr gS]"
        odd = sum(
            1
            for w in words
            if re.search(r"[A-Za-z][;\[\]{}`~|\\^@][A-Za-z]", w) or re.match(r",[a-zA-Z]", w)
        )
        if odd / len(words) > 0.08:
            return "looks like a legacy font (text decodes as gibberish)"
        alpha = [re.sub(r"[^A-Za-z]", "", w) for w in text.split()]
        # ignore acronyms (CFO, BMW) and short titles (Mr, Dr, St, Ltd)
        alpha = [
            w
            for w in alpha
            if len(w) >= 2 and not w.isupper() and not re.fullmatch(r"[A-Z][a-z]{1,2}", w)
        ]
        if len(alpha) >= 15:
            # real words in Latin-script languages almost always contain a vowel
            no_vowel = sum(1 for w in alpha if not re.search(r"[aeiouyAEIOUY]", w))
            if no_vowel / len(alpha) > 0.2:
                return "text decodes as gibberish"
    return None


# ------------------------------------------------------------------ page reading

OCR_DPI = 200
MIN_LETTERS = 40  # fewer letters than this = probably a scanned page


def _letters(text: str) -> int:
    return sum(c.isalpha() for c in text)


def _tesseract(page: fitz.Page) -> str | None:
    binary = shutil.which("tesseract")
    if not binary:
        return None
    png = page.get_pixmap(dpi=OCR_DPI).tobytes("png")
    try:
        result = subprocess.run(
            [binary, "stdin", "stdout", "-l", "eng", "--psm", "3"],
            input=png,
            capture_output=True,
            timeout=120,
            check=True,
        )
        return result.stdout.decode("utf-8", "replace")
    except Exception:
        return None


VISION_PROMPT = (
    "Transcribe every word on this textbook page exactly, in reading order, keeping "
    "headings on their own lines and a blank line between paragraphs. Skip page numbers "
    'and running headers. Answer only with JSON: {"text": "..."}'
)


def _vision(page: fitz.Page) -> str | None:
    pix = page.get_pixmap(dpi=150)
    try:
        data = ask_json(
            "You are a precise OCR engine for school textbooks.",
            VISION_PROMPT,
            image_jpeg=pix.tobytes("jpeg", jpg_quality=85),
        )
        return str(data.get("text", ""))
    except Exception:
        return None


def read_page(page: fitz.Page, font_names: list[str]) -> tuple[str, str]:
    """Returns (text, method) where method is text, tesseract, vision or none."""
    text = page.get_text("text")
    if _letters(text) >= MIN_LETTERS and not garbled_reason(text, font_names):
        return text, "text"
    for method, ocr in (("tesseract", _tesseract), ("vision", _vision)):
        result = ocr(page)
        if result and _letters(result) >= 10:
            return result, method
    # Keep whatever the PDF had, even if poor: a nearly empty page (a picture,
    # a blank page) is normal in textbooks.
    return text, "none" if _letters(text) < MIN_LETTERS else "text"
