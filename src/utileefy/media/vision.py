"""The model calls behind "Walkthrough report" and "Frames from video".

``Vision`` is the one interface the pipeline talks to; ``OpenAIVision`` puts
OpenAI behind it. The model never supplies quotes: it cites transcript lines by
``[id]`` and the pipeline builds the quotes from those lines, so a moment that
cites a line it was not given is dropped.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Protocol

from utileefy.registry import MissingDependency

log = logging.getLogger(__name__)

TYPES = ("request", "question", "issue", "comment")

CHUNK_OVER = 2000  # a transcript longer than this is sent in chunks
CHUNK_LINES = 1500
CHUNK_OVERLAP = 100


@dataclass(frozen=True)
class Line:
    id: int
    start: float
    end: float
    speaker: str
    text: str


@dataclass(frozen=True)
class Moment:
    id: int
    type: str
    speaker: str
    line_ids: list[int]
    summary: str
    start: float  # first range to look at
    end: float
    stills: int


@dataclass(frozen=True)
class Verdict:
    moment_id: int
    ok: bool
    keep: list[int]  # indexes into the stills shown
    start: float | None  # when not ok, the range to try next
    end: float | None
    reason: str


@dataclass(frozen=True)
class WriteUp:
    moment_id: int
    on_screen: str
    asked: str
    open_questions: list[str]


class Vision(Protocol):
    def ask(self, images: list[bytes], prompt: str) -> list[str]: ...
    def ask_across(self, images: list[bytes], prompt: str) -> str: ...
    def find_moments(self, lines: list[Line], focus: str, budget: int, duration: float) -> list[Moment]: ...
    def check(self, moment: Moment, quote: str, images: list[bytes]) -> Verdict: ...
    def write_up(self, moment: Moment, quote: str, images: list[bytes], notes: str,
                 said_at: float | None = None) -> WriteUp: ...
    def summarize(self, moments: list[Moment], writeups: list[WriteUp]) -> str: ...


def _clock(t: float) -> str:
    s = int(t)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


def render_lines(lines: list[Line]) -> str:
    """The transcript as the model sees it: '[id] mm:ss Speaker: text' per line."""
    return "\n".join(f"[{ln.id}] {_clock(ln.start)} {ln.speaker}: {ln.text}" for ln in lines)


def _chunks(lines: list[Line]) -> list[list[Line]]:
    if len(lines) <= CHUNK_OVER:
        return [lines]
    out, step = [], CHUNK_LINES - CHUNK_OVERLAP
    for i in range(0, len(lines), step):
        out.append(lines[i:i + CHUNK_LINES])
        if i + CHUNK_LINES >= len(lines):
            break
    return out


def _range(start: float, end: float, duration: float | None) -> tuple[float, float]:
    hi = float("inf") if duration is None else duration
    start = min(max(float(start), 0.0), hi)
    end = min(max(float(end), 0.0), hi)
    return (end, start) if end < start else (start, end)


def _fit_budget(stills: list[int], budget: int) -> list[int]:
    """Every moment keeps at least one still; the rest are trimmed from the largest."""
    stills = [max(1, s) for s in stills]
    cap = max(budget, len(stills))
    while sum(stills) > cap:
        i = stills.index(max(stills))
        stills[i] -= 1
    return stills


def _ints(values: Any) -> list[int]:
    """The integers in values; anything else (text, floats with a fraction) is skipped."""
    out = []
    for v in values if isinstance(values, list) else []:
        if isinstance(v, bool):
            continue
        if isinstance(v, int) or (isinstance(v, float) and v.is_integer()):
            out.append(int(v))
        elif isinstance(v, str) and v.strip().lstrip("-").isdigit():
            out.append(int(v))
    return out


def _refusal(response: Any) -> str | None:
    for item in getattr(response, "output", None) or []:
        for part in getattr(item, "content", None) or []:
            if getattr(part, "type", None) == "refusal":
                return getattr(part, "refusal", "") or "no reason given"
    return None


def _merge_overlap(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge the duplicates a chunk overlap produces.

    Two moments are the same one when they come from different chunks, cite a
    common line and have the same type. Moments from one chunk are never linked
    directly (a request and an issue in one sentence are two moments), but the
    grouping is transitive: A and B from one chunk both matching C from the next
    become one moment.
    """
    parent = list(range(len(found)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(found):
        for j in range(i + 1, len(found)):
            b = found[j]
            if (a["chunk"] != b["chunk"] and a["type"] == b["type"]
                    and set(a["line_ids"]) & set(b["line_ids"])):
                parent[root(j)] = root(i)

    groups: dict[int, dict[str, Any]] = {}
    for i, m in enumerate(found):
        g = groups.get(root(i))
        if g is None:
            groups[root(i)] = dict(m)
            continue
        g["line_ids"] = sorted(set(g["line_ids"]) | set(m["line_ids"]))
        g["start"] = min(g["start"], m["start"])
        g["end"] = max(g["end"], m["end"])
        g["stills"] = max(g["stills"], m["stills"])
    return list(groups.values())


def _schema(name: str, props: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "json_schema",
        "name": name,
        "strict": True,
        "schema": {"type": "object", "properties": props,
                   "required": list(props), "additionalProperties": False},
    }


_MOMENTS = _schema("moments", {
    "moments": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "type": {"type": "string", "enum": list(TYPES)},
            "line_ids": {"type": "array", "items": {"type": "integer"}},
            "summary": {"type": "string"},
            "start": {"type": "number"},
            "end": {"type": "number"},
            "stills": {"type": "integer"},
        },
        "required": ["type", "line_ids", "summary", "start", "end", "stills"],
        "additionalProperties": False,
    }},
})

_VERDICT = _schema("verdict", {
    "ok": {"type": "boolean"},
    "keep": {"type": "array", "items": {"type": "integer"}},
    "start": {"type": ["number", "null"]},
    "end": {"type": ["number", "null"]},
    "reason": {"type": "string"},
})

_WRITEUP = _schema("write_up", {
    "on_screen": {"type": "string"},
    "asked": {"type": "string"},
    "open_questions": {"type": "array", "items": {"type": "string"}},
})

FIND_PROMPT = """\
You are reading the transcript of a recorded product walkthrough: a screen is \
being shown while participants talk about it. Each line is "[id] time Speaker: words".

List every moment where a participant asks for something, asks a question, \
raises a problem or comments on what is on screen. Use exactly one of these \
types: request, question, issue, comment.

For each moment:
- line_ids: the [id]s of the transcript lines where it is said. Cite lines by \
id only. Never quote or paraphrase the words as if they were a quote; the \
quote is taken from the cited lines.
- summary: one plain line saying what it is about.
- start, end (seconds): your best guess at when the thing being discussed is \
on screen. Words like "this", "that", "here", "this button", "that number", \
"can we move it" point at the screen around when they are said; the thing may \
appear a little before or after.
- stills: how many screenshots to take across start-end. Every moment gets at \
least 1. In total use no more than {budget} stills; give more only where the \
screen is likely changing.

The video is {duration:.0f} seconds long.{focus}
Small talk, greetings and logistics are not moments. Do not invent moments \
nobody raised."""

CHECK_PROMPT = """\
These {n} stills (numbered 0 to {last}, in order) were taken from a product \
walkthrough video between {start:.1f}s and {end:.1f}s. At that time a \
participant said:

"{quote}"

({type}: {summary})

Do the stills show the thing being talked about? If yes: ok=true, and keep \
the stills that show it best, one to three of them, by their numbers. If \
not (the screen changed a moment later, a page was still loading, a menu was only open \
briefly): ok=false, keep=[], and give a new start and end in seconds of the \
video to look at instead. Say why in one short reason."""

WRITE_PROMPT = """\
A participant in a product walkthrough said, at {start:.1f}s:

"{quote}"

({type}: {summary})

The stills show the screen at that time.{notes} Write, for someone who will \
act on this without watching the video:
- on_screen: what is on screen that this is about, in a sentence or two.
- asked: what is being asked or said about it, in a sentence or two. Do not \
put words in the speaker's mouth; describe, don't quote.
- open_questions: anything the person following up should ask to be sure \
(for example "Did they mean the saved filters or the recent ones?"). Empty if \
nothing is unclear."""

SUMMARY_PROMPT = """\
Below are the moments found in a product walkthrough, each with what was on \
screen and what was asked. Write a short summary (a few sentences) of the \
main themes, for the top of the report. Do not quote anyone and do not add \
anything that is not in the moments.

{items}"""


_KEYISH = re.compile(r"\b(sk|sess|key)-[A-Za-z0-9_*\-]{4,}")


def _short(err: Exception) -> str:
    """One line saying what went wrong with an OpenAI call, never the key."""
    import openai

    if isinstance(err, openai.AuthenticationError):
        return "the OpenAI key was refused (check the key on Settings, or OPENAI_API_KEY)"
    if isinstance(err, openai.PermissionDeniedError):
        return "this OpenAI key may not use that (403)"
    if isinstance(err, openai.RateLimitError):
        return "OpenAI's rate limit or quota was reached (429); try again later"
    if isinstance(err, openai.APITimeoutError):
        return "could not reach OpenAI (timed out)"
    if isinstance(err, openai.APIConnectionError):
        return "could not reach OpenAI (connection error)"
    detail = " ".join(str(getattr(err, "message", None) or err).split())
    detail = _KEYISH.sub("[key]", detail)[:200]
    status = getattr(err, "status_code", None)
    head = f"OpenAI said {status}" if status else "OpenAI error"
    return f"{head}: {detail}" if detail else head


class OpenAIVision:
    def __init__(self, api_key: str, model: str):
        try:
            from openai import OpenAI
        except ImportError:
            raise MissingDependency("AI features need the openai package: uv sync --extra transcribe") from None
        if not api_key:
            raise MissingDependency("Needs an OpenAI key (add yours on Settings, or set OPENAI_API_KEY)")
        self.model = model
        self._client = OpenAI(api_key=api_key)

    def preflight(self) -> None:
        """One cheap call that proves the key works and the model exists, before any long work."""
        import openai

        try:
            self._client.models.retrieve(self.model)
        except (openai.AuthenticationError, openai.PermissionDeniedError):
            raise MissingDependency("The OpenAI key was refused (check the key on Settings, or OPENAI_API_KEY)") from None
        except openai.NotFoundError:
            raise ValueError(f"OpenAI has no model called {self.model!r} (or this key cannot use it)") from None
        except openai.OpenAIError as err:
            raise RuntimeError(f"Checking the OpenAI key: {_short(err)}") from None

    # --- the one place the SDK is called -------------------------------------

    def _call(self, what: str, prompt: str, images: list[bytes] | None = None,
              schema: dict | None = None) -> str:
        content: list[dict[str, Any]] = [{"type": "input_text", "text": prompt}]
        for img in images or []:
            content.append({
                "type": "input_image",
                "detail": "auto",
                "image_url": "data:image/jpeg;base64," + base64.b64encode(img).decode("ascii"),
            })
        kwargs: dict[str, Any] = {
            "model": self.model,
            "input": [{"role": "user", "content": content}],
            "store": False,  # screenshots and transcripts are not kept on OpenAI's side
        }
        if schema is not None:
            kwargs["text"] = {"format": schema}
        import openai

        try:
            response = self._client.responses.create(**kwargs)
        except openai.OpenAIError as err:
            raise RuntimeError(f"{what}: {_short(err)}") from None
        if _refusal(response) is not None:
            raise RuntimeError(f"{what}: the model refused to answer")
        if getattr(response, "status", None) == "incomplete":
            raise RuntimeError(f"{what}: the model's answer was cut off")
        text = getattr(response, "output_text", "") or ""
        if not text.strip():
            raise RuntimeError(f"{what}: the model returned nothing")
        return text

    def _json(self, what: str, prompt: str, images: list[bytes], schema: dict) -> dict[str, Any]:
        text = self._call(what, prompt, images, schema)
        try:
            reply = json.loads(text)
        except json.JSONDecodeError:
            raise RuntimeError(f"{what}: the model's answer was not valid JSON (cut off?)") from None
        if not isinstance(reply, dict):
            raise RuntimeError(f"{what}: the model's answer was not a JSON object")
        return reply

    # --- Frames from video ---------------------------------------------------

    def ask(self, images: list[bytes], prompt: str) -> list[str]:
        return [self._call("ask", prompt, [img]).strip() for img in images]

    def ask_across(self, images: list[bytes], prompt: str) -> str:
        return self._call("ask_across", prompt, images).strip()

    # --- Walkthrough report --------------------------------------------------

    def find_moments(self, lines: list[Line], focus: str, budget: int, duration: float) -> list[Moment]:
        by_id = {ln.id: ln for ln in lines}
        focus_text = f"\nThe person asking for this report cares most about: {focus.strip()}" if focus.strip() else ""
        chunks = _chunks(lines)
        found: list[dict[str, Any]] = []
        dropped = 0
        for c, chunk in enumerate(chunks):
            share = max(1, round(budget * len(chunk) / max(len(lines), 1)))
            prompt = FIND_PROMPT.format(budget=share, duration=duration, focus=focus_text)
            reply = self._json("find_moments", prompt + "\n\nTranscript:\n" + render_lines(chunk), [], _MOMENTS)
            for raw in reply.get("moments") or []:
                ids = sorted(set(_ints(raw.get("line_ids"))))
                if not ids or any(i not in by_id for i in ids) or raw.get("type") not in TYPES:
                    dropped += 1
                    continue
                start, end = _range(raw.get("start", 0), raw.get("end", 0), duration)
                found.append({"type": raw["type"], "line_ids": ids,
                              "summary": str(raw.get("summary") or "").strip(),
                              "start": start, "end": end,
                              "stills": max([1, *_ints([raw.get("stills")])]),
                              "chunk": c})
        if dropped:
            log.warning("dropped %d moment(s) citing unknown lines or types", dropped)

        merged = _merge_overlap(found)

        merged.sort(key=lambda m: (by_id[m["line_ids"][0]].start, m["start"]))
        stills = _fit_budget([m["stills"] for m in merged], budget)
        return [
            Moment(id=n, type=m["type"], speaker=by_id[m["line_ids"][0]].speaker,
                   line_ids=m["line_ids"], summary=m["summary"],
                   start=m["start"], end=m["end"], stills=s)
            for n, (m, s) in enumerate(zip(merged, stills), start=1)
        ]

    def check(self, moment: Moment, quote: str, images: list[bytes]) -> Verdict:
        prompt = CHECK_PROMPT.format(n=len(images), last=max(len(images) - 1, 0),
                                     start=moment.start, end=moment.end, quote=quote,
                                     type=moment.type, summary=moment.summary)
        r = self._json("check", prompt, images, _VERDICT)
        ok = bool(r.get("ok"))
        keep = sorted({i for i in _ints(r.get("keep")) if 0 <= i < len(images)})
        start = end = None
        if not ok:
            s = r.get("start")
            e = r.get("end")
            start, end = _range(moment.start if s is None else s,
                                moment.end if e is None else e, None)
        return Verdict(moment.id, ok, keep, start, end, str(r.get("reason") or "").strip())

    def write_up(self, moment: Moment, quote: str, images: list[bytes], notes: str,
                 said_at: float | None = None) -> WriteUp:
        notes_text = f"\nNotes: {notes.strip()}" if notes.strip() else ""
        prompt = WRITE_PROMPT.format(start=moment.start if said_at is None else said_at, quote=quote, type=moment.type,
                                     summary=moment.summary, notes=notes_text)
        r = self._json("write_up", prompt, images, _WRITEUP)
        return WriteUp(moment.id, str(r.get("on_screen") or "").strip(),
                       str(r.get("asked") or "").strip(),
                       [str(q).strip() for q in r.get("open_questions") or [] if str(q).strip()])

    def summarize(self, moments: list[Moment], writeups: list[WriteUp]) -> str:
        by_id = {w.moment_id: w for w in writeups}
        items = []
        for m in moments:
            w = by_id.get(m.id)
            line = f"- {m.type}, {m.speaker}: {m.summary}"
            if w:
                line += f" | on screen: {w.on_screen} | asked: {w.asked}"
            items.append(line)
        return self._call("summarize", SUMMARY_PROMPT.format(items="\n".join(items))).strip()
