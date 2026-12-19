"""Inviting someone: one call makes the person, their tools and limits, the invitation and the email."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.utils import timezone

from utileefy.accounts import audit, invites
from utileefy.accounts.models import AuditEntry, Invitation, Preset, PresetLimit

pytestmark = pytest.mark.django_db

SITE = "https://tools.example.org/"


@pytest.fixture(autouse=True)
def mail_settings(settings):
    settings.EMAIL_HOST = "smtp.example.org"
    settings.SITE_URL = SITE


@pytest.fixture
def family():
    preset = Preset.objects.get(name="Family")
    preset.tools = ["heic-to-jpg", "merge-pdfs"]
    preset.save()
    PresetLimit.objects.create(preset=preset, tool="merge-pdfs", per_3h=2, per_week=10)
    return preset


def test_seeded_presets():
    assert dict(Preset.objects.values_list("name", "space_gb")) == {"Family": 10, "Client": 5}
    assert not PresetLimit.objects.exists()
    assert all(p.tools == [] for p in Preset.objects.all())


def test_invite_with_a_preset_copies_it(family):
    person = invites.invite("Ada@Example.com", "Ada", "Lovelace", family, [], [], None, by="boss@example.com")
    assert person.status == "invited" and person.preset == family
    assert person.user.username == "ada@example.com" and person.user.email == "ada@example.com"
    assert (person.user.first_name, person.user.last_name) == ("Ada", "Lovelace")
    assert not person.user.has_usable_password() and not person.user.is_staff
    assert person.tools == ["heic-to-jpg", "merge-pdfs"] and person.space_gb == 10
    assert list(person.limits.values_list("tool", "per_3h", "per_week")) == [("merge-pdfs", 2, 10)]
    inv = Invitation.objects.get(person=person)
    assert inv.state == "open"
    assert abs((inv.expires - timezone.now()) - timedelta(days=7)) < timedelta(minutes=1)
    entry = AuditEntry.objects.get(action=audit.INVITATION_SENT)
    assert (entry.actor_email, entry.target) == ("boss@example.com", "ada@example.com")


def test_the_email_is_the_site_and_the_account_and_nothing_else(family):
    person = invites.invite("ada@example.com", "", "", family, [], [], None, by="boss@example.com")
    assert len(mail.outbox) == 1
    msg = mail.outbox[0]
    assert msg.to == ["ada@example.com"]
    assert SITE in msg.body
    assert "sign in with this Google account: ada@example.com" in msg.body
    inv = Invitation.objects.get(person=person)
    assert f"/{inv.pk}" not in msg.body and "token" not in msg.body.lower()


def test_hand_picked_tools_and_limits():
    person = invites.invite("bo@example.com", "", "", None, ["split-pdf", "nonsense"],
                            [("split-pdf", None, 5)], 3, by="boss@example.com")
    assert person.preset is None and person.tools == ["split-pdf"] and person.space_gb == 3
    assert list(person.limits.values_list("tool", "per_3h", "per_week")) == [("split-pdf", None, 5)]


def test_editing_the_preset_later_changes_nobody(family):
    person = invites.invite("ada@example.com", "", "", family, [], [], None, by="boss@example.com")
    family.tools = ["split-pdf"]
    family.space_gb = 99
    family.save()
    family.limits.all().delete()
    person.refresh_from_db()
    assert person.tools == ["heic-to-jpg", "merge-pdfs"] and person.space_gb == 10
    assert person.limits.count() == 1


def test_an_email_already_known_is_refused(family):
    invites.invite("ada@example.com", "", "", family, [], [], None, by="boss@example.com")
    with pytest.raises(invites.AlreadyInvited) as err:
        invites.invite("ADA@example.com", "", "", family, [], [], None, by="boss@example.com")
    assert err.value.person.email == "ada@example.com"
    assert User.objects.count() == 1


def test_unconfigured_mail_gives_the_text_to_send(settings, family):
    settings.EMAIL_HOST = ""
    person = invites.invite("ada@example.com", "", "", family, [], [], None, by="boss@example.com")
    result = person.mail  # what happened to the email, for the admin page to say
    assert not result.emailed
    assert SITE in result.text and "sign in with this Google account: ada@example.com" in result.text


def test_renew_gives_a_fresh_seven_days_and_resends(family):
    person = invites.invite("ada@example.com", "", "", family, [], [], None, by="boss@example.com")
    inv = person.invitations.get()
    Invitation.objects.filter(pk=inv.pk).update(sent=timezone.now() - timedelta(days=9),
                                                 expires=timezone.now() - timedelta(days=2))
    inv.refresh_from_db()
    assert inv.state == "expired"
    invites.renew(inv, by="boss@example.com")
    inv.refresh_from_db()
    assert inv.state == "open"
    assert abs((inv.expires - timezone.now()) - timedelta(days=7)) < timedelta(minutes=1)
    assert len(mail.outbox) == 2
    assert AuditEntry.objects.filter(action=audit.INVITATION_RENEWED, target="ada@example.com").count() == 1


def test_revoke(family):
    person = invites.invite("ada@example.com", "", "", family, [], [], None, by="boss@example.com")
    inv = person.invitations.get()
    invites.revoke(inv, by="boss@example.com")
    inv.refresh_from_db()
    assert inv.state == "revoked"
    assert AuditEntry.objects.filter(action=audit.INVITATION_REVOKED, target="ada@example.com").count() == 1


def test_an_accepted_invitation_cannot_be_renewed(family):
    person = invites.invite("ada@example.com", "", "", family, [], [], None, by="boss@example.com")
    inv = person.invitations.get()
    inv.accepted = timezone.now()
    inv.save()
    with pytest.raises(ValueError):
        invites.renew(inv, by="boss@example.com")
