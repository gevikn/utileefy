"""Every utileefy operation, registered for the CLI and the web UI.

Each function is a thin adapter from the registry's calling convention to one
of the engines in utileefy.image / utileefy.pdf / utileefy.markdown. Heavy or
optional imports happen inside the function so that listing operations (and
starting the CLI) stays fast and works without the optional extras.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from utileefy.costs import DEFAULT_VISION_MODEL
from utileefy.image.formats import ALL_OUTPUT_EXTS
from utileefy.inspect import inspect
from utileefy.kinds import IMAGE, MARKDOWN, MEDIA, PDF, TRANSCRIPT
from utileefy.registry import MissingDependency, Param, Result, operation

IMAGE_OUTPUT_FORMATS = sorted({e.lstrip(".") for e in ALL_OUTPUT_EXTS} - {"jpg", "tif"})

SIZE = Param("size", help="Resize to fit: 256 (square) or WxH, e.g. 1200x400. Aspect ratio is kept.", short="s")
TRANSPARENT = Param("transparent", "bool", False, "Auto-remove the background colour first.", short="t")
PAGES = Param("pages", help='Pages to use, e.g. "1-5,7" (default: all).', short="p")


def _parse_size(size: str | None):
    from utileefy.image.formats import _parse_size as parse

    return parse(size) if size else None


def _unique(path: Path) -> Path:
    """*path*, or path with -1, -2… appended to the stem if it already exists."""
    candidate, n = path, 1
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
        n += 1
    return candidate


def _own_folder(out_dir: Path, stem: str) -> Path:
    """A new folder for one input's outputs: out_dir/<safe stem>, else <stem>-2, <stem>-3…"""
    safe = re.sub(r"[^\w.-]+", "-", stem).strip(".-") or "video"
    candidate, n = out_dir / safe, 2
    while candidate.exists():
        candidate = out_dir / f"{safe}-{n}"
        n += 1
    candidate.mkdir(parents=True)
    return candidate


def _write_json(data, path: Path) -> Path:
    path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    return path


# ── image ─────────────────────────────────────────────────────────────────────


@operation(IMAGE, "info", "Dimensions, format, colour mode, DPI and camera metadata", ui=False)
def image_info(src: Path, out_dir: Path) -> Result:
    return Result(data=inspect(src)["details"])


@operation(
    IMAGE, "convert", "Convert to another format (optionally resize / remove background)",
    [
        Param("to", "choice", "png", "Output format.", IMAGE_OUTPUT_FORMATS, short="f"),
        SIZE,
        TRANSPARENT,
        Param("dpi", "int", 96, "Resolution for PDF output (SVG input also rasterises at this).", short="d"),
    ],
)
def image_convert(src: Path, out_dir: Path, to: str, size=None, transparent=False, dpi=96) -> Result:
    from utileefy.image.engine import convert_image

    if dpi <= 0:
        raise ValueError("--dpi must be a positive integer")
    dst = out_dir / f"{src.stem}.{to.lower().lstrip('.')}"
    if dst.resolve() == src.resolve():
        raise ValueError("output would overwrite the input; choose another output folder")
    written = convert_image(src, dst, size=_parse_size(size), transparent_auto=transparent, dpi=dpi)
    return Result(files=written)


@operation(
    IMAGE, "remove-bg", "Remove the background, save as transparent PNG",
    [SIZE],
)
def image_remove_bg(src: Path, out_dir: Path, size=None) -> Result:
    from utileefy.image.engine import convert_image

    dst = _unique(out_dir / f"{src.stem}-transparent.png")
    return Result(files=convert_image(src, dst, size=_parse_size(size), transparent_auto=True))


@operation(
    IMAGE, "bundle", "Icon bundle zip: favicons, app icons, ICO and SVG in every common size",
    [Param("transparent", "bool", False, "Also include a background-removed set.", short="t")],
)
def image_bundle(src: Path, out_dir: Path, transparent=False) -> Result:
    from utileefy.image.engine import build_icon_bundle

    return Result(files=[build_icon_bundle(src, transparent_auto=transparent, output_dir=out_dir)])


@operation(
    IMAGE, "to-pdf", "Combine images into one PDF, one page per image, in order",
    [
        Param("name", default="images.pdf", help="Output file name.", short="n"),
        Param("dpi", "int", 100, "Page resolution: higher means physically smaller pages.", short="d"),
    ],
    batch="all",
)
def image_to_pdf(srcs: list[Path], out_dir: Path, name="images.pdf", dpi=100) -> Result:
    from utileefy.image.topdf import images_to_pdf

    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return Result(files=[images_to_pdf(srcs, _unique(out_dir / name), dpi=dpi)])


@operation(
    IMAGE, "translate", "AI edit via OpenAI (translate text, convert units...), needs an OpenAI key",
    [
        Param("prompt", "text", None, "What to change, e.g. 'Translate all text to English'.", required=True),
        Param("model", "choice", "gpt-image-1.5", "OpenAI image model.",
              ["gpt-image-1.5", "gpt-image-1", "gpt-image-1-mini", "dall-e-2"], short="m"),
        Param("quality", "choice", "high", "low/medium/high (gpt-image-*) or standard/hd (dall-e-2).",
              ["low", "medium", "high", "standard", "hd"], short="q"),
    ],
    paid=True,
)
def image_translate(src: Path, out_dir: Path, prompt: str, model="gpt-image-1.5", quality="high") -> Result:
    from utileefy import runctx

    key = runctx.openai_key()
    if not key:
        raise MissingDependency("Image translate needs an OpenAI key (add yours on Settings, or set OPENAI_API_KEY).")
    from utileefy.image import translate

    dst = _unique(out_dir / f"{src.stem}_translated.png")
    info = translate.translate_image_file(str(src), prompt, quality=quality, output_path=str(dst), model=model,
                                          api_key=key)
    data = {k: v for k, v in (info or {}).items() if k in {"model", "revised_prompt", "usage"}}
    return Result(files=[dst], data=data or None)


# ── pdf ───────────────────────────────────────────────────────────────────────


@operation(PDF, "info", "Pages, page sizes, text layer, layers and metadata", ui=False)
def pdf_info(src: Path, out_dir: Path) -> Result:
    return Result(data=inspect(src)["details"])


@operation(
    PDF, "to-images", "Render pages to images",
    [
        Param("format", "choice", "png", "Image format.", ["png", "jpeg", "tiff", "webp"], short="f"),
        Param("dpi", "int", 300, "Render resolution.", short="d"),
        PAGES,
    ],
)
def pdf_to_images(src: Path, out_dir: Path, format="png", dpi=300, pages=None) -> Result:
    from utileefy.pdf.render import pdf_to_images as render

    return Result(files=render(src, out_dir / src.stem, fmt=format, dpi=dpi, pages=pages))


@operation(
    PDF, "split", "Split into files of N pages each",
    [Param("every", "int", 1, "Pages per output file.", short="n")],
)
def pdf_split(src: Path, out_dir: Path, every=1) -> Result:
    from utileefy.pdf.split import split_pdf

    return Result(files=split_pdf(src, out_dir / src.stem, every))


@operation(
    PDF, "merge", "Merge PDFs into one, in the order given",
    [Param("name", default="merged.pdf", help="Output file name.", short="n")],
    batch="all", min_inputs=2,
)
def pdf_merge(srcs: list[Path], out_dir: Path, name="merged.pdf") -> Result:
    from utileefy.pdf.merge import merge_pdfs

    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return Result(files=[merge_pdfs(srcs, _unique(out_dir / name))])


@operation(PDF, "to-docx", "Convert to an editable Word document", [PAGES])
def pdf_to_docx(src: Path, out_dir: Path, pages=None) -> Result:
    import pikepdf

    from utileefy.pdf.docx import PDFToDocxConverter
    from utileefy.pdf.pages import parse_page_ranges

    indices = None
    if pages:
        with pikepdf.open(str(src)) as doc:
            indices = [n - 1 for n in parse_page_ranges(pages, len(doc.pages))]
    dst = _unique(out_dir / f"{src.stem}.docx")
    return Result(files=[PDFToDocxConverter().convert(src, dst, pages=indices)])


@operation(PDF, "layers", "Detect optional-content layers (OCG)")
def pdf_layers(src: Path, out_dir: Path) -> Result:
    from utileefy.pdf.layers.detector import get_layer_summary

    summary = get_layer_summary(src)
    return Result(files=[_write_json(summary, out_dir / f"{src.stem}_layers.json")], data=summary)


@operation(PDF, "analyze", "Classify text/graphics content and suggest a layer structure")
def pdf_analyze(src: Path, out_dir: Path) -> Result:
    from utileefy.pdf.layers.analyzer import PDFContentAnalyzer

    with PDFContentAnalyzer(src) as analyzer:
        analysis = analyzer.analyze()
        suggestions = analyzer.suggest_layers()
    full = {"analysis": analysis.to_dict(), "suggestions": suggestions}
    summary = {
        "pages": analysis.total_pages,
        "searchable_text": analysis.has_searchable_text,
        "text_elements": len(analysis.text_elements),
        "dimensional_text": len(analysis.dimensional_text),
        "descriptive_text": len(analysis.descriptive_text),
        "graphics": analysis.graphics_count,
        "suggestions": suggestions,
    }
    return Result(files=[_write_json(full, out_dir / f"{src.stem}_analysis.json")], data=summary)


@operation(
    PDF, "ocr", "OCR scanned pages to positioned text (needs Tesseract)",
    [
        Param("dpi", "int", 300, "Render resolution for OCR.", short="d"),
        Param("min_confidence", "float", 60.0, "Drop text boxes below this confidence (0-100)."),
        Param("enhance", "bool", False, "Contrast enhancement for faint text."),
        Param("denoise", "bool", False, "Noise reduction for speckled scans."),
        Param("visualize", "bool", False, "Also write page images with the text boxes drawn."),
    ],
)
def pdf_ocr(src: Path, out_dir: Path, dpi=300, min_confidence=60.0, enhance=False, denoise=False, visualize=False) -> Result:
    from utileefy.pdf.layers import ocr_extractor

    if ocr_extractor.pytesseract is None:
        raise MissingDependency("OCR needs pytesseract: uv sync --extra ocr (and the Tesseract binary).")
    if shutil.which("tesseract") is None and Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe").exists():
        ocr_extractor.pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
    extractor = ocr_extractor.OCRExtractor(src, dpi=dpi, enhance_contrast=enhance, denoise=denoise)
    result = extractor.extract(min_confidence=min_confidence)
    json_path = out_dir / f"{src.stem}_ocr.json"
    extractor.save_result(result, json_path)
    files = [json_path]
    if visualize:
        viz_dir = out_dir / f"{src.stem}_ocr_boxes"
        extractor.visualize_boxes(result, viz_dir, show_types=True)
        files += sorted(viz_dir.glob("*.png"))
    text = " ".join(box.text for box in result.text_boxes)
    data = {
        "text_boxes": len(result.text_boxes),
        "dimensional": len(result.dimensional_boxes),
        "descriptive": len(result.descriptive_boxes),
        "technical": len(result.technical_boxes),
        "text_preview": text[:500],
    }
    return Result(files=files, data=data)


# ── markdown ──────────────────────────────────────────────────────────────────


@operation(MARKDOWN, "info", "Title, words, headings, tables and code blocks", ui=False)
def markdown_info(src: Path, out_dir: Path) -> Result:
    return Result(data=inspect(src)["details"])


@operation(
    MARKDOWN, "to-pdf", "Render Markdown to a styled PDF",
    [
        Param("style", "choice", "classic", "Visual style.", ["classic", "editorial", "technical"]),
        Param("title_page", "bool", True, "Include a title page."),
        Param("toc", "bool", False, "Include a table of contents."),
        Param("section_separator", "bool", False, "Horizontal rule before each ## section."),
        Param("chapter_break", "bool", False, "Page break before each ## section."),
        Param("header", help='Header bar, e.g. "title:left,pageno:right" (tokens: pageno, title, confidential, text).'),
        Param("footer", help='Footer bar, same format as header, e.g. "pageno:right".'),
        Param("css", help="Path to a CSS file; replaces the style entirely."),
    ],
)
def markdown_to_pdf(src: Path, out_dir: Path, style="classic", title_page=True, toc=False,
                    section_separator=False, chapter_break=False, header=None, footer=None, css=None) -> Result:
    from utileefy.markdown.converter import ConversionOptions, MDToPdfConverter

    options = ConversionOptions(
        css=Path(css).read_text(encoding="utf-8") if css else None,
        style=style,
        header=header or None,
        footer=footer or None,
        include_toc=toc,
        include_section_separator=section_separator,
        include_title_page=title_page,
        chapter_page_break=chapter_break,
    )
    dst = _unique(out_dir / f"{src.stem}.pdf")
    return Result(files=[MDToPdfConverter().convert(src, dst, options)])


# ── media (audio / video) ─────────────────────────────────────────────────────

MAX_CAP, MAX_ROUNDS = 400, 4
WHISPER_MODELS = ["large-v3", "large-v3-turbo", "distil-large-v3", "medium", "small", "base", "tiny"]


def _speaker_names_help() -> str:
    return 'Rename speakers, e.g. "1=Paul,2=Alec" (numbers match the Speaker N labels).'


def _transcript_data(doc: dict) -> dict:
    meta = doc["metadata"]
    stats = meta["stats"]
    tx = meta.get("transcription") or {}
    speakers = [s for s in doc.get("speakers") or [] if s.get("speaker_id") is not None]
    data = {
        "duration": (meta.get("audio") or {}).get("duration_hms", "")[:8],
        "speakers": "; ".join(f"{s['speaker']} {round(100 * s['speaking_share'])}%" for s in speakers) or "not diarized",
        stats.get("granularity", "segments"): stats["segment_count"],
        "words": stats["word_count"],
        "model": " · ".join(str(p) for p in (tx.get("model"), tx.get("device")) if p),
    }
    if stats.get("realtime_factor"):
        data["speed"] = f"{stats['realtime_factor']:.1f}× realtime"
    text = doc.get("text") or ""
    if text:
        data["preview"] = text[:400] + ("…" if len(text) > 400 else "")
    return data


@operation(MEDIA, "info", "Duration, container, audio and video streams, tags", ui=False)
def media_info(src: Path, out_dir: Path) -> Result:
    return Result(data=inspect(src)["details"])


def _need_transcription(engine: str, diarize: bool):
    """The transcriber module and its Log, or MissingDependency naming what to install."""
    try:
        from utileefy.media.transcribe import cli as tx
        from utileefy.media.transcribe.audio import find_binary
        from utileefy.media.transcribe.util import Log
    except ImportError as err:
        raise MissingDependency(f"Transcription needs its extra: uv sync --extra transcribe ({err})")
    # find_spec, not import: importing sherpa_onnx here would load its bundled
    # onnxruntime.dll before the pipeline can preload the newer one (see
    # media.transcribe.cli.preload_onnxruntime).
    from importlib.util import find_spec

    needed = ["faster_whisper"] if engine == "local" else ["openai"]
    if diarize:
        needed.append("sherpa_onnx")
    missing = [m for m in needed if find_spec(m) is None]
    if missing:
        raise MissingDependency(f"Transcription needs its extra: uv sync --extra transcribe (missing {', '.join(missing)})")
    if not find_binary("ffmpeg"):
        raise MissingDependency("Transcription needs ffmpeg on PATH (winget install Gyan.FFmpeg).")
    return tx, Log


@operation(
    MEDIA, "transcribe", "Speaker-attributed transcript (JSON + text), locally with Whisper",
    [
        Param("speakers", "int", 0, "Exact number of speakers if you know it (strongly recommended; 0 = work it out).",
              short="n"),
        Param("max_speakers", "int", 0, "Upper bound when working it out (0 = none)."),
        Param("speaker_names", help=_speaker_names_help()),
        Param("format", "choice", "segments",
              "segments: one entry per phrase (subtitles, search). turns: one entry per time someone speaks "
              "(readable, ~3x cheaper for LLM analysis).", ["segments", "turns"], short="f"),
        Param("model", "choice", "large-v3", "Whisper model; large-v3 is the most accurate.", WHISPER_MODELS,
              short="m"),
        Param("batched", "bool", False, "Batched decoding: 3-6x faster, a few points less accurate."),
        Param("language", help="ISO code such as en; empty = detect."),
        Param("initial_prompt", help="Names, jargon and acronyms to bias recognition toward."),
        Param("diarize", "bool", True, "Attribute speech to speakers."),
        Param("words", "bool", False, "Include word-level timestamps in the JSON."),
        Param("engine", "choice", "local", "local Whisper, or the OpenAI API (needs an OpenAI key).",
              ["local", "openai"]),
    ],
    exclusive=True,
    paid=lambda p: p.get("engine") == "openai",
)
def media_transcribe(src: Path, out_dir: Path, speakers=0, max_speakers=0, speaker_names=None,
                     format="segments", model="large-v3", batched=False, language=None,
                     initial_prompt=None, diarize=True, words=False, engine="local") -> Result:
    tx, Log = _need_transcription(engine, diarize)

    from utileefy import progress, runctx

    Log.sink = progress.report
    json_path = _unique(out_dir / f"{src.stem}.json")
    txt_path = json_path.with_suffix(".txt")
    doc = tx.transcribe_file(
        src, json_path, txt_path,
        speaker_names=speaker_names or None,
        num_speakers=speakers if speakers > 0 else -1,
        max_speakers=max_speakers,
        format=format,
        model=model,
        batched=batched,
        language=language or None,
        initial_prompt=initial_prompt or None,
        no_diarize=not diarize,
        words=words,
        engine=engine,
        api_key=runctx.openai_key() if engine == "openai" else None,
    )
    return Result(files=[json_path, txt_path], data=_transcript_data(doc))


@operation(
    MEDIA, "frames", "Stills from a video at the times you choose, optionally described or questioned by AI",
    [
        Param("ranges", "text", None, 'One range per line: "0:10-0:20 n=5" or "5:00-5:20 every=2".', required=True),
        Param("cap", "int", 300, "Most stills one run may take (at most 1000)."),
        Param("ai", "choice", "off", "off: just the stills. describe: say what is on each. ask: answer your question.",
              ["off", "describe", "ask"]),
        Param("question", "text", "", "The question to answer from the stills (ai=ask)."),
        Param("ask_per", "choice", "still", "still: an answer under each still. range: one answer per range.",
              ["still", "range"]),
        Param("model", "str", DEFAULT_VISION_MODEL, "OpenAI model that looks at the stills."),
    ],
    paid=lambda p: (p.get("ai") or "off") != "off",
)
def media_frames(src: Path, out_dir: Path, ranges: str, cap=300, ai="off", question="", ask_per="still",
                 model=DEFAULT_VISION_MODEL, vision=None) -> Result:
    from utileefy.media import frames as fr

    question = (question or "").strip()
    if ai == "ask" and not question:
        raise ValueError("Ask needs a question")
    if ai != "off" and vision is None:
        from utileefy import runctx
        from utileefy.media.vision import OpenAIVision

        vision = OpenAIVision(runctx.openai_key(), model or DEFAULT_VISION_MODEL)
    cap = max(1, min(int(cap), 1000))
    parsed = fr.parse_ranges(ranges)
    if not parsed:
        raise ValueError("Give at least one range, e.g. 0:10-0:20 n=5")
    duration = fr.video_duration(src)
    times, notes = fr.plan(parsed, duration, cap)
    # Each video gets its own folder: stills are reused by their time's name,
    # so two videos sharing one frames/ would overwrite each other.
    out_dir = _own_folder(out_dir, src.stem)
    stills = dict(zip(times, fr.grab(src, times, out_dir / "frames")))  # grab returns time order

    prompt = ("Describe what is on screen in this still in one or two plain sentences."
              if ai == "describe" else question)
    messages = list(notes)
    answers: dict[float, str] = {}

    failures = 0  # consecutive; an outage should not burn a call per remaining still

    def ask_stills(ts: list[float]) -> None:
        nonlocal failures
        for t in ts:
            if t in answers:
                continue
            if failures >= 3:
                answers[t] = "(not asked: the AI stopped answering)"
                continue
            try:
                answers[t] = vision.ask([fr.for_model(stills[t])], prompt)[0]
                failures = 0
            except (RuntimeError, IndexError) as err:
                failures += 1
                reason = err if isinstance(err, RuntimeError) else "empty reply"
                answers[t] = f"(no answer: {reason})"
                messages.append(f"No answer for the still at {fr._clock(t)}: {reason}")
                if failures == 3:
                    messages.append("The AI failed three times in a row; the remaining stills were not asked.")

    lines = [f"# Frames from {src.name}", ""]
    for r in parsed:
        hi = min(r.end, duration)
        ts = [t for t in times if r.start - 0.05 <= t <= hi + 0.05]
        lines += [f"## {fr._clock(r.start)}–{fr._clock(r.end)} (n={len(ts)})", ""]
        if ai != "off" and not (ai == "ask" and ask_per == "range"):
            ask_stills(ts)
        if ai == "ask" and ask_per == "range" and ts:
            replies = []
            for i in range(0, len(ts), 20):
                try:
                    replies.append(vision.ask_across([fr.for_model(stills[t]) for t in ts[i:i + 20]], question))
                except RuntimeError as err:
                    replies.append(f"(no answer: {err})")
                    messages.append(f"No answer for {fr._clock(r.start)}–{fr._clock(r.end)}: {err}")
            reply = " ".join(replies)
            lines += [reply, ""]
        for t in ts:
            lines += [f"![{fr._clock(t)}](frames/{stills[t].name})", ""]
            if t in answers:
                lines += [answers[t], ""]
    index = out_dir / "index.md"
    index.write_text("\n".join(lines), encoding="utf-8")
    return Result(files=[index, *stills.values()], data={"stills": len(times), "ranges": len(parsed)},
                  messages=messages)


@operation(
    MEDIA, "walkthrough", "Every request, question and comment in a product walkthrough video, with screenshots (AI)",
    [
        Param("speakers", "int", 0, "Exact number of speakers if you know it (0 = work it out). Used when transcribing."),
        Param("speaker_names", help=_speaker_names_help()),
        Param("focus", "text", "", "What to look for, if not everything (e.g. only problems with the checkout)."),
        Param("engine", "choice", "local", "How to transcribe when no transcript is given: local Whisper, or the OpenAI API.",
              ["local", "openai"]),
        Param("rounds", "int", 2, f"Times to look again at moments whose stills did not match (0 to {MAX_ROUNDS})."),
        Param("cap", "int", 150, f"Most images sent to the AI in one run (1 to {MAX_CAP})."),
        Param("model", "str", DEFAULT_VISION_MODEL, "OpenAI model that reads the transcript and looks at the stills."),
    ],
    batch="all",
    also_accepts=(TRANSCRIPT,),
    paid=True,
)
def media_walkthrough(inputs: list[Path], out_dir: Path, speakers=0, speaker_names=None, focus="", engine="local",
                      rounds=2, cap=150, model=DEFAULT_VISION_MODEL, vision=None) -> Result:
    from utileefy import exclusive, progress
    from utileefy.kinds import kind_of
    from utileefy.media.frames import video_duration
    from utileefy.media.walkthrough import run_walkthrough
    from utileefy.media.walkthrough.report import write_reports

    media = [p for p in inputs if kind_of(p) == MEDIA]
    given = [p for p in inputs if kind_of(p) == TRANSCRIPT]
    if len(media) != 1:
        raise ValueError("Drop one video (and, if you have it, its transcript from Transcribe)")
    if len(given) > 1:
        raise ValueError("Drop at most one transcript")
    src = media[0]

    from utileefy import runctx

    key = runctx.openai_key()  # read here, in the run's thread
    if vision is None:
        if not key:  # before any transcribing, so nobody waits an hour to learn it
            raise MissingDependency("Needs an OpenAI key (add yours on Settings, or set OPENAI_API_KEY)")
        from utileefy.media.vision import OpenAIVision

        vision = OpenAIVision(key, model or DEFAULT_VISION_MODEL)
        vision.preflight()  # a refused key or unknown model, found before an hour of transcribing
    video_duration(src)  # refuses an audio-only file before any work

    messages = []
    use_cap, use_rounds = max(1, min(int(cap), MAX_CAP)), max(0, min(int(rounds), MAX_ROUNDS))
    if use_cap != int(cap):
        messages.append(f"The image limit was set to {use_cap} (it can be 1 to {MAX_CAP}).")
    if use_rounds != int(rounds):
        messages.append(f"Looking again was set to {use_rounds} rounds (it can be 0 to {MAX_ROUNDS}).")

    files: list[Path] = []
    if given and speaker_names:
        from utileefy.media.transcribe import cli as tx

        json_path = _unique(out_dir / f"{given[0].stem}-named.json")
        txt_path = json_path.with_suffix(".txt")
        transcript = tx.reshape_file(given[0], json_path, txt_path, to_turns=False, speaker_names=speaker_names)
        files = [json_path, txt_path]
    elif given:
        transcript = json.loads(given[0].read_text(encoding="utf-8"))
    else:
        tx, Log = _need_transcription(engine, True)
        Log.sink = progress.report
        json_path = _unique(out_dir / f"{src.stem}.json")
        txt_path = json_path.with_suffix(".txt")
        with exclusive.turn("transcription", progress.report):  # not held for the AI steps
            transcript = tx.transcribe_file(
                src, json_path, txt_path,
                speaker_names=speaker_names or None,
                num_speakers=speakers if speakers > 0 else -1,
                max_speakers=0, format="segments", model="large-v3", batched=False, language=None,
                initial_prompt=None, no_diarize=False, words=False, engine=engine,
                api_key=key if engine == "openai" else None,
            )
        files = [json_path, txt_path]

    try:
        w = run_walkthrough(src, transcript, out_dir, vision, focus=(focus or "").strip(),
                            cap=use_cap, rounds=use_rounds)
        reports, report_warnings = write_reports(w, src.name, out_dir)
    except Exception as err:
        if given:
            raise  # nothing was made here worth keeping
        # The transcript took the longest; hand it back so a retry can skip it.
        reason = str(err) or err.__class__.__name__
        return Result(files=files, data={"error": reason}, messages=messages + [
            f"The report could not be made: {reason}. The transcript is saved; drop it in with the video "
            "to try again without transcribing."])
    frames_dir = out_dir / "frames"
    stills = sorted(frames_dir.glob("*")) if frames_dir.is_dir() else []
    data = {
        "moments": len(w.entries),
        "requests": sum(1 for e in w.entries if e.moment.type == "request"),
        "images sent": w.images_sent,
        "duration": _hms(w.duration),
    }
    return Result(files=[*reports, *stills, *files], data=data,
                  messages=messages + list(w.warnings) + report_warnings)


def _hms(seconds: float) -> str:
    s = round(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


# ── transcript (a transcriber JSON) ───────────────────────────────────────────


@operation(TRANSCRIPT, "info", "Source, duration, speakers and their share, shape, model", ui=False)
def transcript_info(src: Path, out_dir: Path) -> Result:
    return Result(data=inspect(src)["details"])


@operation(
    TRANSCRIPT, "reshape", "Rename speakers and/or switch segments ↔ turns, instantly (no re-transcribing)",
    [
        Param("speaker_names", help=_speaker_names_help()),
        Param("format", "choice", "turns", "Output granularity.", ["turns", "segments"], short="f"),
    ],
)
def transcript_reshape(src: Path, out_dir: Path, speaker_names=None, format="turns") -> Result:
    from utileefy.media.transcribe import cli as tx

    # name the output after what changed: meeting-named.json, meeting-turns.json
    change = "-".join(p for p in ("named" if speaker_names else "", "turns" if format == "turns" else "") if p)
    json_path = _unique(out_dir / f"{src.stem}-{change or format}.json")
    txt_path = json_path.with_suffix(".txt")
    doc = tx.reshape_file(src, json_path, txt_path, to_turns=format == "turns",
                          speaker_names=speaker_names or None)
    return Result(files=[json_path, txt_path], data=_transcript_data(doc))
