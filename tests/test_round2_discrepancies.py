"""Each test reproduces a defect found in the second set of created Std 6 papers
(Tamil, Social, Science, Maths, English) and checks the fix."""

from collections import Counter

from app.papers import export
from app.papers.generate import arrange_options, tidy
from app.papers.patterns import _type_for, normalize, pattern_from_transcript
from app.papers.quality import problems, similar


def part(**kw):
    base = {
        "label": "I",
        "title": "Answer the questions",
        "question_type": "short",
        "marks_each": 2,
        "printed": 1,
        "to_answer": 1,
    }
    return normalize({"parts": [{**base, **kw}], "total_marks": 5})["parts"][0]


def issues(q, p, **kw):
    return " | ".join(
        problems(
            q, p, kw.get("others", []), kw.get("passage", ""), kw.get("answers"), kw.get("samples")
        )
    )


# ---- A. Tamil sub-part labels are not MCQ options
def test_letter_essay_with_subpart_labels_stays_a_long_answer():  # Tamil IX
    example = "அ) விடுப்பு விண்ணப்பம் எழுதுக? (அல்லது) ஆ) இயற்கையை காப்போம் கட்டுரை"
    assert _type_for("கடிதம் / கட்டுரை எழுதுக", 6, example) == "long"


def test_language_practice_and_word_choice_are_not_mcq():  # Tamil VII, VI
    assert (
        _type_for("பின்வரும் மொழி பயிற்சி வினாக்கள் அனைத்துக்கும் விடை காண்க.", 1, "அ) கவிதை ஆ) பரிபாடல்")
        == "custom"
    )
    assert (
        _type_for("பொருத்தமான சொல்லை தேர்ந்தெடுத்து எழுதுக.", 1, "அ) முத்து தம் ___ (பணி / பனி) ஆ) ...")
        == "custom"
    )


def test_a_real_tamil_mcq_keeps_tamil_labels():  # Tamil I: அ) ஆ) இ) ஈ)
    p = pattern_from_transcript(
        [
            {
                "header": {"total_marks": 5},
                "groups": [
                    {
                        "numeral": "I",
                        "title": "பொருத்தமானவற்றைத் தேர்ந்தெடுக்க.",
                        "marks": "5 x 1 = 5",
                        "items": 5,
                        "example": "தொன்மை என்னும் சொல்லின் பொருள் அ) புதுமை ஆ) பழமை இ) பெருமை ஈ) சீர்மை",
                    }
                ],
            }
        ],
        "Tamil",
    )["parts"][0]
    assert p["question_type"] == "mcq" and p["option_style"] == "அ)"
    assert export.option_label(p, 2) == "இ)"


def test_two_labels_mean_subparts():  # Tamil III Q17 அ) Library ___ ஆ) APP ___
    p = pattern_from_transcript(
        [
            {
                "header": {"total_marks": 5},
                "groups": [
                    {
                        "numeral": "VII",
                        "title": "மொழி பயிற்சி",
                        "marks": "5 x 1 = 5",
                        "items": 5,
                        "example": "அ) கவிதை ஆ) பரிபாடல்",
                    }
                ],
            }
        ],
        "Tamil",
    )["parts"][0]
    assert p["subparts"] is True


# ---- B. either/or alternatives are single questions
def test_an_alternative_cannot_hold_its_own_or():  # Tamil VIII
    p = part(choice="either_or", marks_each=6, question_type="long")
    q = {
        "slot": 1,
        "variant": "a",
        "text": "இயற்கையைப் பாதுகாப்பதில் உன் பொறுப்புகள் யாவை? (அல்லது) வலசை என்றால் என்ன?",
        "answer": "...",
        "marking_points": [{"point": "x", "marks": 6}],
    }
    assert "ONE question" in issues(q, p)


# ---- C. leaked review notes
def test_working_notes_in_a_question_are_refused():  # Social IV Q17
    p = part(title="Match the statement with the reason.", question_type="mcq", marks_each=1)
    q = {
        "text": "Tick the appropriate answer. (1 mark(s) each, statement_reason) Q17: Statement: X",
        "options": ["Statement and reason are correct."] * 1,
        "answer": "x",
    }
    assert "working notes" in issues(q, p)


# ---- D. options are mixed
def test_the_correct_option_is_not_usually_first():
    firsts = Counter(
        arrange_options(["right", "w1", "w2", "w3"], seed=f"q{n}")[0] for n in range(40)
    )
    assert firsts["right"] < 20  # about a quarter, not every time
    assert arrange_options(["a", "b", "All of these"], seed="s")[-1] == "All of these"
    fixed = ["Statement and reason are correct.", "S ok, R wrong", "S wrong, R ok", "Both wrong"]
    assert arrange_options(fixed, seed="s", keep_order=True) == fixed


# ---- E. references to what isn't printed
def test_references_to_unprinted_things_are_refused():
    for text in (
        "The branch of Mathematics that deals with such patterns is called ______.",  # Maths Q6
        "Can you point out the special features of their drainage system?",  # Social Q30
        "If represents 100 balls then what does represent?",  # Maths Q27
        "Today, four of the sea turtle species mentioned above are rare. Why?",
    ):  # English XIII
        assert "not printed" in issues({"text": text, "answer": "x"}, part()), text


# ---- G / P. text repairs
def test_codes_typos_and_doubled_tamil_signs_are_repaired():
    assert (
        tidy("If point A is shifted in \\\\u2220 AYZ = 45\\\\u00ba")
        == "If point A is shifted in ∠ AYZ = 45º"
    )
    assert tidy("வாான் நின்று") == "வான் நின்று"  # Tamil V Q25
    assert tidy("Fertile-.") == "Fertile -"  # English II


# ---- H. comprehension questions must be about the passage
def test_a_question_answered_by_its_own_brackets_is_still_off_passage():  # English XVI Q3
    p = part(
        title="Read the following passage and answer the questions", layout="passage", marks_each=1
    )
    passage = "One morning I was sitting beside Grandfather on the veranda steps..."
    q = {
        "text": "The female turtles lay eggs and go back to the ____ (see / sea).",
        "answer": "sea",
    }
    assert "not answered by the passage" in issues(q, p, passage=passage)


# ---- I. a question giving its answer away
def test_a_kural_printed_in_its_own_question_is_refused():  # Tamil V Q25
    kural = "வான்நின்று உலகம் வழங்கி வருதலால் தான்அமிழ்தம் என்றுணரற் பாற்று"
    p = part(title="செய்யுள் வடிவில் விடையளிக்க.", question_type="long", marks_each=2)
    q = {
        "text": f"{kural} - இக்குறளை அடிமாறாமல் எழுதுக.",
        "answer": kural,
        "marking_points": [{"point": "x", "marks": 2}],
    }
    assert "already contains its answer" in issues(q, p)


# ---- K. odd one out / wrong pair items list their words
def test_odd_one_out_and_wrong_pair_must_list_their_items():  # Social V Q19, Q20
    p = part(
        title="Answer the following.",
        question_type="custom",
        marks_each=1,
        printed=3,
        to_answer=3,
        item_kinds=["State True or False", "Circle the odd one", "Find out the wrong pair"],
    )
    assert "odd one out" in issues(
        {"slot": 2, "text": "Circle the odd one out.", "answer": "Valley"}, p
    )
    assert not [
        x
        for x in problems(
            {
                "slot": 2,
                "text": "Circle the odd one: Oxen, sheep, buffaloes, pigs, horses",
                "answer": "pigs",
            },
            p,
            [],
        )
        if "odd one" in x
    ]
    assert "wrong pair" in issues(
        {"slot": 3, "text": "Which metal came first?", "answer": "Copper"}, p
    )


# ---- N / O. one question per slot; word ordering in its own section
def test_two_questions_in_one_and_word_order_outside_language_are_refused():
    two = {
        "text": "What did Grandmother feel about trees? a. Who did she want to cut down?",
        "answer": "x",
    }
    assert "ONE question" in issues(two, part())  # English XIII Q1
    order = {
        "text": "வரிசை மாறியுள்ள சொற்களைச் சரியான வரிசையில் அமைத்து எழுதுக: தமிழ் எங்கள்",
        "answer": "x",
        "marking_points": [{"point": "x", "marks": 4}],
    }
    assert "language exercises" in issues(order, part(marks_each=4))  # Tamil IV Q18


# ---- Q. not copied from the sample paper
def test_questions_copied_from_the_sample_are_refused():  # Social VIII Q36
    sample = ['"India is a land of diversity, yet we are all united". Explain.']
    q = {
        "text": "“India is a land of diversity, yet we are all united”. Explain.",
        "answer": "x" * 10,
        "marking_points": [{"point": "x", "marks": 2}],
    }
    assert "copied from the sample" in issues(q, part(), samples=sample)


def test_the_sample_questions_are_kept_with_the_pattern():
    p = pattern_from_transcript(
        [
            {
                "header": {"total_marks": 2},
                "groups": [
                    {
                        "numeral": "I",
                        "title": "Short answers",
                        "marks": "1 x 2 = 2",
                        "items": 1,
                        "item_texts": ["What is history?"],
                        "example": "What is history?",
                    }
                ],
            }
        ],
        "S",
    )
    assert "What is history?" in p["sample_questions"]


# ---- Tamil duplicates are now detected (they were invisible before)
def test_tamil_near_duplicates_are_detected():  # Tamil Q11 / Q17
    a = "மழையின் சிறப்பினைத் திருக்குறள் எவ்வாறு விளக்குகிறது?"
    b = "திருக்குறள் மழையின் சிறப்பினை எவ்வாறு விளக்குகிறது?"
    assert similar(a, b)
