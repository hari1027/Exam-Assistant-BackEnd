"""Printable parent login slips: 8 per A4 page, with dashed lines to cut along."""

from dataclasses import dataclass

from fpdf import FPDF

from app.core.config import settings

INK = (29, 63, 158)  # the app's fountain-pen blue
MUTED = (91, 101, 120)


@dataclass
class Slip:
    student_name: str
    class_label: str
    roll_number: str
    username: str
    password: str


def _safe(text: str) -> str:
    """The built-in PDF fonts cover Latin-1 only; replace anything else."""
    return text.encode("latin-1", "replace").decode("latin-1")


def build_slips_pdf(school_name: str, slips: list[Slip]) -> bytes:
    pdf = FPDF(format="A4", unit="mm")
    pdf.set_auto_page_break(False)
    pdf.set_title(f"Parent login slips - {school_name}")
    width, height, margin = 95.0, 68.0, 10.0
    for index, slip in enumerate(slips):
        if index % 8 == 0:
            pdf.add_page()
            pdf.set_draw_color(180, 180, 180)
            pdf.set_dash_pattern(dash=2, gap=2)
            pdf.line(105, margin, 105, 287)
            for row in range(1, 4):
                pdf.line(margin, margin + row * height + 2, 200, margin + row * height + 2)
            pdf.set_dash_pattern()
        col, row = index % 2, (index % 8) // 2
        x, y = margin + col * width, margin + row * (height + 2) + 4

        pdf.set_xy(x + 3, y)
        pdf.set_font("Helvetica", "B", 11)
        pdf.set_text_color(*INK)
        pdf.cell(width - 8, 6, _safe(school_name)[:48])
        pdf.set_xy(x + 3, y + 6)
        pdf.set_font("Helvetica", "", 9)
        pdf.set_text_color(*MUTED)
        pdf.cell(width - 8, 5, "Parent login for Exam Assistant")

        pdf.set_text_color(0, 0, 0)
        lines = [
            ("Student", slip.student_name),
            ("Class", slip.class_label),
            ("Roll no.", slip.roll_number),
            ("Website", settings.app_url),
            ("Username", slip.username),
            ("Password", slip.password),
        ]
        for i, (key, value) in enumerate(lines):
            pdf.set_xy(x + 3, y + 14 + i * 6.5)
            pdf.set_font("Helvetica", "", 9)
            pdf.cell(20, 6, key)
            bold = key in ("Username", "Password")
            pdf.set_font(
                "Courier" if bold else "Helvetica", "B" if bold else "", 11 if bold else 10
            )
            pdf.cell(width - 28, 6, _safe(value)[:40])

        pdf.set_xy(x + 3, y + 54)
        pdf.set_font("Helvetica", "", 7.5)
        pdf.set_text_color(*MUTED)
        pdf.multi_cell(
            width - 8,
            3.6,
            "You will choose your own password at first login. Keep this slip private.",
        )
    return bytes(pdf.output())
