"""Understanding requests before searching (no AI involved)."""

from app.library.planner import ChapterInfo, plan_request

CHAPTERS = [
    ChapterInfo("c1", 1, "Sea Turtles"),
    ChapterInfo("c2", 2, "Forces and Motion"),
    ChapterInfo("c3", 3, "Matter Around Us"),
]


def plan(text, history=()):
    return plan_request(text, CHAPTERS, list(history))


def test_the_failing_request_from_the_teacher():
    p = plan("give 5 choose the correct answer questions from chapter 1")
    assert (p.task, p.chapter_ids, p.count) == ("questions", ["c1"], 5)


def test_chapter_references_in_many_forms():
    assert plan("summary of unit II").chapter_ids == ["c2"]
    assert plan("key points of lesson three").chapter_ids == ["c3"]
    assert plan("questions on the first chapter").chapter_ids == ["c1"]
    assert plan("10 mcqs on the 2nd unit").chapter_ids == ["c2"]
    assert plan("make a quiz about sea turtles").chapter_ids == ["c1"]  # by title
    assert plan("compare chapter 1 and chapter 3").chapter_ids == ["c1", "c3"]
    assert plan("chapter 9 questions").chapter_ids == []  # no such chapter


def test_tasks():
    assert plan("hi").task == "greeting"
    assert plan("Thank you!").task == "greeting"
    assert plan("how many chapters are there").task == "structure"
    assert plan("fill in the blanks from chapter 2").task == "questions"
    assert plan("summarise chapter 3").task == "summary"
    assert plan("why do sea turtles lay eggs on the beach?").task == "content"


def test_follow_ups_reuse_the_previous_request():
    history = [
        {"role": "user", "content": "give 5 MCQs from chapter 2"},
        {"role": "assistant", "content": "1. ..."},
    ]
    p = plan("give 5 more", history)
    assert (p.task, p.chapter_ids, p.follow_up) == ("questions", ["c2"], True)
    harder = plan("make them harder", history)
    assert harder.task == "questions" and harder.chapter_ids == ["c2"]
    # A new chapter in the follow-up wins over the previous one.
    assert plan("now 5 more from chapter 3", history).chapter_ids == ["c3"]
