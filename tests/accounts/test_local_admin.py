"""Laptop mode's local admin is made once, not on every request."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import User
from django.db import IntegrityError
from django.test import Client

from utileefy.accounts import access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def laptop(settings):
    settings.GOOGLE_CLIENT_ID = settings.GOOGLE_CLIENT_SECRET = settings.ADMIN_EMAIL = ""


def test_repeated_requests_do_not_look_the_local_admin_up_again(monkeypatch):
    client = Client()
    assert client.get("/static/nothing.css").status_code in (200, 404)  # the first one makes it
    calls = []
    real = access._ensure_local_admin
    monkeypatch.setattr(access, "_ensure_local_admin", lambda: calls.append(1) or real())
    for _ in range(5):
        client.get("/static/nothing.css")
    assert calls == []
    assert User.objects.filter(username="local").count() == 1


def test_a_request_adds_no_query_for_the_local_admin(django_assert_max_num_queries):
    access.local_admin()
    with django_assert_max_num_queries(0):
        assert access.local_admin().username == "local"


def test_a_lost_create_race_is_retried(monkeypatch):
    real = access._ensure_local_admin
    attempts = []

    def flaky():
        attempts.append(1)
        if len(attempts) == 1:
            raise IntegrityError("another request made it first")
        return real()

    monkeypatch.setattr(access, "_ensure_local_admin", flaky)
    assert access.local_admin().username == "local"
    assert len(attempts) == 2
