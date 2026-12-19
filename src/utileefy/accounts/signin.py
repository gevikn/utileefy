"""Who may sign in: an active person, an open invitation, or the admin.

Google has already vouched for the email (verified) by the time `decide` runs;
this decides whether that email is one of ours. Matching is case-insensitive,
and emails are stored lowercased. The first successful sign-in pins Google's
`sub` (the account id) on the person; after that, the same email from a
different Google account is refused.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from utileefy.accounts import audit
from utileefy.accounts.access import SESSION_EPOCH, every_tool
from utileefy.accounts.models import Invitation, Person

NOT_INVITED = "not invited"
EMAIL_NOT_VERIFIED = "email not verified"
DIFFERENT_ACCOUNT = "different Google account"


def _is_admin_email(email: str) -> bool:
    return bool(settings.ADMIN_EMAIL) and email == settings.ADMIN_EMAIL


def _person_for(email: str) -> Person | None:
    """The one person with this email; an ambiguous match is no match."""
    matches = list(Person.objects.select_related("user").filter(user__email__iexact=email)[:2])
    return matches[0] if len(matches) == 1 else None


def _open_invitation(person: Person) -> Invitation | None:
    return (person.invitations
            .filter(revoked=False, accepted__isnull=True, expires__gt=timezone.now())
            .order_by("-sent")
            .first())


def _bootstrap_admin(email: str) -> Person | None:
    """The admin's person, adopting an existing user by email or username, else a new one."""
    users = list(User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email))[:2])
    if len(users) > 1:
        return None
    if users:
        user = users[0]
    else:
        user = User(username=email, email=email)
        user.set_unusable_password()
        user.save()
    person, _ = Person.objects.get_or_create(user=user, defaults={"status": "active", "tools": every_tool()})
    return person


def _make_admin(person: Person, email: str, request) -> Person:
    """UTILEEFY_ADMIN_EMAIL names the admin: always active, superuser and staff, no password."""
    user = person.user
    if not (user.email == email and user.is_superuser and user.is_staff and user.is_active
            and not user.has_usable_password()):
        user.email = email
        user.is_superuser = user.is_staff = user.is_active = True
        user.set_unusable_password()
        user.save()
    if person.status != "active":
        person.status = "active"
        person.save(update_fields=["status"])
        audit.record(request, audit.PERSON_ACTIVATED, actor_email=email, target=email,
                     detail="admin signed in with Google")
    return person


def demote_other_admins() -> int:
    """Take admin rights from every user whose email is not UTILEEFY_ADMIN_EMAIL; returns how many.

    Changing that variable names a new admin but would leave the old one a superuser.
    The demoted stay active members, their person as it was. Google mode only."""
    if not settings.ADMIN_EMAIL:
        return 0
    stale = (User.objects.filter(Q(is_superuser=True) | Q(is_staff=True))
             .exclude(email__iexact=settings.ADMIN_EMAIL))
    n = 0
    for user in stale:
        user.is_superuser = user.is_staff = False
        user.save(update_fields=["is_superuser", "is_staff"])
        audit.record(None, audit.ADMIN_REMOVED, actor_email=settings.ADMIN_EMAIL,
                     target=(user.email or user.username).lower(), detail="no longer UTILEEFY_ADMIN_EMAIL")
        n += 1
    return n


def prepare() -> None:
    """At startup, after migrate: the one-time housekeeping each sign-in mode needs."""
    from utileefy.accounts import access

    if access.sign_in_mode() == "google":
        demote_other_admins()
    else:
        access.local_admin()


def _accept(person: Person, invitation: Invitation, email: str, request) -> bool:
    """Accept the invitation exactly once; True only for the request that accepted it."""
    now = timezone.now()
    changed = (Invitation.objects
               .filter(pk=invitation.pk, accepted__isnull=True, revoked=False, expires__gt=now)
               .update(accepted=now))
    if not changed:
        return False
    person.status = "active"
    person.save(update_fields=["status"])
    if person.user.email != email:
        person.user.email = email
        person.user.save(update_fields=["email"])
    audit.record(request, audit.INVITATION_ACCEPTED, actor_email=email, target=email)
    return True


def _member(person: Person, email: str, request) -> Person | None:
    if person.status == "active":
        return person
    if person.status != "invited":
        return None  # suspended: an open invitation does not undo a suspension
    invitation = _open_invitation(person)
    if invitation is None:
        return None
    if not _accept(person, invitation, email, request):
        person.refresh_from_db(fields=["status"])  # another request accepted it first
        return person if person.status == "active" else None
    return person


def check(email: str, request=None, sub: str = "") -> tuple[Person | None, str]:
    """(person, "") to let this Google account in, or (None, why) to refuse it."""
    email = (email or "").strip().lower()
    if not email:
        return None, NOT_INVITED
    admin = _is_admin_email(email)
    with transaction.atomic():
        person = _person_for(email)
        if person is None and admin:
            person = _bootstrap_admin(email)
        if person is None:
            return None, NOT_INVITED
        if person.sub and person.sub != sub:
            return None, DIFFERENT_ACCOUNT
        person = _make_admin(person, email, request) if admin else _member(person, email, request)
        demote_other_admins()
        if person is None:
            return None, NOT_INVITED
        if sub and not person.sub:
            person.sub = sub
            person.save(update_fields=["sub"])
    return person, ""


def decide(email: str, request=None, sub: str = "") -> Person | None:
    """The person this verified Google email signs in as, or None to refuse."""
    return check(email, request, sub)[0]


def end_sessions(person: Person) -> None:
    """Sign this person out everywhere: every session cookie carries the old epoch."""
    Person.objects.filter(pk=person.pk).update(session_epoch=F("session_epoch") + 1)
    person.refresh_from_db(fields=["session_epoch"])


def remember_epoch(sender, request, user, **kwargs) -> None:
    """On every login, stamp the session with the person's current epoch."""
    session = getattr(request, "session", None)
    if session is None:
        return
    epoch = Person.objects.filter(user=user).values_list("session_epoch", flat=True).first()
    if epoch is not None:
        session[SESSION_EPOCH] = epoch
