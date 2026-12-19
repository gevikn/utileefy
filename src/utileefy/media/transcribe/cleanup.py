"""
Housekeeping for the model cache and stray temporary files.

The conversion pipeline itself is self-cleaning: it writes only the outputs you
ask for, and its scratch space is a `tempfile.TemporaryDirectory` that is removed
on the way out. Two things can still accumulate:

  * `.part` files, left behind when a model download is interrupted.
  * The model cache, which grows every time you try a different Whisper model
    and is measured in gigabytes.
"""

from __future__ import annotations

from pathlib import Path

from .models import EMBEDDING_MODELS, SEGMENTATION_MODEL
from .util import Log


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % n
        n /= 1024.0
    return "%.1f GB" % n


def stale_parts(cache: Path) -> list[Path]:
    """Partial downloads from an interrupted run."""
    if not cache.exists():
        return []
    return sorted(cache.rglob("*.part"))


def cache_entries(cache: Path) -> list[tuple[Path, int]]:
    """Top-level cache entries with their sizes, largest first."""
    if not cache.exists():
        return []
    entries = [(p, _size(p)) for p in cache.iterdir() if not p.name.endswith(".part")]
    whisper = cache / "whisper"
    if whisper.is_dir():
        entries = [e for e in entries if e[0] != whisper]
        for repo in whisper.iterdir():
            if repo.is_dir():
                entries.append((repo, _size(repo)))
    return sorted(entries, key=lambda e: -e[1])


def whisper_cache_name(model: str) -> str:
    """
    Cache directory name for a Whisper model.

    Resolve the size alias to its real repo id first. Substring matching is not
    safe here: "large-v3" is a substring of both "large-v3-turbo" and
    "distil-whisper-large-v3", so a loose match keeps gigabytes it should drop
    - or worse, drops the model in use.
    """
    repo = model
    try:
        from faster_whisper.utils import _MODELS

        repo = _MODELS.get(model, model)
    except Exception:
        pass
    return "models--" + repo.replace("/", "--")


def keep_set(args) -> set[str]:
    """Exact cache entry names the current settings need."""
    return {
        SEGMENTATION_MODEL["filename"],
        EMBEDDING_MODELS.get(args.embedding_model, args.embedding_model),
        whisper_cache_name(args.model),
    }


def _needed(entry: Path, keep: set[str]) -> bool:
    # HuggingFace bookkeeping; cheap to keep and it regenerates anyway.
    if entry.name.startswith("."):
        return True
    return entry.name in keep


def report(cache: Path) -> None:
    parts = stale_parts(cache)
    entries = cache_entries(cache)
    total = sum(s for _, s in entries) + sum(_size(p) for p in parts)
    Log.step("Model cache: %s  (%s)" % (human(total), cache))
    for p, s in entries[:12]:
        Log.info("    %10s  %s" % (human(s), p.name))
    if parts:
        Log.info("    %d stale .part file(s): %s"
                 % (len(parts), human(sum(_size(p) for p in parts))))


def run(args, cache: Path, mode: str, dry_run: bool = False) -> int:
    """
    Remove cache content according to `mode`.

    parts  - only interrupted downloads (always safe)
    unused - everything the current --model / --embedding-model do not need
    all    - the entire cache; the next run re-downloads several GB
    """
    targets: list[Path] = list(stale_parts(cache))
    if mode in ("unused", "all"):
        keep = set() if mode == "all" else keep_set(args)
        for entry, _ in cache_entries(cache):
            if mode == "all" or not _needed(entry, keep):
                targets.append(entry)

    if not targets:
        Log.info("    nothing to remove")
        return 0

    freed = 0
    for t in targets:
        size = _size(t)
        if dry_run:
            Log.info("    would remove %10s  %s" % (human(size), t.name))
        else:
            try:
                if t.is_dir():
                    import shutil

                    shutil.rmtree(t)
                else:
                    t.unlink()
            except OSError as exc:
                Log.warn("could not remove %s (%s)" % (t, exc))
                continue
            Log.info("    removed %10s  %s" % (human(size), t.name))
        freed += size
    Log.step("%s %s" % ("Would free" if dry_run else "Freed", human(freed)))
    return freed
