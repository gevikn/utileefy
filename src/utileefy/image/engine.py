"""High-level engine commands: convert_image, build_icon_bundle,
bulk_convert_dir."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image

from utileefy.image.formats import (
    ALL_OUTPUT_EXTS,
    BUNDLE_SVG_SIZE,
    COMMON_PNG_SIZES,
    FAVICON_ICO_SIZES,
    ICO_SIZES,
    PDF_EXT,
    _load_image,
    _pil_to_svg,
    _resize_image,
    _save_image,
    _save_pdf,
    _square_icon,
    _svg_to_pdf_vector,
    _svg_to_pil,
    _validate_output_file,
)
from utileefy.image.detect import _detect_input_format, _is_supported_input
from utileefy.image.transparent import _auto_remove_background


def _write_png_variants(base_image: Image.Image, out_dir: Path, subdir: str = "") -> None:
    target_dir = out_dir / subdir if subdir else out_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    named_png_sizes = {f"icon-{size}x{size}.png": size for size in COMMON_PNG_SIZES}
    named_png_sizes.update(
        {
            "favicon-16x16.png": 16,
            "favicon-32x32.png": 32,
            "apple-touch-icon.png": 180,
            "android-chrome-192x192.png": 192,
            "android-chrome-512x512.png": 512,
        }
    )
    for file_name, size in named_png_sizes.items():
        icon = _square_icon(base_image, size)
        icon.save(target_dir / file_name, format="PNG")


def _write_ico_variants(base_image: Image.Image, out_dir: Path, subdir: str = "") -> None:
    target_dir = out_dir / subdir if subdir else out_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    icon_ico = _square_icon(base_image, max(ICO_SIZES))
    icon_ico.save(
        target_dir / "icon.ico",
        format="ICO",
        sizes=[(size, size) for size in ICO_SIZES],
    )
    favicon_ico = _square_icon(base_image, max(FAVICON_ICO_SIZES))
    favicon_ico.save(
        target_dir / "favicon.ico",
        format="ICO",
        sizes=[(size, size) for size in FAVICON_ICO_SIZES],
    )


def _write_svg_variant(
    base_image: Image.Image,
    out_dir: Path,
    subdir: str = "",
    source_svg: Path | None = None,
) -> None:
    """Write `icon.svg` into the target directory.

    When *source_svg* is given, that vector file is copied through verbatim so
    the bundle keeps true scalable art. Otherwise a square raster render is
    embedded inside an SVG wrapper.
    """
    target_dir = out_dir / subdir if subdir else out_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    destination = target_dir / "icon.svg"

    if source_svg is not None:
        shutil.copyfile(source_svg, destination)
    else:
        _pil_to_svg(_square_icon(base_image, BUNDLE_SVG_SIZE), destination)


def _create_zip(source_dir: Path, zip_path: Path) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(zip_path, "w", compression=ZIP_DEFLATED) as archive:
        for file_path in sorted(source_dir.rglob("*")):
            if file_path.is_file():
                archive.write(file_path, arcname=file_path.relative_to(source_dir))


def bulk_convert_dir(
    input_dir: Path,
    output_dir: Path,
    output_ext: str,
    transparent_auto: bool = False,
    dpi: int = 96,
) -> tuple[list[Path], list[tuple[Path, str]]]:
    """Convert all supported images in *input_dir* to *output_ext* format.

    Returns (converted, skipped) where *skipped* is a list of (path, reason).
    """
    if not input_dir.is_dir():
        raise FileNotFoundError(f"Input directory not found: {input_dir}")

    output_ext = output_ext.lower()
    if not output_ext.startswith("."):
        output_ext = f".{output_ext}"
    if output_ext not in ALL_OUTPUT_EXTS:
        allowed = ", ".join(sorted(e.lstrip(".") for e in ALL_OUTPUT_EXTS))
        raise ValueError(f"Unsupported output format '{output_ext}'. Allowed: {allowed}")

    output_dir.mkdir(parents=True, exist_ok=True)

    converted: list[Path] = []
    skipped: list[tuple[Path, str]] = []

    for src in sorted(input_dir.iterdir()):
        if not src.is_file():
            continue
        if not _is_supported_input(src):
            skipped.append((src, "unsupported format"))
            continue
        if src.suffix.lower() == output_ext and src.parent.resolve() == output_dir.resolve():
            skipped.append((src, "already target format in same directory"))
            continue

        dst = output_dir / (src.stem + output_ext)
        written = convert_image(src, dst, transparent_auto=transparent_auto, dpi=dpi)
        converted.extend(written)

    return converted, skipped


def _convert_to_pdf(
    input_path: Path,
    output_path: Path,
    size: tuple[int, int] | None,
    transparent_auto: bool,
    dpi: int,
    is_svg: bool,
) -> list[Path]:
    """Write PDF output. SVG input yields a vector PDF plus a rasterized-at-dpi
    PDF; raster input yields a single PDF tagged at dpi."""
    written: list[Path] = []

    if is_svg:
        _svg_to_pdf_vector(input_path, output_path, size=size, dpi=dpi)
        written.append(output_path)

        raster_path = output_path.with_name(
            f"{output_path.stem}-{dpi}dpi{output_path.suffix}"
        )
        image = _svg_to_pil(input_path, size=size, dpi=dpi)
        if transparent_auto:
            image = _auto_remove_background(image)
        _save_pdf(image, raster_path, dpi=dpi)
        written.append(raster_path)
    else:
        image = _load_image(input_path, is_svg=False)
        if transparent_auto:
            image = _auto_remove_background(image)
        if size:
            image = _resize_image(image, size)
        _save_pdf(image, output_path, dpi=dpi)
        written.append(output_path)

    return written


def convert_image(
    input_path: Path,
    output_path: Path,
    size: tuple[int, int] | None = None,
    transparent_auto: bool = False,
    dpi: int = 96,
) -> list[Path]:
    """Convert a single image file to another format.

    Returns the list of files written (SVG-to-PDF writes two)."""
    fmt = _detect_input_format(input_path)
    _validate_output_file(output_path)
    is_svg = fmt == "svg"

    if output_path.suffix.lower() == PDF_EXT:
        return _convert_to_pdf(
            input_path,
            output_path,
            size=size,
            transparent_auto=transparent_auto,
            dpi=dpi,
            is_svg=is_svg,
        )

    image = _load_image(input_path, size=size if is_svg else None, is_svg=is_svg)

    if transparent_auto:
        image = _auto_remove_background(image)

    if size and not is_svg:
        image = _resize_image(image, size)

    _save_image(image, output_path)
    return [output_path]


def build_icon_bundle(
    input_path: Path,
    transparent_auto: bool = False,
    output_dir: Path = Path("dist"),
) -> Path:
    """Generate a ZIP bundle containing icon sets in common PNG, ICO and SVG forms.

    The zip is written to ``output_dir/<input stem>.zip``."""
    fmt = _detect_input_format(input_path)
    is_svg = fmt == "svg"
    output_zip_path = Path(output_dir) / f"{input_path.stem}.zip"
    base_image = _load_image(input_path, is_svg=is_svg)
    source_svg = input_path if is_svg else None

    temp_dir = Path(tempfile.mkdtemp(prefix="utileefy_"))
    try:
        if transparent_auto:
            _write_png_variants(base_image, temp_dir, subdir="normal")
            _write_ico_variants(base_image, temp_dir, subdir="normal")
            _write_svg_variant(base_image, temp_dir, subdir="normal", source_svg=source_svg)
            transparent_image = _auto_remove_background(base_image)
            _write_png_variants(transparent_image, temp_dir, subdir="transparent")
            _write_ico_variants(transparent_image, temp_dir, subdir="transparent")
            # Background removal is a pixel operation, so the transparent set is
            # always a raster wrapper — never a vector passthrough.
            _write_svg_variant(transparent_image, temp_dir, subdir="transparent", source_svg=None)
        else:
            _write_png_variants(base_image, temp_dir)
            _write_ico_variants(base_image, temp_dir)
            _write_svg_variant(base_image, temp_dir, source_svg=source_svg)
        _create_zip(temp_dir, output_zip_path)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    return output_zip_path
