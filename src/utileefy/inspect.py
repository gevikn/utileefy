"""High-level facts about a file, shown when it is dropped and by ``<kind> info``.

``inspect(path)`` returns ``{"kind", "summary", "details"}``: *summary* is one
short line for a file chip, *details* an ordered dict of label -> value. It reads
headers and metadata only, never decoding a whole image or rendering a page.
"""

from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path

from utileefy.kinds import IMAGE, MARKDOWN, MEDIA, PDF, TRANSCRIPT, kind_of

# (name, short side, long side) in PDF points, orientation-insensitive.
PAPER_SIZES = [
    ("Letter", 612, 792), ("Legal", 612, 1008), ("Tabloid", 792, 1224),
    ("A5", 420, 595), ("A4", 595, 842), ("A3", 842, 1191), ("A2", 1191, 1684),
    ("A1", 1684, 2384), ("A0", 2384, 3370),
    ("ANSI C", 1224, 1584), ("ANSI D", 1584, 2448), ("ANSI E", 2448, 3168),
    ("ARCH A", 648, 864), ("ARCH B", 864, 1296), ("ARCH C", 1296, 1728),
    ("ARCH D", 1728, 2592), ("ARCH E", 2592, 3456),
]


def paper_name(width_pt: float, height_pt: float, tolerance: float = 4) -> str | None:
    short, long = sorted((width_pt, height_pt))
    for name, s, l in PAPER_SIZES:
        if abs(short - s) <= tolerance and abs(long - l) <= tolerance:
            return name
    return None


def _inches(width_pt: float, height_pt: float) -> str:
    fmt = lambda v: f"{v:.2f}".rstrip("0").rstrip(".")
    return f"{fmt(width_pt / 72)} × {fmt(height_pt / 72)} in"


def _page_size_label(width_pt: float, height_pt: float) -> str:
    name = paper_name(width_pt, height_pt)
    orient = "landscape" if width_pt > height_pt else "portrait"
    size = _inches(width_pt, height_pt)
    return f"{name} {orient} ({size})" if name else f"{size}, {orient}"


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def _file_size(path: Path) -> str:
    size = path.stat().st_size
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


# ── pdf ───────────────────────────────────────────────────────────────────────

def _pdf_date(raw: str) -> str:
    """'D:20061115094304-05'00'' -> '2006-11-15 09:43'."""
    m = re.match(r"D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?", raw or "")
    if not m:
        return raw or ""
    y, mo, d, h, mi = (g or "" for g in m.groups())
    out = "-".join(p for p in (y, mo, d) if p)
    return f"{out} {h}:{mi}" if h and mi else out


def inspect_pdf(path: Path) -> dict:
    import pikepdf
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    # Structure (encryption, optional-content layers) from qpdf via pikepdf;
    # what a reader sees (sizes as displayed, text, images) from PDFium.
    try:
        with pikepdf.open(str(path)) as pk:
            encrypted = pk.is_encrypted
            try:
                layers = len(pk.Root.OCProperties.OCGs)
            except (AttributeError, KeyError, TypeError):
                layers = 0
    except pikepdf.PasswordError:
        return {"kind": PDF, "summary": "encrypted · needs a password",
                "details": {"Encrypted": "yes, needs a password to open", "File size": _file_size(path)}}

    doc = pdfium.PdfDocument(str(path))
    try:
        pages = len(doc)
        sizes: dict[tuple[float, float], int] = {}
        for i in range(pages):
            w, h = doc[i].get_size()
            key = (round(w), round(h))
            sizes[key] = sizes.get(key, 0) + 1

        has_text = has_images = False
        for i in range(min(pages, 5)):
            page = doc[i]
            textpage = page.get_textpage()
            try:
                has_text = has_text or bool(textpage.get_text_range().strip())
            finally:
                textpage.close()
            has_images = has_images or any(True for _ in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,)))
        info = doc.get_metadata_dict(skip_empty=True)
    finally:
        doc.close()
    # The keys the rest of this function reads.
    meta = {"title": info.get("Title"), "author": info.get("Author"), "subject": info.get("Subject"),
            "creator": info.get("Creator"), "producer": info.get("Producer"),
            "creationDate": info.get("CreationDate"), "modDate": info.get("ModDate")}

    common = max(sizes, key=sizes.get) if sizes else None
    if not common:
        size_summary = "no pages"
    elif len(sizes) == 1:
        name = paper_name(*common)
        size_summary = name or _inches(*common)
    else:
        size_summary = f"{len(sizes)} page sizes"

    if has_text:
        text = "yes (searchable)"
    elif has_images:
        text = "none, looks scanned (try ocr)"
    else:
        text = "none"

    details: dict = {"Pages": pages}
    if len(sizes) <= 1 and common:
        details["Page size"] = _page_size_label(*common)
    else:
        details["Page sizes"] = "; ".join(
            f"{_page_size_label(*s)} × {n}" for s, n in sorted(sizes.items(), key=lambda kv: -kv[1])
        )
    details["Text layer"] = text
    details["Layers (OCG)"] = layers or "none"
    for label, key in (("Title", "title"), ("Author", "author"), ("Subject", "subject"),
                       ("Created with", "creator"), ("Producer", "producer")):
        if meta.get(key):
            details[label] = meta[key]
    if meta.get("creationDate"):
        details["Created"] = _pdf_date(meta["creationDate"])
    if meta.get("modDate"):
        details["Modified"] = _pdf_date(meta["modDate"])
    if encrypted:
        details["Encrypted"] = "yes"
    details["File size"] = _file_size(path)

    summary = f"{_plural(pages, 'page')} · {size_summary}"
    if not has_text and has_images:
        summary += " · scanned"
    return {"kind": PDF, "summary": summary, "details": details}


# ── image ─────────────────────────────────────────────────────────────────────

_EXIF_IFD = 0x8769
_GPS_IFD = 0x8825
_ORIENTATION = {1: "normal", 3: "rotated 180°", 6: "rotated 90° CW", 8: "rotated 90° CCW",
                2: "mirrored", 4: "mirrored, 180°", 5: "mirrored, 90° CCW", 7: "mirrored, 90° CW"}


def _svg_details(path: Path) -> dict:
    head = path.read_bytes()[:8192].decode("utf-8", errors="ignore")
    tag = re.search(r"<svg\b[^>]*>", head, re.IGNORECASE | re.DOTALL)
    attrs = dict(re.findall(r'([\w:-]+)\s*=\s*["\']([^"\']*)["\']', tag.group(0))) if tag else {}
    details: dict = {"Format": "SVG (vector)"}
    if attrs.get("width") and attrs.get("height"):
        details["Size"] = f"{attrs['width']} × {attrs['height']}"
    if attrs.get("viewBox"):
        details["viewBox"] = attrs["viewBox"]
    details["File size"] = _file_size(path)
    size = details.get("Size") or (f"viewBox {attrs['viewBox']}" if attrs.get("viewBox") else "")
    return {"kind": IMAGE, "summary": " · ".join(p for p in ("SVG", size) if p), "details": details}


def inspect_image(path: Path) -> dict:
    from PIL import Image

    import utileefy.image.formats  # noqa: F401  (registers the HEIC opener)
    from utileefy.image.detect import _sniff_format

    if _sniff_format(path) == "svg" or (path.suffix.lower() == ".svg" and _sniff_format(path) is None):
        return _svg_details(path)

    with Image.open(path) as im:
        fmt = im.format or path.suffix.lstrip(".").upper()
        width, height = im.size
        details: dict = {
            "Dimensions": f"{width:,} × {height:,} px ({width * height / 1e6:.1f} MP)",
            "Format": fmt,
            "Colour mode": im.mode,
        }
        has_alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
        details["Transparency"] = "yes" if has_alpha else "no"
        dpi = im.info.get("dpi")
        if dpi and dpi[0]:
            details["DPI"] = f"{round(float(dpi[0]))}"
        frames = getattr(im, "n_frames", 1)
        if frames > 1:
            details["Frames"] = frames
        if fmt == "ICO":
            sizes = sorted(im.info.get("sizes") or [], key=lambda s: s[0])
            if sizes:
                details["Icon sizes"] = ", ".join(f"{w}" for w, _ in sizes)

        exif = im.getexif()
        sub = exif.get_ifd(_EXIF_IFD) if exif else {}
        make, model = (str(exif.get(t) or "").strip(" " + chr(0)) for t in (271, 272))
        # models often repeat the make ("Canon" + "Canon EOS R5")
        camera = model if model.lower().startswith(make.lower()) else f"{make} {model}".strip()
        if camera:
            details["Camera"] = camera
        taken = sub.get(36867) or exif.get(306)
        if taken:
            details["Taken"] = str(taken).replace(":", "-", 2)
        if sub.get(42036):
            details["Lens"] = str(sub[42036])
        if exif.get(274) and exif.get(274) != 1:
            details["Orientation"] = _ORIENTATION.get(exif[274], str(exif[274]))
        if exif.get(305):
            details["Software"] = str(exif[305])
        if exif and exif.get_ifd(_GPS_IFD):
            details["Location"] = "GPS position embedded"

    details["File size"] = _file_size(path)
    summary = " · ".join(p for p in (f"{width:,} × {height:,}", fmt, details.get("Camera")) if p)
    return {"kind": IMAGE, "summary": summary, "details": details}


# ── markdown ──────────────────────────────────────────────────────────────────

def inspect_markdown(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    in_code = False
    headings = 0
    title = ""
    for line in lines:
        if line.lstrip().startswith("```"):
            in_code = not in_code
        elif not in_code and re.match(r"#{1,6}\s", line):
            headings += 1
            if not title and line.startswith("# "):
                title = line[2:].strip()
    words = len(re.findall(r"\w+", text))
    details: dict = {}
    if title:
        details["Title"] = title
    details |= {
        "Words": f"{words:,}",
        "Lines": f"{len(lines):,}",
        "Headings": headings,
        "Tables": sum(1 for line in lines if re.match(r"\s*\|?\s*:?-{3,}", line)),
        "Code blocks": sum(1 for line in lines if line.lstrip().startswith("```")) // 2,
        "File size": _file_size(path),
    }
    return {"kind": MARKDOWN, "summary": _plural(words, "word"), "details": details}


# ── media ─────────────────────────────────────────────────────────────────────

def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _channels(n) -> str:
    return {1: "mono", 2: "stereo"}.get(n, f"{n} channels" if n else "")


def inspect_media(path: Path) -> dict:
    from utileefy.media.transcribe.audio import ffprobe_metadata, find_binary, summarize_media

    if not find_binary("ffprobe"):
        return {"kind": MEDIA, "summary": _file_size(path),
                "details": {"Note": "install ffmpeg to see duration and streams", "File size": _file_size(path)}}
    probe = ffprobe_metadata(path)
    if not probe:
        raise ValueError("ffprobe could not read this file")
    info = summarize_media(path, probe)
    audio, video = info.get("audio_stream"), info.get("video_stream")
    duration = _duration(info.get("duration_seconds"))

    # ffprobe names demuxers ("mov,mp4,m4a,3gp,3g2,mj2"); the extension reads better
    container = path.suffix.lstrip(".").upper() or (info.get("container") or "?").split(",")[0]
    details: dict = {"Duration": duration, "Container": container}
    if video:
        fps = video.get("frame_rate") or ""
        try:
            num, den = (float(x) for x in fps.split("/"))
            fps = f"{num / den:.3g} fps" if den else ""
        except ValueError:
            fps = ""
        details["Video"] = " · ".join(p for p in (
            f"{video.get('width')} × {video.get('height')}" if video.get("width") else "",
            video.get("codec") or "", fps) if p)
    if audio:
        rate = audio.get("sample_rate")
        details["Audio"] = " · ".join(p for p in (
            audio.get("codec") or "",
            f"{rate / 1000:g} kHz" if rate else "",
            _channels(audio.get("channels")),
            f"{audio['bit_rate'] / 1000:.0f} kbps" if audio.get("bit_rate") else "") if p)
    else:
        details["Audio"] = "none (nothing to transcribe)"
    for key in ("title", "artist", "album", "date", "creation_time", "encoder"):
        tags = info.get("container_tags") or {}
        value = tags.get(key) or tags.get(key.upper())
        if value:
            details[key.replace("_", " ").capitalize()] = value
    details["File size"] = _file_size(path)

    if video:
        what = f"video {video.get('width')}×{video.get('height')}" if video.get("width") else "video"
    else:
        what = (audio or {}).get("codec") or "audio"
    summary = f"{duration} · {what}" + ("" if audio else " · no audio")
    return {"kind": MEDIA, "summary": summary, "details": details}


# ── transcript ────────────────────────────────────────────────────────────────

def inspect_transcript(path: Path) -> dict:
    import json

    doc = json.loads(path.read_text(encoding="utf-8"))
    meta = doc.get("metadata") or {}
    stats = meta.get("stats") or {}
    tx = meta.get("transcription") or {}
    duration = (meta.get("audio") or {}).get("duration_seconds") or (meta.get("source") or {}).get("duration_seconds")
    speakers = [s for s in doc.get("speakers") or [] if s.get("speaker_id") is not None]

    details: dict = {
        "Source": (meta.get("source") or {}).get("filename") or "?",
        "Duration": _duration(duration),
        "Shape": f"{stats.get('segment_count', len(doc.get('segments') or []))} {stats.get('granularity', 'segments')}",
        "Words": f"{stats.get('word_count', 0):,}",
        "Language": tx.get("language") or "?",
        "Recognised with": " · ".join(str(p) for p in (tx.get("engine"), tx.get("model"), tx.get("device")) if p),
    }
    if speakers:
        details["Speakers"] = "; ".join(
            f"{s['speaker']} {round(100 * (s.get('speaking_share') or 0))}%" for s in speakers)
    else:
        details["Speakers"] = "not diarized"
    if meta.get("created_at"):
        try:  # stored in UTC; show it in local time
            created = _dt.datetime.fromisoformat(str(meta["created_at"])).astimezone()
            details["Created"] = created.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            details["Created"] = str(meta["created_at"])
    details["File size"] = _file_size(path)

    who = _plural(len(speakers), "speaker") if speakers else "no speakers"
    summary = f"{_duration(duration)} · {who} · {details['Shape']}"
    return {"kind": TRANSCRIPT, "summary": summary, "details": details}


# ── dispatch ──────────────────────────────────────────────────────────────────

INSPECTORS = {IMAGE: inspect_image, PDF: inspect_pdf, MARKDOWN: inspect_markdown,
              MEDIA: inspect_media, TRANSCRIPT: inspect_transcript}


def inspect(path: Path) -> dict:
    """Facts about *path*. Unreadable or unsupported files still get a result."""
    kind = kind_of(path)
    if kind is None:
        return {"kind": None, "summary": _file_size(path), "details": {"File size": _file_size(path)}}
    try:
        return INSPECTORS[kind](path)
    except Exception as err:  # damaged files: say so rather than failing the drop
        return {"kind": kind, "summary": "could not be read",
                "details": {"Problem": str(err) or err.__class__.__name__, "File size": _file_size(path)},
                "error": True}
