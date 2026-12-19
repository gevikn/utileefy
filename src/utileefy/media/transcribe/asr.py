"""Speech recognition backends: local faster-whisper, or the OpenAI API."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import Any

from . import SAMPLE_RATE
from .audio import encode_wav
from .util import Log, fmt_ts

# Whisper's VAD settings. speech_pad keeps a little context either side of a
# detected run so words at the edges are not clipped.
VAD_PARAMETERS = {
    "threshold": 0.5,
    "min_speech_duration_ms": 0,
    "min_silence_duration_ms": 500,
    "speech_pad_ms": 200,
}


def pick_device(requested: str) -> str:
    if requested != "auto":
        return requested
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda"
    except Exception:
        pass
    return "cpu"


def _load_model(args, device: str, compute_type: str):
    from faster_whisper import WhisperModel

    return WhisperModel(
        args.model,
        device=device,
        compute_type=compute_type,
        download_root=str(args.model_dir / "whisper"),
        cpu_threads=os.cpu_count() or 4,
    )


def transcribe_local(audio, args) -> dict[str, Any]:
    device = pick_device(args.device)
    compute_type = args.compute_type
    if compute_type == "auto":
        compute_type = "float16" if device == "cuda" else "int8"

    Log.step("Loading Whisper model '%s' (%s / %s)" % (args.model, device, compute_type))
    try:
        model = _load_model(args, device, compute_type)
    except Exception as exc:
        if device != "cuda":
            raise
        Log.warn("CUDA init failed (%s); falling back to CPU" % exc)
        device, compute_type = "cpu", "int8"
        model = _load_model(args, device, compute_type)

    Log.step("Transcribing (beam=%d, vad=%s%s)" % (
        args.beam_size, not args.no_vad,
        ", batched x%d" % args.batch_size if args.batched else ""))

    t0 = time.time()
    engine = model
    extra: dict[str, Any] = {"hallucination_silence_threshold": None if args.no_vad else 2.0}
    if args.batched:
        # ~3x faster, but it decodes VAD chunks independently: measured a few
        # points less accurate than sequential decoding on conversational audio.
        from faster_whisper import BatchedInferencePipeline

        engine = BatchedInferencePipeline(model=model)
        extra = {"batch_size": args.batch_size}

    segments_iter, info = engine.transcribe(
        audio,
        language=args.language,
        task=args.task,
        beam_size=args.beam_size,
        best_of=args.beam_size,
        temperature=[0.0, 0.2, 0.4, 0.6, 0.8, 1.0],
        # Carrying context forward improves punctuation but measurably increases
        # fabricated text on long media, so it stays off unless asked for.
        condition_on_previous_text=args.condition_on_previous_text,
        compression_ratio_threshold=2.4,
        log_prob_threshold=-1.0,
        no_speech_threshold=0.6,
        word_timestamps=True,
        vad_filter=not args.no_vad,
        vad_parameters=None if args.no_vad else VAD_PARAMETERS,
        initial_prompt=args.initial_prompt,
        **extra,
    )

    segments: list[dict[str, Any]] = []
    total = float(getattr(info, "duration", 0.0) or 0.0)
    for seg in segments_iter:
        words = [
            {
                "word": w.word,
                "start": round(float(w.start), 3),
                "end": round(float(w.end), 3),
                "probability": round(float(w.probability), 4),
            }
            for w in (seg.words or [])
        ]
        segments.append({
            "start": float(seg.start),
            "end": float(seg.end),
            "text": (seg.text or "").strip(),
            "words": words,
            "avg_logprob": round(float(seg.avg_logprob), 4),
            "no_speech_prob": round(float(seg.no_speech_prob), 4),
            "compression_ratio": round(float(seg.compression_ratio), 4),
        })
        if total:
            Log.progress("    %5.1f%%  [%s] %s" % (
                min(100.0, 100.0 * seg.end / total),
                fmt_ts(seg.start), (seg.text or "").strip()[:70]))
    Log.end_progress()

    return {
        "segments": segments,
        "engine": "faster-whisper",
        "model": args.model,
        "device": device,
        "compute_type": compute_type,
        "language": info.language,
        "language_probability": round(float(info.language_probability or 0.0), 4),
        "vad_filter": not args.no_vad,
        "batched": args.batched,
        "elapsed_seconds": round(time.time() - t0, 2),
    }


def split_points(audio, max_seconds: float):
    """
    Chunk boundaries for long audio, nudged to the quietest 100 ms window within
    +/-8 s of each ideal cut so we do not slice through a word.
    """
    import numpy as np

    n = audio.shape[0]
    chunk = int(max_seconds * SAMPLE_RATE)
    if n <= chunk:
        return [(0, n)]

    search = 8 * SAMPLE_RATE
    win = SAMPLE_RATE // 10
    bounds = [0]
    pos = chunk
    while pos < n:
        lo = max(bounds[-1] + SAMPLE_RATE, pos - search)
        hi = min(n - SAMPLE_RATE, pos + search)
        cut = pos
        if hi > lo + win:
            region = np.abs(audio[lo:hi])
            # Mean absolute amplitude per 100 ms window via cumulative sum.
            csum = np.concatenate(([0.0], np.cumsum(region, dtype=np.float64)))
            energy = csum[win:] - csum[:-win]
            cut = lo + int(np.argmin(energy)) + win // 2
        bounds.append(cut)
        pos = cut + chunk
    bounds.append(n)
    return [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]


def transcribe_openai(audio, args, api_key: str | None = None) -> dict[str, Any]:
    """*api_key* is the run's OpenAI key; without one, the current run's (utileefy.runctx),
    which outside a web run is OPENAI_API_KEY."""
    try:
        from openai import OpenAI
    except ImportError:
        raise SystemExit("--engine openai requires the openai package: pip install openai")

    if not api_key:
        from utileefy import runctx

        api_key = runctx.openai_key()
    if not api_key:
        raise SystemExit("No OpenAI key: add yours on Settings, or set OPENAI_API_KEY (in .env or the environment).")

    client = OpenAI(api_key=api_key)
    chunks = split_points(audio, args.openai_chunk_seconds)
    Log.step("Transcribing via OpenAI '%s' (%d chunk(s))" % (args.openai_model, len(chunks)))

    t0 = time.time()
    segments: list[dict[str, Any]] = []
    language = args.language
    with tempfile.TemporaryDirectory() as td:
        for idx, (lo, hi) in enumerate(chunks):
            offset = lo / SAMPLE_RATE
            wav = Path(td) / ("chunk_%03d.wav" % idx)
            encode_wav(audio[lo:hi], wav)
            kwargs: dict[str, Any] = {
                "model": args.openai_model,
                "response_format": "verbose_json",
                "timestamp_granularities": ["segment", "word"],
            }
            if args.language:
                kwargs["language"] = args.language
            if args.initial_prompt:
                kwargs["prompt"] = args.initial_prompt
            with open(wav, "rb") as fh:
                resp = client.audio.transcriptions.create(file=fh, **kwargs)

            data = resp.model_dump() if hasattr(resp, "model_dump") else dict(resp)
            language = language or data.get("language")
            words_all = data.get("words") or []
            api_segments = data.get("segments") or []
            if not api_segments and data.get("text"):
                api_segments = [{
                    "start": 0.0,
                    "end": (hi - lo) / SAMPLE_RATE,
                    "text": data["text"],
                }]

            for seg in api_segments:
                s = float(seg.get("start", 0.0)) + offset
                e = float(seg.get("end", 0.0)) + offset
                words = [
                    {
                        "word": w.get("word", ""),
                        "start": round(float(w.get("start", 0.0)) + offset, 3),
                        "end": round(float(w.get("end", 0.0)) + offset, 3),
                        "probability": None,
                    }
                    for w in words_all
                    if s - 0.001 <= float(w.get("start", 0.0)) + offset <= e + 0.001
                ]
                segments.append({
                    "start": s,
                    "end": e,
                    "text": (seg.get("text") or "").strip(),
                    "words": words,
                    "avg_logprob": seg.get("avg_logprob"),
                    "no_speech_prob": seg.get("no_speech_prob"),
                    "compression_ratio": seg.get("compression_ratio"),
                })
            Log.info("    chunk %d/%d done" % (idx + 1, len(chunks)))

    segments.sort(key=lambda s: s["start"])
    return {
        "segments": segments,
        "engine": "openai-api",
        "model": args.openai_model,
        "device": "remote",
        "compute_type": None,
        "language": language,
        "language_probability": None,
        "vad_filter": False,
        "batched": False,
        "elapsed_seconds": round(time.time() - t0, 2),
    }
