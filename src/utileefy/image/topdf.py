"""Images to PDF: one PDF per image, or all images combined into one PDF.

Replaces pdf2image/image2pdf.py. Loading goes through the image engine, so
EXIF rotation, HEIC/HEIF, WebP and SVG input are handled the same way as
`image convert`.
"""

from __future__ import annotations

from pathlib import Path

from utileefy.image.detect import _detect_input_format
from utileefy.image.formats import _flatten_alpha, _load_image


def _load_rgb(path: Path):
    fmt = _detect_input_format(path)
    return _flatten_alpha(_load_image(path, is_svg=fmt == "svg"))


def images_to_pdf(image_paths: list[Path], output_path: Path, dpi: int = 100) -> Path:
    """Write every image as a page of a single PDF, in the order given."""
    if not image_paths:
        raise ValueError("No image files provided")
    pages = [_load_rgb(p) for p in image_paths]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pages[0].save(
        output_path,
        "PDF",
        resolution=float(dpi),
        save_all=True,
        append_images=pages[1:],
    )
    return output_path
