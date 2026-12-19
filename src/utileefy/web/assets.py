"""A version token for the static files, so a changed stylesheet actually lands.

Django serves these itself (the UI is local-only) and sets no Cache-Control or
ETag, just Last-Modified. Browsers are then free to apply heuristic caching and
serve a stale copy without revalidating - which is exactly what happened to a
CSS fix: correct on the server, old in the browser.

The token is the newest mtime under static/, so it changes whenever any asset
does - including on every container rebuild, where the files are copied fresh.
"""

from __future__ import annotations

from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent / "static"


def token(static_dir: Path | None = None) -> str:
    """Short, stable-per-build string identifying the current assets."""
    base = static_dir or STATIC_DIR
    try:
        newest = max((p.stat().st_mtime for p in base.rglob("*") if p.is_file()), default=0)
    except OSError:
        newest = 0
    return format(int(newest), "x") or "0"


# Computed once per process: assets cannot change under a running server.
VERSION = token()


def context(request) -> dict:
    return {"asset_v": VERSION}
