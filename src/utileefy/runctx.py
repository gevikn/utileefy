"""The OpenAI key the current run may use.

A web run sets it for its own thread (utileefy.web.runs wraps execute() in
use_key), so a member's run only ever sees that member's key. Outside any run
(the command line, laptop mode, the admin) there is nothing set, and the
server's OPENAI_API_KEY is used.

use_key(None) means "the server's key"; use_key("") means "no key at all",
which is what a member's run that needs no key gets, so it can never fall back
to the server's. Context variables do not cross into new threads: anything a
run starts in another thread must be handed the key, not read it there.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

# Anything shaped like an API key or session token, for redact().
_SECRET = re.compile(r"\b(?:sk|sess)-[\w-]{6,}")

_key: ContextVar[str | None] = ContextVar("utileefy_openai_key", default=None)


@contextmanager
def use_key(value: str | None) -> Iterator[None]:
    token = _key.set(value)
    try:
        yield
    finally:
        _key.reset(token)


def openai_key() -> str:
    value = _key.get()
    if value is None:
        return os.environ.get("OPENAI_API_KEY", "")
    return value


def redact(text: str) -> str:
    """*text* with anything key-shaped blanked: for logs, errors and records."""
    return _SECRET.sub("[key]", text or "")
