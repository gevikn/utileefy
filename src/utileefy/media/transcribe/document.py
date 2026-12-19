"""Assemble the output JSON document and the plain-text transcript."""

from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path
from typing import Any

from . import SAMPLE_RATE, __version__
from .util import fmt_ts


def speaker_label(speaker_id: int | None, names: dict[int, str] | None = None) -> str:
    if speaker_id is None:
        return "Unknown"
    if names and speaker_id in names:
        return names[speaker_id]
    return "Speaker %d" % (speaker_id + 1)


def build_document(
    args,
    source_info: dict[str, Any],
    asr: dict[str, Any],
    diar: dict[str, Any] | None,
    pieces: list[dict[str, Any]],
    audio_duration: float,
    wall_seconds: float,
    names: dict[int, str] | None = None,
) -> dict[str, Any]:
    segments: list[dict[str, Any]] = []
    speaker_stats: dict[int | None, dict[str, float]] = {}
    word_count = 0
    diarized = diar is not None

    for i, p in enumerate(pieces):
        sid = p["speaker_id"]
        entry: dict[str, Any] = {"id": i}
        if diarized:
            entry["speaker"] = speaker_label(sid, names)
            entry["speaker_id"] = sid
        entry.update({
            "start": round(p["start"], 3),
            "end": round(p["end"], 3),
            "duration": round(p["end"] - p["start"], 3),
            "start_hms": fmt_ts(p["start"]),
            "end_hms": fmt_ts(p["end"]),
            "text": p["text"],
        })
        src = p.get("_src") or {}
        if src.get("avg_logprob") is not None:
            entry["avg_logprob"] = src["avg_logprob"]
        if src.get("no_speech_prob") is not None:
            entry["no_speech_prob"] = src["no_speech_prob"]
        if args.words and p.get("words"):
            entry["words"] = [
                {k: v for k, v in w.items() if v is not None} for w in p["words"]
            ]
        n_words = len(p.get("words") or []) or len(p["text"].split())
        word_count += n_words
        segments.append(entry)

        st = speaker_stats.setdefault(sid, {"seconds": 0.0, "segments": 0, "words": 0})
        st["seconds"] += p["end"] - p["start"]
        st["segments"] += 1
        st["words"] += n_words

    total_speech = sum(s["seconds"] for s in speaker_stats.values())
    share_base = total_speech or 1.0  # guard only the division, not the reported total
    speakers = (
        [
            {
                "speaker": speaker_label(sid, names),
                "speaker_id": sid,
                "speaking_seconds": round(st["seconds"], 3),
                "speaking_share": round(st["seconds"] / share_base, 4),
                "segment_count": int(st["segments"]),
                "word_count": int(st["words"]),
            }
            for sid, st in sorted(
                speaker_stats.items(), key=lambda kv: (kv[0] is None, kv[0])
            )
        ]
        if diarized
        else []
    )

    metadata: dict[str, Any] = {
        "tool": "transcriber",
        "version": __version__,
        "created_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "source": source_info,
        "audio": {
            "duration_seconds": round(audio_duration, 3),
            "duration_hms": fmt_ts(audio_duration),
            "sample_rate": SAMPLE_RATE,
            "channels": 1,
        },
        "transcription": {
            "engine": asr["engine"],
            "model": asr["model"],
            "device": asr["device"],
            "compute_type": asr["compute_type"],
            "task": args.task,
            "language": asr["language"],
            "language_probability": asr["language_probability"],
            "vad_filter": asr["vad_filter"],
            "batched": asr.get("batched", False),
            "beam_size": args.beam_size,
            "condition_on_previous_text": args.condition_on_previous_text,
            "elapsed_seconds": asr["elapsed_seconds"],
        },
        "diarization": (
            {
                "enabled": True,
                "segmentation_model": diar["segmentation_model"],
                "embedding_model": diar["embedding_model"],
                "provider": diar["provider"],
                "threads": diar["threads"],
                "window_shift_ratio": diar["window_shift_ratio"],
                "clustering": diar["clustering"],
                "min_duration_on": args.min_duration_on,
                "min_duration_off": args.min_duration_off,
                "num_speakers": diar["num_speakers"],
                "consolidation": diar.get("consolidation"),
                "speaker_names": {str(k): v for k, v in (names or {}).items()} or None,
                "turn_count": len(diar["turns"]),
                "elapsed_seconds": diar["elapsed_seconds"],
            }
            if diar
            else {"enabled": False}
        ),
        "stats": {
            "granularity": args.format,
            "segment_count": len(segments),
            "word_count": word_count,
            "speaker_count": len([s for s in speakers if s["speaker_id"] is not None]),
            "speech_seconds": round(total_speech, 3),
            "processing_seconds": round(wall_seconds, 2),
            "parallel_stages": (not args.sequential) and not args.no_diarize,
            "realtime_factor": (
                round(audio_duration / wall_seconds, 2) if wall_seconds > 0 else None
            ),
        },
    }

    doc: dict[str, Any] = {
        "metadata": metadata,
        "speakers": speakers,
        "segments": segments,
    }
    if args.include_full_text:
        doc["text"] = "\n".join(
            ("%s: %s" % (s["speaker"], s["text"])) if "speaker" in s else s["text"]
            for s in segments
        )
    return doc


def write_transcript_txt(doc: dict[str, Any], path: Path) -> None:
    """
    Plain-text transcript. Turn granularity is written as readable blocks with a
    blank line between speakers; segment granularity stays one line each so it
    can be grepped and diffed.
    """
    turns = doc["metadata"]["stats"].get("granularity") == "turns"
    blocks = []
    for s in doc["segments"]:
        who = s.get("speaker")
        if turns:
            head = "%s  [%s]" % (who, s["start_hms"][:8]) if who else "[%s]" % s["start_hms"][:8]
            blocks.append("%s\n%s" % (head, s["text"]))
        else:
            prefix = (who + ": ") if who else ""
            blocks.append("[%s - %s] %s%s" % (s["start_hms"], s["end_hms"], prefix, s["text"]))
    sep = "\n\n" if turns else "\n"
    path.write_text(sep.join(blocks) + "\n", encoding="utf-8")


def reemit(doc: dict[str, Any], to_turns: bool, names: dict[int, str] | None) -> dict[str, Any]:
    """
    Re-shape an existing output without re-transcribing.

    Speaker names are usually learned by reading the transcript, and re-running
    an hour of audio to attach them is absurd. This re-applies granularity and
    naming to a finished document, leaving the recognition metadata intact so
    the provenance of the text is still accurate.
    """
    segs = [dict(s) for s in doc.get("segments") or []]

    already_turns = doc["metadata"]["stats"].get("granularity") == "turns"
    if to_turns and not already_turns:
        merged: list[dict[str, Any]] = []
        for s in segs:
            if merged and merged[-1].get("speaker_id") == s.get("speaker_id"):
                prev = merged[-1]
                prev["end"] = s["end"]
                prev["end_hms"] = s["end_hms"]
                prev["duration"] = round(prev["end"] - prev["start"], 3)
                prev["text"] = (prev["text"] + " " + s["text"]).strip()
                if "words" in prev and "words" in s:
                    prev["words"] = prev["words"] + s["words"]
            else:
                merged.append(dict(s))
        segs = merged

    for i, s in enumerate(segs):
        s["id"] = i
        if names and s.get("speaker_id") in names:
            s["speaker"] = names[s["speaker_id"]]

    # Recompute the speaker roll-up from the (possibly merged) segments.
    stats: dict[Any, dict[str, float]] = {}
    for s in segs:
        sid = s.get("speaker_id")
        if sid is None:
            continue
        st = stats.setdefault(sid, {"seconds": 0.0, "segments": 0, "words": 0})
        st["seconds"] += s["end"] - s["start"]
        st["segments"] += 1
        st["words"] += len(s["text"].split())
    total = sum(v["seconds"] for v in stats.values()) or 1.0
    speakers = [
        {
            "speaker": speaker_label(sid, names),
            "speaker_id": sid,
            "speaking_seconds": round(v["seconds"], 3),
            "speaking_share": round(v["seconds"] / total, 4),
            "segment_count": int(v["segments"]),
            "word_count": int(v["words"]),
        }
        for sid, v in sorted(stats.items(), key=lambda kv: (kv[0] is None, kv[0]))
    ]

    out = dict(doc)
    out["segments"] = segs
    out["speakers"] = speakers
    md = json.loads(json.dumps(doc["metadata"]))   # deep copy
    md["stats"]["granularity"] = "turns" if (to_turns or already_turns) else "segments"
    md["stats"]["segment_count"] = len(segs)
    md["stats"]["speaker_count"] = len(speakers)
    if names:
        md.setdefault("diarization", {})["speaker_names"] = {
            str(k): v for k, v in names.items()}
    md["reemitted_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
    out["metadata"] = md
    if "text" in out:
        out["text"] = "\n".join(
            ("%s: %s" % (s["speaker"], s["text"])) if "speaker" in s else s["text"]
            for s in segs)
    return out
