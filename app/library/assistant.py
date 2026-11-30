"""The book assistant: understands the request, gathers the right material, answers.

1. Plan (no AI call, see planner.py): what kind of task it is and which chapters.
2. Gather: for making questions or summaries, passages spread across the whole
   chapter in page order; for other questions, the passages most similar to the
   question (Qdrant search), limited to the chosen book and chapters.
3. Answer: one AI call with instructions for that kind of task. Facts must come
   from the book, cited [1], [2]...; teaching tips may be added, clearly marked.
"""

import logging
import re
import time
from dataclasses import dataclass

from app.ai.llm import ask_json
from app.library import vectors
from app.library.embeddings import get_embedder
from app.library.planner import ChapterInfo, Plan, plan_request

log = logging.getLogger("exam_assistant.chat")
SIMILAR = 8  # passages for an ordinary question
CHAPTER_SPREAD = 14  # passages across a chapter, for questions or a summary

SYSTEM = """You are a friendly, capable assistant for a teacher in a Tamil Nadu State Board
school. You help with one textbook, using the book outline and the numbered passages given.

How to answer:
- Every fact about the subject must come from the outline or the passages. Cite the
  passages you use like [2] or [1][3], right after the sentence or question they support.
- You may add practical teaching suggestions (how to explain, a class activity, a common
  student mistake), but put them under a heading "Teaching tip" and keep them general.
- Questions about the book's structure (number of chapters, titles, page ranges, which
  chapter covers a topic) are answered from the outline, with no citations.
- If the passages truly do not contain what is asked, say so plainly in one sentence, set
  "found" to false, and suggest what the teacher could ask instead. Never invent facts.
- Write clearly in simple English for a teacher. Use short paragraphs, "-" bullet points
  or numbered lists. Use **bold** for key terms. No tables.
- Answer only with JSON: {"answer": "...", "used": [passage numbers cited], "found": true}"""

# For streaming the answer is written as plain text, so it can appear word by word.
STREAM_SYSTEM = SYSTEM.replace(
    '- Answer only with JSON: {"answer": "...", "used": [passage numbers cited], "found": true}',
    "- Write the answer directly as plain text (not JSON), citing passages as [1], [2].",
)

TASK_GUIDE = {
    "questions": """The teacher wants questions made from the passages.
- Make exactly {count} questions unless they ask otherwise, all answerable from the passages.
- Use the type they ask for. For "choose the correct answer" / MCQ: a numbered question,
  then four options on separate lines "(a) ...", "(b) ...", "(c) ...", "(d) ...", exactly one
  correct, with believable wrong options; then a line "Answer: (x) ..." and the citation.
- Fill in the blanks: a sentence with "______" and "Answer: ...". True or false: a statement
  and "Answer: True/False". Short or long answers: the question and a model answer in
  1-3 sentences (short) or a short paragraph (long).
- Cover different parts of the chapter, mix easy and harder questions, and number them
  1, 2, 3... Put a blank line between questions.""",
    "summary": """The teacher wants a summary or key points of the passages.
- Start with one sentence on what the chapter is about, then the main ideas as "-" bullet
  points in the book's order, then **Key terms** with a one-line meaning each, if any.""",
    "structure": "The teacher is asking about the book's structure: answer from the outline.",
    "content": "Answer the teacher's question directly first, then add useful detail.",
}


@dataclass
class Answer:
    text: str
    found: bool
    citations: list[dict]


def _passage_block(hits: list[vectors.Hit]) -> str:
    return "\n\n".join(
        f"[{n}] (Chapter {h.passage.chapter_number}: {h.passage.chapter_title}, "
        f"page {h.passage.page})\n{h.passage.text}"
        for n, h in enumerate(hits, start=1)
    )


def _gather(
    plan: Plan, question: str, history: list[dict], textbook_id: str, scope: list[str] | None
) -> list[vectors.Hit]:
    """Chooses passages for the plan. scope = the conversation's chosen chapters."""
    if plan.task in ("greeting", "structure"):
        return []
    chapters = plan.chapter_ids or scope or []
    if scope:  # never step outside the chapters the conversation was started with
        chapters = [c for c in chapters if c in scope] or scope
    if plan.task in ("questions", "summary") and chapters:
        return vectors.chapter_passages(textbook_id, chapters, limit=CHAPTER_SPREAD)
    previous = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
    text = f"{previous}\n{question}" if plan.follow_up and previous else question
    limit = CHAPTER_SPREAD if plan.task in ("questions", "summary") else SIMILAR
    return vectors.search(get_embedder().query(text), textbook_id, chapters or None, limit=limit)


@dataclass
class Prepared:
    """Everything decided before the AI writes: the plan, the passages and the prompt."""

    plan: Plan
    hits: list[vectors.Hit]
    user: str

    def citations(self, used: list) -> list[dict]:
        numbers = []
        for n in used:
            try:
                if 1 <= int(n) <= len(self.hits) and int(n) not in numbers:
                    numbers.append(int(n))
            except (TypeError, ValueError):
                continue
        return [
            {
                "n": n,
                "chapter_number": self.hits[n - 1].passage.chapter_number,
                "chapter_title": self.hits[n - 1].passage.chapter_title,
                "page": self.hits[n - 1].passage.page,
                "text": self.hits[n - 1].passage.text[:600],
            }
            for n in sorted(numbers)
        ]

    def finish_text(self, text: str) -> Answer:
        """For a streamed (plain text) answer: the citations are the [n] marks in it."""
        text = text.strip() or "I couldn't put together an answer. Please rephrase."
        used = [int(n) for n in re.findall(r"\[(\d{1,2})\]", text)]
        found = not NOT_FOUND.search(text[:400])
        return Answer(text, found, self.citations(used))


NOT_FOUND = re.compile(
    r"\b(do(?:es)?n['’]t|do(?:es)? not)\s+(cover|contain|mention|include)\b", re.I
)


def prepare_answer(
    *,
    question: str,
    textbook_title: str,
    textbook_id: str,
    chapter_ids: list[str] | None,
    history: list[dict],
    chapters: list[ChapterInfo] | None = None,
) -> Prepared:
    """history: earlier messages, [{"role", "content"}], oldest first.
    chapters: every chapter of the book (for the outline and for "chapter 2" references).
    chapter_ids: the chapters this conversation is limited to (None = whole book)."""
    chapters = chapters or []
    plan = plan_request(question, chapters, history)
    started = time.monotonic()
    hits = _gather(plan, question, history, textbook_id, chapter_ids)
    log.info(
        "chat: task=%s chapters=%d follow_up=%s, %d passages in %.1fs",
        plan.task,
        len(plan.chapter_ids),
        plan.follow_up,
        len(hits),
        time.monotonic() - started,
    )

    outline = "\n".join(f"Chapter {c.number}: {c.title}" for c in chapters) or "(not available)"
    focus = [c for c in chapters if c.id in (plan.chapter_ids or chapter_ids or [])]
    about = ", ".join(f"Chapter {c.number}: {c.title}" for c in focus)
    guide = TASK_GUIDE.get(plan.task, "").replace("{count}", str(plan.count or 5))
    conversation = "\n".join(f"{m['role'].title()}: {m['content'][:1500]}" for m in history[-6:])
    if plan.task == "greeting":
        user = (
            f"Textbook: {textbook_title}\nOutline:\n{outline}\n\nThe teacher says: {question}\n"
            "Reply briefly and warmly, and suggest 2-3 things you can help with for this book "
            '(for example "Give 5 MCQs from chapter 1"). Cite nothing.'
        )
    else:
        user = (
            f"Textbook: {textbook_title}\n\nBook outline (every chapter):\n{outline}\n\n"
            + (f"The request is about: {about}\n\n" if focus else "")
            + f"Passages from the book:\n\n{_passage_block(hits) if hits else '(none needed)'}\n\n"
            + (f"Conversation so far:\n{conversation}\n\n" if conversation else "")
            + (f"What to do:\n{guide}\n\n" if guide else "")
            + f"Teacher's request: {question}"
        )
    return Prepared(plan=plan, hits=hits, user=user)


def answer_question(**kwargs) -> Answer:
    """One complete answer in a single response (JSON mode)."""
    prepared = prepare_answer(**kwargs)
    started = time.monotonic()
    data = ask_json(SYSTEM, prepared.user)
    log.info("chat: AI answered in %.1fs (found=%s)", time.monotonic() - started, data.get("found"))
    text = (
        str(data.get("answer", "")).strip() or "I couldn't put together an answer. Please rephrase."
    )
    return Answer(text, bool(data.get("found", True)), prepared.citations(data.get("used") or []))


def thread_title(question: str) -> str:
    title = " ".join(question.split())
    return title if len(title) <= 60 else title[:57].rstrip() + "..."
