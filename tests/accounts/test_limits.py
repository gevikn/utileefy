"""Per-tool run limits over a rolling 3 hours and 7 days."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_tz

import pytest
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from conftest import make_png
from utileefy.accounts import limits, usage
from utileefy.accounts.models import AuditEntry, Limit, Person, RunRecord
from utileefy.tools import BY_SLUG

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 11, 15, 12, 0, tzinfo=dt_tz.utc)
TRANSCRIBE = BY_SLUG["transcribe"]


def make(email="ada@example.com", admin=False) -> Person:
    user = User.objects.create(username=email, email=email, is_superuser=admin, is_staff=admin)
    return Person.objects.create(user=user, status="active", tools=["transcribe", "heic-to-jpg"])


def run(person, ago: timedelta, state="done", tool="transcribe", n=[0]):
    n[0] += 1
    return RunRecord.objects.create(job=f"job{n[0]}", person=person, email=person.email, tool=tool,
                                    started=NOW - ago, state=state)


def test_third_run_refused_with_next_allowed_time(settings):
    p = make()
    Limit.objects.create(person=p, tool="transcribe", per_3h=2)
    first = run(p, timedelta(minutes=50))
    run(p, timedelta(minutes=10))
    msg = limits.check(p, TRANSCRIBE, now=NOW)
    from django.utils import timezone
    due = timezone.localtime(first.started + timedelta(hours=3)).strftime("%H:%M")
    assert msg == f"You've used {TRANSCRIBE.title} 2 times in the last 3 hours. Your next run is allowed at {due}."


def test_run_exactly_three_hours_old_does_not_count():
    p = make()
    Limit.objects.create(person=p, tool="transcribe", per_3h=1)
    run(p, timedelta(hours=3))
    assert limits.check(p, TRANSCRIBE, now=NOW) is None


def test_week_limit_message_has_weekday():
    p = make()
    Limit.objects.create(person=p, tool="transcribe", per_week=1)
    first = run(p, timedelta(days=2))
    msg = limits.check(p, TRANSCRIBE, now=NOW)
    from django.utils import timezone
    due = timezone.localtime(first.started + timedelta(days=7)).strftime("%a %H:%M")
    assert msg == f"You've used {TRANSCRIBE.title} 1 time this week. Your next run is allowed at {due}."


def test_not_on_box_tool_and_admin_never_refused():
    p = make()
    Limit.objects.create(person=p, tool="translate-image", per_3h=0)
    run(p, timedelta(minutes=1), tool="translate-image")
    assert limits.check(p, BY_SLUG["translate-image"], now=NOW) is None
    a = make("boss@example.com", admin=True)
    Limit.objects.create(person=a, tool="transcribe", per_3h=0)
    assert limits.check(a, TRANSCRIBE, now=NOW) is None


def test_refused_runs_do_not_count():
    p = make()
    Limit.objects.create(person=p, tool="transcribe", per_3h=1)
    run(p, timedelta(minutes=5), state="refused")
    assert limits.check(p, TRANSCRIBE, now=NOW) is None
    usage.refused(p, "transcribe", "audio/transcribe", "limit")
    rec = RunRecord.objects.get(state="refused", job__startswith="refused-")
    assert rec.person == p
    assert AuditEntry.objects.filter(action="run refused", detail__contains="limit").exists()


def test_finished_run_records_usage(settings, tmp_path):
    p = make()
    job_dir = tmp_path / "jobx"
    job_dir.mkdir()
    (job_dir / "f").write_bytes(b"x" * 100)
    usage.started("jobx", p, "transcribe", "audio/transcribe", False)
    usage.finished("jobx", "done", 1.5, 0.7, 120.0, 100)
    r = RunRecord.objects.get(job="jobx")
    assert (r.state, r.duration_s, r.cpu_s, r.peak_mb, r.disk_bytes) == ("done", 1.5, 0.7, 120.0, 100)
    assert AuditEntry.objects.filter(action="run started").exists()


@pytest.fixture
def web(settings, tmp_path):
    settings.GOOGLE_CLIENT_ID = "id.apps.googleusercontent.com"
    settings.GOOGLE_CLIENT_SECRET = "secret"
    settings.ADMIN_EMAIL = "boss@example.com"
    settings.JOBS_ROOT = tmp_path / "jobs"


def test_view_refuses_with_429_and_no_job_folder(web, tmp_path):
    p = make()
    Limit.objects.create(person=p, tool="heic-to-jpg", per_3h=1)
    RunRecord.objects.create(job="old", person=p, email=p.email, tool="heic-to-jpg", state="done")
    c = Client()
    c.force_login(p.user)
    png = make_png(tmp_path / "a.png")
    res = c.post("/api/tools/heic-to-jpg/run", {"wait": "1", "files": SimpleUploadedFile("a.png", png.read_bytes())})
    assert res.status_code == 429
    assert "in the last 3 hours" in res.json()["error"]
    assert not (tmp_path / "jobs").exists() or not list((tmp_path / "jobs").iterdir())
    assert RunRecord.objects.filter(state="refused", person=p).count() == 1


@pytest.mark.django_db(transaction=True)  # the run thread has its own connection
def test_view_run_is_recorded_with_usage(web, tmp_path):
    p = make()
    c = Client()
    c.force_login(p.user)
    png = make_png(tmp_path / "a.png")
    res = c.post("/api/tools/heic-to-jpg/run", {"wait": "1", "files": SimpleUploadedFile("a.png", png.read_bytes())})
    assert res.status_code == 200
    r = RunRecord.objects.get(person=p, tool="heic-to-jpg")
    assert r.state == "done" and r.duration_s is not None and r.disk_bytes > 0


def test_cap_zero_means_unavailable_with_no_runs():
    p = make()
    for field in ("per_3h", "per_week"):
        Limit.objects.all().delete()
        Limit.objects.create(person=p, tool="transcribe", **{field: 0})
        assert limits.check(p, TRANSCRIBE, now=NOW) == f"{TRANSCRIBE.title} isn't available to you right now."


def test_both_windows_exceeded_reports_the_later_free_time():
    p = make()
    Limit.objects.create(person=p, tool="transcribe", per_3h=1, per_week=1)
    run(p, timedelta(hours=1))  # frees the 3h slot in 2h, the week slot in ~7d
    msg = limits.check(p, TRANSCRIBE, now=NOW)
    assert "this week" in msg and "in the last 3 hours" not in msg


def test_admit_is_atomic_at_cap_minus_one():
    """The second admit sees the first one's record, so only one gets in."""
    p = make()
    Limit.objects.create(person=p, tool="transcribe", per_3h=1)
    results = []

    def go():
        results.append(limits.admit(p, TRANSCRIBE, "transcribe", "audio/transcribe")[0])

    go()
    go()
    assert sorted(r is None for r in results) == [False, True]
    assert RunRecord.objects.filter(state="running").count() == 1
    assert RunRecord.objects.filter(state="refused").count() == 1


def test_finished_retries_then_logs(monkeypatch, caplog):
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise RuntimeError("db locked")

    monkeypatch.setattr(usage.RunRecord.objects, "filter", boom)
    monkeypatch.setattr(usage.time, "sleep", lambda s: None)
    with caplog.at_level("WARNING"):
        usage.finished("j", "done", 1, 1, 1, 1)
    assert len(calls) == 2 and "run record" in caplog.text




@pytest.mark.parametrize("target", ["utileefy.web.jobs.create", "utileefy.web.views._gather_inputs",
                                    "utileefy.web.runs.start"])
def test_failure_before_the_run_starts_leaves_no_record(web, tmp_path, monkeypatch, target):
    p = make()
    Limit.objects.create(person=p, tool="heic-to-jpg", per_3h=1)

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(target, boom)
    c = Client(raise_request_exception=False)
    c.force_login(p.user)
    png = make_png(tmp_path / "a.png")
    res = c.post("/api/tools/heic-to-jpg/run", {"wait": "1", "files": SimpleUploadedFile("a.png", png.read_bytes())})
    assert res.status_code == 500
    assert RunRecord.objects.count() == 0


def test_fail_orphans_marks_running_records_failed():
    p = make()
    run(p, timedelta(minutes=1), state="running")
    run(p, timedelta(minutes=2), state="done")
    assert usage.fail_orphans() == 1
    assert sorted(RunRecord.objects.values_list("state", flat=True)) == ["done", "failed"]


def test_transcribe_openai_is_limited_on_the_box():
    p = make()
    tool = BY_SLUG["transcribe-openai"]
    Limit.objects.create(person=p, tool="transcribe-openai", per_3h=0)
    assert limits.check(p, tool, now=NOW)
