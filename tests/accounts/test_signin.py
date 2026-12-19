"""Sign-in by invitation, suspension on the next request, and laptop mode."""

from __future__ import annotations

import base64
import json
import time
from datetime import timedelta

import pytest
from django.conf import settings as django_settings
from django.contrib.auth.models import User
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, RequestFactory
from django.utils import timezone

from utileefy.accounts import access, audit, signin
from utileefy.accounts.models import AuditEntry, Invitation, Person
from utileefy.tools import TOOLS
from utileefy.web import auth

pytestmark = pytest.mark.django_db

CLIENT_ID = "test-client-id.apps.googleusercontent.com"


@pytest.fixture
def google(settings):
    """Sign-in switched on, as it is once the Google credentials are present."""
    settings.GOOGLE_CLIENT_ID = CLIENT_ID
    settings.GOOGLE_CLIENT_SECRET = "test-secret"
    settings.ADMIN_EMAIL = "nobody-in-particular@example.com"


@pytest.fixture
def laptop(settings):
    settings.GOOGLE_CLIENT_ID = ""
    settings.GOOGLE_CLIENT_SECRET = ""
    settings.ADMIN_EMAIL = ""


def person(email: str, status: str = "invited", invite_days: float | None = 7, revoked: bool = False) -> Person:
    user = User.objects.create(username=email, email=email)
    p = Person.objects.create(user=user, status=status, tools=["heic-to-jpg"])
    if invite_days is not None:
        Invitation.objects.create(person=p, expires=timezone.now() + timedelta(days=invite_days), revoked=revoked)
    return p


def id_token(**claims) -> str:
    def seg(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{seg({'alg': 'RS256'})}.{seg(claims)}.signature"


def google_callback(client: Client, monkeypatch, email: str, next_: str = "/", sub: str | None = None,
                    verified: bool = True):
    """Run the whole login -> callback round trip with Google stubbed out."""
    client.get("/auth/login", {"next": next_})
    session = client.session
    token = id_token(iss="https://accounts.google.com", aud=CLIENT_ID, exp=int(time.time()) + 600,
                     nonce=session["oauth_nonce"], email=email, email_verified=verified,
                     sub=sub or f"sub-{email.lower()}", given_name="Ada", family_name="Lovelace")
    monkeypatch.setattr(auth, "exchange_code", lambda code, redirect_uri: {"id_token": token})
    return client.get("/auth/callback", {"code": "c", "state": session["oauth_state"]})


# ---- signin.decide ----

class TestDecide:
    def test_an_invitation_is_accepted_whatever_the_case_of_the_email(self):
        invited = person("Friend@Gmail.com")
        got = signin.decide("friend@gmail.com")
        assert got is not None and got.pk == invited.pk
        got.refresh_from_db()
        assert got.status == "active"
        assert got.invitations.get().state == "accepted"
        assert AuditEntry.objects.filter(action=audit.INVITATION_ACCEPTED, target="friend@gmail.com").exists()

    def test_an_accepted_invitation_stores_the_email_lowercased(self):
        person("Friend@Gmail.com")
        assert signin.decide("FRIEND@gmail.com").user.email == "friend@gmail.com"

    def test_an_active_person_is_let_in(self):
        p = person("ada@example.com", status="active", invite_days=None)
        assert signin.decide("ADA@example.com").pk == p.pk

    def test_an_unknown_email_is_refused(self):
        assert signin.decide("stranger@example.com") is None

    def test_an_expired_invitation_is_refused(self):
        p = person("late@example.com", invite_days=-1)
        assert signin.decide("late@example.com") is None
        p.refresh_from_db()
        assert p.status == "invited"

    def test_a_revoked_invitation_is_refused(self):
        person("gone@example.com", revoked=True)
        assert signin.decide("gone@example.com") is None

    def test_a_suspended_person_is_refused_even_with_an_open_invitation(self):
        p = person("held@example.com", status="suspended")
        assert signin.decide("held@example.com") is None
        p.refresh_from_db()
        assert p.status == "suspended"
        assert p.invitations.get().state == "open"

    def test_an_empty_email_never_matches_the_local_admin(self, settings):
        settings.ADMIN_EMAIL = ""
        access.local_admin()
        assert signin.decide("") is None

    def test_the_admins_first_sign_in_creates_a_superuser(self, settings):
        settings.ADMIN_EMAIL = "owner@example.com"
        got = signin.decide("Owner@Example.com")
        assert got is not None and got.status == "active"
        assert got.user.is_superuser and got.user.is_staff
        assert got.user.email == "owner@example.com"
        assert not got.user.has_usable_password()
        assert set(got.tools) == {t.slug for t in TOOLS}
        assert signin.decide("owner@example.com").pk == got.pk
        assert Person.objects.count() == 1

    def test_no_admin_is_made_when_none_is_configured(self, settings):
        settings.ADMIN_EMAIL = ""
        assert signin.decide("owner@example.com") is None
        assert not User.objects.exists()


# ---- a changed admin email demotes the previous admin ----

class TestAdminChange:
    @pytest.fixture
    def old_admin(self, google, settings):
        settings.ADMIN_EMAIL = "new@example.com"
        user = User.objects.create(username="old@example.com", email="Old@Example.com",
                                   is_superuser=True, is_staff=True)
        return Person.objects.create(user=user, status="active", tools=["heic-to-jpg"])

    def test_startup_demotes_everyone_but_the_admin_email(self, old_admin):
        new = User.objects.create(username="new@example.com", email="NEW@example.com", is_superuser=True, is_staff=True)
        assert signin.demote_other_admins() == 1
        old_admin.user.refresh_from_db()
        new.refresh_from_db()
        assert not old_admin.user.is_superuser and not old_admin.user.is_staff and old_admin.user.is_active
        assert new.is_superuser and new.is_staff
        old_admin.refresh_from_db()
        assert old_admin.status == "active" and old_admin.tools == ["heic-to-jpg"]
        assert AuditEntry.objects.filter(action=audit.ADMIN_REMOVED, target="old@example.com").count() == 1
        assert signin.demote_other_admins() == 0  # nothing left to do, nothing more logged

    def test_the_startup_path_runs_it_in_google_mode(self, old_admin):
        signin.prepare()
        old_admin.user.refresh_from_db()
        assert not old_admin.user.is_superuser

    def test_laptop_mode_is_untouched(self, laptop):
        local = access.local_admin()
        signin.prepare()
        local.refresh_from_db()
        assert local.is_superuser
        assert not AuditEntry.objects.filter(action=audit.ADMIN_REMOVED).exists()

    def test_signing_in_demotes_a_stale_admin(self, old_admin):
        assert signin.decide("old@example.com") is not None
        old_admin.user.refresh_from_db()
        assert not old_admin.user.is_superuser and not old_admin.user.is_staff
        assert AuditEntry.objects.filter(action=audit.ADMIN_REMOVED).exists()

    def test_someone_else_signing_in_demotes_the_stale_admin_too(self, old_admin):
        person("ada@example.com", status="active", invite_days=None)
        assert signin.decide("ada@example.com") is not None
        old_admin.user.refresh_from_db()
        assert not old_admin.user.is_superuser


# ---- access ----

class TestAccess:
    def test_current_person_and_is_admin(self):
        p = person("ada@example.com", status="active", invite_days=None)
        request = RequestFactory().get("/")
        request.user = p.user
        assert access.current_person(request).pk == p.pk
        assert access.is_admin(p) is False
        p.user.is_superuser = True
        assert access.is_admin(p) is True

    def test_no_person_for_an_anonymous_request_or_a_bare_user(self):
        from django.contrib.auth.models import AnonymousUser

        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        assert access.current_person(request) is None
        request.user = User.objects.create(username="bare")
        assert access.current_person(request) is None
        assert access.is_admin(None) is False


# ---- the callback ----

class TestCallback:
    def test_an_uninvited_account_sees_the_not_invited_page(self, google, monkeypatch):
        c = Client()
        res = google_callback(c, monkeypatch, "Stranger@Example.com")
        assert res.status_code == 403
        body = res.content.decode()
        assert "haven't been invited" in body
        assert "stranger@example.com" in body
        assert 'href="/auth/login"' in body
        entry = AuditEntry.objects.get(action=audit.SIGN_IN_REFUSED)
        assert entry.actor_email == "stranger@example.com"
        assert "_auth_user_id" not in c.session
        assert c.get("/").status_code == 302

    def test_an_invited_person_signs_in(self, google, monkeypatch):
        p = person("ada@example.com")
        c = Client()
        res = google_callback(c, monkeypatch, "ada@example.com", next_="/history")
        assert res.status_code == 302 and res["Location"] == "/history"
        assert int(c.session["_auth_user_id"]) == p.user.pk
        p.refresh_from_db()
        assert p.status == "active" and p.last_sign_in is not None
        assert AuditEntry.objects.filter(action=audit.SIGN_IN, actor_email="ada@example.com").exists()
        assert c.get("/").status_code == 200

    def test_the_admin_signs_in_with_google(self, google, settings, monkeypatch):
        settings.ADMIN_EMAIL = "owner@example.com"
        c = Client()
        google_callback(c, monkeypatch, "owner@example.com")
        user = User.objects.get(email="owner@example.com")
        assert user.is_superuser and int(c.session["_auth_user_id"]) == user.pk

    def test_logout_signs_out_and_is_audited(self, google, monkeypatch):
        person("ada@example.com")
        c = Client()
        google_callback(c, monkeypatch, "ada@example.com")
        c.post("/auth/logout")
        assert "_auth_user_id" not in c.session
        assert AuditEntry.objects.filter(action=audit.SIGN_OUT, actor_email="ada@example.com").exists()
        assert c.get("/api/ops").status_code == 401


# ---- suspension takes effect on the next request ----

class TestSuspension:
    def test_a_suspended_member_is_signed_out_on_the_next_request(self, google):
        p = person("ada@example.com", status="active", invite_days=None)
        c = Client()
        c.force_login(p.user)
        assert c.get("/").status_code == 200

        p.status = "suspended"
        p.save()

        res = c.get("/")
        assert res.status_code == 302 and res["Location"].startswith("/auth/login")
        assert c.get("/api/tools/heic-to-jpg/estimate").status_code == 401
        # The session was flushed, not just refused: re-activating does not sign them back in.
        p.status = "active"
        p.save()
        assert c.get("/").status_code == 302

    def test_a_user_with_no_person_is_signed_out(self, google):
        bare = User.objects.create(username="bare", email="bare@example.com", is_superuser=True, is_staff=True)
        c = Client()
        c.force_login(bare)
        assert c.get("/api/ops").status_code == 401

    def test_an_invited_but_not_yet_accepted_person_is_not_let_in(self, google):
        p = person("ada@example.com")
        c = Client()
        c.force_login(p.user)
        assert c.get("/").status_code == 302


# ---- admin login ----

class TestAdminLogin:
    def test_admin_login_sends_you_to_google_sign_in(self, google):
        res = Client().get("/admin/login/")
        assert res.status_code == 302
        assert res["Location"] == "/auth/login?next=%2Fadmin%2F"

    def test_a_member_is_refused_admin_login(self, google):
        p = person("ada@example.com", status="active", invite_days=None)
        c = Client()
        c.force_login(p.user)
        assert c.get("/admin/login/").status_code == 403

    def test_an_anonymous_admin_page_redirects_to_sign_in(self, google):
        res = Client().get("/admin/")
        assert res.status_code == 302 and res["Location"].startswith("/auth/login")


# ---- laptop mode ----

class TestLaptopMode:
    def test_every_request_is_the_local_admin(self, laptop):
        res = Client().get("/")
        assert res.status_code == 200
        user = res.wsgi_request.user
        assert user.username == "local"
        assert user.is_superuser and user.is_staff
        assert access.current_person(res.wsgi_request).status == "active"

    def test_the_local_admin_is_made_once(self, laptop):
        c = Client()
        c.get("/")
        c.get("/api/ops")
        assert User.objects.filter(username="local").count() == 1
        assert Person.objects.filter(user__username="local").count() == 1

    def test_admin_login_goes_straight_to_admin(self, laptop):
        res = Client().get("/admin/login/")
        assert res.status_code == 302 and res["Location"] == "/admin/"


def test_settings_have_no_google_hd():
    assert not hasattr(django_settings, "GOOGLE_HD")


# ---- configuration: half a configuration fails loudly, never as laptop mode ----

class TestConfiguration:
    @pytest.mark.parametrize(("cid", "secret", "missing"), [
        ("id", "", "UTILEEFY_GOOGLE_CLIENT_SECRET"),
        ("", "secret", "UTILEEFY_GOOGLE_CLIENT_ID"),
    ])
    def test_one_credential_is_improperly_configured(self, settings, cid, secret, missing):
        settings.GOOGLE_CLIENT_ID, settings.GOOGLE_CLIENT_SECRET, settings.ADMIN_EMAIL = cid, secret, ""
        with pytest.raises(ImproperlyConfigured, match=missing):
            access.sign_in_mode()

    def test_admin_email_without_credentials_is_improperly_configured(self, settings):
        settings.GOOGLE_CLIENT_ID = settings.GOOGLE_CLIENT_SECRET = ""
        settings.ADMIN_EMAIL = "owner@example.com"
        with pytest.raises(ImproperlyConfigured, match="UTILEEFY_GOOGLE_CLIENT_ID.*UTILEEFY_GOOGLE_CLIENT_SECRET"):
            access.sign_in_mode()

    def test_both_credentials_without_the_admin_email_is_improperly_configured(self, settings):
        settings.GOOGLE_CLIENT_ID, settings.GOOGLE_CLIENT_SECRET, settings.ADMIN_EMAIL = "id", "secret", ""
        with pytest.raises(ImproperlyConfigured, match="UTILEEFY_ADMIN_EMAIL"):
            access.sign_in_mode()

    def test_a_misconfigured_instance_serves_nobody(self, settings):
        settings.GOOGLE_CLIENT_ID, settings.GOOGLE_CLIENT_SECRET, settings.ADMIN_EMAIL = "id", "", ""
        with pytest.raises(ImproperlyConfigured):
            Client().get("/")
        assert not User.objects.filter(username="local").exists()

    def test_startup_checks_the_configuration(self, settings):
        from django.apps import apps

        settings.GOOGLE_CLIENT_ID, settings.GOOGLE_CLIENT_SECRET, settings.ADMIN_EMAIL = "", "secret", ""
        with pytest.raises(ImproperlyConfigured):
            apps.get_app_config("accounts").ready()

    def test_google_mode_needs_a_data_dir(self, settings):
        from django.apps import apps

        settings.GOOGLE_CLIENT_ID, settings.GOOGLE_CLIENT_SECRET, settings.ADMIN_EMAIL = "id", "secret", "a@example.com"
        settings.DATA_DIR_SET = False
        with pytest.raises(ImproperlyConfigured, match="UTILEEFY_DATA_DIR"):
            apps.get_app_config("accounts").ready()
        settings.DATA_DIR_SET = True
        apps.get_app_config("accounts").ready()

    def test_laptop_mode_keeps_the_default_data_dir(self, settings):
        from django.apps import apps

        settings.GOOGLE_CLIENT_ID = settings.GOOGLE_CLIENT_SECRET = settings.ADMIN_EMAIL = ""
        settings.DATA_DIR_SET = False
        apps.get_app_config("accounts").ready()

    def test_the_modes(self, settings):
        settings.GOOGLE_CLIENT_ID = settings.GOOGLE_CLIENT_SECRET = settings.ADMIN_EMAIL = ""
        assert access.sign_in_mode() == "laptop"
        settings.GOOGLE_CLIENT_ID, settings.GOOGLE_CLIENT_SECRET = "id", "secret"
        with pytest.raises(ImproperlyConfigured):
            access.sign_in_mode()
        settings.ADMIN_EMAIL = "owner@example.com"
        assert access.sign_in_mode() == "google"


class TestLaptopModeBehindAProxy:
    @pytest.mark.parametrize("header", ["HTTP_CF_CONNECTING_IP", "HTTP_X_FORWARDED_FOR"])
    def test_tunnel_traffic_never_reaches_the_local_admin(self, laptop, header):
        res = Client().get("/", **{header: "203.0.113.9"})
        assert res.status_code == 403
        assert "This site isn't set up for sign-in yet." in res.content.decode()
        assert not res.wsgi_request.user.is_authenticated
        assert not User.objects.filter(username="local").exists()


# ---- the admin always gets in when Google vouches for the email ----

class TestTheAdminAlwaysGetsIn:
    def test_a_suspended_admin_is_reactivated(self, settings):
        settings.ADMIN_EMAIL = "owner@example.com"
        p = person("owner@example.com", status="suspended", invite_days=None)
        got = signin.decide("Owner@example.com")
        assert got is not None and got.pk == p.pk
        got.refresh_from_db()
        assert got.status == "active" and got.user.is_superuser and got.user.is_staff
        assert AuditEntry.objects.filter(action=audit.PERSON_ACTIVATED, target="owner@example.com").exists()

    def test_an_admin_with_an_expired_invitation_gets_in(self, settings):
        settings.ADMIN_EMAIL = "owner@example.com"
        person("owner@example.com", invite_days=-1)
        got = signin.decide("owner@example.com")
        assert got is not None and got.status == "active" and got.user.is_superuser

    def test_an_active_admin_is_not_re_audited(self, settings):
        settings.ADMIN_EMAIL = "owner@example.com"
        signin.decide("owner@example.com")
        signin.decide("owner@example.com")
        assert not AuditEntry.objects.filter(action=audit.PERSON_ACTIVATED).exists()

    def test_bootstrap_adopts_a_user_whose_username_is_the_admin_email(self, settings):
        settings.ADMIN_EMAIL = "owner@example.com"
        existing = User.objects.create(username="owner@example.com", email="")
        got = signin.decide("owner@example.com")
        assert got is not None and got.user.pk == existing.pk
        assert got.user.email == "owner@example.com" and got.user.is_superuser


# ---- a refusal signs out whoever was signed in ----

class TestRefusalSignsOut:
    def test_an_uninvited_account_signs_out_the_previous_one(self, google, monkeypatch):
        person("ada@example.com")
        c = Client()
        google_callback(c, monkeypatch, "ada@example.com")
        assert c.get("/").status_code == 200
        res = google_callback(c, monkeypatch, "stranger@example.com")
        assert res.status_code == 403
        assert "_auth_user_id" not in c.session
        assert c.get("/").status_code == 302
        assert AuditEntry.objects.filter(action=audit.SIGN_IN_REFUSED, actor_email="stranger@example.com").exists()

    def test_an_unverified_email_is_refused_like_an_uninvited_one(self, google, monkeypatch):
        person("ada@example.com", status="active", invite_days=None)
        c = Client()
        google_callback(c, monkeypatch, "ada@example.com")
        res = google_callback(c, monkeypatch, "ada@example.com", verified=False)
        assert res.status_code == 403
        assert "_auth_user_id" not in c.session
        entry = AuditEntry.objects.get(action=audit.SIGN_IN_REFUSED)
        assert entry.actor_email == "ada@example.com" and entry.detail == "email not verified"

    def test_a_bad_nonce_is_still_a_400(self, google, monkeypatch):
        c = Client()
        c.get("/auth/login")
        session = c.session
        token = id_token(iss="https://accounts.google.com", aud=CLIENT_ID, exp=int(time.time()) + 600,
                         nonce="not-it", email="ada@example.com", email_verified=False, sub="s")
        monkeypatch.setattr(auth, "exchange_code", lambda code, redirect_uri: {"id_token": token})
        assert c.get("/auth/callback", {"code": "c", "state": session["oauth_state"]}).status_code == 400


# ---- signed-cookie sessions can still be revoked ----

class TestSessionEpoch:
    def test_signing_out_ends_every_session(self, google, monkeypatch):
        p = person("ada@example.com", status="active", invite_days=None)
        desk, phone = Client(), Client()
        google_callback(desk, monkeypatch, "ada@example.com")
        google_callback(phone, monkeypatch, "ada@example.com")
        assert phone.get("/").status_code == 200
        desk.post("/auth/logout")
        assert phone.get("/").status_code == 302
        p.refresh_from_db()
        assert p.session_epoch == 1

    def test_a_copied_cookie_dies_with_end_sessions(self, google, monkeypatch):
        p = person("ada@example.com", status="active", invite_days=None)
        c = Client()
        google_callback(c, monkeypatch, "ada@example.com")
        copied = Client()
        copied.cookies = c.cookies
        assert copied.get("/about").status_code == 200
        signin.end_sessions(p)
        assert copied.get("/about").status_code == 302

    def test_the_session_lasts_a_week(self):
        assert django_settings.SESSION_COOKIE_AGE == 7 * 24 * 3600


# ---- Google's subject pins the account behind the email ----

class TestGoogleSubject:
    def test_the_first_sign_in_stores_the_google_subject(self, google, monkeypatch):
        p = person("ada@example.com")
        google_callback(Client(), monkeypatch, "ada@example.com", sub="google-123")
        p.refresh_from_db()
        assert p.sub == "google-123"

    def test_a_different_google_account_with_the_same_email_is_refused(self, google, monkeypatch):
        p = person("ada@example.com", status="active", invite_days=None)
        p.sub = "google-123"
        p.save()
        c = Client()
        res = google_callback(c, monkeypatch, "ada@example.com", sub="google-999")
        assert res.status_code == 403
        assert "_auth_user_id" not in c.session
        assert AuditEntry.objects.get(action=audit.SIGN_IN_REFUSED).detail == "different Google account"

    def test_the_same_subject_signs_in_again(self, google, monkeypatch):
        p = person("ada@example.com", status="active", invite_days=None)
        p.sub = "google-123"
        p.save()
        assert google_callback(Client(), monkeypatch, "ada@example.com", sub="google-123").status_code == 302


# ---- an invitation is accepted exactly once ----

class TestInvitationAcceptedOnce:
    def test_a_racing_second_acceptance_neither_rewrites_nor_re_audits(self):
        p = person("ada@example.com")
        invitation = p.invitations.get()
        assert signin.decide("ada@example.com") is not None
        accepted_at = Invitation.objects.get(pk=invitation.pk).accepted
        # The second request read the invitation as open before the first one committed.
        Person.objects.filter(pk=p.pk).update(status="invited")
        stale = Invitation.objects.get(pk=invitation.pk)
        stale.accepted = None
        signin._accept(p, stale, "ada@example.com", None)
        assert Invitation.objects.get(pk=invitation.pk).accepted == accepted_at
        assert AuditEntry.objects.filter(action=audit.INVITATION_ACCEPTED).count() == 1
