"""Decide what kind of file something is: image, pdf, markdown, media or transcript.

Content wins over the extension where the bytes say something definite (image and
media magic numbers, the %PDF header, a transcriber JSON's metadata); markdown has
no magic, so it is by extension.
"""

from __future__ import annotations

import json
from pathlib import Path

from utileefy.image.detect import _sniff_format
from utileefy.image.formats import ALL_INPUT_EXTS

IMAGE = "image"
PDF = "pdf"
MARKDOWN = "markdown"
MEDIA = "media"
TRANSCRIPT = "transcript"
KINDS = (IMAGE, PDF, MARKDOWN, MEDIA, TRANSCRIPT)

MARKDOWN_EXTS = {".md", ".markdown"}
MEDIA_EXTS = {
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".amr",
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".3gp",
}
TRANSCRIPT_EXTS = {".json"}

# ISO-BMFF brands that are still images (HEIC/AVIF), not audio/video.
_IMAGE_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heim", b"heis", b"avif", b"avis"}


def _sniff_media(head: bytes) -> bool:
    if head[:3] == b"ID3" or head[:4] in (b"OggS", b"fLaC", b"\x1a\x45\xdf\xa3", b"#!AM"):
        return True
    if head[:4] == b"RIFF" and head[8:12] in (b"WAVE", b"AVI "):
        return True
    if head[4:8] == b"ftyp" and head[8:12] not in _IMAGE_BRANDS:
        return True
    if head[:4] == b"\x30\x26\xb2\x75":  # ASF (wma/wmv)
        return True
    # MPEG audio / ADTS frame sync (JPEG's FF D8 is handled by the image sniff first)
    return len(head) > 1 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0


def is_transcript(path: Path) -> bool:
    """A JSON document written by the transcriber (``metadata.tool == "transcriber"``)."""
    if path.suffix.lower() not in TRANSCRIPT_EXTS or path.stat().st_size > 256 * 1024 * 1024:
        return False
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return False
    return (isinstance(doc, dict) and isinstance(doc.get("segments"), list)
            and (doc.get("metadata") or {}).get("tool") == "transcriber")


def kind_of(path: Path) -> str | None:
    """The kind of *path*, or None when utileefy has nothing to offer for it."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(1024)
    except OSError:
        return None
    ext = path.suffix.lower()

    if head.lstrip()[:5] == b"%PDF-":
        return PDF
    if ext in TRANSCRIPT_EXTS:
        return TRANSCRIPT if is_transcript(path) else None
    if ext in MARKDOWN_EXTS:
        return MARKDOWN
    if _sniff_format(path) is not None:
        return IMAGE
    if _sniff_media(head):
        return MEDIA
    if ext in ALL_INPUT_EXTS:
        return IMAGE
    if ext in MEDIA_EXTS:
        return MEDIA
    if ext == ".pdf":
        return PDF
    return None


def expand(paths: list[Path], recursive: bool = False) -> list[Path]:
    """Files named directly, plus the files inside any folders named, in order.

    Hidden files (dot-prefixed) inside folders are ignored.
    """
    out: list[Path] = []
    for path in paths:
        if path.is_dir():
            walker = path.rglob("*") if recursive else path.iterdir()
            out.extend(
                p for p in sorted(walker)
                if p.is_file() and not any(part.startswith(".") for part in p.relative_to(path).parts)
            )
        else:
            out.append(path)
    return out
