"""Working on a paper: checking it, changing questions, undo, and the chat editor.

Every change first saves a snapshot (PaperRevision), so "Undo" always restores
the paper exactly as it was. The AI never edits the paper directly: the chat
editor turns a message into a list of operations, which are checked and then
applied by this code.
"""

import logging
import re
import uuid

from sqlalchemy import delete, select

from app.ai.llm import as_object, ask_json
from app.models import PaperQuestion, PaperRevision, QuestionPaper
from app.papers import patterns as rules
from app.papers.generate import Slot, chapter_for, numbering, paper_context, write_checked
from app.papers.quality import problems as question_problems

log = logging.getLogger("exam_assistant.papers")
KEEP_REVISIONS = 25
COLUMNS = (
    "part_index",
    "slot",
    "variant",
    "kind",
    "question_type",
    "marks",
    "text",
    "options",
    "answer",
    "marking_points",
    "chapter_id",
    "page",
    "difficulty",
)


def questions_of(db, paper: QuestionPaper) -> list[PaperQuestion]:
    return list(
        db.scalars(
            select(PaperQuestion)
            .where(PaperQuestion.paper_id == paper.id)
            .order_by(PaperQuestion.part_index, PaperQuestion.slot, PaperQuestion.variant)
        )
    )


def expected_slots(pattern: dict) -> list[tuple[int, int, str]]:
    out = []
    for i, part in enumerate(pattern["parts"]):
        variants = ["a", "b"] if part["choice"] == "either_or" else [""]
        out += [(i, n, v) for n in range(1, part["printed"] + 1) for v in variants]
    return out


# ------------------------------------------------------------------ checking


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}


def printed_name(pattern: dict, part_index: int, slot: int, variant: str = "") -> str:
    """The question as the paper prints it: "Question 7" when numbers run through
    the paper, "Question II.3" when each part starts again at 1."""
    if pattern.get("numbering") == "per_part":
        label = pattern["parts"][part_index]["label"].replace("Part ", "")
        return f"Question {label}.{slot}{variant}"
    return f"Question {numbering(pattern).get((part_index, slot), '?')}{variant}"


GENERIC_WORDS = {
    "following",
    "answer",
    "questions",
    "question",
    "write",
    "explain",
    "define",
    "describe",
    "given",
    "correct",
    "sentence",
    "sentences",
    "words",
    "about",
    "their",
    "there",
    "which",
    "these",
    "those",
    "under",
    "between",
    "different",
    "number",
    "numbers",
    "called",
    "என்னும்",
    "எழுதுக",
    "விடையளி",
    "யாவை",
    "என்ன",
}


def book_split(db, paper: QuestionPaper) -> list[dict]:
    """Each book's share of the paper's marks: what the exam asks for and what the paper
    has (printed questions, from each question's chapter)."""
    from app.models import Chapter, Exam, Textbook
    from app.papers.patterns import slot_marks

    exam = db.get(Exam, paper.exam_id)
    shares = exam.book_shares or []
    if len(shares) <= 1:
        return []
    parts = paper.pattern.get("parts", [])
    book_of_chapter = {}
    chapter_ids = {q.chapter_id for q in questions_of(db, paper) if q.chapter_id}
    if chapter_ids:
        for c in db.scalars(select(Chapter).where(Chapter.id.in_(chapter_ids))):
            book_of_chapter[c.id] = str(c.textbook_id)
    marks = {str(s["textbook_id"]): 0.0 for s in shares}
    counted = set()
    for q in questions_of(db, paper):
        key = (q.part_index, q.slot)  # either/or alternatives count once
        if key in counted or q.part_index >= len(parts):
            continue
        counted.add(key)
        book = book_of_chapter.get(q.chapter_id)
        if book in marks:
            marks[book] += slot_marks(parts[q.part_index], q.slot)
    total = sum(slot_marks(p, n) for p in parts for n in range(1, p["printed"] + 1)) or 1
    return [
        {
            "textbook_id": str(s["textbook_id"]),
            "title": getattr(db.get(Textbook, uuid.UUID(str(s["textbook_id"]))), "title", ""),
            "percent": s["percent"],
            "target_marks": round(total * s["percent"] / 100, 1),
            "marks": marks[str(s["textbook_id"])],
            "actual_percent": round(100 * marks[str(s["textbook_id"])] / total),
        }
        for s in shares
    ]


def check(db, paper: QuestionPaper, portion: list[str], share: float) -> list[dict]:
    """Problems with the paper. level "error" blocks submitting; "warning" doesn't."""
    issues: list[dict] = []
    pattern, questions = paper.pattern, questions_of(db, paper)

    def add(level, message, q=None):
        issues.append({"level": level, "message": message, "question_id": str(q.id) if q else None})

    for problem in rules.problems(pattern):
        add("error", problem)
    have = {(q.part_index, q.slot, q.variant): q for q in questions}
    for key in expected_slots(pattern):
        if key not in have:
            part = pattern["parts"][key[0]]
            add(
                "error",
                f"{printed_name(pattern, key[0], key[1], key[2])} is missing.",
            )
    expected = set(expected_slots(pattern))
    for q in questions:
        name = printed_name(pattern, q.part_index, q.slot, q.variant)
        if (q.part_index, q.slot, q.variant) not in expected:
            add("error", f"{name} is no longer in the pattern; remove it.", q)
            continue
        part = pattern["parts"][q.part_index]
        others = [o.text for o in questions if o.id != q.id]
        others_answers = [o.answer for o in questions if o.id != q.id]
        q_dict = {
            "slot": q.slot,
            "text": q.text,
            "answer": q.answer,
            "options": q.options,
            "marking_points": q.marking_points,
        }
        for problem in question_problems(
            q_dict,
            part,
            others,
            part.get("passage", ""),
            others_answers,
            pattern.get("sample_questions") or [],
        ):
            if "must add up to" in problem:
                continue  # reported below, with the totals
            add("error", f"{name}: {problem}.", q)
        part = pattern["parts"][q.part_index]
        from app.papers.patterns import slot_marks

        if q.marks != slot_marks(part, q.slot):
            add(
                "error",
                f"{name} carries {q.marks} marks, but {part['label']} gives "
                f"{slot_marks(part, q.slot)} for this question.",
                q,
            )
        if q.marks >= 2 and q.marking_points:
            total = sum(float(p.get("marks", 0)) for p in q.marking_points)
            if abs(total - q.marks) > 0.01:
                add("error", f"{name}: the marking points add up to {total:g}, not {q.marks}.", q)
        elif q.marks >= 2:
            add("warning", f"{name} has no marking points in the answer key.", q)
        if portion and q.chapter_id and q.chapter_id not in portion:
            add("warning", f"{name} comes from a chapter outside the portion.", q)
    # The same topic running through many questions (e.g. "length" in six of them).
    from app.papers.quality import words

    counts: dict[str, int] = {}
    for q in questions:
        for w in {w for w in words(q.text) if len(w) >= 5 and w not in GENERIC_WORDS}:
            counts[w] = counts.get(w, 0) + 1
    for word, n in sorted(counts.items(), key=lambda kv: -kv[1])[:3]:
        if n >= 4:
            add("warning", f'The topic "{word}" appears in {n} questions: consider other topics.')
    for b in book_split(db, paper) if questions else []:
        off = abs(b["marks"] - b["target_marks"])
        total = b["target_marks"] * 100 / max(b["percent"], 1)
        if off > max(5.0, total * 0.10):
            add(
                "warning",
                f"{b['title'] or 'A book'}: {b['actual_percent']} % of the marks, but the exam "
                f"asks for {b['percent']} %. Write the paper again or change some questions.",
            )
    actual, expected = paper_marks(pattern, questions), pattern.get("total_marks", 0)
    if actual != expected:
        add("error", f"The paper adds up to {actual} marks, but it must be {expected} marks.")
    marks = sum(q.marks for q in questions if not q.variant or q.variant == "a")
    if marks:
        book_back = sum(
            q.marks
            for q in questions
            if q.kind == "book_back" and (not q.variant or q.variant == "a")
        )
        actual, target = round(100 * book_back / marks), round(100 * share)
        if abs(actual - target) > 10:
            add(
                "warning",
                f"{actual}% of the marks are book back questions; this difficulty "
                f"aims for about {target}%.",
            )
    return issues


def paper_marks(pattern: dict, questions: list) -> int:
    """The marks a student can score: in each part, the marks of the questions that
    are answered (to_answer of them; one of each either/or pair)."""
    total = 0
    for i, part in enumerate(pattern["parts"]):
        slots: dict[int, int] = {}
        for q in questions:
            if q.part_index == i and q.variant in ("", "a"):
                slots[q.slot] = q.marks
        best = sorted(slots.values(), reverse=True)[: part["to_answer"]]
        total += sum(best)
    return total


# ------------------------------------------------------------------ snapshots and undo


def snapshot(db, paper: QuestionPaper, label: str) -> None:
    db.add(
        PaperRevision(
            school_id=paper.school_id,
            paper_id=paper.id,
            label=label[:200],
            pattern=paper.pattern,
            questions=[
                {"id": str(q.id), **{c: getattr(q, c) for c in COLUMNS}}
                for q in questions_of(db, paper)
            ],
        )
    )
    db.flush()
    old = list(
        db.scalars(
            select(PaperRevision.id)
            .where(PaperRevision.paper_id == paper.id)
            .order_by(PaperRevision.created_at.desc())
            .offset(KEEP_REVISIONS)
        )
    )
    if old:
        db.execute(delete(PaperRevision).where(PaperRevision.id.in_(old)))


def undo(db, paper: QuestionPaper) -> str | None:
    """Restores the paper to before the last change. Returns what was undone."""
    last = db.scalar(
        select(PaperRevision)
        .where(PaperRevision.paper_id == paper.id)
        .order_by(PaperRevision.created_at.desc())
        .limit(1)
    )
    if last is None:
        return None
    db.execute(delete(PaperQuestion).where(PaperQuestion.paper_id == paper.id))
    db.flush()
    for q in last.questions:  # restored with their original ids
        q = dict(q)
        qid = uuid.UUID(q.pop("id")) if q.get("id") else uuid.uuid4()
        db.add(PaperQuestion(id=qid, school_id=paper.school_id, paper_id=paper.id, **q))
    paper.pattern = last.pattern
    label = last.label
    db.delete(last)
    return label


# ------------------------------------------------------------------ changing questions

MODES = {
    "different": "Write a DIFFERENT question from the one it replaces.",
    "harder": "Write a HARDER question than the one it replaces (needs more thinking).",
    "easier": "Write an EASIER question than the one it replaces (simple recall).",
}


def regenerate(
    db,
    paper: QuestionPaper,
    question: PaperQuestion,
    mode: str = "different",
    instruction: str = "",
) -> PaperQuestion:
    ctx = paper_context(db, paper)
    part = paper.pattern["parts"][question.part_index]
    slot = Slot(
        question.part_index,
        question.slot,
        question.variant,
        question.kind,
        question.chapter_id or (ctx["chapters"][0] if ctx["chapters"] else ""),
    )
    note = f"{MODES.get(mode, MODES['different'])} It replaces: {question.text}"
    if instruction:
        note += f" The teacher asks: {instruction}"
    written = write_checked(
        standard=ctx["standard"],
        subject=ctx["subject"],
        part=part,
        wanted=[slot],
        textbook_ids=ctx["textbook_ids"],
        chapter_titles=ctx["titles"],
        avoid=[q.text for q in questions_of(db, paper)],
        avoid_answers=[q.answer for q in questions_of(db, paper)],
        sample_questions=paper.pattern.get("sample_questions") or [],
        instruction=note,
    )
    if not written:
        raise ValueError("The AI couldn't write a replacement. Try again or edit it yourself.")
    for column, value in written[0].items():
        setattr(question, column, value)
    return question


def fill_missing(db, paper: QuestionPaper) -> int:
    """Writes questions for every empty slot. Returns how many were added."""
    ctx = paper_context(db, paper)
    have = {(q.part_index, q.slot, q.variant) for q in questions_of(db, paper)}
    missing = [k for k in expected_slots(paper.pattern) if k not in have]
    added = 0
    for part_index in sorted({k[0] for k in missing}):
        part = paper.pattern["parts"][part_index]
        target_bb = round(ctx["share"] * part["printed"])
        current_bb = len(
            {
                (q.slot)
                for q in questions_of(db, paper)
                if q.part_index == part_index and q.kind == "book_back"
            }
        )
        wanted = []
        for _, slot, variant in [k for k in missing if k[0] == part_index]:
            kind = "book_back" if current_bb < target_bb else "lesson"
            if not variant or variant == "a":
                current_bb += kind == "book_back"
            chapter = chapter_for(ctx, part_index, slot)  # from the question's planned book
            wanted.append(Slot(part_index, slot, variant, kind, chapter))
        for q in write_checked(
            standard=ctx["standard"],
            subject=ctx["subject"],
            part=part,
            wanted=wanted,
            textbook_ids=ctx["textbook_ids"],
            chapter_titles=ctx["titles"],
            avoid=[q.text for q in questions_of(db, paper)],
            avoid_answers=[q.answer for q in questions_of(db, paper)],
            sample_questions=paper.pattern.get("sample_questions") or [],
        ):
            db.add(PaperQuestion(school_id=paper.school_id, paper_id=paper.id, **q))
            added += 1
        db.flush()
    return added


# ------------------------------------------------------------------ the chat editor

EDITOR_SYSTEM = """You help a teacher edit a school question paper by turning their message
into precise operations. You never write questions yourself here; another step does.
Answer only with JSON."""

EDITOR_PROMPT = """The paper (question numbers, part, type, marks, kind and the start of
each question):
{outline}

Each line starts with the question's Q number, then its number as printed on the paper.
The teacher may use either: "question 7", or the printed number such as "II 3",
"question 3 in part II" or "IX a 2". In operations, always give the Q number.

The pattern's parts:
{parts}

The teacher says: "{message}"

Turn this into operations (any number, in order). Allowed operations:
- {{"op": "replace", "number": 7, "variant": "", "mode": "different",
   "instruction": "about friction"}}
  mode is "different", "harder" or "easier"; variant is "a"/"b" for either/or
  questions, else "".
- {{"op": "remove", "number": 3, "variant": ""}}   (leaves the slot empty)
- {{"op": "fill_missing"}}   (writes questions for every empty slot)
- {{"op": "edit", "number": 5, "variant": "", "text": "...", "answer": "...", "options": []}}
  only when the teacher dictates exact wording.
- {{"op": "replace_all_in_part", "part": "Part II", "mode": "different", "instruction": ""}}

The paper's PATTERN (its parts, marks, number of questions and choices) is set by the
principal and can't be changed here. If the teacher asks to change it, return no
operations and say in "reply" that the principal sets the pattern; offer to change
questions instead.
If the message is a question or needs no change, return no operations and answer it in "reply".
"reply" is one or two friendly sentences saying what you will do (or answering the question).

Return JSON: {{"reply": "...", "operations": [...]}}"""


def outline(db, paper: QuestionPaper) -> str:
    numbers = numbering(paper.pattern)
    lines = []
    for q in questions_of(db, paper):
        part = paper.pattern["parts"][q.part_index]
        printed = printed_name(paper.pattern, q.part_index, q.slot, q.variant)[9:]
        lines.append(
            f"Q{numbers.get((q.part_index, q.slot), '?')}{q.variant} = printed {printed} "
            f"({part['label']}, "
            f"{q.question_type}, {q.marks} mark, {q.kind.replace('_', ' ')}): {q.text[:90]}"
        )
    return "\n".join(lines) or "(no questions yet)"


def _find(db, paper, number, variant) -> PaperQuestion | None:
    numbers = {v: k for k, v in numbering(paper.pattern).items()}
    try:
        key = numbers.get(int(number))
    except (TypeError, ValueError):
        return None
    if key is None:
        return None
    candidates = [
        q
        for q in questions_of(db, paper)
        if (q.part_index, q.slot) == key and (not variant or q.variant == variant)
    ]
    return candidates[0] if candidates else None


def _part_index(paper, label: str) -> int | None:
    label = str(label or "").strip().lower()
    for i, part in enumerate(paper.pattern["parts"]):
        if part["label"].lower() == label or part["title"].lower() == label:
            return i
    return None


def apply_operations(db, paper: QuestionPaper, operations: list[dict]) -> list[str]:
    """Applies checked operations. Returns one line per change made (or refused)."""
    done: list[str] = []
    for op in operations[:12]:
        kind = op.get("op")
        number, variant = op.get("number"), str(op.get("variant") or "").lower()
        try:
            if kind in ("replace", "remove", "edit"):
                q = _find(db, paper, number, variant)
                if q is None:
                    done.append(f"There is no question {number}{variant}.")
                    continue
                if kind == "replace":
                    regenerate(
                        db,
                        paper,
                        q,
                        str(op.get("mode") or "different"),
                        str(op.get("instruction") or ""),
                    )
                    done.append(f"Wrote a new question {number}{variant}.")
                elif kind == "remove":
                    db.delete(q)
                    done.append(f"Removed question {number}{variant}; its place is empty now.")
                else:
                    for field in ("text", "answer", "options"):
                        if op.get(field):
                            setattr(q, field, op[field] if field == "options" else str(op[field]))
                    done.append(f"Changed question {number}{variant} as you dictated.")
            elif kind == "fill_missing":
                done.append(f"Filled {fill_missing(db, paper)} empty places.")
            elif kind == "replace_all_in_part":
                index = _part_index(paper, op.get("part"))
                if index is None:
                    done.append(f"There is no part called {op.get('part')}.")
                    continue
                for q in [q for q in questions_of(db, paper) if q.part_index == index]:
                    regenerate(
                        db,
                        paper,
                        q,
                        str(op.get("mode") or "different"),
                        str(op.get("instruction") or ""),
                    )
                done.append(f"Wrote new questions for {paper.pattern['parts'][index]['label']}.")
            elif kind == "change_part":
                done.append(
                    "The paper's pattern is set by the principal, so I can't change it. "
                    "I can change the questions in it."
                )
        except Exception as exc:
            log.info("paper operation %s failed: %s", op, exc)
            done.append(f"Couldn't do {kind} {number or ''}: {exc}")
        db.flush()
    return done


def chat_edit(db, paper: QuestionPaper, message: str) -> tuple[str, list[str]]:
    parts = "\n".join(
        f"{p['label']}: {p['title']}, {p['printed']} printed, answer "
        f"{p['to_answer']}, {p['marks_each']} mark(s) each, choice {p['choice']}"
        for p in paper.pattern["parts"]
    )
    plan = as_object(
        ask_json(
            EDITOR_SYSTEM,
            EDITOR_PROMPT.format(
                outline=outline(db, paper), parts=parts, message=message.replace('"', "'")
            ),
        ),
        "operations",
    )
    operations = [op for op in plan.get("operations") or [] if isinstance(op, dict)]
    reply = str(plan.get("reply") or "").strip()
    return reply, (apply_operations(db, paper, operations) if operations else [])
