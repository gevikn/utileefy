import io
import subprocess

import pytest
from PIL import Image

from utileefy.media import frames
from utileefy.registry import MissingDependency
from utileefy.media.frames import (
    Range, for_model, frame_name, grab, parse_ranges, parse_time, plan, video_duration,
)


def test_parse_time_forms():
    assert parse_time("90") == 90
    assert parse_time("1:30.5") == 90.5
    assert parse_time("00:05:00") == 300
    assert parse_time(" 2:00 ") == 120


def test_parse_ranges_both_forms_and_separators():
    rs = parse_ranges("0:00-0:30 n=3; 5:00 - 5:20 every=2\n10:00-10:05 n=1")
    assert [(r.start, r.end, r.n, r.every) for r in rs] == [(0, 30, 3, None), (300, 320, None, 2), (600, 605, 1, None)]


@pytest.mark.parametrize("bad, words", [
    ("0:10-0:20 n=3 every=2", "not both"),
    ("0:10-0:20", "n= or every="),
    ("0:20-0:10 n=2", "ends before it starts"),
    ("0:10-0:20 every=0", "every="),
    ("0:10-0:20 n=0", "n="),
    ("banana", "banana"),
    ("0:10-0:20 every=nan", "0:10-0:20 every=nan: every= must be"),
    ("0:10-0:20 every=inf", "0:10-0:20 every=inf: every= must be"),
    ("0:10-0:20 n=nan", "0:10-0:20 n=nan"),
])
def test_parse_ranges_refuses_naming_the_range(bad, words):
    with pytest.raises(ValueError, match=words):
        parse_ranges(bad)


def test_n_includes_both_ends():
    ts, _ = plan(parse_ranges("0:10-0:20 n=5"), duration=60, cap=300)
    assert ts == [10, 12.5, 15, 17.5, 20]


def test_n_one_is_the_middle():
    assert plan(parse_ranges("0:10-0:20 n=1"), 60, 300)[0] == [15]


def test_every_stays_inside_the_range():
    assert plan(parse_ranges("0:10-0:20 every=3"), 60, 300)[0] == [10, 13, 16, 19]
    assert plan(parse_ranges("0:10-0:20 every=5"), 60, 300)[0] == [10, 15, 20]


def test_clips_to_the_end_with_a_note():
    ts, notes = plan(parse_ranges("0:50-1:10 every=5"), duration=60, cap=300)
    assert ts == [50, 55, 60] and "clipped" in notes[0]


def test_refuses_a_range_wholly_past_the_end():
    with pytest.raises(ValueError, match="past the end"):
        plan(parse_ranges("2:00-2:10 n=2"), duration=60, cap=300)


def test_refuses_over_the_cap():
    with pytest.raises(ValueError, match="limit is 300"):
        plan(parse_ranges("0:00-1:00:00 every=1"), duration=3600, cap=300)


def test_overlapping_ranges_dont_duplicate():
    assert plan(parse_ranges("0:00-0:10 every=5; 0:10-0:20 every=5"), 60, 300)[0] == [0, 5, 10, 15, 20]


def test_frame_name_sorts_by_time():
    assert frame_name(312.5) == "frame-00h05m12.5s.jpg"
    assert frame_name(7) == "frame-00h00m07.0s.jpg"


def test_grab_writes_one_jpeg_per_time(video, tmp_path):
    out = grab(video, [0, 5, 10.5], tmp_path / "f")
    assert [p.name for p in out] == ["frame-00h00m00.0s.jpg", "frame-00h00m05.0s.jpg", "frame-00h00m10.5s.jpg"]
    for p in out:
        with Image.open(p) as im:
            assert im.size == (640, 360)


def test_grab_at_exactly_the_duration_gives_the_last_frame(video, tmp_path):
    (p,) = grab(video, [video_duration(video)], tmp_path)
    assert p.stat().st_size > 0


def test_different_times_give_different_pictures(video, tmp_path):
    a, b = grab(video, [1, 15], tmp_path)
    assert a.read_bytes() != b.read_bytes()


def test_regrab_reuses_the_file(video, tmp_path):
    (p,) = grab(video, [3], tmp_path)
    m = p.stat().st_mtime_ns
    grab(video, [3], tmp_path)
    assert p.stat().st_mtime_ns == m


def test_audio_only_is_refused(audio_only):
    with pytest.raises(ValueError, match="no video"):
        video_duration(audio_only)


def test_for_model_downscales_to_1024(tmp_path):
    big = tmp_path / "big.jpg"
    Image.new("RGB", (1920, 1080)).save(big)
    with Image.open(io.BytesIO(for_model(big))) as im:
        assert im.size == (1024, 576)


def test_for_model_leaves_small_stills_alone(tmp_path):
    small = tmp_path / "small.jpg"
    Image.new("RGB", (640, 360)).save(small)
    with Image.open(io.BytesIO(for_model(small))) as im:
        assert im.size == (640, 360)


def test_missing_ffprobe_is_a_missing_dependency(monkeypatch, tmp_path):
    monkeypatch.setattr(frames, "find_binary", lambda name: None)
    with pytest.raises(MissingDependency, match="ffprobe"):
        video_duration(tmp_path / "x.mp4")


def test_unreadable_file_is_not_called_no_video(monkeypatch, tmp_path):
    monkeypatch.setattr(frames, "find_binary", lambda name: "ffprobe")
    monkeypatch.setattr(frames, "ffprobe_metadata", lambda p: {})
    with pytest.raises(ValueError, match="could not be read") as e:
        video_duration(tmp_path / "x.mp4")
    assert "no video" not in str(e.value)


def test_hung_ffmpeg_is_a_runtime_error(monkeypatch, tmp_path):
    def hang(*a, **k):
        raise subprocess.TimeoutExpired("ffmpeg", 120)

    monkeypatch.setattr(frames, "video_duration", lambda p: 20.0)
    monkeypatch.setattr(frames, "find_binary", lambda name: "ffmpeg")
    monkeypatch.setattr(frames.subprocess, "run", hang)
    with pytest.raises(RuntimeError, match="timed out"):
        grab(tmp_path / "x.mp4", [3], tmp_path / "out")


def test_probe_without_streams_is_unreadable(monkeypatch, tmp_path):
    monkeypatch.setattr(frames, "find_binary", lambda name: "ffprobe")
    monkeypatch.setattr(frames, "ffprobe_metadata", lambda p: {"format": {}, "streams": []})
    with pytest.raises(ValueError, match="could not be read"):
        video_duration(tmp_path / "x.mp4")


# ── the operation ─────────────────────────────────────────────────────────────

from utileefy import ops  # noqa: E402,F401
from utileefy.registry import execute, get  # noqa: E402
from fakes import FakeVision  # noqa: E402


def run(key, inputs, out, **params):
    kind, name = key.split("/")
    op = get(kind, name)
    return execute(op, list(inputs), out, {p.name: p.default for p in op.params} | params)


def test_frames_op_writes_stills_and_index(video, tmp_path):
    (o,) = run("media/frames", [video], tmp_path, ranges="0:00-0:10 n=3")
    assert o.ok and len([f for f in o.files if f.suffix == ".jpg"]) == 3
    index = (tmp_path / "clip" / "index.md").read_text(encoding="utf-8")
    assert "## 0:00–0:10 (n=3)" in index and "frames/frame-" in index
    assert o.data == {"stills": 3, "ranges": 1}


def test_frames_op_with_fake_vision_describes_each(video, tmp_path):
    seen = iter(range(100))
    fake = FakeVision(ask=lambda imgs, p: [f"pic {next(seen)}" for _ in imgs])
    run("media/frames", [video], tmp_path, ranges="0:00-0:04 every=2", ai="describe", vision=fake)
    assert "pic 2" in (tmp_path / "clip" / "index.md").read_text(encoding="utf-8")
    assert fake.images_seen == 3


def test_model_gets_images_of_at_most_1024px(tmp_path, monkeypatch):
    from PIL import Image
    import io
    from utileefy.media import frames as fr

    big = tmp_path / "big.jpg"
    Image.new("RGB", (1920, 1080), "red").save(big)
    monkeypatch.setattr(fr, "grab", lambda v, times, out: [big for _ in times])
    sizes = []
    fake = FakeVision(ask=lambda imgs, p: [sizes.append(Image.open(io.BytesIO(i)).size) or "x" for i in imgs])
    vid = tmp_path / "v.mp4"
    monkeypatch.setattr(fr, "video_duration", lambda p: 20.0)
    run("media/frames", [vid], tmp_path / "out", ranges="0:00-0:04 every=2", ai="describe", vision=fake)
    assert sizes and all(max(s) <= 1024 for s in sizes)


def test_ask_per_range_gives_one_answer_under_the_heading(video, tmp_path):
    fake = FakeVision(ask_across=lambda imgs, p: f"across {len(imgs)}: {p}")
    run("media/frames", [video], tmp_path, ranges="0:00-0:04 every=2", ai="ask", question="Any errors?",
        ask_per="range", vision=fake)
    index = (tmp_path / "clip" / "index.md").read_text(encoding="utf-8")
    assert "across 3: Any errors?" in index and fake.images_seen == 3


def test_ask_needs_a_question(video, tmp_path):
    (o,) = run("media/frames", [video], tmp_path, ranges="0:00-0:04 every=2", ai="ask", vision=FakeVision())
    assert not o.ok and "Ask needs a question" in o.error


def test_refused_still_does_not_kill_the_run(video, tmp_path):
    calls = []

    def ask(imgs, p):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("refused")
        return ["ok answer"]

    (o,) = run("media/frames", [video], tmp_path, ranges="0:00-0:04 every=2", ai="describe",
               vision=FakeVision(ask=ask))
    index = (tmp_path / "clip" / "index.md").read_text(encoding="utf-8")
    assert o.ok and index.count("(no answer: refused)") == 1 and index.count("ok answer") == 2
    assert len(calls) == 3 and o.messages


def test_three_failures_in_a_row_stop_asking(video, tmp_path):
    def ask(imgs, p):
        raise RuntimeError("down")

    fake = FakeVision(ask=ask)
    (o,) = run("media/frames", [video], tmp_path, ranges="0:00-0:08 every=2", ai="describe", vision=fake)
    index = (tmp_path / "clip" / "index.md").read_text(encoding="utf-8")
    assert o.ok and len(fake.calls) == 3
    assert index.count("(no answer: down)") == 3 and index.count("(not asked: the AI stopped answering)") == 2
    assert sum("three times" in m for m in o.messages) == 1


def test_ask_per_range_chunks_to_20_stills(video, tmp_path):
    fake = FakeVision(ask_across=lambda imgs, p: f"got {len(imgs)}")
    run("media/frames", [video], tmp_path, ranges="0:00-0:20 n=25", ai="ask", question="q",
        ask_per="range", vision=fake)
    assert [c[1] for c in fake.calls] == [20, 5]
    assert "got 20 got 5" in (tmp_path / "clip" / "index.md").read_text(encoding="utf-8")


def test_ai_without_key_is_missing_dependency(video, tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    (o,) = run("media/frames", [video], tmp_path, ranges="0:00-0:04 every=2", ai="describe")
    assert not o.ok and "OpenAI" in o.error


def test_cap_ceiling_is_1000(video, tmp_path):
    (o,) = run("media/frames", [video], tmp_path, ranges="0:00-0:20 every=0.01", cap=5000)
    assert not o.ok and "limit is 1000" in o.error


@pytest.fixture(scope="module")
def bars(tmp_path_factory):
    """Twenty seconds of SMPTE bars, also named clip.mp4, so its stem clashes with `video`'s."""
    from conftest import _ffmpeg
    path = tmp_path_factory.mktemp("bars") / "clip.mp4"
    _ffmpeg("-f", "lavfi", "-i", "smptebars=size=640x360:rate=25:duration=20", "-pix_fmt", "yuv420p", str(path))
    return path


def test_two_videos_in_one_run_keep_their_own_stills(video, bars, tmp_path):
    a, b = run("media/frames", [video, bars], tmp_path, ranges="0:01-0:03 n=2")
    assert a.ok and b.ok, (a.error, b.error)
    assert (tmp_path / "clip" / "index.md").exists() and (tmp_path / "clip-2" / "index.md").exists()
    a_jpgs = sorted(f for f in a.files if f.suffix == ".jpg")
    b_jpgs = sorted(f for f in b.files if f.suffix == ".jpg")
    assert len(a_jpgs) == len(b_jpgs) == 2
    assert {f.parent.parent.name for f in a_jpgs} == {"clip"} and {f.parent.parent.name for f in b_jpgs} == {"clip-2"}
    for x, y in zip(a_jpgs, b_jpgs):
        assert x.read_bytes() != y.read_bytes()
        assert Image.open(x).convert("RGB").getpixel((320, 60)) != Image.open(y).convert("RGB").getpixel((320, 60))
    assert {f.name for f in a.files if f.suffix == ".md"} == {"index.md"} and a.files[0] != b.files[0]


def test_an_unsafe_stem_gets_a_safe_folder(video, tmp_path):
    import shutil
    odd = tmp_path / "src" / "my demo #1.mp4"
    odd.parent.mkdir()
    shutil.copy(video, odd)
    (o,) = run("media/frames", [odd], tmp_path / "out", ranges="0:01-0:02 n=1")
    assert o.ok, o.error
    folder = o.files[0].parent
    assert folder.parent == tmp_path / "out" and " " not in folder.name and "#" not in folder.name


# --- real OpenAI errors (constructed as the SDK raises them; no network) ------------

def _openai_errors():
    import httpx2
    import openai
    req = httpx2.Request("POST", "https://api.openai.com/v1/responses")
    rate = openai.RateLimitError("Rate limit reached for sk-proj-SECRET", response=httpx2.Response(429, request=req),
                                 body=None)
    conn = openai.APIConnectionError(request=req)
    return rate, conn


def _vision_raising(err):
    from types import SimpleNamespace
    from utileefy.media.vision import OpenAIVision

    v = OpenAIVision("sk-test", "m")
    calls = []

    def create(**kw):
        calls.append(kw)
        raise err

    v._client = SimpleNamespace(responses=SimpleNamespace(create=create))
    return v, calls


@pytest.mark.parametrize("which", [0, 1])
def test_openai_errors_become_per_still_notes_and_stop_after_three(video, tmp_path, which):
    v, calls = _vision_raising(_openai_errors()[which])
    (o,) = run("media/frames", [video], tmp_path, ranges="0:00-0:08 every=2", ai="describe", vision=v)
    assert o.ok, o.error
    index = (tmp_path / "clip" / "index.md").read_text(encoding="utf-8")
    assert len(calls) == 3 and index.count("(no answer: ask:") == 3
    assert index.count("(not asked: the AI stopped answering)") == 2
    assert sum("three times" in m for m in o.messages) == 1
    assert "SECRET" not in index and not any("SECRET" in m for m in o.messages)


def test_openai_error_in_ask_per_range_is_a_note(video, tmp_path):
    v, _ = _vision_raising(_openai_errors()[0])
    (o,) = run("media/frames", [video], tmp_path, ranges="0:00-0:04 every=2", ai="ask", question="q",
               ask_per="range", vision=v)
    assert o.ok, o.error
    assert "(no answer: ask_across:" in (tmp_path / "clip" / "index.md").read_text(encoding="utf-8")
