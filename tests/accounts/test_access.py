"""Which tools each person may use, enforced on the server."""

from __future__ import annotations

import json
import re

import pytest
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from conftest import make_png
from utileefy.accounts import access
from utileefy.accounts.models import Person
from utileefy.tools import BY_SLUG, TOOLS

pytestmark = pytest.mark.django_db

DENIED = {"error": "This tool isn't available to you."}


@pytest.fixture(autouse=True)
def google(settings, tmp_path):
    settings.GOOGLE_CLIENT_ID = "id.apps.googleusercontent.com"
    settings.GOOGLE_CLIENT_SECRET = "secret"
    settings.ADMIN_EMAIL = "boss@example.com"
    settings.JOBS_ROOT = tmp_path / "jobs"


def make(email: str, tools: list[str], admin: bool = False) -> Person:
    user = User.objects.create(username=email, email=email, is_superuser=admin, is_staff=admin)
    return Person.objects.create(user=user, status="active", tools=tools)


def signed_in(p: Person) -> Client:
    c = Client()
    c.force_login(p.user)
    return c


@pytest.fixture
def member():
    return make("ada@example.com", ["heic-to-jpg"])


@pytest.fixture
def admin():
    return make("boss@example.com", [], admin=True)


def page_slugs(html: str) -> set[str]:
    return set(re.findall(r'href="/tools/([a-z0-9-]+)"', html))


def page_data(html: str) -> dict:
    return json.loads(re.search(r'<script id="page-data"[^>]*>(.*?)</script>', html, re.S).group(1))


class TestAllowedTools:
    def test_admin_may_use_every_tool(self, admin):
        assert access.allowed_tools(admin) == {t.slug for t in TOOLS}
        assert access.may_use(admin, "transcribe")

    def test_member_gets_their_list_and_unknown_slugs_drop_out(self):
        p = make("x@example.com", ["heic-to-jpg", "gone-tool"])
        assert access.allowed_tools(p) == {"heic-to-jpg"}
        assert access.may_use(p, "heic-to-jpg") and not access.may_use(p, "transcribe")

    def test_no_person_may_use_nothing(self):
        assert access.allowed_tools(None) == set()
        assert not access.may_use(None, "heic-to-jpg")


class TestPages:
    def test_member_sees_only_their_tools(self, member):
        html = signed_in(member).get("/").content.decode()
        assert page_slugs(html) == {"heic-to-jpg"}
        assert [t["slug"] for t in page_data(html)["catalogue"]] == ["heic-to-jpg"]

    def test_member_gets_404_for_a_tool_they_lack(self, member):
        c = signed_in(member)
        assert c.get("/tools/transcribe").status_code == 404
        assert c.get("/tools/heic-to-jpg").status_code == 200

    def test_tool_page_siblings_and_catalogue_only_list_allowed_tools(self):
        p = make("two@example.com", ["heic-to-jpg", "convert-image"])
        html = signed_in(p).get("/tools/heic-to-jpg").content.decode()
        assert {t["slug"] for t in page_data(html)["catalogue"]} == {"heic-to-jpg", "convert-image"}
        assert "/tools/remove-background" not in html

    def test_admin_sees_every_tool(self, admin):
        html = signed_in(admin).get("/").content.decode()
        assert page_slugs(html) == {t.slug for t in TOOLS}


class TestApi:
    def test_run_of_a_disallowed_tool_is_refused(self, member, tmp_path):
        png = make_png(tmp_path / "a.png")
        res = signed_in(member).post("/api/tools/transcribe/run", {"files": SimpleUploadedFile("a.png", png.read_bytes())})
        assert res.status_code == 403 and res.json() == DENIED

    def test_run_of_an_allowed_tool_is_not_refused(self, member, tmp_path):
        png = make_png(tmp_path / "a.png")
        res = signed_in(member).post("/api/tools/heic-to-jpg/run", {"wait": "1", "files": SimpleUploadedFile("a.png", png.read_bytes())})
        assert res.status_code != 403

    def test_estimate_of_a_disallowed_tool_is_refused(self, member):
        res = signed_in(member).post("/api/tools/walkthrough/estimate", {"token": "staged:x/y"})
        assert res.status_code == 403 and res.json() == DENIED

    def test_generic_api_is_admin_only(self, member, admin, tmp_path):
        png = make_png(tmp_path / "a.png")

        def run(c):
            return c.post("/api/run/image/convert", {"to": "jpeg", "wait": "1", "files": SimpleUploadedFile("a.png", png.read_bytes())})

        m = signed_in(member)
        for res in (m.get("/api/ops"), run(m)):
            assert res.status_code == 403 and res.json() == {"error": "Admins only."}
        a = signed_in(admin)
        assert a.get("/api/ops").status_code == 200
        assert run(a).status_code in (200, 202)


def test_transcribe_openai_tool():
    t = BY_SLUG["transcribe-openai"]
    assert t.title == "Transcribe with OpenAI" and t.badge == "openai"
    assert t.on_box is True and t.fixed["engine"] == "openai"
    assert BY_SLUG["transcribe"].on_box is True and BY_SLUG["transcribe"].fixed["engine"] == "local"
    assert BY_SLUG["translate-image"].on_box is False
