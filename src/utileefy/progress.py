"""Progress messages from inside an operation, routed to whoever is listening.

The web UI runs each operation in a background thread and listens with
``reporting(callback)``; the CLI doesn't listen, so ``report`` is a no-op there
(engines that print their own progress, like the transcriber, still do).

Engines may report from worker threads they start themselves (the transcriber
diarizes on a pool thread), so a thread without its own listener falls back to
the most recently started one. Two operations running at once can therefore
see each other's worker-thread messages; for a local tool that is acceptable.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Callable, Iterator

Reporter = Callable[[str, str], None]  # (level, text); level: step|info|warn|progress

_local = threading.local()
_active: list[Reporter] = []
_lock = threading.Lock()


def current() -> Reporter | None:
    mine = getattr(_local, "reporter", None)
    if mine is not None:
        return mine
    with _lock:
        return _active[-1] if _active else None


def report(level: str, text: str) -> None:
    reporter = current()
    if reporter is not None and text:
        reporter(level, text)


@contextmanager
def reporting(reporter: Reporter | None) -> Iterator[None]:
    if reporter is None:
        yield
        return
    previous = getattr(_local, "reporter", None)
    _local.reporter = reporter
    with _lock:
        _active.append(reporter)
    try:
        yield
    finally:
        _local.reporter = previous
        with _lock:
            _active.remove(reporter)
