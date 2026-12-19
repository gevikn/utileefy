"""Inviting someone: the person, their tools and limits, the invitation and the email, in one step.

The email carries nothing secret: the site's address and the Google account to
sign in with. What lets them in is that their email is on an open invitation,
so a forwarded email is useless to anyone else. With no mail server set up the
message goes to the console, and the admin page shows the text to send by hand.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from utileefy.accounts import audit
from utileefy.accounts.models import Invitation, Limit, Person, Preset
from utileefy.tools import BY_SLUG, TOOLS

logger = logging.getLogger(__name__)

DAYS = 7
SUBJECT = "You're invited to utileefy"
ADMIN_EMAIL_TAKEN = "That is the admin's email (UTILEEFY_ADMIN_EMAIL); it can't be given to anyone else."


class AlreadyInvited(Exception):
    """This email already has a person; carries that person, so the admin can go straight to them."""

    def __init__(self, person: Person):
        super().__init__(f"{person.email} already has a person page")
        self.person = person


@dataclass(frozen=True)
class Mail:
    """What happened to an invitation email: sent, or the text the admin should send."""
    emailed: bool
    text: str
    error: str = ""


def mail_configured() -> bool:
    return bool(getattr(settings, "EMAIL_HOST", ""))


def site_url(fallback: str = "") -> str:
    return getattr(settings, "SITE_URL", "") or fallback or "/"


def message(email: str, expires, site: str) -> str:
    until = timezone.localtime(expires).strftime("%a %d %b")
    return (f"You're invited to utileefy, a set of file tools.\n\n"
            f"Open {site}\n"
            f"and sign in with this Google account: {email}\n\n"
            f"The invitation is open until {until}.\n")


def _send(invitation: Invitation, site: str) -> Mail:
    email = invitation.person.email
    text = message(email, invitation.expires, site)
    try:
        send_mail(SUBJECT, text, settings.DEFAULT_FROM_EMAIL, [email])
    except Exception as err:  # a mail server that is down must not lose the invitation
        logger.warning("invitation email to %s failed: %s", email, err.__class__.__name__)
        return Mail(False, text, f"the mail server refused it ({err.__class__.__name__})")
    return Mail(mail_configured(), text)


def _sent_detail(result: Mail) -> str:
    if result.emailed:
        return "emailed"
    return result.error or "not emailed: no mail server set up; the text was shown to the admin"


def clean_tools(tools) -> list[str]:
    """Known tool slugs, in shelf order, without repeats."""
    wanted = set(tools or [])
    return [t.slug for t in TOOLS if t.slug in wanted]


def clean_limits(limits) -> list[tuple[str, int | None, int | None]]:
    """(tool, per 3 hours, per week) for known tools, the last row for a tool winning; all-blank rows dropped."""
    rows: dict[str, tuple[str, int | None, int | None]] = {}
    for tool, per_3h, per_week in limits or []:
        if tool in BY_SLUG and (per_3h is not None or per_week is not None):
            rows[tool] = (tool, per_3h, per_week)
    return list(rows.values())


def invite(email: str, first: str, last: str, preset: Preset | None, tools: list[str],
           limits: list[tuple[str, int | None, int | None]], space_gb: int | None, by: str,
           request=None, site: str = "") -> Person:
    """Create the person (invited), their tools, limits and space, the invitation, and send the email.

    A preset is copied: its tools, limits and space become the person's own
    (an explicit *space_gb* still wins). Without one, the hand-picked *tools*
    and *limits* are used. The result of sending is on ``person.mail``.
    """
    email = (email or "").strip().lower()
    if not email:
        raise ValueError("an email is needed")
    with transaction.atomic():
        known = Person.objects.select_related("user").filter(user__email__iexact=email).first()
        if known is not None:
            raise AlreadyInvited(known)
        if settings.ADMIN_EMAIL and email == settings.ADMIN_EMAIL:
            raise ValueError(ADMIN_EMAIL_TAKEN)
        if User.objects.filter(username__iexact=email).exists():
            raise ValueError(f"{email} is already a user name here")
        if preset is not None:
            tools = list(preset.tools or [])
            limits = list(preset.limits.values_list("tool", "per_3h", "per_week"))
            space = space_gb if space_gb is not None else preset.space_gb
        else:
            space = space_gb if space_gb is not None else 5
        user = User(username=email, email=email, first_name=(first or "").strip()[:150],
                    last_name=(last or "").strip()[:150])
        user.set_unusable_password()
        user.save()
        person = Person.objects.create(user=user, status="invited", preset=preset,
                                       tools=clean_tools(tools), space_gb=space)
        Limit.objects.bulk_create(Limit(person=person, tool=t, per_3h=a, per_week=b)
                                  for t, a, b in clean_limits(limits))
        now = timezone.now()
        invitation = Invitation.objects.create(person=person, sent=now, expires=now + timedelta(days=DAYS))
    person.mail = _send(invitation, site_url(site))
    audit.record(request, audit.INVITATION_SENT, actor_email=by, target=email,
                 detail=f"preset {preset.name}; {_sent_detail(person.mail)}" if preset else _sent_detail(person.mail))
    return person


def renew(invitation: Invitation, by: str = "", request=None, site: str = "") -> Mail:
    """A fresh 7 days from now, and the email again. An accepted invitation has nothing to renew."""
    if invitation.accepted is not None:
        raise ValueError("this invitation was already accepted")
    now = timezone.now()
    invitation.sent, invitation.expires, invitation.revoked = now, now + timedelta(days=DAYS), False
    invitation.save(update_fields=["sent", "expires", "revoked"])
    result = _send(invitation, site_url(site))
    audit.record(request, audit.INVITATION_RENEWED, actor_email=by, target=invitation.person.email,
                 detail=_sent_detail(result))
    return result


def revoke(invitation: Invitation, by: str = "", request=None) -> None:
    """Their email no longer gets them in. The invitation stays listed, as revoked."""
    if invitation.revoked:
        return
    invitation.revoked = True
    invitation.save(update_fields=["revoked"])
    audit.record(request, audit.INVITATION_REVOKED, actor_email=by, target=invitation.person.email)


def latest(person: Person) -> Invitation | None:
    return person.invitations.order_by("-sent", "-pk").first()
