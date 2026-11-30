"""Splitting chapter text into passages for search.

Passages are about 350 words, never cross a chapter boundary, and overlap by
about 50 words so a sentence cut at the edge is still found whole. Each
passage remembers the page it starts on, for citations.
"""

import re
from dataclasses import dataclass

TARGET_WORDS = 350
OVERLAP_WORDS = 50
MIN_WORDS = 25  # skip scraps such as a lone caption


@dataclass
class Chunk:
    text: str
    page: int
    kind: str = "lesson"  # "lesson" (the chapter's content) or "exercise" (book back questions)


# Where a unit's end-of-chapter exercises begin in Tamil Nadu textbooks.
EXERCISE_HEADING = re.compile(
    r"^\s*(evaluation|exercises?|let us (?:evaluate|recall|revise)|review questions|"
    r"book back(?: questions)?|unit (?:end )?exercises?|assessment|test yourself|"
    r"check your (?:understanding|progress))\s*:?\s*$",
    re.I,
)


def split_exercises(
    pages: list[tuple[int, str]],
) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """Splits a chapter's pages into (lesson part, exercise part) at the first
    exercise heading found in the second half of the chapter (an "Evaluation"
    box in the middle of a lesson is not the end-of-unit exercise)."""
    if not pages:
        return [], []
    half = len(pages) // 2
    for index, (page_no, text) in enumerate(pages):
        if index < half and len(pages) > 1:
            continue
        lines = text.splitlines()
        for line_no, line in enumerate(lines):
            if EXERCISE_HEADING.match(line):
                before = "\n".join(lines[:line_no])
                after = "\n".join(lines[line_no:])
                lesson = pages[:index] + ([(page_no, before)] if before.strip() else [])
                exercise = [(page_no, after)] + pages[index + 1 :]
                return lesson, exercise
    return pages, []


NUMBERED = re.compile(r"(?:^|\s)(?:\d{1,2}|[ivx]{1,4})[\.\)]\s", re.I)
OPTION = re.compile(r"(?:^|\s)\(?[a-d][\.\)]\s")


def looks_like_exercise(text: str) -> bool:
    """True for a passage that reads like a list of book questions: several
    numbered items with question marks, blanks or a/b/c options. This finds the
    exercises of books that don't head them "EVALUATION" (English books often
    use headings like "Let us understand" or "Answer the following")."""
    numbered = len(NUMBERED.findall(text))
    if numbered < 4:
        return False
    questions = text.count("?")
    blanks = len(re.findall(r"_{3,}", text))
    options = len(OPTION.findall(text))
    return questions >= 3 or blanks >= 3 or options >= 6


def chunk_chapter_with_exercises(pages: list[tuple[int, str]]) -> list[Chunk]:
    """Chunks a chapter, keeping lesson text and exercises in separate passages:
    the end-of-unit exercise section, and any exercise-like paragraphs inside the
    lesson (found by their content), never share a passage with lesson text."""
    lesson, exercise = split_exercises(pages)
    runs: list[tuple[str, list[tuple[int, str]]]] = []
    for page_no, paragraph in _paragraphs(lesson):
        kind = "exercise" if looks_like_exercise(paragraph) else "lesson"
        if runs and runs[-1][0] == kind:
            runs[-1][1].append((page_no, paragraph))
        else:
            runs.append((kind, [(page_no, paragraph)]))
    if exercise:
        runs.append(("exercise", exercise))
    chunks: list[Chunk] = []
    for kind, run in runs:
        for c in chunk_chapter(run):
            c.kind = kind
            chunks.append(c)
    return chunks


def _paragraphs(pages: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """(page, paragraph) pairs. Lines inside a paragraph are joined; hyphenated
    line breaks ("photo-\\nsynthesis") are re-joined."""
    out = []
    for page_no, text in pages:
        text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
        for block in re.split(r"\n\s*\n", text):
            paragraph = " ".join(line.strip() for line in block.splitlines() if line.strip())
            if paragraph:
                out.append((page_no, paragraph))
    return out


def chunk_chapter(pages: list[tuple[int, str]]) -> list[Chunk]:
    chunks: list[Chunk] = []
    words: list[str] = []
    start_page = pages[0][0] if pages else 1
    for page_no, paragraph in _paragraphs(pages):
        if not words:
            start_page = page_no
        words.extend(paragraph.split())
        while len(words) >= TARGET_WORDS:
            chunks.append(Chunk(" ".join(words[:TARGET_WORDS]), start_page))
            words = words[TARGET_WORDS - OVERLAP_WORDS :]
            start_page = page_no
    if len(words) >= MIN_WORDS or (words and not chunks):
        chunks.append(Chunk(" ".join(words), start_page))
    return chunks
