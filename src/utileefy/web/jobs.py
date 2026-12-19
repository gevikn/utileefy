"""Job workspaces: each Run gets a folder holding its uploads and its outputs.

    <JOBS_ROOT>/<job id>/in/    uploaded files, as named by the browser
    <JOBS_ROOT>/<job id>/out/   what the operation wrote
    <JOBS_ROOT>/<job id>/owner  the email of the person it belongs to

The owner file is what access.owns checks. sweep() never takes it, so an
expired run still belongs to someone; a job without one (made before owners
were recorded) is the admin's alone.
"""

from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from pathlib import Path

from django.conf import settings

_JOB_ID = re.compile(r"^[0-9a-f]{32}$")
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def root() -> Path:
    return Path(settings.JOBS_ROOT)


OWNER = "owner"


def create(owner: str) -> tuple[str, Path, Path]:
    """A fresh job folder belonging to *owner* (an email, stored lowercased)."""
    job_id = uuid.uuid4().hex
    base = root() / job_id
    (base / "in").mkdir(parents=True)
    (base / "out").mkdir()
    (base / OWNER).write_text((owner or "").strip().lower(), encoding="utf-8")
    return job_id, base / "in", base / "out"


def owner_of(job_id: str) -> str:
    """Whose job this is; "" when unknown or unrecorded (the admin's alone)."""
    try:
        return (path_of(job_id) / OWNER).read_text(encoding="utf-8").strip().lower()
    except (KeyError, OSError, UnicodeDecodeError):
        return ""


def owned_by(email: str):
    """Job folders whose owner file is this email. A blank email owns nothing (those are the admin's)."""
    base = root()
    if not email or not base.is_dir():
        return
    for job in base.iterdir():
        if job.is_dir() and owner_of(job.name) == email:
            yield job


def path_of(job_id: str) -> Path:
    """The job's folder. Raises KeyError for malformed or unknown ids."""
    if not _JOB_ID.match(job_id or ""):
        raise KeyError(job_id)
    base = root() / job_id
    if not base.is_dir():
        raise KeyError(job_id)
    return base


def _resolve(job_id: str, area: str, rel: str) -> Path:
    base = (path_of(job_id) / area).resolve()
    target = (base / rel).resolve()
    if base not in target.parents or not target.is_file():
        raise KeyError(rel)
    return target


def resolve_output(job_id: str, rel: str) -> Path:
    """An output file of the job, refusing anything that escapes its out/ folder."""
    return _resolve(job_id, "out", rel)


def resolve_staged(job_id: str, rel: str) -> Path:
    """A file uploaded to a staging job (in/), with the same containment check."""
    return _resolve(job_id, "in", rel)


def safe_name(name: str) -> str:
    """A browser-supplied file name reduced to a safe basename."""
    base = _UNSAFE.sub("_", Path(name.replace("\\", "/")).name).strip(" .")
    return base or "file"


def save_upload(upload, in_dir: Path) -> Path:
    name = safe_name(upload.name)
    dest = in_dir / name
    stem, suffix, n = dest.stem, dest.suffix, 1
    while dest.exists():
        dest = in_dir / f"{stem}-{n}{suffix}"
        n += 1
    with open(dest, "wb") as fh:
        for chunk in upload.chunks():
            fh.write(chunk)
    return dest


def _finished_at(job: Path, out: Path) -> float:
    """When the results started their clock: the run's finish, else out/'s mtime."""
    try:
        finished = json.loads((job / "run.json").read_text(encoding="utf-8")).get("finished")
        if isinstance(finished, (int, float)):
            return float(finished)
    except (OSError, ValueError, AttributeError):
        pass
    return out.stat().st_mtime


def expiry(job: Path) -> dict[str, float | None]:
    """When each area of a job goes (epoch seconds), None for one already gone.

    in/ is kept UPLOAD_MAX_AGE_HOURS from when it was staged (its mtime), out/
    RESULT_MAX_AGE_HOURS from when the run finished.
    """
    when: dict[str, float | None] = {"in": None, "out": None}
    try:
        if (job / "in").is_dir():
            when["in"] = (job / "in").stat().st_mtime + settings.UPLOAD_MAX_AGE_HOURS * 3600
        if (job / "out").is_dir():
            when["out"] = _finished_at(job, job / "out") + settings.RESULT_MAX_AGE_HOURS * 3600
    except OSError:
        pass
    return when


def sweep() -> int:
    """Expire what is past its time; returns how many jobs lost something.

    Uploads (in/) go after 24 hours, results (out/) after 7 days, each on its own
    clock. run.json and owner are never taken, so the run still lists (to its
    owner) saying its files have expired. A folder with no record never ran (a
    staged upload), so it goes whole once its upload expires.
    """
    base = root()
    if not base.is_dir():
        return 0
    now = time.time()
    removed = 0
    for job in base.iterdir():
        if not (job.is_dir() and _JOB_ID.match(job.name)):
            continue
        when = expiry(job)
        if not (job / "run.json").is_file():
            gone = when["in"] if when["in"] is not None else job.stat().st_mtime + settings.UPLOAD_MAX_AGE_HOURS * 3600
            if gone <= now:
                shutil.rmtree(job, ignore_errors=True)
                removed += 1
            continue
        from utileefy.web import runs  # here: runs imports history, which imports this module

        active = runs.get(job.name)
        busy = active is not None and active.state in ("queued", "running")
        took = False
        for area in ("in", "out"):
            if busy and area == "in":
                continue  # a run still reading its inputs
            if when[area] is not None and when[area] <= now:
                shutil.rmtree(job / area, ignore_errors=True)
                took = True
        removed += took
    return removed
