"""Google sign-in for the local UI.

The OAuth code flow, by hand, with no new dependency. Google proves who you
are; utileefy.accounts.signin decides whether you are one of ours (an active
person, an open invitation, or the admin). The session is Django's, in a
signed cookie.

    GET /auth/login     -> redirect to Google with a one-time state + nonce
    GET /auth/callback  <- Google returns code + state; we exchange and sign in
    GET /auth/logout    -> drop the session

Sign-in is only enforced when GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are
set. Without them the app runs in laptop mode: every request is the local
admin, so a checkout with no Google project still works.
"""

from __future__ import annotations

import base64
import binascii
import json
import secrets
import time
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    JsonResponse,
)
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from utileefy.accounts import access, audit, signin

AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
SCOPES = ("openid", "https://www.googleapis.com/auth/userinfo.email",
          "https://www.googleapis.com/auth/userinfo.profile")
ISSUERS = ("accounts.google.com", "https://accounts.google.com")
# Paths that must stay open, or you could never reach the login page.
OPEN_PREFIXES = ("/auth/", "/static/")
# Only redirects you to /auth/login (or onward, once signed in).
OPEN_PATHS = ("/admin/login/",)


# Headers a tunnel or reverse proxy adds. Laptop mode refuses any request carrying them.
PROXY_HEADERS = ("HTTP_CF_CONNECTING_IP", "HTTP_X_FORWARDED_FOR")
NOT_SET_UP = "This site isn't set up for sign-in yet."
# Error text that echoes a query value is never served as HTML.
PLAIN = "text/plain; charset=utf-8"


class AuthError(Exception):
    """A sign-in attempt that must not be trusted."""


class UnverifiedEmail(AuthError):
    """A genuine token for an account whose email Google has not verified."""


def enabled() -> bool:
    """Google sign-in is on. Raises ImproperlyConfigured when half configured."""
    return access.sign_in_mode() == "google"


def redirect_uri(request: HttpRequest) -> str:
    return request.build_absolute_uri("/auth/callback")


def safe_next(target: str | None) -> str:
    r"""Where to land after sign-in, refusing anywhere that is not this site.

    `?next=` is attacker-supplied, and the value survives the whole round trip
    to Google, so an unchecked one turns sign-in into an open redirect: the
    user lands on someone else's page with a real Google sign-in just behind
    them. Django's check also rejects the protocol-relative (`//host`) and
    backslash (`/\host`) spellings that a bare startswith("/") lets through.
    """
    candidate = (target or "").strip()
    if candidate and url_has_allowed_host_and_scheme(candidate, allowed_hosts=None):
        return candidate
    return "/"


def build_auth_url(state: str, nonce: str, redirect_uri: str) -> str:
    params = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "state": state,
        "nonce": nonce,
        "access_type": "online",
        "prompt": "select_account",
    }
    return f"{AUTH_ENDPOINT}?{urlencode({k: v for k, v in params.items() if v})}"


def exchange_code(code: str, redirect_uri: str) -> dict:
    """Trade the authorization code for tokens, direct to Google over TLS."""
    res = requests.post(TOKEN_ENDPOINT, timeout=20, data={
        "code": code,
        "client_id": settings.GOOGLE_CLIENT_ID,
        "client_secret": settings.GOOGLE_CLIENT_SECRET,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    })
    if res.status_code != 200:
        raise AuthError(f"token exchange failed ({res.status_code})")
    return res.json()


def decode_id_token(token: str) -> dict:
    """The ID token's claims.

    The signature is not checked, and does not need to be: the token came
    straight from Google's token endpoint over TLS in exchange for our client
    secret, which OpenID Connect treats as sufficient (core spec 3.1.3.7). That
    is only true because we never accept an id_token from the browser.
    """
    parts = (token or "").split(".")
    if len(parts) != 3:
        raise AuthError("malformed id_token")
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(payload))
    except (ValueError, binascii.Error) as err:
        raise AuthError("unreadable id_token") from err


def verify_claims(claims: dict, nonce: str) -> dict:
    """Check every claim that decides whether this sign-in is ours to accept."""
    if claims.get("aud") != settings.GOOGLE_CLIENT_ID:
        raise AuthError("id_token audience is not this client")
    if claims.get("iss") not in ISSUERS:
        raise AuthError("id_token issuer is not Google")
    if float(claims.get("exp", 0)) < time.time():
        raise AuthError("id_token has expired")
    if not nonce or claims.get("nonce") != nonce:
        raise AuthError("id_token nonce does not match this sign-in")
    if not claims.get("email_verified"):
        raise UnverifiedEmail("the Google account's email is not verified")
    return claims


# ---- views ----

def login(request: HttpRequest) -> HttpResponse:
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    request.session["oauth_state"] = state
    request.session["oauth_nonce"] = nonce
    request.session["oauth_next"] = safe_next(request.GET.get("next"))
    return redirect(build_auth_url(state, nonce, redirect_uri(request)))


def callback(request: HttpRequest) -> HttpResponse:
    expected = request.session.get("oauth_state")
    # One-time: a replayed callback must not find a state waiting for it.
    request.session.pop("oauth_state", None)
    if not expected or request.GET.get("state") != expected:
        return HttpResponseBadRequest("sign-in state did not match; start again at /auth/login", content_type=PLAIN)
    if request.GET.get("error"):
        return HttpResponseBadRequest(f"Google refused the sign-in: {request.GET['error']}", content_type=PLAIN)
    claims = {}
    try:
        tokens = exchange_code(request.GET.get("code", ""), redirect_uri(request))
        claims = decode_id_token(tokens.get("id_token", ""))
        verify_claims(claims, nonce=request.session.get("oauth_nonce", ""))
    except UnverifiedEmail:
        return _refuse(request, (claims.get("email") or "").strip().lower(), signin.EMAIL_NOT_VERIFIED)
    except AuthError as err:
        return HttpResponseBadRequest(f"sign-in refused: {err}", content_type=PLAIN)

    request.session.pop("oauth_nonce", None)
    # Taken before login(): signing in over someone else's session flushes it.
    target = request.session.pop("oauth_next", "/") or "/"
    email = (claims.get("email") or "").strip().lower()
    person, why = signin.check(email, request, sub=str(claims.get("sub") or ""))
    if person is None:
        return _refuse(request, email, why)

    user = person.user
    names = {"first_name": claims.get("given_name") or "", "last_name": claims.get("family_name") or ""}
    changed = [field for field, value in names.items() if value and not getattr(user, field)]
    for field in changed:
        setattr(user, field, names[field][:150])
    if changed:
        user.save(update_fields=changed)
    auth_login(request, user)
    person.last_sign_in = timezone.now()
    person.save(update_fields=["last_sign_in"])
    audit.record(request, audit.SIGN_IN, actor_email=email)
    return redirect(target)


def _refuse(request: HttpRequest, email: str, why: str) -> HttpResponse:
    """Not one of ours: audit it, sign out whoever this browser was, and say so plainly."""
    audit.record(request, audit.SIGN_IN_REFUSED, actor_email=email, target=email, detail=why)
    auth_logout(request)
    return render(request, "utileefy/not_invited.html", {"email": email}, status=403)


@require_POST  # a GET (a link, an <img>, a prefetch) must never sign anyone out
def logout(request: HttpRequest) -> HttpResponse:
    if enabled() and request.user.is_authenticated:
        audit.record(request, audit.SIGN_OUT)
        person = access.current_person(request)
        if person is not None:
            # The cookie is signed, not stored: a copy would outlive flush(). The epoch does not.
            signin.end_sessions(person)
    auth_logout(request)  # flushes the session
    return redirect("/")


def admin_login(request: HttpRequest) -> HttpResponse:
    """Django admin's password form, replaced: the admin signs in with Google."""
    if not request.user.is_authenticated:
        return redirect(f"/auth/login?{urlencode({'next': '/admin/'})}")
    if not (request.user.is_active and request.user.is_superuser):
        return HttpResponseForbidden("Django admin is for the admin only.")
    target = safe_next(request.GET.get("next"))
    return redirect(target if target.startswith("/admin/") else "/admin/")


# ---- middleware ----

def require_login(get_response):
    """Gate everything except /auth/, /static/ and the admin's login redirect.

    Runs after SessionMiddleware and AuthenticationMiddleware. The person is
    read from the database on every request, so suspending someone (or
    signin.end_sessions) signs them out on their next click: their session is
    flushed, then the request is handled as anyone signed out would be.

    Laptop mode makes every request the local admin, but never one that came
    through a tunnel or proxy.

    The API answers 401 rather than redirecting: the page's fetch() expects
    JSON, and an HTML login page would surface as a parse error instead of
    "you are signed out".
    """
    def middleware(request: HttpRequest) -> HttpResponse:
        if not enabled():
            if any(request.META.get(h) for h in PROXY_HEADERS):
                return HttpResponseForbidden(NOT_SET_UP, content_type=PLAIN)
            user = access.local_admin()

            async def auser():
                return user

            request.user = request._cached_user = user
            request.auser = auser
            return get_response(request)
        if request.user.is_authenticated:
            person = access.current_person(request)
            if (person is not None and person.status == "active"
                    and request.session.get(access.SESSION_EPOCH) == person.session_epoch):
                return get_response(request)
            auth_logout(request)
        if request.path.startswith(OPEN_PREFIXES) or request.path in OPEN_PATHS:
            return get_response(request)
        if request.path.startswith("/api/"):
            return JsonResponse({"error": "login required", "login": "/auth/login"}, status=401)
        return redirect(f"/auth/login?{urlencode({'next': request.get_full_path()})}")

    return middleware
