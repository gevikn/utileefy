from __future__ import annotations

import io
import os
from zipfile import ZipFile

import pytest

pytest.importorskip("django")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "utileefy.web.settings")

import django  # noqa: E402
from django.conf import settings  # noqa: E402

django.setup()

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.test import Client  # noqa: E402

from conftest import make_pdf, make_png  # noqa: E402
from utileefy.web import jobs  # noqa: E402

# Every page and API request reads the database: laptop mode signs it in as the local admin.
pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def jobs_root(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "JOBS_ROOT", tmp_path / "jobs")
    return tmp_path / "jobs"


@pytest.fixture
def client():
    return Client()


def upload(path, name=None):
    return SimpleUploadedFile(name or path.name, path.read_bytes())


def test_home_lists_every_tool_and_sets_csrf_cookie(client):
    from utileefy.tools import TOOLS

    res = client.get("/")
    assert res.status_code == 200
    assert "csrftoken" in res.cookies
    html = res.content.decode()
    assert "Small tools for the files" in html
    for tool in TOOLS:
        assert f'href="{tool.url}"' in html, tool.slug
    assert 'id="page-data"' in html  # the catalogue for search and drop matching


def test_every_tool_page_renders(client):
    from utileefy.tools import TOOLS

    for tool in TOOLS:
        res = client.get(tool.url)
        assert res.status_code == 200, tool.slug
        html = res.content.decode()
        assert f"<title>{tool.title.replace('&', '&amp;')} · utileefy</title>" in html
        assert "Other " in html  # sibling tools
    assert client.get("/tools/no-such-tool").status_code == 404


def test_static_served(client):
    for name in ("common.js", "home.js", "tool.js", "shelf.css"):
        assert client.get(f"/static/utileefy/{name}").status_code == 200, name


def test_tool_run_applies_its_presets_not_the_clients(client, tmp_path):
    src = make_png(tmp_path / "logo.png")
    [staged] = client.post("/api/stage", {"files": [upload(src)]}).json()["files"]
    # heic-to-jpg fixes to=jpeg; a client asking for png must still get a JPEG
    body = client.post("/api/tools/heic-to-jpg/run", {"wait": "1", "order": [staged["token"]], "to": "png"}).json()
    [outcome] = body["outcomes"]
    assert outcome["ok"], outcome
    assert [f["name"] for f in outcome["files"]] == ["logo.jpeg"]
    assert client.post("/api/tools/nope/run", {}).status_code == 404


def test_tool_run_validates_visible_params(client, tmp_path):
    src = make_pdf(tmp_path / "doc.pdf", 2)
    [staged] = client.post("/api/stage", {"files": [upload(src)]}).json()["files"]
    bad = client.post("/api/tools/pdf-to-images/run", {"wait": "1", "order": [staged["token"]], "format": "exe"})
    assert bad.status_code == 400
    ok = client.post("/api/tools/pdf-to-images/run",
                     {"wait": "1", "order": [staged["token"]], "format": "jpeg", "dpi": "50", "pages": "2"}).json()
    assert [f["name"] for f in ok["outcomes"][0]["files"]] == ["doc_page_0002.jpeg"]


def test_ops_listing(client):
    data = client.get("/api/ops").json()
    assert [k["kind"] for k in data["kinds"]] == ["image", "pdf", "markdown", "media", "transcript"]
    names = {f'{o["kind"]}/{o["name"]}' for o in data["ops"]}
    assert {"image/convert", "pdf/merge", "markdown/to-pdf"} <= names
    assert "pdf/info" not in names  # the UI shows info on every dropped file instead


def test_stage_returns_kind_and_info_then_runs_by_token(client, tmp_path):
    pdf = make_pdf(tmp_path / "doc.pdf", 2)
    disguised = tmp_path / "actually-a-pdf.png"
    disguised.write_bytes(pdf.read_bytes())
    staged = client.post("/api/stage", {"files": [upload(pdf), upload(disguised)]}).json()["files"]
    assert [f["kind"] for f in staged] == ["pdf", "pdf"]
    assert staged[0]["summary"] == "2 pages · 4.17 × 5.56 in"
    assert staged[0]["details"]["Pages"] == 2

    body = client.post("/api/run/pdf/merge", {"wait": "1", "order": [f["token"] for f in staged]}).json()
    [outcome] = body["outcomes"]
    assert outcome["ok"], outcome
    [f] = outcome["files"]
    assert f["kind"] == "pdf" and f["summary"].startswith("4 pages")


def test_staged_token_cannot_escape(client, tmp_path):
    staged = client.post("/api/stage", {"files": [upload(make_png(tmp_path / "a.png"))]}).json()["files"]
    job = staged[0]["token"].split(":")[1].split("/")[0]
    res = client.post("/api/run/image/convert", {"wait": "1", "order": [f"staged:{job}/../out/x"], "to": "png"})
    assert res.status_code == 404


def test_run_convert_and_download(client, tmp_path):
    src = make_png(tmp_path / "logo.png")
    res = client.post("/api/run/image/convert", {"wait": "1", "files": [upload(src)], "to": "jpeg", "size": "40"})
    assert res.status_code == 200, res.content
    body = res.json()
    [outcome] = body["outcomes"]
    assert outcome["ok"], outcome
    [f] = outcome["files"]
    assert f["name"] == "logo.jpeg" and f["preview"] and f["kind"] == "image"

    download = client.get(f["url"])
    assert download.status_code == 200
    assert "attachment" in download["Content-Disposition"]
    assert "sandbox" in download["Content-Security-Policy"]
    inline = client.get(f["url"] + "?inline=1")
    assert "attachment" not in inline.get("Content-Disposition", "")


def test_run_keeps_order_and_reuses_previous_results(client, tmp_path):
    pdf = make_pdf(tmp_path / "doc.pdf", 4)
    split = client.post("/api/run/pdf/split", {"wait": "1", "files": [upload(pdf)], "every": "2"}).json()
    parts = split["outcomes"][0]["files"]
    assert [p["name"] for p in parts] == ["doc_p1-2.pdf", "doc_p3-4.pdf"]

    # merge the parts back, second one first, mixing a reuse with a fresh upload
    extra = make_pdf(tmp_path / "extra.pdf", 1)
    order = [f"reuse:{split['job']}/{parts[1]['path']}", "upload", f"reuse:{split['job']}/{parts[0]['path']}"]
    merged = client.post("/api/run/pdf/merge", {"wait": "1", "files": [upload(extra)], "order": order, "name": "all"}).json()
    [outcome] = merged["outcomes"]
    assert outcome["ok"], outcome
    from conftest import pdf_pages

    job_file = jobs.resolve_output(merged["job"], outcome["files"][0]["path"])
    firsts = [p["text"].splitlines()[0] for p in pdf_pages(job_file)]
    assert firsts == ["Page 3", "Page 4", "Page 1", "Page 1", "Page 2"]

    archive = client.get(merged["zip"])
    assert ZipFile(io.BytesIO(b"".join(archive.streaming_content))).namelist() == ["all.pdf"]


def test_the_zip_is_built_per_download_and_never_kept(client, tmp_path, jobs_root):
    """Nothing of it persists: a kept results.zip would escape the sweep, the space count and
    deleting the person."""
    body = client.post("/api/run/pdf/split", {"wait": "1", "files": [upload(make_pdf(tmp_path / "doc.pdf", 2))], "every": "1"}).json()
    res = client.get(body["zip"])
    data = b"".join(res.streaming_content)
    res.close()
    assert ZipFile(io.BytesIO(data)).namelist()
    left = sorted(p.relative_to(jobs_root).as_posix() for p in jobs_root.rglob("*") if p.suffix == ".zip")
    assert left == []


def test_wrong_kind_is_skipped(client, tmp_path):
    src = make_png(tmp_path / "logo.png")
    body = client.post("/api/run/pdf/info", {"wait": "1", "files": [upload(src)]}).json()
    assert body["outcomes"] == []
    assert body["skipped"][0]["reason"].startswith("image file")


def test_bad_params_and_unknown_op(client, tmp_path):
    src = make_png(tmp_path / "logo.png")
    assert client.post("/api/run/image/convert", {"wait": "1", "files": [upload(src)], "to": "exe"}).status_code == 400
    assert client.post("/api/run/image/nope", {"wait": "1", }).status_code == 404
    assert client.post("/api/run/image/convert", {"wait": "1", "to": "png"}).status_code == 400


def test_upload_names_are_sanitised(client, tmp_path):
    src = make_png(tmp_path / "logo.png")
    body = client.post("/api/run/image/convert",
                       {"wait": "1", "files": [upload(src, "../../evil.png")], "to": "gif"}).json()
    assert body["outcomes"][0]["input"] == "evil.png"


def test_file_route_refuses_traversal(client, tmp_path):
    job_id, in_dir, out_dir = jobs.create("")
    (in_dir / "secret.txt").write_text("x")
    assert client.get(f"/api/jobs/{job_id}/files/../in/secret.txt").status_code == 404
    assert client.get(f"/api/jobs/{job_id}/files/..%2Fin%2Fsecret.txt").status_code == 404
    assert client.get("/api/jobs/not-a-job/zip").status_code == 404
    reuse = client.post("/api/run/image/convert", {"wait": "1", "order": [f"reuse:{job_id}/../in/secret.txt"], "to": "png"})
    assert reuse.status_code == 404


def test_csrf_enforced():
    strict = Client(enforce_csrf_checks=True)
    assert strict.post("/api/run/pdf/info", {}).status_code == 403


def test_sweep_removes_old_jobs(jobs_root):
    job_id, _, _ = jobs.create("")
    old = jobs_root / job_id
    os.utime(old, (0, 0))
    os.utime(old / "in", (0, 0))
    fresh, _, _ = jobs.create("")
    assert jobs.sweep() == 1
    assert not old.exists() and (jobs_root / fresh).exists()


def test_background_run_reports_progress_then_result(client, tmp_path):
    import time

    pdf = make_pdf(tmp_path / "doc.pdf", 3)
    started = client.post("/api/run/pdf/split", {"files": [upload(pdf)], "every": "1"})
    assert started.status_code == 202
    status_url = started.json()["status"]
    for _ in range(100):
        run = client.get(status_url).json()
        if run["state"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert run["state"] == "done", run
    assert any("split doc.pdf" in line["text"] for line in run["log"])
    assert len(run["result"]["outcomes"][0]["files"]) == 3
    assert client.get(status_url + "?since=999").json()["log"] == []
    assert client.get("/api/runs/" + "0" * 32).status_code == 404


def test_transcripts_are_recognised_and_reshaped(client):
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures" / "meeting.json"
    [staged] = client.post("/api/stage", {"files": [upload(fixture)]}).json()["files"]
    assert staged["kind"] == "transcript"
    assert staged["summary"] == "0:53 · 2 speakers · 10 segments"
    body = client.post("/api/run/transcript/reshape", {
        "wait": "1", "order": [staged["token"]], "format": "turns", "speaker_names": "1=Priya,2=Marco",
    }).json()
    [outcome] = body["outcomes"]
    assert outcome["ok"], outcome
    assert outcome["data"]["speakers"] == "Priya 47%; Marco 53%"
    assert [f["name"] for f in outcome["files"]] == ["meeting-named-turns.json", "meeting-named-turns.txt"]
    assert outcome["files"][0]["kind"] == "transcript"


def test_plain_json_is_not_a_transcript(client, tmp_path):
    other = tmp_path / "data.json"
    other.write_text('{"segments": [], "metadata": {"tool": "something-else"}}')
    [staged] = client.post("/api/stage", {"files": [upload(other)]}).json()["files"]
    assert staged["kind"] is None


def _stage(client, *files):
    return [f["token"] for f in client.post("/api/stage", {"files": list(files)}).json()["files"]]


def test_walkthrough_run_accepts_video_plus_transcript(client, video, monkeypatch, jobs_root):
    import json
    from fakes import FakeVision
    from utileefy.media import vision as vmod
    from test_walkthrough import TRANSCRIPT, moment

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(vmod, "OpenAIVision", lambda key, model: FakeVision(moments=[moment(0)]))
    tokens = _stage(client, upload(video), SimpleUploadedFile("meeting.json", json.dumps(TRANSCRIPT).encode()))
    body = client.post("/api/tools/walkthrough/run", {"wait": "1", "order": tokens}).json()
    assert body["skipped"] == []
    assert body["outcomes"][0]["ok"], body["outcomes"][0]["error"]


def test_other_tools_still_skip_wrong_kinds(client, video, tmp_path):
    notes = tmp_path / "n.md"
    notes.write_text("# hi", encoding="utf-8")
    tokens = _stage(client, upload(video), upload(notes))
    body = client.post("/api/tools/frames/run", {"wait": "1", "order": tokens, "ranges": "0:00-0:02 n=1"}).json()
    assert [s["input"] for s in body["skipped"]] == ["n.md"]


def _estimate(client, slug, token, **params):
    return client.post(f"/api/tools/{slug}/estimate", {"token": token, **params})


def test_estimate_endpoint_for_walkthrough(client, video):
    [token] = _stage(client, upload(video))
    r = _estimate(client, "walkthrough", token, cap="150")
    assert r.status_code == 200 and r.json()["estimate"].startswith(("about $", "under $"))


def test_estimate_grows_with_the_cap(client, video):
    import re
    [token] = _stage(client, upload(video))

    def high(cap):
        return float(re.findall(r"\$(\d+\.\d+)", _estimate(client, "walkthrough", token, cap=cap).json()["estimate"])[-1])

    assert high("300") > high("10")


def test_openai_transcription_adds_to_the_walkthrough_estimate(client, video):
    import re
    [token] = _stage(client, upload(video))

    def high(engine):
        return float(re.findall(r"\$(\d+\.\d+)", _estimate(client, "walkthrough", token, cap="1", engine=engine).json()["estimate"])[-1])

    assert high("openai") >= high("local")


def test_frames_without_ai_costs_nothing(client, video):
    [token] = _stage(client, upload(video))
    assert "No AI cost" in _estimate(client, "frames", token, ranges="0:00-0:10 n=3", ai="off").json()["estimate"]


def test_frames_with_ai_is_priced(client, video):
    [token] = _stage(client, upload(video))
    line = _estimate(client, "frames", token, ranges="0:00-0:10 n=3", ai="describe").json()["estimate"]
    assert line.startswith(("about $", "under $"))


def test_estimate_with_unfinished_params_is_empty_not_an_error(client, video):
    [token] = _stage(client, upload(video))
    for params in ({"ranges": "0:00-", "ai": "describe"}, {"ranges": "", "ai": "describe"},
                   {"ranges": "0:00-0:10 n=9999", "ai": "describe", "cap": "5"},
                   {"ranges": "5:00-6:00 n=2", "ai": "describe"}):
        r = _estimate(client, "frames", token, **params)
        assert r.status_code == 200 and r.json() == {"estimate": ""}, params
    assert _estimate(client, "walkthrough", token, cap="lots").json() == {"estimate": ""}


def test_estimate_for_audio_only_is_empty(client, audio_only):
    [token] = _stage(client, upload(audio_only))
    assert _estimate(client, "walkthrough", token).json() == {"estimate": ""}


def test_tools_without_estimates_404(client, video):
    [token] = _stage(client, upload(video))
    assert _estimate(client, "transcribe", token).status_code == 404


def test_estimate_refuses_other_tokens(client, video):
    assert _estimate(client, "walkthrough", "reuse:x/y").status_code == 400
    assert _estimate(client, "walkthrough", "staged:nope/x.mp4").status_code == 404


def test_estimate_endpoint_for_transcribe_openai(client, video):
    [token] = _stage(client, upload(video))
    r = _estimate(client, "transcribe-openai", token)
    assert r.status_code == 200 and r.json()["estimate"].startswith(("about $", "under $"))


def test_estimate_endpoint_for_translate_image_counts_the_images(client, tmp_path):
    from conftest import make_png

    tokens = _stage(client, upload(make_png(tmp_path / "a.png")), upload(make_png(tmp_path / "b.png")))
    r = client.post("/api/tools/translate-image/estimate",
                    {"token": tokens, "model": "gpt-image-1.5", "quality": "medium", "prompt": "x"})
    assert r.status_code == 200 and r.json()["estimate"].startswith(("about $", "under $"))


# ---- ownership: people only see and touch their own jobs ----

class TestOwnership:
    """Person A runs a tool; person B can neither see nor reach any of it.

    Every miss is a 404, never a 403, so a job id is not confirmed to exist."""

    @pytest.fixture(autouse=True)
    def google(self, settings):
        settings.GOOGLE_CLIENT_ID = "id.apps.googleusercontent.com"
        settings.GOOGLE_CLIENT_SECRET = "secret"
        settings.ADMIN_EMAIL = "boss@example.com"

    @staticmethod
    def make(email, tools=("heic-to-jpg",), admin=False):
        from django.contrib.auth.models import User

        from utileefy.accounts.models import Person

        user = User.objects.create(username=email or "blank", email=email, is_superuser=admin, is_staff=admin)
        return Person.objects.create(user=user, status="active", tools=list(tools))

    @staticmethod
    def signed_in(person):
        c = Client()
        c.force_login(person.user)
        return c

    @pytest.fixture
    def a(self):
        return self.make("Ada@Example.com")

    @pytest.fixture
    def b(self):
        return self.make("bob@example.com")

    @pytest.fixture
    def boss(self):
        return self.make("boss@example.com", (), admin=True)

    @pytest.fixture
    def a_run(self, a, tmp_path):
        """A's staged upload and the finished run made from it."""
        ca = self.signed_in(a)
        [staged] = ca.post("/api/stage", {"files": [upload(make_png(tmp_path / "logo.png"))]}).json()["files"]
        body = ca.post("/api/tools/heic-to-jpg/run", {"wait": "1", "order": [staged["token"]]}).json()
        [outcome] = body["outcomes"]
        assert outcome["ok"], outcome
        return {"token": staged["token"], "job": body["job"], "file": outcome["files"][0]["path"]}

    def test_the_owner_is_written_into_the_job_lowercased(self, a, a_run, jobs_root):
        assert (jobs_root / a_run["job"] / "owner").read_text(encoding="utf-8") == "ada@example.com"
        assert jobs.owner_of(a_run["job"]) == "ada@example.com"
        staged_job = a_run["token"].split(":")[1].split("/")[0]
        assert jobs.owner_of(staged_job) == "ada@example.com"

    def test_owns(self, a, b, boss, a_run):
        from utileefy.accounts import access

        assert access.owns(a, a_run["job"])
        assert not access.owns(b, a_run["job"])
        assert access.owns(boss, a_run["job"])
        assert not access.owns(None, a_run["job"])

    def test_the_owner_reaches_everything(self, a, a_run):
        ca, job = self.signed_in(a), a_run["job"]
        assert ca.get(f"/history/{job}").status_code == 200
        assert ca.get(f"/api/runs/{job}").status_code == 200
        assert ca.get(f"/api/jobs/{job}/files/{a_run['file']}").status_code == 200
        assert ca.get(f"/api/jobs/{job}/files/logo.png", {"area": "in"}).status_code == 200
        assert ca.get(f"/api/jobs/{job}/zip").status_code == 200

    def test_someone_else_gets_404_everywhere(self, b, a_run, jobs_root):
        cb, job = self.signed_in(b), a_run["job"]
        assert cb.get(f"/history/{job}").status_code == 404
        assert cb.get(f"/api/runs/{job}").status_code == 404
        assert cb.get(f"/api/jobs/{job}/files/{a_run['file']}").status_code == 404
        assert cb.get(f"/api/jobs/{job}/files/logo.png", {"area": "in"}).status_code == 404
        assert cb.get(f"/api/jobs/{job}/zip").status_code == 404
        assert not (jobs_root / job / "results.zip").exists()
        assert cb.delete(f"/api/jobs/{job}").status_code == 404
        assert (jobs_root / job / "run.json").is_file()

    def test_someone_elses_tokens_404_and_nothing_runs(self, b, a_run, jobs_root):
        cb = self.signed_in(b)
        before = set(jobs_root.iterdir())
        reuse = f"reuse:{a_run['job']}/{a_run['file']}"
        for order in ([reuse], [a_run["token"]]):
            res = cb.post("/api/tools/heic-to-jpg/run", {"wait": "1", "order": order})
            assert res.status_code == 404
        assert set(jobs_root.iterdir()) == before  # no job made, nothing ran

    def test_one_foreign_token_among_own_files_still_refuses_the_run(self, b, a_run, jobs_root, tmp_path):
        cb = self.signed_in(b)
        [own] = cb.post("/api/stage", {"files": [upload(make_png(tmp_path / "mine.png"))]}).json()["files"]
        before = set(jobs_root.iterdir())
        res = cb.post("/api/tools/heic-to-jpg/run", {"wait": "1", "order": [own["token"], a_run["token"]]})
        assert res.status_code == 404
        assert set(jobs_root.iterdir()) == before

    def test_someone_elses_token_in_an_estimate_is_404(self, a, b, tmp_path):
        a.tools = b.tools = ["translate-image"]
        a.save()
        b.save()
        [staged] = self.signed_in(a).post(
            "/api/stage", {"files": [upload(make_png(tmp_path / "x.png"))]}).json()["files"]
        params = {"token": staged["token"], "model": "gpt-image-1.5", "quality": "medium", "prompt": "x"}
        assert self.signed_in(a).post("/api/tools/translate-image/estimate", params).status_code == 200
        assert self.signed_in(b).post("/api/tools/translate-image/estimate", params).status_code == 404

    def test_history_lists_only_your_own(self, a, b, a_run):
        assert a_run["job"] in self.signed_in(a).get("/history").content.decode()
        assert a_run["job"] not in self.signed_in(b).get("/history").content.decode()

    def test_admin_sees_everyones_with_the_owners_email(self, boss, a_run):
        cboss = self.signed_in(boss)
        body = cboss.get("/history").content.decode()
        assert a_run["job"] in body and "ada@example.com" in body
        assert cboss.get(f"/history/{a_run['job']}").status_code == 200
        assert cboss.get(f"/api/jobs/{a_run['job']}/zip").status_code == 200

    def test_admin_can_delete_anyones(self, boss, a_run, jobs_root):
        assert self.signed_in(boss).delete(f"/api/jobs/{a_run['job']}").status_code == 200
        assert not (jobs_root / a_run["job"]).exists()

    def test_an_old_job_without_an_owner_is_admin_only(self, a, boss, jobs_root):
        from utileefy.web import history

        job_id, _, out_dir = jobs.create("someone@example.com")
        (jobs_root / job_id / "owner").unlink()
        (out_dir / "r.png").write_bytes(b"x")
        history.started(job_id, op="image/convert", user=None, inputs=[])
        history.finished(job_id, state="done")
        assert jobs.owner_of(job_id) == ""
        assert self.signed_in(a).get(f"/history/{job_id}").status_code == 404
        assert job_id not in self.signed_in(a).get("/history").content.decode()
        assert self.signed_in(boss).get(f"/history/{job_id}").status_code == 200
        assert job_id in self.signed_in(boss).get("/history").content.decode()

    def test_a_member_with_no_email_owns_nothing(self, jobs_root):
        from utileefy.accounts import access
        from utileefy.web import history

        blank = self.make("")
        job_id, _, _ = jobs.create("")
        history.started(job_id, op="x", user=None, inputs=[])
        assert not access.owns(blank, job_id)
        assert job_id not in self.signed_in(blank).get("/history").content.decode()

    def test_run_again_is_hidden_once_the_tool_is_taken_away(self, a, a_run):
        ca = self.signed_in(a)
        assert "run-again" in ca.get(f"/history/{a_run['job']}").content.decode()
        a.tools = []
        a.save()
        body = ca.get(f"/history/{a_run['job']}").content.decode()
        assert 'class="btn-primary run-again"' not in body and 'href="/tools/heic-to-jpg"' not in body

    def test_open_tool_is_hidden_once_the_tool_is_taken_away(self, a, a_run, jobs_root):
        import shutil

        for area in ("in", "out"):
            shutil.rmtree(jobs_root / a_run["job"] / area)
        ca = self.signed_in(a)
        assert 'href="/tools/heic-to-jpg"' in ca.get(f"/history/{a_run['job']}").content.decode()
        a.tools = []
        a.save()
        assert 'href="/tools/heic-to-jpg"' not in ca.get(f"/history/{a_run['job']}").content.decode()


def test_laptop_admin_owns_and_sees_everything(client):
    from utileefy.web import history

    job_id, _, out_dir = jobs.create("someone@example.com")
    (out_dir / "r.png").write_bytes(b"x")
    history.started(job_id, op="image/convert", user=None, inputs=[])
    history.finished(job_id, state="done")
    assert client.get(f"/history/{job_id}").status_code == 200
    assert job_id in client.get("/history").content.decode()
    assert client.get(f"/api/jobs/{job_id}/files/r.png").status_code == 200


def test_sweep_keeps_the_owner_of_a_run(jobs_root):
    from utileefy.web import history

    job_id, _, _ = jobs.create("ada@example.com")
    history.started(job_id, op="x", user=None, inputs=[])
    for area in ("in", "out"):
        os.utime(jobs_root / job_id / area, (0, 0))
    history.finished(job_id, state="done")
    record = history.read(job_id)
    record["finished"] = 0
    history._write(job_id, record)
    assert jobs.sweep() == 1
    assert jobs.owner_of(job_id) == "ada@example.com"
    staged, _, _ = jobs.create("ada@example.com")
    os.utime(jobs_root / staged, (0, 0))
    os.utime(jobs_root / staged / "in", (0, 0))
    jobs.sweep()
    assert not (jobs_root / staged).exists()  # never ran: goes whole, owner and all


# ---- keys: each person's OpenAI key, locked by their browser ----

NO_KEY = {"error": "Add your OpenAI key on Settings (or enter it again on this browser).", "settings": "/settings"}
ADA_KEY = "sk-test-adaadaadaadaadaadaab12"
SERVER_KEY = "sk-test-server-server-server"


class TestKeys:
    @pytest.fixture(autouse=True)
    def google(self, settings, monkeypatch):
        settings.GOOGLE_CLIENT_ID = "id.apps.googleusercontent.com"
        settings.GOOGLE_CLIENT_SECRET = "secret"
        settings.ADMIN_EMAIL = "boss@example.com"
        monkeypatch.setenv("OPENAI_API_KEY", SERVER_KEY)

    make = staticmethod(TestOwnership.make)
    signed_in = staticmethod(TestOwnership.signed_in)

    @pytest.fixture
    def ada(self):
        return self.make("ada@example.com", ("walkthrough", "frames", "translate-image", "transcribe-openai",
                                             "heic-to-jpg"))

    @pytest.fixture
    def boss(self):
        return self.make("boss@example.com", (), admin=True)

    @staticmethod
    def with_key(client, value=ADA_KEY):
        res = client.post("/settings", {"action": "save", "key": value})
        assert res.status_code == 302, res.content
        return res

    @staticmethod
    def seen_vision_keys(monkeypatch):
        from fakes import FakeVision
        from test_walkthrough import moment
        from utileefy.media import vision as vmod

        seen = []

        def fake(key, model):
            seen.append(key)
            return FakeVision(moments=[moment(0)])

        monkeypatch.setattr(vmod, "OpenAIVision", fake)
        return seen

    @staticmethod
    def walkthrough(client, video):
        import json
        from test_walkthrough import TRANSCRIPT

        tokens = _stage(client, upload(video), SimpleUploadedFile("meeting.json", json.dumps(TRANSCRIPT).encode()))
        return client.post("/api/tools/walkthrough/run", {"wait": "1", "order": tokens})

    # -- the settings page --

    def test_settings_page_says_not_set_then_set_with_the_last_four(self, ada):
        c = self.signed_in(ada)
        page = c.get("/settings")
        assert page.status_code == 200
        assert "OpenAI key: not set" in page.content.decode()
        res = self.with_key(c)
        morsel = res.cookies["utileefy_keyring"]
        assert morsel["httponly"] and morsel["samesite"] == "Lax" and morsel["path"] == "/"
        assert res.cookies["utileefy_keyring"].value not in res.content.decode()
        body = c.get("/settings").content.decode()
        assert "OpenAI key: set, ends in ab12" in body
        assert ADA_KEY not in body and c.cookies["utileefy_keyring"].value not in body

    def test_settings_page_copy(self, ada):
        body = " ".join(self.signed_in(ada).get("/settings").content.decode().split())
        assert "only on this browser" in body
        assert "new browser" in body and "clear" in body and "enter it again" in body
        assert "its own OpenAI project" in body and "monthly spending cap" in body
        assert "controls the server" in body and "changing the code" in body
        assert 'type="password"' in body and "csrfmiddlewaretoken" in body

    def test_settings_is_linked_from_the_header(self, ada):
        assert 'href="/settings"' in self.signed_in(ada).get("/").content.decode()

    def test_settings_needs_csrf(self, ada):
        from utileefy.accounts.models import Key

        strict = Client(enforce_csrf_checks=True)
        strict.force_login(ada.user)
        assert strict.post("/settings", {"action": "save", "key": ADA_KEY}).status_code == 403
        assert not Key.objects.exists()

    def test_remove(self, ada):
        c = self.signed_in(ada)
        self.with_key(c)
        assert c.post("/settings", {"action": "remove"}).status_code == 302
        assert "OpenAI key: not set" in c.get("/settings").content.decode()

    def test_a_bad_key_is_refused_without_echoing_it(self, ada):
        c = self.signed_in(ada)
        res = c.post("/settings", {"action": "save", "key": "sk-test has spaces"})
        assert res.status_code == 400
        assert "sk-test has spaces" not in res.content.decode()

    def test_the_session_never_holds_the_secret(self, ada):
        c = self.signed_in(ada)
        self.with_key(c)
        cookie = c.cookies["utileefy_keyring"].value
        session = c.session
        assert all(cookie not in str(v) and ADA_KEY not in str(v) for v in session.values())

    # -- runs --

    @pytest.mark.django_db(transaction=True)
    def test_a_member_with_no_key_is_refused_before_anything_runs(self, ada, video, monkeypatch, jobs_root):
        from utileefy.accounts.models import RunRecord

        seen = self.seen_vision_keys(monkeypatch)
        c = self.signed_in(ada)
        res = self.walkthrough(c, video)
        assert res.status_code == 400 and res.json() == NO_KEY
        assert seen == []
        assert not RunRecord.objects.exists()
        assert not [p for p in jobs_root.iterdir() if (p / "run.json").exists()]

    @pytest.mark.django_db(transaction=True)
    def test_a_member_with_someone_elses_cookie_is_refused(self, ada, video, monkeypatch):
        bob = self.make("bob@example.com", ("walkthrough",))
        cb = self.signed_in(bob)
        self.with_key(cb, "sk-test-bobbobbobbobbobbobbob99")
        seen = self.seen_vision_keys(monkeypatch)
        c = self.signed_in(ada)
        c.cookies["utileefy_keyring"] = cb.cookies["utileefy_keyring"].value
        assert self.walkthrough(c, video).json() == NO_KEY
        assert seen == []

    @pytest.mark.django_db(transaction=True)
    def test_a_members_run_uses_their_key_and_says_so(self, ada, video, monkeypatch):
        from utileefy.accounts.models import RunRecord

        seen = self.seen_vision_keys(monkeypatch)
        c = self.signed_in(ada)
        self.with_key(c)
        res = self.walkthrough(c, video)
        assert res.status_code == 200, res.content
        assert seen == [ADA_KEY]
        record = RunRecord.objects.get(person=ada, tool="walkthrough")
        assert record.own_key is True
        history_html = c.get("/history").content.decode()
        assert "your key" in history_html
        assert ADA_KEY not in history_html
        assert ADA_KEY not in c.get(f"/history/{res.json()['job']}").content.decode()

    @pytest.mark.django_db(transaction=True)
    def test_a_key_less_tool_runs_without_a_key_and_not_on_it(self, ada, tmp_path):
        from utileefy.accounts.models import RunRecord

        c = self.signed_in(ada)
        res = c.post("/api/tools/heic-to-jpg/run", {"wait": "1", "files": upload(make_png(tmp_path / "a.png"))})
        assert res.status_code == 200
        assert RunRecord.objects.get(tool="heic-to-jpg").own_key is False
        assert "your key" not in c.get("/history").content.decode()

    @pytest.mark.django_db(transaction=True)
    def test_frames_without_ai_needs_no_key(self, ada, video):
        c = self.signed_in(ada)
        res = c.post("/api/tools/frames/run", {"wait": "1", "order": _stage(c, upload(video)),
                                               "ranges": "0:00-0:02 n=1", "ai": "off"})
        assert res.status_code == 200, res.content

    @pytest.mark.django_db(transaction=True)
    def test_frames_with_ai_needs_the_key_and_uses_it(self, ada, video, monkeypatch):
        seen = self.seen_vision_keys(monkeypatch)
        c = self.signed_in(ada)
        params = {"wait": "1", "ranges": "0:00-0:02 n=1", "ai": "describe"}
        res = c.post("/api/tools/frames/run", dict(params, order=_stage(c, upload(video))))
        assert res.status_code == 400 and res.json() == NO_KEY
        self.with_key(c)
        res = c.post("/api/tools/frames/run", dict(params, order=_stage(c, upload(video))))
        assert res.status_code == 200 and seen == [ADA_KEY]

    @pytest.mark.django_db(transaction=True)
    def test_translate_image_gets_the_members_key(self, ada, tmp_path, monkeypatch):
        from utileefy.image import translate

        seen = []

        def fake(image_path, prompt, quality="high", style=None, output_path=None, model="x", api_key=None):
            seen.append(api_key)
            raise RuntimeError("stop here")

        monkeypatch.setattr(translate, "translate_image_file", fake)
        c = self.signed_in(ada)
        self.with_key(c)
        res = c.post("/api/tools/translate-image/run",
                     {"wait": "1", "files": upload(make_png(tmp_path / "a.png")), "prompt": "x"})
        assert res.status_code == 200
        assert seen == [ADA_KEY]

    @pytest.mark.django_db(transaction=True)
    def test_openai_transcription_gets_the_members_key(self, ada, video, monkeypatch):
        from types import SimpleNamespace

        from utileefy import ops

        seen = []

        def transcribe_file(*a, api_key=None, **k):
            seen.append(api_key)
            raise RuntimeError("stop here")

        monkeypatch.setattr(ops, "_need_transcription",
                            lambda engine, diarize: (SimpleNamespace(transcribe_file=transcribe_file),
                                                     SimpleNamespace(sink=None)))
        c = self.signed_in(ada)
        self.with_key(c)
        res = c.post("/api/tools/transcribe-openai/run", {"wait": "1", "order": _stage(c, upload(video))})
        assert res.status_code == 200
        assert seen == [ADA_KEY]

    @pytest.mark.django_db(transaction=True)
    def test_the_admin_uses_the_server_key(self, boss, video, monkeypatch):
        from utileefy.accounts.models import RunRecord

        seen = self.seen_vision_keys(monkeypatch)
        res = self.walkthrough(self.signed_in(boss), video)
        assert res.status_code == 200, res.content
        assert seen == [SERVER_KEY]
        assert RunRecord.objects.get(tool="walkthrough").own_key is False


@pytest.mark.django_db(transaction=True)
def test_laptop_mode_uses_the_server_key(client, video, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", SERVER_KEY)
    seen = TestKeys.seen_vision_keys(monkeypatch)
    res = TestKeys.walkthrough(client, video)
    assert res.status_code == 200, res.content
    assert seen == [SERVER_KEY]


def test_a_run_thread_holds_its_key_only_while_it_runs(monkeypatch, tmp_path):
    from utileefy import runctx
    from utileefy.registry import get
    from utileefy.web import runs

    monkeypatch.setenv("OPENAI_API_KEY", SERVER_KEY)
    seen = []
    monkeypatch.setattr(runs, "execute", lambda *a, **k: seen.append(runctx.openai_key()) or [])
    monkeypatch.setattr(runs.history, "started", lambda *a, **k: None)
    monkeypatch.setattr(runs.history, "finished", lambda *a, **k: None)
    monkeypatch.setattr(runs.usage, "finished", lambda *a, **k: None)
    op = get("image", "convert")
    for key in (ADA_KEY, "", None):
        runs.start(f"job-{key}", op, [], tmp_path, {}, lambda o: {}, key=key).done.wait()
    assert seen == [ADA_KEY, "", SERVER_KEY]
    assert runctx.openai_key() == SERVER_KEY


def test_a_key_in_a_run_error_or_log_line_is_blanked(monkeypatch, tmp_path):
    from utileefy.registry import get
    from utileefy.web import runs

    def boom(op, inputs, out_dir, params, reporter):
        reporter("info", f"calling with {ADA_KEY}")
        raise RuntimeError(f"Incorrect API key provided: {ADA_KEY}")

    monkeypatch.setattr(runs, "execute", boom)
    recorded = {}
    monkeypatch.setattr(runs.history, "started", lambda *a, **k: None)
    monkeypatch.setattr(runs.history, "finished", lambda job, **k: recorded.update(k))
    monkeypatch.setattr(runs.usage, "finished", lambda *a, **k: None)
    run = runs.start("job-redact", get("image", "convert"), [], tmp_path, {}, lambda o: {}, key=ADA_KEY)
    run.done.wait()
    text = str(run.to_json()) + str(recorded)
    assert run.state == "failed" and ADA_KEY not in text and "[key]" in text


def test_a_key_in_a_per_file_error_is_blanked(monkeypatch, tmp_path):
    from utileefy.registry import Outcome, get
    from utileefy.web import runs, views

    payload = {}

    def fake_start(job, op, inputs, out_dir, params, finish, **k):
        payload.update(finish([Outcome(input="a.png", ok=False, error=f"refused: {ADA_KEY}")]))
        raise RuntimeError("stop")

    monkeypatch.setattr(views.runs, "start", fake_start)
    c = Client(raise_request_exception=False)
    c.post("/api/tools/heic-to-jpg/run", {"wait": "1", "files": upload(make_png(tmp_path / "a.png"))})
    assert payload["outcomes"][0]["error"] == "refused: [key]"


class TestMemberPages:
    @pytest.fixture(autouse=True)
    def google_mode(self, settings):
        settings.GOOGLE_CLIENT_ID = "id.apps.googleusercontent.com"
        settings.GOOGLE_CLIENT_SECRET = "secret"
        settings.ADMIN_EMAIL = "boss@example.com"

    @staticmethod
    def home(email, admin=False, first=""):
        from django.contrib.auth.models import User
        from utileefy.accounts.models import Person

        user = User.objects.create(username=email, email=email, first_name=first,
                                   is_superuser=admin, is_staff=admin)
        Person.objects.create(user=user, status="active", tools=["heic-to-jpg"])
        c = Client()
        c.force_login(user)
        return c.get("/").content.decode()

    def test_a_member_sees_their_name_and_settings_but_no_admin_link(self):
        html = self.home("ada@example.com", first="Ada")
        assert "Ada" in html and 'href="/settings"' in html
        assert 'href="/admin/"' not in html

    def test_the_admin_sees_the_admin_link(self):
        assert 'href="/admin/"' in self.home("boss@example.com", admin=True)

    def test_a_limit_refusal_is_json_with_an_error_the_page_shows(self):
        from utileefy.accounts import limits
        from unittest import mock

        with mock.patch.object(limits, "admit", return_value=("Limit reached; next run at 3pm.", None)):
            c = Client()
            from django.contrib.auth.models import User
            from utileefy.accounts.models import Person
            u = User.objects.create(username="bo@example.com", email="bo@example.com")
            Person.objects.create(user=u, status="active", tools=["heic-to-jpg"])
            c.force_login(u)
            res = c.post("/api/tools/heic-to-jpg/run", {"files": SimpleUploadedFile("a.png", b"x")})
        assert res.status_code == 429
        assert res.json()["error"] == "Limit reached; next run at 3pm."


def test_anonymous_upload_is_401_json_before_the_body_is_read(settings, monkeypatch):
    from django.core.handlers.wsgi import WSGIRequest

    settings.GOOGLE_CLIENT_ID = "id.apps.googleusercontent.com"
    settings.GOOGLE_CLIENT_SECRET = "secret"
    settings.ADMIN_EMAIL = "boss@example.com"
    parsed = []
    monkeypatch.setattr(WSGIRequest, "_load_post_and_files", lambda self: parsed.append(1))
    res = Client(enforce_csrf_checks=True).post("/api/stage", data=b"x", content_type="multipart/form-data; boundary=b",
                        CONTENT_LENGTH="1")
    assert res.status_code == 401
    assert res.json() == {"error": "login required", "login": "/auth/login"}
    assert parsed == []


def test_anonymous_oversize_upload_is_401_not_413(settings):
    settings.GOOGLE_CLIENT_ID = "id.apps.googleusercontent.com"
    settings.GOOGLE_CLIENT_SECRET = "secret"
    settings.ADMIN_EMAIL = "boss@example.com"
    res = Client().post("/api/stage", data=b"x", content_type="multipart/form-data; boundary=b",
                        CONTENT_LENGTH=str(5 * 1024 ** 3))
    assert res.status_code == 401
    assert res.json() == {"error": "login required", "login": "/auth/login"}
