"""The admin site: everything about a person on one page, and every task done from where it starts."""

from __future__ import annotations

import json
import re
import shutil
from collections import namedtuple
from datetime import timedelta
from urllib.parse import quote

import pytest
from django.contrib import admin as django_admin
from django.contrib.auth.models import Group, User
from django.core import mail
from django.test import Client
from django.utils import timezone

from utileefy.accounts import audit, people
from utileefy.accounts.models import (
    AuditEntry, Invitation, Key, Limit, Person, Preset, PresetLimit, RunRecord,
)
from utileefy.web import jobs

pytestmark = pytest.mark.django_db

SITE = "https://tools.example.org/"
BOSS = "boss@example.com"
Usage = namedtuple("Usage", "total used free")


@pytest.fixture(autouse=True)
def google(settings, tmp_path):
    settings.GOOGLE_CLIENT_ID = "id.apps.googleusercontent.com"
    settings.GOOGLE_CLIENT_SECRET = "secret"
    settings.ADMIN_EMAIL = BOSS
    settings.JOBS_ROOT = tmp_path / "jobs"
    settings.EMAIL_HOST = "smtp.example.org"
    settings.SITE_URL = SITE


def make(email: str, tools=(), admin=False, status="active", preset=None) -> Person:
    user = User.objects.create(username=email, email=email, is_superuser=admin, is_staff=admin,
                               first_name="Ada" if not admin else "Boss")
    return Person.objects.create(user=user, status=status, tools=list(tools), preset=preset)


@pytest.fixture
def boss() -> Person:
    return make(BOSS, admin=True)


@pytest.fixture
def client(boss) -> Client:
    c = Client()
    c.force_login(boss.user)
    return c


@pytest.fixture
def ada() -> Person:
    return make("ada@example.com", tools=["heic-to-jpg", "merge-pdfs"])


def page(person: Person) -> str:
    return f"/admin/accounts/person/{person.pk}/change/"


def messages_of(response) -> list[str]:
    return [str(m) for m in response.context["messages"]] if response.context else []


class TestPersonPage:
    def test_every_section_on_one_page_with_titles_not_slugs(self, client, ada):
        Limit.objects.create(person=ada, tool="merge-pdfs", per_3h=2, per_week=9)
        RunRecord.objects.create(job="j1", person=ada, email=ada.email, tool="merge-pdfs", state="done",
                                 cpu_s=1.5, peak_mb=80, disk_bytes=2048)
        audit.record(None, audit.SIGN_IN, actor_email=ada.email)
        Invitation.objects.create(person=ada, expires=timezone.now() + timedelta(days=3))
        Person.objects.filter(pk=ada.pk).update(status="invited")  # so every button applies
        res = client.get(page(ada))
        assert res.status_code == 200
        html = res.content.decode()
        for heading in ("Tools", "Limits", "Usage", "Recent activity", "Invitation", "Keys"):
            assert re.search(rf"<h2[^>]*>\s*{heading}\s*</h2>", html), heading
        assert "HEIC to JPG" in html and "Merge PDFs" in html
        assert ">heic-to-jpg<" not in html and ">merge-pdfs<" not in html
        # the audit lines link to the log filtered to this email
        assert f"/admin/accounts/auditentry/?actor_email={quote(ada.email)}" in html
        for button in ("Suspend", "Activate", "Delete", "Renew invitation", "Revoke invitation"):
            assert button in html, button
        assert "OpenAI key: not set" in html

    def test_never_a_key_value(self, client, ada):
        Key.objects.create(person=ada, name="openai", ciphertext=b"sk-SECRETCIPHER", nonce=b"n" * 12, last4="q9Zt")
        html = client.get(page(ada)).content.decode()
        assert "OpenAI key: set" in html
        assert "q9Zt" not in html and "SECRETCIPHER" not in html

    def test_saving_tools_and_limits_is_audited(self, client, ada):
        data = {
            "email": "ada@example.com", "first_name": "Ada", "last_name": "L", "space_gb": "5",
            "tools": ["heic-to-jpg", "split-pdf"],
            "limits-TOTAL_FORMS": "1", "limits-INITIAL_FORMS": "0",
            "limits-MIN_NUM_FORMS": "0", "limits-MAX_NUM_FORMS": "1000",
            "limits-0-tool": "split-pdf", "limits-0-per_3h": "", "limits-0-per_week": "4",
        }
        res = client.post(page(ada), data)
        assert res.status_code == 302, res.content.decode()[:3000]
        ada.refresh_from_db()
        assert ada.tools == ["heic-to-jpg", "split-pdf"]
        assert list(ada.limits.values_list("tool", "per_3h", "per_week")) == [("split-pdf", None, 4)]
        tools = AuditEntry.objects.get(action=audit.TOOLS_CHANGED)
        assert tools.target == "ada@example.com" and tools.actor_email == BOSS
        assert "Merge PDFs" in tools.detail and "Split a PDF" in tools.detail and "→" in tools.detail
        assert AuditEntry.objects.filter(action=audit.LIMITS_CHANGED, target="ada@example.com").exists()

    def test_changing_the_email_rekeys_their_jobs(self, client, ada):
        job, _, _ = jobs.create(ada.email)
        data = {
            "email": "Ada.New@Example.com", "first_name": "Ada", "last_name": "", "space_gb": "5",
            "tools": ["heic-to-jpg", "merge-pdfs"],
            "limits-TOTAL_FORMS": "0", "limits-INITIAL_FORMS": "0",
            "limits-MIN_NUM_FORMS": "0", "limits-MAX_NUM_FORMS": "1000",
        }
        assert client.post(page(ada), data).status_code == 302
        ada.refresh_from_db()
        assert ada.email == "ada.new@example.com" and ada.user.username == "ada.new@example.com"
        assert jobs.owner_of(job) == "ada.new@example.com"
        assert AuditEntry.objects.filter(target="ada.new@example.com", detail__contains="ada@example.com").exists()

    def test_an_email_someone_else_has_is_refused(self, client, ada):
        make("bo@example.com")
        data = {
            "email": "BO@example.com", "first_name": "", "last_name": "", "space_gb": "5", "tools": [],
            "limits-TOTAL_FORMS": "0", "limits-INITIAL_FORMS": "0",
            "limits-MIN_NUM_FORMS": "0", "limits-MAX_NUM_FORMS": "1000",
        }
        res = client.post(page(ada), data)
        assert res.status_code == 200
        ada.refresh_from_db()
        assert ada.email == "ada@example.com"


    def test_the_local_admin_without_an_email_can_save_their_page(self, settings):
        settings.GOOGLE_CLIENT_ID = settings.GOOGLE_CLIENT_SECRET = settings.ADMIN_EMAIL = ""  # laptop mode
        from utileefy.accounts import access
        local = access.local_admin().person
        data = {
            "email": "", "first_name": "", "last_name": "", "space_gb": "5", "tools": ["split-pdf"],
            "limits-TOTAL_FORMS": "0", "limits-INITIAL_FORMS": "0",
            "limits-MIN_NUM_FORMS": "0", "limits-MAX_NUM_FORMS": "1000",
        }
        assert Client().post(page(local), data).status_code == 302
        local.refresh_from_db()
        assert local.user.email == "" and local.user.username == "local"

    def test_a_member_cannot_have_their_email_blanked(self, client, ada):
        data = {
            "email": "", "first_name": "", "last_name": "", "space_gb": "5", "tools": [],
            "limits-TOTAL_FORMS": "0", "limits-INITIAL_FORMS": "0",
            "limits-MIN_NUM_FORMS": "0", "limits-MAX_NUM_FORMS": "1000",
        }
        assert client.post(page(ada), data).status_code == 200
        ada.refresh_from_db()
        assert ada.email == "ada@example.com"


class TestButtons:
    def test_suspend_then_activate(self, client, ada):
        epoch = ada.session_epoch
        res = client.post(page(ada).replace("change/", "suspend/"), follow=True)
        ada.refresh_from_db()
        assert ada.status == "suspended" and ada.session_epoch == epoch + 1
        assert AuditEntry.objects.filter(action=audit.PERSON_SUSPENDED, target=ada.email, actor_email=BOSS).exists()
        assert res.redirect_chain[-1][0] == page(ada)
        client.post(page(ada).replace("change/", "activate/"))
        ada.refresh_from_db()
        assert ada.status == "active"
        assert AuditEntry.objects.filter(action=audit.PERSON_ACTIVATED, target=ada.email).exists()

    def test_buttons_do_nothing_on_get(self, client, ada):
        client.get(page(ada).replace("change/", "suspend/"))
        ada.refresh_from_db()
        assert ada.status == "active"

    def test_suspending_yourself_is_refused(self, client, boss):
        res = client.post(page(boss).replace("change/", "suspend/"), follow=True)
        boss.refresh_from_db()
        assert boss.status == "active"
        assert any("yourself" in m for m in messages_of(res))
        assert not AuditEntry.objects.filter(action=audit.PERSON_SUSPENDED).exists()

    def test_deleting_yourself_is_refused(self, client, boss):
        res = client.post(page(boss).replace("change/", "delete/"), {"post": "yes"}, follow=True)
        assert Person.objects.filter(pk=boss.pk).exists()
        assert any("yourself" in m for m in messages_of(res))

    def test_the_last_admin_cannot_go(self, boss):
        assert "last" in people.refusal(None, [boss], "delete")
        assert "last" in people.refusal(None, [boss], "suspend")
        other = make("second@example.com", admin=True)
        assert people.refusal(other, [boss], "delete") is None

    def test_renew_and_revoke(self, client, ada):
        inv = Invitation.objects.create(person=ada, sent=timezone.now() - timedelta(days=8),
                                        expires=timezone.now() - timedelta(days=1))
        res = client.post(page(ada).replace("change/", "renew/"), follow=True)
        inv.refresh_from_db()
        assert inv.state == "open" and len(mail.outbox) == 1
        assert any("ada@example.com" in m for m in messages_of(res))
        client.post(page(ada).replace("change/", "revoke/"))
        inv.refresh_from_db()
        assert inv.state == "revoked"


class TestDelete:
    def test_deleting_removes_files_keeps_records_and_audit(self, client, ada):
        job, in_dir, out_dir = jobs.create(ada.email)
        (in_dir / "a.pdf").write_bytes(b"x")
        (out_dir / "b.pdf").write_bytes(b"y")
        (jobs.root() / job / "run.json").write_text(json.dumps({"finished": 1}), encoding="utf-8")
        staged, _, _ = jobs.create(ada.email)  # an upload that never ran
        theirs_not, _, _ = jobs.create("someone@example.com")
        RunRecord.objects.create(job=job, person=ada, email=ada.email, tool="merge-pdfs", state="done")
        audit.record(None, audit.SIGN_IN, actor_email=ada.email)
        Invitation.objects.create(person=ada, expires=timezone.now() + timedelta(days=7))
        Key.objects.create(person=ada, ciphertext=b"c", nonce=b"n" * 12, last4="abcd")
        user_id = ada.user_id
        ask = client.get(page(ada).replace("change/", "delete/"))
        assert ask.status_code == 200 and "permission" not in ask.content.decode().lower()

        res = client.post(page(ada).replace("change/", "delete/"), {"post": "yes"})
        assert res.status_code == 302
        assert not Person.objects.filter(pk=ada.pk).exists() and not User.objects.filter(pk=user_id).exists()
        base = jobs.root() / job
        assert not (base / "in").exists() and not (base / "out").exists()
        assert (base / "run.json").is_file() and jobs.owner_of(job) == ""
        assert not (jobs.root() / staged).exists()
        assert jobs.owner_of(theirs_not) == "someone@example.com"
        rec = RunRecord.objects.get(job=job)
        assert rec.person is None and rec.email == "ada@example.com"
        assert AuditEntry.objects.filter(action=audit.SIGN_IN, actor_email="ada@example.com").exists()
        assert AuditEntry.objects.filter(action=audit.PERSON_DELETED, target="ada@example.com").exists()

    def test_bulk_delete_refuses_a_set_holding_yourself(self, client, boss, ada):
        res = client.post("/admin/accounts/person/", {
            "action": "delete_selected", "_selected_action": [boss.pk, ada.pk], "post": "yes"}, follow=True)
        assert Person.objects.filter(pk=ada.pk).exists() and Person.objects.filter(pk=boss.pk).exists()
        assert any("yourself" in m for m in messages_of(res))

    def test_bulk_delete_asks_first_then_deletes(self, client, ada):
        bo = make("bo@example.com")
        job, _, _ = jobs.create(bo.email)
        ask = client.post("/admin/accounts/person/", {"action": "delete_selected", "_selected_action": [ada.pk, bo.pk]})
        assert ask.status_code == 200 and Person.objects.filter(pk=ada.pk).exists()
        client.post("/admin/accounts/person/", {
            "action": "delete_selected", "_selected_action": [ada.pk, bo.pk], "post": "yes"})
        assert not Person.objects.filter(pk__in=[ada.pk, bo.pk]).exists()
        assert not (jobs.root() / job).exists()
        assert AuditEntry.objects.filter(action=audit.PERSON_DELETED).count() == 2

    def test_a_tool_limited_twice_is_refused(self, client, ada):
        data = {
            "email": "ada@example.com", "first_name": "", "last_name": "", "space_gb": "5", "tools": [],
            "limits-TOTAL_FORMS": "2", "limits-INITIAL_FORMS": "0",
            "limits-MIN_NUM_FORMS": "0", "limits-MAX_NUM_FORMS": "1000",
            "limits-0-tool": "split-pdf", "limits-0-per_3h": "1", "limits-0-per_week": "",
            "limits-1-tool": "split-pdf", "limits-1-per_3h": "2", "limits-1-per_week": "",
        }
        assert client.post(page(ada), data).status_code == 200
        assert not ada.limits.exists()

    def test_bulk_suspend(self, client, ada):
        bo = make("bo@example.com")
        client.post("/admin/accounts/person/", {"action": "suspend_people", "_selected_action": [ada.pk, bo.pk]})
        assert set(Person.objects.filter(status="suspended").values_list("pk", flat=True)) == {ada.pk, bo.pk}


class TestInvite:
    def test_invite_with_family(self, client):
        family = Preset.objects.get(name="Family")
        family.tools = ["heic-to-jpg", "merge-pdfs"]
        family.save()
        PresetLimit.objects.create(preset=family, tool="merge-pdfs", per_3h=2, per_week=10)

        people_list = client.get("/admin/accounts/person/").content.decode()
        assert "Invite someone" in people_list and "/admin/accounts/person/invite/" in people_list
        form = client.get("/admin/accounts/person/invite/")
        assert form.status_code == 200 and "Family" in form.content.decode()

        res = client.post("/admin/accounts/person/invite/", {
            "email": "Cleo@Example.com", "first_name": "Cleo", "last_name": "", "preset": family.pk,
            "space_gb": "", "limits-TOTAL_FORMS": "0", "limits-INITIAL_FORMS": "0",
            "limits-MIN_NUM_FORMS": "0", "limits-MAX_NUM_FORMS": "1000",
        })
        cleo = Person.objects.get(user__email="cleo@example.com")
        assert res.status_code == 302 and res["Location"] == page(cleo)
        assert cleo.status == "invited" and cleo.tools == ["heic-to-jpg", "merge-pdfs"] and cleo.space_gb == 10
        assert list(cleo.limits.values_list("tool", "per_3h", "per_week")) == [("merge-pdfs", 2, 10)]
        inv = cleo.invitations.get()
        assert abs((inv.expires - timezone.now()) - timedelta(days=7)) < timedelta(minutes=1)
        assert len(mail.outbox) == 1 and SITE in mail.outbox[0].body
        assert AuditEntry.objects.filter(action=audit.INVITATION_SENT, target="cleo@example.com").exists()

        # editing the preset afterwards changes nobody...
        family.tools = ["split-pdf"]
        family.space_gb = 7
        family.save()
        cleo.refresh_from_db()
        assert cleo.tools == ["heic-to-jpg", "merge-pdfs"]

        # ...until Apply to everyone, which first shows who changes
        confirm = client.get(f"/admin/accounts/preset/{family.pk}/apply/")
        assert confirm.status_code == 200 and "cleo@example.com" in confirm.content.decode()
        cleo.refresh_from_db()
        assert cleo.tools == ["heic-to-jpg", "merge-pdfs"]
        client.post(f"/admin/accounts/preset/{family.pk}/apply/", {"post": "yes"})
        cleo.refresh_from_db()
        assert cleo.tools == ["split-pdf"] and cleo.space_gb == 7
        assert list(cleo.limits.values_list("tool", "per_3h", "per_week")) == [("merge-pdfs", 2, 10)]
        assert AuditEntry.objects.filter(action=audit.TOOLS_CHANGED, target="cleo@example.com").exists()

    def test_hand_picked_tools_and_a_limit(self, client):
        res = client.post("/admin/accounts/person/invite/", {
            "email": "dan@example.com", "first_name": "", "last_name": "", "preset": "",
            "tools": ["split-pdf"], "space_gb": "2",
            "limits-TOTAL_FORMS": "1", "limits-INITIAL_FORMS": "0",
            "limits-MIN_NUM_FORMS": "0", "limits-MAX_NUM_FORMS": "1000",
            "limits-0-tool": "split-pdf", "limits-0-per_3h": "1", "limits-0-per_week": "",
        })
        dan = Person.objects.get(user__email="dan@example.com")
        assert res.status_code == 302
        assert dan.tools == ["split-pdf"] and dan.space_gb == 2 and dan.preset is None
        assert list(dan.limits.values_list("tool", "per_3h", "per_week")) == [("split-pdf", 1, None)]

    def test_inviting_a_known_email_links_to_their_page(self, client, ada):
        res = client.post("/admin/accounts/person/invite/", {
            "email": "ADA@example.com", "preset": "", "tools": ["split-pdf"], "space_gb": "",
            "limits-TOTAL_FORMS": "0", "limits-INITIAL_FORMS": "0",
            "limits-MIN_NUM_FORMS": "0", "limits-MAX_NUM_FORMS": "1000",
        })
        assert res.status_code == 200 and page(ada) in res.content.decode()

    def test_without_mail_settings_the_text_to_send_is_shown(self, client, settings):
        settings.EMAIL_HOST = ""
        res = client.post("/admin/accounts/person/invite/", {
            "email": "eve@example.com", "preset": Preset.objects.get(name="Client").pk, "space_gb": "",
            "limits-TOTAL_FORMS": "0", "limits-INITIAL_FORMS": "0",
            "limits-MIN_NUM_FORMS": "0", "limits-MAX_NUM_FORMS": "1000",
        }, follow=True)
        text = " ".join(messages_of(res))
        assert SITE in text and "sign in with this Google account: eve@example.com" in text

    def test_a_preset_and_hand_picked_limits_are_not_both_taken(self, client):
        res = client.post("/admin/accounts/person/invite/", {
            "email": "fay@example.com", "preset": Preset.objects.get(name="Client").pk, "space_gb": "",
            "limits-TOTAL_FORMS": "1", "limits-INITIAL_FORMS": "0",
            "limits-MIN_NUM_FORMS": "0", "limits-MAX_NUM_FORMS": "1000",
            "limits-0-tool": "split-pdf", "limits-0-per_3h": "1", "limits-0-per_week": "",
        })
        assert res.status_code == 200 and not Person.objects.filter(user__email="fay@example.com").exists()

    def test_add_person_leads_to_the_invite_form(self, client):
        res = client.get("/admin/accounts/person/add/")
        assert res.status_code == 302 and res["Location"].endswith("/admin/accounts/person/invite/")


class TestLists:
    def test_invitations_list_links_to_the_person(self, client, ada):
        inv = Invitation.objects.create(person=ada, expires=timezone.now() + timedelta(days=7))
        html = client.get("/admin/accounts/invitation/").content.decode()
        assert page(ada) in html and "open" in html
        client.post("/admin/accounts/invitation/", {"action": "revoke_invitations", "_selected_action": [inv.pk]})
        inv.refresh_from_db()
        assert inv.state == "revoked"
        assert "revoked" in client.get("/admin/accounts/invitation/").content.decode()

    def test_audit_log_is_read_only_and_filters_by_email(self, client, ada):
        audit.record(None, audit.SIGN_IN, actor_email=ada.email)
        audit.record(None, audit.SIGN_IN, actor_email="zed@example.com")
        res = client.get(f"/admin/accounts/auditentry/?actor_email={quote(ada.email)}")
        html = res.content.decode()
        assert res.status_code == 200 and "ada@example.com" in html and "zed@example.com</td>" not in html
        assert client.get("/admin/accounts/auditentry/add/").status_code == 403

    def test_usage_sums_and_disk_flag(self, client, ada, monkeypatch, settings):
        RunRecord.objects.create(job="u1", person=ada, email=ada.email, tool="merge-pdfs", state="done",
                                 cpu_s=2.0, peak_mb=100, disk_bytes=1024 ** 2)
        RunRecord.objects.create(job="u2", person=ada, email=ada.email, tool="merge-pdfs", state="done",
                                 cpu_s=3.0, peak_mb=150, disk_bytes=1024 ** 2,
                                 started=timezone.now() - timedelta(days=2))
        html = client.get("/admin/accounts/runrecord/?period=day").content.decode()
        assert "Merge PDFs" in html and page(ada) in html
        assert "Box disk below" not in html
        settings.DISK_FLOOR_BYTES = 15 * 1024 ** 3
        monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(100 * 1024 ** 3, 0, 1024 ** 3))
        html = client.get("/admin/accounts/runrecord/?period=week").content.decode()
        assert "Box disk below the 15 GB floor" in html

    def test_django_users_and_groups_are_hidden(self):
        assert not django_admin.site.is_registered(User)
        assert not django_admin.site.is_registered(Group)


class TestWhoSeesIt:
    def test_a_member_is_kept_out(self, ada):
        c = Client()
        c.force_login(ada.user)
        res = c.get("/admin/", follow=True)
        assert res.status_code == 403 or res.redirect_chain[-1][0] != "/admin/"
        assert "Invite someone" not in res.content.decode()

    def test_admin_logout_is_the_sites(self, client):
        res = client.post("/admin/logout/")
        assert res.status_code == 302 and res["Location"] == "/"


def form_data(email: str, tools=(), **extra) -> dict:
    return {
        "email": email, "first_name": "", "last_name": "", "space_gb": "5", "tools": list(tools),
        "limits-TOTAL_FORMS": "0", "limits-INITIAL_FORMS": "0",
        "limits-MIN_NUM_FORMS": "0", "limits-MAX_NUM_FORMS": "1000", **extra,
    }


class TestFixRound1:
    def test_the_admins_email_is_not_edited_here(self, client, boss):
        res = client.post(page(boss), form_data("other@example.com"))
        assert res.status_code == 200 and "UTILEEFY_ADMIN_EMAIL" in res.content.decode()
        boss.refresh_from_db()
        assert boss.email == BOSS
        assert not AuditEntry.objects.filter(action=audit.EMAIL_CHANGED).exists()

    def test_nobody_else_gets_the_admin_email(self, client, ada):
        res = client.post(page(ada), form_data(BOSS.upper()))
        assert res.status_code == 200 and "UTILEEFY_ADMIN_EMAIL" in res.content.decode()
        ada.refresh_from_db()
        assert ada.email == "ada@example.com"

    def test_no_one_is_invited_under_the_admin_email(self, client, settings):
        settings.ADMIN_EMAIL = "owner@example.com"  # not yet a person
        res = client.post("/admin/accounts/person/invite/", {
            "email": "Owner@example.com", "preset": "", "tools": ["split-pdf"], "space_gb": "",
            "limits-TOTAL_FORMS": "0", "limits-INITIAL_FORMS": "0",
            "limits-MIN_NUM_FORMS": "0", "limits-MAX_NUM_FORMS": "1000"})
        assert res.status_code == 200 and not User.objects.filter(email__iexact="owner@example.com").exists()

    def test_no_delete_or_email_change_while_a_run_is_running(self, client, ada):
        RunRecord.objects.create(job="busy", person=ada, email=ada.email, tool="merge-pdfs", state="running")
        res = client.post(page(ada).replace("change/", "delete/"), {"post": "yes"}, follow=True)
        assert Person.objects.filter(pk=ada.pk).exists()
        assert any("running" in m for m in messages_of(res))
        res = client.post("/admin/accounts/person/", {
            "action": "delete_selected", "_selected_action": [ada.pk], "post": "yes"}, follow=True)
        assert Person.objects.filter(pk=ada.pk).exists()
        assert any("running" in m for m in messages_of(res))
        res = client.post(page(ada), form_data("ada.new@example.com", ["heic-to-jpg", "merge-pdfs"]))
        assert res.status_code == 200 and "running" in res.content.decode()
        ada.refresh_from_db()
        assert ada.email == "ada@example.com"

    def test_a_live_run_in_memory_also_blocks(self, client, ada, monkeypatch):
        from types import SimpleNamespace
        from utileefy.web import runs
        job, _, _ = jobs.create(ada.email)
        monkeypatch.setattr(runs, "get", lambda j: SimpleNamespace(state="running") if j == job else None)
        client.post(page(ada).replace("change/", "delete/"), {"post": "yes"})
        assert Person.objects.filter(pk=ada.pk).exists()

    def test_staff_without_superuser_is_kept_out(self):
        staff = make("staff@example.com")
        staff.user.is_staff = True
        staff.user.save()
        c = Client()
        c.force_login(staff.user)
        assert c.get("/admin/accounts/person/").status_code != 200
        res = c.get("/admin/", follow=True)
        assert "Invite someone" not in res.content.decode() and "People" not in res.content.decode()

    def test_email_and_tools_changed_together_audit_under_the_new_email(self, client, ada):
        audit.record(None, audit.SIGN_IN, actor_email="ada@example.com")
        assert client.post(page(ada), form_data("ada.new@example.com", ["split-pdf"])).status_code == 302
        tools = AuditEntry.objects.get(action=audit.TOOLS_CHANGED)
        assert tools.target == "ada.new@example.com"
        html = client.get(page(ada)).content.decode()
        assert "sign-in" in html  # the entry under the old email still shows on their page

    def test_recent_activity_names_tools_by_title(self, client, ada):
        audit.record(None, audit.RUN_STARTED, actor_email=ada.email, target="merge-pdfs")
        html = client.get(page(ada)).content.decode()
        assert "run started Merge PDFs" in html and "run started merge-pdfs" not in html

    def test_signing_out_needs_a_post(self, client):
        for url in ("/admin/logout/", "/auth/logout"):
            assert client.get(url).status_code == 405, url
        assert client.post("/auth/logout").status_code == 302

    def test_the_site_header_signs_out_with_a_form(self, ada):
        c = Client()
        c.force_login(ada.user)
        html = c.get("/about").content.decode()
        assert re.search(r'<form[^>]*method="post"[^>]*action="/auth/logout"|<form[^>]*action="/auth/logout"[^>]*method="post"', html)
        assert 'href="/auth/logout"' not in html


class TestAuditWhoIsOneQuery:
    def test_the_who_column_costs_a_constant_number_of_queries(self, client, ada, django_assert_max_num_queries):
        for n in range(12):
            audit.record(None, audit.SIGN_IN, actor_email=ada.email if n % 2 else f"other{n}@example.com")
        with django_assert_max_num_queries(12):  # one per row would be 12 on top of the page's own
            html = client.get("/admin/accounts/auditentry/").content.decode()
        assert page(ada) in html
