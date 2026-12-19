from __future__ import annotations

import shutil
from pathlib import Path

import pikepdf
import pytest
from reportlab.pdfgen import canvas
from PIL import Image

from conftest import make_pdf, make_png
from utileefy.inspect import inspect, paper_name


def test_paper_names_ignore_orientation():
    assert paper_name(612, 792) == "Letter"
    assert paper_name(2592, 1728) == "ARCH D"
    assert paper_name(595.3, 841.9) == "A4"
    assert paper_name(300, 400) is None


def test_pdf_summary_and_details(tmp_path):
    src = tmp_path / "letter.pdf"
    c = canvas.Canvas(str(src), pagesize=(612, 792))
    for _ in range(2):
        c.drawString(72, 720, "hello")
        c.showPage()
    c.save()
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.docinfo["/Title"] = "Quarterly"
        pdf.docinfo["/Author"] = "Someone"
        pdf.docinfo["/CreationDate"] = "D:20240102030405"
        pdf.save(src)

    info = inspect(src)
    assert info["kind"] == "pdf"
    assert info["summary"] == "2 pages · Letter"
    d = info["details"]
    assert d["Page size"].startswith("Letter portrait (8.5 × 11 in)")
    assert d["Text layer"].startswith("yes")
    assert d["Title"] == "Quarterly" and d["Created"] == "2024-01-02 03:04"


def test_pdf_mixed_sizes_and_scanned_hint(tmp_path):
    src = tmp_path / "scan.pdf"
    png = make_png(tmp_path / "p.png")
    c = canvas.Canvas(str(src), pagesize=(612, 792))
    c.drawImage(str(png), 0, 792 - 200, width=300, height=200)
    c.showPage()
    c.setPageSize((842, 595))
    c.showPage()
    c.save()

    info = inspect(src)
    assert info["summary"] == "2 pages · 2 page sizes · scanned"
    assert "A4 landscape" in info["details"]["Page sizes"]
    assert "ocr" in info["details"]["Text layer"]


def test_image_with_exif(tmp_path):
    src = tmp_path / "photo.jpg"
    im = Image.new("RGB", (640, 480), (20, 120, 200))
    exif = Image.Exif()
    exif[271] = "Canon"
    exif[272] = "Canon EOS R5"
    exif[274] = 6
    im.save(src, exif=exif, dpi=(300, 300))

    info = inspect(src)
    assert info["summary"] == "640 × 480 · JPEG · Canon EOS R5"
    d = info["details"]
    assert d["Dimensions"].startswith("640 × 480 px")
    assert d["Orientation"] == "rotated 90° CW"
    assert d["DPI"] == "300" and d["Transparency"] == "no"


def test_png_transparency_and_svg(tmp_path):
    assert inspect(make_png(tmp_path / "a.png"))["details"]["Transparency"] == "yes"
    svg = tmp_path / "logo.svg"
    svg.write_text('<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" width="64" height="32" viewBox="0 0 64 32"/>')
    info = inspect(svg)
    assert info["summary"] == "SVG · 64 × 32" and info["details"]["viewBox"] == "0 0 64 32"


def test_heic(tmp_path):
    pytest.importorskip("pi_heif")
    # Upper-case extension, as an iPhone names it.
    src = tmp_path / "IMG_1.HEIC"
    shutil.copy(Path(__file__).parent / "fixtures" / "green.heic", src)
    assert inspect(src)["summary"].startswith("40 × 30 · HEIF")


def test_markdown(tmp_path, md):
    info = inspect(md)
    assert info["kind"] == "markdown"
    assert info["details"]["Title"] == "Notes"
    assert info["details"]["Headings"] == 2 and info["details"]["Tables"] == 1


def test_damaged_and_unsupported_files_still_answer(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4 truncated")
    info = inspect(bad)
    assert info["kind"] == "pdf" and info.get("error") and "Problem" in info["details"]
    other = tmp_path / "x.dft"
    other.write_bytes(b"\x00" * 10)
    assert inspect(other)["kind"] is None
