#!/usr/bin/env python3
"""
Speaker-attributed transcription CLI.

    python -m utileefy.media.transcribe.cli --input meeting.mp4 --output transcript.json

This is the full-power front end with every tuning flag. ``utileefy media
transcribe`` / the web UI expose the everyday subset and call ``transcribe_file``
and ``reshape_file`` below, which share this module's parser defaults.

Writes JSON: a metadata block, then segments carrying a speaker label and
start/stop times. See README.md for the accuracy and speed notes behind the
defaults.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from utileefy.media.transcribe import SAMPLE_RATE, __version__
from utileefy.media.transcribe.asr import transcribe_local, transcribe_openai
from utileefy.media.transcribe.audio import decode_audio, ffprobe_metadata, summarize_media
from utileefy.media.transcribe.diarize import diarize
from utileefy.media.transcribe.document import build_document, reemit, write_transcript_txt
from utileefy.media.transcribe.merge import attach_speakers, merge_turns, rename_speakers
from utileefy.media.transcribe import cleanup
from utileefy.media.transcribe.models import EMBEDDING_MODELS, default_cache_dir
from utileefy.media.transcribe.util import Log, enable_cuda_dlls, fmt_ts, sha256_file


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m utileefy.media.transcribe.cli",
        description="Transcribe an audio/video file to speaker-labelled JSON with timestamps.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--input", "-i",
                   help="input media file (mp4, mkv, mp3, wav, m4a, ...)")
    p.add_argument("--output", "-o", help="output JSON path (default: <input>.json)")
    p.add_argument("--txt", help="also write a plain-text transcript to this path")
    p.add_argument("--from-json", metavar="PATH",
                   help="re-shape an existing output instead of transcribing again. "
                        "Applies --format and --speaker-names to a finished run, which "
                        "is instant - no need to re-process the audio to attach names")

    g = p.add_argument_group("recognition")
    g.add_argument("--engine", choices=["local", "openai"], default="local",
                   help="local faster-whisper, or the OpenAI transcription API")
    g.add_argument("--model", default="large-v3",
                   help="tiny|base|small|medium|large-v3|large-v3-turbo|"
                        "distil-large-v3 or an HF repo id")
    g.add_argument("--openai-model", default="whisper-1", help="model id for --engine openai")
    g.add_argument("--openai-chunk-seconds", type=float, default=600.0,
                   help="chunk length for the OpenAI backend (API has a 25 MB limit)")
    g.add_argument("--language", default=None, help="ISO code (e.g. en). Omit to auto-detect")
    g.add_argument("--task", choices=["transcribe", "translate"], default="transcribe",
                   help="translate renders non-English speech into English")
    g.add_argument("--device", choices=["auto", "cuda", "cpu"], default="auto")
    g.add_argument("--compute-type", default="auto",
                   help="auto|float16|int8_float16|int8|float32")
    g.add_argument("--beam-size", type=int, default=5)
    g.add_argument("--initial-prompt", default=None,
                   help="vocabulary hint: names, jargon, acronyms. A punctuated prompt "
                        "also nudges the output toward punctuated text")
    g.add_argument("--condition-on-previous-text", action="store_true",
                   help="feed prior text as context. Improves punctuation but measurably "
                        "increases fabricated text on long media")
    g.add_argument("--no-vad", action="store_true", help="disable voice-activity filtering")
    g.add_argument("--batched", action="store_true",
                   help="batched decoding: ~3-6x faster ASR, a few points less accurate")
    g.add_argument("--batch-size", type=int, default=16, help="batch size for --batched")

    d = p.add_argument_group("diarization")
    d.add_argument("--no-diarize", action="store_true", help="skip speaker attribution")
    d.add_argument("--num-speakers", type=int, default=-1,
                   help="exact speaker count if known; -1 to infer. STRONGLY recommended: "
                        "inference is unreliable on real meeting audio")
    d.add_argument("--cluster-threshold", type=float, default=0.7,
                   help="used when inferring: higher merges more aggressively (fewer "
                        "speakers), lower splits more (more speakers)")
    d.add_argument("--embedding-model", default="campplus",
                   choices=list(EMBEDDING_MODELS.keys()),
                   help="speaker embedding model")
    d.add_argument("--diar-threads", type=int, default=0,
                   help="CPU threads for diarization (0 = min(8, cores)). More does not "
                        "help: the bottleneck is single-threaded clustering")
    d.add_argument("--diar-provider", choices=["auto", "cpu", "cuda"], default="auto",
                   help="ONNX execution provider. auto means cpu: cuda measured no faster")
    d.add_argument("--window-shift-ratio", type=float, default=0.25,
                   help="segmentation window hop as a fraction of the window. The upstream "
                        "default 0.1 (90%% overlap) is both slower and noisier")
    d.add_argument("--max-speakers", type=int, default=0,
                   help="upper bound when inferring (0 = none). Cheap insurance against "
                        "runaway clustering when you know a ceiling but not the count")
    d.add_argument("--min-speaker-share", type=float, default=0.02,
                   help="when inferring, fold clusters holding less than this fraction "
                        "of speech into their nearest neighbour")
    d.add_argument("--min-duration-on", type=float, default=0.3,
                   help="drop speech runs shorter than this (seconds)")
    d.add_argument("--min-duration-off", type=float, default=0.5,
                   help="bridge silences shorter than this (seconds)")

    o = p.add_argument_group("output")
    o.add_argument("--format", choices=["segments", "turns"], default="segments",
                   help="segments: one entry per recognised phrase, split at speaker "
                        "changes. turns: consecutive same-speaker segments merged into "
                        "one entry each - far more readable, and ~3x cheaper to feed to "
                        "an analysis model")
    o.add_argument("--speaker-names", default=None, metavar="MAP",
                   help='rename speakers, e.g. "1=Paul,2=Alec,5=Antoine". Numbers match '
                        'the Speaker N labels (1-based)')
    o.add_argument("--words", action="store_true", help="include word-level timestamps")
    o.add_argument("--no-full-text", dest="include_full_text", action="store_false",
                   help="omit the concatenated transcript field")
    o.add_argument("--hash", action="store_true", help="include a sha256 of the source file")
    o.add_argument("--indent", type=int, default=2, help="JSON indent; 0 for compact")
    o.add_argument("--model-dir", type=Path, default=default_cache_dir(),
                   help="model cache directory")
    o.add_argument("--sequential", action="store_true",
                   help="run recognition and diarization one after the other instead of "
                        "overlapping them (slower; use if you are short on RAM)")
    o.add_argument("--quiet", "-q", action="store_true")
    o.add_argument("--version", action="version", version="transcriber " + __version__)

    c = p.add_argument_group("housekeeping")
    c.add_argument("--cleanup", choices=["parts", "unused", "all"], nargs="?",
                   const="parts", default=None,
                   help="tidy the model cache after the run. parts: remove interrupted "
                        "downloads (default, always safe). unused: also remove models "
                        "this run did not need. all: empty the cache - the next run "
                        "re-downloads several GB")
    c.add_argument("--cleanup-only", action="store_true",
                   help="do the --cleanup and exit; --input is not required")
    c.add_argument("--dry-run", action="store_true",
                   help="with --cleanup, list what would be removed without removing it")
    c.add_argument("--cache-info", action="store_true",
                   help="print model cache contents and size, then exit")
    return p


def parse_speaker_names(spec: str | None) -> dict[int, str]:
    """'1=Paul,2=Alec' -> {0: 'Paul', 1: 'Alec'} (CLI is 1-based, ids are 0-based)."""
    if not spec:
        return {}
    out: dict[int, str] = {}
    for pair in spec.split(","):
        pair = pair.strip()
        if not pair:
            continue
        if "=" not in pair:
            raise SystemExit("--speaker-names expects N=Name pairs, got %r" % pair)
        num, _, name = pair.partition("=")
        try:
            idx = int(num.strip())
        except ValueError:
            raise SystemExit("--speaker-names: %r is not a speaker number" % num.strip())
        if idx < 1:
            raise SystemExit("--speaker-names: speaker numbers are 1-based, got %d" % idx)
        out[idx - 1] = name.strip()
    return out


def load_env() -> None:
    try:
        from dotenv import find_dotenv, load_dotenv
    except ImportError:
        return
    # Working directory first, then walk up from this file.
    load_dotenv(find_dotenv(usecwd=True))
    load_dotenv()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    Log.quiet = args.quiet
    load_env()
    args.model_dir = Path(args.model_dir).expanduser()

    # Housekeeping modes short-circuit before any media work.
    if args.cache_info:
        cleanup.report(args.model_dir)
        return 0
    if args.cleanup_only:
        cleanup.report(args.model_dir)
        Log.step("Cleanup (%s)" % (args.cleanup or "parts"))
        cleanup.run(args, args.model_dir, args.cleanup or "parts", args.dry_run)
        return 0
    if not args.input and not args.from_json:
        parser.error("--input is required (or use --from-json / --cleanup-only / --cache-info)")

    names = parse_speaker_names(args.speaker_names)

    if args.from_json:
        src_doc = json.loads(Path(args.from_json).expanduser().read_text(encoding="utf-8"))
        present = {s.get("speaker_id") for s in src_doc.get("segments") or []}
        for missing in sorted(k for k in names if k not in present):
            Log.warn("--speaker-names: no Speaker %d in this transcript" % (missing + 1))
        doc = reemit(src_doc, args.format == "turns", names)
        out_path = (Path(args.output).expanduser() if args.output
                    else Path(args.from_json).with_suffix(".reemitted.json"))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(doc, ensure_ascii=False, indent=args.indent or None),
            encoding="utf-8")
        Log.step("Wrote %s" % out_path)
        Log.info("    %d %s, %d speakers" % (
            doc["metadata"]["stats"]["segment_count"],
            doc["metadata"]["stats"]["granularity"],
            doc["metadata"]["stats"]["speaker_count"]))
        if args.txt:
            txt_path = Path(args.txt).expanduser()
            txt_path.parent.mkdir(parents=True, exist_ok=True)
            write_transcript_txt(doc, txt_path)
            Log.step("Wrote %s" % txt_path)
        return 0

    src = Path(args.input).expanduser()
    if not src.exists():
        raise SystemExit("input file not found: %s" % src)
    if src.is_dir():
        raise SystemExit("input must be a file, not a directory: %s" % src)

    out_path = Path(args.output).expanduser() if args.output else src.with_suffix(".json")
    run_transcription(args, src, out_path, names)
    return 0


def run_transcription(args, src: Path, out_path: Path, names: dict[int, str], api_key: str | None = None) -> dict:
    """Transcribe *src* to *out_path* (+ args.txt), returning the document."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    enable_cuda_dlls()
    preload_onnxruntime()
    wall0 = time.time()

    Log.step("Reading %s" % src.name)
    source_info = summarize_media(src, ffprobe_metadata(src))
    if args.hash:
        source_info["sha256"] = sha256_file(src)

    audio = decode_audio(src)
    audio_duration = audio.shape[0] / SAMPLE_RATE
    source_info.setdefault("duration_seconds", audio_duration)
    Log.info("    %s of audio" % fmt_ts(audio_duration))

    def run_asr():
        if args.engine == "openai":
            return transcribe_openai(audio, args, api_key=api_key)
        return transcribe_local(audio, args)

    diar = None
    if args.no_diarize:
        asr = run_asr()
    elif args.sequential:
        asr = run_asr()
        diar = diarize(audio, args)
    else:
        # Recognition is GPU/network bound and diarization is CPU bound, and the
        # two never touch each other's data - so overlap them. Both libraries
        # release the GIL inside their C++ inference loops.
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(diarize, audio, args, False)
            try:
                asr = run_asr()
            except BaseException:
                pending.cancel()
                raise
            diar = pending.result()

    if not asr["segments"]:
        Log.warn("no speech was recognised in this file")
    if diar:
        Log.info("    %d speaker(s), %d turn(s)" % (diar["num_speakers"], len(diar["turns"])))

    pieces = attach_speakers(asr["segments"], diar["turns"] if diar else [])
    if args.format == "turns":
        pieces = merge_turns(pieces)
    if names:
        valid = rename_speakers(pieces, names)
        for missing in sorted(set(names) - set(valid)):
            Log.warn("--speaker-names: no Speaker %d in this transcript" % (missing + 1))
        names = valid
    doc = build_document(args, source_info, asr, diar, pieces,
                         audio_duration, time.time() - wall0, names)

    out_path.write_text(
        json.dumps(doc, ensure_ascii=False, indent=args.indent or None),
        encoding="utf-8",
    )
    stats = doc["metadata"]["stats"]
    Log.step("Wrote %s" % out_path)
    Log.info("    %d segments, %d speakers, %.1fx realtime" % (
        stats["segment_count"], stats["speaker_count"], stats["realtime_factor"] or 0.0))

    if args.txt:
        txt_path = Path(args.txt).expanduser()
        txt_path.parent.mkdir(parents=True, exist_ok=True)
        write_transcript_txt(doc, txt_path)
        Log.step("Wrote %s" % txt_path)

    if args.cleanup:
        Log.step("Cleanup (%s)" % args.cleanup)
        cleanup.run(args, args.model_dir, args.cleanup, args.dry_run)

    return doc


def preload_onnxruntime() -> None:
    """Load the onnxruntime package's DLL before sherpa-onnx can load its own.

    The PyPI sherpa-onnx wheel bundles an older onnxruntime.dll (1.17). Windows
    keeps whichever onnxruntime.dll is loaded first, so if diarization starts
    first, faster-whisper's VAD later gets the 1.17 DLL and aborts the process
    ("requested API version [28] is not available"). Loading the newer runtime
    first is safe for both: it still serves the older API sherpa asks for.
    """
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        pass


def options(**overrides) -> argparse.Namespace:
    """This CLI's defaults as a Namespace, with *overrides* applied."""
    args = build_parser().parse_args([])
    for key, value in overrides.items():
        if not hasattr(args, key):
            raise TypeError("unknown transcriber option: %s" % key)
        setattr(args, key, value)
    args.model_dir = Path(args.model_dir).expanduser()
    return args


def transcribe_file(src: Path, out_path: Path, txt_path: Path | None = None,
                    speaker_names: str | None = None, api_key: str | None = None, **overrides) -> dict:
    """Library entry point: the same pipeline as ``--input``.

    *api_key* is the OpenAI key for engine="openai"; it is passed down, never
    put on *args*, so it cannot end up in anything that prints them."""
    load_env()
    args = options(input=str(src), output=str(out_path),
                   txt=str(txt_path) if txt_path else None, **overrides)
    return run_transcription(args, src, out_path, parse_speaker_names(speaker_names), api_key=api_key)


def reshape_file(src_json: Path, out_path: Path, txt_path: Path | None = None,
                 to_turns: bool = False, speaker_names: str | None = None) -> dict:
    """Library entry point for ``--from-json``: re-shape a finished run, no audio work."""
    names = parse_speaker_names(speaker_names)
    src_doc = json.loads(Path(src_json).read_text(encoding="utf-8"))
    present = {s.get("speaker_id") for s in src_doc.get("segments") or []}
    for missing in sorted(k for k in names if k not in present):
        Log.warn("speaker names: no Speaker %d in this transcript" % (missing + 1))
    doc = reemit(src_doc, to_turns, names)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    if txt_path:
        write_transcript_txt(doc, txt_path)
    return doc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        sys.exit(130)
