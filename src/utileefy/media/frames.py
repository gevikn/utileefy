"""Range parsing and timestamp planning for the "Frames from video" tool."""
from __future__ import annotations

import io
import math
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from utileefy.registry import MissingDependency

from .transcribe.audio import ffprobe_metadata, find_binary

_SPAN = re.compile(r"^([\d:.]+)\s*-\s*([\d:.]+)\s*(.*)$")
_OPT = re.compile(r"^(n|every)=(\S+)$")


def parse_time(text: str) -> float:
    """'90', '1:30.5' or '00:05:00' to seconds."""
    parts = text.strip().split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError(f"not a time: {text.strip()!r}")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        raise ValueError(f"not a time: {text.strip()!r}") from None
    if any(x < 0 for x in nums):
        raise ValueError(f"not a time: {text.strip()!r}")
    seconds = 0.0
    for x in nums:
        seconds = seconds * 60 + x
    return seconds


@dataclass(frozen=True)
class Range:
    start: float
    end: float
    n: int | None
    every: float | None
    label: str


def parse_ranges(text: str) -> list[Range]:
    ranges = []
    for chunk in re.split(r"[;\n]", text):
        label = chunk.strip()
        if label:
            ranges.append(_parse_one(label))
    return ranges


def _parse_one(label: str) -> Range:
    m = _SPAN.match(label)
    if not m:
        raise ValueError(f"{label}: expected START-END followed by n= or every=")
    try:
        start, end = parse_time(m.group(1)), parse_time(m.group(2))
    except ValueError as e:
        raise ValueError(f"{label}: {e}") from None
    n: int | None = None
    every: float | None = None
    for tok in m.group(3).split():
        om = _OPT.match(tok)
        if not om:
            raise ValueError(f"{label}: unrecognised {tok!r}; use n= or every=")
        key, val = om.groups()
        try:
            if key == "n":
                n = int(val)
            else:
                every = float(val)
        except ValueError:
            raise ValueError(f"{label}: {key}= needs a number, got {val!r}") from None
    if n is not None and every is not None:
        raise ValueError(f"{label}: give n= or every=, not both")
    if n is None and every is None:
        raise ValueError(f"{label}: give n= or every=")
    if n is not None and n < 1:
        raise ValueError(f"{label}: n= must be at least 1")
    if every is not None and not (math.isfinite(every) and every > 0):
        raise ValueError(f"{label}: every= must be a number of seconds greater than 0")
    if end < start:
        raise ValueError(f"{label}: the range ends before it starts")
    return Range(start, end, n, every, label)


def _clock(t: float) -> str:
    s = int(round(t))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def plan(ranges: list[Range], duration: float, cap: int) -> tuple[list[float], list[str]]:
    stamps: set[float] = set()
    notes: list[str] = []
    for r in ranges:
        if r.start > duration:
            raise ValueError(f"{r.label}: starts past the end of the video ({_clock(duration)})")
        end = r.end
        if end > duration:
            end = duration
            notes.append(
                f"{_clock(r.start)}-{_clock(r.end)} clipped to the video's end ({_clock(duration)})"
            )
        if r.n is not None:
            count = r.n
        else:
            count = int((end - r.start) / r.every + 1e-6) + 1
        if count > cap:
            raise ValueError(f"{r.label}: would take {count:,} stills; the limit is {cap}")
        if r.n is not None:
            if r.n == 1:
                times = [(r.start + end) / 2]
            else:
                step = (end - r.start) / (r.n - 1)
                times = [r.start + i * step for i in range(r.n)]
        else:
            times = [r.start + i * r.every for i in range(count)]
        stamps.update(round(t, 1) for t in times)
    if len(stamps) > cap:
        raise ValueError(f"would take {len(stamps):,} stills; the limit is {cap}")
    return sorted(stamps), notes


def frame_name(t: float) -> str:
    tenths = round(t * 10)
    h, rem = divmod(tenths, 36000)
    m, rem = divmod(rem, 600)
    return f"frame-{h:02d}h{m:02d}m{rem // 10:02d}.{rem % 10}s.jpg"


def video_duration(path: Path) -> float:
    """Length in seconds; ValueError('no video stream') for audio-only files."""
    if not find_binary("ffprobe"):
        raise MissingDependency("Needs ffprobe (it comes with ffmpeg: winget install Gyan.FFmpeg)")
    probe = ffprobe_metadata(path)
    if not probe.get("streams"):
        raise ValueError(f"{path.name} could not be read as a video")
    if not any(s.get("codec_type") == "video" for s in probe.get("streams") or []):
        raise ValueError("no video stream")
    try:
        return float((probe.get("format") or {}).get("duration"))
    except (TypeError, ValueError):
        raise ValueError("the video has no readable duration") from None


def _extract(ffmpeg: str, video: Path, t: float, dest: Path) -> tuple[bool, str]:
    dest.unlink(missing_ok=True)
    try:
        proc = subprocess.run(
            [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-ss", f"{max(t, 0):.3f}", "-i", str(video),
             "-frames:v", "1", "-q:v", "2", str(dest)],
            capture_output=True, timeout=120,
        )
    except subprocess.TimeoutExpired:
        return False, "timed out after 120 s"
    err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
    return dest.exists() and dest.stat().st_size > 0, (err[-1] if err else "")


def grab(video: Path, times: list[float], out_dir: Path) -> list[Path]:
    """One JPEG per time, in time order; a still that already exists is reused."""
    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg was not found on PATH")
    duration = video_duration(video)
    out_dir.mkdir(parents=True, exist_ok=True)
    stills = []
    for t in sorted(times):
        dest = out_dir / frame_name(t)
        if not (dest.exists() and dest.stat().st_size > 0):
            seek = t if t < duration - 0.1 else duration - 0.1
            ok, _ = _extract(ffmpeg, video, seek, dest)
            if not ok:
                ok, err = _extract(ffmpeg, video, seek - 0.5, dest)
            if not ok:
                raise RuntimeError(f"could not grab a still at {_clock(t)}" + (f": {err}" if err else ""))
        stills.append(dest)
    return stills


def for_model(still: Path, long_side: int = 1024) -> bytes:
    """JPEG bytes of the still, downscaled only if its long side exceeds long_side."""
    from PIL import Image

    with Image.open(still) as im:
        im = im.convert("RGB")
        scale = long_side / max(im.size)
        if scale < 1:
            im = im.resize((round(im.width * scale), round(im.height * scale)), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=90)
        return buf.getvalue()
