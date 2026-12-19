"""One heavy job at a time (transcription, frame extraction, reports)."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Callable, Iterator

_lock = threading.Lock()


@contextmanager
def turn(name: str, report: Callable[[str, str], None] | None = None) -> Iterator[None]:
    """Hold the heavy-work lock; say so through *report* if we had to wait.

    Not re-entrant: a thread that already holds the lock and asks again waits
    for itself forever. So an operation that takes a turn inside (Walkthrough
    takes one for its transcription) must not also be marked exclusive=True,
    which would hold the lock around the whole call.
    """
    if not _lock.acquire(blocking=False):
        if report is not None:
            report("info", f"Waiting for another {name} to finish…")
        _lock.acquire()
    try:
        yield
    finally:
        _lock.release()
