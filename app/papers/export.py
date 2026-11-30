"""The question paper and answer key as Word (.docx) and PDF files.

Both formats are drawn from the same layout: a header (school, exam, standard,
subject, time, marks), then each part with its heading and marks, e.g.
"Part I - Choose the correct answer (10 x 1 = 10)", and its questions.
"""

import html
import io
import random
import re
from dataclasses import dataclass

import pymupdf as fitz
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.shared import Pt

from app.papers.generate import numbering

EXAM_NAMES = {
    "quarterly": "Quarterly Examination",
    "half_yearly": "Half-Yearly Examination",
    "annual": "Annual Examination",
}
NUMBER_WORDS = {
    1: "one",
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
    7: "seven",
    8: "eight",
    9: "nine",
    10: "ten",
    11: "eleven",
    12: "twelve",
    15: "fifteen",
}
LETTERS = "abcdefghijklmnop"


@dataclass
class Header:
    school: str
    exam_type: str
    exam_title: str  # as printed on the school's paper; empty = from the exam type
    year: str
    standard: int
    subject: str
    total_marks: int
    duration_minutes: int
    instructions: str
    numbering: str = "continuous"  # or per_part: each group starts again at 1

    @property
    def title(self) -> str:
        return self.exam_title or EXAM_NAMES.get(self.exam_type, "Examination")


def _duration(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return " ".join(
        x
        for x in (f"{h} hour{'s' if h != 1 else ''}" if h else "", f"{m} minutes" if m else "")
        if x
    )


def part_heading(part: dict) -> tuple[str, str]:
    """("Part I - Choose the correct answer", "10 x 1 = 10"), plus a choice note."""
    from app.papers.patterns import marks_heading

    label = part["label"]
    # "Part I - Choose..." for the default pattern; "I. Choose..." as school papers print it
    title = (
        f"{label} - {part['title']}"
        if label.lower().startswith("part")
        else f"{label}. {part['title']}"
    )
    return title, marks_heading(part)


def _latin(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return not letters or sum(c.isascii() for c in letters) / len(letters) > 0.6


def or_word(part: dict) -> str:
    """The either/or word in the paper's own language."""
    return "(OR)" if _latin(part.get("title", "")) else "(அல்லது)"


def show_choice_note(part: dict) -> bool:
    """The English "Answer any five questions." note, only under English headings that
    don't already say it (a Tamil heading such as "எவையேனும் ஐந்து" says it itself)."""
    title = part.get("title", "")
    if not _latin(title):
        return False
    return not re.search(r"\bany\b|\beither\b|\bor\b", title, re.I)


def text_blocks(text: str) -> list[tuple[str, object]]:
    """A question's text as lines and tables: rows like "| Year | Tigers |" become a table."""
    blocks: list[tuple[str, object]] = []
    for line in str(text or "").split("\n"):
        line = line.strip()
        if not line:
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if (
            "|" in line and len([c for c in cells if c]) >= 2
        ):  # a table row, with or without "|" ends
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue  # a markdown separator row
            if blocks and blocks[-1][0] == "table":
                blocks[-1][1].append(cells)
            else:
                blocks.append(("table", [cells]))
        else:
            blocks.append(("line", line))
    return blocks


def long_options(part: dict, options: list[str]) -> bool:
    """Long options (or Statement / Reason choices) go one per line, as papers print them."""
    from app.papers.quality import kind_of_part

    return kind_of_part(part) == "statement_reason" or any(len(o) > 35 for o in options)


def key_answer(part: dict, q) -> str:
    """The key's answer: an MCQ answer with its letter, "(c) 72°"."""
    answer = q.answer or "-"
    if q.question_type == "mcq" and q.options:
        for n, option in enumerate(q.options):
            if option.strip().lower() == answer.strip().lower():
                return f"{option_label(part, n)} {option}"
    return answer


def match_key(items: list[dict], seed: str) -> dict:
    """For each match row: the letter of its answer in the mixed right column."""
    _left, right = _match_columns(items, seed)
    letters, used = {}, set()
    for it in items:
        answer = it["questions"][0].answer
        k = next((k for k, r in enumerate(right) if r == answer and k not in used), None)
        if k is not None:
            used.add(k)
            letters[it["number"]] = (LETTERS[k], answer)
    return letters


TAMIL_LETTERS = "அஆஇஈஉஊ"


def option_label(part: dict, n: int) -> str:
    """The option letter the way the school's paper prints it: (a), a. or a)."""
    letter = LETTERS[n]
    style = part.get("option_style", "(a)")
    if style == "அ)":  # Tamil papers: அ) ஆ) இ) ஈ)
        return f"{TAMIL_LETTERS[n] if n < len(TAMIL_LETTERS) else letter})"
    return {"a.": f"{letter}.", "a)": f"{letter})"}.get(style, f"({letter})")


def choice_note(part: dict) -> str:
    if part["choice"] == "any":
        n = part["to_answer"]
        note = f"Answer any {NUMBER_WORDS.get(n, n)} questions."
        if part.get("compulsory"):
            note += " Question(s) " + ", ".join(map(str, part["compulsory"])) + " must be answered."
        return note
    if part["choice"] == "either_or":
        return "Answer all the questions, choosing (a) or (b) in each."
    return ""


def layout(pattern: dict, questions: list) -> list[dict]:
    """Parts with their numbered items, ready for either format."""
    numbers = numbering(pattern)
    parts = []
    for i, part in enumerate(pattern["parts"]):
        mine = [q for q in questions if q.part_index == i]
        items = []
        for slot in range(1, part["printed"] + 1):
            here = sorted((q for q in mine if q.slot == slot), key=lambda q: q.variant)
            if here:
                shown = slot if pattern.get("numbering") == "per_part" else numbers[(i, slot)]
                items.append({"number": shown, "questions": here})
        parts.append({"part": part, "items": items})
    return parts


def _match_columns(items: list[dict], seed: str) -> tuple[list[str], list[str]]:
    left = [it["questions"][0].text for it in items]
    right = [it["questions"][0].answer for it in items]
    random.Random(seed).shuffle(right)  # the right column is printed in a mixed order
    return left, right


# ------------------------------------------------------------------ PDF

CSS = """
body { font-family: sans-serif; font-size: 11pt; }
h1 { font-size: 14pt; text-align: center; margin: 0; }
h2 { font-size: 12pt; text-align: center; margin: 2pt 0; font-weight: normal; }
.meta { width: 100%; font-size: 10.5pt; margin: 6pt 0; }
.part { font-weight: bold; margin-top: 10pt; }
table.heading { width: 100%; margin-top: 10pt; border-collapse: collapse; }
table.heading td { padding: 0; vertical-align: top; }
td.marks { text-align: right; white-space: nowrap; width: 18%; }
.note { font-style: italic; font-size: 10pt; margin: 1pt 0 3pt 0; }
p { margin: 3pt 0; }
.options { margin-left: 14pt; }
.or { text-align: center; font-weight: bold; margin: 2pt 0; }
table.match td { padding: 2pt 10pt 2pt 0; }
table.data { margin: 3pt 0 3pt 14pt; border-collapse: collapse; }
table.data td { border: 0.5pt solid #444; padding: 2pt 6pt; }
.key { font-size: 10.5pt; }
"""


def _pdf_body(header: Header, parts: list[dict], answer_key: bool, seed: str) -> str:
    out = [
        f"<h1>{html.escape(header.school)}</h1>",
        f"<h2>{html.escape(header.title)} {html.escape(header.year)}"
        + (" - Answer key" if answer_key else "")
        + "</h2>",
        f"<h2>Standard {header.standard} - {html.escape(header.subject)}</h2>",
        f'<table class="meta"><tr><td>Time: {_duration(header.duration_minutes)}</td>'
        f'<td style="text-align:right">Marks: {header.total_marks}</td></tr></table>',
    ]
    if header.instructions and not answer_key:
        out.append(f'<p class="note">Instructions: {html.escape(header.instructions)}</p>')
    section = ""
    for block in parts:
        part, items = block["part"], block["items"]
        if part.get("section") and part["section"] != section:
            section = part["section"]
            out.append(
                f'<p class="part" style="text-align:center">{html.escape(section.upper())}</p>'
            )
        title, marks = part_heading(part)
        out.append(
            f'<table class="heading"><tr><td class="part">{html.escape(title)}</td>'
            f'<td class="part marks">{marks}</td></tr></table>'
        )
        if (note := choice_note(part)) and not answer_key and show_choice_note(part):
            out.append(f'<p class="note">{note}</p>')
        if part.get("passage") and not answer_key:
            out.append(
                f'<p class="options" style="margin:4pt 14pt">{html.escape(part["passage"])}</p>'
            )
        if part["question_type"] == "match" and answer_key and items:
            pairs = match_key(items, seed)
            for it in items:
                letter, answer = pairs.get(it["number"], ("?", it["questions"][0].answer))
                out.append(
                    f'<p class="key"><b>{it["number"]}.</b> ({letter}) {html.escape(answer)}</p>'
                )
            continue
        if part["question_type"] == "match" and not answer_key and items:
            left, right = _match_columns(items, seed)
            rows = "".join(
                f"<tr><td>{it['number']}. {html.escape(lt)}</td>"
                f"<td>({LETTERS[k]}) {html.escape(r)}</td></tr>"
                for k, (it, lt, r) in enumerate(zip(items, left, right, strict=False))
            )
            out.append(f'<table class="match">{rows}</table>')
            continue
        for it in items:
            for k, q in enumerate(it["questions"]):
                if k:
                    out.append(f'<p class="or">{or_word(part)}</p>')
                label = f"{it['number']}." + (f" ({q.variant})" if q.variant else "")
                if answer_key:
                    text = f"<b>{label}</b> " + html.escape(key_answer(part, q)).replace(
                        "\n", "<br>"
                    )
                    if q.marking_points:
                        text += "<br>" + "<br>".join(
                            f"&nbsp;&nbsp;- {html.escape(p['point'])} ({p['marks']:g})"
                            for p in q.marking_points
                        )
                    out.append(f'<p class="key">{text}</p>')
                    continue
                first = True
                for kind, value in text_blocks(q.text):
                    if kind == "table":
                        rows = "".join(
                            "<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in row) + "</tr>"
                            for row in value
                        )
                        out.append(f'<table class="data">{rows}</table>')
                    else:
                        lead = f"{label} " if first else ""
                        cls = "" if first else ' class="options"'
                        out.append(f"<p{cls}>{lead}{html.escape(value)}</p>")
                    first = False
                if first:  # an empty question still shows its number
                    out.append(f"<p>{label}</p>")
                if q.question_type == "mcq" and q.options:
                    labelled = [
                        f"{option_label(part, n)} {html.escape(o)}"
                        for n, o in enumerate(o for o in q.options if o.strip())
                    ]
                    if long_options(part, q.options):
                        out.extend(f'<p class="options">{o}</p>' for o in labelled)
                    else:
                        out.append(f'<p class="options">{"&nbsp;&nbsp;&nbsp;".join(labelled)}</p>')
    return "".join(out)


def to_pdf(header: Header, parts: list[dict], answer_key: bool, seed: str) -> bytes:
    story = fitz.Story(html=_pdf_body(header, parts, answer_key, seed), user_css=CSS)
    buffer = io.BytesIO()
    writer = fitz.DocumentWriter(buffer)
    page, where = fitz.paper_rect("a4"), fitz.paper_rect("a4") + (50, 45, -50, -45)
    more = 1
    while more:
        device = writer.begin_page(page)
        more, _ = story.place(where)
        story.draw(device)
        writer.end_page()
    writer.close()
    return buffer.getvalue()


# ------------------------------------------------------------------ Word


def to_docx(header: Header, parts: list[dict], answer_key: bool, seed: str) -> bytes:
    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(11)

    def centered(text: str, size: int, bold: bool = True):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(text)
        run.bold, run.font.size = bold, Pt(size)

    centered(header.school, 14)
    centered(
        f"{header.title} {header.year}" + (" - Answer key" if answer_key else ""),
        12,
        bold=False,
    )
    centered(f"Standard {header.standard} - {header.subject}", 12, bold=False)
    meta = doc.add_table(rows=1, cols=2)
    meta.cell(0, 0).text = f"Time: {_duration(header.duration_minutes)}"
    meta.cell(0, 1).text = f"Marks: {header.total_marks}"
    meta.cell(0, 1).paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    if header.instructions and not answer_key:
        doc.add_paragraph().add_run(f"Instructions: {header.instructions}").italic = True

    section = ""
    for block in parts:
        part, items = block["part"], block["items"]
        if part.get("section") and part["section"] != section:
            section = part["section"]
            centered(section.upper(), 11)
        title, marks = part_heading(part)
        heading = doc.add_paragraph()
        width = (
            doc.sections[0].page_width - doc.sections[0].left_margin - doc.sections[0].right_margin
        )
        heading.paragraph_format.tab_stops.add_tab_stop(width, WD_TAB_ALIGNMENT.RIGHT)
        heading.add_run(f"{title}\t{marks}").bold = True  # the marks sit at the right edge
        if (note := choice_note(part)) and not answer_key and show_choice_note(part):
            doc.add_paragraph().add_run(note).italic = True
        if part.get("passage") and not answer_key:
            doc.add_paragraph(part["passage"]).paragraph_format.left_indent = Pt(18)
        if part["question_type"] == "match" and answer_key and items:
            pairs = match_key(items, seed)
            for it in items:
                letter, answer = pairs.get(it["number"], ("?", it["questions"][0].answer))
                p = doc.add_paragraph()
                p.add_run(f"{it['number']}. ").bold = True
                p.add_run(f"({letter}) {answer}")
            continue
        if part["question_type"] == "match" and not answer_key and items:
            left, right = _match_columns(items, seed)
            table = doc.add_table(rows=0, cols=2)
            for k, (it, lt, r) in enumerate(zip(items, left, right, strict=False)):
                row = table.add_row().cells
                row[0].text, row[1].text = f"{it['number']}. {lt}", f"({LETTERS[k]}) {r}"
            continue
        for it in items:
            for k, q in enumerate(it["questions"]):
                if k:
                    p = doc.add_paragraph()
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    p.add_run(or_word(part)).bold = True
                label = f"{it['number']}." + (f" ({q.variant})" if q.variant else "")
                if answer_key:
                    p = doc.add_paragraph()
                    p.add_run(f"{label} ").bold = True
                    p.add_run(key_answer(part, q))
                    for point in q.marking_points:
                        doc.add_paragraph(f"    - {point['point']} ({point['marks']:g})")
                    continue
                first = True
                for kind, value in text_blocks(q.text):
                    if kind == "table":
                        width = max(len(r) for r in value)
                        table = doc.add_table(rows=0, cols=width)
                        table.style = "Table Grid"
                        for row in value:
                            cells = table.add_row().cells
                            for c, text in enumerate(row[:width]):
                                cells[c].text = text
                    else:
                        para = doc.add_paragraph(f"{label} {value}" if first else value)
                        if not first:
                            para.paragraph_format.left_indent = Pt(18)
                    first = False
                if first:
                    doc.add_paragraph(label)
                if q.question_type == "mcq" and q.options:
                    labelled = [
                        f"{option_label(part, n)} {o}"
                        for n, o in enumerate(o for o in q.options if o.strip())
                    ]
                    if long_options(part, q.options):
                        for o in labelled:
                            doc.add_paragraph(o).paragraph_format.left_indent = Pt(18)
                    else:
                        doc.add_paragraph("    " + "     ".join(labelled))
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
