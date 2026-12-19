"""Who is asking: the person behind a request, and whether they are the admin."""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError

from utileefy.accounts.models import Person
from utileefy.tools import TOOLS
from utileefy.web import jobs

LOCAL_USERNAME = "local"
SESSION_EPOCH = "person_epoch"


def sign_in_mode() -> str:
    """"google" or "laptop"; anything in between refuses to run.

    Laptop mode makes every visitor the local superuser, so it must never be
    the accident of a blank variable on a deployed box: it needs both Google
    credentials AND the admin email unset. Half a configuration is an error.
    """
    have = {
        "UTILEEFY_GOOGLE_CLIENT_ID": bool(getattr(settings, "GOOGLE_CLIENT_ID", "")),
        "UTILEEFY_GOOGLE_CLIENT_SECRET": bool(getattr(settings, "GOOGLE_CLIENT_SECRET", "")),
    }
    have["UTILEEFY_ADMIN_EMAIL"] = bool(getattr(settings, "ADMIN_EMAIL", ""))
    if all(have.values()):
        return "google"
    if not any(have.values()):
        return "laptop"
    missing = ", ".join(name for name, present in have.items() if not present)
    raise ImproperlyConfigured(
        f"Google sign-in is half configured: {missing} is not set. Set both Google credentials "
        "and UTILEEFY_ADMIN_EMAIL, or unset all three for laptop mode.")


def check_startup() -> str:
    """The sign-in mode, after the checks that must stop the app at startup.

    Google mode is the shared box: its database must not live in the temp dir, where
    the default would put it, so UTILEEFY_DATA_DIR is required there."""
    mode = sign_in_mode()
    if mode == "google" and not getattr(settings, "DATA_DIR_SET", False):
        raise ImproperlyConfigured(
            "UTILEEFY_DATA_DIR is not set. With Google sign-in, point it at a lasting folder for the "
            "database (people, runs, audit); the default is in the temp dir.")
    return mode


def every_tool() -> list[str]:
    return [t.slug for t in TOOLS]


def allowed_tools(person: Person | None) -> set[str]:
    """Slugs this person may use: the admin every tool, a member their own list."""
    if person is None:
        return set()
    if is_admin(person):
        return set(every_tool())
    return set(every_tool()) & set(person.tools or [])


def may_use(person: Person | None, slug: str) -> bool:
    return slug in allowed_tools(person)


def current_person(request) -> Person | None:
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    try:
        return user.person
    except Person.DoesNotExist:
        return None


def is_admin(person: Person | None) -> bool:
    return bool(person is not None and person.user.is_superuser)


def owns(person: Person | None, job_id: str) -> bool:
    """May this person see and touch this job? The admin every job (laptop mode's
    local admin included); anyone else only a job whose owner file is their
    email. A job with no owner recorded is the admin's alone, and a person with
    no email owns nothing."""
    if person is None:
        return False
    if is_admin(person):
        return True
    owner = jobs.owner_of(job_id)
    return bool(owner) and owner == person.email


_local: User | None = None


def forget_local_admin() -> None:
    """Drop the remembered local admin (tests, whose database is rolled back between them)."""
    global _local
    _local = None


def local_admin() -> User:
    """Laptop mode's one user: a superuser with a person, made on first use.

    It has no email and no usable password, so neither Google sign-in nor the
    admin's password form can ever reach it; only laptop mode hands it out.
    Made once at startup, then remembered for the life of the process, so a
    request (a stylesheet included) costs no query for it.
    """
    global _local
    if _local is None:
        for attempt in (1, 2):  # two first requests at once: the loser's create collides, then finds it
            try:
                _local = _ensure_local_admin()
                break
            except IntegrityError:
                if attempt == 2:
                    raise
    return _local


def _ensure_local_admin() -> User:
    user, created = User.objects.get_or_create(
        username=LOCAL_USERNAME, defaults={"is_superuser": True, "is_staff": True, "email": ""})
    if created:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    elif not (user.is_superuser and user.is_staff and user.is_active):
        user.is_superuser = user.is_staff = user.is_active = True
        user.save(update_fields=["is_superuser", "is_staff", "is_active"])
    Person.objects.get_or_create(user=user, defaults={"status": "active", "tools": every_tool()})
    return user
