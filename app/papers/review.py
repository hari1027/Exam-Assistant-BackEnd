"""An AI review of the whole paper, like an experienced teacher checking it.

One request: the reviewer sees every question with its answer (and each part's
passage) and returns corrections. A correction is applied only if the corrected
question passes the code checks, so a review can never make a question worse.
"""

import logging

from app.ai.llm import as_object, ask_json
from app.papers.generate import numbering
from app.papers.quality import kind_of_part
from app.papers.quality import problems as question_problems

log = logging.getLogger("exam_assistant.papers")

SYSTEM = """You are a senior Tamil Nadu State Board teacher checking a question paper and its
answer key before it is printed. You are strict and precise. Answer only with JSON."""

PROMPT = """Check every question of this Standard {standard} {subject} paper.

Find real mistakes only:
- the answer in the key is wrong, incomplete, or not one of the options;
- a question that makes no sense, has a broken blank, or gives its answer away;
- two questions asking the same thing;
- a comprehension question not answered by its part's passage;
- a "quote from memory" question whose answer is not the full lines of the poem;
- a question that doesn't follow its part's heading (e.g. an "underline the predicate"
  question with no full sentence).
- MATHS and any calculation: SOLVE every question yourself, step by step, WITHOUT looking at
  the key, then compare. If your result differs (a wrong option, a wrong remainder, a wrong
  angle), correct the answer and its marking points. Watch "different colours on each floor"
  (3 x 2 x 1) versus "any colour" (3 x 3 x 3) style wording.
- marking points that don't fit their question (e.g. "State True" on a "Define" question);
- a question with no options where its heading says "choose";
- a match row holding a whole list, or showing its own answer;
- FACTS: where a BOOK line is given, the answer must agree with the book. If the book
  says something different, correct the answer to the book. If the book itself is unclear
  or gives two answers, rewrite the question so it has one clear answer;
- brackets offering words to choose (homophones, word choice) where a word isn't real;
- two different questions joined in one, or a sub-question that doesn't match its question;
- a question referring to something not printed ("such patterns", "their", a figure);
- an "odd one out" or "wrong pair" item that doesn't list its words or pairs;
- three or more questions on the same topic: rewrite the extra ones on other topics;
- geometry and science facts stated wrongly (e.g. railway tracks are PARALLEL lines, not
  intersecting), and numbers or names that differ from the book (e.g. "thousand" changed to
  "million", "8 floors" where the book says 9): use the book's exact facts;
- an answer that is cut off, repeats words, or is too short for its marks;
- an MCQ with no blank or question, or a "classify" item that is a plain question.
Write each corrected "text" as the question ONLY: no marks, no "Q12:", no options list.
- the same topic asked twice in different words ("What is diversity?" / "Define diversity").

For each mistake give a corrected question. Keep its part's type, marks and format, and stay
within the same lesson. Don't change questions that are fine.

The paper:
{paper}

Return JSON: {{"corrections": [{{"ref": "Q12", "problem": "...", "text": "...",
"options": [], "answer": "...", "marking_points": [{{"point": "...", "marks": 1}}]}}]}}
Return {{"corrections": []}} if every question is fine."""


def _book_excerpts(db, paper, questions: list) -> dict:
    """The book passage each question was written from (same chapter and page), so the
    reviewer checks answers against the textbook rather than its own memory."""
    from app.library import vectors
    from app.models.exams import Exam

    try:
        exam = db.get(Exam, paper.exam_id)
        by_chapter: dict[str, dict[int, str]] = {}
        for chapter in {q.chapter_id for q in questions if q.chapter_id}:
            pages: dict[int, str] = {}
            for book in exam.textbook_ids or []:
                for hit in vectors.chapter_passages(book, [chapter], limit=80):
                    pages.setdefault(hit.passage.page, "")
                    pages[hit.passage.page] += " " + hit.passage.text
            by_chapter[chapter] = pages
        return {
            q.id: " ".join(by_chapter.get(q.chapter_id, {}).get(q.page, "").split())[:500]
            for q in questions
        }
    except Exception as exc:  # the review still runs, just without the book
        log.info("review: book passages unavailable: %s", exc)
        return {}


def _listing(pattern: dict, questions: list, book: dict | None = None) -> str:
    numbers = numbering(pattern)
    lines = []
    for i, part in enumerate(pattern["parts"]):
        lines.append(
            f"\n{part['label']}. {part['title']} ({part['marks_each']} mark(s) each, "
            f"{kind_of_part(part)})"
        )
        if part.get("passage"):
            lines.append(f"  PASSAGE: {part['passage']}")
        for q in [q for q in questions if q.part_index == i]:
            ref = f"Q{numbers.get((q.part_index, q.slot), '?')}{q.variant}"
            options = f" | options: {q.options}" if q.options else ""
            lines.append(f"  {ref}: {q.text}{options} | answer: {q.answer}")
            if book and book.get(q.id):
                lines.append(f"     BOOK (page {q.page}): {book[q.id]}")
    return "\n".join(lines)


def review_paper(db, paper, standard: int, subject: str) -> list[str]:
    """Applies the reviewer's corrections. Returns one line per correction made."""
    from app.papers.workspace import questions_of

    questions = questions_of(db, paper)
    if not questions:
        return []
    data = as_object(
        ask_json(
            SYSTEM,
            PROMPT.format(
                standard=standard,
                subject=subject,
                paper=_listing(paper.pattern, questions, _book_excerpts(db, paper, questions))[
                    :45000
                ],
            ),
            quality=True,  # the final check: the strongest model available
        ),
        "corrections",
    )
    numbers = {f"Q{n}": key for key, n in numbering(paper.pattern).items()}
    done = []
    for fix in data["corrections"][:30]:
        ref = str(fix.get("ref", "")).strip().upper().replace(" ", "")
        variant = ref[-1].lower() if ref[-1:] in ("A", "B") and ref[:-1] in numbers else ""
        key = numbers.get(ref[:-1] if variant else ref)
        target = next(
            (
                q
                for q in questions
                if key and (q.part_index, q.slot) == key and q.variant == variant
            ),
            None,
        )
        if target is None:
            continue
        part = paper.pattern["parts"][target.part_index]
        from app.papers.generate import arrange_options, clean_option, tidy

        new = {
            "text": tidy(str(fix.get("text") or target.text).strip()),
            "options": [
                tidy(clean_option(o))
                for o in fix.get("options") or target.options
                if str(o).strip()
            ],
            "answer": tidy(str(fix.get("answer") or target.answer).strip()),
            "marking_points": fix.get("marking_points") or target.marking_points,
        }
        if part["question_type"] != "mcq":
            new["options"] = target.options
        elif fix.get("options") and kind_of_part(part) != "statement_reason":
            new["options"] = arrange_options(new["options"], seed=f"{new['text']}|review")
        from app.papers.patterns import slot_marks

        if slot_marks(part, target.slot) < 2:
            new["marking_points"] = []
        others = [q.text for q in questions if q.id != target.id]
        checked = {**new, "slot": target.slot, "variant": target.variant}
        if question_problems(
            checked,
            part,
            others,
            part.get("passage", ""),
            [q.answer for q in questions if q.id != target.id],
            paper.pattern.get("sample_questions") or [],
        ):
            log.info("review: correction for %s rejected by the checks", ref)
            continue
        for field, value in new.items():
            setattr(target, field, value)
        done.append(f"{ref}: {str(fix.get('problem') or 'corrected')[:140]}")
    db.flush()
    return done
