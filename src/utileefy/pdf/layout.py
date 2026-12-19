"""Page text as blocks -> lines -> spans, read with pdfplumber.

The shape is the one the PDF -> Word converter reasons about: a block is a run
of lines stacked close together, a line is the words on one baseline that sit
near each other, and a span is a stretch of a line in one font and size. It
is built here from pdfplumber's words (pdfminer underneath, MIT), so nothing
depends on an AGPL library.

    {"width": float, "blocks": [{"bbox": (x0, y0, x1, y1),
        "lines": [{"bbox": ..., "spans": [{"text", "font", "size", "bbox"}]}]}]}

Coordinates are PDF points from the top-left, as pdfplumber gives them.
"""

from __future__ import annotations

import re

# A gap wider than this many font sizes between two words on one baseline
# starts a new line: columns of a table, or a label set apart from its value.
_WORD_GAP = 1.0
# Lines may overlap by this much (points) and still be stacked, not merged.
_BASELINE_TOL = 2.0
# Two words share a row when their heights overlap by at least this much of
# the shorter one, so a raised or lowered symbol stays on its line.
_ROW_OVERLAP = 0.5
# Code: one line is one line, never part of a paragraph.
_MONO = re.compile(r'courier|mono|consol|menlo|inconsolata|code', re.I)
# Lines stacked with less than this many font sizes of space between them
# belong to the same block (a paragraph, a list, a table cell).
_LINE_GAP = 0.6
# Words closer than this many font sizes are one run of text with no space
# between them: a dash or a symbol set in another font, mid-word.
_TOUCHING = 0.12
# List markers sit well clear of their text but belong to it.
_MARKERS = set('•◦▪▫■□●○◆◇►▶–-→✓✗*·')


def _sep(prev: dict, w: dict) -> str:
    return '' if w["x0"] - prev["x1"] < _TOUCHING * max(prev["size"], w["size"]) else ' '


def _spans(words: list[dict]) -> list[dict]:
    """Consecutive words in the same font and size become one span."""
    spans: list[dict] = []
    prev = None
    for w in words:
        key = (w["fontname"], round(w["size"], 1))
        sep = _sep(prev, w) if prev else ''
        prev = w
        if spans and spans[-1]["_key"] == key:
            s = spans[-1]
            s["text"] += sep + w["text"]
            s["bbox"] = (s["bbox"][0], min(s["bbox"][1], w["top"]), w["x1"], max(s["bbox"][3], w["bottom"]))
        else:
            if spans:
                spans[-1]["text"] += sep
            spans.append({"_key": key, "text": w["text"], "font": w["fontname"], "size": float(w["size"]),
                          "bbox": (w["x0"], w["top"], w["x1"], w["bottom"])})
    for s in spans:
        del s["_key"]
    return spans


def _lines(words: list[dict]) -> list[dict]:
    """Group words by baseline, then split a baseline wherever the gap is wide."""
    rows: list[dict] = []  # {"top", "bottom", "words"}
    for w in sorted(words, key=lambda w: (w["bottom"], w["x0"])):
        h = w["bottom"] - w["top"]
        for row in rows:
            shared = min(row["bottom"], w["bottom"]) - max(row["top"], w["top"])
            if shared >= _ROW_OVERLAP * min(h, row["bottom"] - row["top"]):
                row["words"].append(w)
                break
        else:
            rows.append({"top": w["top"], "bottom": w["bottom"], "words": [w]})
    rows = [r["words"] for r in rows]

    lines: list[dict] = []
    for row in rows:
        row.sort(key=lambda w: w["x0"])
        run = [row[0]]
        for w in row[1:]:
            marker = len(run) == 1 and run[0]["text"] in _MARKERS
            code = _MONO.search(run[-1]["fontname"] or "") and _MONO.search(w["fontname"] or "")
            if not marker and not code and w["x0"] - run[-1]["x1"] > _WORD_GAP * max(run[-1]["size"], w["size"]):
                lines.append(run)
                run = [w]
            else:
                run.append(w)
        lines.append(run)

    return [{"bbox": (min(w["x0"] for w in run), min(w["top"] for w in run),
                      max(w["x1"] for w in run), max(w["bottom"] for w in run)),
             "spans": _spans(run)} for run in lines]


def _is_code(line: dict) -> bool:
    """Mostly monospace: a line of code, or of a file tree drawn in text."""
    mono = sum(len(s["text"]) for s in line["spans"] if _MONO.search(s["font"] or ""))
    return mono * 2 > sum(len(s["text"]) for s in line["spans"])


def _overlaps_x(a: tuple, b: tuple) -> bool:
    return a[0] < b[2] and b[0] < a[2]


def _blocks(lines: list[dict]) -> list[dict]:
    """Stack lines into blocks: a line joins the block whose last line sits
    just above it and overlaps it horizontally."""
    blocks: list[dict] = []
    for line in sorted(lines, key=lambda l: (l["bbox"][1], l["bbox"][0])):
        y0 = line["bbox"][1]
        size = max(s["size"] for s in line["spans"])
        home = None
        code = _is_code(line)
        for b in ([] if code else reversed(blocks)):
            if b.get("code"):
                continue
            last = b["lines"][-1]["bbox"]
            gap = y0 - last[3]
            if _overlaps_x(last, line["bbox"]) and -_BASELINE_TOL <= gap <= _LINE_GAP * size + 0.5:
                home = b
                break
        if home is None:
            blocks.append({"lines": [line], "code": code})
        else:
            home["lines"].append(line)

    for b in blocks:
        del b["code"]
        boxes = [l["bbox"] for l in b["lines"]]
        b["bbox"] = (min(x[0] for x in boxes), min(x[1] for x in boxes),
                     max(x[2] for x in boxes), max(x[3] for x in boxes))
    return blocks


def page_text(page) -> dict:
    """The blocks of one pdfplumber page."""
    words = page.extract_words(extra_attrs=["fontname", "size"], keep_blank_chars=False, use_text_flow=False)
    return {"width": float(page.width), "blocks": _blocks(_lines(words))}


def filled_rects(page) -> list[tuple[float, float, float, float]]:
    """Filled rectangles on the page as (x0, y0, x1, y1), top-left origin.

    Rules drawn as thin stroked lines are included too, as the box they
    occupy, since a horizontal rule can be drawn either way.
    """
    out = [(r["x0"], r["top"], r["x1"], r["bottom"]) for r in page.rects if r.get("fill")]
    for ln in page.lines:
        w = float(ln.get("linewidth") or 1)
        top, bottom = min(ln["top"], ln["bottom"]), max(ln["top"], ln["bottom"])
        if bottom - top < 0.5:  # horizontal
            out.append((ln["x0"], top - w / 2, ln["x1"], bottom + w / 2))
    return out
