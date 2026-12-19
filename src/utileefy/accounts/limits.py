"""Per-tool run limits over a rolling 3 hours and 7 days."""

from __future__ import annotations

import threading
import uuid
from datetime import timedelta

from django.utils import timezone

from utileefy.accounts import access, usage
from utileefy.accounts.models import Limit, Person, RunRecord
from utileefy.tools import Tool

_LOCK = threading.Lock()
COUNTED = ("running", "done", "failed")  # a refused run never counts
WINDOWS = (
    ("per_3h", timedelta(hours=3), "in the last 3 hours", "%H:%M"),
    ("per_week", timedelta(days=7), "this week", "%a %H:%M"),
)


def check(person: Person | None, tool: Tool, now=None) -> str | None:
    """None when the run may start, else the sentence to show the person."""
    if person is None or access.is_admin(person) or not tool.on_box:
        return None
    limit = Limit.objects.filter(person=person, tool=tool.slug).first()
    if limit is None:
        return None
    now = now or timezone.now()
    worst = None  # (when the slot frees, message): the window that keeps them waiting longest
    for field, window, words, fmt in WINDOWS:
        cap = getattr(limit, field)
        if cap is None:
            continue
        if cap == 0:
            return f"{tool.title} isn't available to you right now."
        starts = list(RunRecord.objects.filter(person=person, tool=tool.slug, state__in=COUNTED,
                                               started__gt=now - window)
                      .order_by("started").values_list("started", flat=True))
        if len(starts) >= cap:
            # The run that frees a slot is the (len - cap + 1)th oldest.
            frees = starts[len(starts) - cap] + window
            n = len(starts)
            message = (f"You've used {tool.title} {n} time{'' if n == 1 else 's'} {words}. "
                       f"Your next run is allowed at {timezone.localtime(frees).strftime(fmt)}.")
            if worst is None or frees > worst[0]:
                worst = (frees, message)
    return worst[1] if worst else None


def admit(person: Person | None, tool: Tool | None, tool_slug: str, op_key: str, own_key: bool = False, now=None):
    """Check and, when allowed, write the "running" record, as one step.

    Held under a lock so two requests at cap-1 cannot both pass. Returns
    (message, record): a message means refused (and a refused record is kept);
    otherwise the record is a running one under a placeholder job id, which the
    caller renames to the real job (usage.rename) or drops (usage.discard).
    *own_key* says the run will use the person's own OpenAI key.
    """
    with _LOCK:
        message = check(person, tool, now=now) if tool is not None else None
        if message:
            usage.refused(person, tool_slug, op_key, message)
            return message, None
        return None, usage.started(f"pending-{uuid.uuid4().hex}", person, tool_slug, op_key, own_key=own_key)
