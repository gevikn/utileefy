"""Retention, the 2 GB upload limit, per-person space and the disk floor."""

from __future__ import annotations

import os
import shutil
import time
from collections import namedtuple
from datetime import datetime, timezone as dt_tz

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import InMemoryUploadedFile, SimpleUploadedFile
from django.test import Client
from django.utils import timezone

from utileefy.accounts import space
from utileefy.accounts.models import Person
from utileefy.web import history, jobs

pytestmark = pytest.mark.django_db
GB = 1024 ** 3
HOUR = 3600
Usage = namedtuple("Usage", "total used free")


@pytest.fixture(autouse=True)
def jobs_root(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "JOBS_ROOT", tmp_path / "jobs")
    return tmp_path / "jobs"


@pytest.fixture(autouse=True)
def real_floor(monkeypatch, settings):
    """conftest zeroes the floor for other tests; here it is the real 15 GB, over a roomy fake disk."""
    settings.GOOGLE_CLIENT_ID = "id.apps.googleusercontent.com"  # not laptop mode: force_login is honoured
    settings.GOOGLE_CLIENT_SECRET = "secret"
    settings.ADMIN_EMAIL = "boss@example.com"
    monkeypatch.setattr(settings, "DISK_FLOOR_BYTES", 15 * GB)
    monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(1000 * GB, 0, 500 * GB))


def make(email="ada@example.com", admin=False, space_gb=10) -> Person:
    user = User.objects.create(username=email, email=email, is_superuser=admin, is_staff=admin)
    return Person.objects.create(user=user, status="active", tools=["heic-to-jpg"], space_gb=space_gb)


def signed_in(p: Person) -> Client:
    c = Client()
    c.force_login(p.user)
    return c


def age(path, seconds):
    t = time.time() - seconds
    os.utime(path, (t, t))


def nothing_saved(jobs_root) -> bool:
    return not jobs_root.exists() or not list(jobs_root.iterdir())


def a_run(owner="", in_age=0, out_age=0, size=10):
    """A finished run whose in/ and out/ were last touched that long ago."""
    job_id, in_dir, out_dir = jobs.create(owner)
    (in_dir / "a.bin").write_bytes(b"x" * size)
    (out_dir / "b.bin").write_bytes(b"y" * size)
    history.started(job_id, op="heic-to-jpg", user=None, inputs=["a.bin"], tool="heic-to-jpg")
    history.finished(job_id, state="done")
    record = history.read(job_id)
    record["finished"] = time.time() - out_age
    history._write(job_id, record)
    age(in_dir, in_age)
    age(out_dir, out_age)
    return job_id


class TestSweep:
    def test_uploads_go_after_24_hours_results_stay_to_7_days(self, jobs_root):
        job_id = a_run(in_age=25 * HOUR, out_age=25 * HOUR)
        assert jobs.sweep() == 1
        assert not (jobs_root / job_id / "in").exists()
        assert (jobs_root / job_id / "out").is_dir()

    def test_results_go_after_8_days_and_the_record_and_owner_stay(self, jobs_root):
        job_id = a_run(owner="ada@example.com", in_age=8 * 24 * HOUR, out_age=8 * 24 * HOUR)
        jobs.sweep()
        assert not (jobs_root / job_id / "out").exists()
        assert (jobs_root / job_id / "run.json").is_file()
        assert (jobs_root / job_id / "owner").is_file()

    def test_a_fresh_run_is_untouched(self, jobs_root):
        job_id = a_run()
        assert jobs.sweep() == 0
        assert (jobs_root / job_id / "in").is_dir() and (jobs_root / job_id / "out").is_dir()

    def test_results_are_measured_from_the_finish_not_the_folder(self, jobs_root):
        job_id = a_run(out_age=HOUR)
        age(jobs_root / job_id / "out", 9 * 24 * HOUR)  # an old mtime, a recent finish
        jobs.sweep()
        assert (jobs_root / job_id / "out").is_dir()

    def test_a_staged_upload_with_no_record_goes_whole_after_24_hours(self, jobs_root):
        job_id, in_dir, _ = jobs.create("")
        age(in_dir, 25 * HOUR)
        age(jobs_root / job_id, 25 * HOUR)
        jobs.sweep()
        assert not (jobs_root / job_id).exists()

    def test_a_staged_upload_under_24_hours_stays(self, jobs_root):
        job_id, in_dir, _ = jobs.create("")
        age(in_dir, 23 * HOUR)
        jobs.sweep()
        assert (jobs_root / job_id).is_dir()


class TestUsedAndCheck:
    def test_used_counts_only_their_unexpired_files(self):
        ada, bob = make(), make("bob@example.com")
        a_run(owner="ada@example.com", size=100)
        a_run(owner="bob@example.com", size=7)
        a_run(owner="ada@example.com", size=1000, in_age=30 * HOUR)  # in/ expired, out/ still counts
        assert space.used_bytes(ada) == 100 + 100 + 1000
        assert space.used_bytes(bob) == 14

    def test_over_the_space_names_when_it_frees_up(self, monkeypatch):
        ada = make()
        a_run(owner="ada@example.com", in_age=HOUR, out_age=HOUR)
        monkeypatch.setattr(space, "used_bytes", lambda p: int(9.9 * GB))
        msg = space.check(ada, 200 * 1024 ** 2)
        soonest = timezone.localtime(datetime.fromtimestamp(time.time() + 23 * HOUR, tz=dt_tz.utc))
        assert msg.startswith("This would take you over your 10 GB. Space frees up at ")
        assert msg.endswith(".")
        assert soonest.strftime("%a ") in msg

    def test_the_clause_is_left_out_when_nothing_will_expire(self, monkeypatch):
        ada = make()
        monkeypatch.setattr(space, "used_bytes", lambda p: 10 * GB)
        assert space.check(ada, 1) == "This would take you over your 10 GB."

    def test_under_the_space_is_fine(self, monkeypatch):
        ada = make()
        monkeypatch.setattr(space, "used_bytes", lambda p: 5 * GB)
        assert space.check(ada, 1 * GB) is None

    def test_the_admin_skips_the_per_person_check(self, monkeypatch):
        boss = make("boss@example.com", admin=True, space_gb=1)
        monkeypatch.setattr(space, "used_bytes", lambda p: 50 * GB)
        assert space.check(boss, 5 * GB) is None

    def test_the_floor_applies_to_the_admin_too(self, monkeypatch):
        boss = make("boss@example.com", admin=True)
        monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(100 * GB, 90 * GB, 15 * GB + 100))
        assert space.check(boss, 0) is None
        assert space.check(boss, 200) == "The box is nearly full; new runs are paused."


class TestStage:
    def post(self, client, size=5, name="a.bin"):
        return client.post("/api/stage", {"files": SimpleUploadedFile(name, b"x" * size)})

    def test_a_file_over_2_gb_is_refused_before_anything_is_saved(self, jobs_root, monkeypatch):
        monkeypatch.setattr(InMemoryUploadedFile, "size", property(lambda s: 2 * GB + 1, lambda s, v: None))
        res = self.post(signed_in(make()), name="big.mov")
        assert res.status_code == 413
        assert res.json() == {"error": "big.mov is over the 2 GB limit."}
        assert nothing_saved(jobs_root)

    def test_over_the_persons_space_is_507_and_leaves_nothing(self, jobs_root, monkeypatch):
        ada = make()
        monkeypatch.setattr(space, "used_bytes", lambda p: int(9.9 * GB))
        monkeypatch.setattr(InMemoryUploadedFile, "size", property(lambda s: 200 * 1024 ** 2, lambda s, v: None))
        res = self.post(signed_in(ada))
        assert res.status_code == 507
        assert "over your 10 GB" in res.json()["error"]
        assert nothing_saved(jobs_root)

    def test_the_floor_refuses_the_admin_with_507(self, jobs_root, monkeypatch):
        monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(100 * GB, 90 * GB, GB))
        res = self.post(signed_in(make("boss@example.com", admin=True)))
        assert res.status_code == 507
        assert res.json() == {"error": "The box is nearly full; new runs are paused."}
        assert nothing_saved(jobs_root)

    def test_a_normal_upload_still_works(self):
        assert self.post(signed_in(make())).status_code == 200


class TestQuotaIsNotDoubled:
    def test_the_quota_sees_the_size_and_the_floor_sees_the_double(self, monkeypatch):
        ada = make(space_gb=5)
        monkeypatch.setattr(space, "used_bytes", lambda p: 4 * GB)
        mb600 = 600 * 1024 ** 2
        assert space.check(ada, mb600, floor_bytes=2 * mb600) is None
        monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(1000 * GB, 0, 15 * GB + mb600 + 1))
        assert space.check(ada, mb600) is None  # one copy fits above the floor
        assert space.check(ada, mb600, floor_bytes=2 * mb600) == space.FULL


class TestOneScanPerRequest:
    def test_a_stage_request_walks_the_jobs_once(self, monkeypatch):
        ada = make()
        calls = []
        real = space.used_bytes
        monkeypatch.setattr(space, "used_bytes", lambda p: calls.append(p) or real(p))
        res = signed_in(ada).post("/api/stage", {"files": SimpleUploadedFile("a.bin", b"x")})
        assert res.status_code == 200
        assert len(calls) == 1


class TestStart:
    def test_a_person_already_over_their_space_cannot_start_a_run(self, jobs_root, monkeypatch):
        monkeypatch.setattr(space, "used_bytes", lambda p: 11 * GB)
        res = signed_in(make()).post("/api/tools/heic-to-jpg/run", {"files": SimpleUploadedFile("a.heic", b"x")})
        assert res.status_code == 507
        assert "over your 10 GB" in res.json()["error"]
        assert nothing_saved(jobs_root)

    def test_the_floor_stops_runs_too(self, jobs_root, monkeypatch):
        monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(100 * GB, 99 * GB, GB))
        res = signed_in(make("boss@example.com", admin=True)).post(
            "/api/tools/heic-to-jpg/run", {"files": SimpleUploadedFile("a.heic", b"x")})
        assert res.status_code == 507
        assert nothing_saved(jobs_root)

    def test_a_direct_upload_over_2_gb_is_413(self, jobs_root, monkeypatch):
        monkeypatch.setattr(InMemoryUploadedFile, "size", property(lambda s: 2 * GB + 1, lambda s, v: None))
        res = signed_in(make()).post("/api/tools/heic-to-jpg/run", {"files": SimpleUploadedFile("a.heic", b"x")})
        assert res.status_code == 413
        assert nothing_saved(jobs_root)


class TestHistory:
    def test_detail_carries_both_expiry_times(self):
        run = history.detail(a_run(in_age=HOUR, out_age=HOUR))
        assert run["inputs_until"] is not None and run["results_until"] is not None
        assert run["results_until"] > run["inputs_until"]

    def test_no_rerun_link_once_the_upload_is_gone(self, jobs_root):
        ada = make()
        job_id = a_run(owner="ada@example.com", in_age=30 * HOUR, out_age=HOUR)
        jobs.sweep()
        body = signed_in(ada).get(f"/history/{job_id}").content.decode()
        assert "run-again" not in body
        assert "available until" in body  # the results are still there

    def test_rerun_is_offered_while_the_upload_exists(self, jobs_root):
        ada = make()
        job_id = a_run(owner="ada@example.com")
        body = signed_in(ada).get(f"/history/{job_id}").content.decode()
        assert "run-again" in body
        assert "available until" in body

    def test_the_history_list_says_until_when(self, jobs_root):
        ada = make()
        a_run(owner="ada@example.com")
        assert "available until" in signed_in(ada).get("/history").content.decode()


class TestWholeRequestGuard:
    """Judged on Content-Length, before the body is parsed or spooled."""

    @pytest.fixture
    def spy(self, monkeypatch):
        from django.core.handlers.wsgi import WSGIRequest
        parsed = []
        monkeypatch.setattr(WSGIRequest, "_load_post_and_files", lambda self: parsed.append(1))
        return parsed

    def post(self, client, length, path="/api/stage"):
        return client.post(path, data=b"x", content_type="multipart/form-data; boundary=b", CONTENT_LENGTH=str(length))

    def test_a_forged_length_over_the_cap_is_413_and_nothing_is_parsed(self, jobs_root, spy):
        res = self.post(signed_in(make()), 4 * GB + 1)
        assert res.status_code == 413
        assert res.json() == {"error": "That's more than 4 GB in one go. Send fewer or smaller files."}
        assert spy == [] and nothing_saved(jobs_root)

    def test_it_guards_runs_too(self, jobs_root, spy):
        assert self.post(signed_in(make()), 5 * GB, "/api/tools/heic-to-jpg/run").status_code == 413
        assert spy == []

    def test_a_length_that_does_not_fit_the_space_is_507(self, jobs_root, spy, monkeypatch):
        monkeypatch.setattr(space, "used_bytes", lambda p: 9 * GB)
        res = self.post(signed_in(make()), 1200 * 1024 ** 2)  # 1.17 GB on top of 9 of 10
        assert res.status_code == 507
        assert "over your 10 GB" in res.json()["error"]
        assert spy == [] and nothing_saved(jobs_root)

    def test_the_quota_is_judged_on_the_size_not_double(self, monkeypatch):
        from django.http import HttpResponse
        from django.test import RequestFactory
        from utileefy.web import uploadguard

        monkeypatch.setattr(space, "used_bytes", lambda p: 4 * GB)
        request = RequestFactory().post("/api/stage", data=b"x", content_type="multipart/form-data; boundary=b",
                                        CONTENT_LENGTH=str(600 * 1024 ** 2))
        request.user = make(space_gb=5).user  # 4.59 of 5 GB; doubled would not fit
        res = uploadguard.guard(lambda r: HttpResponse("through"))(request)
        assert res.status_code == 200

    def test_a_missing_length_is_411(self, jobs_root):
        client = signed_in(make())
        res = client.post("/api/stage", data=b"x", content_type="multipart/form-data; boundary=b", CONTENT_LENGTH="")
        assert res.status_code == 411
        assert res.json() == {"error": "Upload size unknown."}

    def test_other_paths_get_the_small_cap_not_the_upload_one(self, spy):
        res = self.post(signed_in(make()), 5 * GB, "/api/jobs/x")
        assert res.status_code == 413
        assert res.json() == {"error": "That request is too large."}
        assert spy == []


class TestSmallRequestCap:
    """Outside the upload paths a POST or PUT over 1 MB is refused on its header alone, signed in
    or not: CSRF would otherwise parse an anonymous body sent with a forged cookie."""

    @pytest.fixture
    def spy(self, monkeypatch):
        from django.core.handlers.wsgi import WSGIRequest
        parsed = []
        monkeypatch.setattr(WSGIRequest, "_load_post_and_files", lambda self: parsed.append(1))
        return parsed

    @pytest.mark.parametrize("path", ["/auth/login", "/auth/callback", "/auth/logout", "/admin/login/",
                                      "/api/tools/heic-to-jpg/estimate"])
    def test_an_anonymous_5_mb_post_with_a_forged_cookie_is_413_unparsed(self, path, spy):
        client = Client(enforce_csrf_checks=True)
        client.cookies["csrftoken"] = "x" * 32
        res = client.post(path, data=b"x" * (5 * 1024 ** 2), content_type="application/x-www-form-urlencoded")
        assert res.status_code == 413
        assert res.json() == {"error": "That request is too large."}
        assert spy == []

    def test_a_put_is_capped_too(self, spy):
        res = signed_in(make()).put("/api/jobs/x", data=b"x" * (2 * 1024 ** 2), content_type="application/octet-stream")
        assert res.status_code == 413 and spy == []

    def test_a_small_post_passes(self):
        res = signed_in(make()).post("/api/tools/heic-to-jpg/estimate", {"token": "nope"})
        assert res.status_code != 413

    def test_a_tool_run_with_several_small_files_still_works(self, jobs_root):
        files = [SimpleUploadedFile(f"{n}.heic", b"x" * 300 * 1024) for n in range(5)]  # 1.5 MB in all
        res = signed_in(make()).post("/api/tools/heic-to-jpg/run", {"files": files})
        assert res.status_code in (200, 202), res.content


class TestFloorByMode:
    """The 15 GB floor guards the shared VM; laptop mode promises no limits."""

    def test_google_mode_keeps_the_floor(self, monkeypatch):
        monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(100 * GB, 90 * GB, GB))
        assert space.check(make("boss@example.com", admin=True), 0) == space.FULL

    def test_laptop_mode_has_no_floor(self, settings, monkeypatch):
        settings.GOOGLE_CLIENT_ID = settings.GOOGLE_CLIENT_SECRET = settings.ADMIN_EMAIL = ""
        monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(100 * GB, 90 * GB, GB))
        assert space.check(None, 0) is None

    def test_a_laptop_with_little_room_still_uploads_and_runs(self, settings, monkeypatch, jobs_root):
        settings.GOOGLE_CLIENT_ID = settings.GOOGLE_CLIENT_SECRET = settings.ADMIN_EMAIL = ""
        monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(100 * GB, 90 * GB, GB))
        c = Client()
        assert c.post("/api/stage", {"files": SimpleUploadedFile("a.bin", b"x" * 5)}).status_code == 200
        res = c.post("/api/tools/heic-to-jpg/run", {"files": SimpleUploadedFile("a.heic", b"x")})
        assert res.status_code in (200, 202), res.content

    def test_laptop_mode_keeps_the_2_gb_per_file_limit(self, settings, monkeypatch, jobs_root):
        settings.GOOGLE_CLIENT_ID = settings.GOOGLE_CLIENT_SECRET = settings.ADMIN_EMAIL = ""
        monkeypatch.setattr(InMemoryUploadedFile, "size", property(lambda s: 2 * GB + 1, lambda s, v: None))
        res = Client().post("/api/stage", {"files": SimpleUploadedFile("big.mov", b"x")})
        assert res.status_code == 413


def test_the_shipped_defaults():
    from utileefy.web import settings as shipped
    assert shipped.DISK_FLOOR_BYTES == 15 * 1024 ** 3
    assert shipped.UPLOAD_MAX_BYTES == 2 * 1024 ** 3
    assert shipped.UPLOAD_REQUEST_MAX_BYTES == 4 * 1024 ** 3
    assert shipped.DATA_UPLOAD_MAX_MEMORY_SIZE == 10 * 1024 ** 2  # file parts don't count
    assert shipped.SMALL_REQUEST_MAX_BYTES == 1024 ** 2


def test_a_run_still_reading_its_upload_keeps_it(jobs_root, monkeypatch):
    from types import SimpleNamespace
    from utileefy.web import runs
    job_id = a_run(in_age=30 * HOUR)
    monkeypatch.setattr(runs, "get", lambda j: SimpleNamespace(state="running"))
    jobs.sweep()
    assert (jobs_root / job_id / "in").is_dir()
    monkeypatch.setattr(runs, "get", lambda j: None)
    jobs.sweep()
    assert not (jobs_root / job_id / "in").exists()
