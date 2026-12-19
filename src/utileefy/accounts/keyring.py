"""Each person's keys, locked with a secret only their browser holds.

Saving a key makes (or reuses) a random 32-byte secret, encrypts the key with
AES-256-GCM under it, stores only the ciphertext and nonce, and hands the
secret to the browser as an http-only cookie. The server keeps no copy of the
secret: not in the database, the session, a log, or any response body. A run
that needs the key decrypts it from the cookie that came with the request.

The associated data binds a ciphertext to its person and key name, so a row
copied to another person or name does not decrypt.

What this does not stop: someone who controls the server changing the code to
capture a key during a run.
"""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from utileefy.accounts import audit
from utileefy.accounts.models import Key, Person

COOKIE = "utileefy_keyring"
MAX_AGE = 400 * 24 * 3600  # browsers cap cookie lifetimes at 400 days
OPENAI = "openai"
MAX_LENGTH = 512


def _secret(request) -> bytes | None:
    raw = request.COOKIES.get(COOKIE) or ""
    try:
        secret = base64.urlsafe_b64decode(raw.encode("ascii"))
    except (ValueError, binascii.Error):
        return None
    return secret if len(secret) == 32 else None


def _aad(person_pk: int, name: str) -> bytes:
    return f"{person_pk}:{name}".encode()


def _decrypt(secret: bytes, row: Key) -> str | None:
    try:
        return AESGCM(secret).decrypt(bytes(row.nonce), bytes(row.ciphertext), _aad(row.person_id, row.name)).decode()
    except (InvalidTag, ValueError, UnicodeDecodeError):
        return None


def _clean(value: str) -> str:
    """The key as typed, minus surrounding whitespace; never echoed in an error."""
    value = (value or "").strip()
    if not value:
        raise ValueError("Paste a key first.")
    if len(value) > MAX_LENGTH or any(c.isspace() for c in value) or not value.isprintable():
        raise ValueError("That doesn't look like an OpenAI key.")
    return value


@sensitive_variables("value", "secret")
def save(request, response, person: Person, name: str, value: str) -> None:
    """Encrypt and store *value* as *person*'s key *name*; set the cookie on *response*.

    The cookie's secret is reused only when the person already has keys and it
    opens every one of them. Otherwise (no cookie, someone else's cookie on a
    shared browser, or a person with no keys yet) a fresh secret is made, and
    the person's other keys, which it cannot open, are deleted.
    """
    value = _clean(value)
    existing = list(Key.objects.filter(person=person))
    secret = _secret(request)
    if secret is None or not existing or any(_decrypt(secret, row) is None for row in existing):
        secret = AESGCM.generate_key(bit_length=256)
        Key.objects.filter(person=person).exclude(name=name).delete()
    replaced = any(row.name == name for row in existing)
    nonce = os.urandom(12)
    ciphertext = AESGCM(secret).encrypt(nonce, value.encode(), _aad(person.pk, name))
    Key.objects.update_or_create(person=person, name=name, defaults={
        "ciphertext": ciphertext, "nonce": nonce, "last4": value[-4:], "updated": timezone.now()})
    audit.record(request, audit.KEY_REPLACED if replaced else audit.KEY_ADDED,
                 actor_email=person.email, target=name)
    response.set_cookie(COOKIE, base64.urlsafe_b64encode(secret).decode("ascii"), max_age=MAX_AGE,
                        path="/", secure=request.is_secure(), httponly=True, samesite="Lax")


def unlock(request, person: Person | None, name: str) -> str | None:
    """The key, or None when there is none, no cookie, or the cookie does not open it."""
    if person is None:
        return None
    secret = _secret(request)
    if secret is None:
        return None
    row = Key.objects.filter(person=person, name=name).first()
    return _decrypt(secret, row) if row is not None else None


def remove(person: Person, name: str, request=None) -> None:
    deleted, _ = Key.objects.filter(person=person, name=name).delete()
    if deleted:
        audit.record(request, audit.KEY_REMOVED, actor_email=person.email, target=name)


def status(person: Person | None, name: str) -> str | None:
    """The last four characters of a stored key, or None when there is none."""
    if person is None:
        return None
    row = Key.objects.filter(person=person, name=name).only("last4").first()
    return row.last4 if row is not None else None
