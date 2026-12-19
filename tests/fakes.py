"""Test doubles shared across tests."""

from __future__ import annotations

from typing import Any, Callable, Iterable

from utileefy.media.vision import Moment, Verdict, WriteUp


def _call(source: Any, *args):
    return source(*args) if callable(source) else source


class FakeVision:
    """A Vision with scripted answers; every image it is shown is counted in images_seen."""

    def __init__(self, ask: Callable | None = None, ask_across: Callable | str | None = None,
                 moments: Callable | list | None = None, verdicts: Iterable | Callable | None = None,
                 write_up: Callable | None = None, summary: Callable | str | None = None):
        self._ask = ask
        self._ask_across = ask_across
        self._moments = moments
        self._verdicts = iter(verdicts) if verdicts is not None and not callable(verdicts) else verdicts
        self._write_up = write_up
        self._summary = summary
        self.images_seen = 0
        self.calls: list[tuple] = []
        self.said_at: list[float | None] = []  # write_up's said_at, per call

    def preflight(self):
        """OpenAIVision's key-and-model check; a stand-in always passes it."""

    def ask(self, images, prompt):
        self.images_seen += len(images)
        self.calls.append(("ask", len(images), prompt))
        if self._ask:
            return self._ask(images, prompt)
        return [f"described {i}" for i in range(len(images))]

    def ask_across(self, images, prompt):
        self.images_seen += len(images)
        self.calls.append(("ask_across", len(images), prompt))
        if self._ask_across is None:
            return "across answer"
        return _call(self._ask_across, images, prompt)

    def find_moments(self, lines, focus, budget, duration):
        self.calls.append(("find_moments", len(lines)))
        if self._moments is None:
            return [Moment(1, "comment", lines[0].speaker if lines else "", [lines[0].id] if lines else [],
                           "a moment", 0.0, min(duration, 5.0), 1)]
        return _call(self._moments, lines, focus, budget, duration)

    def check(self, moment, quote, images):
        self.images_seen += len(images)
        self.calls.append(("check", moment.id, len(images)))
        if self._verdicts is None:
            return Verdict(moment.id, True, list(range(len(images))), None, None, "")
        if callable(self._verdicts):
            return self._verdicts(moment, quote, images)
        return next(self._verdicts)

    def write_up(self, moment, quote, images, notes, said_at=None):
        self.images_seen += len(images)
        self.calls.append(("write_up", moment.id, len(images)))
        self.said_at.append(said_at)
        if self._write_up:
            return self._write_up(moment, quote, images, notes)
        return WriteUp(moment.id, "on screen", "asked", [])

    def summarize(self, moments, writeups):
        self.calls.append(("summarize", len(moments)))
        return _call(self._summary, moments, writeups) if self._summary is not None else "summary"
