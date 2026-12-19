from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from utileefy import ops  # noqa: F401
from utileefy.inspect import inspect
from utileefy.kinds import kind_of
from utileefy.registry import execute, get

FIXTURE = Path(__file__).parent / "fixtures" / "meeting.json"
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def run(key, inputs, out, **params):
    kind, name = key.split("/")
    op = get(kind, name)
    return execute(op, list(inputs), out, {p.name: p.default for p in op.params} | params)


@pytest.fixture
def tone(tmp_path) -> Path:
    """Two seconds of a 440 Hz tone as mp3, and the same with a video track as mp4."""
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    mp3 = tmp_path / "tone.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                    "-metadata", "title=Test tone", str(mp3)], check=True)
    return mp3


def test_media_kinds_by_content(tmp_path, tone):
    assert kind_of(tone) == "media"
    renamed = tmp_path / "tone.bin"
    renamed.write_bytes(tone.read_bytes())
    assert kind_of(renamed) == "media"  # ID3 / frame sync, not the extension
    assert kind_of(FIXTURE) == "transcript"


@needs_ffmpeg
def test_media_inspect(tone):
    info = inspect(tone)
    assert info["summary"] == "0:02 · mp3"
    assert info["details"]["Audio"].startswith("mp3 · ")
    assert info["details"]["Title"] == "Test tone"


def test_transcript_info_and_reshape(tmp_path):
    info = inspect(FIXTURE)
    assert info["details"]["Speakers"] == "Speaker 1 47%; Speaker 2 53%"
    [o] = run("transcript/reshape", [FIXTURE], tmp_path, format="turns", speaker_names="2=Marco")
    assert o.ok, o.error
    assert o.data["turns"] == 8 and "Marco 53%" in o.data["speakers"]
    assert "Marco  [00:00:07]" in (tmp_path / "meeting-named-turns.txt").read_text(encoding="utf-8")
    [plain] = run("transcript/reshape", [FIXTURE], tmp_path, format="turns")
    assert plain.files[0].name == "meeting-turns.json"


def test_reshape_rejects_bad_names(tmp_path):
    [o] = run("transcript/reshape", [FIXTURE], tmp_path, speaker_names="Paul")
    assert not o.ok and "N=Name" in o.error


@pytest.mark.skipif(not os.environ.get("UTILEEFY_TRANSCRIBE_TEST"),
                    reason="slow and needs the Whisper models: set UTILEEFY_TRANSCRIBE_TEST "
                           "to a recording of two people talking")
def test_real_transcription(tmp_path):
    sample = Path(os.environ["UTILEEFY_TRANSCRIBE_TEST"])
    assert sample.is_file(), f"UTILEEFY_TRANSCRIBE_TEST: no such file {sample}"
    [o] = run("media/transcribe", [sample], tmp_path, speakers=2)
    assert o.ok, o.error
    assert o.data["speakers"].count("Speaker") == 2
    assert o.data["preview"].strip()
