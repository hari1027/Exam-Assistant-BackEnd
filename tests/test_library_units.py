"""The reading pipeline's building blocks, without the API."""

from app.library.chapters import detect, from_headings
from app.library.chunking import MIN_WORDS, OVERLAP_WORDS, TARGET_WORDS, chunk_chapter


def test_chapters_from_bookmarks_skip_front_matter():
    toc = [
        [1, "Contents", 2],
        [1, "Unit 1 Measurement", 3],
        [1, "Unit 2: Forces", 9],
        [1, "Unit 3 - Matter", 15],
    ]
    chapters, how = detect(toc, ["text"] * 20)
    assert how == "bookmarks"
    assert [(c.number, c.title, c.start_page, c.end_page) for c in chapters] == [
        (1, "Measurement", 3, 8),
        (2, "Forces", 9, 14),
        (3, "Matter", 15, 20),
    ]


def test_chapters_from_headings_ignore_running_headers():
    pages = [
        "Cover page",
        "Unit 1\nMeasurement\ntext",
        "Unit 1 Measurement\nmore",
        "Unit II  Forces and Motion\ntext",
        "Unit II Forces and Motion\nmore",
        "Lesson 3: Matter",
    ]
    chapters = from_headings(pages)
    assert [(c.number, c.title, c.start_page, c.end_page) for c in chapters] == [
        (1, "Measurement", 2, 3),
        (2, "Forces and Motion", 4, 5),
        (3, "Matter", 6, 6),
    ]


def test_no_structure_means_one_whole_book_chapter():
    chapters, how = detect([], ["just some text", "more text"])
    assert how == "whole book" and chapters[0].start_page == 1 and chapters[0].end_page == 2


def test_chunks_have_target_size_overlap_and_start_pages():
    words = " ".join(f"w{i}" for i in range(900))
    chunks = chunk_chapter([(5, words[: len(words) // 2]), (6, words[len(words) // 2 :])])
    assert all(len(c.text.split()) <= TARGET_WORDS for c in chunks)
    first, second = chunks[0].text.split(), chunks[1].text.split()
    assert first[-OVERLAP_WORDS:] == second[:OVERLAP_WORDS]  # the overlap
    assert chunks[0].page == 5


def test_hyphenated_line_breaks_are_rejoined_and_scraps_dropped():
    chunks = chunk_chapter([(1, "Plants make food by photo-\nsynthesis. " * 20), (2, "Fig 1")])
    assert "photosynthesis" in chunks[0].text and "photo- synthesis" not in chunks[0].text
    assert chunk_chapter([(1, "Fig 2")])[0].text == "Fig 2"  # a lone scrap is kept only if alone
    assert MIN_WORDS > 2


# ------------------------------------------------------------------ smarter detection

from app.library import chapters as chapter_mod  # noqa: E402


def test_headings_split_over_two_lines_and_roman_numbers():
    pages = [
        "Cover",
        "UNIT\n1\nMeasurement\nLength is...",
        "Measurement\ntext",
        "UNIT - II\nForces and Motion\ntext",
        "Lesson Three\nMatter\ntext",
    ]
    found = chapter_mod.from_headings(pages)
    assert [(c.number, c.title, c.start_page) for c in found] == [
        (1, "Measurement", 2),
        (2, "Forces and Motion", 4),
        (3, "Matter", 5),
    ]


def test_contents_page_read_by_ai_with_front_matter_offset(monkeypatch):
    # 4 front pages (cover, preface, contents, blank); printed page 1 = PDF page 5.
    pages = [
        "Science Standard 7",
        "Preface ...",
        "CONTENTS\nUnit Title Page\n1 Measurement 1\n2 Forces and Motion 4\n3 Matter Around Us 7",
        "",
    ]
    pages += [
        "Measurement\nLength is measured",
        "more",
        "more",
        "Forces and Motion\nA force is",
        "more",
        "more",
        "Matter Around Us\nMatter is",
        "more",
        "more",
    ]

    def fake_ai(system, user):
        assert "CONTENTS" in user
        return {
            "chapters": [
                {"number": 1, "title": "Measurement", "printed_page": 1},
                {"number": 2, "title": "Forces and Motion", "printed_page": 4},
                {"number": 3, "title": "Matter Around Us", "printed_page": 7},
            ]
        }

    monkeypatch.setattr(chapter_mod, "_ai", fake_ai)
    found, how = chapter_mod.detect([], pages)
    assert how == "contents page"
    assert [(c.title, c.start_page, c.end_page) for c in found] == [
        ("Measurement", 5, 7),
        ("Forces and Motion", 8, 10),
        ("Matter Around Us", 11, 13),
    ]


def test_page_tops_read_by_ai_when_there_is_no_contents(monkeypatch):
    pages = ["Cover", "Intro"] + [f"page text {i}" for i in range(10)]
    # No "Contents" page here, so the AI is asked once: for the page tops.
    answers = iter(
        [
            {
                "chapters": [
                    {"number": 1, "title": "Plants", "start_page": 3},
                    {"number": 2, "title": "Animals", "start_page": 8},
                ]
            },
        ]
    )
    monkeypatch.setattr(chapter_mod, "_ai", lambda system, user: next(answers))
    found, how = chapter_mod.detect([], pages)
    assert how.startswith("page headings")
    assert [(c.title, c.start_page, c.end_page) for c in found] == [
        ("Plants", 3, 7),
        ("Animals", 8, 12),
    ]


def test_without_ai_the_heading_patterns_still_work(monkeypatch):
    monkeypatch.setattr(chapter_mod, "_ai", lambda system, user: None)
    pages = ["Cover", "Unit 1 Light\ntext", "Unit 1 Light\nmore", "Unit 2 Sound\ntext"]
    found, how = chapter_mod.detect([], pages)
    assert how == "headings" and len(found) == 2
