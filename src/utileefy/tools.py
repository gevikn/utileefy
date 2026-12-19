"""The tool shelf: user-facing tools, each a page in the web UI.

A registry operation is what the code can do ("image convert"); a tool is how a
person asks for it ("HEIC to JPG"). A tool names one operation, may preset some
of its parameters (``fixed``), hide others (``hidden``, left at their defaults)
and tuck rarely-used ones under "More options" (``advanced``). Several tools can
share an operation: "HEIC to JPG" and "Resize & convert" are both image convert.

The catalogue is validated on import, so a renamed operation or parameter fails
loudly here instead of breaking a page.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from utileefy import costs, ops  # noqa: F401  (ops registers every operation)
from utileefy.kinds import IMAGE, MARKDOWN, MEDIA, PDF, TRANSCRIPT
from utileefy.registry import Operation, Param, get

GROUPS = [
    (IMAGE, "Images"),
    (PDF, "PDFs"),
    (MEDIA, "Audio & video"),
    (MARKDOWN, "Markdown"),
]
# Transcripts are made here and worked on here, so their tools sit with audio.
SHELF_OF = {TRANSCRIPT: MEDIA}
# "Other … tools" on a tool page
SHELF_NOUN = {IMAGE: "image", PDF: "PDF", MEDIA: "audio & video", MARKDOWN: "Markdown"}


@dataclass(frozen=True)
class Tool:
    slug: str
    title: str
    blurb: str  # one line, on the shelf
    intro: str  # a sentence or two, on the tool page
    op: str  # registry key, "kind/name"
    fixed: dict[str, Any] = field(default_factory=dict)
    hidden: tuple[str, ...] = ()
    advanced: tuple[str, ...] = ()
    accepts: str = ""  # what to drop, in words ("HEIC or HEIF photos")
    badge: str = ""  # "gpu" | "openai"
    keywords: str = ""
    # (amount, coerced form params) -> the finished cost line, or "" when the inputs
    # cannot be priced (yet). The amount is what the tool is billed by: the video's
    # seconds for audio & video tools, the number of images for image tools.
    # None: this tool has no estimate.
    estimate: Callable[[float, dict], str] | None = None
    # Runs on this machine, so it counts against the person's limits; False for a
    # tool that runs on the person's own OpenAI key.
    on_box: bool = True

    @property
    def operation(self) -> Operation:
        kind, name = self.op.split("/")
        return get(kind, name)

    @property
    def kind(self) -> str:
        return self.operation.kind

    @property
    def shelf(self) -> str:
        return SHELF_OF.get(self.kind, self.kind)

    @property
    def url(self) -> str:
        return f"/tools/{self.slug}"

    def visible_params(self) -> list[Param]:
        return [p for p in self.operation.params if p.name not in self.fixed and p.name not in self.hidden]

    def to_json(self) -> dict:
        op = self.operation
        return {
            "slug": self.slug,
            "title": self.title,
            "blurb": self.blurb,
            "url": self.url,
            "kind": self.kind,
            "accepts": list(self.operation.accepted_kinds),
            "op": self.op,
            "batch": op.batch,
            "min_inputs": op.min_inputs,
            "badge": self.badge,
            "estimates": self.estimate is not None,
            "fixed": self.fixed,
            "params": [dict(p.to_json(), advanced=p.name in self.advanced) for p in self.visible_params()],
            "search": " ".join((self.title, self.blurb, self.keywords, self.accepts)).lower(),
        }


def _price_line(model: str, images: int, tokens_in: int, tokens_out: int, extra: float = 0.0) -> str:
    try:
        lo, hi = costs.estimate(model, images, tokens_in, tokens_out)
    except KeyError:
        return ""  # a model with no known price: say nothing rather than guess
    return costs.describe_estimate(lo + extra, hi + extra, costs.PRICES[model].as_of)


def _frames_estimate(duration: float, params: dict) -> str:
    if params.get("ai") == "off":
        return "No AI cost"
    from utileefy.media import frames

    ranges = frames.parse_ranges(params.get("ranges") or "")
    if not ranges:
        return ""
    times, _ = frames.plan(ranges, duration, max(1, min(int(params.get("cap") or 300), 1000)))
    n = len(times)
    # a short prompt and a sentence or two back for each still
    return _price_line(params.get("model") or costs.DEFAULT_VISION_MODEL, n, 100 * n, 80 * n)


def _walkthrough_estimate(duration: float, params: dict) -> str:
    minutes = duration / 60
    cap = max(1, min(int(params.get("cap") or 150), ops.MAX_CAP))
    transcript_tokens = int(minutes * 160 * 1.3)  # ~160 words a minute, ~1.3 tokens a word
    moments = max(1, round(minutes))  # about one moment a minute
    price, _ = costs.TRANSCRIBE_PER_MIN[costs.TRANSCRIBE_MODEL]
    asr = minutes * price if params.get("engine") == "openai" else 0.0
    return _price_line(params.get("model") or costs.DEFAULT_VISION_MODEL, cap, transcript_tokens, 400 * moments, asr)


def _transcribe_estimate(duration: float, params: dict) -> str:
    price, as_of = costs.TRANSCRIBE_PER_MIN[costs.TRANSCRIBE_MODEL]
    cost = duration / 60 * price
    return costs.describe_estimate(cost, cost, as_of)


def _translate_estimate(images: float, params: dict) -> str:
    prices = costs.IMAGE_PRICES.get((params.get("model") or "", params.get("quality") or ""))
    if prices is None or images < 1:
        return ""  # dall-e-2 and its quality names have no published price: say nothing
    return costs.describe_estimate(prices[0] * images, prices[1] * images, costs.IMAGE_PRICES_AS_OF)


TOOLS: list[Tool] = [
    # ── images ──────────────────────────────────────────────────────────────
    Tool("heic-to-jpg", "HEIC to JPG", "iPhone photos that open everywhere",
         "Convert iPhone and iPad photos (HEIC) to JPEG. The photo's orientation is kept.",
         "image/convert", fixed={"to": "jpeg", "dpi": 96}, hidden=("transparent",),
         accepts="HEIC or HEIF photos", keywords="heif iphone ios apple photo jpeg convert"),
    Tool("convert-image", "Resize & convert", "PNG, JPEG, WebP, GIF, TIFF, ICO, SVG",
         "Change an image's format, size or both. Sizes keep the aspect ratio.",
         "image/convert", advanced=("dpi",), accepts="images",
         keywords="resize scale shrink png jpg jpeg webp gif tiff bmp ico svg pdf format"),
    Tool("remove-background", "Remove background", "Transparent PNG from a flat backdrop",
         "Clear a plain background (logos, product shots, scans) and save a transparent PNG.",
         "image/remove-bg", accepts="images", keywords="transparent cutout alpha logo"),
    Tool("icon-set", "Favicon & app icons", "Every size in one zip",
         "Make favicons, Apple and Android app icons, an .ico and an SVG from one image.",
         "image/bundle", accepts="a square-ish logo or icon", keywords="favicon ico apple touch android pwa bundle"),
    Tool("images-to-pdf", "Images to PDF", "One page per photo, in your order",
         "Put photos or scans into a single PDF, one page each. Drag the files to set the order.",
         "image/to-pdf", advanced=("dpi",), accepts="images",
         keywords="combine photos scans receipts document heic"),
    Tool("photo-details", "Photo details", "Camera, date, location data, DPI",
         "See what a photo carries: dimensions, camera and lens, when it was taken and whether it has a GPS position.",
         "image/info", accepts="images", keywords="exif metadata gps location camera info"),
    Tool("translate-image", "Translate an image", "Rewrite the text in a picture with AI",
         "Have an AI model redraw an image with its text translated, or units converted. It uses your OpenAI key.",
         "image/translate", advanced=("model", "quality"), accepts="images", badge="openai", on_box=False,
         estimate=_translate_estimate,
         keywords="translate language ai openai drawing units metric"),
    # ── pdfs ────────────────────────────────────────────────────────────────
    Tool("merge-pdfs", "Merge PDFs", "Drag to order, then combine",
         "Join PDFs into one, in the order you set.", "pdf/merge", accepts="two or more PDFs",
         keywords="combine join append concatenate"),
    Tool("split-pdf", "Split a PDF", "Every page, or every N pages",
         "Cut a PDF into smaller files.", "pdf/split", accepts="PDFs", keywords="separate pages extract chunks"),
    Tool("pdf-to-images", "PDF to images", "PNG or JPEG, pick pages and DPI",
         "Render pages as images.", "pdf/to-images", accepts="PDFs",
         keywords="png jpg jpeg render pages screenshot"),
    Tool("pdf-to-word", "PDF to Word", "An editable .docx",
         "Turn a PDF into a Word document you can edit.", "pdf/to-docx", accepts="PDFs",
         keywords="docx word doc editable convert"),
    Tool("read-scanned-pdf", "Read a scanned PDF", "OCR the text out of page images",
         "Find the words in a scanned PDF and where they sit on the page.",
         "pdf/ocr", advanced=("min_confidence", "enhance", "denoise"), accepts="scanned PDFs",
         keywords="ocr scan text recognition tesseract"),
    Tool("pdf-details", "PDF details", "Pages, paper sizes, layers, author",
         "See a PDF's pages and paper sizes, whether it has a text layer or is a scan, its layers and who made it.",
         "pdf/info", accepts="PDFs", keywords="info metadata pages size letter a4 properties"),
    Tool("pdf-layers", "PDF layers", "The layers you can switch on and off",
         "List a PDF's optional-content layers (OCG), as CAD drawings and maps often have.",
         "pdf/layers", accepts="PDFs", keywords="ocg layers cad drawing visibility"),
    Tool("pdf-structure", "PDF structure", "What text and drawing a PDF holds",
         "See how a PDF's content breaks down (dimensions, labels, graphics) and how it could be split into layers.",
         "pdf/analyze", accepts="PDFs (engineering drawings especially)", keywords="analyze drawing dimensions content"),
    # ── audio & video, transcripts ──────────────────────────────────────────
    Tool("transcribe", "Transcribe a meeting", "Who said what, with timestamps",
         "Get a transcript with each speaker labelled and every line timestamped, as text and JSON.",
         "media/transcribe", fixed={"engine": "local"},
         advanced=("max_speakers", "model", "batched", "language", "initial_prompt", "diarize", "words"),
         accepts="a recording (mp3, m4a, wav, mp4, mov, mkv…)", badge="gpu",
         keywords="transcription speech to text whisper meeting interview call speakers diarization subtitles"),
    Tool("transcribe-openai", "Transcribe with OpenAI", "Who said what, on your OpenAI key",
         "Get a transcript with each speaker labelled and every line timestamped, made by OpenAI instead of this "
         "machine. Faster for long recordings; it uses your OpenAI key and costs a little per minute.",
         "media/transcribe", fixed={"engine": "openai"}, hidden=("model", "batched"),
         advanced=("max_speakers", "language", "initial_prompt", "diarize", "words"),
         accepts="a recording (mp3, m4a, wav, mp4, mov, mkv…)", badge="openai",
         estimate=_transcribe_estimate,
         keywords="transcription speech to text whisper meeting interview call speakers openai api"),
    Tool("name-speakers", "Name the speakers", "Turn Speaker 1 into Priya, instantly",
         "Put real names on a finished transcript, without transcribing again.",
         "transcript/reshape", fixed={"format": "segments"}, accepts="a transcript (.json) made by Transcribe",
         keywords="rename speakers labels names transcript"),
    Tool("readable-transcript", "Readable transcript", "One paragraph per turn, as text",
         "Merge a transcript's lines into one paragraph each time someone speaks. Easier to read, and to paste into an AI.",
         "transcript/reshape", fixed={"format": "turns"}, accepts="a transcript (.json) made by Transcribe",
         keywords="turns paragraphs text summary readable"),
    Tool("frames", "Frames from video", "Stills at the times you choose",
         "Pick times or ranges in a video and get a still for each, in a folder with an index. "
         "Optionally, AI describes each still or answers your question (uses OpenAI).",
         "media/frames", advanced=("cap", "ask_per", "model"),
         accepts="a video (mp4, mov, mkv, webm, avi…)", badge="openai",
         estimate=_frames_estimate,
         keywords="video screenshots stills thumbnails extract images ffmpeg describe"),
    Tool("walkthrough", "Walkthrough report", "Every request, with what was on screen",
         "Drop a recording of a product walkthrough. You get each request, question and comment with who said it, "
         "their words and screenshots of what they meant, as Word, PDF and Markdown. "
         "Uses OpenAI; transcription runs here first, and can take about as long as the recording.",
         "media/walkthrough", advanced=("engine", "rounds", "cap", "model"),
         accepts="a video, and optionally its transcript (.json) from Transcribe", badge="openai",
         estimate=_walkthrough_estimate,
         keywords="walkthrough demo recording requests feedback screenshots report product review ai"),
    Tool("media-details", "Media details", "Length, codecs, resolution",
         "See a recording's length, audio and video streams and tags.",
         "media/info", accepts="audio or video files", keywords="info duration codec ffprobe metadata"),
    # ── markdown ────────────────────────────────────────────────────────────
    Tool("markdown-to-pdf", "Markdown to PDF", "Styled, with contents and page numbers",
         "Render Markdown as a clean PDF, with an optional title page, contents and headers.",
         "markdown/to-pdf", hidden=("css",),
         advanced=("section_separator", "chapter_break", "header", "footer"),
         accepts="Markdown (.md) files", keywords="md readme docs document print"),
]

BY_SLUG = {t.slug: t for t in TOOLS}


def title(slug: str) -> str:
    tool = BY_SLUG.get(slug)
    return tool.title if tool else slug


def shelves() -> list[dict]:
    """Tools grouped for the home page, in GROUPS order."""
    return [{"kind": kind, "label": label, "tools": [t for t in TOOLS if t.shelf == kind]} for kind, label in GROUPS]


def for_kind(kind: str | None) -> list[Tool]:
    return [t for t in TOOLS if t.kind == kind]


def _validate() -> None:
    seen: set[str] = set()
    for tool in TOOLS:
        if tool.slug in seen:
            raise ValueError(f"duplicate tool slug {tool.slug}")
        seen.add(tool.slug)
        op = tool.operation  # KeyError if the operation is gone
        names = {p.name for p in op.params}
        for key in (*tool.fixed, *tool.hidden, *tool.advanced):
            if key not in names:
                raise ValueError(f"tool {tool.slug}: {op.key} has no parameter {key!r}")
        for key, value in tool.fixed.items():
            param = next(p for p in op.params if p.name == key)
            if param.choices and value not in param.choices:
                raise ValueError(f"tool {tool.slug}: {key}={value!r} not in {param.choices}")


_validate()
