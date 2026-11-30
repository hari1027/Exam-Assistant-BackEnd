"""Understanding a teacher's request before searching the book (no AI call).

Works out:
- the task: a question about the content, making questions, a summary, a
  question about the book's structure, or just a greeting;
- which chapters it is about: "chapter 1", "unit II", "lesson one", "the
  first unit", or a chapter's title ("sea turtles");
- follow-ups such as "give 5 more" or "make them harder", which reuse the
  chapters of the previous request.
"""

import re
from dataclasses import dataclass, field

from app.library.chapters import ROMAN, WORDS

ORDINALS = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "fifth": 5,
    "sixth": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
}
NUMBER_WORD = r"(\d{1,2}|[ivx]{1,4}|" + "|".join([*WORDS, *ORDINALS]) + r")"
CHAPTER_REF = re.compile(rf"\b(?:chapter|unit|lesson|ch\.?)\s*[-:#]?\s*{NUMBER_WORD}\b", re.I)
ORDINAL_REF = re.compile(
    r"\b(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
    r"\d{1,2}(?:st|nd|rd|th))\s+(?:chapter|unit|lesson)\b",
    re.I,
)

QUESTIONS = re.compile(
    r"\b(questions?|mcqs?|quiz|test|worksheet|exam|choose the (?:correct|best|right)|"
    r"multiple[- ]choice|fill in the blanks?|blanks?|true or false|match the following|"
    r"one[- ]mark|two[- ]marks?|five[- ]marks?|short answers?|long answers?|q&a)\b",
    re.I,
)
SUMMARY = re.compile(
    r"\b(summar\w*|overview|key points|main points|key terms|important points|notes|revision|"
    r"recap|outline of|what is (?:this|the) (?:chapter|unit|lesson) about|explain (?:the|this) "
    r"(?:whole )?(?:chapter|unit|lesson))\b",
    re.I,
)
STRUCTURE = re.compile(
    r"\b(how many (?:chapters|units|lessons)|list (?:all |the )?(?:chapters|units|lessons)|"
    r"which (?:chapter|unit|lesson)|table of contents|contents)\b",
    re.I,
)
GREETING = re.compile(
    r"^\s*(hi|hello|hey|hai|vanakkam|thanks|thank you|thank u|ok|okay|good (?:morning|afternoon|"
    r"evening)|bye)\b[\s!.,]*(claude|there|sir|madam)?[\s!.]*$",
    re.I,
)
FOLLOW_UP = re.compile(
    r"\b(more|another|again|harder|easier|simpler|different|same|those|these|"
    r"them|it|continue|next)\b",
    re.I,
)
COUNT = re.compile(r"\b(\d{1,2})\s+(?:\w+\s+){0,4}?(?:questions?|mcqs?|items?|points?)\b", re.I)

TASKS = ("greeting", "structure", "questions", "summary", "content")


@dataclass
class Plan:
    task: str  # one of TASKS
    chapter_ids: list[str] = field(default_factory=list)  # chapters the request is about
    count: int | None = None  # "5 questions"
    follow_up: bool = False


@dataclass
class ChapterInfo:
    id: str
    number: int
    title: str


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _to_number(token: str) -> int | None:
    token = token.lower().rstrip(".")
    token = re.sub(r"(st|nd|rd|th)$", "", token) if token[:-2].isdigit() else token
    if token.isdigit():
        return int(token)
    return ROMAN.get(token) or WORDS.get(token) or ORDINALS.get(token)


def chapter_refs(text: str, chapters: list[ChapterInfo]) -> list[str]:
    numbers = [_to_number(m.group(1)) for m in CHAPTER_REF.finditer(text)]
    numbers += [_to_number(m.group(1)) for m in ORDINAL_REF.finditer(text)]
    by_number = {c.number: c.id for c in chapters}
    found = [by_number[n] for n in numbers if n in by_number]
    normalized = f" {_norm(text)} "
    for c in chapters:
        title = _norm(c.title)
        if len(title) >= 4 and title != "whole book" and f" {title} " in normalized:
            found.append(c.id)
    return list(dict.fromkeys(found))  # unique, in order


def _task(text: str) -> str:
    if GREETING.match(text):
        return "greeting"
    if STRUCTURE.search(text):
        return "structure"
    if QUESTIONS.search(text):
        return "questions"
    if SUMMARY.search(text):
        return "summary"
    return "content"


def plan_request(question: str, chapters: list[ChapterInfo], history: list[dict]) -> Plan:
    task = _task(question)
    refs = chapter_refs(question, chapters)
    count = int(m.group(1)) if (m := COUNT.search(question)) else None
    follow_up = False
    if (
        not refs
        and task != "greeting"
        and FOLLOW_UP.search(question)
        and len(question.split()) <= 14
    ):
        # "give 5 more", "make them harder": carry on with the previous request
        for message in reversed(history):
            if message["role"] != "user":
                continue
            refs = chapter_refs(message["content"], chapters)
            previous = _task(message["content"])
            if task == "content" and previous in ("questions", "summary"):
                task = previous
            follow_up = True
            break
    return Plan(task=task, chapter_ids=refs, count=count, follow_up=follow_up)
