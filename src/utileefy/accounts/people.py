"""What the admin does to a person: suspend, activate, delete, change their email.

Each one is audited. Suspending or deleting yourself, or the last active admin,
is refused (see refusal), so the site can never lock its own admin out.
"""

from __future__ import annotations

import shutil

from django.contrib.auth.models import User
from django.db import transaction

from utileefy.accounts import audit, signin
from utileefy.accounts.models import AuditEntry, Limit, Person, RunRecord
from utileefy.tools import title
from utileefy.web import jobs


def _active_admins() -> set[int]:
    return set(Person.objects.filter(user__is_superuser=True, status="active").values_list("pk", flat=True))


def busy(person: Person) -> bool:
    """A run of theirs is still going: recorded as running, or live in this process."""
    from utileefy.web import runs  # here: runs imports history, which imports jobs

    if person.email and RunRecord.objects.filter(state="running", email=person.email).exists():
        return True
    if RunRecord.objects.filter(state="running", person=person).exists():
        return True
    for job in jobs.owned_by(person.email):
        live = runs.get(job.name)
        if live is not None and live.state in ("queued", "running"):
            return True
    return False


def refusal(actor: Person | None, targets, verb: str) -> str | None:
    """Why *actor* may not *verb* ("suspend" / "delete") these people, or None when they may."""
    targets = list(targets)
    ids = {p.pk for p in targets}
    if actor is not None and actor.pk in ids:
        return f"You can't {verb} yourself."
    admins = _active_admins()
    if admins and admins <= ids:
        return f"You can't {verb} the last active admin."
    if verb == "delete":
        running = [p.email or "(local admin)" for p in targets if busy(p)]
        if running:
            return (f"{', '.join(running)} {'has a run' if len(running) == 1 else 'have runs'} running; "
                    "delete once it finishes.")
    return None


def previous_emails(person: Person) -> dict[str, object]:
    """{old email: when it stopped being theirs}, followed back through every email change."""
    found: dict[str, object] = {}
    frontier = [person.email] if person.email else []
    while frontier:
        current = frontier.pop()
        for entry in AuditEntry.objects.filter(action=audit.EMAIL_CHANGED, target=current):
            old = entry.detail.split(" → ")[0].strip().lower()
            if old and old != person.email and old not in found:
                found[old] = entry.time
                frontier.append(old)
    return found


def suspend(person: Person, request=None, by: str = "") -> bool:
    """Suspended, and signed out everywhere on their next request. False when they already were."""
    if person.status == "suspended":
        return False
    person.status = "suspended"
    person.save(update_fields=["status"])
    signin.end_sessions(person)
    audit.record(request, audit.PERSON_SUSPENDED, actor_email=by, target=person.email)
    return True


def activate(person: Person, request=None, by: str = "") -> bool:
    if person.status == "active":
        return False
    before = person.status
    person.status = "active"
    person.save(update_fields=["status"])
    audit.record(request, audit.PERSON_ACTIVATED, actor_email=by, target=person.email, detail=f"was {before}")
    return True


def forget_files(email: str) -> int:
    """Delete this email's files. A job that ran keeps its run.json, owned by nobody (so the admin
    only): someone later invited with the same email never inherits the old history. A staged
    upload that never ran goes whole. Returns how many job folders were touched."""
    n = 0
    for job in list(jobs.owned_by(email)):
        if (job / "run.json").is_file():
            for area in ("in", "out"):
                shutil.rmtree(job / area, ignore_errors=True)
            (job / jobs.OWNER).write_text("", encoding="utf-8")
        else:
            shutil.rmtree(job, ignore_errors=True)
        n += 1
    return n


def delete(person: Person, request=None, by: str = "") -> None:
    """Their account, tools, limits, keys and invitations go, and their files. Run records keep
    the email they had (the person link is cleared) and audit entries stay."""
    email = person.email
    with transaction.atomic():
        User.objects.filter(pk=person.user_id).delete()  # cascades to the person and what hangs off it
        audit.record(request, audit.PERSON_DELETED, actor_email=by, target=email)
    forget_files(email)


def change_email(person: Person, new: str, request=None, by: str = "") -> bool:
    """A new email for this person: sign-in, their jobs and their user name follow it.

    Google's account id pinned at their first sign-in belongs to the old
    address, so it is cleared, and their sessions end.
    """
    new = (new or "").strip().lower()
    old = person.email
    if not new or new == old:
        return False
    user = person.user
    user.email = new
    if user.username.lower() == old:
        user.username = new
    user.save(update_fields=["email", "username"])
    if person.sub:
        person.sub = ""
        person.save(update_fields=["sub"])
    signin.end_sessions(person)
    for job in list(jobs.owned_by(old)):
        (job / jobs.OWNER).write_text(new, encoding="utf-8")
    audit.record(request, audit.EMAIL_CHANGED, actor_email=by, target=new, detail=f"{old} → {new}")
    return True


def tools_detail(before, after) -> str:
    """ "Merge PDFs, Split a PDF → Merge PDFs, HEIC to JPG", in titles, "none" for an empty list."""
    def names(slugs):
        return ", ".join(title(s) for s in slugs) or "none"
    return f"{names(before)} → {names(after)}"


def limits_of(rows) -> dict[str, tuple]:
    """{tool: (per 3 hours, per week)} from Limit/PresetLimit rows or (tool, a, b) tuples."""
    out = {}
    for row in rows:
        tool, a, b = row if isinstance(row, tuple) else (row.tool, row.per_3h, row.per_week)
        out[tool] = (a, b)
    return out


def limits_detail(before: dict, after: dict) -> str:
    def one(limits):
        if not limits:
            return "none"
        def n(v):
            return "-" if v is None else str(v)
        return "; ".join(f"{title(t)} {n(a)}/3h {n(b)}/week" for t, (a, b) in sorted(limits.items()))
    return f"{one(before)} → {one(after)}"


def apply_preset(person: Person, request=None, by: str = "") -> bool:
    """Overwrite this person's tools, limits and space with their preset's. True when anything changed."""
    preset = person.preset
    if preset is None:
        return False
    changed = False
    new_tools = list(preset.tools or [])
    if list(person.tools or []) != new_tools:
        audit.record(request, audit.TOOLS_CHANGED, actor_email=by, target=person.email,
                     detail=f"preset {preset.name}: {tools_detail(person.tools or [], new_tools)}")
        changed = True
    before = limits_of(person.limits.all())
    after = limits_of(preset.limits.all())
    with transaction.atomic():
        person.tools = new_tools
        space_changed = person.space_gb != preset.space_gb
        person.space_gb = preset.space_gb
        person.save(update_fields=["tools", "space_gb"])
        if before != after:
            person.limits.all().delete()
            Limit.objects.bulk_create(Limit(person=person, tool=t, per_3h=a, per_week=b)
                                      for t, (a, b) in after.items())
    if before != after:
        audit.record(request, audit.LIMITS_CHANGED, actor_email=by, target=person.email,
                     detail=f"preset {preset.name}: {limits_detail(before, after)}")
        changed = True
    return changed or space_changed
