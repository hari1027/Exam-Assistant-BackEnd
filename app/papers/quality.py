"""Checks every question must pass before it goes on a paper (no AI involved).

A question that fails is rewritten automatically, and the AI is told what was
wrong. The same checks run on the finished paper (workspace.check), where a
failure blocks submitting.
"""

import re

STOP = {
    "the",
    "a",
    "an",
    "of",
    "to",
    "in",
    "on",
    "and",
    "is",
    "are",
    "was",
    "were",
    "it",
    "its",
    "for",
    "with",
    "by",
    "at",
    "as",
    "that",
    "this",
    "be",
    "or",
    "from",
    "what",
    "who",
    "why",
    "how",
    "when",
    "which",
    "did",
    "do",
    "does",
    "his",
    "her",
    "their",
    "he",
    "she",
    "they",
}


def words(text: str) -> set[str]:
    """Content words, in English and Tamil (Tamil letters, vowel signs and the virama)."""
    found = re.findall(r"[a-z0-9'\u0B80-\u0BFF]+", text.lower())
    return {w for w in found if w not in STOP and len(w) > 1}


def similar(a: str, b: str) -> bool:
    """Near-identical questions ("live their ___ (hole/whole) life" twice)."""
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return a.strip().lower() == b.strip().lower()
    shared = len(wa & wb)
    if shared / len(wa | wb) >= 0.7:
        return True
    # One is the other with a word or two added or changed (needs 4+ real words, so
    # short items like "Potato - ____" and "Tomato - ____" don't clash).
    smaller = min(len(wa), len(wb))
    return smaller >= 4 and shared / smaller >= 0.75


def kind_of_part(part: dict) -> str:
    """What the part's heading asks for, beyond its question type."""
    t = part.get("title", "").lower()
    if "statement" in t and "reason" in t:
        return "statement_reason"
    if re.search(r"\bmap\b|வரைபட", t):
        return "map"
    if re.search(r"quote from memory|write from memory|memory poem|செய்யுள்|அடி மாறாமல்", t):
        return "quote"
    if re.search(r"மொழி\s*பயிற்சி|language (?:practice|exercise|activit)", t):
        return "language"
    if re.search(r"பொருத்தமான\s*சொல்|correct word|suitable word|appropriate word", t):
        return "word_choice"
    if re.search(r"distinguish|differentiate|difference between|வேறுபடுத்து|வேறுபாடு", t):
        return "distinguish"
    if part.get("layout") == "passage" or re.search(
        r"read the (following )?(passage|poem|lines)", t
    ):
        return "passage"
    if re.search(r"identify the speaker|who said|speaker", t):
        return "speaker"
    if "homophone" in t:
        return "homophone"
    if re.search(r"plural", t):
        return "plural"
    if re.search(r"suffix|prefix", t):
        return "affix"
    if re.search(r"predicate|subject", t):
        return "grammar_mark"
    if re.search(r"classify|command|request|statement", t):
        return "classify"
    if re.search(r"rhym", t):
        return "rhyme"
    return part.get("question_type", "custom")


STATEMENT_REASON_OPTIONS = 4
UNFINISHED_ENDINGS = {
    "is",
    "are",
    "was",
    "were",
    "of",
    "to",
    "the",
    "a",
    "an",
    "by",
    "called",
    "as",
    "from",
    "into",
    "with",
    "and",
    "or",
    "be",
    "in",
    "on",
    "its",
    "their",
}
GENERIC_WORDS = {
    "following",
    "answer",
    "answers",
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
    "using",
    "other",
    "where",
    "while",
    "after",
    "before",
    "during",
    "would",
    "could",
    "should",
    "belongs",
    "group",
    "example",
    "examples",
    "options",
    "statement",
    "reason",
    "blank",
    "blanks",
    "match",
    "choose",
    "short",
    "paragraph",
    "detail",
    "please",
    "mention",
    "important",
    "எழுதுக",
    "என்னும்",
    "விடையளி",
    "யாவை",
    "என்ன",
    "குறித்து",
    "பற்றி",
    "சொல்லின்",
}


def topic_keys(text: str) -> set[str]:
    """The topics a question is about: its content words, with English endings removed
    and Tamil words cut to their first letters (மழையால், மழையின் -> one topic)."""
    keys = set()
    for w in words(text):
        if w in GENERIC_WORDS or w.isdigit():
            continue
        if re.search(r"[\u0B80-\u0BFF]", w):
            if len(w) >= 4:
                keys.add(w[:4])
        elif len(w) >= 5:
            keys.add(re.sub(r"(?:ing|ed|es|s)$", "", w))
    return keys


def _without_options(text: str) -> str:
    """A sample question without its printed options (they make it look different)."""
    return re.split(r"\s(?:\(?[a-dA-D][.)]|\([a-dA-D]\)|[அஆஇஈ]\))\s", f" {text} ", maxsplit=1)[0]


TOPIC_LIMIT = 3  # a topic may appear in at most this many questions on one paper
BOOK_SECTION = re.compile(r"இயல்\s*\S+\s*-|பாடப்\s*புத்தகத்தில்|பகுதியில்\s*உள்ளவற்றை")
CUT_OFF = re.compile(r"(?:\.\.\.|…)\s*$|\b(\w+)\s+\1\b", re.I)
COMMON_ANSWERS = {"true", "false", "yes", "no", "command", "request", "statement", "none"}
WRONG_POINT = re.compile(
    r"\bstate (?:true|false)\b|\bcorrect statement\b|\bselect (?:the )?(?:correct )?option\b|"
    r"\boption [a-d]\b|\bwrite [A-Z]{2,}\b",
    re.I,
)


def _latin(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and sum(c.isascii() for c in letters) / len(letters) > 0.6


def _unfinished(text: str) -> bool:
    """A sentence that stops before its point: "Matter is made up of", "Indus belonged to"."""
    last_line = text.strip().splitlines()[-1].strip() if text.strip() else ""
    if not last_line or last_line.endswith(("?", ".", "!", ":", ")", "|")) or "_" in last_line:
        return False
    last = re.sub(r"[^a-z]", "", last_line.split()[-1].lower())
    return last in UNFINISHED_ENDINGS


LEAKED = re.compile(
    r"mark\(s\) each|\boptions:\s*\[|\|\s*answer:|\bQ\d+[ab]?\s*:|statement_reason|PASSAGE:"
)
UNPRINTED = re.compile(
    r"\bsuch (?:patterns|numbers|shapes|things)\b|\bmentioned above\b|"
    r"\bthe above (?:text|passage|figure)\b|"
    r"\b(?:in|from) the (?:given )?(?:figure|diagram|picture)\b|"
    r"\bthe text \(|\bsections? [IVX]+\b|\bfeatures of their\b|\bif\s+represents\b|"
    r"\brepresented by\s*[,?.]|\[symbol\]",
    re.I,
)
WORD_ORDER = re.compile(r"rearrange|correct order|jumbled|வரிசை\s*மாறி|சரியான\s*வரிசையில்", re.I)
OR_WORD = re.compile(r"\((?:OR|அல்லது)\)|அல்லது")


def problems(
    q: dict,
    part: dict,
    others: list[str],
    passage: str = "",
    others_answers: list[str] | None = None,
    sample_questions: list[str] | None = None,
) -> list[str]:
    """What is wrong with one question, or [] if it is fine.
    others / others_answers: the texts and answers of the paper's other questions."""
    out: list[str] = []
    text, answer = q.get("text", "").strip(), str(q.get("answer", "")).strip()
    options = [str(o).strip() for o in q.get("options") or [] if str(o).strip()]
    if len(text) < 2:
        out.append("the question is empty")
    if not answer:
        out.append("there is no answer for the answer key")
    if any(similar(text, o) for o in others):
        out.append("it is almost the same as another question on the paper")
    if sample_questions and any(
        similar(text, o) or similar(text, _without_options(o)) for o in sample_questions
    ):
        out.append("it is copied from the sample paper: write a new question")
    joined = " ".join([text, answer, *options])
    if LEAKED.search(joined):
        out.append(
            "it contains working notes (marks, options list, Q numbers): write only the question"
        )
    if q.get("variant") and part.get("choice") == "either_or" and OR_WORD.search(text):
        out.append('each alternative is ONE question: the paper prints "(OR)" between them itself')
    if UNPRINTED.search(text) or (
        re.search(r"\b(?:look at|in) the pictograph\b", text, re.I) and "|" not in text
    ):
        out.append(
            "it refers to something not printed on the paper (a figure, a text, earlier lines)"
        )
    if BOOK_SECTION.search(text):
        out.append("it refers to a part of the textbook: give what is needed in the question")
    if others:  # the same topic again and again (e.g. rain in 11 Tamil questions)
        for key in topic_keys(text):
            count = sum(1 for o in others if key in topic_keys(o))
            if count >= TOPIC_LIMIT:
                out.append(
                    f'its topic ("{key}") is already asked {count} times: choose another topic'
                )
                break
    if answer and CUT_OFF.search(answer) and not re.search(r"\b(\w+)\s+\1\b", text):
        out.append("the answer is cut off or repeats a word: write it in full")
    slot = int(q.get("slot") or 0)
    kinds_list = part.get("item_kinds") or []
    item_kind = kinds_list[slot - 1].lower() if 1 <= slot <= len(kinds_list) else ""
    if "odd" in item_kind and len(re.findall(r",", text)) < 3:
        out.append('an "odd one out" item must list the words, e.g. "Oxen, sheep, buffaloes, pigs"')
    if "wrong pair" in item_kind and len(re.findall(r"[-–]", text)) < 3:
        out.append('a "wrong pair" item must list the pairs, e.g. "a) Koodal Nagar - Madurai"')
    answer_words = words(answer)
    if (
        len(answer.split()) >= 6
        and answer_words
        and len(answer_words & words(text)) / len(answer_words) > 0.8
    ):
        out.append("the question already contains its answer")
    qtype, kind = part.get("question_type"), kind_of_part(part)
    if kind != "language" and qtype in ("short", "long") and WORD_ORDER.search(text):
        out.append("word-ordering exercises belong in the language exercises section")
    if (
        not part.get("subparts")
        and qtype in ("short", "long", "custom", "one_word")
        and (text.count("?") >= 2 and re.search(r"(?:^|\s)a[.)]\s", text))
    ):
        out.append("ask ONE question (no unrelated sub-question)")
    from app.papers.patterns import slot_marks

    marks = (
        slot_marks(part, int(q.get("slot") or 0)) if q.get("slot") else part.get("marks_each", 1)
    )

    # The same answer (or the same long answer) twice means the same thing is asked twice.
    norm = " ".join(answer.lower().split()).strip(".")
    if (
        others_answers
        and norm
        and qtype != "true_false"
        and kind not in ("classify", "statement_reason")
    ):
        if len(norm) >= 3 and norm not in COMMON_ANSWERS and len(norm.split()) <= 3:
            if any(" ".join(a.lower().split()).strip(".") == norm for a in others_answers):
                out.append(f'another question on the paper has the same answer ("{answer}")')
        elif (
            len(norm.split()) >= 6
            and kind != "passage"  # answers on one passage naturally share its words
            and any(similar(answer, a) for a in others_answers if a)
        ):
            out.append("another question on the paper asks for the same thing")

    if qtype == "mcq" and kind != "statement_reason":
        ends = text.rstrip().endswith(("?", "-", ":", "–", "—"))
        if not ("_" in text or "…" in text or "..." in text or ends or "\n" in text):
            out.append("an MCQ must ask something: add a blank (____) or make it a question")
    if (
        kind == "classify"
        and text.rstrip().endswith("?")
        and not re.search(r"\b(?:please|could you|will you|would you|can you|may i)\b", text, re.I)
    ):
        out.append("a plain question is not a command, request or statement: use another sentence")
    if qtype in ("short", "long") and marks >= 2:
        n_words = len(answer.split()) if _latin(answer) else len(answer) // 6
        if n_words < (3 if marks == 2 else 6):
            out.append(f"the answer is too short for {marks} marks: ask something that needs more")
        points_given = [p for p in (q.get("marking_points") or []) if isinstance(p, dict)]
        if marks >= 3 and len(points_given) == 1 and kind not in ("quote", "map"):
            out.append(f"a {marks}-mark answer needs at least two marking points")
    if qtype == "mcq":
        wanted = (
            STATEMENT_REASON_OPTIONS
            if kind == "statement_reason"
            else int(part.get("options") or 4)
        )
        if len(options) != wanted:
            out.append(f"it needs exactly {wanted} options")
        if len({o.lower() for o in options}) != len(options):
            out.append("two options are the same")
        matching = [o for o in options if o.lower() == answer.lower()]
        if options and len(matching) != 1:
            out.append("the answer must be exactly one of the options, word for word")
        stem = re.sub(r"_{2,}", " ", text.lower())
        if answer and re.search(rf"\b{re.escape(answer.lower())}\b", stem) and "_" in text:
            out.append(
                f'the answer "{answer}" already appears in the sentence, so the blank '
                "makes no sense"
            )
    if kind == "statement_reason" and not re.search(
        r"statement\s*:.*reason\s*:", text, re.I | re.S
    ):
        out.append('write it as "Statement: ..." and, on a new line, "Reason: ..."')
    if kind == "word_choice" and not re.search(r"\([^()]+/[^()]+\)", text):
        out.append("print the word choices in brackets, e.g. (பணி / பனி)")
    if qtype == "fill_blank" or kind in ("homophone", "word_choice"):
        if "__" not in text and "…" not in text and "..." not in text:
            out.append("a fill-in-the-blank question needs a blank (____)")
    if qtype == "true_false" and answer.lower() not in ("true", "false"):
        out.append('the answer must be "True" or "False"')
    if qtype == "match":
        if len(text.split()) > 12 or "\n" in text or re.search(r"(?:^|\s)[2-9][.)]\s", text):
            out.append("a match row is ONE short left item, not a list")
        if len(answer.split()) > 8 or re.search(
            r"\d\s*[-–]\s*\(?[a-e]\)?|\([a-e]\)\s*[-–]", answer, re.I
        ):
            out.append('the answer is ONE short right item, never a key like "1 - c"')
        if answer and re.search(rf"\b{re.escape(answer.lower())}\b", text.lower()):
            out.append("the left item already contains its answer")
    if (
        qtype in ("short", "long", "one_word")
        and kind not in ("quote", "map", "passage")
        and _latin(text)
    ):
        if _unfinished(text):
            out.append("it is an unfinished sentence: write a complete question")
    if kind == "distinguish" and not re.search(r"\band\b|between|\bvs\b|&|மற்றும்|,", text, re.I):
        out.append("name the two things to distinguish")
    if kind == "map" and len(re.findall(r"(?:^|\s)\(?[ivx]+\)|,", text)) < 2:
        out.append('list the places to mark, as "i) ... ii) ... iii) ..."')
    if (
        re.search(r"\btable\b", text, re.I)
        and len(re.findall(r"\d+", text)) >= 6
        and "|" not in text
    ):
        out.append('give the table as rows, one per line: "| Year | Tigers |"')
    if kind == "passage" and passage:
        support = words(answer) - words(re.sub(r"\([^)]*\)", " ", text))
        found = words(passage)
        if support and len(support & found) / len(support) < 0.5:
            out.append("it is not answered by the passage printed above it")
    if kind == "quote":
        if _latin(text) and not re.search(r"\bfrom\b.*\bto\b", text, re.I | re.S):
            out.append(
                'a quote-from-memory question gives the first and last words: "From: ... To: ..."'
            )
        if len(answer.split()) < (12 if _latin(answer) else 6):
            out.append("the answer must be the full lines of the poem, copied exactly")
    points = q.get("marking_points") or []
    if marks >= 2:
        total = sum(float(p.get("marks", 0)) for p in points if isinstance(p, dict))
        if points and abs(total - marks) > 0.01:
            out.append(f"the marking points must add up to {marks}")
    if qtype not in ("true_false", "mcq") and any(
        WRONG_POINT.search(str(p.get("point", ""))) for p in points if isinstance(p, dict)
    ):
        out.append(
            "the marking points don't fit this question (they look like a True/False or MCQ key)"
        )
    return out
