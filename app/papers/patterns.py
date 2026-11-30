"""Question-paper patterns: the default, the rules every pattern must follow,
and reading a pattern from an uploaded sample paper with the AI.
"""

import logging
import re

import pymupdf as fitz

log = logging.getLogger("exam_assistant.papers")

QUESTION_TYPES = {
    "mcq": "Choose the correct answer",
    "fill_blank": "Fill in the blanks",
    "true_false": "State true or false",
    "match": "Match the following",
    "one_word": "Answer in a word or a sentence",
    "short": "Answer briefly",
    "long": "Answer in detail",
    "custom": "Questions",
}
CHOICES = ("all", "any", "either_or")
MAX_PARTS = 30


def roman(n: int) -> str:
    out = ""
    for value, letters in ((10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        while n >= value:
            out, n = out + letters, n - value
    return out


# A starting point modelled on State Board papers for Standards 6 to 9. Schools
# adjust it, or read their own pattern from a sample paper.
DEFAULT_PATTERN = {
    "name": "State Board pattern (100 marks)",
    "total_marks": 100,
    "duration_minutes": 180,
    "instructions": "Answer all the questions as directed. Draw diagrams wherever necessary.",
    "parts": [
        {
            "title": "Choose the correct answer",
            "question_type": "mcq",
            "marks_each": 1,
            "printed": 10,
            "to_answer": 10,
            "choice": "all",
        },
        {
            "title": "Fill in the blanks",
            "question_type": "fill_blank",
            "marks_each": 1,
            "printed": 5,
            "to_answer": 5,
            "choice": "all",
        },
        {
            "title": "State true or false",
            "question_type": "true_false",
            "marks_each": 1,
            "printed": 5,
            "to_answer": 5,
            "choice": "all",
        },
        {
            "title": "Match the following",
            "question_type": "match",
            "marks_each": 1,
            "printed": 5,
            "to_answer": 5,
            "choice": "all",
        },
        {
            "title": "Answer any ten questions briefly",
            "question_type": "short",
            "marks_each": 2,
            "printed": 13,
            "to_answer": 10,
            "choice": "any",
        },
        {
            "title": "Answer any seven questions",
            "question_type": "short",
            "marks_each": 5,
            "printed": 10,
            "to_answer": 7,
            "choice": "any",
        },
        {
            "title": "Answer the following in detail",
            "question_type": "long",
            "marks_each": 10,
            "printed": 2,
            "to_answer": 2,
            "choice": "either_or",
        },
    ],
}


def slot_marks(part: dict, slot: int) -> int:
    """Marks of one question: its own entry in marks_list (e.g. "3 + 2 = 5"), else marks_each."""
    marks_list = part.get("marks_list") or []
    if 1 <= slot <= len(marks_list):
        return int(marks_list[slot - 1])
    return int(part.get("marks_each", 0))


def part_marks(part: dict) -> int:
    if part.get("marks_list"):  # every listed question is answered
        return sum(int(m) for m in part["marks_list"])
    return int(part.get("marks_each", 0)) * int(part.get("to_answer", 0))


def marks_heading(part: dict) -> str:
    """The marks as the sample printed them ("3 + 2 = 5", "5 x 1 = 5"), else "N x M = T"."""
    text = str(part.get("marks_text") or "").strip()
    numbers = re.findall(r"\d+", text)
    if text and numbers and int(numbers[-1]) == part_marks(part):
        return text
    if part.get("marks_list"):
        return " + ".join(str(m) for m in part["marks_list"]) + f" = {part_marks(part)}"
    return f"{part['to_answer']} x {part['marks_each']} = {part_marks(part)}"


def _marks_list(raw, printed: int) -> list[int]:
    try:
        values = [max(1, min(50, int(m))) for m in (raw or [])]
    except (TypeError, ValueError):
        return []
    return values if len(values) == printed and len(set(values)) > 1 else []


def normalize(pattern: dict) -> dict:
    """Fills in labels, defaults and tidy values, without changing the meaning."""
    parts = []
    for i, raw in enumerate((pattern.get("parts") or [])[:MAX_PARTS]):
        qtype = raw.get("question_type") if raw.get("question_type") in QUESTION_TYPES else "custom"
        choice = raw.get("choice") if raw.get("choice") in CHOICES else "all"
        printed = max(1, int(raw.get("printed") or 1))
        to_answer = int(raw.get("to_answer") or printed)
        if choice in ("all", "either_or"):
            to_answer = printed
        label = str(raw.get("label") or "").strip()[:20] or f"Part {roman(i + 1)}"
        parts.append(
            {
                "label": label,
                "section": str(raw.get("section") or "").strip()[:40],  # e.g. "Section A"
                "title": " ".join(str(raw.get("title") or QUESTION_TYPES[qtype]).split())[:200],
                "question_type": qtype,
                "marks_each": max(1, int(raw.get("marks_each") or 1)),
                "printed": printed,
                "to_answer": to_answer,
                "choice": choice,
                "options": min(5, max(2, int(raw.get("options") or 4))),  # choices per MCQ
                # One real item from the sample paper: new questions copy its format.
                "example": str(raw.get("example") or "").strip()[:600],
                # list (numbered), passage (one passage, questions under it), pairs (match)
                "layout": raw.get("layout")
                if raw.get("layout") in ("list", "passage", "pairs")
                else ("pairs" if qtype == "match" else "list"),
                "option_style": raw.get("option_style")
                if raw.get("option_style") in ("(a)", "a.", "a)", "அ)")
                else "(a)",
                "compulsory": sorted(
                    {int(n) for n in raw.get("compulsory") or [] if 1 <= int(n) <= printed}
                ),
                "instructions": str(raw.get("instructions") or "").strip()[:300],
                # Different marks per question ("3 + 2 = 5"): one entry per printed question.
                "marks_list": _marks_list(raw.get("marks_list"), printed),
                # Different kinds of item in one group ("State True or False", "Circle the odd one")
                "item_kinds": [
                    " ".join(str(k).split())[:120] for k in (raw.get("item_kinds") or [])[:printed]
                ],
                "subparts": bool(raw.get("subparts")),
                "map_places": max(0, min(20, int(raw.get("map_places") or 0))),
                "marks_text": " ".join(str(raw.get("marks_text") or "").split())[:40],
            }
        )
    return {
        "name": str(pattern.get("name") or "Pattern").strip()[:120],
        "total_marks": int(pattern.get("total_marks") or sum(part_marks(p) for p in parts)),
        "duration_minutes": int(pattern.get("duration_minutes") or 180),
        "instructions": str(pattern.get("instructions") or "").strip()[:1000],
        "sample_questions": [
            " ".join(str(t).split())[:150] for t in (pattern.get("sample_questions") or [])[:300]
        ],
        # As printed on the sample, e.g. "FIRST TERM - SUMMATIVE EXAM" (empty: from the exam type)
        "exam_title": str(pattern.get("exam_title") or "").strip()[:120],
        # continuous (1, 2, 3... through the paper) or per_part (each group starts at 1)
        "numbering": pattern.get("numbering")
        if pattern.get("numbering") in ("continuous", "per_part")
        else "continuous",
        "parts": parts,
    }


def problems(pattern: dict) -> list[str]:
    """Why a pattern can't be used, or [] if it's fine."""
    out = []
    parts = pattern.get("parts") or []
    if not parts:
        out.append("Add at least one part.")
    for p in parts:
        name = f"{p['label']} ({p['title']})"
        if p["choice"] == "any" and not 1 <= p["to_answer"] < p["printed"]:
            out.append(f"{name}: with a choice, fewer questions are answered than printed.")
        if len(p.get("compulsory") or []) > p["to_answer"]:
            out.append(f"{name}: more compulsory questions than questions to answer.")
        if p["printed"] > 60:
            out.append(f"{name}: at most 60 questions in one part.")
    seen_sections: list[str] = []
    for p in parts:
        section = p.get("section", "")
        if section and seen_sections and section != seen_sections[-1] and section in seen_sections:
            out.append(
                f"{p['label']} ({p['title']}) is in {section}, but comes after other "
                f"sections: move it up next to the other {section} parts."
            )
        if section and (not seen_sections or seen_sections[-1] != section):
            seen_sections.append(section)
    total = sum(part_marks(p) for p in parts)
    if parts and total != pattern["total_marks"]:
        out.append(
            f"The parts add up to {total} marks, but the paper is for "
            f"{pattern['total_marks']} marks."
        )
    return out


# ------------------------------------------------------------------ from a sample paper
#
# The AI only TRANSCRIBES what is printed (headings, marks lines like "3 x 2 = 6",
# how many questions follow). The code then works out the pattern from that, so
# the numbers come from the paper itself, not from the AI's guesses.

MARKS_LINE = re.compile(r"(\d+)\s*[x×X*]\s*(\d+)\s*=\s*(\d+)")
WORD_NUMBERS = {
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
    "fifteen": 15,
}

SAMPLE_SYSTEM = (
    "You transcribe school question papers exactly as printed. You never invent "
    "or guess. Answer only with JSON."
)
PAGE_PROMPT = """This is page {page} of a Tamil Nadu State Board question paper.
Transcribe its STRUCTURE exactly as printed (not the questions themselves):

- "header": only if printed on this page: {{"title": "FIRST TERM - SUMMATIVE EXAM - 2025",
  "total_marks": 60, "time": "2.00 Hrs", "numbering": "per_group"}}
  (copy the time as printed, in any language, e.g. "நேரம் : 2.00 மணி")
  "numbering" is "per_group" if the questions start again at 1 under each group,
  or "continuous" if they are numbered straight through the paper.
- "groups": every question group in order. A group is a numbered heading such as
  "I. Choose the correct synonyms of the following   3 x 1 = 3". For each:
  - "section": the section it is under if one is printed (e.g. "SECTION - A"), else ""
  - "numeral": the group's number as printed: "I", "II", "IX a", "XVI"
  - "title": the heading's words exactly, without the numeral and the marks
  - "marks": the marks expression exactly as printed, e.g. "3 x 1 = 3" (or "" if none)
  - "items": how many numbered questions or items are printed under it ON THIS PAGE
  - "options": for multiple-choice groups, how many options each item has (a, b, c = 3)
  - "continued": true if this group started on the previous page and continues here
  - "example": the FIRST item under the group copied exactly as printed, with its options,
    blanks and layout, e.g. "Cavity - a. Calculate b. a hollow space c. Charm"
  - "layout": "passage" if the group prints one passage (or poem) followed by questions on
    it, "pairs" for two matching columns, otherwise "list"
  - "item_marks": ONLY if the marks expression adds DIFFERENT marks per item, e.g. "3 + 2 = 5",
    the marks of each item in order: [3, 2]; otherwise []
  - "item_kinds": ONLY if the items under the group are of DIFFERENT kinds, a short label for
    each item in order, taken from what is printed with it, e.g. ["State True or False",
    "Circle the odd one", "Find out the wrong pair"]; otherwise []
  - "subparts": true if items are split into lettered sub-parts (a. b. / அ) ஆ)), else false
  - "either_or": true if each item is printed as two alternatives joined by "(OR)" or
    "(அல்லது)" (count each such pair as ONE item), else false
  - "map_places": for a map-marking group, how many places the ONE map question lists, else 0
  - "item_texts": the text of EVERY item in the group, as printed (up to 150 characters each)
A group split into "a)" and "b)" parts with separate marks counts as two groups
("IX a", "IX b"). Count matching pairs ("match the following") as items.

Return JSON: {{"header": {{}}, "groups": [{{"section": "", "numeral": "I", "title": "...",
"marks": "3 x 1 = 3", "items": 3, "options": 3, "continued": false, "example": "...",
"layout": "list", "item_marks": [], "item_kinds": [], "subparts": false, "either_or": false,
"map_places": 0}}]}}"""


def _real_text(text: str) -> str:
    """The text without watermark lines (web addresses, e-mail, scanner names)."""
    lines = [
        ln
        for ln in text.splitlines()
        if not re.search(r"(www\.|https?:|\.in\b|\.com\b|@|scanner|scanned)", ln, re.I)
    ]
    return "\n".join(lines)


def _looks_digital(text: str) -> bool:
    real = _real_text(text)
    return sum(c.isalpha() for c in real) > 600 and bool(MARKS_LINE.search(real))


# Option markers as printed: "a." "(a)" "a)" or Tamil அ) ஆ) இ) ஈ)
OPTION_MARKERS = re.compile(r"(?:^|\s)(?:\(?[a-dA-D][.)]|\([a-dA-D]\)|[அஆஇஈ]\))\s")


def _type_for(title: str, marks_each: int, example: str = "") -> str:
    """The question type from the heading, in English or Tamil (and the sample item)."""
    t = title.lower()
    # "Match the statement with the reason" is multiple choice, not match-the-following.
    if "statement" in t and "reason" in t:
        return "mcq"
    if (
        re.search(
            r"choose|correct (?:answer|option)|synonym|antonym|multiple choice|"
            r"தேர்ந்தெடு|தேர்ந்தெடுக்க",
            t,
        )
        and "சொல்லை" not in t
    ):
        return "mcq"
    if ("fill" in t and "blank" in t) or "நிரப்பு" in t:
        return "fill_blank"
    if ("true" in t and "false" in t) or re.search(r"சரியா.*தவறா", t):
        return "true_false"
    if "match" in t or "பொருத்துக" in t:
        return "match"
    # Letter / essay, language practice and word-choice headings decide before the example:
    # their sample items often carry sub-part labels (அ) ஆ)) that look like options.
    if re.search(r"கடிதம்|கட்டுரை|letter|essay", t):
        return "long"
    if re.search(r"மொழி\s*பயிற்சி|language (?:practice|exercise)|பொருத்தமான\s*சொல்|correct word", t):
        return "custom"
    if len(set(OPTION_MARKERS.findall(f" {example} "))) >= 3:  # a real MCQ shows 3-4 options
        return "mcq"
    if re.search(r"one word|a word|in a sentence", t):
        return "one_word"
    if re.search(r"paragraph|detail|essay|letter|story|கடிதம்|கட்டுரை", t) or marks_each >= 5:
        return "long" if marks_each >= 4 else "short"
    if marks_each >= 2:
        return "short"
    return "custom"


def _minutes(text: str) -> int | None:
    text = str(text or "").lower()
    if m := re.search(r"(\d+)\s*(?:\.|:)\s*(\d+)\s*(?:h|மணி)", text):  # "2.00 Hrs", "2.00 மணி"
        return int(m.group(1)) * 60 + int(m.group(2))
    if m := re.search(r"(\d+)\s*½|(\d+)\s*1/2", text):
        return int(m.group(1) or m.group(2)) * 60 + 30
    if m := re.search(r"(\d+)\s*(?:h|மணி)", text):
        return int(m.group(1)) * 60
    if m := re.search(r"(\d+)\s*min", text):
        return int(m.group(1))
    return None


def pattern_from_transcript(pages: list[dict], name: str) -> dict:
    """Builds the pattern from the page-by-page transcription, keeping every heading,
    section and example exactly as printed."""
    header: dict = {}
    groups: list[dict] = []
    from app.ai.llm import as_object

    for page in pages:
        page = as_object(page, "groups")  # tolerate a bare list of groups
        page_header = page.get("header") if isinstance(page.get("header"), dict) else {}
        header = {**page_header, **header}  # the first page's header wins
        for g in page.get("groups") or []:
            numeral = re.sub(r"[\s().]", "", str(g.get("numeral") or "")).lower()
            sub = re.fullmatch(r"([ivxlc]*)([a-e])", numeral)  # "b", "b)", "IXb"
            has_marks = bool(MARKS_LINE.search(str(g.get("marks") or "")))
            if sub and groups and (has_marks or g.get("title")):
                # A sub-part such as "b) Write Suitable Suffix" (often on the next page):
                # its own group, numbered after its parent ("IX b"), never a continuation.
                parent = re.match(r"[IVXLC]+", str(groups[-1].get("numeral") or "").upper())
                base = sub.group(1).upper() or (parent.group(0) if parent else "")
                if base and str(groups[-1].get("numeral", "")).upper().strip() == base:
                    groups[-1]["numeral"] = f"{base} a"  # the parent was really part (a)
                groups.append(
                    {**g, "numeral": f"{base} {sub.group(2)}".strip(), "continued": False}
                )
                continue
            if g.get("continued") and groups and not has_marks:
                groups[-1]["items"] = int(groups[-1].get("items") or 0) + int(g.get("items") or 0)
                continue
            groups.append(dict(g))
    parts, section = [], ""
    for g in groups:
        section = " ".join(str(g.get("section") or "").split()) or section
        title = " ".join(str(g.get("title") or "").split())  # exactly as printed
        items = int(g.get("items") or 0)
        marks_text = " ".join(str(g.get("marks") or "").split())
        match = MARKS_LINE.search(marks_text)
        summed = re.fullmatch(r"\s*(\d+(?:\s*\+\s*\d+)+)\s*=\s*(\d+)\s*", marks_text)
        marks_list: list[int] = []
        if summed:  # "3 + 2 = 5": a different mark for each question
            marks_list = [int(n) for n in re.findall(r"\d+", summed.group(1))]
            to_answer, marks_each = len(marks_list), max(marks_list)
        elif match:
            to_answer, marks_each = int(match.group(1)), int(match.group(2))
        else:
            to_answer, marks_each = max(1, items), 1
        if not marks_list and isinstance(g.get("item_marks"), list) and len(g["item_marks"]) > 1:
            try:
                marks_list = [int(m) for m in g["item_marks"]]
                to_answer, marks_each = len(marks_list), max(marks_list)
            except (TypeError, ValueError):
                marks_list = []
        printed = max(items, to_answer)
        map_group = bool(g.get("map_places")) or re.search(r"\bmap\b|வரைபட", title, re.I)
        if map_group:  # one map question listing its places, worth the whole group
            total_here = to_answer * marks_each if not marks_list else sum(marks_list)
            printed, to_answer, marks_each, marks_list = 1, 1, total_here, []
        either = (
            re.search(r"\beither\b", title, re.I)
            or g.get("either_or")
            or re.search(r"\((?:OR|அல்லது)\)|\bOR\b|அல்லது", str(g.get("example") or ""))
        )
        choice = "either_or" if either else ("any" if printed > to_answer else "all")
        if choice == "any" and (w := re.search(r"\bany\s+(\w+)", title, re.I)):
            to_answer = (
                int(w.group(1))
                if w.group(1).isdigit()
                else WORD_NUMBERS.get(w.group(1).lower(), to_answer)
            )
        numeral = re.sub(r"\s+", " ", str(g.get("numeral") or "").strip().rstrip("."))
        example = " ".join(str(g.get("example") or "").split())
        layout = g.get("layout") if g.get("layout") in ("list", "passage", "pairs") else "list"
        if re.search(
            r"\b(read the (following )?(passage|poem|lines|extract)|comprehension)\b", title, re.I
        ):
            layout = "passage"
        style = (
            "அ)"
            if re.search(r"(^|\s)அ\)\s", example) and re.search(r"(^|\s)இ\)\s", example)
            else "a."
            if re.search(r"(^|\s)a\.\s", example)
            else ("a)" if re.search(r"(^|\s)a\)\s", example) else "(a)")
        )
        # Two labels (அ) ஆ) / a. b.) without a third are sub-parts, not options.
        two_labels = len(set(OPTION_MARKERS.findall(f" {example} "))) == 2
        qtype = _type_for(title, marks_each, example)
        parts.append(
            {
                "label": numeral,
                "section": section,
                "title": title,
                "question_type": qtype,
                "marks_each": marks_each,
                "printed": printed,
                "to_answer": to_answer,
                "choice": choice,
                "options": int(g.get("options") or 4),
                "example": example,
                "layout": "pairs" if qtype == "match" else layout,
                "option_style": style,
                "marks_list": marks_list if len(marks_list) == printed else [],
                "item_kinds": g.get("item_kinds") if isinstance(g.get("item_kinds"), list) else [],
                "subparts": bool(g.get("subparts")) or (two_labels and not either),
                "map_places": int(g.get("map_places") or (5 if map_group else 0) or 0),
                "marks_text": marks_text,
            }
        )
    # A paper writes its options one way throughout: use the style seen in any example.
    seen = [p["option_style"] for p, g in zip(parts, groups, strict=False) if g.get("example")]
    paper_style = next((x for x in seen if x != "(a)"), seen[0] if seen else "(a)")
    for p, g in zip(parts, groups, strict=False):
        if not g.get("example"):
            p["option_style"] = paper_style
    total = header.get("total_marks")
    try:
        total = int(re.search(r"\d+", str(total)).group()) if total else None
    except AttributeError:
        total = None
    exam_title = re.sub(
        r"[\s\-–]*\b(19|20)\d\d\b[\s\-–]*$", "", " ".join(str(header.get("title") or "").split())
    )  # the year changes
    numbering = "per_part" if str(header.get("numbering", "")).startswith("per") else "continuous"
    return normalize(
        {
            "name": name,
            "parts": parts,
            "total_marks": total or sum(part_marks(p) for p in parts),
            "duration_minutes": _minutes(header.get("time")) or 180,
            "instructions": "",
            "exam_title": exam_title,
            "numbering": numbering,
            # The sample's own questions: new papers must not copy them word for word.
            "sample_questions": [
                " ".join(str(t).split())[:150]
                for g in groups
                for t in ([*(g.get("item_texts") or [])] + [g.get("example") or ""])
                if str(t).strip()
            ],
        }
    )


def _page_image(page: fitz.Page) -> bytes:
    pix = page.get_pixmap(dpi=150)
    if max(pix.width, pix.height) > 2000:
        pix = page.get_pixmap(dpi=int(150 * 2000 / max(pix.width, pix.height)))
    return pix.tobytes("jpeg", jpg_quality=85)


def read_sample(data: bytes, filename: str) -> dict:
    """Returns a normalized pattern read from a sample paper (PDF or photo)."""
    from app.ai.llm import ask_json

    name = f"From sample: {filename}"[:120]
    transcripts = []
    if data.startswith(b"%PDF"):
        doc = fitz.open(stream=data, filetype="pdf")
        pages = list(doc)[:6]
        text = "\n\n".join(_real_text(p.get_text()) for p in pages)
        if _looks_digital(text):  # real text: one request for the whole paper
            transcripts.append(
                ask_json(
                    SAMPLE_SYSTEM,
                    PAGE_PROMPT.format(page="1 and following")
                    + f"\n\nThe paper's text:\n{text[:20000]}",
                    quality=True,
                )
            )
        else:  # a scan: read each page as a picture, one request per page
            for n, page in enumerate(pages, start=1):
                transcripts.append(
                    ask_json(
                        SAMPLE_SYSTEM,
                        PAGE_PROMPT.format(page=n),
                        image_jpeg=_page_image(page),
                        quality=True,
                    )
                )
    elif (
        filename.lower().endswith((".jpg", ".jpeg", ".png", ".webp")) or data[:3] == b"\xff\xd8\xff"
    ):
        pix = fitz.Pixmap(data)
        if pix.width > 2000:
            pix = fitz.Pixmap(pix, 2000, int(pix.height * 2000 / pix.width))
        if pix.n != 3 or pix.alpha:
            pix = fitz.Pixmap(fitz.csRGB, pix)
        transcripts.append(
            ask_json(
                SAMPLE_SYSTEM,
                PAGE_PROMPT.format(page=1),
                image_jpeg=pix.tobytes("jpeg", jpg_quality=85),
                quality=True,
            )
        )
    else:
        raise ValueError("Upload the sample paper as a PDF or a photo (JPG or PNG).")
    pattern = pattern_from_transcript(transcripts, name)
    log.info(
        "sample paper %s: %d parts, %d marks",
        filename,
        len(pattern["parts"]),
        pattern["total_marks"],
    )
    return pattern
