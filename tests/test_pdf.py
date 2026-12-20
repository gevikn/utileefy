from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from utileefy.image.engine import convert_image
from utileefy.image.formats import (
    ALL_INPUT_EXTS,
    ALL_OUTPUT_EXTS,
    PDF_EXT,
    _save_pdf,
)

def _cairo_works() -> bool:
    """cairosvg installed *and* the Cairo library it loads present (Windows often has neither)."""
    try:
        import cairosvg  # noqa: F401  (cairocffi loads the Cairo library on import)
    except (ImportError, OSError):
        return False
    return True


_HAS_CAIROSVG = _cairo_works()


def _starts_with_pdf_header(path: Path) -> bool:
    with open(path, "rb") as fh:
        return fh.read(5) == b"%PDF-"


def test_pdf_is_output_only() -> None:
    assert PDF_EXT == ".pdf"
    assert PDF_EXT in ALL_OUTPUT_EXTS
    assert PDF_EXT not in ALL_INPUT_EXTS


def test_save_pdf_writes_pdf_file(tmp_path: Path) -> None:
    image = Image.new("RGBA", (120, 80), (10, 120, 220, 255))
    out = tmp_path / "out.pdf"

    _save_pdf(image, out, dpi=300)

    assert out.exists()
    assert _starts_with_pdf_header(out)


def test_convert_image_raster_to_pdf_returns_one_file(tmp_path: Path) -> None:
    src = tmp_path / "in.png"
    Image.new("RGBA", (100, 100), (200, 50, 50, 255)).save(src)
    dst = tmp_path / "out.pdf"

    written = convert_image(src, dst, dpi=300)

    assert written == [dst]
    assert dst.exists()
    assert _starts_with_pdf_header(dst)


@pytest.mark.skipif(not _HAS_CAIROSVG, reason="cairosvg or the Cairo library not installed")
def test_convert_image_svg_to_pdf_returns_vector_and_raster(tmp_path: Path) -> None:
    src = tmp_path / "logo.svg"
    src.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        '<rect width="100" height="100" fill="green"/></svg>',
        encoding="utf-8",
    )
    dst = tmp_path / "logo.pdf"

    written = convert_image(src, dst, dpi=300)

    vector = tmp_path / "logo.pdf"
    raster = tmp_path / "logo-300dpi.pdf"
    assert written == [vector, raster]
    assert vector.exists() and _starts_with_pdf_header(vector)
    assert raster.exists() and _starts_with_pdf_header(raster)


def test_markdown_pdf_treats_windows_paths_as_local(tmp_path: Path) -> None:
    from utileefy.markdown.converter import _relative_to

    img = tmp_path / "frames" / "a.png"
    img.parent.mkdir()
    img.write_bytes(b"x")
    resolve = _relative_to(tmp_path)
    assert resolve(str(img).replace("/", "\\")) == str(img).replace("/", "\\")
    assert resolve("frames/a.png") == str(tmp_path / "frames/a.png")
    assert resolve("https://example.com/a.png") == "https://example.com/a.png"
