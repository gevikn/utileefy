"""The audit log: who did what, from where, and when. Keys never reach it."""

from __future__ import annotations

from django.conf import settings
from django.utils import timezone

from utileefy.accounts.models import AuditEntry
from utileefy.runctx import redact

SIGN_IN = "sign-in"
SIGN_IN_REFUSED = "sign-in refused"
SIGN_OUT = "sign-out"
RUN_STARTED = "run started"
RUN_REFUSED = "run refused"
INVITATION_SENT = "invitation sent"
INVITATION_RENEWED = "invitation renewed"
INVITATION_REVOKED = "invitation revoked"
INVITATION_ACCEPTED = "invitation accepted"
PERSON_SUSPENDED = "person suspended"
PERSON_ACTIVATED = "person activated"
PERSON_DELETED = "person deleted"
TOOLS_CHANGED = "tools changed"
LIMITS_CHANGED = "limits changed"
EMAIL_CHANGED = "email changed"
ADMIN_REMOVED = "admin removed"
KEY_ADDED = "key added"
KEY_REPLACED = "key replaced"
KEY_REMOVED = "key removed"

ACTIONS = (
    SIGN_IN, SIGN_IN_REFUSED, SIGN_OUT, RUN_STARTED, RUN_REFUSED,
    INVITATION_SENT, INVITATION_RENEWED, INVITATION_REVOKED, INVITATION_ACCEPTED,
    PERSON_SUSPENDED, PERSON_ACTIVATED, PERSON_DELETED, TOOLS_CHANGED,
    LIMITS_CHANGED, KEY_ADDED, KEY_REPLACED, KEY_REMOVED, EMAIL_CHANGED, ADMIN_REMOVED,
)


def client_ip(request) -> str:
    if settings.TRUST_PROXY:
        forwarded = request.META.get("HTTP_CF_CONNECTING_IP", "").strip()
        if forwarded:
            return forwarded
        # The trusted proxy appends the address it saw; hops to its left are the client's to forge.
        hops = [h.strip() for h in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")]
        if hops[-1]:
            return hops[-1]
    return request.META.get("REMOTE_ADDR", "")


# Defence in depth: anything shaped like an API key or session token is blanked before it is stored.
_redact = redact


def _signed_in_email(request) -> str:
    user = getattr(request, "user", None) if request is not None else None
    if user is not None and user.is_authenticated:
        return (user.email or "").lower()
    return ""


def record(request_or_none, action: str, actor_email: str = "", target: str = "", detail: str = "") -> AuditEntry:
    """Append one entry. actor_email defaults to the signed-in person's email, and ip comes from the request."""
    if not actor_email:
        actor_email = _signed_in_email(request_or_none)
    ip = client_ip(request_or_none) if request_or_none is not None else ""
    return AuditEntry.objects.create(
        time=timezone.now(),
        actor_email=actor_email,
        ip=ip,
        action=action,
        target=_redact(target)[:254],
        detail=_redact(detail),
    )
