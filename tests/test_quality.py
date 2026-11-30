"""The quality rules, built from the mistakes found in a real generated paper."""

import pytest

from app.papers import generate as gen
from app.papers.generate import Slot
from app.papers.patterns import pattern_from_transcript
from app.papers.patterns import problems as pattern_problems
from app.papers.quality import problems

MCQ = {"question_type": "mcq", "options": 3, "title": "Choose the correct answer", "marks_each": 1}


def test_an_answer_already_in_the_sentence_is_caught():
    q = {
        "text": "The spice most common ________ used today is the red chilli pepper.",
        "options": ["always", "often", "used"],
        "answer": "used",
    }
    assert any("already appears in the sentence" in p for p in problems(q, MCQ, []))
    fine = {
        **q,
        "answer": "often",
        "text": "The spice ________ used today is the red chilli pepper.",
    }
    assert problems(fine, MCQ, []) == []


def test_mcq_answer_must_be_one_option():
    q = {
        "text": "The island was a green ____",
        "options": ["forest", "paradise", "garden"],
        "answer": "a paradise",
    }
    assert any("exactly one of the options" in p for p in problems(q, MCQ, []))


def test_duplicates_are_caught():
    part = {
        "question_type": "fill_blank",
        "title": "Answer the following questions",
        "marks_each": 1,
    }
    a = "Sea turtles live their _________ (hole / whole) life in the sea ."
    b = "Sea turtles live their _________ life in the sea."
    assert any("almost the same" in p for p in problems({"text": b, "answer": "whole"}, part, [a]))


def test_comprehension_answers_must_come_from_the_passage():
    part = {
        "question_type": "custom",
        "layout": "passage",
        "marks_each": 1,
        "title": "Read the following passage and answer the questions given below",
    }
    passage = "One morning I noticed the tendril of a creeping vine trailing near Grandfather."
    good = {
        "text": "What was trailing near the veranda steps?",
        "answer": "The tendril of a creeping vine",
    }
    bad = {
        "text": "When the traveller started to make the soup, the villagers ----------",
        "answer": "laughed at him",
    }
    assert problems(good, part, [], passage) == []
    assert any("not answered by the passage" in p for p in problems(bad, part, [], passage))


def test_quote_from_memory_needs_from_to_and_the_full_lines():
    part = {"question_type": "long", "title": "Quote from memory", "marks_each": 5}
    summary = {
        "text": "My mother would say: Little boy Raj, go to Muthu's...",
        "answer": "The poem describes Raj's mother giving him a list.",
        "marking_points": [{"point": "lines", "marks": 5}],
    }
    issues = " ".join(problems(summary, part, []))
    assert "From: ... To:" in issues and "full lines of the poem" in issues
    right = {
        "text": "From: My mother would say To: Mother twists my ears Ouch!",
        "answer": "My mother would say / Little boy Raj / Go to Muthu's and get some cinnamon, "
        "betel leaves and ginger and garlic / ... / Mother twists my ears Ouch!",
        "marking_points": [{"point": "lines", "marks": 5}],
    }
    assert problems(right, part, []) == []


def test_a_failing_question_is_rewritten_once_with_the_reason(monkeypatch):
    calls = []

    def writer(**kwargs):
        calls.append(kwargs.get("instruction", ""))
        slot = kwargs["wanted"][0]
        text = (
            "Sea turtles live their ____ life in the sea."
            if len(calls) == 1
            else "The female turtles lay ____ on the beach."
        )
        return [
            {
                "slot": slot.slot,
                "variant": "",
                "text": text,
                "answer": "whole",
                "options": [],
                "marking_points": [],
            }
        ]

    monkeypatch.setattr(gen, "write_questions", writer)
    part = {"question_type": "fill_blank", "title": "Fill in the blanks", "marks_each": 1}
    out = gen.write_checked(
        part=part,
        wanted=[Slot(0, 4, "", "lesson", "c1")],
        avoid=["Sea turtles live their whole ____ in the sea."],
    )
    assert len(calls) == 2 and "almost the same" in calls[1]
    assert out[0]["text"].startswith("The female turtles")


def test_a_b_sub_part_on_the_next_page_is_its_own_group():
    page_1 = {
        "header": {"total_marks": 4},
        "groups": [
            {
                "section": "SECTION - B",
                "numeral": "IX",
                "title": "a) Write the plural form",
                "marks": "2 x 1 = 2",
                "items": 2,
            }
        ],
    }
    page_2 = {
        "groups": [
            {
                "numeral": "b)",
                "title": "Write Suitable Suffix for following words",
                "marks": "2 x 1 = 2",
                "items": 2,
                "continued": True,
            }
        ]
    }
    p = pattern_from_transcript([page_1, page_2], "x")
    assert [x["label"] for x in p["parts"]] == ["IX a", "IX b"]
    assert p["parts"][1]["section"] == "SECTION - B" and p["total_marks"] == 4


def test_a_section_split_in_two_places_is_flagged():
    from app.papers.patterns import normalize

    parts = [
        {
            "title": t,
            "section": s,
            "question_type": "custom",
            "marks_each": 1,
            "printed": 1,
            "label": label,
        }
        for t, s, label in (
            ("A1", "SECTION - A", "I"),
            ("B1", "SECTION - B", "II"),
            ("E1", "SECTION - E", "XVI"),
            ("B2", "SECTION - B", "IX b"),
        )
    ]
    issues = pattern_problems(normalize({"total_marks": 4, "parts": parts}))
    assert any("IX b" in i and "move it up" in i for i in issues)


@pytest.mark.parametrize(
    "bad", [{"options": ["a", "a", "b"], "answer": "a"}, {"options": ["a", "b"], "answer": "a"}]
)
def test_option_problems(bad):
    assert problems({"text": "Pick one ____", **bad}, MCQ, [])
