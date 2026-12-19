"""Keys locked by the person's browser: the server stores ciphertext, the cookie holds the secret."""

from __future__ import annotations

import base64
import threading

import pytest
from django.contrib.auth.models import User
from django.http import HttpResponse
from django.test import RequestFactory

from utileefy import runctx
from utileefy.accounts import keyring
from utileefy.accounts.models import AuditEntry, Key, Person

pytestmark = pytest.mark.django_db

VALUE = "sk-test-aaaaaaaaaaaaaaaaaaaaab12"
OTHER = "sk-test-bbbbbbbbbbbbbbbbbbbbcd34"


def make(email: str) -> Person:
    user = User.objects.create(username=email, email=email)
    return Person.objects.create(user=user, status="active", tools=[])


@pytest.fixture
def ada():
    return make("ada@example.com")


@pytest.fixture
def bob():
    return make("bob@example.com")


def request(cookie: str | None = None, secure: bool = False):
    req = RequestFactory().post("/settings", secure=secure)
    if cookie is not None:
        req.COOKIES[keyring.COOKIE] = cookie
    return req


def save(person, value=VALUE, cookie=None, name="openai", secure=False):
    """Save through keyring.save; returns (cookie value set, the response)."""
    response = HttpResponse()
    keyring.save(request(cookie, secure=secure), response, person, name, value)
    return response.cookies[keyring.COOKIE].value, response


def test_save_then_unlock_with_the_same_cookie(ada):
    cookie, _ = save(ada)
    assert keyring.unlock(request(cookie), ada, "openai") == VALUE


def test_the_cookie_is_a_32_byte_secret_and_set_safely(ada):
    cookie, response = save(ada)
    assert len(base64.urlsafe_b64decode(cookie)) == 32
    morsel = response.cookies[keyring.COOKIE]
    assert morsel["httponly"] is True
    assert morsel["samesite"] == "Lax"
    assert morsel["max-age"] == 400 * 24 * 3600
    assert morsel["path"] == "/"
    assert not morsel["secure"]
    _, secure = save(ada, cookie=cookie, secure=True)
    assert secure.cookies[keyring.COOKIE]["secure"] is True


def test_the_response_body_never_carries_the_secret_or_value(ada):
    cookie, response = save(ada)
    assert cookie.encode() not in response.content and VALUE.encode() not in response.content


def test_unlock_without_a_cookie_is_none(ada):
    save(ada)
    assert keyring.unlock(request(), ada, "openai") is None


def test_unlock_with_no_key_is_none(ada):
    assert keyring.unlock(request(base64.urlsafe_b64encode(b"x" * 32).decode()), ada, "openai") is None


def test_unlock_with_a_garbage_cookie_is_none(ada):
    save(ada)
    for junk in ("", "not base64 !!", base64.urlsafe_b64encode(b"short").decode()):
        assert keyring.unlock(request(junk), ada, "openai") is None


def test_someone_elses_cookie_cannot_open_your_key(ada, bob):
    save(ada)
    bob_cookie, _ = save(bob, OTHER)
    assert keyring.unlock(request(bob_cookie), ada, "openai") is None
    assert keyring.unlock(request(bob_cookie), bob, "openai") == OTHER


def test_saving_on_a_browser_with_someone_elses_cookie_makes_a_fresh_secret(ada, bob):
    bob_cookie, _ = save(bob, OTHER)
    ada_cookie, _ = save(ada, cookie=bob_cookie)
    assert ada_cookie != bob_cookie
    assert keyring.unlock(request(bob_cookie), ada, "openai") is None


def test_a_ciphertext_moved_to_another_person_does_not_decrypt(ada, bob):
    cookie, _ = save(ada)
    row = Key.objects.get(person=ada)
    Key.objects.create(person=bob, name="openai", ciphertext=bytes(row.ciphertext), nonce=bytes(row.nonce),
                       last4=row.last4)
    assert keyring.unlock(request(cookie), bob, "openai") is None


def test_the_row_holds_neither_the_value_nor_the_secret(ada):
    cookie, _ = save(ada)
    row = Key.objects.get(person=ada)
    secret = base64.urlsafe_b64decode(cookie)
    stored = bytes(row.ciphertext) + bytes(row.nonce) + row.last4.encode() + row.name.encode()
    assert VALUE.encode() not in stored and secret not in stored and cookie.encode() not in stored
    assert len(bytes(row.nonce)) == 12
    assert row.last4 == "ab12"


def test_each_save_uses_a_new_nonce(ada):
    cookie, _ = save(ada)
    first = bytes(Key.objects.get(person=ada).nonce)
    save(ada, OTHER, cookie=cookie)
    assert bytes(Key.objects.get(person=ada).nonce) != first


def test_saving_again_with_the_cookie_keeps_the_secret(ada):
    cookie, _ = save(ada)
    again, _ = save(ada, OTHER, cookie=cookie)
    assert again == cookie
    assert keyring.unlock(request(cookie), ada, "openai") == OTHER


def test_saving_with_no_cookie_when_an_old_key_exists_replaces_it(ada):
    old_cookie, _ = save(ada)
    new_cookie, _ = save(ada, OTHER)
    assert new_cookie != old_cookie
    assert Key.objects.filter(person=ada).count() == 1
    assert keyring.unlock(request(new_cookie), ada, "openai") == OTHER
    assert keyring.unlock(request(old_cookie), ada, "openai") is None
    assert list(AuditEntry.objects.order_by("id").values_list("action", flat=True)) == ["key added", "key replaced"]


def test_a_new_secret_drops_the_keys_it_cannot_unlock(ada):
    cookie, _ = save(ada)
    save(ada, OTHER, cookie=cookie, name="sts")
    assert Key.objects.filter(person=ada).count() == 2
    new_cookie, _ = save(ada, VALUE)  # a new browser: the old secret is gone
    assert list(Key.objects.filter(person=ada).values_list("name", flat=True)) == ["openai"]
    assert keyring.unlock(request(new_cookie), ada, "openai") == VALUE


def test_remove(ada):
    cookie, _ = save(ada)
    keyring.remove(ada, "openai")
    assert not Key.objects.filter(person=ada).exists()
    assert keyring.unlock(request(cookie), ada, "openai") is None
    assert AuditEntry.objects.filter(action="key removed", actor_email="ada@example.com").exists()


def test_audit_never_holds_the_value_or_secret(ada):
    cookie, _ = save(ada)
    save(ada, OTHER, cookie=cookie)
    keyring.remove(ada, "openai")
    for entry in AuditEntry.objects.all():
        text = f"{entry.actor_email} {entry.action} {entry.target} {entry.detail}"
        for secret in (VALUE, OTHER, cookie, VALUE[-8:], OTHER[-8:]):
            assert secret not in text


def test_str_of_a_key_never_shows_it(ada):
    save(ada)
    row = Key.objects.get(person=ada)
    assert VALUE not in str(row) and "ab12" not in str(row) and VALUE not in repr(row)
    assert "set" in str(row)


@pytest.mark.parametrize("bad", ["", "   ", "sk-test with spaces", "x" * 600])
def test_save_refuses_a_value_that_cannot_be_a_key(ada, bad):
    with pytest.raises(ValueError) as caught:
        save(ada, bad)
    assert bad.strip() == "" or bad not in str(caught.value)
    assert not Key.objects.exists()


def test_save_strips_surrounding_whitespace(ada):
    cookie, _ = save(ada, f"  {VALUE}\n")
    assert keyring.unlock(request(cookie), ada, "openai") == VALUE


def test_status(ada):
    assert keyring.status(ada, "openai") is None
    save(ada)
    assert keyring.status(ada, "openai") == "ab12"


# ---- runctx: the key a run uses ----

def test_outside_a_run_the_server_key_is_used(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-server")
    assert runctx.openai_key() == "sk-test-server"
    monkeypatch.delenv("OPENAI_API_KEY")
    assert runctx.openai_key() == ""


def test_inside_use_key_that_key_is_used_then_reset(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-server")
    with runctx.use_key(VALUE):
        assert runctx.openai_key() == VALUE
    assert runctx.openai_key() == "sk-test-server"


def test_an_empty_key_never_falls_back_to_the_server_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-server")
    with runctx.use_key(""):
        assert runctx.openai_key() == ""


def test_use_key_none_means_the_server_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-server")
    with runctx.use_key(None):
        assert runctx.openai_key() == "sk-test-server"


def test_a_runs_key_does_not_leak_into_another_thread(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-server")
    seen = []
    with runctx.use_key(VALUE):
        t = threading.Thread(target=lambda: seen.append(runctx.openai_key()))
        t.start()
        t.join()
    assert seen == ["sk-test-server"]


# ---- the key and the secret stay out of error reports ----

def test_an_error_report_from_inside_save_hides_the_key_and_secret(ada, monkeypatch, settings):
    import sys

    settings.DEBUG = False  # the filter is active in production; it shows other variables, hides these

    from django.views.debug import ExceptionReporter

    def boom(*a, **k):
        raise RuntimeError("database gone")

    monkeypatch.setattr(Key.objects, "update_or_create", boom)
    req = request()
    try:
        keyring.save(req, HttpResponse(), ada, "openai", VALUE)
    except RuntimeError:
        reporter = ExceptionReporter(req, *sys.exc_info())
        frames = reporter.get_traceback_frames()
        html = reporter.get_traceback_html()
    [frame] = [f for f in frames if f["function"] == "save" and f["filename"].endswith("keyring.py")]
    shown = dict(frame["vars"])
    assert "ada@example.com" in str(shown["person"])  # the frame's variables are shown...
    assert "*" in str(shown["value"]) and VALUE not in str(shown["value"])  # ...but not these
    assert "*" in str(shown["secret"])
    assert VALUE not in html


def test_the_settings_view_marks_the_key_field_sensitive(ada):
    from utileefy.web import views

    req = RequestFactory().post("/settings", {"action": "save", "key": VALUE})
    req.user = ada.user
    req._dont_enforce_csrf_checks = True
    views.settings_page(req)
    assert req.sensitive_post_parameters == ("key",)
