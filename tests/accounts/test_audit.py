from __future__ import annotations

import pytest
from django.contrib.auth.models import AnonymousUser, User
from django.test import RequestFactory

from utileefy.accounts import audit
from utileefy.accounts.models import AuditEntry

pytestmark = pytest.mark.django_db


def _request(**extra):
    return RequestFactory().get("/", **extra)


def test_client_ip_uses_cf_header_when_trusted(settings):
    settings.TRUST_PROXY = True
    request = _request(HTTP_CF_CONNECTING_IP="203.0.113.9", REMOTE_ADDR="10.0.0.1")
    assert audit.client_ip(request) == "203.0.113.9"


def test_client_ip_uses_the_last_forwarded_for_hop_when_trusted(settings):
    # The proxy appends the address it saw; anything to its left came from the client.
    settings.TRUST_PROXY = True
    request = _request(HTTP_X_FORWARDED_FOR="1.2.3.4, 198.51.100.7", REMOTE_ADDR="10.0.0.1")
    assert audit.client_ip(request) == "198.51.100.7"


def test_client_ip_prefers_cf_header_over_forwarded_for(settings):
    settings.TRUST_PROXY = True
    request = _request(HTTP_CF_CONNECTING_IP="203.0.113.9", HTTP_X_FORWARDED_FOR="198.51.100.7",
                       REMOTE_ADDR="10.0.0.1")
    assert audit.client_ip(request) == "203.0.113.9"


def test_client_ip_ignores_forwarded_for_when_not_trusted(settings):
    settings.TRUST_PROXY = False
    request = _request(HTTP_X_FORWARDED_FOR="198.51.100.7", REMOTE_ADDR="10.0.0.1")
    assert audit.client_ip(request) == "10.0.0.1"


def test_client_ip_ignores_cf_header_when_not_trusted(settings):
    settings.TRUST_PROXY = False
    request = _request(HTTP_CF_CONNECTING_IP="203.0.113.9", REMOTE_ADDR="10.0.0.1")
    assert audit.client_ip(request) == "10.0.0.1"


def test_record_redacts_keys_in_detail_and_target(settings):
    settings.TRUST_PROXY = False
    entry = audit.record(None, audit.KEY_ADDED, target="sk-proj-abcdef123456", detail="used sk-abc123 and sess-XYZ98765 here")
    assert isinstance(entry, AuditEntry)
    entry.refresh_from_db()
    assert "sk-abc123" not in entry.detail and "sess-XYZ98765" not in entry.detail
    assert entry.detail == "used [key] and [key] here"
    assert entry.target == "[key]"


def test_record_keeps_ordinary_text(settings):
    settings.TRUST_PROXY = False
    entry = audit.record(None, audit.SIGN_IN, target="task-list risk-review")
    assert entry.target == "task-list risk-review"
    assert entry.action == "sign-in"


def test_record_takes_ip_and_signed_in_actor(settings):
    settings.TRUST_PROXY = False
    user = User.objects.create_user("Ann@Example.com", email="Ann@Example.com")
    request = _request(REMOTE_ADDR="192.0.2.7")
    request.user = user
    entry = audit.record(request, audit.SIGN_IN)
    assert entry.actor_email == "ann@example.com"
    assert entry.ip == "192.0.2.7"
    assert entry.time is not None


def test_record_anonymous_actor_is_blank(settings):
    settings.TRUST_PROXY = False
    request = _request(REMOTE_ADDR="192.0.2.7")
    request.user = AnonymousUser()
    entry = audit.record(request, audit.SIGN_IN_REFUSED, actor_email="typed@example.com")
    assert entry.actor_email == "typed@example.com"
    anon = audit.record(request, audit.SIGN_IN_REFUSED)
    assert anon.actor_email == ""


def test_action_constants_are_exact():
    assert audit.ACTIONS == (
        "sign-in", "sign-in refused", "sign-out", "run started", "run refused",
        "invitation sent", "invitation renewed", "invitation revoked", "invitation accepted",
        "person suspended", "person activated", "person deleted", "tools changed",
        "limits changed", "key added", "key replaced", "key removed", "email changed", "admin removed",
    )
