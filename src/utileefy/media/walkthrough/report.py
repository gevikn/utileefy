"""The Walkthrough report as Markdown, PDF, Word and JSON.

Written for people who never watched the video and must act on each request,
so every entry carries the quote, the stills and what was on screen. Still
paths are written relative to the report folder (``frames/<name>``).
"""
from __future__ import annotations

import html
import json
import re
from datetime import date
from pathlib import Path

from utileefy.markdown.converter import ConversionOptions, MDToPdfConverter

from .pipeline import Entry, Walkthrough, _clock, _plural

TYPES = ("request", "question", "issue", "comment")
EMPTY = "No requests, questions or comments were found in this video."


_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_SPECIALS = re.compile(r"([\\`*_\[\]#|])")


def _clean(text: str) -> str:
    """The text as is, minus characters XML (Word) cannot hold."""
    return _ILLEGAL.sub("", str(text))


def _md(text: str) -> str:
    """Text for one line of Markdown: shown literally, never read as markup."""
    t = " ".join(_clean(text).split())
    t = html.escape(t, quote=False)
    t = _SPECIALS.sub(r"\\\1", t)
    return re.sub(r"^([-+]|\d+[.)])", lambda m: m.group(1)[:-1] + "\\" + m.group(1)[-1], t)


def _rel(still: Path, out_dir: Path) -> str:
    try:
        return still.resolve().relative_to(out_dir.resolve()).as_posix()
    except ValueError:
        return f"frames/{still.name}"


def _counts(w: Walkthrough) -> str:
    return ", ".join(_plural(sum(1 for e in w.entries if e.moment.type == t), t) for t in TYPES)


def _no_pictures(w: Walkthrough) -> list[str]:
    """One line per cause: the image limit, and stills that could not be taken or checked."""
    over_cap = min(max(w.over_cap, 0), w.no_pictures)
    lines = []
    for n, why in ((over_cap, "the image limit was reached"),
                   (w.no_pictures - over_cap, "the stills could not be taken or checked")):
        if n == 1:
            lines.append(f"1 moment has no pictures ({why}); it's listed below.")
        elif n > 1:
            lines.append(f"{n} moments have no pictures ({why}); they're listed below.")
    return lines


def _meta(w: Walkthrough) -> str:
    who = ", ".join(w.speakers) if w.speakers else "not known"
    return f"Length {_clock(w.duration)} · Run {date.today().isoformat()} · Participants: {who}"


def _heading(e: Entry) -> str:
    return f"{_clock(e.quote_start)} · {e.moment.type.capitalize()} · {e.moment.speaker}"


def _requests(w: Walkthrough) -> list[tuple[int, Entry]]:
    return [(i, e) for i, e in enumerate(w.entries) if e.moment.type == "request"]


def _request_line(e: Entry) -> str:
    return f"{_clock(e.quote_start)} {e.moment.speaker}: {e.moment.summary}"


# --- Markdown -----------------------------------------------------------------------

def _markdown(w: Walkthrough, video_name: str, out_dir: Path) -> str:
    out = [f"# Walkthrough: {_md(video_name)}", "", _md(_meta(w)), ""]
    if w.warnings:
        out += ["**Warnings**", ""] + [f"- {_md(x)}" for x in w.warnings] + [""]
    if not w.entries:
        return "\n".join(out + [EMPTY, ""])
    out += ["## Summary", "", _counts(w), ""]
    if w.summary:
        out += [_md(w.summary), ""]
    reqs = _requests(w)
    if reqs:
        out += [f"- [{_md(_request_line(e))}](#m{i + 1})" for i, e in reqs] + [""]
    for line in _no_pictures(w):
        out += [line, ""]
    out += ["## Moments", ""]
    for i, e in enumerate(w.entries):
        out += [f'<a id="m{i + 1}" name="m{i + 1}"></a>', "", f"### {_md(_heading(e))}", "",
                f"> {_md(e.quote)} ({_clock(e.quote_start)})", ""]
        for s in e.stills:
            out += [f"![{_clock(e.quote_start)}]({_rel(s, out_dir)})", ""]
        u = e.writeup
        if u and u.on_screen:
            out += ["**On screen**", "", _md(u.on_screen), ""]
        if u and u.asked:
            out += ["**Being asked**", "", _md(u.asked), ""]
        if u and u.open_questions:
            out += ["**Open questions**", ""] + [f"- {_md(q)}" for q in u.open_questions] + [""]
        if e.note:
            out += [f"*{_md(e.note)}*", ""]
    return "\n".join(out)


# --- Word ---------------------------------------------------------------------------

def _docx(w: Walkthrough, video_name: str, path: Path) -> None:
    import docx
    from docx.shared import Inches

    d = docx.Document()
    d.add_heading(_clean(f"Walkthrough: {video_name}"), 0)
    d.add_paragraph(_clean(_meta(w)))
    if w.warnings:
        d.add_paragraph().add_run("Warnings").bold = True
        for x in w.warnings:
            d.add_paragraph(_clean(x), style="List Bullet")
    if not w.entries:
        d.add_paragraph(EMPTY)
        d.save(str(path))
        return
    d.add_heading("Summary", 1)
    d.add_paragraph(_counts(w))
    if w.summary:
        d.add_paragraph(_clean(w.summary))
    for _, e in _requests(w):
        d.add_paragraph(_clean(_request_line(e)), style="List Bullet")
    for line in _no_pictures(w):
        d.add_paragraph(line)
    d.add_heading("Moments", 1)
    for e in w.entries:
        d.add_heading(_clean(_heading(e)), 3)
        d.add_paragraph().add_run(_clean(f"{e.quote} ({_clock(e.quote_start)})")).italic = True
        for s in e.stills:
            d.add_picture(str(s), width=Inches(6))
        u = e.writeup
        for label, text in (("On screen", u.on_screen if u else ""), ("Being asked", u.asked if u else "")):
            if text:
                d.add_paragraph().add_run(label).bold = True
                d.add_paragraph(_clean(text))
        if u and u.open_questions:
            d.add_paragraph().add_run("Open questions").bold = True
            for q in u.open_questions:
                d.add_paragraph(_clean(q), style="List Bullet")
        if e.note:
            d.add_paragraph().add_run(_clean(e.note)).italic = True
    d.save(str(path))


# --- JSON ---------------------------------------------------------------------------

def _json(w: Walkthrough, video_name: str, out_dir: Path) -> dict:
    entries = []
    for e in w.entries:
        u = e.writeup
        entries.append({
            "type": e.moment.type,
            "speaker": e.moment.speaker,
            "time": _clock(e.quote_start),
            "quote": e.quote,
            "summary": e.moment.summary,
            "on_screen": u.on_screen if u else "",
            "asked": u.asked if u else "",
            "open_questions": list(u.open_questions) if u else [],
            "stills": [_rel(s, out_dir) for s in e.stills],
            "ok": e.ok,
            "note": e.note,
        })
    return {"video": video_name, "duration": w.duration, "entries": entries}


def write_reports(w: Walkthrough, video_name: str, out_dir: Path) -> tuple[list[Path], list[str]]:
    """report.md, report.pdf, report.docx and moments.json (in that order), and warnings.

    The Markdown and JSON are written first; a PDF or Word file that fails
    becomes a warning, so a run that was paid for is never lost to a writer.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    md, pdf, word, js = (out_dir / n for n in ("report.md", "report.pdf", "report.docx", "moments.json"))
    md.write_text(_markdown(w, video_name, out_dir), encoding="utf-8")
    js.write_text(json.dumps(_json(w, video_name, out_dir), indent=2, ensure_ascii=False), encoding="utf-8")
    written, warnings = {md, js}, []
    try:
        # The report's own h1 is the title; a separate title page would repeat it.
        MDToPdfConverter().convert(md, pdf, ConversionOptions(include_title_page=False))
        written.add(pdf)
    except Exception as e:  # noqa: BLE001 - any writer failure is a warning, not a lost run
        pdf.unlink(missing_ok=True)
        warnings.append(f"The PDF report could not be written ({e}); the other reports were written.")
    try:
        _docx(w, video_name, word)
        written.add(word)
    except Exception as e:  # noqa: BLE001
        word.unlink(missing_ok=True)
        warnings.append(f"The Word report could not be written ({e}); the other reports were written.")
    return [p for p in (md, pdf, word, js) if p in written], warnings
