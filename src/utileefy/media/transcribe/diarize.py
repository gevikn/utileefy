"""Speaker diarization via sherpa-onnx (pyannote segmentation + speaker embeddings)."""

from __future__ import annotations

import os
import time
from typing import Any

from .models import (
    EMBEDDING_MODELS,
    SEGMENTATION_MODEL,
    ensure_embedding_model,
    ensure_segmentation_model,
)
from .util import Log


def consolidate(
    turns: list[dict[str, Any]],
    min_share: float,
    max_speakers: int = 0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Fold negligible clusters into their neighbours.

    Automatic speaker-count inference reliably finds the real speakers and then
    shatters them: a 2-person call produced 34 clusters, of which the top 3 held
    92% of the speech and the rest were 1-2 turn slivers. Those slivers are
    almost always fragments of an adjacent speaker's turn, so reassigning each to
    whichever surviving cluster is nearest in time recovers most of the damage.

    Returns the rewritten turns plus a report of what changed.
    """
    if not turns:
        return turns, {"applied": False, "raw_speakers": 0, "kept": 0, "dropped": 0}

    share: dict[int, float] = {}
    for t in turns:
        share[t["speaker"]] = share.get(t["speaker"], 0.0) + (t["end"] - t["start"])
    total = sum(share.values()) or 1.0
    ranked = sorted(share, key=lambda k: -share[k])

    keep = [s for s in ranked if share[s] / total >= min_share]
    if max_speakers > 0:
        keep = keep[:max_speakers]
    if not keep:                       # pathological: keep the largest
        keep = ranked[:1]
    keep_set = set(keep)
    if keep_set == set(ranked):
        return turns, {"applied": False, "raw_speakers": len(ranked),
                       "kept": len(ranked), "dropped": 0}

    # Reassign each dropped turn to the nearest surviving turn in time.
    survivors = [t for t in turns if t["speaker"] in keep_set]
    out: list[dict[str, Any]] = []
    for t in turns:
        if t["speaker"] in keep_set:
            out.append(dict(t))
            continue
        mid = (t["start"] + t["end"]) / 2.0
        best, best_dist = None, float("inf")
        for s in survivors:
            dist = 0.0 if s["start"] <= mid <= s["end"] else min(
                abs(s["start"] - mid), abs(s["end"] - mid))
            if dist < best_dist:
                best_dist, best = dist, s["speaker"]
        out.append({**t, "speaker": best if best is not None else keep[0]})

    # Renumber survivors contiguously so labels stay 1..N.
    remap = {old: i for i, old in enumerate(
        sorted({t["speaker"] for t in out}, key=lambda k: -share.get(k, 0.0)))}
    for t in out:
        t["speaker"] = remap[t["speaker"]]

    return out, {
        "applied": True,
        "raw_speakers": len(ranked),
        "kept": len(keep_set),
        "dropped": len(ranked) - len(keep_set),
        "min_share": min_share,
        "max_speakers": max_speakers or None,
    }


def diarize(audio, args, show_progress: bool = True) -> dict[str, Any]:
    import sherpa_onnx

    cache = args.model_dir
    Log.step("Diarizing speakers")
    seg_model = ensure_segmentation_model(cache)
    emb_model = ensure_embedding_model(cache, args.embedding_model)

    # Diarization does not scale with threads - the cost is single-threaded
    # clustering, not ONNX inference - so a small cap is deliberate.
    threads = args.diar_threads or min(8, os.cpu_count() or 4)

    # CPU by default even when a GPU is present: the CUDA execution provider
    # measured no faster for the same reason, and it adds a hard dependency on
    # extra CUDA libraries that can fail to initialise. cuda stays opt-in.
    provider = "cpu" if args.diar_provider == "auto" else args.diar_provider

    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=str(seg_model),
                window_shift_ratio=args.window_shift_ratio,
            ),
            num_threads=threads,
            provider=provider,
        ),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(emb_model),
            num_threads=threads,
            provider=provider,
        ),
        clustering=sherpa_onnx.FastClusteringConfig(
            num_clusters=args.num_speakers if args.num_speakers > 0 else -1,
            threshold=args.cluster_threshold,
        ),
        min_duration_on=args.min_duration_on,
        min_duration_off=args.min_duration_off,
    )
    if not config.validate():
        raise SystemExit("diarization config failed validation (bad model files?)")

    try:
        sd = sherpa_onnx.OfflineSpeakerDiarization(config)
    except Exception as exc:
        if provider == "cpu":
            raise
        Log.warn("diarization provider '%s' failed (%s); falling back to cpu" % (provider, exc))
        provider = "cpu"
        config.segmentation.provider = "cpu"
        config.embedding.provider = "cpu"
        sd = sherpa_onnx.OfflineSpeakerDiarization(config)

    t0 = time.time()
    state = {"last": -1.0}

    def progress(done: int, total: int) -> int:
        if show_progress and total:
            now = time.time()
            if now - state["last"] > 0.25 or done >= total:
                state["last"] = now
                Log.progress("    %5.1f%%" % (100.0 * done / total))
        return 0

    result = sd.process(audio, callback=progress)
    if show_progress:
        Log.end_progress()

    turns = [
        {"start": float(s.start), "end": float(s.end), "speaker": int(s.speaker)}
        for s in result.sort_by_start_time()
    ]

    # Only meaningful when the count was inferred; a fixed count is exact already.
    report = {"applied": False, "raw_speakers": int(result.num_speakers)}
    if args.num_speakers <= 0:
        turns, report = consolidate(turns, args.min_speaker_share, args.max_speakers)
        if report["applied"]:
            Log.warn(
                "auto speaker-count inferred %d clusters; folded %d negligible one(s) "
                "into their neighbours, leaving %d. Pass --num-speakers if you know "
                "the real count - it is far more reliable."
                % (report["raw_speakers"], report["dropped"], report["kept"]))
        elif report["raw_speakers"] > 8:
            Log.warn(
                "auto speaker-count inferred %d speakers. If that looks wrong, pass "
                "--num-speakers N; inference is unreliable on real meeting audio."
                % report["raw_speakers"])

    n_speakers = len({t["speaker"] for t in turns}) if turns else 0
    return {
        "turns": turns,
        "num_speakers": n_speakers,
        "consolidation": report,
        "segmentation_model": SEGMENTATION_MODEL["name"],
        "embedding_model": EMBEDDING_MODELS.get(args.embedding_model, args.embedding_model),
        "provider": provider,
        "threads": threads,
        "window_shift_ratio": args.window_shift_ratio,
        "clustering": (
            {"mode": "fixed", "num_speakers": args.num_speakers}
            if args.num_speakers > 0
            else {"mode": "auto", "threshold": args.cluster_threshold}
        ),
        "elapsed_seconds": round(time.time() - t0, 2),
    }
