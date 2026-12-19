"""Content-based input format detection (magic bytes + SVG text-peek)."""

from __future__ import annotations

import warnings
from pathlib import Path

from utileefy.image.formats import ALL_INPUT_EXTS


class FormatMismatchWarning(UserWarning):
    """A file's byte content does not match its filename extension."""


_EXT_TO_TOKEN: dict[str, str] = {
    ".png": "png",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".gif": "gif",
    ".bmp": "bmp",
    ".tiff": "tiff",
    ".tif": "tiff",
    ".ico": "ico",
    ".svg": "svg",
    ".webp": "webp",
    ".heic": "heif",
    ".heif": "heif",
}

_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heim", b"heis"}


def _sniff_format(path: Path) -> str | None:
    """Return a canonical format token by inspecting the file's leading bytes,
    or None if the content is not a recognized supported image."""
    with open(path, "rb") as fh:
        head = fh.read(4096)

    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head.startswith(b"BM"):
        return "bmp"
    if head.startswith(b"II*\x00") or head.startswith(b"MM\x00*"):
        return "tiff"
    if head.startswith(b"\x00\x00\x01\x00"):
        return "ico"

    # SVG is text; allow a BOM / whitespace / <?xml?> prolog before <svg.
    text = head.decode("utf-8", errors="ignore")
    if "<svg" in text.lower():
        return "svg"

    return None


def _detect_input_format(path: Path) -> str:
    """Resolve the effective input format for *path*, preferring content over
    extension. Warns FormatMismatchWarning when they disagree."""
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"Input file not found: {path}")

    sniff = _sniff_format(path)
    ext = path.suffix.lower()

    if sniff is not None:
        if _EXT_TO_TOKEN.get(ext) != sniff:
            shown_ext = ext if ext else "(no extension)"
            warnings.warn(
                FormatMismatchWarning(
                    f"'{path.name}' contains {sniff.upper()} data but has a "
                    f"'{shown_ext}' extension; using detected format {sniff.upper()}."
                )
            )
        return sniff

    if ext in ALL_INPUT_EXTS:
        return _EXT_TO_TOKEN[ext]

    raise ValueError(
        f"Unsupported input format: {path} "
        "(not a recognized image by content or extension)."
    )


def _is_supported_input(path: Path) -> bool:
    """True if *path* is a supported image by content or by extension."""
    return _sniff_format(path) is not None or path.suffix.lower() in ALL_INPUT_EXTS
