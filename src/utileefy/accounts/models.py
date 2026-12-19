"""People, presets, limits, invitations, keys, audit and run records."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

STATUSES = [("invited", "invited"), ("active", "active"), ("suspended", "suspended")]
RUN_STATES = [(s, s) for s in ("running", "done", "failed", "refused")]


def _tool_title(slug: str) -> str:
    from utileefy.tools import title  # here: the shelf imports every operation

    return title(slug)


class Preset(models.Model):
    name = models.CharField(max_length=100, unique=True)
    tools = models.JSONField(default=list)
    space_gb = models.PositiveIntegerField(default=5)
    created = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return self.name


class PresetLimit(models.Model):
    preset = models.ForeignKey(Preset, on_delete=models.CASCADE, related_name="limits")
    tool = models.CharField(max_length=100)
    per_3h = models.PositiveIntegerField(null=True, blank=True)
    per_week = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["preset", "tool"], name="uniq_presetlimit_preset_tool")]

    def __str__(self) -> str:
        return _tool_title(self.tool)


class Person(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="person")
    status = models.CharField(max_length=10, choices=STATUSES, default="invited")
    preset = models.ForeignKey(Preset, null=True, blank=True, on_delete=models.SET_NULL, related_name="people")
    tools = models.JSONField(default=list)
    space_gb = models.PositiveIntegerField(default=5)
    created = models.DateTimeField(default=timezone.now)
    last_sign_in = models.DateTimeField(null=True, blank=True)
    # Google's stable account id, pinned at the first sign-in: a recycled email is a different account.
    sub = models.CharField(max_length=255, blank=True, default="")
    # Sessions are signed cookies the server cannot delete; bumping this ends every one of them.
    session_epoch = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name_plural = "people"

    @property
    def email(self) -> str:
        return (self.user.email or "").lower()

    def __str__(self) -> str:
        return self.email


class Limit(models.Model):
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="limits")
    tool = models.CharField(max_length=100)
    per_3h = models.PositiveIntegerField(null=True, blank=True)
    per_week = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["person", "tool"], name="uniq_limit_person_tool")]

    def __str__(self) -> str:
        return _tool_title(self.tool)


class Invitation(models.Model):
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="invitations")
    sent = models.DateTimeField(default=timezone.now)
    expires = models.DateTimeField()
    revoked = models.BooleanField(default=False)
    accepted = models.DateTimeField(null=True, blank=True)

    @property
    def state(self) -> str:
        if self.revoked:
            return "revoked"
        if self.accepted is not None:
            return "accepted"
        if timezone.now() >= self.expires:
            return "expired"
        return "open"


class Key(models.Model):
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="keys")
    name = models.CharField(max_length=50, default="openai")
    ciphertext = models.BinaryField()
    nonce = models.BinaryField()
    last4 = models.CharField(max_length=4)
    updated = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["person", "name"], name="uniq_key_person_name")]

    def __str__(self) -> str:
        # Never the key, nor its last four: the admin sees only that one is set.
        return f"{self.name} key: set"

    def __repr__(self) -> str:
        return f"<Key {self.name} of person {self.person_id}>"


class AuditEntry(models.Model):
    time = models.DateTimeField(default=timezone.now)
    actor_email = models.CharField(max_length=254, blank=True)
    ip = models.CharField(max_length=64, blank=True)
    action = models.CharField(max_length=100)
    target = models.CharField(max_length=254, blank=True)
    detail = models.TextField(blank=True)

    class Meta:
        ordering = ["-time", "-id"]
        verbose_name = "audit entry"
        verbose_name_plural = "audit log"
        indexes = [models.Index(fields=["actor_email", "time"], name="audit_actor_time")]


class RunRecord(models.Model):
    job = models.CharField(max_length=64, unique=True)
    person = models.ForeignKey(Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="runs")
    email = models.CharField(max_length=254, blank=True)
    tool = models.CharField(max_length=100)
    op = models.CharField(max_length=100, blank=True)
    started = models.DateTimeField(default=timezone.now)
    duration_s = models.FloatField(null=True, blank=True)
    cpu_s = models.FloatField(null=True, blank=True)
    peak_mb = models.FloatField(null=True, blank=True)
    disk_bytes = models.BigIntegerField(null=True, blank=True)
    state = models.CharField(max_length=10, choices=RUN_STATES, default="running")
    own_key = models.BooleanField(default=False)

    class Meta:
        verbose_name = "run"
        verbose_name_plural = "usage"
