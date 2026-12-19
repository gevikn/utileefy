"""Space: what a person's files take, and whether there is room for more."""

from __future__ import annotations

import shutil
import time
from datetime import datetime, timezone as dt_tz

from django.conf import settings
from django.utils import timezone

from utileefy.accounts import access, usage
from utileefy.accounts.models import Person
from utileefy.web import jobs

FULL = "The box is nearly full; new runs are paused."


def _mine(person: Person):
    """(job folder, expiry) for each job folder that belongs to this person."""
    for job in jobs.owned_by(person.email):
        yield job, jobs.expiry(job)


def used_bytes(person: Person) -> int:
    """What their files take, counting only areas that have not yet expired."""
    now = time.time()
    total = 0
    for job, when in _mine(person):
        for area, ends in when.items():
            if ends is None or ends <= now:
                continue
            total += usage.folder_bytes(job / area)
    return total


def _frees_at(person: Person) -> str:
    """The earliest future expiry among their files, as "Tue 16:42"; "" when none."""
    now = time.time()
    future = [t for _, when in _mine(person) for t in when.values() if t is not None and t > now]
    if not future:
        return ""
    return timezone.localtime(datetime.fromtimestamp(min(future), tz=dt_tz.utc)).strftime("%a %H:%M")


def _used(person: Person, request) -> int:
    """used_bytes, scanned once per request: the guard and the view both ask."""
    if request is None:
        return used_bytes(person)
    memo = request.__dict__.setdefault("_space_used", {})
    if person.pk not in memo:
        memo[person.pk] = used_bytes(person)
    return memo[person.pk]


def check(person: Person | None, incoming_bytes: int, floor_bytes: int | None = None,
          request=None) -> str | None:
    """None when there is room, else the sentence to show.

    *incoming_bytes* is what the person's space sees. *floor_bytes* is what the box's
    disk sees (default: the same); an upload counts double there, spooled then saved.
    Given the *request*, the person's usage is scanned once however often this is asked.

    The admin skips the per-person check. The box floor applies to everyone, but only
    on the VM (Google sign-in): laptop mode promises no limits.
    """
    if person is not None and not access.is_admin(person):
        limit = person.space_gb * 1024 ** 3
        if _used(person, request) + incoming_bytes > limit:
            message = f"This would take you over your {person.space_gb} GB."
            when = _frees_at(person)
            return f"{message} Space frees up at {when}." if when else message
    if access.sign_in_mode() != "google":
        return None
    base = jobs.root()
    base.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(base).free - (incoming_bytes if floor_bytes is None else floor_bytes) < settings.DISK_FLOOR_BYTES:
        return FULL
    return None
