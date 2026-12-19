"""Render PDF pages to raster images with PDFium, via pypdfium2 (no poppler needed)."""

from __future__ import annotations

from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image

from utileefy.pdf.pages import parse_page_ranges

# High-DPI renders of large drawings exceed PIL's default bomb limit.
Image.MAX_IMAGE_PIXELS = 500_000_000

IMAGE_FORMATS = {"png": "PNG", "jpeg": "JPEG", "jpg": "JPEG", "tiff": "TIFF", "webp": "WEBP"}


def _render_page(page: "pdfium.PdfPage", dpi: int) -> Image.Image:
    # PDF space is 72 units to the inch. Annotations and form fields are drawn,
    # as a viewer would show them.
    bitmap = page.render(scale=dpi / 72, draw_annots=True, may_draw_forms=True)
    try:
        return bitmap.to_pil().convert("RGB")
    finally:
        bitmap.close()


def render_all(pdf_path: str | Path, dpi: int = 300) -> list[Image.Image]:
    """Every page as a PIL RGB image (drop-in for pdf2image.convert_from_path)."""
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        return [_render_page(doc[i], dpi) for i in range(len(doc))]
    finally:
        doc.close()


def pdf_to_images(
    pdf_path: Path,
    output_dir: Path,
    fmt: str = "png",
    dpi: int = 300,
    pages: str | None = None,
) -> list[Path]:
    """Write the selected pages as ``<stem>_page_NNNN.<fmt>`` files."""
    fmt = fmt.lower()
    if fmt not in IMAGE_FORMATS:
        raise ValueError(f"Unsupported image format '{fmt}'. Allowed: {', '.join(sorted(IMAGE_FORMATS))}")
    if dpi <= 0:
        raise ValueError("dpi must be a positive integer")
    ext = "jpeg" if fmt == "jpg" else fmt

    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        for number in parse_page_ranges(pages, len(doc)):
            image = _render_page(doc[number - 1], dpi)
            out = output_dir / f"{pdf_path.stem}_page_{number:04d}.{ext}"
            image.save(out, IMAGE_FORMATS[fmt], dpi=(dpi, dpi))
            written.append(out)
    finally:
        doc.close()
    return written
