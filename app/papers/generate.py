"""Writing a question paper from the exam's pattern, portion and difficulty.

For each part of the pattern:
1. Slots: one per printed question (an either/or slot holds variants a and b).
2. Mix: the part's slots are split into "book back" and "lesson" so its marks
   follow the difficulty (Easy 90%, Medium 80%, Hard 70% book back), which
   makes the whole paper follow it too.
3. Chapters: slots are spread across the portion's chapters.
4. One AI request per part writes its questions: book back slots take real
   questions from that chapter's exercises; lesson slots get new questions
   written from the chapter's content. Every question gets an answer, and
   2-mark and longer questions get marking points that add up to their marks.
"""

import logging
import random
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import delete, select

from app.ai.llm import as_object, ask_json
from app.core.database import school_session
from app.library import vectors
from app.models import Chapter, Exam, PaperQuestion, QuestionPaper, Textbook
from app.models.exams import BOOK_BACK_SHARE
from app.papers.quality import kind_of_part
from app.papers.quality import problems as question_problems

log = logging.getLogger("exam_assistant.papers")

TYPE_GUIDE = {
    "mcq": 'Choose the correct answer: the question, "options": exactly four short options, one '
    'correct, believable wrong ones; "answer": the correct option\'s text.',
    "fill_blank": 'Fill in the blank: a sentence from the book with "______" for one key word; '
    '"answer": the missing word.',
    "true_false": 'True or false: a statement; "answer": "True" or "False" (mix both; a false '
    "statement changes one fact).",
    "match": 'Match the following: ONE pair per slot. "text": ONE short left item (a few words, '
    'no numbering, no list, no letters); "answer": its ONE short matching right item. NEVER put '
    'several items in one slot, NEVER write a key such as "1 - c" or "(a) - (3)", and the left '
    "item must not contain its answer. Items in the part must be different and from the same "
    "topic; the paper mixes the right column itself.",
    "one_word": 'Answer in a word or a sentence: a direct question; "answer": the word or '
    "sentence.",
    "short": 'A short-answer question; "answer": a model answer in 2-4 sentences.',
    "long": 'A long-answer question; "answer": a model answer as a short paragraph or points.',
    "custom": 'A question; "answer": a model answer.',
}

# Rules for kinds of group found from the heading, on top of the question type.
KIND_GUIDE = {
    "statement_reason": 'STATEMENT AND REASON: "text": "Statement: <a statement from the lesson>" '
    'and, on a NEW line, "Reason: <a reason>". "options": exactly these four, in this order: '
    '"Statement and reason are correct.", "Statement is correct, but reason is wrong.", '
    '"Statement is wrong, but reason is correct.", "Both statement and reason are wrong." '
    '"answer": the correct one of the four, word for word.',
    "word_choice": 'CHOOSE THE CORRECT WORD: "text": a sentence with "______" followed by the '
    'word choices in brackets separated by " / ", e.g. "முத்து தம் ______ காரணமாக ஊருக்குச் '
    'சென்றான் (பணி / பனி)"; "answer": the correct word.',
    "language": "LANGUAGE PRACTICE: only language exercises from the book's language activities "
    "(forming new words from a word's letters, filling suitable words, counting மாத்திரை, "
    "making sentences, changing short vowels to long, joining or splitting words). NEVER ask "
    "about the lesson's content (people, birds, events).",
    "map": 'MAP: ONE question that lists the places or features to mark, as "i) ... ii) ... '
    'iii) ..." (as many as the heading\'s marks), all on the map the heading names; "answer": '
    "each place with where it is on the map.",
    "distinguish": 'DISTINGUISH: "text" names the TWO things to compare (e.g. "A mountain and a '
    'plateau"); "answer": their differences, point by point.',
    "quote": "QUOTE FROM MEMORY: choose 4 to 8 consecutive lines of a POEM in the passages. "
    '"text": "From: <the first 3-5 words> To: <the last 3-5 words>". "answer": every line '
    'from the first to the last word, copied EXACTLY from the book, lines separated by " / ".',
    "speaker": 'IDENTIFY THE SPEAKER: "text": a line someone says in the lesson, in quotation marks, '
    'copied from the book; "answer": who says it (and to whom, if the book says).',
    "homophone": 'HOMOPHONES: "text": a sentence with "____" and the two homophones in brackets, '
    'e.g. "The turtles go back to the ____ (sea / see)."; "answer": the right word.',
    "plural": 'PLURALS: "text": a singular noun followed by " - ______", e.g. "Tomato - ______"; '
    '"answer": its plural.',
    "affix": 'SUFFIX / PREFIX: "text": a root word followed by " - ______", e.g. "wonder - ______"; '
    '"answer": the new word, e.g. "wonderful".',
    "grammar_mark": 'UNDERLINE: "text": one COMPLETE sentence from the lesson (no blanks); "answer": '
    "the exact words to underline (for example the predicate).",
    "classify": 'CLASSIFY: "text": one complete sentence; "answer": exactly one of the categories '
    "named in the heading (for example Command, Request or Statement).",
    "rhyme": 'RHYMING WORDS: "text": a word from a poem in the passages with " - ______"; "answer": '
    "a word from the same poem that rhymes with it.",
    "passage": "COMPREHENSION: every question must be answered by the passage printed in this part "
    '(not by other lessons); "answer" uses the passage\'s own words.',
}

SYSTEM = """You set question papers for Tamil Nadu State Board schools (English medium).
You write questions only from the textbook passages given, for the standard named.
Answer only with JSON."""


@dataclass
class Slot:
    part_index: int
    slot: int
    variant: str  # "", "a" or "b"
    kind: str  # book_back or lesson
    chapter_id: str


def book_plan(pattern: dict, shares: list[dict]) -> dict[tuple[int, int], str]:
    """Which book each question comes from, so each book's marks follow its share
    (e.g. Term 1 20 %, Term 2 80 %). Going through the paper part by part, each question
    goes to the book furthest behind its share of the marks so far: the books are spread
    across every section, and the totals end as close as whole questions allow."""
    from app.papers.patterns import slot_marks as slot_marks_of

    books = [(str(s["textbook_id"]), float(s["percent"]) / 100) for s in shares if s.get("percent")]
    if len(books) <= 1:
        return {}
    plan: dict[tuple[int, int], str] = {}
    given = {b: 0.0 for b, _ in books}
    total = 0.0
    for p_index, part in enumerate(pattern.get("parts", [])):
        for slot in range(1, int(part.get("printed", 0)) + 1):
            marks = float(slot_marks_of(part, slot))
            total += marks
            # the book with the largest shortfall against its share of the marks so far
            book = max(books, key=lambda bw: (bw[1] * total - given[bw[0]], bw[1]))[0]
            plan[(p_index, slot)] = book
            given[book] += marks
    return plan


def chapter_for(ctx: dict, part_index: int, slot: int) -> str:
    """The chapter for a question: from its planned book's chosen chapters (the
    question's book share), else from all chapters in the portion."""
    book = (ctx.get("book_plan") or {}).get((part_index, slot))
    chapters = (ctx.get("chapters_by_book") or {}).get(book) or ctx.get("chapters") or []
    return chapters[(part_index + slot - 1) % len(chapters)] if chapters else ""


def slots_for_part(
    part_index: int,
    part: dict,
    share: float,
    chapters: list[str],
    rng: random.Random,
    chapter_of=None,
) -> list[Slot]:
    printed = part["printed"]
    book_back = round(share * printed)
    kinds = ["book_back"] * book_back + ["lesson"] * (printed - book_back)
    rng.shuffle(kinds)  # mix them within the part
    out = []
    for n in range(1, printed + 1):
        if chapter_of is not None:
            chapter = chapter_of(part_index, n)
        else:
            chapter = chapters[(part_index + n - 1) % len(chapters)] if chapters else ""
        variants = ["a", "b"] if part["choice"] == "either_or" else [""]
        for v in variants:
            out.append(Slot(part_index, n, v, kinds[n - 1], chapter))
    return out


def numbering(pattern: dict) -> dict[tuple[int, int], int]:
    """Question numbers across the paper: (part index, slot) -> number."""
    numbers, n = {}, 0
    for p_index, part in enumerate(pattern["parts"]):
        for slot in range(1, part["printed"] + 1):
            n += 1
            numbers[(p_index, slot)] = n
    return numbers


def _material(
    textbook_ids: list[str], chapter_ids: list[str], kind: str, limit: int
) -> list[vectors.Hit]:
    hits: list[vectors.Hit] = []
    for book in textbook_ids:
        hits += vectors.chapter_passages(book, chapter_ids, limit=limit, kind=kind)
    return hits[:limit]


def _block(prefix: str, hits: list[vectors.Hit]) -> str:
    return "\n\n".join(
        f"[{prefix}{n}] (Chapter {h.passage.chapter_number}: {h.passage.chapter_title}, page "
        f"{h.passage.page}{', BOOK BACK EXERCISE' if prefix == 'B' else ''})\n{h.passage.text}"
        for n, h in enumerate(hits, start=1)
    )


def write_questions(
    *,
    standard: int,
    subject: str,
    part: dict,
    wanted: list[Slot],
    textbook_ids: list[str],
    chapter_titles: dict[str, str],
    avoid: list[str],
    instruction: str = "",
    extras: dict | None = None,
) -> list[dict]:
    """One AI request: questions for the wanted slots of one part."""
    chapter_ids = sorted({s.chapter_id for s in wanted if s.chapter_id}) or list(chapter_titles)
    need_bb = any(s.kind == "book_back" for s in wanted)
    exercise = _material(textbook_ids, chapter_ids, "exercise", 10) if need_bb else []
    lesson = _material(textbook_ids, chapter_ids, "lesson", 12)
    if need_bb and not exercise:  # no exercises found in these chapters: write from the lesson
        for s in wanted:
            s.kind = "lesson"

    kind_label = {
        "book_back": "BOOK BACK (take it from a [B] passage)",
        "lesson": "LESSON (write it from an [L] passage)",
    }
    from app.papers.patterns import slot_marks

    item_kinds = part.get("item_kinds") or []

    def slot_extra(s) -> str:
        bits = []
        if part.get("marks_list"):
            bits.append(f"{slot_marks(part, s.slot)} mark(s)")
        if 1 <= s.slot <= len(item_kinds) and item_kinds[s.slot - 1]:
            bits.append(f'kind: "{item_kinds[s.slot - 1]}" (write this kind of item)')
        return (", " + ", ".join(bits)) if bits else ""

    slot_lines = "\n".join(
        f"- slot {s.slot}{s.variant}: {kind_label[s.kind]}, chapter: "
        f"{chapter_titles.get(s.chapter_id, 'any chapter in the portion')}{slot_extra(s)}"
        for s in wanted
    )
    marks = part["marks_each"]
    n_options = int(part.get("options") or 4)
    type_guide = TYPE_GUIDE.get(part["question_type"], TYPE_GUIDE["custom"]).replace(
        "exactly four", f"exactly {n_options}"
    )
    if extra := KIND_GUIDE.get(kind_of_part(part)):
        type_guide = f"{extra}\n{type_guide}"
    if part.get("marks_list"):  # different marks per question ("3 + 2 = 5")
        points_rule = (
            "Marking points: for each slot worth 2 or more marks, split the answer into "
            "points adding up to that slot's marks."
        )
    elif marks >= 2:
        points_rule = f"Marking points: split each answer into points adding up to {marks} marks."
    else:
        points_rule = "No marking points needed for 1-mark questions."
    example = str(part.get("example") or "").strip()
    format_rule = (
        "- FORMAT: write every question in exactly the same format as this item from the "
        "school's real paper (same structure, punctuation, blanks and option layout, with NEW "
        f'content from the book): "{example}". In "text" put only the question, without its '
        'number; put MCQ options in "options", without letters, and not in "text".'
        if example
        else ""
    )
    subparts_rule = (
        "- Write each question with lettered sub-parts like the example (a. b. or அ) ஆ)), "
        'each sub-part on its own line; the "answer" gives each sub-part\'s answer.'
        if part.get("subparts")
        else ""
    )
    either_rule = (
        '- Slots "Na" and "Nb" are two ALTERNATIVES printed with "(OR)": each is a complete '
        "question on a different topic, with its own full answer and marking points."
        if part.get("choice") == "either_or"
        else ""
    )
    passage_rule = ""
    if part.get("layout") == "passage":
        if part.get("passage"):  # the paper already has its passage: questions on it only
            passage_rule = (
                "- Every question must be answerable from this passage printed in the "
                f'paper: "{part["passage"][:2500]}"'
            )
        else:
            passage_rule = (
                "- This part prints ONE passage followed by questions on it. Return "
                '"passage": 80-150 words copied (lightly shortened) from one [L] '
                "passage, and write every question about that passage only."
            )
    marks_note = (
        "marks per question as given for each slot"
        if part.get("marks_list")
        else f"{marks} mark(s) per question"
    )
    user = f"""Standard {standard} {subject}. Part: "{part["title"]}", {marks_note}.

Question type: {type_guide}

Write one question for each slot below:
{slot_lines}

Rules:
- BOOK BACK slots: copy a question of this type printed in a [B] passage (the book's own
  end-of-unit exercise), keeping the book's wording; fix only obvious OCR errors.
- LESSON slots: write a new question, answerable from an [L] passage, in the book's language.
- Questions must be different from each other and from these existing questions:
{chr(10).join("  * " + a[:120] for a in avoid[-40:]) or "  (none)"}
- {points_rule}
- "difficulty": easy, medium or hard. "source": the passage label used, e.g. "B2" or "L5".
- Every question must be complete: a real question or instruction (Define..., Explain...,
  Why...?), never an unfinished sentence such as "Matter is made up of", unless this part is
  fill-in-the-blank. Do not repeat the part's heading in "text".
- Data in a table: write it inside "text" as rows, one per line: "| Year | Tigers |".
- No question may need a picture or diagram that the paper cannot print.
- Each slot is ONE question on its OWN topic: never ask again about a fact, word or topic
  that another question on this paper (listed above) already covers.
- Words given in brackets as choices (homophones, word choice) must ALL be real words.
- Never refer to anything not printed in the question itself (a figure, a pictograph,
  "the text", "mentioned above", "their"): give what is needed in the question.
- An item marked kind "Circle the odd one" lists 4-5 words; "Find out the wrong pair" lists
  3-4 pairs as "a) X - Y" on separate lines; the answer names the odd one / wrong pair.
{subparts_rule}
{either_rule}
{format_rule}
{passage_rule}
{f"- The teacher also asks: {instruction}" if instruction else ""}

Book back exercise passages:
{_block("B", exercise) or "(none)"}

Lesson passages:
{_block("L", lesson) or "(none)"}

Return JSON: {{"passage": "", "questions": [{{"slot": "1a", "text": "...", "options": [],
"answer": "...",
"marking_points": [{{"point": "...", "marks": 1}}], "difficulty": "medium", "source": "L1"}}]}}"""
    data = as_object(ask_json(SYSTEM, user), "questions")
    if extras is not None and part.get("layout") == "passage" and not part.get("passage"):
        extras["passage"] = " ".join(str(data.get("passage") or "").split())[:3000]
    sources = {f"B{n}": h for n, h in enumerate(exercise, 1)} | {
        f"L{n}": h for n, h in enumerate(lesson, 1)
    }
    by_slot = {f"{s.slot}{s.variant}": s for s in wanted}
    returned = [q for q in data.get("questions") or [] if str(q.get("text") or "").strip()]
    # Match each question to its slot. The AI may write the slot as "1", "1a",
    # "slot 1", "IX-a 1" or 1; questions it labels in a way that matches nothing
    # fill the remaining slots in order, so nothing it wrote is thrown away.
    matched: list[tuple[Slot, dict]] = []
    leftover: list[dict] = []
    for q in returned:
        found = re.search(r"(\d+)\s*\(?([ab])?\)?\s*$", str(q.get("slot", "")).strip().lower())
        key = f"{found.group(1)}{found.group(2) or ''}" if found else ""
        slot = by_slot.pop(key, None)
        if slot is None:
            leftover.append(q)
        else:
            matched.append((slot, q))
    for slot in list(by_slot.values()):
        if not leftover:
            break
        matched.append((slot, leftover.pop(0)))
        by_slot.pop(f"{slot.slot}{slot.variant}")
    out = []
    for slot, q in sorted(matched, key=lambda m: (m[0].slot, m[0].variant)):
        options = [tidy(clean_option(o)) for o in q.get("options") or [] if clean_option(o)]
        text = clean_question_text(str(q.get("text") or ""), bool(options), part.get("title", ""))
        if not text:
            continue
        hit = sources.get(str(q.get("source", "")).strip().upper())
        if part["question_type"] == "mcq":
            options = options[:n_options]  # never padded with empty options; the checks count them
        points = []
        for p in q.get("marking_points") or []:
            try:
                points.append({"point": tidy(str(p["point"]).strip()), "marks": float(p["marks"])})
            except (KeyError, TypeError, ValueError):
                continue
        out.append(
            {
                "part_index": slot.part_index,
                "slot": slot.slot,
                "variant": slot.variant,
                "kind": slot.kind
                if (slot.kind == "lesson" or (hit and hit.passage.kind == "exercise"))
                else "lesson",
                "question_type": part["question_type"],
                "marks": slot_marks(part, slot.slot),
                "text": tidy(text),
                "options": arrange_options(
                    options,
                    seed=f"{text}|{slot.slot}{slot.variant}",
                    keep_order=kind_of_part(part) == "statement_reason",
                ),
                "answer": tidy(str(q.get("answer") or "").strip()),
                "marking_points": points if slot_marks(part, slot.slot) >= 2 else [],
                "chapter_id": hit.passage.chapter_id if hit else slot.chapter_id,
                "page": hit.passage.page if hit else 0,
                "difficulty": q.get("difficulty")
                if q.get("difficulty") in ("easy", "medium", "hard")
                else "medium",
            }
        )
    return out


def write_checked(
    *,
    part: dict,
    wanted: list[Slot],
    avoid: list[str],
    instruction: str = "",
    extras: dict | None = None,
    avoid_answers: list[str] | None = None,
    sample_questions: list[str] | None = None,
    **context,
) -> list[dict]:
    """write_questions, then the quality checks: questions that fail are written
    once more, with the AI told exactly what was wrong with each."""
    extras = {} if extras is None else extras
    first = write_questions(
        part=part, wanted=wanted, avoid=avoid, instruction=instruction, extras=extras, **context
    )
    passage = part.get("passage") or extras.get("passage", "")
    good, retry, reasons = [], [], []
    accepted = list(avoid)
    accepted_answers = list(avoid_answers or [])
    by_key = {(s.slot, s.variant): s for s in wanted}
    for q in first:
        issues = question_problems(
            q, part, accepted, passage, accepted_answers, sample_questions or []
        )
        if issues:
            retry.append(by_key[(q["slot"], q["variant"])])
            reasons.append(
                f'slot {q["slot"]}{q["variant"]} ("{q["text"][:80]}"): {"; ".join(issues)}'
            )
        else:
            good.append(q)
            accepted.append(q["text"])
            accepted_answers.append(q.get("answer", ""))
    written = {(q["slot"], q["variant"]) for q in first}
    retry += [s for s in wanted if (s.slot, s.variant) not in written]  # nothing came back
    if not retry:
        return good
    note = (
        (
            "Your previous questions for these slots had problems; write NEW ones without them:\n"
            + "\n".join(reasons)
        )
        if reasons
        else ""
    )
    second = write_questions(
        part={**part, "passage": passage},
        wanted=retry,
        avoid=accepted,
        instruction="\n".join(x for x in (instruction, note) if x),
        extras={},
        **context,
    )
    replaced = {(q["slot"], q["variant"]) for q in second}
    keep_first = [
        q for q in first if (q["slot"], q["variant"]) not in replaced and q not in good
    ]  # still better than an empty place; the checks flag it
    return sorted(good + second + keep_first, key=lambda q: (q["slot"], q["variant"]))


# ------------------------------------------------------------------ the whole paper


def paper_context(db, paper: QuestionPaper) -> dict:
    exam = db.get(Exam, paper.exam_id)
    from app.models import Subject

    subject = db.get(Subject, exam.subject_id)
    chapters = exam.portion_chapter_ids or [
        str(c.id)
        for t in exam.textbook_ids
        for c in db.scalars(select(Chapter).where(Chapter.textbook_id == uuid.UUID(t)))
    ]
    # The chosen chapters grouped by book (a book with none ticked: all its chapters).
    chapters_by_book: dict[str, list[str]] = {}
    for t in exam.textbook_ids:
        in_book = [
            str(c.id)
            for c in db.scalars(
                select(Chapter).where(Chapter.textbook_id == uuid.UUID(t)).order_by(Chapter.number)
            )
        ]
        chosen = [c for c in in_book if c in set(exam.portion_chapter_ids or [])]
        chapters_by_book[t] = chosen or in_book
    shares = exam.book_shares or [
        {"textbook_id": t, "percent": 100 // max(1, len(exam.textbook_ids))}
        for t in exam.textbook_ids
    ]
    titles = (
        {
            str(c.id): f"Chapter {c.number}: {c.title}"
            for c in db.scalars(
                select(Chapter).where(
                    Chapter.id.in_(
                        [uuid.UUID(c) for c in {*chapters, *sum(chapters_by_book.values(), [])}]
                    )
                )
            )
        }
        if chapters
        else {}
    )
    return {
        "exam": exam,
        "standard": exam.standard,
        "subject": subject.name if subject else "",
        "textbook_ids": [
            t for t in exam.textbook_ids if db.get(Textbook, uuid.UUID(t)) is not None
        ],
        "chapters": [c for c in chapters if c in titles],
        "titles": titles,
        "share": BOOK_BACK_SHARE.get(exam.difficulty, 0.8),
        "book_shares": shares,
        "chapters_by_book": chapters_by_book,
        # Which book each question comes from (empty with one book: everything from it).
        "book_plan": book_plan(paper.pattern or {}, shares),
    }


def generate_paper_job(payload: dict, progress) -> str:
    school_id, paper_id = uuid.UUID(payload["school_id"]), uuid.UUID(payload["paper_id"])
    with school_session(school_id) as db:
        paper = db.get(QuestionPaper, paper_id)
        ctx = paper_context(db, paper)
        pattern = paper.pattern
        paper.status, paper.progress, paper.message = "generating", 2, "Planning the paper..."
        db.execute(delete(PaperQuestion).where(PaperQuestion.paper_id == paper.id))
        db.commit()
    if not ctx["textbook_ids"] or not ctx["chapters"]:
        raise ValueError("The exam has no textbook chapters in its portion.")

    rng = random.Random(str(paper_id))
    written: list[dict] = []
    failed: list[str] = []
    parts = pattern["parts"]
    for i, part in enumerate(parts):
        message = f"Writing {part['label']}: {part['title']} ({i + 1} of {len(parts)})"
        progress(5 + int(90 * i / len(parts)), message)
        with school_session(school_id) as db:
            p = db.get(QuestionPaper, paper_id)
            p.progress, p.message = 5 + int(90 * i / len(parts)), message
            db.commit()
        slots = slots_for_part(
            i, part, ctx["share"], ctx["chapters"], rng, lambda p, n: chapter_for(ctx, p, n)
        )
        part = {**part, "passage": ""}  # a fresh paper gets a fresh passage
        extras: dict = {}
        try:
            questions = write_checked(
                standard=ctx["standard"],
                subject=ctx["subject"],
                part=part,
                wanted=slots,
                textbook_ids=ctx["textbook_ids"],
                chapter_titles=ctx["titles"],
                avoid=[q["text"] for q in written],
                avoid_answers=[q["answer"] for q in written],
                sample_questions=pattern.get("sample_questions") or [],
                extras=extras,
            )
        except Exception as exc:  # one part failing doesn't stop the rest of the paper
            log.warning("paper %s: %s failed: %s", paper_id, part["label"], exc)
            failed.append(part["label"])
            questions = []
        written += questions
        with school_session(school_id) as db:
            for q in questions:
                db.add(PaperQuestion(school_id=school_id, paper_id=paper_id, **q))
            p = db.get(QuestionPaper, paper_id)
            parts_now = [dict(x) for x in p.pattern["parts"]]
            parts_now[i]["passage"] = extras.get("passage", "")
            p.pattern = {**p.pattern, "parts": parts_now}  # a new dict, so it is saved
            db.commit()

    with school_session(school_id) as db:
        paper = db.get(QuestionPaper, paper_id)
        total = sum(p["printed"] * (2 if p["choice"] == "either_or" else 1) for p in parts)
        if failed and len(failed) == len(parts):
            raise RuntimeError("The AI could not write any part of the paper. Please try again.")
        paper.progress, paper.message = 97, "Reviewing the whole paper..."
        db.commit()
    reviewed: list[str] = []
    try:  # best effort: a failed review leaves the paper as written
        from app.papers.review import review_paper

        with school_session(school_id) as db:
            reviewed = review_paper(
                db, db.get(QuestionPaper, paper_id), ctx["standard"], ctx["subject"]
            )
            db.commit()
    except Exception as exc:
        log.warning("paper %s: review skipped: %s", paper_id, exc)
    with school_session(school_id) as db:
        paper = db.get(QuestionPaper, paper_id)
        paper.status, paper.progress = "draft", 100
        paper.message = (
            f"Wrote {len(written)} of {total} questions."
            + (f" The review corrected {len(reviewed)}." if reviewed else "")
            + (f" Couldn't write {', '.join(failed)} this time." if failed else "")
            + (" Use 'Fill missing questions' for the rest." if len(written) < total else "")
        )
        db.commit()
        return paper.message


OPTION_LETTER = re.compile(r"^\s*(?:\(?[a-eA-E][.)]|\([a-eA-E]\)|[அஆஇஈஉ]\)|\([அஆஇஈஉ]\))\s*")


def tidy(text: str) -> str:
    """Repairs text the AI or a source wrote oddly: "\\u2220" codes become symbols (∠),
    doubled Tamil vowel signs ("வாான்" -> "வான்") and stray "-." after a word ("Fertile-.")."""
    text = re.sub(r"\\+u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), str(text))
    text = re.sub(r"([\u0BBE-\u0BCD])\1+", r"\1", text)
    text = re.sub(r"\s*-\s*\.(?=\s|$)", " -", text)
    # A table written on one line ("| Car | 7 | | Van | 3 |") becomes one row per line.
    return re.sub(r"\|[ \t]+\|(?=[ \t]*[^|\s])", "|\n|", text)


KEEP_LAST = re.compile(r"^(?:all|none|both) (?:of )?(?:these|the above|of the above)\b", re.I)


def arrange_options(options: list[str], seed: str, keep_order: bool = False) -> list[str]:
    """Mixes the options so the correct one isn't usually first; "All of these" style
    options stay last, and fixed sets (Statement / Reason) keep their order."""
    if keep_order or len(options) < 3:
        return options
    import random

    last = [o for o in options if KEEP_LAST.search(o)]
    rest = [o for o in options if o not in last]
    random.Random(seed).shuffle(rest)
    return rest + last


def clean_option(option: str) -> str:
    """An option without a letter the AI copied in ("a. Sad" -> "Sad"): the paper adds its own."""
    return OPTION_LETTER.sub("", " ".join(str(option).split())).strip()


def clean_question_text(text: str, has_options: bool, heading: str = "") -> str:
    """The question alone: without a number the AI copied in ("1.", "1)", "Q1."), without
    the part's heading copied in front, and, when the options are given separately, without
    the options repeated. Line breaks are kept (tables, sub-parts, Statement / Reason)."""
    lines = [" ".join(line.split()) for line in str(text).replace("\r", "").split("\n")]
    text = "\n".join(line for line in lines if line).strip()
    text = re.sub(r"^(?:q(?:uestion)?\s*)?\(?\d{1,2}\s*[\).:\-]\s*", "", text, flags=re.I)
    if heading:  # "Fill in the blanks with Correct homophone: The ____" -> "The ____"
        head = re.escape(" ".join(heading.split()).rstrip(".:"))
        text = re.sub(rf"^{head}[\s.:\-–]*", "", text, flags=re.I) or text
    if has_options:  # "Astonished - a. Surprised b. Frightened" -> "Astonished -"
        cut = re.search(r"\s\(?[aA][\.\)]\s.*\s\(?[bB][\.\)]\s", text)
        if cut:
            text = text[: cut.start()].rstrip()
    return text.strip()


def clean_number(text: str) -> int | None:
    match = re.search(r"\d+", text)
    return int(match.group()) if match else None
