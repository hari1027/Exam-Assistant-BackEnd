"""Reading a real question paper's pattern (based on a Standard 6 English paper)."""

import pymupdf as fitz

from app.papers import patterns as rules

# What the AI transcribes from the two scanned pages, exactly as printed.
PAGE_1 = {
    "header": {"total_marks": 60, "time": "TIME :2.00 Hrs"},
    "groups": [
        {
            "section": "SECTION - A",
            "numeral": "I",
            "title": "Choose the Correct synonyms of the following",
            "marks": "3 x 1 = 3",
            "items": 3,
            "options": 3,
        },
        {
            "section": "SECTION - A",
            "numeral": "II",
            "title": "Choose the correct antonyms of the following",
            "marks": "3 x 1 = 3",
            "items": 3,
            "options": 3,
        },
        {
            "section": "SECTION - A",
            "numeral": "III",
            "title": "Choose the correct answer",
            "marks": "4 x 1 = 4",
            "items": 4,
            "options": 3,
        },
        {
            "section": "SECTION - A",
            "numeral": "IV",
            "title": "True or False",
            "marks": "2 x 1 = 2",
            "items": 2,
        },
        {
            "section": "SECTION - A",
            "numeral": "V",
            "title": "Match the words to make Correct compound words",
            "marks": "5 x 1 = 5",
            "items": 5,
        },
        {
            "section": "SECTION - A",
            "numeral": "VI",
            "title": "Fill in the blanks with Correct homophone.",
            "marks": "2 x 1 = 2",
            "items": 2,
        },
        {
            "section": "SECTION - B",
            "numeral": "VII",
            "title": "Underline the predicate in the sentences",
            "marks": "2 x 1 = 2",
            "items": 2,
        },
        {
            "section": "SECTION - B",
            "numeral": "VIII",
            "title": "Classify the following sentences as command, request or Statement.",
            "marks": "4 x 1 = 4",
            "items": 4,
        },
        {
            "section": "SECTION - B",
            "numeral": "IX a",
            "title": "Write the plural form of the following words",
            "marks": "2 x 1 = 2",
            "items": 2,
        },
    ],
}
PAGE_2 = {
    "header": {},
    "groups": [
        {
            "section": "",
            "numeral": "IX b",
            "title": "Write Suitable Suffix for following words",
            "marks": "2 x 1 = 2",
            "items": 2,
        },
        {
            "section": "SECTION - C",
            "numeral": "X",
            "title": "Answer the following questions (any three).",
            "marks": "3 x 2 = 6",
            "items": 4,
        },
        {
            "section": "SECTION - C",
            "numeral": "XI",
            "title": "Answer any one of the question in a paragraph",
            "marks": "1 x 5 = 5",
            "items": 2,
        },
        {
            "section": "SECTION - D",
            "numeral": "XII",
            "title": "Quote from memory",
            "marks": "1 x 5 = 5",
            "items": 1,
        },
        {
            "section": "SECTION - D",
            "numeral": "XIII",
            "title": "Answer the following questions",
            "marks": "4 x 1 = 4",
            "items": 4,
        },
        {
            "section": "SECTION - D",
            "numeral": "XIV",
            "title": "Answer in a paragraph",
            "marks": "1 x 4 = 4",
            "items": 1,
        },
        {
            "section": "SECTION - E",
            "numeral": "XV",
            "title": "Identify the speaker/character.",
            "marks": "4 x 1 = 4",
            "items": 4,
        },
        {
            "section": "SECTION - E",
            "numeral": "XVI",
            "title": "Read the following passage and answer the questions given below",
            "marks": "3 x 1 = 3",
            "items": 3,
        },
    ],
}


def test_the_real_paper_comes_out_exactly():
    p = rules.pattern_from_transcript([PAGE_1, PAGE_2], "6th English Quarterly")
    assert (p["total_marks"], p["duration_minutes"]) == (60, 120)
    assert sum(rules.part_marks(x) for x in p["parts"]) == 60 and rules.problems(p) == []
    assert [x["label"] for x in p["parts"]] == [
        "I",
        "II",
        "III",
        "IV",
        "V",
        "VI",
        "VII",
        "VIII",
        "IX a",
        "IX b",
        "X",
        "XI",
        "XII",
        "XIII",
        "XIV",
        "XV",
        "XVI",
    ]
    by = {x["label"]: x for x in p["parts"]}
    assert (by["I"]["question_type"], by["I"]["options"]) == ("mcq", 3)
    assert by["IV"]["question_type"] == "true_false" and by["V"]["question_type"] == "match"
    assert by["VI"]["question_type"] == "fill_blank"
    assert (by["X"]["printed"], by["X"]["to_answer"], by["X"]["choice"], by["X"]["marks_each"]) == (
        4,
        3,
        "any",
        2,
    )
    assert (by["XI"]["printed"], by["XI"]["to_answer"], by["XI"]["question_type"]) == (2, 1, "long")
    assert by["IX b"]["section"] == "SECTION - B"  # none printed on page 2: still under B
    assert [by[n]["section"] for n in ("I", "VII", "X", "XII", "XV")] == [
        "SECTION - A",
        "SECTION - B",
        "SECTION - C",
        "SECTION - D",
        "SECTION - E",
    ]


def test_a_group_continued_on_the_next_page_is_joined():
    first = {
        "header": {"total_marks": 10, "time": "1 hour"},
        "groups": [
            {
                "numeral": "I",
                "title": "Choose the correct answer",
                "marks": "10 x 1 = 10",
                "items": 6,
                "options": 4,
            }
        ],
    }
    second = {"groups": [{"numeral": "I", "title": "", "marks": "", "items": 4, "continued": True}]}
    p = rules.pattern_from_transcript([first, second], "x")
    assert len(p["parts"]) == 1 and p["parts"][0]["printed"] == 10 and p["duration_minutes"] == 60


def test_watermarks_dont_make_a_scan_look_digital():
    watermark = (
        "www.kalviexpress.in\n" * 60
        + "Send Your Question Paper And Study Material-Kalviexpress@Gmail.com"
    )
    assert not rules._looks_digital(watermark)
    real = "\n".join(
        f"{n}. What is the meaning of word number {n} in the lesson?" for n in range(1, 30)
    )
    assert rules._looks_digital(real + "\nI. Choose the correct answer 10 x 1 = 10")


def test_a_scanned_pdf_is_read_page_by_page(monkeypatch):
    calls = []

    def fake_ai(system, user, image_jpeg=None, **_):
        calls.append(image_jpeg is not None)
        return PAGE_1 if len(calls) == 1 else PAGE_2

    monkeypatch.setattr("app.ai.llm.ask_json", fake_ai)
    doc = fitz.open()
    for _ in range(2):
        page = doc.new_page()
        page.insert_text((50, 50), "www.kalviexpress.in " * 5)  # only watermark text
    pattern = rules.read_sample(doc.tobytes(), "6th English.pdf")
    assert calls == [True, True]  # one picture per page, never the watermark text
    assert pattern["total_marks"] == 60 and len(pattern["parts"]) == 17


def test_the_uploaded_scan_is_treated_as_a_scan():
    from pathlib import Path

    path = Path("/mnt/user-data/uploads/6th_English_Thirupattur_Quarterly_exam_Question_2025.pdf")
    if not path.exists():
        return
    doc = fitz.open(path)
    assert not rules._looks_digital("\n".join(rules._real_text(p.get_text()) for p in doc))


def test_minutes():
    assert rules._minutes("TIME :2.00 Hrs") == 120
    assert rules._minutes("2½ hours") == 150 and rules._minutes("3 hours") == 180
    assert rules._minutes("90 minutes") == 90 and rules._minutes("") is None
