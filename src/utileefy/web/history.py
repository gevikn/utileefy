"""What ran, when, who ran it, and what it produced.

A run record is a run.json written into the job folder, beside in/ and out/:

    <JOBS_ROOT>/<job id>/run.json

No database, no index to keep in step - the jobs folder already is the index,
and a record cannot outlive or lag behind the files it describes. runs.py keeps
the live state of a run in memory for polling; this is the part that survives a
restart.

sweep() deletes in/ (24 h) and out/ (7 days) but leaves run.json behind, so a run you made
months ago still lists, saying its files have expired.
"""

from __future__ import annotations

import json
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

from utileefy.web import jobs

NAME = "run.json"


def path_of(job_id: str) -> Path:
    return jobs.path_of(job_id) / NAME


def _write(job_id: str, record: dict) -> None:
    try:
        path_of(job_id).write_text(json.dumps(record, indent=1), encoding="utf-8")
    except (KeyError, OSError):
        pass  # a run must never fail because its record could not be written


# A long log is noise when a run worked and the only explanation when it did
# not, so only a failure keeps one, and only its tail.
LOG_TAIL = 40


def started(job_id: str, op: str, user: str | None, inputs: list[str],
            params: dict | None = None, title: str = "", tool: str = "", own_key: bool = False) -> dict:
    record = {
        "job": job_id,
        "op": op,
        "tool": tool,
        "title": title or op,
        "user": user,
        "params": params or {},
        "state": "running",
        "started": time.time(),
        "finished": None,
        "inputs": list(inputs),
        "error": None,
        "own_key": own_key,  # whether it ran on the person's own OpenAI key; never the key
    }
    _write(job_id, record)
    return record


def finished(job_id: str, state: str, error: str | None = None,
             log: list[dict] | None = None) -> None:
    record = read(job_id)
    if record is None:
        return
    record.update(state=state, finished=time.time(), error=error)
    record["log"] = list(log or [])[-LOG_TAIL:] if state == "failed" else []
    _write(job_id, record)


def read(job_id: str) -> dict | None:
    """The stored record, or None when there is none to read."""
    try:
        return json.loads(path_of(job_id).read_text(encoding="utf-8"))
    except (KeyError, OSError, ValueError):
        return None


def _files(job_id: str, area: str) -> list[dict]:
    """Everything in one area of a job, as name + size."""
    try:
        base = jobs.path_of(job_id) / area
    except KeyError:
        return []
    if not base.is_dir():
        return []
    return [
        {"name": str(p.relative_to(base)).replace("\\", "/"), "size": p.stat().st_size}
        for p in sorted(base.rglob("*")) if p.is_file()
    ]


def _outputs(job_id: str) -> list[dict]:
    return _files(job_id, "out")


def display_title(record: dict) -> str:
    """What to call this run on the page.

    Older records predate the stored title, and the operation key behind it
    ("image/to-pdf") is a machine string - set in display type it reads as a
    mistake. Fall back to the catalogue, then to a readable form of the key.
    """
    if record.get("title") and record["title"] != record.get("op"):
        return record["title"]
    from utileefy.tools import BY_SLUG, TOOLS
    tool = BY_SLUG.get(record.get("tool", ""))
    if tool is None:
        tool = next((t for t in TOOLS if t.operation.key == record.get("op")), None)
    if tool is not None:
        return tool.title
    words = (record.get("op") or "run").replace("/", " ").replace("-", " ").replace("_", " ")
    return words[:1].upper() + words[1:]


def rerun_slug(record: dict) -> str:
    """The tool page that can run this again.

    Recorded at run time since this commit. Older records predate that, so
    fall back to the catalogue: a tool whose operation is the one that ran.
    """
    if record.get("tool"):
        return record["tool"]
    from utileefy.tools import TOOLS
    for tool in TOOLS:
        if tool.operation.key == record.get("op"):
            return tool.slug
    return ""


def _until(job_id: str) -> tuple[datetime | None, datetime | None]:
    """When the uploads and the results go, as datetimes; None for one already gone."""
    try:
        when = jobs.expiry(jobs.path_of(job_id))
    except KeyError:
        return None, None
    return tuple(None if t is None else datetime.fromtimestamp(t, tz=timezone.utc)
                 for t in (when["in"], when["out"]))


def detail(job_id: str) -> dict | None:
    """One run, with what went in and what came out still on disk."""
    record = read(job_id)
    if record is None:
        return None
    record["rerun_slug"] = rerun_slug(record)
    record["display_title"] = display_title(record)
    record["short_job"] = record["job"][:8]
    record["output_files"] = _outputs(job_id)
    record["input_files"] = _files(job_id, "in")
    record["output_count"] = len(record["output_files"])
    record["bytes"] = sum(f["size"] for f in record["output_files"])
    record["has_files"] = bool(record["output_files"] or record["input_files"])
    record["inputs_until"], record["results_until"] = _until(job_id)
    record["elapsed"] = round((record.get("finished") or record.get("started", 0))
                              - record.get("started", 0), 1)
    # Handed to the Run again button as data attributes.
    record["input_files_json"] = json.dumps(record["input_files"])
    record["params_json"] = json.dumps(record.get("params") or {})
    return record


def list_runs(limit: int = 0, owner: str | None = None) -> list[dict]:
    """Every run with a record, newest first; with *owner*, only that person's.

    Job folders without one are staged uploads that never ran, and are skipped.
    Each record carries its owner's email ("" for a run from before owners were
    recorded, which only the unfiltered, admin's list includes).
    """
    root = jobs.root()
    if not root.is_dir():
        return []
    wanted = None if owner is None else owner.strip().lower()
    runs = []
    for folder in root.iterdir():
        if not folder.is_dir():
            continue
        whose = jobs.owner_of(folder.name)
        if wanted is not None and not (whose and whose == wanted):
            continue
        record = read(folder.name)
        if record is None:
            continue
        record["owner"] = whose
        outputs = _outputs(folder.name)
        record["outputs"] = outputs
        record["output_count"] = len(outputs)
        record["bytes"] = sum(o["size"] for o in outputs)
        # sweep() takes the files and leaves the record; say so rather than
        # offering download links that 404.
        record["display_title"] = display_title(record)
        record["has_files"] = bool(outputs)
        record["inputs_until"], record["results_until"] = _until(folder.name)
        record["elapsed"] = round((record.get("finished") or record.get("started", 0))
                                  - record.get("started", 0), 1)
        runs.append(record)
    runs.sort(key=lambda r: r.get("started") or 0, reverse=True)
    return runs[:limit] if limit else runs


def delete(job_id: str) -> bool:
    """Remove a job outright - inputs, outputs and record. Irreversible.

    Goes through jobs.path_of, so a malformed or traversing id is refused here
    exactly as it is everywhere else.
    """
    try:
        folder = jobs.path_of(job_id)
    except KeyError:
        return False
    shutil.rmtree(folder, ignore_errors=True)
    return not folder.exists()
