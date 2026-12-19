"""Logging, time formatting, and platform shims."""

from __future__ import annotations

import glob
import hashlib
import math
import os
import sys
from pathlib import Path


def _color() -> bool:
    return sys.stderr.isatty() and os.environ.get("NO_COLOR") is None


class Log:
    """Progress goes to stderr so stdout stays clean for piping.

    ``sink`` (utileefy addition): when set, every message is also passed to
    ``sink(level, text)`` with level in step|info|warn|progress, which is how the
    web UI shows live progress for a running transcription.
    """

    quiet = False
    sink = None

    @classmethod
    def _emit(cls, level: str, msg: str) -> None:
        if cls.sink is not None:
            try:
                cls.sink(level, msg.strip())
            except Exception:
                pass

    @classmethod
    def info(cls, msg: str) -> None:
        cls._emit("info", msg)
        if not cls.quiet:
            print(msg, file=sys.stderr, flush=True)

    @classmethod
    def step(cls, msg: str) -> None:
        cls._emit("step", msg)
        if not cls.quiet:
            print(("\033[1m==>\033[0m " if _color() else "==> ") + msg, file=sys.stderr, flush=True)

    @classmethod
    def warn(cls, msg: str) -> None:
        cls._emit("warn", msg)
        print("warning: " + msg, file=sys.stderr, flush=True)

    @classmethod
    def progress(cls, msg: str) -> None:
        cls._emit("progress", msg)
        if not cls.quiet:
            print("\r" + msg, end="", file=sys.stderr, flush=True)

    @classmethod
    def end_progress(cls) -> None:
        if not cls.quiet:
            print("", file=sys.stderr, flush=True)


def fmt_ts(seconds: float | None) -> str:
    """Seconds -> HH:MM:SS.mmm"""
    if seconds is None or not math.isfinite(float(seconds)):
        return "00:00:00.000"
    seconds = max(0.0, float(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return "%02d:%02d:%06.3f" % (int(h), int(m), s)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def enable_cuda_dlls() -> None:
    """
    Make the CUDA libraries from the nvidia-* pip wheels loadable on Windows.

    They live in site-packages, invisible to the loader, and CTranslate2 resolves
    them lazily with a plain LoadLibrary - which ignores add_dll_directory. So
    PATH has to be patched too. `nvidia` is a namespace package, so its real
    directories come from submodule_search_locations, not spec.origin.
    """
    if sys.platform != "win32":
        return
    roots: list[str] = []
    try:
        import importlib.util

        spec = importlib.util.find_spec("nvidia")
        if spec:
            roots.extend(list(spec.submodule_search_locations or []))
            if spec.origin:
                roots.append(os.path.dirname(spec.origin))
    except Exception:
        pass
    if not roots:
        return

    dirs: list[str] = []
    for root in roots:
        for d in glob.glob(os.path.join(root, "*", "bin")):
            d = os.path.abspath(d)
            if d not in dirs:
                dirs.append(d)
    if not dirs:
        return
    for d in dirs:
        try:
            os.add_dll_directory(d)
        except Exception:
            pass
    os.environ["PATH"] = os.pathsep.join(dirs) + os.pathsep + os.environ.get("PATH", "")
