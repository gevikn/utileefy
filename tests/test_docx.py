"""PDF -> Word: the layout the converter recognises, end to end.

The PDF is drawn with reportlab at the indents the converter is tuned for
(body at 36pt, quotes at 57, bullets at 66), so each test pins one rule of
the reading: a heading by size, bold by font name, a bullet kept with its
marker, a rule, a table, code kept line by line.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from utileefy.pdf.docx import PDFToDocxConverter

H = 792  # page height: reportlab measures from the bottom, the converter from the top


def _text(c, x, top, text, font="Helvetica", size=12):
    c.setFont(font, size)
    c.drawString(x, H - top - size, text)


@pytest.fixture(scope="module")
def items(tmp_path_factory) -> list:
    tmp = tmp_path_factory.mktemp("docx")
    src = tmp / "layout.pdf"
    c = canvas.Canvas(str(src), pagesize=(612, H))
    _text(c, 36, 40, "Launch Plan", "Helvetica-Bold", 18)
    _text(c, 36, 80, "Where we start", "Helvetica-Bold", 13.5)
    _text(c, 36, 110, "Phase one", "Helvetica-Bold", 12)
    _text(c, 36, 135, "A plain paragraph of body text that says what happens first.")
    _text(c, 66, 165, "Owner: the platform team")
    _text(c, 57, 195, "A quoted line, set in from the body.")
    c.rect(36, H - 225, 540, 1, stroke=0, fill=1)  # a full-width rule
    for row, top in enumerate((245, 275)):
        for x, cell in zip((36, 220, 400), (("Activity", "Channel", "Cadence"), ("Posts", "Blog", "Weekly"))[row]):
            _text(c, x, top, cell, "Helvetica", 10.5)
    _text(c, 36, 320, "pip install utileefy", "Courier", 9)
    _text(c, 36, 333, "utileefy ops", "Courier", 9)
    # A heading with a status badge: a check mark set 3pt high, then a word.
    x = 36
    for text, font, top in (("1. Ship it ", "Helvetica-Bold", 360), ("4", "ZapfDingbats", 357),
                            (" DONE", "Helvetica-Bold", 360)):
        _text(c, x, top, text, font, 13)
        x += stringWidth(text, font, 13)
    c.save()

    out = PDFToDocxConverter().convert(src, tmp / "layout.docx")
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(str(out))
    found = []
    for el in doc.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(el, doc)
            if p.text or p.style.name == "HR":
                found.append((p.style.name, p.text, [r.text for r in p.runs if r.bold]))
        elif tag == "tbl":
            found.append(("TABLE", [[cell.text for cell in r.cells] for r in Table(el, doc).rows], []))
    return found


def _style_of(items, text):
    return next(style for style, t, _ in items if isinstance(t, str) and text in t)


def test_headings_come_from_size_and_bold(items):
    assert _style_of(items, "Launch Plan") == "Heading 1"
    assert _style_of(items, "Where we start") == "Heading 2"
    # 12pt, at the body margin, in a font whose name says bold.
    assert _style_of(items, "Phase one") == "Heading 3"
    assert _style_of(items, "A plain paragraph") == "Normal"


def test_the_bullet_indent_makes_a_list_item_with_its_label_bold(items):
    [(style, text, bold)] = [i for i in items if "Owner" in str(i[1])]
    assert style == "List Bullet"
    assert text == "Owner: the platform team"
    assert bold == ["Owner:"]


def test_quote_indent(items):
    assert _style_of(items, "A quoted line") == "Quote"


def test_a_full_width_rule_becomes_a_rule(items):
    styles = [s for s, _, _ in items]
    assert styles.index("HR") == styles.index("Quote") + 1


def test_cells_side_by_side_become_a_table(items):
    table = next(t for s, t, _ in items if s == "TABLE")
    assert table == [["Activity", "Channel", "Cadence"], ["Posts", "Blog", "Weekly"]]
    assert sum(1 for s, _, _ in items if s == "TABLE") == 1


def test_code_stays_one_line_per_line(items):
    texts = [t for _, t, _ in items if isinstance(t, str)]
    assert "pip install utileefy" in texts and "utileefy ops" in texts


def test_a_raised_symbol_stays_on_its_heading(items):
    # Set 3pt above the baseline: it must not split the heading into a table.
    [heading] = [t for s, t, _ in items if isinstance(t, str) and "Ship it" in t]
    assert heading.endswith("DONE")
    assert not any(s == "TABLE" and "DONE" in str(t) for s, t, _ in items)
