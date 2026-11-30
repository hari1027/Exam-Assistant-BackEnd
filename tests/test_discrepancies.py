"""Each test reproduces a discrepancy found when the five created Std 6 papers were
compared with the schools' real papers (English, Maths, Science, Social, Tamil)."""

from types import SimpleNamespace as Q

import fitz
import pytest

from app.papers import export
from app.papers.generate import clean_option, clean_question_text
from app.papers.patterns import (
    _minutes,
    _type_for,
    marks_heading,
    normalize,
    part_marks,
    pattern_from_transcript,
    slot_marks,
)
from app.papers.quality import kind_of_part, problems


def part(**kw):
    base = {
        "label": "I",
        "title": "Choose the correct answer",
        "question_type": "mcq",
        "marks_each": 1,
        "printed": 1,
        "to_answer": 1,
        "options": 4,
    }
    return normalize({"parts": [{**base, **kw}], "total_marks": 5})["parts"][0]


# ------------------------------------------------------------------ reading the pattern
@pytest.mark.parametrize(
    "title, expected",
    [
        ("பின்வரும் வினாக்களுக்கு பொருத்தமானவற்றைத் தேர்ந்தெடுக்க.", "mcq"),  # Tamil I
        ("கோடிட்ட இடத்தை நிரப்புக.", "fill_blank"),  # Tamil II
        ("Match the statement with the reason. Tick the appropriate answer.", "mcq"),  # Social IV
        ("Match the following.", "match"),
        ("State True or false.", "true_false"),
    ],
)
def test_headings_in_tamil_and_english_give_the_right_type(title, expected):
    assert _type_for(title, 1) == expected


def test_a_sample_item_with_options_is_multiple_choice():
    assert _type_for("Answer the following", 1, "Indus belonged to a) Old b) New c) Metal") == "mcq"


def test_tamil_time_is_read():
    assert _minutes("நேரம் : 2.00 மணி") == 120


def transcript(group):
    return pattern_from_transcript(
        [{"header": {"time": "2.00 Hrs", "total_marks": 60}, "groups": [group]}], "Sample"
    )["parts"][0]


def test_unequal_marks_3_plus_2():  # Tamil V "3 + 2 = 5"
    p = transcript(
        {
            "numeral": "V",
            "title": "பின்வரும் வினாக்களுக்கு செய்யுள் வடிவில் விடையளிக்க.",
            "marks": "3 + 2 = 5",
            "items": 2,
            "example": "அருளைப் பெருக்கி ...",
        }
    )
    assert p["marks_list"] == [3, 2] and p["printed"] == 2
    assert part_marks(p) == 5 and slot_marks(p, 1) == 3 and slot_marks(p, 2) == 2
    assert marks_heading(p) == "3 + 2 = 5"
    assert kind_of_part(p) == "quote"


def test_a_map_group_is_one_question_with_its_places():  # Social IX
    p = transcript(
        {
            "numeral": "IX",
            "title": "Mark the following places in the given India map.",
            "marks": "5 x 1 = 5",
            "items": 1,
            "map_places": 5,
        }
    )
    assert (p["printed"], p["to_answer"], p["marks_each"]) == (1, 1, 5)
    assert marks_heading(p) == "5 x 1 = 5" and kind_of_part(p) == "map"


def test_either_or_found_from_a_tamil_example():  # Tamil VIII / IX
    p = transcript(
        {
            "numeral": "IX",
            "title": "கடிதம் / கட்டுரை எழுதுக",
            "marks": "1 x 6 = 6",
            "items": 1,
            "example": "அ) விடுப்பு விண்ணப்பம் எழுதுக (அல்லது) ஆ) கட்டுரை",
        }
    )
    assert p["choice"] == "either_or"


def test_statement_reason_is_its_own_kind_not_classify():
    assert kind_of_part(part(title="Match the statement with the reason.")) == "statement_reason"


# ------------------------------------------------------------------ cleaning what the AI wrote
def test_heading_copied_into_the_first_question_is_removed():  # English V.1, VI.1, IX a.1
    title = "Fill in the blanks with Correct homophone."
    assert (
        clean_question_text(f"{title}: The ____ (sun / son) shines.", False, title)
        == "The ____ (sun / son) shines."
    )


def test_option_letters_inside_options_are_removed():  # English II "a. a. Sad"
    assert [clean_option(o) for o in ["a. Sad", "(b) Happy", "c) Glad", "அ) புதுமை"]] == [
        "Sad",
        "Happy",
        "Glad",
        "புதுமை",
    ]


def test_line_breaks_are_kept_for_tables_and_subparts():
    text = "Study the table.\n| Year | Tigers |\n| 2011 | 1706 |"
    assert clean_question_text(text, False).count("\n") == 2


# ------------------------------------------------------------------ the checks
MATCH = part(title="Match the following.", question_type="match")


@pytest.mark.parametrize(
    "q, message",
    [
        (
            {
                "text": "First generation computer 2. Second generation computer 3. Third",
                "answer": "x",
            },
            "not a list",
        ),  # Science IV
        ({"text": "Abacus", "answer": "1 - c, 2 - d, 3 - b"}, "never a key"),  # Science IV
        (
            {"text": "Green - paradise", "answer": "paradise"},
            "already contains its answer",
        ),  # English V
    ],
)
def test_broken_match_rows_are_refused(q, message):
    assert any(message in p for p in problems(q, MATCH, []))


def test_a_choose_question_without_options_is_refused():  # Tamil I, Social V
    p = part(title="பொருத்தமானவற்றைத் தேர்ந்தெடுக்க.")
    assert any(
        "exactly 4 options" in x for x in problems({"text": "___ என்பர்.", "answer": "வலசை"}, p, [])
    )


def test_statement_reason_needs_its_four_choices_and_format():  # Social IV
    p = part(title="Match the statement with the reason. Tick the appropriate answer.")
    issues = problems(
        {
            "text": "Plains are populated.",
            "options": ["Statement and reason are correct."],
            "answer": "Statement and reason are correct.",
        },
        p,
        [],
    )
    assert any("exactly 4 options" in x for x in issues)
    assert any("Statement:" in x for x in issues)


def test_word_choice_needs_the_choices_in_brackets():  # Tamil VI
    p = part(title="பொருத்தமான சொல்லை தேர்ந்தெடுத்து எழுதுக.", question_type="custom")
    assert any(
        "brackets" in x
        for x in problems({"text": "கடலுக்குப் ______ என்று பெயர்.", "answer": "பரவை"}, p, [])
    )
    assert not [
        x
        for x in problems({"text": "முத்து ______ சென்றான் (பணி / பனி)", "answer": "பணி"}, p, [])
        if "bracket" in x
    ]


def test_an_unfinished_sentence_is_not_a_short_answer_question():  # Science Q35, Q39
    p = part(title="Write Short Answer", question_type="short", marks_each=2)
    q = {
        "text": "Matter is made up of",
        "answer": "atoms",
        "marking_points": [{"point": "atoms", "marks": 2}],
    }
    assert any("unfinished" in x for x in problems(q, p, []))


def test_marking_points_from_another_kind_of_question_are_refused():  # Science Q32, Q40, Q42
    p = part(title="Write Short Answer", question_type="short", marks_each=2)
    q = {
        "text": "Differentiate between data and information.",
        "answer": "Data is raw...",
        "marking_points": [
            {"point": "State False.", "marks": 1},
            {"point": "Correct statement", "marks": 1},
        ],
    }
    assert any("don't fit" in x for x in problems(q, p, []))


def test_the_same_answer_twice_is_refused():  # Maths Q13 / Q17 "Data"
    p = part(title="Fill in the blanks", question_type="fill_blank")
    q = {"text": "The numerical facts collected are known as ____.", "answer": "Data"}
    assert any("same answer" in x for x in problems(q, p, [], "", ["data"]))
    assert not any(
        "same answer" in x
        for x in problems({"text": "x ____", "answer": "True"}, p, [], "", ["True"])
    )


def test_the_same_topic_in_other_words_is_refused():  # Social Q24 / Q32 "diversity"
    p = part(title="Short Answer", question_type="short", marks_each=2)
    a = "Diversity is a state of being different from each other in language, religion and culture."
    b = "Diversity is the state of being different from each other in language, food and culture."
    assert any(
        "same thing" in x
        for x in problems({"text": "Define diversity.", "answer": b}, p, [], "", [a])
    )


def test_distinguish_and_map_and_tables():
    dist = part(title="Distinguish between.", question_type="short", marks_each=2)
    assert any(
        "two things" in x
        for x in problems({"text": "Write a note on ancient cities", "answer": "x"}, dist, [])
    )
    mp = part(
        title="Mark the following places in the given India map.",
        question_type="custom",
        marks_each=5,
    )
    assert any("places" in x for x in problems({"text": "Mark Delhi.", "answer": "x"}, mp, []))
    sh = part(title="Answer the questions", question_type="short", marks_each=2)
    flat = (
        "Study the table. Year No. of Tigers 1990 3500 2008 1400 2011 1706 2014 2226 "
        "How many in 2011?"
    )
    assert any("rows" in x for x in problems({"text": flat, "answer": "1706"}, sh, []))


# ------------------------------------------------------------------ the printed paper and key
def _paper(parts, questions):
    pattern = normalize({"parts": parts, "total_marks": 99, "numbering": "continuous"})
    header = export.Header(
        school="School",
        exam_type="quarterly",
        exam_title="FIRST TERM",
        year="2026-27",
        standard=6,
        subject="X",
        total_marks=99,
        duration_minutes=120,
        instructions="",
        numbering="continuous",
    )
    return pattern, header, export.layout(pattern, questions)


def _pdf_text(header, parts, key):
    return " ".join(
        " ".join(
            p.get_text()
            for p in fitz.open(stream=export.to_pdf(header, parts, key, "s"), filetype="pdf")
        ).split()
    )


def test_key_shows_mcq_letters_and_match_pairs():
    mcq = {
        "label": "I",
        "title": "Choose the correct answer",
        "question_type": "mcq",
        "marks_each": 1,
        "printed": 1,
        "to_answer": 1,
        "options": 4,
        "option_style": "a)",
    }
    match = {
        "label": "IV",
        "title": "Match the following.",
        "question_type": "match",
        "marks_each": 1,
        "printed": 3,
        "to_answer": 3,
    }
    qs = [
        Q(
            part_index=0,
            slot=1,
            variant="",
            question_type="mcq",
            text="Two-third of its supplement?",
            options=["36°", "54°", "72°", "108°"],
            answer="72°",
            marking_points=[],
        )
    ]
    qs += [
        Q(
            part_index=1,
            slot=n,
            variant="",
            question_type="match",
            text=t,
            options=[],
            answer=a,
            marking_points=[],
        )
        for n, (t, a) in enumerate(
            [
                ("SI unit of time", "Second"),
                ("Vitamin A", "Night blindness"),
                ("Desert", "Dry place"),
            ],
            1,
        )
    ]
    _, header, parts = _paper([mcq, match], qs)
    key = _pdf_text(header, parts, True)
    assert "c) 72°" in key
    for answer in ("Second", "Night blindness", "Dry place"):
        assert answer in key
    assert key.count("(a)") + key.count("(b)") + key.count("(c)") >= 3  # each row names its letter


def test_tamil_or_word_no_english_note_tables_and_unequal_marks():
    either = {
        "label": "IX",
        "title": "கடிதம் / கட்டுரை எழுதுக",
        "question_type": "long",
        "marks_each": 6,
        "printed": 1,
        "to_answer": 1,
        "choice": "either_or",
    }
    any5 = {
        "label": "III",
        "title": "எவையேனும் ஐந்து வினாக்களுக்கு விடையளி.",
        "question_type": "short",
        "marks_each": 2,
        "printed": 2,
        "to_answer": 1,
        "choice": "any",
    }
    poem = {
        "label": "V",
        "title": "செய்யுள் வடிவில் விடையளிக்க.",
        "question_type": "long",
        "marks_each": 3,
        "printed": 2,
        "to_answer": 2,
        "marks_list": [3, 2],
        "marks_text": "3 + 2 = 5",
    }
    qs = [
        Q(
            part_index=0,
            slot=1,
            variant=v,
            question_type="long",
            text=t,
            options=[],
            answer=a,
            marking_points=[],
        )
        for v, t, a in (("a", "விடுப்பு விண்ணப்பம் எழுதுக.", "கடிதம்"), ("b", "காமராசர் கட்டுரை.", "கட்டுரை"))
    ]
    qs += [
        Q(
            part_index=1,
            slot=n,
            variant="",
            question_type="short",
            options=[],
            answer="x",
            marking_points=[],
            text="Study the table.\n| Year | Tigers |\n| 2011 | 1706 |",
        )
        for n in (1, 2)
    ]
    qs += [
        Q(
            part_index=2,
            slot=n,
            variant="",
            question_type="long",
            text="அடி மாறாமல் எழுதுக.",
            options=[],
            answer="பாடல்",
            marking_points=[],
        )
        for n in (1, 2)
    ]
    _, header, parts = _paper([either, any5, poem], qs)
    html = export._pdf_body(header, parts, False, "s")
    assert "(அல்லது)" in html and "(OR)" not in html
    assert "Answer any" not in html  # the Tamil heading already says it
    assert '<table class="data">' in html and "<td>1706</td>" in html
    assert "3 + 2 = 5" in html
    key = export._pdf_body(header, parts, True, "s")
    assert "கடிதம்" in key and "கட்டுரை" in key  # both alternatives are answered
