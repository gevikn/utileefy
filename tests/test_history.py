from __future__ import annotations

import json
import os
import time

import pytest

pytest.importorskip("django")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "utileefy.web.settings")

import django  # noqa: E402
from django.conf import settings  # noqa: E402

django.setup()

from utileefy.web import history, jobs  # noqa: E402

# Every page and API request reads the database: laptop mode signs it in as the local admin.
pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def jobs_root(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "JOBS_ROOT", tmp_path / "jobs")
    return tmp_path / "jobs"


def a_job(op="heic-to-jpg", user=None, outputs=("out.png",), inputs=("in.heic",)):
    job_id, in_dir, out_dir = jobs.create("")
    for name in inputs:
        (in_dir / name).write_bytes(b"in")
    for name in outputs:
        (out_dir / name).write_bytes(b"output-bytes")
    history.started(job_id, op=op, user=user, inputs=list(inputs))
    history.finished(job_id, state="done")
    return job_id


def expire(jobs_root, job_id, seconds=8 * 86400):
    """Age a job past both retention windows: its folders and its recorded finish."""
    then = time.time() - seconds
    for name in ("in", "out", ""):
        if (jobs_root / job_id / name).exists():
            os.utime(jobs_root / job_id / name, (then, then))
    record = history.read(job_id)
    if record is not None:
        record["finished"] = then
        history._write(job_id, record)


class TestRecord:
    def test_a_run_is_written_beside_its_files(self, jobs_root):
        job_id = a_job()
        assert (jobs_root / job_id / "run.json").is_file()

    def test_it_captures_what_ran_who_ran_it_and_when(self):
        job_id = a_job(op="transcribe", user="ada@example.com")
        rec = history.read(job_id)
        assert rec["op"] == "transcribe"
        assert rec["user"] == "ada@example.com"
        assert rec["state"] == "done"
        assert rec["started"] <= rec["finished"]
        assert rec["inputs"] == ["in.heic"]

    def test_an_anonymous_run_records_no_user(self):
        assert history.read(a_job())["user"] is None

    def test_a_failure_keeps_the_error(self):
        job_id, _, _ = jobs.create("")
        history.started(job_id, op="x", user=None, inputs=[])
        history.finished(job_id, state="failed", error="boom")
        rec = history.read(job_id)
        assert rec["state"] == "failed"
        assert rec["error"] == "boom"

    def test_reading_an_unknown_job_returns_nothing(self):
        assert history.read("0" * 32) is None

    def test_a_half_written_record_does_not_break_the_listing(self, jobs_root):
        job_id = a_job()
        (jobs_root / job_id / "run.json").write_text("{not json", encoding="utf-8")
        assert history.list_runs() == []


class TestListing:
    def test_newest_first(self):
        first = a_job(op="one")
        time.sleep(0.01)
        second = a_job(op="two")
        assert [r["job"] for r in history.list_runs()][:2] == [second, first]

    def test_reports_the_outputs_still_on_disk(self):
        a_job(outputs=("a.png", "b.png"))
        [run] = history.list_runs()
        assert run["output_count"] == 2
        assert run["has_files"] is True

    def test_a_job_folder_without_a_record_is_skipped(self):
        jobs.create("")  # staged upload that never ran
        assert history.list_runs() == []

    def test_a_limit_keeps_the_newest(self):
        for _ in range(3):
            a_job()
            time.sleep(0.01)
        assert len(history.list_runs(limit=2)) == 2


# sweep() frees the disk; the record is what you came back for months later.
class TestSweepLeavesATombstone:
    def test_the_files_go_but_the_record_stays(self, jobs_root):
        job_id = a_job()
        expire(jobs_root, job_id)
        assert jobs.sweep() == 1
        assert not (jobs_root / job_id / "out").exists()
        assert not (jobs_root / job_id / "in").exists()
        assert (jobs_root / job_id / "run.json").is_file()

    def test_the_swept_run_still_lists_and_says_its_files_are_gone(self, jobs_root):
        job_id = a_job()
        expire(jobs_root, job_id)
        jobs.sweep()
        [run] = history.list_runs()
        assert run["job"] == job_id
        assert run["has_files"] is False
        assert run["output_count"] == 0

    def test_a_folder_with_no_record_is_removed_whole(self, jobs_root):
        job_id, _, _ = jobs.create("")
        expire(jobs_root, job_id)
        jobs.sweep()
        assert not (jobs_root / job_id).exists()

    def test_a_fresh_job_is_left_alone(self, jobs_root):
        job_id = a_job()
        assert jobs.sweep() == 0
        assert (jobs_root / job_id / "out").is_dir()

    def test_sweeping_twice_does_not_count_the_same_job_again(self, jobs_root):
        job_id = a_job()
        expire(jobs_root, job_id)
        jobs.sweep()
        expire(jobs_root, job_id)
        assert jobs.sweep() == 0


class TestDelete:
    def test_removes_the_whole_job(self, jobs_root):
        job_id = a_job()
        assert history.delete(job_id) is True
        assert not (jobs_root / job_id).exists()
        assert history.list_runs() == []

    def test_deleting_an_unknown_job_reports_it_rather_than_raising(self):
        assert history.delete("0" * 32) is False

    # path_of() already refuses anything that is not a bare job id; delete must
    # not become the one place that escapes JOBS_ROOT.
    def test_refuses_a_traversing_id(self, jobs_root):
        innocent = a_job()
        for bad in ("../../etc", "..", "a/b", ""):
            assert history.delete(bad) is False
        # Neither the store nor the bystanding job may be touched.
        assert jobs_root.is_dir()
        assert (jobs_root / innocent / "run.json").is_file()


class TestPages:
    """The pages and the delete endpoint, with sign-in off (the default)."""

    @pytest.fixture
    def client(self):
        from django.test import Client
        return Client()

    def test_history_lists_a_run(self, client):
        job_id = a_job(op="heic-to-jpg")
        res = client.get("/history")
        assert res.status_code == 200
        body = res.content.decode()
        # The operation key is a machine string; the list shows a human title.
        assert history.display_title(history.read(job_id)) in body
        assert job_id in body

    def test_history_is_fine_with_nothing_to_show(self, client):
        res = client.get("/history")
        assert res.status_code == 200
        assert "Nothing has run here yet" in res.content.decode()

    def test_an_expired_run_says_so_instead_of_offering_downloads(self, client, jobs_root):
        job_id = a_job()
        expire(jobs_root, job_id)
        jobs.sweep()
        body = client.get("/history").content.decode()
        assert "files expired" in body
        assert f"/api/jobs/{job_id}/zip" not in body

    def test_about_renders(self, client):
        assert client.get("/about").status_code == 200

    def test_delete_removes_the_run(self, client, jobs_root):
        job_id = a_job()
        res = client.delete(f"/api/jobs/{job_id}")
        assert res.status_code == 200
        assert res.json()["deleted"] == job_id
        assert not (jobs_root / job_id).exists()

    def test_deleting_an_unknown_job_is_a_404(self, client):
        assert client.delete("/api/jobs/" + "0" * 32).status_code == 404

    # The zip and file routes are more specific, so DELETE must not shadow them.
    def test_delete_does_not_capture_the_download_routes(self, client):
        job_id = a_job(outputs=("a.png",))
        assert client.get(f"/api/jobs/{job_id}/files/a.png").status_code == 200
        assert client.get(f"/api/jobs/{job_id}/zip").status_code == 200

    def test_the_job_route_refuses_other_methods(self, client):
        job_id = a_job()
        assert client.get(f"/api/jobs/{job_id}").status_code == 405


class TestStylesheet:
    """Two bugs shipped in one commit: a CSS escape that became a control
    character, and var(--paper)/var(--wash) which were never defined - an
    undefined variable with no fallback renders as nothing, so the menu came up
    transparent. Both are mechanical to check."""

    @pytest.fixture
    def css(self):
        from pathlib import Path

        from utileefy.web import settings as web_settings
        path = Path(web_settings.__file__).parent / "static" / "utileefy" / "shelf.css"
        return path.read_text(encoding="utf-8")

    def test_has_no_control_characters(self, css):
        bad = sorted({hex(ord(c)) for c in css if ord(c) < 32 and c not in "\n\t"})
        assert bad == []

    def test_every_variable_it_uses_is_defined(self, css):
        import re

        used = set(re.findall(r"var\(\s*(--[a-z-]+)", css))
        defined = set(re.findall(r"^\s*(--[a-z-]+)\s*:", css, re.M))
        assert used - defined == set()

    # The palette is redefined under prefers-color-scheme: dark, so a literal
    # hex in a themed rule stays light-mode whatever the user has set.
    def test_run_states_use_the_palette_not_literal_hex(self, css):
        rules = [ln for ln in css.splitlines() if ".run-state." in ln or ".run-delete:hover" in ln]
        assert rules, "expected the history state rules to exist"
        assert not [ln for ln in rules if "#" in ln]


class TestAssetVersioning:
    """A changed stylesheet has to reach the browser. Django serves static here
    with no Cache-Control and no ETag, so without a version in the URL a browser
    may keep serving the old file - which is how a CSS fix stayed invisible."""

    @pytest.fixture
    def client(self):
        from django.test import Client
        return Client()

    def test_the_token_changes_when_an_asset_changes(self, tmp_path):
        from utileefy.web import assets

        (tmp_path / "a.css").write_text("x", encoding="utf-8")
        first = assets.token(tmp_path)
        os.utime(tmp_path / "a.css", (time.time() + 60, time.time() + 60))
        assert assets.token(tmp_path) != first

    def test_the_token_survives_an_unreadable_directory(self, tmp_path):
        from utileefy.web import assets

        assert assets.token(tmp_path / "does-not-exist") == "0"

    def test_every_page_versions_its_assets(self, client):
        from utileefy.web import assets

        for url in ("/", "/history", "/about"):
            body = client.get(url).content.decode()
            for ref in ("shelf.css", "common.js"):
                assert f"{ref}?v={assets.VERSION}" in body, f"{url} does not version {ref}"

    def test_no_page_links_an_unversioned_asset(self, client):
        import re

        for url in ("/", "/history", "/about"):
            body = client.get(url).content.decode()
            bare = re.findall(r'/static/utileefy/[\w.-]+\.(?:css|js)(?!\?v=)', body)
            assert bare == [], f"{url} links {bare} without a version"


class TestDetail:
    @pytest.fixture
    def client(self):
        from django.test import Client
        return Client()

    def test_the_record_keeps_the_settings_a_run_was_given(self):
        job_id, _, _ = jobs.create("")
        history.started(job_id, op="heic-to-jpg", user=None, inputs=["a.heic"],
                        params={"to": "png", "quality": 82}, title="HEIC to JPG")
        rec = history.read(job_id)
        assert rec["params"] == {"to": "png", "quality": 82}
        assert rec["title"] == "HEIC to JPG"

    # A long transcription log is noise when it worked and the only explanation
    # when it did not.
    def test_a_failed_run_keeps_the_tail_of_its_log(self):
        job_id, _, _ = jobs.create("")
        history.started(job_id, op="x", user=None, inputs=[])
        history.finished(job_id, state="failed", error="boom",
                         log=[{"level": "info", "text": f"line {i}"} for i in range(100)])
        rec = history.read(job_id)
        assert rec["log"][-1]["text"] == "line 99"
        assert len(rec["log"]) <= 40

    def test_a_successful_run_keeps_no_log(self):
        job_id, _, _ = jobs.create("")
        history.started(job_id, op="x", user=None, inputs=[])
        history.finished(job_id, state="done", log=[{"level": "info", "text": "noise"}])
        assert history.read(job_id).get("log") in (None, [])

    def test_detail_shows_inputs_outputs_and_settings(self, client):
        job_id, in_dir, out_dir = jobs.create("")
        (in_dir / "photo.heic").write_bytes(b"in")
        (out_dir / "photo.png").write_bytes(b"x" * 500)
        history.started(job_id, op="heic-to-jpg", user=None, inputs=["photo.heic"],
                        params={"to": "png"}, title="HEIC to JPG")
        history.finished(job_id, state="done")
        body = client.get(f"/history/{job_id}").content.decode()
        assert "photo.heic" in body
        assert "photo.png" in body
        assert "HEIC to JPG" in body
        assert "to" in body and "png" in body

    def test_detail_lists_every_output_not_just_the_first_few(self, client):
        job_id, _, out_dir = jobs.create("")
        for i in range(12):
            (out_dir / f"page-{i:02}.png").write_bytes(b"x")
        history.started(job_id, op="pdf-pages", user=None, inputs=["doc.pdf"])
        history.finished(job_id, state="done")
        body = client.get(f"/history/{job_id}").content.decode()
        for i in range(12):
            assert f"page-{i:02}.png" in body

    def test_detail_of_an_unknown_run_is_a_404(self, client):
        assert client.get("/history/" + "0" * 32).status_code == 404

    def test_the_list_links_through_to_each_run(self, client):
        job_id = a_job()
        assert f'href="/history/{job_id}"' in client.get("/history").content.decode()

    def test_an_input_can_be_downloaded_back(self, client):
        job_id, in_dir, _ = jobs.create("")
        (in_dir / "photo.heic").write_bytes(b"original-bytes")
        history.started(job_id, op="x", user=None, inputs=["photo.heic"])
        history.finished(job_id, state="done")
        res = client.get(f"/api/jobs/{job_id}/files/photo.heic", {"area": "in"})
        assert res.status_code == 200
        assert b"".join(res.streaming_content) == b"original-bytes"

    # in/ and out/ are separate areas; asking for one must not reach the other.
    def test_the_area_flag_cannot_cross_between_folders(self, client):
        job_id, in_dir, out_dir = jobs.create("")
        (in_dir / "secret.heic").write_bytes(b"in")
        (out_dir / "result.png").write_bytes(b"out")
        history.started(job_id, op="x", user=None, inputs=["secret.heic"])
        assert client.get(f"/api/jobs/{job_id}/files/secret.heic").status_code == 404
        assert client.get(f"/api/jobs/{job_id}/files/result.png", {"area": "in"}).status_code == 404


class TestRerun:
    @pytest.fixture
    def client(self):
        from django.test import Client
        return Client()

    def test_a_tool_page_run_records_which_tool_it_was(self):
        job_id, _, _ = jobs.create("")
        history.started(job_id, op="image/to-pdf", user=None, inputs=["a.jpg"], tool="images-to-pdf")
        assert history.read(job_id)["tool"] == "images-to-pdf"

    # Runs recorded before the tool slug was stored still need somewhere to go.
    def test_an_older_record_resolves_its_tool_from_the_catalogue(self):
        from utileefy.tools import TOOLS

        tool = TOOLS[0]
        assert history.rerun_slug({"op": tool.operation.key}) == tool.slug

    def test_an_unknown_operation_resolves_to_nothing(self):
        assert history.rerun_slug({"op": "no-such/op"}) == ""

    def test_the_button_carries_the_inputs_and_the_settings(self, client):
        from utileefy.tools import TOOLS

        tool = TOOLS[0]
        job_id, in_dir, _ = jobs.create("")
        (in_dir / "a.jpg").write_bytes(b"in")
        history.started(job_id, op=tool.operation.key, user=None, inputs=["a.jpg"],
                        params={"quality": 82}, tool=tool.slug)
        history.finished(job_id, state="done")
        body = client.get(f"/history/{job_id}").content.decode()
        assert "run-again" in body
        assert f'data-url="/tools/{tool.slug}"' in body
        assert "a.jpg" in body
        assert "82" in body

    # The inputs are what a rerun reuses, so once they expire it must say so
    # rather than offering an action that cannot work.
    def test_once_the_inputs_expire_it_explains_instead_of_offering(self, client, jobs_root):
        from utileefy.tools import TOOLS

        tool = TOOLS[0]
        job_id = a_job()
        rec = history.read(job_id)
        rec["tool"] = tool.slug
        history._write(job_id, rec)
        expire(jobs_root, job_id)
        jobs.sweep()
        body = client.get(f"/history/{job_id}").content.decode()
        assert "run-again" not in body
        assert "cannot be repeated from here" in body
        assert f"/tools/{tool.slug}" in body


class TestDisplayTitle:
    """The operation key ("image/to-pdf") is a machine string. Set in the page's
    display type it reads as a bug, which is exactly how it shipped."""

    def test_a_stored_title_wins(self):
        assert history.display_title({"title": "Images to PDF", "op": "image/to-pdf"}) == "Images to PDF"

    def test_an_older_record_takes_the_catalogue_title(self):
        from utileefy.tools import TOOLS

        tool = TOOLS[0]
        assert history.display_title({"op": tool.operation.key}) == tool.title

    def test_a_title_equal_to_the_op_key_is_not_trusted(self):
        from utileefy.tools import TOOLS

        tool = TOOLS[0]
        record = {"op": tool.operation.key, "title": tool.operation.key}
        assert history.display_title(record) == tool.title

    def test_an_unknown_operation_is_made_readable(self):
        # A key with no tool behind it - a CLI-only op, or one since removed.
        assert history.display_title({"op": "widget/re-frobnicate"}) == "Widget re frobnicate"

    def test_a_record_with_nothing_still_has_a_title(self):
        assert history.display_title({}) == "Run"
