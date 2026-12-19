"""Format-specific image loading, saving, validation, resizing."""

from __future__ import annotations

import base64
import io
from pathlib import Path

from PIL import Image, ImageOps

try:  # HEIC/HEIF (iPhone photos) input support. pi-heif is pillow-heif without
    # the x265 encoder, which makes pillow-heif's wheels GPLv2; we only decode.
    from pi_heif import register_heif_opener

    register_heif_opener()
    HEIF_AVAILABLE = True
except ImportError:  # pragma: no cover
    HEIF_AVAILABLE = False

# ---------------------------------------------------------------------------
# Format constants
# ---------------------------------------------------------------------------

RASTER_OUTPUT_EXTS = {".bmp", ".png", ".jpg", ".jpeg", ".gif", ".tiff", ".tif", ".ico", ".webp"}
# HEIC/HEIF can be read (pi-heif) but not written.
RASTER_INPUT_EXTS = RASTER_OUTPUT_EXTS | {".heic", ".heif"}
SVG_EXT = ".svg"
PDF_EXT = ".pdf"
ALL_INPUT_EXTS = RASTER_INPUT_EXTS | {SVG_EXT}
ALL_OUTPUT_EXTS = RASTER_OUTPUT_EXTS | {SVG_EXT, PDF_EXT}

COMMON_PNG_SIZES = [
    16, 24, 32, 48, 64, 72, 96, 128, 144, 152, 167, 180, 192, 256, 384, 512,
]
ICO_SIZES = [16, 24, 32, 48, 64, 128, 256]
FAVICON_ICO_SIZES = [16, 32, 48]
BUNDLE_SVG_SIZE = 512

_EXT_TO_PIL_FORMAT: dict[str, str] = {
    ".bmp": "BMP",
    ".png": "PNG",
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".gif": "GIF",
    ".tiff": "TIFF",
    ".tif": "TIFF",
    ".ico": "ICO",
    ".webp": "WEBP",
}

# ---------------------------------------------------------------------------
# SVG helpers
# ---------------------------------------------------------------------------


def _svg_to_pil(
    svg_path: Path,
    size: tuple[int, int] | None = None,
    dpi: int = 96,
) -> Image.Image:
    """Render an SVG file to a PIL RGBA image using cairosvg."""
    try:
        import cairosvg  # type: ignore[import-untyped]
    except ImportError:
        raise SystemExit(
            "SVG input requires cairosvg.\n"
            "Install it with:  pip install cairosvg\n"
            "(On some systems you also need the Cairo library — "
            "see https://cairosvg.org/documentation/)"
        )
    kwargs: dict[str, object] = {"url": str(svg_path), "dpi": dpi}
    if size:
        kwargs["output_width"] = size[0]
        kwargs["output_height"] = size[1]
    png_bytes: bytes = cairosvg.svg2png(**kwargs)
    return Image.open(io.BytesIO(png_bytes)).convert("RGBA")


def _svg_to_pdf_vector(
    svg_path: Path,
    output_path: Path,
    size: tuple[int, int] | None = None,
    dpi: int = 96,
) -> None:
    """Render an SVG file to a true vector PDF using cairosvg."""
    try:
        import cairosvg  # type: ignore[import-untyped]
    except ImportError:
        raise SystemExit(
            "SVG-to-PDF (vector) requires cairosvg.\n"
            "Install it with:  pip install cairosvg\n"
            "(On some systems you also need the Cairo library — "
            "see https://cairosvg.org/documentation/)"
        )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, object] = {
        "url": str(svg_path),
        "write_to": str(output_path),
        "dpi": dpi,
    }
    if size:
        kwargs["output_width"] = size[0]
        kwargs["output_height"] = size[1]
    cairosvg.svg2pdf(**kwargs)


def _pil_to_svg(image: Image.Image, output_path: Path) -> None:
    """Embed a raster PIL image as a base64-encoded PNG inside an SVG wrapper."""
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    w, h = image.size
    svg_content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'width="{w}" height="{h}" viewBox="0 0 {w} {h}">\n'
        f'  <image xlink:href="data:image/png;base64,{b64}" '
        f'x="0" y="0" width="{w}" height="{h}"/>\n'
        "</svg>\n"
    )
    output_path.write_text(svg_content, encoding="utf-8")


# ---------------------------------------------------------------------------
# Image loading
# ---------------------------------------------------------------------------


def _validate_input_file(path: Path) -> None:
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"Input file not found: {path}")
    if path.suffix.lower() not in ALL_INPUT_EXTS:
        allowed = ", ".join(sorted(ALL_INPUT_EXTS))
        raise ValueError(f"Unsupported input format '{path.suffix}'. Allowed: {allowed}")


def _validate_output_file(path: Path) -> None:
    if path.suffix.lower() not in ALL_OUTPUT_EXTS:
        allowed = ", ".join(sorted(ALL_OUTPUT_EXTS))
        raise ValueError(f"Unsupported output format '{path.suffix}'. Allowed: {allowed}")


def _load_image(path: Path, size: tuple[int, int] | None = None, is_svg: bool | None = None) -> Image.Image:
    """Load any supported image format and return an RGBA PIL image."""
    if is_svg is None:
        is_svg = path.suffix.lower() == SVG_EXT
    if is_svg:
        return _svg_to_pil(path, size=size)
    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image)
        if image.mode not in {"RGB", "RGBA"}:
            image = image.convert("RGBA")
        elif image.mode == "RGB":
            image = image.convert("RGBA")
        return image.copy()


# ---------------------------------------------------------------------------
# Image manipulation
# ---------------------------------------------------------------------------


def _parse_size(size_str: str) -> tuple[int, int]:
    """Parse a size string like '256' or '128x64' into (width, height)."""
    if "x" in size_str.lower():
        parts = size_str.lower().split("x", 1)
        try:
            return (int(parts[0]), int(parts[1]))
        except ValueError:
            pass
    try:
        s = int(size_str)
        return (s, s)
    except ValueError:
        raise ValueError(
            f"Invalid size '{size_str}'. Use an integer (e.g. '256') "
            "or WxH (e.g. '128x64')."
        )


def _resize_image(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    """Resize image to fit within `size`, preserving aspect ratio."""
    fitted = ImageOps.contain(image, size, method=Image.Resampling.LANCZOS)
    return fitted


def _square_icon(base_image: Image.Image, size: int) -> Image.Image:
    """Resize image to fit within a square canvas of `size`, centred."""
    fitted = ImageOps.contain(base_image, (size, size), method=Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    x = (size - fitted.width) // 2
    y = (size - fitted.height) // 2
    canvas.paste(fitted, (x, y), fitted)
    return canvas


# ---------------------------------------------------------------------------
# Image saving
# ---------------------------------------------------------------------------


def _flatten_alpha(image: Image.Image, bg: tuple[int, int, int] = (255, 255, 255)) -> Image.Image:
    """Composite RGBA image onto a solid background for formats that don't support alpha."""
    if image.mode != "RGBA":
        return image.convert("RGB")
    background = Image.new("RGB", image.size, bg)
    background.paste(image, mask=image.split()[3])
    return background


def _save_image(image: Image.Image, output_path: Path) -> None:
    """Save a PIL image to `output_path`, handling format-specific requirements."""
    ext = output_path.suffix.lower()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if ext == ".svg":
        _pil_to_svg(image, output_path)
        return

    pil_fmt = _EXT_TO_PIL_FORMAT[ext]

    if ext in (".jpg", ".jpeg", ".bmp"):
        image = _flatten_alpha(image)
    elif ext == ".gif":
        # GIF requires palette mode; use RGBA→P with transparency
        if image.mode == "RGBA":
            image = image.quantize(colors=255, method=Image.Quantize.FASTOCTREE)
        elif image.mode != "P":
            image = image.convert("P", palette=Image.Palette.ADAPTIVE)
    elif image.mode not in {"RGB", "RGBA", "L"}:
        image = image.convert("RGBA")

    if ext == ".ico":
        # Include all standard ICO sizes that fit within the image dimensions
        max_dim = max(image.size)
        ico_sizes = [(s, s) for s in ICO_SIZES if s <= max_dim]
        if not ico_sizes:
            ico_sizes = [(min(image.size), min(image.size))]
        # ICO encoder needs the image to be at least as large as the largest size
        if max_dim < max(ICO_SIZES):
            image = _square_icon(image, max(s for s, _ in ico_sizes))
        image.save(output_path, format=pil_fmt, sizes=ico_sizes)
    else:
        image.save(output_path, format=pil_fmt)


def _save_pdf(image: Image.Image, output_path: Path, dpi: int = 96) -> None:
    """Save a raster PIL image as a single-page PDF tagged at `dpi`.

    PDF has no alpha channel, so RGBA is flattened onto white first.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    rgb = _flatten_alpha(image)
    rgb.save(output_path, format="PDF", resolution=float(dpi))
