from __future__ import annotations

import base64
import json
import os
import time

import pytest

pytest.importorskip("django")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "utileefy.web.settings")

import django  # noqa: E402
from django.conf import settings  # noqa: E402

django.setup()

from django.contrib.auth.models import User  # noqa: E402
from django.test import Client  # noqa: E402

from utileefy.accounts.models import Person  # noqa: E402
from utileefy.web import auth  # noqa: E402

# Signing in reads and writes people, so every test here may touch the database.
pytestmark = pytest.mark.django_db

CLIENT_ID = "test-client-id.apps.googleusercontent.com"


@pytest.fixture
def configured(monkeypatch):
    """Auth switched on, as it is once the Google credentials are present."""
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "test-secret")
    monkeypatch.setattr(settings, "ADMIN_EMAIL", "boss@example.com")


def active_person(email="ada@example.com") -> Person:
    user = User.objects.create(username=email, email=email)
    return Person.objects.create(user=user, status="active")


def sign_in(client, email="ada@example.com"):
    """Put a signed-in session for an active person on the client."""
    client.force_login(active_person(email).user)
    return client


def signed_in_email(client) -> str:
    return User.objects.get(pk=client.session["_auth_user_id"]).email


def claims(**over) -> dict:
    base = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "exp": int(time.time()) + 600,
        "nonce": "n-123",
        "email": "ada@example.com",
        "email_verified": True,
        "name": "Ada",
    }
    base.update(over)
    return base


def id_token(**over) -> str:
    """A JWT shaped token; only the payload matters - see decode_id_token."""
    def seg(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{seg({'alg': 'RS256'})}.{seg(claims(**over))}.signature"


class TestBuildAuthUrl:
    def test_sends_the_client_id_state_and_nonce(self, configured):
        url = auth.build_auth_url(state="s-1", nonce="n-1", redirect_uri="http://127.0.0.1:8765/auth/callback")
        assert CLIENT_ID in url
        assert "state=s-1" in url
        assert "nonce=n-1" in url
        assert "response_type=code" in url

    def test_asks_only_for_the_three_non_sensitive_scopes(self, configured):
        url = auth.build_auth_url(state="s", nonce="n", redirect_uri="http://x/cb")
        assert "openid" in url
        assert "userinfo.email" in url
        assert "userinfo.profile" in url
        # Anything beyond these would drag the app into Google verification.
        assert "drive" not in url and "gmail" not in url

    # Any Google account may be invited, so there is no domain hint any more.
    def test_does_not_restrict_the_account_domain(self, configured):
        assert "hd=" not in auth.build_auth_url(state="s", nonce="n", redirect_uri="http://x/cb")


class TestDecodeIdToken:
    def test_reads_the_payload(self):
        assert auth.decode_id_token(id_token())["email"] == "ada@example.com"

    def test_refuses_a_malformed_token(self):
        for bad in ("", "not-a-jwt", "a.b"):
            with pytest.raises(auth.AuthError):
                auth.decode_id_token(bad)


class TestVerifyClaims:
    def test_accepts_a_good_token(self, configured):
        assert auth.verify_claims(claims(), nonce="n-123")["email"] == "ada@example.com"

    def test_refuses_a_token_minted_for_another_client(self, configured):
        with pytest.raises(auth.AuthError, match="audience"):
            auth.verify_claims(claims(aud="someone-else"), nonce="n-123")

    def test_refuses_a_foreign_issuer(self, configured):
        with pytest.raises(auth.AuthError, match="issuer"):
            auth.verify_claims(claims(iss="https://evil.example"), nonce="n-123")

    def test_refuses_an_expired_token(self, configured):
        with pytest.raises(auth.AuthError, match="expired"):
            auth.verify_claims(claims(exp=int(time.time()) - 10), nonce="n-123")

    # The nonce is what stops a token obtained elsewhere being replayed here.
    def test_refuses_a_replayed_token(self, configured):
        with pytest.raises(auth.AuthError, match="nonce"):
            auth.verify_claims(claims(nonce="someone-elses"), nonce="n-123")

    def test_refuses_an_unverified_email(self, configured):
        with pytest.raises(auth.AuthError, match="verified"):
            auth.verify_claims(claims(email_verified=False), nonce="n-123")

    # Invitations, not a Workspace domain, decide who gets in.
    def test_accepts_any_domain(self, configured):
        assert auth.verify_claims(claims(email="x@gmail.com"), nonce="n-123")["email"] == "x@gmail.com"


class TestGating:
    def test_a_page_redirects_an_anonymous_visitor_to_google(self, configured):
        res = Client().get("/")
        assert res.status_code == 302
        assert res["Location"].startswith("/auth/login")

    # A fetch() expecting JSON must not receive an HTML login page.
    def test_the_api_answers_401_rather_than_redirecting(self, configured):
        res = Client().get("/api/ops")
        assert res.status_code == 401
        assert res.json()["error"]

    def test_a_signed_in_user_gets_through(self, configured):
        assert sign_in(Client()).get("/about").status_code == 200

    def test_the_login_route_itself_is_reachable(self, configured):
        res = Client().get("/auth/login")
        assert res.status_code == 302
        assert "accounts.google.com" in res["Location"]

    def test_static_files_stay_open_so_the_login_page_can_render(self, configured):
        assert Client().get("/static/utileefy/app.css").status_code in (200, 404)

    # Without credentials the app must behave exactly as it always has, or a
    # local checkout with no Google project becomes unusable.
    def test_nothing_is_gated_when_no_client_id_is_configured(self, monkeypatch):
        monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "")
        monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "")
        monkeypatch.setattr(settings, "ADMIN_EMAIL", "")
        assert Client().get("/about").status_code == 200


class TestCallback:
    def test_refuses_a_mismatched_state(self, configured):
        res = Client().get("/auth/callback", {"code": "c", "state": "not-the-one"})
        assert res.status_code == 400

    def test_signs_the_user_in_and_returns_them_to_where_they_were(self, configured, monkeypatch):
        active_person()
        c = Client()
        c.get("/auth/login", {"next": "/tools/heic-to-jpg"})
        session = c.session
        monkeypatch.setattr(auth, "exchange_code", lambda code, redirect_uri: {"id_token": id_token(nonce=session["oauth_nonce"])})
        res = c.get("/auth/callback", {"code": "c", "state": session["oauth_state"]})
        assert res.status_code == 302
        assert res["Location"] == "/tools/heic-to-jpg"
        assert signed_in_email(c) == "ada@example.com"

    def test_clears_the_one_time_state_once_used(self, configured, monkeypatch):
        active_person()
        c = Client()
        c.get("/auth/login")
        session = c.session
        monkeypatch.setattr(auth, "exchange_code", lambda code, redirect_uri: {"id_token": id_token(nonce=session["oauth_nonce"])})
        c.get("/auth/callback", {"code": "c", "state": session["oauth_state"]})
        assert "oauth_state" not in c.session

    def test_googles_error_is_echoed_as_plain_text(self, configured):
        c = Client()
        c.get("/auth/login")
        res = c.get("/auth/callback", {"state": c.session["oauth_state"], "error": "<script>alert(1)</script>"})
        assert res.status_code == 400
        assert res["Content-Type"] == "text/plain; charset=utf-8"

    def test_a_refused_token_is_reported_as_plain_text(self, configured, monkeypatch):
        c = Client()
        c.get("/auth/login")
        def refuse(code, redirect_uri):
            raise auth.AuthError("<b>bad</b>")
        monkeypatch.setattr(auth, "exchange_code", refuse)
        res = c.get("/auth/callback", {"code": "c", "state": c.session["oauth_state"]})
        assert res.status_code == 400
        assert res["Content-Type"] == "text/plain; charset=utf-8"

    def test_logout_drops_the_session(self, configured):
        c = sign_in(Client())
        assert c.get("/about").status_code == 200   # signed in to begin with
        c.post("/auth/logout")
        assert c.get("/about").status_code == 302


class TestRunAttribution:
    def test_a_run_records_who_started_it(self):
        from utileefy.web import runs

        run = runs.Run(job="j", op="o", user="ada@example.com")
        assert run.to_json()["user"] == "ada@example.com"

    def test_a_run_started_without_sign_in_has_no_user(self):
        from utileefy.web import runs

        assert runs.Run(job="j", op="o").to_json()["user"] is None


class TestNextIsConfinedToThisSite:
    """`?next=` must not turn sign-in into a redirector to somewhere else.

    The value rode through the session untouched, so
    /auth/login?next=https://evil.example sent the user there once they had
    completed a genuine Google sign-in - prime conditions for a "session
    expired, sign in again" page wearing Google's clothes.
    """

    @pytest.mark.parametrize("hostile", [
        "https://evil.example/harvest",
        "//evil.example/harvest",            # protocol-relative
        r"/\evil.example/harvest",           # Chrome reads \ as / in paths
        "http://127.0.0.1:8765@evil.example/",  # userinfo hides the real host
    ])
    def test_refuses_an_off_site_next(self, hostile):
        assert auth.safe_next(hostile) == "/"

    @pytest.mark.parametrize("local", ["/", "/history", "/tools/heic-to-jpg?keep=1"])
    def test_keeps_a_next_on_this_site(self, local):
        assert auth.safe_next(local) == local

    @pytest.mark.parametrize("empty", [None, "", "   "])
    def test_falls_back_to_the_root(self, empty):
        assert auth.safe_next(empty) == "/"

    def test_the_callback_stays_on_this_site_after_a_hostile_next(self, configured, monkeypatch):
        active_person()
        c = Client()
        c.get("/auth/login", {"next": "https://evil.example/harvest"})
        session = c.session
        monkeypatch.setattr(auth, "exchange_code",
                            lambda code, redirect_uri: {"id_token": id_token(nonce=session["oauth_nonce"])})
        res = c.get("/auth/callback", {"code": "c", "state": session["oauth_state"]})
        assert res.status_code == 302
        assert res["Location"] == "/"
        assert signed_in_email(c) == "ada@example.com"
