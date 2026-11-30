"""Each test reproduces a defect found in the third set of created Std 6 papers."""

from types import SimpleNamespace as Q

from app.papers import export
from app.papers.generate import tidy
from app.papers.patterns import normalize
from app.papers.quality import problems, topic_keys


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


def issues(q, p, others=(), samples=None):
    return " | ".join(problems(q, p, list(others), "", None, samples))


def test_one_topic_cannot_fill_the_paper_even_with_tamil_word_endings():  # Tamil: rain x 11
    others = [
        "மழையால் உலகம் எவ்வாறு நிலைபெறுகிறது?",
        "மழையின் சிறப்பினை விளக்குக.",
        "மழையை ஏன் சேமிக்க வேண்டும்?",
    ]
    q = {
        "text": "மழையில்லா காலங்களில் என்ன நிகழும்?",
        "answer": "பசி உயிர்களை வாட்டும் உழவர்கள் ஏர் பிடிக்க மாட்டார்கள்",
    }
    assert "already asked 3 times" in issues(q, part(), others)
    assert topic_keys("மழையால்") & topic_keys("மழையின்")  # one topic, different endings


def test_an_mcq_must_ask_something():  # Tamil I Q3: a statement with the answer inside
    p = part(title="பொருத்தமானவற்றைத் தேர்ந்தெடுக்க.", question_type="mcq", marks_each=1)
    q = {
        "text": "மழையால் உலகம் நிலைபெற்று வருவதால் மழையே அமிழ்தம் என உணரவேண்டும்.",
        "options": ["நிலம்", "நீர்", "மழை", "காற்று"],
        "answer": "மழை",
    }
    assert "must ask something" in issues(q, p)
    ok = {**q, "text": "உலகம் நிலைபெற்று வருவதால் ______ அமிழ்தம் என உணரவேண்டும்."}
    assert "must ask something" not in issues(ok, p)


def test_a_cut_off_answer_is_refused():  # Maths Q41(b)(iv)
    q = {
        "text": "Write 19888800 in words in the International System.",
        "answer": "Nineteen million eight hundred eighty-eight thousand eight hundred hundred...",
        "marking_points": [{"point": "words", "marks": 2}],
    }
    assert "cut off" in issues(q, part())


def test_a_plain_question_cannot_be_classified():  # English VIII Q2
    p = part(
        title="Classify the following sentences as command, request or Statement.",
        question_type="custom",
        marks_each=1,
    )
    assert "not a command, request or statement" in issues(
        {"text": "Did they get on an aeroplane and come here?", "answer": "Statement"}, p
    )
    assert "not a command" not in issues(
        {"text": "Will you please remove the trees growing on the wall?", "answer": "Request"}, p
    )


def test_copies_of_sample_mcqs_are_caught_without_their_options():  # Tamil VI Q27
    sample = ["தொன்மை என்னும் சொல்லின் பொருள் ______. அ) புதுமை ஆ) பழமை இ) பெருமை ஈ) சீர்மை"]
    p = part(title="பொருத்தமான சொல்லை தேர்ந்தெடுத்து எழுதுக.", question_type="custom", marks_each=1)
    q = {"text": "'தொன்மை' என்னும் சொல்லின் பொருள் ________. (பழமை / புதுமை)", "answer": "பழமை"}
    assert "copied from the sample" in issues(q, p, samples=sample)


def test_answers_must_suit_their_marks():  # Social Q28, Tamil Q19 / Q23
    assert "too short for 2 marks" in issues(
        {
            "text": "Name the smallest ocean on the Earth.",
            "answer": "Arctic Ocean",
            "marking_points": [{"point": "x", "marks": 2}],
        },
        part(),
    )
    four = part(marks_each=4)
    assert "at least two marking points" in issues(
        {
            "text": "Explain how rain sustains the world and why.",
            "answer": "Rain " * 20,
            "marking_points": [{"point": "meaning", "marks": 4}],
        },
        four,
    )


def test_book_section_references_are_refused():  # Tamil VIII Q33(a)
    q = {
        "text": "உன் பொறுப்புகள் யாவை? (இயல் இரண்டு - என் பொறுப்புகள் பகுதியில் உள்ளவற்றைக் கொண்டு எழுதுக)",
        "answer": "x " * 30,
        "marking_points": [{"point": "a", "marks": 3}, {"point": "b", "marks": 3}],
    }
    assert "part of the textbook" in issues(q, part(marks_each=6, question_type="long"))


def test_tables_on_one_line_and_without_edge_bars_print_as_tables():  # Maths Q39, Q41(b)
    flat = "Vehicles sold. | Car | 7 | | Van | 3 | | Bus | 2 | How many in all?"
    assert tidy(flat).count("\n") >= 2
    blocks = export.text_blocks(
        "Read the table.\nName of the Star | Diameter\nSun | 864730\nVega | 2594200"
    )
    assert (
        "table",
        [["Name of the Star", "Diameter"], ["Sun", "864730"], ["Vega", "2594200"]],
    ) in blocks


def test_empty_options_are_never_printed():  # English III Q4 "d."
    mcq = {
        "label": "III",
        "title": "Choose the correct answer",
        "question_type": "mcq",
        "marks_each": 1,
        "printed": 1,
        "to_answer": 1,
        "options": 4,
        "option_style": "a.",
    }
    pattern = normalize({"parts": [mcq], "total_marks": 1})
    header = export.Header(
        school="S",
        exam_type="quarterly",
        exam_title="T",
        year="2026-27",
        standard=6,
        subject="English",
        total_marks=1,
        duration_minutes=120,
        instructions="",
        numbering="continuous",
    )
    q = Q(
        part_index=0,
        slot=1,
        variant="",
        question_type="mcq",
        text="______ led to a lake.",
        options=["long mud path", "mud long path", "path mud long", ""],
        answer="long mud path",
        marking_points=[],
    )
    html = export._pdf_body(header, export.layout(pattern, [q]), False, "s")
    assert "c. path mud long" in html and "d." not in html
