"""Finding a textbook's chapters (Tamil Nadu books call them units or lessons).

Tried in order, stopping at the first that finds at least two chapters:
1. Bookmarks: the PDF's own table of contents.
2. Contents page (AI): the printed "Contents" page lists each unit with its page
   number; the AI reads it, then the printed numbers are matched to PDF pages
   (front matter means printed page 1 is not PDF page 1).
3. Page tops (AI): the first lines of every page, where a new unit starts.
4. Headings: patterns such as "Unit 3", "UNIT / 1" (split over two lines),
   "Chapter V" or "Lesson 2" near the top of a page. A running header repeats
   the same number on every page, so only a new number starts a chapter.
5. Otherwise the whole book is one chapter.
The master admin can run detection again at any time ("Detect chapters again").
"""

import logging
import re
from collections import Counter
from dataclasses import dataclass

log = logging.getLogger("exam_assistant.library")

ROMAN = {
    "i": 1,
    "ii": 2,
    "iii": 3,
    "iv": 4,
    "v": 5,
    "vi": 6,
    "vii": 7,
    "viii": 8,
    "ix": 9,
    "x": 10,
    "xi": 11,
    "xii": 12,
    "xiii": 13,
    "xiv": 14,
    "xv": 15,
}
WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}
NUM = r"(\d{1,2}|[ivx]{1,4}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
# "Unit 1 Title", "UNIT - I", "Chapter: 3", and "UNIT\n1\nTitle" once lines are joined.
HEADING = re.compile(rf"^\s*(unit|chapter|lesson)\s*[-–—:.]?\s*{NUM}\b\s*[-–—:.)|]?\s*(.*)$", re.I)
SKIP_TOC = re.compile(
    r"^(contents|preface|foreword|acknowledg|index|answers?|glossary|"
    r"references|about|cover|title|appendix)",
    re.I,
)


@dataclass
class ChapterRange:
    number: int
    title: str
    start_page: int  # 1-based, inclusive
    end_page: int


def _number(token: str) -> int | None:
    token = token.lower()
    if token.isdigit():
        return int(token)
    return ROMAN.get(token) or WORDS.get(token)


def _close_ranges(starts: list[tuple[int, str, int]], page_count: int) -> list[ChapterRange]:
    starts = sorted(starts, key=lambda s: s[2])
    out = []
    for i, (number, title, page) in enumerate(starts):
        end = starts[i + 1][2] - 1 if i + 1 < len(starts) else page_count
        out.append(
            ChapterRange(number, title.strip()[:300] or f"Chapter {number}", page, max(page, end))
        )
    return out


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


# ------------------------------------------------------------------ 1. bookmarks


def from_toc(toc: list[list], page_count: int) -> list[ChapterRange]:
    entries = [
        (title, page)
        for level, title, page, *_ in toc
        if level == 1 and page >= 1 and not SKIP_TOC.match(title.strip())
    ]
    if len(entries) < 2:
        return []
    starts, seen_pages = [], set()
    for i, (title, page) in enumerate(entries, start=1):
        if page in seen_pages:
            continue
        seen_pages.add(page)
        match = HEADING.match(title)
        number = (_number(match.group(2)) if match else None) or i
        clean = (match.group(3) if match and match.group(3) else title).strip(" -:.")
        starts.append((number, clean, page))
    return _close_ranges(starts, page_count)


# ------------------------------------------------------------------ 2 + 3. with the AI


def _ai(system: str, user: str) -> dict | None:
    from app.ai.llm import ask_json  # imported here so tests can run without AI

    try:
        return ask_json(system, user)
    except Exception as exc:
        log.info("chapter detection with AI skipped: %s", exc)
        return None


def _page_offset(pages: list[str], entries: list[tuple[int, str, int]], after: int) -> int | None:
    """printed page + offset = PDF page. Found by locating chapter titles in the
    PDF after the contents page; the most common difference wins."""
    diffs = []
    for _, title, printed in entries:
        words = _norm(title).split()[:5]
        if len(words) < 1:
            continue
        needle = " ".join(words)
        for pdf_page in range(after + 1, len(pages) + 1):
            top = _norm(" ".join(pages[pdf_page - 1].splitlines()[:15]))
            if needle and needle in top:
                diffs.append(pdf_page - printed)
                break
    if not diffs:
        return None
    offset, votes = Counter(diffs).most_common(1)[0]
    return offset if votes >= max(1, len(diffs) // 2) else None


CONTENTS_SYSTEM = (
    "You read the contents pages of Tamil Nadu State Board school textbooks. Answer only with JSON."
)


def from_contents_page(pages: list[str]) -> list[ChapterRange]:
    front = [(n, t) for n, t in enumerate(pages[:20], start=1) if t.strip()]
    contents_at = next((n for n, t in front if "content" in t.lower()[:400]), None)
    if contents_at is None:
        return []
    sample = "\n\n".join(
        f"[PDF page {n}]\n{t[:3000]}" for n, t in front if contents_at <= n <= contents_at + 3
    )
    data = _ai(
        CONTENTS_SYSTEM,
        f"""These are the first pages of a textbook, including its contents.

{sample}

List the MAIN units / chapters / lessons from the contents, in order, with the page number
printed next to each. Leave out front matter, sub-topics, exercises, glossary and appendices.
Return JSON: {{"chapters": [{{"number": 1, "title": "Measurement", "printed_page": 1}}]}}
Return {{"chapters": []}} if there is no contents list.""",
    )
    raw = (data or {}).get("chapters") or []
    entries = []
    for i, c in enumerate(raw, start=1):
        try:
            entries.append(
                (int(c.get("number") or i), str(c["title"]).strip(), int(c["printed_page"]))
            )
        except (KeyError, TypeError, ValueError):
            continue
    if len(entries) < 2:
        return []
    offset = _page_offset(pages, entries, contents_at)
    if offset is None:
        offset = 0
    starts = [(n, t, p + offset) for n, t, p in entries if 1 <= p + offset <= len(pages)]
    starts = [s for i, s in enumerate(starts) if i == 0 or s[2] > starts[i - 1][2]]
    return _close_ranges(starts, len(pages)) if len(starts) >= 2 else []


def from_page_tops(pages: list[str]) -> list[ChapterRange]:
    tops = []
    for n, text in enumerate(pages, start=1):
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()][:4]
        if lines:
            tops.append(f"p{n}: " + " | ".join(lines)[:160])
    if len(tops) < 4:
        return []
    data = _ai(
        CONTENTS_SYSTEM,
        f"""Below are the first lines of each page of a textbook
("p12: ..." means PDF page 12). Find the pages where each MAIN unit / chapter / lesson
begins (not sub-topics, exercises or front matter).

{chr(10).join(tops)[:24000]}

Return JSON: {{"chapters": [{{"number": 1, "title": "Measurement", "start_page": 7}}]}}
Return {{"chapters": []}} if you can't tell.""",
    )
    starts = []
    for i, c in enumerate((data or {}).get("chapters") or [], start=1):
        try:
            page = int(c["start_page"])
            if 1 <= page <= len(pages):
                starts.append((int(c.get("number") or i), str(c["title"]).strip(), page))
        except (KeyError, TypeError, ValueError):
            continue
    starts = sorted({s[2]: s for s in starts}.values(), key=lambda s: s[2])
    return _close_ranges(starts, len(pages)) if len(starts) >= 2 else []


# ------------------------------------------------------------------ 4. headings


def from_headings(pages: list[str]) -> list[ChapterRange]:
    starts, last_number = [], None
    for page_no, text in enumerate(pages, start=1):
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()][:8]
        # Try each top line alone, and joined with the next one or two lines
        # (PDFs often split "UNIT" and "1" into separate lines).
        for i in range(len(lines)):
            match = None
            for span in (1, 2, 3):
                candidate = " ".join(lines[i : i + span])
                match = HEADING.match(candidate)
                if match and (span == 1 or match.group(3) or i + span >= len(lines)):
                    rest_index = i + span
                    break
                match = None
            if not match:
                continue
            number = _number(match.group(2))
            if number is None or number == last_number:
                break  # a running header for the chapter we're already in
            title = match.group(3).strip(" -:.|–—")
            if not title and rest_index < len(lines):
                title = lines[rest_index]
            starts.append((number, title, page_no))
            last_number = number
            break
    return _close_ranges(starts, len(pages)) if len(starts) >= 2 else []


# ------------------------------------------------------------------ all together


def detect(
    toc: list[list], pages: list[str], use_ai: bool = True
) -> tuple[list[ChapterRange], str]:
    """Returns the chapters and how they were found."""
    if chapters := from_toc(toc, len(pages)):
        return chapters, "bookmarks"
    if use_ai and (chapters := from_contents_page(pages)):
        return chapters, "contents page"
    if use_ai and (chapters := from_page_tops(pages)):
        return chapters, "page headings (read by the AI)"
    if chapters := from_headings(pages):
        return chapters, "headings"
    return [ChapterRange(1, "Whole book", 1, max(1, len(pages)))], "whole book"
