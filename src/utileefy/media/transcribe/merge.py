"""
Attach diarization speakers to recognised text.

Whisper segments follow prosody, not turn-taking, so one segment can straddle a
hand-off. Everything here works at word granularity and re-splits, which keeps
the emitted start/end times honest.
"""

from __future__ import annotations

from typing import Any

# A pause longer than this inside a single Whisper segment means Whisper's word
# timings across it are unreliable: its word boundaries are attention-derived,
# not acoustic, and they drift over silence.
UNRELIABLE_GAP = 0.75


def join_words(words: list[dict[str, Any]]) -> str:
    """
    Rebuild text from word tokens. faster-whisper emits them space-prefixed
    (" jump"), the OpenAI API emits them bare ("jump"), so insert a separator
    only when neither side already has one.
    """
    out = ""
    for w in words:
        tok = w.get("word") or ""
        if out and not tok[:1].isspace() and not out[-1:].isspace():
            out += " "
        out += tok
    return out.strip()


def best_speaker(start: float, end: float, turns: list[dict[str, Any]]) -> int | None:
    """Speaker whose turns overlap [start, end] the most; nearest turn if none do."""
    best_spk, best_overlap = None, 0.0
    for t in turns:
        if t["end"] <= start:
            continue
        if t["start"] >= end:
            break
        ov = min(end, t["end"]) - max(start, t["start"])
        if ov > best_overlap:
            best_overlap, best_spk = ov, t["speaker"]
    if best_spk is not None:
        return best_spk

    mid = (start + end) / 2.0
    nearest, best_dist = None, float("inf")
    for t in turns:
        dist = 0.0 if t["start"] <= mid <= t["end"] else min(
            abs(t["start"] - mid), abs(t["end"] - mid))
        if dist < best_dist:
            best_dist, nearest = dist, t["speaker"]
    # Only borrow a label from a turn that is plausibly the same utterance.
    return nearest if best_dist <= 2.0 else None


def _runs(labels: list[int | None]) -> list[tuple[int, int]]:
    """Contiguous [start, end) index ranges of equal labels."""
    out: list[tuple[int, int]] = []
    i = 0
    while i < len(labels):
        j = i + 1
        while j < len(labels) and labels[j] == labels[i]:
            j += 1
        out.append((i, j))
        i = j
    return out


def _smooth(labels: list[int | None], words: list[dict[str, Any]]) -> list[int | None]:
    """
    Collapse 1-2 word speaker flickers wedged between two runs of the same
    speaker. Diarization boundaries are ~100 ms granular, so a very short flip
    is usually bleed at a turn boundary rather than a real interjection.
    """
    out = list(labels)
    runs = _runs(out)
    for idx in range(1, len(runs) - 1):
        i, j = runs[idx]
        prev_lbl = out[runs[idx - 1][0]]
        next_lbl = out[runs[idx + 1][0]]
        span = words[j - 1]["end"] - words[i]["start"]
        if j - i <= 2 and prev_lbl is not None and prev_lbl == next_lbl and span < 1.0:
            for k in range(i, j):
                out[k] = prev_lbl
    return out


def _absorb_edges(labels: list[int | None], words: list[dict[str, Any]]) -> list[int | None]:
    """
    Pull a short run of words at the start/end of an ASR segment onto its
    neighbour's speaker when a long pause separates them.

    Whisper segments follow sentences, so its first word often gets stamped back
    into the previous speaker's silence ("That's" | ... | "a big jump"). The
    diarization label for such a word describes the pause, not the word.
    """
    runs = _runs(labels)
    if len(runs) < 2:
        return labels
    out = list(labels)

    i, j = runs[0]
    if j - i <= 2 and words[j]["start"] - words[j - 1]["end"] >= UNRELIABLE_GAP:
        for k in range(i, j):
            out[k] = labels[j]

    i, j = runs[-1]
    if j - i <= 2 and words[i]["start"] - words[i - 1]["end"] >= UNRELIABLE_GAP:
        for k in range(i, j):
            out[k] = labels[i - 1]
    return out


def attach_speakers(
    asr_segments: list[dict[str, Any]],
    turns: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Split each ASR segment at speaker changes and label the pieces."""
    out: list[dict[str, Any]] = []
    carried: int | None = None

    for seg in asr_segments:
        words = seg.get("words") or []
        if not words:
            spk = best_speaker(seg["start"], seg["end"], turns) if turns else None
            if spk is None:
                spk = carried
            else:
                carried = spk
            out.append({
                "start": seg["start"], "end": seg["end"], "text": seg["text"],
                "speaker_id": spk, "words": [], "_src": seg,
            })
            continue

        labels: list[int | None] = (
            [best_speaker(w["start"], w["end"], turns) for w in words]
            if turns else [None] * len(words)
        )
        labels = _absorb_edges(_smooth(labels, words), words)
        # Fill gaps: a word with no overlapping turn inherits its neighbours.
        for i, lbl in enumerate(labels):
            if lbl is None:
                back = next((labels[k] for k in range(i - 1, -1, -1)
                             if labels[k] is not None), None)
                fwd = next((labels[k] for k in range(i + 1, len(labels))
                            if labels[k] is not None), None)
                labels[i] = back if back is not None else (fwd if fwd is not None else carried)

        start_i = 0
        for i in range(1, len(words) + 1):
            if i < len(words) and labels[i] == labels[start_i]:
                continue
            group = words[start_i:i]
            # An unsplit segment keeps the recogniser's own text, which carries
            # punctuation and spacing that the word tokens may not.
            whole = start_i == 0 and i == len(words)
            text = seg["text"] if whole and seg.get("text") else join_words(group)
            if text:
                out.append({
                    "start": group[0]["start"],
                    "end": group[-1]["end"],
                    "text": text,
                    "speaker_id": labels[start_i],
                    "words": group,
                    "_src": seg,
                })
                carried = labels[start_i] if labels[start_i] is not None else carried
            start_i = i

    # Re-join pieces cut out of the same ASR segment that ended up on the same
    # speaker: the split was only ever justified by a speaker change.
    merged: list[dict[str, Any]] = []
    for piece in out:
        if (
            merged
            and merged[-1]["speaker_id"] == piece["speaker_id"]
            and merged[-1]["_src"] is piece["_src"]
        ):
            prev = merged[-1]
            prev["end"] = piece["end"]
            prev["text"] = (prev["text"] + " " + piece["text"]).strip()
            prev["words"] = prev["words"] + piece["words"]
        else:
            merged.append(dict(piece))
    return merged


def merge_turns(pieces: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Collapse consecutive same-speaker pieces into one turn.

    attach_speakers() only re-joins pieces cut from the same ASR segment. This
    goes further and joins across segments, which is the granularity you want
    for reading or for feeding an analysis model: one entry per time someone
    speaks, rather than one per prosodic phrase.
    """
    turns: list[dict[str, Any]] = []
    for p in pieces:
        if turns and turns[-1]["speaker_id"] == p["speaker_id"]:
            prev = turns[-1]
            prev["end"] = p["end"]
            prev["text"] = (prev["text"] + " " + p["text"]).strip()
            prev["words"] = prev["words"] + p["words"]
        else:
            turns.append(dict(p))
    return turns


def rename_speakers(
    pieces: list[dict[str, Any]],
    mapping: dict[int, str],
) -> dict[int, str]:
    """
    Validate a {speaker_id: name} mapping against the speakers actually present.

    Returns the mapping filtered to ids that exist, so a typo produces a warning
    rather than a silently ignored rename.
    """
    present = {p["speaker_id"] for p in pieces if p["speaker_id"] is not None}
    return {k: v for k, v in mapping.items() if k in present}
