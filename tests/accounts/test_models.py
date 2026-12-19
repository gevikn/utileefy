from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.utils import timezone

from utileefy.accounts.models import Invitation, Limit, Person, Preset, PresetLimit, RunRecord

pytestmark = pytest.mark.django_db


@pytest.fixture
def person():
    user = User.objects.create_user("a@Example.com", email="A@Example.com")
    return Person.objects.create(user=user, status="invited")


def test_person_email_is_lowercased(person):
    assert person.email == "a@example.com"
    assert person.space_gb == 5 and person.tools == []


def _invite(person, **kw):
    now = timezone.now()
    return Invitation.objects.create(person=person, sent=now, expires=now + timedelta(days=7), **kw)


def test_invitation_states(person):
    inv = _invite(person)
    assert inv.state == "open"
    inv.expires = timezone.now() - timedelta(seconds=1)
    assert inv.state == "expired"
    inv.revoked = True
    assert inv.state == "revoked"
    inv.revoked = False
    inv.accepted = timezone.now()
    assert inv.state == "accepted"


def test_limit_unique_per_person_tool(person):
    Limit.objects.create(person=person, tool="pdf", per_3h=3)
    with pytest.raises(IntegrityError), transaction.atomic():
        Limit.objects.create(person=person, tool="pdf", per_week=9)


def test_run_record_survives_user_deletion(person):
    RunRecord.objects.create(
        job="j1", person=person, email=person.email, tool="pdf", op="x",
        started=timezone.now(), state="done", own_key=False,
    )
    person.user.delete()
    rec = RunRecord.objects.get(job="j1")
    assert rec.person is None and rec.email == "a@example.com"


# A transactional test ends in a flush, which empties the migration-seeded presets; the
# post_migrate hook in tests/conftest.py puts them back for whatever runs next.
transactional = pytest.mark.django_db(transaction=True)


@transactional
def test_the_accounts_migrations_reverse_to_zero_and_back():
    """migrate accounts zero must work, so the preset seed's reverse must too."""
    from django.core.management import call_command

    from utileefy.accounts.models import Preset

    call_command("migrate", "accounts", "zero", verbosity=0)
    call_command("migrate", "accounts", verbosity=0)
    assert dict(Preset.objects.values_list("name", "space_gb")) == {"Family": 10, "Client": 5}


def _reverse_to_0003_and_forward():
    from django.core.management import call_command

    call_command("migrate", "accounts", "0003", verbosity=0)
    names = set(Preset.objects.values_list("name", flat=True))
    call_command("migrate", "accounts", verbosity=0)
    return names


@transactional
def test_reversing_the_seed_removes_untouched_presets_and_forward_recreates_them():
    assert _reverse_to_0003_and_forward() == set()
    assert dict(Preset.objects.values_list("name", "space_gb")) == {"Family": 10, "Client": 5}


@transactional
def test_reversing_the_seed_keeps_a_preset_that_has_tools():
    Preset.objects.filter(name="Family").update(tools=["pdf"])
    assert _reverse_to_0003_and_forward() == {"Family"}
    assert Preset.objects.get(name="Family").tools == ["pdf"]


@transactional
def test_reversing_the_seed_keeps_a_preset_that_has_a_limit():
    PresetLimit.objects.create(preset=Preset.objects.get(name="Client"), tool="pdf", per_week=3)
    assert _reverse_to_0003_and_forward() == {"Client"}
    assert PresetLimit.objects.filter(preset__name="Client").count() == 1


@transactional
def test_reversing_the_seed_keeps_a_preset_a_person_was_given():
    user = User.objects.create_user("b@example.com", email="b@example.com")
    Person.objects.create(user=user, status="invited", preset=Preset.objects.get(name="Family"))
    assert _reverse_to_0003_and_forward() == {"Family"}
    assert Person.objects.get(user=user).preset.name == "Family"
