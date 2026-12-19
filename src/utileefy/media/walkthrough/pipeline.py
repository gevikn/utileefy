"""Find, grab, check and retry within an image budget, then write each moment up.

Every image sent to the model, for a check or a write-up, is spent from one
``Budget``; the run stops sending images when it is used up and never goes
over. Quotes are always the transcript's own words, built from the lines a
moment cites.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from utileefy import progress
from utileefy.media.frames import for_model, grab, video_duration
from utileefy.media.vision import Line, Moment, Verdict, Vision, WriteUp

from .budget import Budget

NOT_MATCHING = "The picture may not match what was said."
NO_PICTURES = "No stills: the image limit was reached before this moment."
NO_GRAB = "No stills: they could not be taken from the video."
MAX_KEEP = 3  # stills shown per entry
DURATION_SLACK = 5.0  # seconds a transcript may differ from the video before a warning


@dataclass
class Entry:
    moment: Moment
    quote: str
    quote_start: float
    stills: list[Path]
    ok: bool
    writeup: WriteUp | None
    note: str


@dataclass
class Walkthrough:
    entries: list[Entry]
    summary: str
    warnings: list[str]
    no_pictures: int  # every moment without a still, whatever the cause
    images_sent: int
    duration: float
    speakers: list[str]
    over_cap: int = 0  # of no_pictures, those the image limit left out; the rest could not be taken


@dataclass
class _Track:
    """One moment on its way through the checks."""
    moment: Moment  # with the range being looked at now
    quote: str
    quote_start: float
    planned: int  # stills per look
    tried: bool = False  # had stills shown at least once
    ok: bool = False
    done: bool = False  # nothing more to try (ok, or a check failed)
    chosen: list[Path] = field(default_factory=list)
    chosen_moment: Moment | None = None
    reason: str = ""


def _clock(t: float) -> str:
    s = round(t)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _lines(transcript: dict) -> list[Line]:
    out = []
    for i, seg in enumerate(transcript.get("segments") or []):
        sid = seg.get("id")
        out.append(Line(
            id=int(sid) if sid is not None else i,
            start=float(seg.get("start") or 0.0),
            end=float(seg.get("end") or 0.0),
            speaker=str(seg.get("speaker") or ""),
            text=str(seg.get("text") or "").strip(),
        ))
    return out


def _transcript_duration(transcript: dict) -> float | None:
    meta = transcript.get("metadata") or {}
    for part in ("audio", "source"):
        value = (meta.get(part) or {}).get("duration_seconds")
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                pass
    return None


def _speakers(transcript: dict, lines: list[Line]) -> list[str]:
    names: list[str] = []
    for sp in transcript.get("speakers") or []:
        name = sp.get("speaker") if isinstance(sp, dict) else sp
        if name and str(name) not in names:
            names.append(str(name))
    for ln in lines:
        if ln.speaker and ln.speaker not in names:
            names.append(ln.speaker)
    return names


def quote_for(moment: Moment, lines: dict[int, Line]) -> tuple[str, float]:
    """The cited lines' words, verbatim and joined, and the first line's start."""
    cited = [lines[i] for i in moment.line_ids]
    return " ".join(ln.text.strip() for ln in cited), cited[0].start


def _clamp(start: float | None, end: float | None, fallback: Moment, duration: float) -> tuple[float, float]:
    s = fallback.start if start is None else float(start)
    e = fallback.end if end is None else float(end)
    s, e = min(max(s, 0.0), duration), min(max(e, 0.0), duration)
    return (e, s) if e < s else (s, e)


def _times(start: float, end: float, n: int, duration: float) -> list[float]:
    """n stills spread over [start, end], both ends included; one is the middle."""
    if n <= 0:
        return []
    if n == 1:
        raw = [(start + end) / 2]
    else:
        step = (end - start) / (n - 1)
        raw = [start + i * step for i in range(n)]
    out: list[float] = []
    for t in raw:
        t = round(min(max(t, 0.0), duration), 1)
        if t not in out:
            out.append(t)
    return out


class _Stills:
    """Grabs stills into one folder; identical pictures are kept once and shared."""

    def __init__(self, video: Path, folder: Path, warn: Callable[[str], None]):
        self.video, self.folder, self.warn = video, folder, warn
        self._by_hash: dict[str, Path] = {}

    def take(self, times: list[float]) -> list[Path]:
        if not times:
            return []
        try:
            paths = grab(self.video, times, self.folder)
        except RuntimeError as e:
            self.warn(f"Could not grab stills at {', '.join(_clock(t) for t in times)}: {e}")
            return []
        out: list[Path] = []
        for p in paths:
            same = self._by_hash.setdefault(hashlib.sha1(p.read_bytes()).hexdigest(), p)
            if same != p:
                p.unlink(missing_ok=True)
            if same not in out:
                out.append(same)
        return out


def run_walkthrough(
    video: Path,
    transcript: dict,
    out_dir: Path,
    vision: Vision,
    focus: str = "",
    cap: int = 150,
    rounds: int = 2,
    report: Callable[[str, str], None] = progress.report,
) -> Walkthrough:
    warnings: list[str] = []

    def warn(text: str) -> None:
        warnings.append(text)
        report("warn", text)

    duration = video_duration(video)
    lines = _lines(transcript)
    by_id = {ln.id: ln for ln in lines}
    heard = _transcript_duration(transcript)
    if heard is not None and abs(heard - duration) > DURATION_SLACK:
        warn(f"The transcript's length ({_clock(heard)}) doesn't match the video's "
             f"({_clock(duration)}); is it the transcript of this video?")

    budget = Budget(cap)
    stills = _Stills(video, Path(out_dir) / "frames", warn)

    # 1. Find the moments --------------------------------------------------------
    report("step", "Finding the moments")
    found = vision.find_moments(lines, focus, cap, duration) if lines else []
    tracks: list[_Track] = []
    for m in found:
        unknown = [i for i in m.line_ids if i not in by_id]
        if not m.line_ids or unknown:
            what = ", ".join(str(i) for i in unknown) if unknown else "none"
            warn(f"Left out a moment ({m.summary or m.type}) citing transcript line(s) "
                 f"that aren't in the transcript: {what}")
            continue
        start, end = _clamp(m.start, m.end, m, duration)
        m = replace(m, start=start, end=end)
        quote, quote_start = quote_for(m, by_id)
        tracks.append(_Track(m, quote, quote_start, 0))
    tracks.sort(key=lambda tr: (tr.quote_start, tr.moment.start))

    # More moments with pictures beats write-up images: hold one image per
    # moment back for its write-up only when the cap covers two per moment.
    write_reserve = len(tracks) if budget.left >= 2 * len(tracks) else 0
    for tr, n in zip(tracks, _share(budget.left - write_reserve, [max(1, tr.moment.stills) for tr in tracks])):
        tr.planned = n

    def shoot(tr: _Track, n: int) -> list[Path]:
        return stills.take(_times(tr.moment.start, tr.moment.end, n, duration))

    def check(tr: _Track, shown: list[Path]) -> None:
        shown = shown[:budget.spend(len(shown))]
        if not shown:
            return
        tr.tried = True
        try:
            verdict = vision.check(tr.moment, tr.quote, [for_model(p) for p in shown])
        except RuntimeError as e:
            warn(f"Could not check the stills for {_clock(tr.quote_start)}: {e}")
            if not tr.chosen:
                tr.chosen, tr.chosen_moment = shown[:MAX_KEEP], tr.moment
            tr.done = True
            return
        _apply(tr, verdict, shown, duration)

    # 2. Grab and check ----------------------------------------------------------
    first = [tr for tr in tracks if tr.planned > 0]
    if first:
        count = len({t for tr in first for t in _times(tr.moment.start, tr.moment.end, tr.planned, duration)})
        report("step", f"Grabbing {_plural(count, 'still')}")
        shots = [shoot(tr, tr.planned) for tr in first]
        report("step", f"Checking {_plural(len(first), 'moment')}")
        for tr, shown in zip(first, shots):
            check(tr, shown)

    # 3. Look again, earliest first, within what's left -------------------------
    for k in range(1, max(0, rounds) + 1):
        pending = [tr for tr in tracks if tr.tried and not tr.done]
        if not pending:
            break
        reserve = sum(1 for tr in tracks if tr.tried) if write_reserve else 0
        spare = budget.left - reserve
        batch: list[tuple[_Track, int]] = []
        for tr in pending:
            n = min(tr.planned, spare)
            if n <= 0:
                break
            batch.append((tr, n))
            spare -= n
        if not batch:
            report("info", "The image limit was reached; not looking again.")
            break
        report("step", f"Looking again at {_plural(len(batch), 'moment')} (round {k} of {rounds})")
        shots = [shoot(tr, n) for tr, n in batch]
        for (tr, _), shown in zip(batch, shots):
            check(tr, shown)

    # 4. Write up ----------------------------------------------------------------
    if tracks:
        report("step", "Writing up")
    # Write-ups share what's left: one image each first, earliest first.
    write_images = _share(budget.left, [len(tr.chosen) for tr in tracks])
    entries: list[Entry] = []
    for tr, allowed in zip(tracks, write_images):
        moment = tr.chosen_moment or tr.moment
        if not tr.tried:
            note = NO_PICTURES if tr.planned == 0 else NO_GRAB
            notes = "There are no stills for this moment."
        elif tr.ok:
            note, notes = "", tr.reason
        else:
            note = NOT_MATCHING
            notes = "The stills may not show what was said" + (f": {tr.reason}" if tr.reason else ".")
        sent = tr.chosen[:budget.spend(allowed)]
        try:
            writeup = vision.write_up(moment, tr.quote, [for_model(p) for p in sent], notes,
                                      said_at=tr.quote_start)
        except RuntimeError as e:
            warn(f"Could not write up the moment at {_clock(tr.quote_start)}: {e}")
            writeup = None
        entries.append(Entry(moment, tr.quote, tr.quote_start, list(tr.chosen), tr.ok, writeup, note))

    summary = ""
    if entries:
        try:
            summary = vision.summarize([e.moment for e in entries], [e.writeup for e in entries if e.writeup])
        except RuntimeError as e:
            warn(f"Could not write the summary: {e}")

    no_pictures = sum(1 for e in entries if not e.stills)
    over_cap = sum(1 for tr in tracks if tr.planned == 0)
    if over_cap:
        warn(f"{_plural(over_cap, 'moment')} left without pictures: the image limit "
             f"({cap}) was reached. They are listed all the same.")
    if no_pictures - over_cap:
        warn(f"{_plural(no_pictures - over_cap, 'moment')} left without pictures: the stills "
             f"could not be taken or checked. They are listed all the same.")
    return Walkthrough(entries, summary, warnings, no_pictures, budget.spent, duration,
                       _speakers(transcript, lines), over_cap=over_cap)


def _share(total: int, asks: list[int]) -> list[int]:
    """Budget.plan_first_pass by position: one each in order, then more up to each ask.

    An ask of 0 gets nothing. Keyed by position so duplicate moment ids can't collide.
    """
    wanting = [i for i, a in enumerate(asks) if a > 0]
    stand_ins = [Moment(i, "", "", [], "", 0.0, 0.0, asks[i]) for i in wanting]
    plan = Budget(max(0, total)).plan_first_pass(stand_ins)
    return [plan.get(i, 0) for i in range(len(asks))]


def _apply(tr: _Track, verdict: Verdict, shown: list[Path], duration: float) -> None:
    keep = sorted({i for i in verdict.keep if 0 <= i < len(shown)})[:MAX_KEEP]
    tr.reason = verdict.reason
    if verdict.ok:
        tr.ok = tr.done = True
        tr.chosen = [shown[i] for i in keep] if keep else shown[:MAX_KEEP]
        tr.chosen_moment = tr.moment
        return
    # Not yet: remember the best so far, then move to the range the model asked for.
    if keep:
        tr.chosen, tr.chosen_moment = [shown[i] for i in keep], tr.moment
    elif not tr.chosen:
        tr.chosen, tr.chosen_moment = shown[:MAX_KEEP], tr.moment
    start, end = _clamp(verdict.start, verdict.end, tr.moment, duration)
    tr.moment = replace(tr.moment, start=start, end=end)
