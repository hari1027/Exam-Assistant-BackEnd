"""Small sample textbooks made on the fly for the tests."""

import pymupdf as fitz

UNITS = [
    (
        "Measurement",
        "Length is measured in metres. A metre scale and a measuring tape help us "
        "measure length accurately. The SI unit of mass is the kilogram.",
    ),
    (
        "Forces and Motion",
        "A force is a push or a pull. Friction is a force that opposes motion "
        "between two surfaces in contact. Gravity pulls objects towards the Earth.",
    ),
    (
        "Matter Around Us",
        "Matter is anything that has mass and occupies space. Solids, liquids "
        "and gases are the three states of matter. Water boils at 100 degrees.",
    ),
]


def sample_textbook(
    *, bookmarks: bool = True, pages_per_unit: int = 3, exercises: bool = False
) -> bytes:
    """A front page, then each unit over a few pages, with a running header."""
    doc = fitz.open()
    cover = doc.new_page()
    cover.insert_text((72, 100), "SCIENCE  Standard VII  Term I", fontsize=20)
    cover.insert_text((72, 140), "Government of Tamil Nadu", fontsize=12)
    toc = []
    for number, (title, sentences) in enumerate(UNITS, start=1):
        for i in range(pages_per_unit):
            page = doc.new_page()
            y = 72
            page.insert_text((72, y), f"Unit {number}  {title}", fontsize=16 if i == 0 else 9)
            if i == 0:
                toc.append([1, f"Unit {number} {title}", doc.page_count])
            body = (f"{sentences} " * 6).strip()
            if exercises and i == pages_per_unit - 1:  # the unit's last page: book back questions
                body = (
                    "EVALUATION\nI. Choose the correct answer\n"
                    + " ".join(
                        f"{q}. Which of these is about {title.lower()}? "
                        "(a) one (b) two (c) three (d) four"
                        for q in range(1, 8)
                    )
                    + "\nII. Fill in the blanks\n"
                    + " ".join(
                        f"{q}. {title} is studied in unit {number} ______ ." for q in range(1, 8)
                    )
                )
            page.insert_textbox(fitz.Rect(72, y + 30, 520, 760), body, fontsize=11)
    if bookmarks:
        doc.set_toc(toc)
    data = doc.tobytes()
    doc.close()
    return data
