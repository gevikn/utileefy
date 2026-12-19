from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from reportlab.pdfgen import canvas
from PIL import Image, ImageDraw


def make_pdf(path: Path, pages: int = 3, text: str = "Page") -> Path:
    # reportlab's origin is bottom-left; these sit where they always did,
    # 60 and 120 points down from the top of a 300 x 400 page.
    c = canvas.Canvas(str(path), pagesize=(300, 400))
    for n in range(1, pages + 1):
        c.setFont("Helvetica", 24)
        c.drawString(40, 400 - 60, f"{text} {n}")
        c.setFont("Helvetica", 11)
        c.drawString(40, 400 - 120, "Body paragraph with some words.")
        c.showPage()
    c.save()
    return path


def pdf_pages(path: Path) -> list[dict]:
    """Each page's displayed size and text, read with PDFium."""
    doc = pdfium.PdfDocument(str(path))
    try:
        out = []
        for i in range(len(doc)):
            page = doc[i]
            textpage = page.get_textpage()
            w, h = page.get_size()
            out.append({"width": w, "height": h, "text": textpage.get_text_range()})
            textpage.close()
        return out
    finally:
        doc.close()


def make_png(path: Path, size=(120, 80)) -> Path:
    image = Image.new("RGBA", size, (255, 255, 255, 255))
    ImageDraw.Draw(image).ellipse((20, 10, size[0] - 20, size[1] - 10), fill=(200, 40, 90, 255))
    image.save(path)
    return path


@pytest.fixture
def pdf3(tmp_path: Path) -> Path:
    return make_pdf(tmp_path / "doc.pdf", 3)


@pytest.fixture
def png(tmp_path: Path) -> Path:
    return make_png(tmp_path / "logo.png")


@pytest.fixture
def md(tmp_path: Path) -> Path:
    path = tmp_path / "notes.md"
    path.write_text(
        "# Notes\n\nSome *text*.\n\n## Section\n\n| a | b |\n|---|---|\n| 1 | 2 |\n",
        encoding="utf-8",
    )
    return path


def _ffmpeg(*args: str) -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


@pytest.fixture(scope="session")
def video(tmp_path_factory) -> Path:
    """Twenty seconds of ffmpeg's testsrc, 640x360, as mp4."""
    path = tmp_path_factory.mktemp("video") / "clip.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=640x360:rate=25:duration=20",
            "-pix_fmt", "yuv420p", str(path))
    return path


@pytest.fixture(scope="session")
def audio_only(tmp_path_factory) -> Path:
    """Two seconds of a 440 Hz tone as mp3, no video stream."""
    path = tmp_path_factory.mktemp("audio") / "tone.mp3"
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(path))
    return path


@pytest.fixture(autouse=True)
def _roomy_disk(monkeypatch):
    """The box floor reads the real disk; tests should not depend on how full it is."""
    try:
        from django.conf import settings
        if settings.configured:
            monkeypatch.setattr(settings, "DISK_FLOOR_BYTES", 0)
    except ImportError:
        pass


# A transactional test ends in a flush, and a flush also deletes the presets the accounts
# migrations seed, which other tests fetch by name. A flush sends post_migrate without the
# migration plan that a real `migrate` carries, so that is the moment to put them back.
def _reseed_presets_after_a_flush(sender, using=None, **kwargs):
    if "plan" in kwargs or sender.label != "accounts":
        return
    import importlib

    from django.apps import apps

    importlib.import_module("utileefy.accounts.migrations.0004_seed_presets").seed(apps, None)


def pytest_configure(config):
    from django.db.models.signals import post_migrate

    post_migrate.connect(_reseed_presets_after_a_flush, dispatch_uid="reseed-presets-after-flush")


# Runs go to a background thread that writes its record when it ends. Left running past the
# test, that write collides with the next test's database teardown ("table is locked"). Wait
# for them at the end of the test body, before any fixture teardown flushes the database.
@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    try:
        return (yield)
    finally:
        import threading

        for thread in threading.enumerate():
            if thread.name.startswith(("utileefy-run-", "utileefy-meter")):
                thread.join(timeout=30)


@pytest.fixture(autouse=True)
def _forget_the_local_admin():
    """The laptop-mode user is remembered per process; each test's database starts without it."""
    from utileefy.accounts import access

    access.forget_local_admin()
    yield
    access.forget_local_admin()
