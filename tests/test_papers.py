"""Phase 3A parts 2 and 3: writing, editing, approving and downloading a paper."""

import itertools
import re
import uuid

import pymupdf as fitz
import pytest

from app.library.worker import run_pending_jobs
from app.papers import generate as gen
from app.papers import patterns as rules
from app.papers import workspace
from tests.books import sample_textbook
from tests.conftest import auth, login, make_user
from tests.test_library import upload
from tests.test_school import SchoolWorld

counter = itertools.count(1)


POEM = (
    "The coconut grows up straight and tall / it sways in the breeze above us all / "
    "its leaves are green its fruit is sweet / a gift of nature for us to eat"
)


def fake_writer(system, user, image_jpeg=None):
    """Answers the generator's real prompt: one well-formed question per slot line."""
    marks = int(re.search(r"(\d+) mark\(s\) per question", user).group(1))
    guide = user.split("Question type:")[1].split("Write one question")[0]
    passage = re.search(r'answerable from this passage printed in the paper: "(.*?)"', user)
    out = []
    for slot, kind in re.findall(r"- slot (\d+[ab]?): (BOOK BACK|LESSON)", user):
        n = next(counter)
        text, answer, options = (
            f"Explain idea{n} using example{n * 7919 % 10007}?",
            (
                f"Answer {n} covers point{n} and detail{n * 7} with reason{n * 13} fully"
                if marks >= 2
                else f"Answer {n}"
            ),
            [],
        )
        if "Choose the correct answer:" in guide:
            options, answer = (
                [f"choice{n}x", f"choice{n}y", f"choice{n}z", f"choice{n}w"],
                f"choice{n}y",
            )
            if "exactly 3" in guide:
                options = options[:3]
        elif "Fill in the blank" in guide or "HOMOPHONES" in guide:
            text = f"Topic{n} belongs with ____ in group{n * 7919 % 10007}."
        elif "True or false" in guide:
            answer = "True" if n % 2 else "False"
        if "CLASSIFY" in guide:
            text, answer = [
                ("Close the window quickly.", "Command"),
                ("Please lend me your pencil.", "Request"),
                ("Turtles lay their eggs on sandy beaches.", "Statement"),
                ("Would you please carry this bag?", "Request"),
            ][n % 4]
        if "QUOTE FROM MEMORY" in guide:
            text, answer = f"From: The coconut grows ({n}) To: for us to eat", POEM
        if "COMPREHENSION" in guide:
            answer = "Sea turtles lay eggs on beaches"
        out.append(
            {
                "slot": slot,
                "text": text,
                "options": options,
                "answer": answer,
                "marking_points": (
                    [{"point": "main idea", "marks": marks - 1}, {"point": "a reason", "marks": 1}]
                    if marks >= 3
                    else [{"point": "main idea", "marks": marks}]
                    if marks >= 2
                    else []
                ),
                "difficulty": "medium",
                "source": "B1" if kind == "BOOK BACK" else "L1",
            }
        )
    if 'Return "passage"' in user and not passage:
        return {
            "passage": "Sea turtles lay their eggs on sandy beaches at night.",
            "questions": out,
        }
    return {"questions": out}


@pytest.fixture
def setup(client, monkeypatch):
    monkeypatch.setattr(gen, "ask_json", fake_writer)
    make_user("owner", master=True)
    owner = auth(login(client, "owner")["access_token"])
    book = upload(client, owner, sample_textbook(exercises=True)).json()
    run_pending_jobs()
    book = client.get(f"/api/admin/library/textbooks/{book['id']}", headers=owner).json()
    world = SchoolWorld(client, "SVM01")
    world.assign("7-A", "Science", "kavitha")
    pattern = client.post(
        "/api/school/patterns",
        headers=world.admin,
        json=client.get("/api/school/patterns/default", headers=world.admin).json()["pattern"],
    ).json()
    exam = client.post(
        "/api/school/exams",
        headers=world.admin,
        json={
            "exam_type": "quarterly",
            "standard": 7,
            "subject_id": world.subject(7, "Science"),
            "pattern_id": pattern["id"],
            "difficulty": "hard",
            "paper_setter_id": world.teachers["kavitha"],
            "textbook_ids": [book["id"]],
            "portion_chapter_ids": [c["id"] for c in book["chapters"]],
        },
    ).json()
    return world, exam, world.teacher("kavitha")


def make_paper(client, world, exam, setter):
    started = client.post(f"/api/school/exams/{exam['id']}/paper", headers=setter)
    assert started.status_code == 201, started.text
    assert started.json()["status"] == "generating"
    run_pending_jobs()
    return client.get(f"/api/school/papers/{started.json()['id']}", headers=setter).json()


def all_questions(paper):
    return [q for part in paper["parts"] for q in part["questions"]]


def test_a_whole_paper_is_written_with_the_difficulty_mix(client, setup):
    world, exam, setter = setup
    assert client.get("/api/school/my-papers", headers=setter).json()[0]["status"] == "not_started"
    paper = make_paper(client, world, exam, setter)
    assert paper["status"] == "draft"
    # 10 + 5 + 5 + 5 + 13 + 10 printed, plus 2 either/or pairs = 52 questions
    assert len(all_questions(paper)) == 52
    assert [i for i in paper["issues"] if i["level"] == "error"] == []
    assert paper["book_back_target"] == 70 and abs(paper["book_back_actual"] - 70) <= 10
    numbers = [q["number"] for q in all_questions(paper) if q["variant"] in ("", "a")]
    assert numbers == list(range(1, 51))  # numbered straight through the paper
    long_part = paper["parts"][-1]["questions"]
    assert [(q["number"], q["variant"]) for q in long_part] == [
        (49, "a"),
        (49, "b"),
        (50, "a"),
        (50, "b"),
    ]
    assert client.get("/api/school/my-papers", headers=setter).json()[0]["status"] == "draft"


def test_one_click_actions_and_undo(client, setup):
    world, exam, setter = setup
    paper = make_paper(client, world, exam, setter)
    base = f"/api/school/papers/{paper['id']}"
    q7 = next(q for q in all_questions(paper) if q["number"] == 7)

    harder = client.post(
        f"{base}/questions/{q7['id']}/regenerate", headers=setter, json={"mode": "harder"}
    ).json()
    new_q7 = next(q for q in all_questions(harder) if q["number"] == 7)
    assert new_q7["text"] != q7["text"] and harder["last_change"] == "A harder question"
    undone = client.post(f"{base}/undo", headers=setter).json()
    assert next(q for q in all_questions(undone) if q["number"] == 7)["text"] == q7["text"]

    removed = client.delete(f"{base}/questions/{q7['id']}", headers=setter).json()
    assert any("Question 7" in i["message"] and i["level"] == "error" for i in removed["issues"])
    filled = client.post(f"{base}/fill-missing", headers=setter).json()
    assert len(all_questions(filled)) == 52
    assert not [i for i in filled["issues"] if i["level"] == "error"]

    q1 = next(q for q in all_questions(filled) if q["number"] == 1)
    edited = client.patch(
        f"{base}/questions/{q1['id']}",
        headers=setter,
        json={
            "text": "What is the SI unit of length?",
            "answer": "metre",
            "options": ["metre", "gram", "litre", "second"],
        },
    ).json()
    assert next(q for q in all_questions(edited) if q["number"] == 1)["answer"] == "metre"


def test_the_chat_editor_applies_operations(client, setup, monkeypatch):
    world, exam, setter = setup
    paper = make_paper(client, world, exam, setter)
    monkeypatch.setattr(
        workspace,
        "ask_json",
        lambda system, user, image_jpeg=None, **_: {
            "reply": "I'll replace question 7 with a harder one and remove question 3.",
            "operations": [
                {"op": "replace", "number": 7, "mode": "harder"},
                {"op": "remove", "number": 3},
                {"op": "replace", "number": 999},
            ],
        },
    )
    r = client.post(
        f"/api/school/papers/{paper['id']}/chat",
        headers=setter,
        json={"message": "replace Q7 with a harder one and remove Q3"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changes"][0].startswith("Wrote a new question 7")
    assert "Removed question 3" in body["changes"][1] and "no question 999" in body["changes"][2]
    assert [m["role"] for m in body["paper"]["chat"]] == ["user", "assistant"]
    assert body["paper"]["last_change"].startswith("Chat: replace Q7")
    # A message that changes nothing leaves no undo step.
    monkeypatch.setattr(
        workspace,
        "ask_json",
        lambda system, user, image_jpeg=None, **_: {
            "reply": "Part V has 13 questions.",
            "operations": [],
        },
    )
    quiet = client.post(
        f"/api/school/papers/{paper['id']}/chat",
        headers=setter,
        json={"message": "how many questions in part V?"},
    ).json()
    assert quiet["changes"] == [] and quiet["paper"]["last_change"].startswith("Chat: replace Q7")


def test_the_setter_cannot_change_the_pattern(client, setup, monkeypatch):
    world, exam, setter = setup
    paper = make_paper(client, world, exam, setter)
    monkeypatch.setattr(
        workspace,
        "ask_json",
        lambda system, user, image_jpeg=None, **_: {
            "reply": "Part V will print 12 questions.",
            "operations": [{"op": "change_part", "part": "Part V", "printed": 12}],
        },
    )
    body = client.post(
        f"/api/school/papers/{paper['id']}/chat",
        headers=setter,
        json={"message": "print only 12 in part V"},
    ).json()
    assert "set by the principal" in body["changes"][0]
    assert (
        body["paper"]["parts"][4]["printed"] == 13
        and len(body["paper"]["parts"][4]["questions"]) == 13
    )


def test_marks_must_be_exact_to_submit(client, setup):
    from app.core.database import platform_session
    from app.models import PaperQuestion

    world, exam, setter = setup
    paper = make_paper(client, world, exam, setter)
    assert paper["marks_actual"] == paper["total_marks"] == 100
    base = f"/api/school/papers/{paper['id']}"
    long_q = paper["parts"][5]["questions"][0]  # Part VI: 5 marks each

    # Marking points by hand must add up to the question's marks.
    bad = client.patch(
        f"{base}/questions/{long_q['id']}",
        headers=setter,
        json={"marking_points": [{"point": "idea", "marks": 3}]},
    )
    assert bad.status_code == 422 and "add up to 3" in bad.text
    ok = client.patch(
        f"{base}/questions/{long_q['id']}",
        headers=setter,
        json={"marking_points": [{"point": "idea", "marks": 3}, {"point": "example", "marks": 2}]},
    )
    assert ok.status_code == 200

    # A question whose marks don't match its part blocks submitting. In "answer any 7
    # of 10" (Part VI) the best answers still reach full marks, so the total holds;
    # in an either/or pair that everyone answers (Part VII), the total drops too.
    any_part = paper["parts"][5]["questions"][1]
    must_answer = next(q for q in paper["parts"][6]["questions"] if q["variant"] == "a")
    with platform_session() as db:
        db.get(PaperQuestion, uuid.UUID(any_part["id"])).marks = 3
        db.get(PaperQuestion, uuid.UUID(must_answer["id"])).marks = 8
        db.commit()
    checked = client.get(base, headers=setter).json()
    errors = " ".join(i["message"] for i in checked["issues"] if i["level"] == "error")
    assert "carries 3 marks, but Part VI gives 5" in errors
    assert "carries 8 marks, but Part VII gives 10" in errors
    assert "adds up to 98 marks, but it must be 100" in errors
    assert checked["marks_actual"] == 98
    assert client.post(f"{base}/submit", headers=setter).status_code == 422


def test_approval_flow_and_downloads(client, setup):
    world, exam, setter = setup
    paper = make_paper(client, world, exam, setter)
    base = f"/api/school/papers/{paper['id']}"
    q2 = next(q for q in all_questions(paper) if q["number"] == 2)
    client.delete(f"{base}/questions/{q2['id']}", headers=setter)
    blocked = client.post(f"{base}/submit", headers=setter)
    assert blocked.status_code == 422 and "Question 2" in blocked.text
    client.post(f"{base}/fill-missing", headers=setter)
    assert client.get(f"{base}/download", headers=setter).status_code == 403  # not approved yet

    submitted = client.post(f"{base}/submit", headers=setter).json()
    assert submitted["status"] == "submitted" and submitted["can_edit"] is False
    assert client.post(f"{base}/fill-missing", headers=setter).status_code == 409
    queue = client.get("/api/school/papers?status=submitted", headers=world.admin).json()
    assert queue["total"] == 1 and queue["items"][0]["setter_name"] == "Kavitha"

    returned = client.post(
        f"{base}/return", headers=world.admin, json={"comment": "Please make Part VII harder."}
    ).json()
    assert returned["status"] == "returned"
    again = client.get(base, headers=setter).json()
    assert again["can_edit"] and again["review_comment"] == "Please make Part VII harder."
    client.post(f"{base}/submit", headers=setter)
    approved = client.post(f"{base}/approve", headers=world.admin).json()
    assert approved["status"] == "approved" and approved["can_edit"] is False

    pdf = client.get(f"{base}/download?format=pdf", headers=setter)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    text = "".join(page.get_text() for page in fitz.open(stream=pdf.content, filetype="pdf"))
    assert "Quarterly Examination" in text and "Part I - Choose the correct answer" in text
    assert "10 x 1 = 10" in text and "(OR)" in text and "Answer any ten questions" in text
    key = client.get(f"{base}/download?format=pdf&answer_key=true", headers=world.admin)
    key_text = "".join(p.get_text() for p in fitz.open(stream=key.content, filetype="pdf"))
    assert "Answer key" in key_text and "main idea" in key_text
    docx = client.get(f"{base}/download?format=docx", headers=world.admin)
    assert docx.status_code == 200 and docx.content[:2] == b"PK"  # a Word file is a zip


def test_papers_are_private(client, setup):
    world, exam, setter = setup
    paper = make_paper(client, world, exam, setter)
    other_teacher = world.teacher("murugan")
    assert client.get(f"/api/school/papers/{paper['id']}", headers=other_teacher).status_code == 404
    assert (
        client.post(f"/api/school/exams/{exam['id']}/paper", headers=other_teacher).status_code
        == 404
    )
    other = SchoolWorld(client, "ABC02")
    assert client.get(f"/api/school/papers/{paper['id']}", headers=other.admin).status_code == 404
    assert client.get(f"/api/school/papers/{paper['id']}", headers=world.admin).status_code == 200


def test_a_paper_from_a_real_sample_comes_out_exactly(client, setup, monkeypatch):
    """Built from the Standard 6 English paper: exact headings, marks, sections,
    option style, numbering per group, and a passage group."""
    from tests.test_sample_paper import PAGE_1, PAGE_2

    world, exam, setter = setup
    page_1 = {
        **PAGE_1,
        "header": {
            **PAGE_1["header"],
            "title": "FIRST TERM - SUMMATIVE EXAM - 2025",
            "numbering": "per_group",
        },
    }
    page_1["groups"] = [
        {**g, "example": "Cavity - a. Calculate b. a hollow space c. Charm"}
        if g["numeral"] == "I"
        else g
        for g in page_1["groups"]
    ]
    pattern = rules.pattern_from_transcript([page_1, PAGE_2], "6th English Quarterly")
    saved = client.post("/api/school/patterns", headers=world.admin, json=pattern)
    assert saved.status_code == 201, saved.text
    client.patch(
        f"/api/school/exams/{exam['id']}",
        headers=world.admin,
        json={"pattern_id": saved.json()["id"]},
    )

    prompts = []

    def recording_writer(system, user, image_jpeg=None):
        prompts.append(user)
        return fake_writer(system, user)

    monkeypatch.setattr(gen, "ask_json", recording_writer)
    paper = make_paper(client, world, exam, setter)
    synonyms = next(x for x in prompts if "Choose the Correct synonyms" in x)
    assert "FORMAT: write every question in exactly the same format" in synonyms
    assert "Cavity - a. Calculate" in synonyms and "exactly 3" in synonyms
    passage_part = next(p for p in paper["parts"] if p["label"] == "XVI")
    assert passage_part["layout"] == "passage" and passage_part["passage"].startswith("Sea turtles")
    second = paper["parts"][1]["questions"]
    assert [q["display_number"] for q in second] == [1, 2, 3]  # numbering starts again
    assert second[0]["number"] == 4  # the chat still uses numbers through the paper

    base = f"/api/school/papers/{paper['id']}"
    client.post(f"{base}/submit", headers=setter)
    client.post(f"{base}/approve", headers=world.admin)
    pdf = client.get(f"{base}/download?format=pdf", headers=setter)
    text = " ".join(
        "".join(p.get_text() for p in fitz.open(stream=pdf.content, filetype="pdf")).split()
    )
    assert "FIRST TERM - SUMMATIVE EXAM" in text and "SECTION - A" in text and "SECTION - E" in text
    assert "I. Choose the Correct synonyms of the following 3 x 1 = 3" in text
    assert "X. Answer the following questions (any three). 3 x 2 = 6" in text
    assert " a. choice" in text and "(a) choice" not in text  # options as the school prints them
    assert "Sea turtles lay their eggs on sandy beaches at night." in text
    # The headings already say "any three" / "any one": no extra note is added under them.
    assert "Answer any three questions." not in text and "Answer any one questions." not in text


def test_odd_ai_answers_and_a_failing_part_dont_stop_the_paper(client, setup, monkeypatch):
    world, exam, setter = setup
    calls = []

    def unreliable(system, user, image_jpeg=None):
        calls.append(1)
        if len(calls) == 2:
            raise ValueError("Model did not return valid JSON")  # one part fails outright
        answer = fake_writer(system, user)
        return answer["questions"]  # a bare list instead of {"questions": [...]}

    monkeypatch.setattr(gen, "ask_json", unreliable)
    paper = make_paper(client, world, exam, setter)
    assert paper["status"] == "draft"
    assert "Couldn't write Part II" in paper["message"]
    assert len(paper["parts"][0]["questions"]) == 10 and paper["parts"][1]["questions"] == []
    monkeypatch.setattr(gen, "ask_json", fake_writer)
    filled = client.post(f"/api/school/papers/{paper['id']}/fill-missing", headers=setter).json()
    assert len(filled["parts"][1]["questions"]) == 5


def test_oddly_labelled_slots_and_copied_numbers_are_handled(client, setup, monkeypatch):
    """The AI labels slots "IX-a 1" or "slot 2" and copies numbers and options into
    the text; every question still lands in a slot, cleaned."""
    world, exam, setter = setup

    def messy(system, user, image_jpeg=None):
        answer = fake_writer(system, user)
        for n, q in enumerate(answer["questions"]):
            q["slot"] = ["IX-a 1", "slot 2", "", "Q 4."][n % 4] if n < 4 else f"slot {q['slot']}"
            q["text"] = f"{n + 1}. {q['text']}"
            if q["options"]:
                q["text"] += " a. one b. two c. three d. four"
        return answer

    monkeypatch.setattr(gen, "ask_json", messy)
    paper = make_paper(client, world, exam, setter)
    assert [i for i in paper["issues"] if i["level"] == "error"] == []  # nothing left empty
    first = paper["parts"][0]["questions"][0]["text"]
    assert not first[0].isdigit() and " a. one" not in first


def test_question_text_is_cleaned():
    from app.papers.generate import clean_question_text as clean

    assert clean("1. Astonished - a. Surprised b. Frightened c. Tired", True) == "Astonished -"
    assert clean("Q2) What is a turtle?", False) == "What is a turtle?"
    assert clean("2019 was a year of change. Why?", False) == "2019 was a year of change. Why?"


def test_exercises_are_found_by_their_content():
    from app.library.chunking import chunk_chapter_with_exercises, looks_like_exercise

    questions = "A. Answer the following. " + " ".join(
        f"{n}. Why did the turtle go back to the sea in part {n}?" for n in range(1, 8)
    )
    story = "Madhi and Selvi walked along the beach and watched the waves for a long time. " * 6
    assert looks_like_exercise(questions) and not looks_like_exercise(story)
    chunks = chunk_chapter_with_exercises([(1, story), (2, questions)])
    assert {c.kind for c in chunks} == {"lesson", "exercise"}


def test_questions_are_named_as_printed():
    from app.papers.workspace import printed_name

    per_part = {
        "numbering": "per_part",
        "parts": [{"label": "I", "printed": 3}, {"label": "IX a", "printed": 2}],
    }
    assert printed_name(per_part, 0, 2) == "Question I.2"
    assert printed_name(per_part, 1, 1) == "Question IX a.1"
    through = {
        "numbering": "continuous",
        "parts": [{"label": "Part I", "printed": 3}, {"label": "Part II", "printed": 2}],
    }
    assert printed_name(through, 1, 1) == "Question 4"


def test_the_review_applies_good_corrections_and_refuses_bad_ones(client, setup, monkeypatch):
    from app.papers import review

    world, exam, setter = setup
    paper = make_paper(client, world, exam, setter)
    q1, q2, q3 = paper["parts"][0]["questions"][:3]
    monkeypatch.setattr(
        review,
        "ask_json",
        lambda system, user, image_jpeg=None, **_: {
            "corrections": [
                {
                    "ref": "Q1",
                    "problem": "The answer was not one of the options.",
                    "text": "Which force pulls objects towards the Earth?",
                    "options": ["Gravity", "Friction", "Magnetism", "Tension"],
                    "answer": "Gravity",
                },
                {
                    "ref": "Q2",
                    "problem": "Duplicate",
                    "text": q3["text"],  # would copy Q3, still on the paper: refused
                    "options": q3["options"],
                    "answer": q3["options"][1],
                },
                {"ref": "Q999", "problem": "No such question", "text": "x", "answer": "y"},
            ]
        },
    )
    body = client.post(f"/api/school/papers/{paper['id']}/review", headers=setter).json()
    assert body["changes"] == ["Q1: The answer was not one of the options."]
    after = body["paper"]["parts"][0]["questions"]
    assert after[0]["answer"] == "Gravity" and after[1]["text"] == q2["text"]
    assert body["paper"]["last_change"] == "The AI review's corrections"
