"""Django settings for the utileefy UI: a small SQLite database for people,
limits and keys; the session stays in a signed cookie. See utileefy.web.auth.
"""

from __future__ import annotations

import os
import secrets
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

WEB_DIR = Path(__file__).resolve().parent

DEBUG = os.environ.get("UTILEEFY_DEBUG") == "1"
SECRET_KEY = os.environ.get("UTILEEFY_SECRET_KEY") or secrets.token_urlsafe(48)
# Loopback always; a server adds its own name with UTILEEFY_ALLOWED_HOSTS or UTILEEFY_SITE_URL (below).
ALLOWED_HOSTS = ["127.0.0.1", "localhost", "[::1]", "testserver"]
ROOT_URLCONF = "utileefy.web.urls"

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.messages",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "utileefy.accounts",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "utileefy.web.uploadguard.guard",  # judge a body by its header before anything parses it (see uploadguard)
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "utileefy.web.auth.require_login",
]
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [WEB_DIR / "templates"],
        "APP_DIRS": True,  # Django admin's templates, and the accounts app's overrides of them
        "OPTIONS": {"context_processors": [
            "django.template.context_processors.request",
            "django.contrib.auth.context_processors.auth",
            "django.contrib.messages.context_processors.messages",
            "utileefy.web.assets.context",
        ]},
    }
]

# People, limits, keys and run records live in one SQLite file in the data dir. The default sits
# beside the jobs folder, in the temp dir: fine on a laptop, so Google mode (the VM) refuses to
# start without UTILEEFY_DATA_DIR (see accounts.access.check_startup).
DATA_DIR_SET = bool(os.environ.get("UTILEEFY_DATA_DIR"))
DATA_DIR = Path(
    os.environ.get("UTILEEFY_DATA_DIR")
    or Path(os.environ.get("UTILEEFY_JOBS_ROOT") or Path(tempfile.gettempdir()) / "utileefy-jobs").parent / "utileefy-data"
)
DATA_DIR.mkdir(parents=True, exist_ok=True)
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": DATA_DIR / "utileefy.sqlite3"}}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# The one person who sees Django admin and runs without limits.
ADMIN_EMAIL = os.environ.get("UTILEEFY_ADMIN_EMAIL", "").strip().lower()

# Behind a tunnel or reverse proxy the client address comes from CF-Connecting-IP or the last
# X-Forwarded-For hop (see accounts.audit.client_ip). Trust them only when asked.
TRUST_PROXY = os.environ.get("UTILEEFY_TRUST_PROXY") == "1"

# The session lives in a signed cookie. It is signed with SECRET_KEY: leave that unset and every restart mints a new key,
# which silently signs everyone out. Set UTILEEFY_SECRET_KEY to keep sessions.
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
SESSION_COOKIE_SECURE = False  # the UI is plain http on loopback
SESSION_COOKIE_AGE = 7 * 24 * 3600  # a week; sign-out and suspension end it sooner (Person.session_epoch)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"  # must survive the redirect back from Google

# Behind a tunnel or proxy the browser speaks https to it and it speaks http to us, so
# request.is_secure() is read from X-Forwarded-Proto, and the session, CSRF and keyring cookies
# are all Secure. Trusting that header is only safe while the origin is reachable only through
# the proxy (loopback or a private network): anyone who can reach it directly could forge it.
# Laptop mode (TRUST_PROXY off) stays plain http on loopback.
if TRUST_PROXY:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

# Google sign-in. With no client id the app is ungated, exactly as before.
GOOGLE_CLIENT_ID = os.environ.get("UTILEEFY_GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.environ.get("UTILEEFY_GOOGLE_CLIENT_SECRET", "")

# Invitation emails. With no mail server set, they print to the console and the admin page
# shows the text to send by hand.
EMAIL_HOST = os.environ.get("UTILEEFY_EMAIL_HOST", "").strip()
EMAIL_PORT = int(os.environ.get("UTILEEFY_EMAIL_PORT") or 587)
EMAIL_HOST_USER = os.environ.get("UTILEEFY_EMAIL_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("UTILEEFY_EMAIL_PASSWORD", "")
EMAIL_USE_TLS = EMAIL_PORT == 587
EMAIL_USE_SSL = EMAIL_PORT == 465
EMAIL_TIMEOUT = 20
DEFAULT_FROM_EMAIL = os.environ.get("UTILEEFY_EMAIL_FROM") or EMAIL_HOST_USER or "utileefy@localhost"
EMAIL_BACKEND = ("django.core.mail.backends.smtp.EmailBackend" if EMAIL_HOST
                 else "django.core.mail.backends.console.EmailBackend")
# The address invitations point at; blank means the address the admin is using.
SITE_URL = os.environ.get("UTILEEFY_SITE_URL", "").strip()

# Served under its own name: that name must be allowed, and over https its origin is trusted for
# CSRF (Django checks the Origin header of form posts against it).
for _host in [*os.environ.get("UTILEEFY_ALLOWED_HOSTS", "").split(","), urlsplit(SITE_URL).hostname or ""]:
    _host = _host.strip().lower()
    if _host and _host not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(_host)
CSRF_TRUSTED_ORIGINS = []
if SITE_URL.lower().startswith("https://") and urlsplit(SITE_URL).hostname:
    _site = urlsplit(SITE_URL)
    CSRF_TRUSTED_ORIGINS.append(f"https://{_site.hostname}" + (f":{_site.port}" if _site.port else ""))

STATIC_URL = "/static/"
STATICFILES_DIRS = [WEB_DIR / "static"]

# Dropping a folder can mean hundreds of files in one request.
DATA_UPLOAD_MAX_NUMBER_FILES = 5000
DATA_UPLOAD_MAX_NUMBER_FIELDS = 20000
# The non-file part of a request (file parts don't count). uploadguard caps whole requests
# outside the upload paths at SMALL_REQUEST_MAX_BYTES, before this is ever reached.
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024
SMALL_REQUEST_MAX_BYTES = 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

JOBS_ROOT = Path(os.environ.get("UTILEEFY_JOBS_ROOT") or Path(tempfile.gettempdir()) / "utileefy-jobs")
UPLOAD_MAX_AGE_HOURS = 24
RESULT_MAX_AGE_HOURS = 168
UPLOAD_MAX_BYTES = 2 * 1024 ** 3
DISK_FLOOR_BYTES = 15 * 1024 ** 3
UPLOAD_REQUEST_MAX_BYTES = 4 * 1024 ** 3  # one request, all its files

USE_TZ = True


def _local_zone() -> str:
    """The machine's own IANA zone; UTC when it cannot be told."""
    try:
        import tzlocal

        return tzlocal.get_localzone_name() or "UTC"
    except Exception:
        return "UTC"


# Times shown by the server (limits, space, "available until", invitations) use this zone.
TIME_ZONE = os.environ.get("UTILEEFY_TIME_ZONE", "").strip() or _local_zone()
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "WARNING"},
}
