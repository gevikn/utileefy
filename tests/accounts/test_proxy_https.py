"""Behind the tunnel (TRUST_PROXY), https is read from X-Forwarded-Proto and every cookie is Secure."""

from __future__ import annotations

import runpy
from pathlib import Path

import pytest
from django.contrib.auth.models import User
from django.test import Client

from utileefy.accounts.models import Person

pytestmark = pytest.mark.django_db

SETTINGS_PY = Path(__file__).resolve().parents[2] / "src" / "utileefy" / "web" / "settings.py"
KEY = "sk-test-proxyproxyproxyproxyab12"


def load_settings(monkeypatch, tmp_path, trust: bool) -> dict:
    monkeypatch.setenv("UTILEEFY_DATA_DIR", str(tmp_path / "data"))
    if trust:
        monkeypatch.setenv("UTILEEFY_TRUST_PROXY", "1")
    else:
        monkeypatch.delenv("UTILEEFY_TRUST_PROXY", raising=False)
    return runpy.run_path(str(SETTINGS_PY))


def test_trust_proxy_reads_https_from_the_tunnel_and_secures_cookies(monkeypatch, tmp_path):
    s = load_settings(monkeypatch, tmp_path, trust=True)
    assert s["SECURE_PROXY_SSL_HEADER"] == ("HTTP_X_FORWARDED_PROTO", "https")
    assert s["SESSION_COOKIE_SECURE"] is True and s["CSRF_COOKIE_SECURE"] is True


def test_without_trust_proxy_nothing_changes(monkeypatch, tmp_path):
    s = load_settings(monkeypatch, tmp_path, trust=False)
    assert s.get("SECURE_PROXY_SSL_HEADER") is None
    assert s["SESSION_COOKIE_SECURE"] is False and s.get("CSRF_COOKIE_SECURE", False) is False


@pytest.fixture
def google(settings, tmp_path):
    settings.GOOGLE_CLIENT_ID = "id.apps.googleusercontent.com"
    settings.GOOGLE_CLIENT_SECRET = "secret"
    settings.ADMIN_EMAIL = "boss@example.com"
    settings.JOBS_ROOT = tmp_path / "jobs"


@pytest.fixture
def tunnel(settings, google):
    """The values settings.py sets when UTILEEFY_TRUST_PROXY=1."""
    settings.TRUST_PROXY = True
    settings.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    settings.SESSION_COOKIE_SECURE = True
    settings.CSRF_COOKIE_SECURE = True


@pytest.fixture
def ada():
    user = User.objects.create(username="ada@example.com", email="ada@example.com")
    return Person.objects.create(user=user, status="active", tools=[])


def save_key(client):
    res = client.post("/settings", {"action": "save", "key": KEY}, HTTP_X_FORWARDED_PROTO="https")
    assert res.status_code == 302, res.content
    return res.cookies["utileefy_keyring"]


def test_behind_the_tunnel_the_keyring_cookie_is_secure(tunnel, ada):
    c = Client()
    c.force_login(ada.user)
    assert save_key(c)["secure"] is True


def test_without_trust_proxy_a_forged_header_is_not_https(google, ada, settings):
    settings.SECURE_PROXY_SSL_HEADER = None
    c = Client()
    c.force_login(ada.user)
    assert not save_key(c)["secure"]


def test_behind_the_tunnel_the_session_cookie_after_sign_in_is_secure(tunnel, ada, monkeypatch, settings):
    from test_signin import CLIENT_ID, google_callback

    settings.GOOGLE_CLIENT_ID = CLIENT_ID
    ada.sub = ""
    ada.save()
    c = Client(HTTP_X_FORWARDED_PROTO="https")
    res = google_callback(c, monkeypatch, "ada@example.com")
    assert res.status_code == 302, res.content
    session = res.cookies[settings.SESSION_COOKIE_NAME]
    assert session.value and session["secure"] is True
