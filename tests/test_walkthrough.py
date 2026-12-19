import copy
import json
from itertools import repeat
from pathlib import Path

import pytest
from conftest import _ffmpeg
from fakes import FakeVision

from utileefy.media.vision import Line, Moment, Verdict
from utileefy.media.walkthrough import Budget, quote_for, run_walkthrough

_MEETING = json.loads((Path(__file__).parent / "fixtures" / "meeting.json").read_text(encoding="utf-8"))
# The fixture is a 53 s meeting; tell it the truth about the 20 s test video
# so only the mismatch test sees a mismatch.
TRANSCRIPT = copy.deepcopy(_MEETING)
TRANSCRIPT["metadata"]["audio"]["duration_seconds"] = 20.0
LINES = {s["id"]: Line(s["id"], s["start"], s["end"], s["speaker"], s["text"]) for s in TRANSCRIPT["segments"]}


def moment(i, start=0.0, end=5.0, stills=1, line_ids=None):
    return Moment(i, "comment", "Speaker 1", line_ids if line_ids is not None else [i % len(LINES)],
                  f"moment {i}", start, end, stills)


def checks(fake):
    return [c for c in fake.calls if c[0] == "check"]


# --- the budget ---------------------------------------------------------------

def test_budget_gives_everyone_one_before_anyone_two():
    ms = [moment(i, stills=3) for i in range(4)]
    assert Budget(6).plan_first_pass(ms) == {0: 2, 1: 2, 2: 1, 3: 1}


def test_budget_short_leaves_later_moments_without():
    assert Budget(2).plan_first_pass([moment(i) for i in range(3)]) == {0: 1, 1: 1, 2: 0}


def test_budget_never_goes_over():
    b = Budget(5)
    assert b.spend(3) == 3 and b.spend(3) == 2 and b.left == 0


def test_budget_stops_at_each_moments_ask():
    assert Budget(10).plan_first_pass([moment(0, stills=2), moment(1, stills=1)]) == {0: 2, 1: 1}


# --- quotes -------------------------------------------------------------------

def test_quote_is_the_transcripts_words():
    q, t = quote_for(moment(0, line_ids=[3, 4]), LINES)
    assert q == LINES[3].text + " " + LINES[4].text and t == LINES[3].start


# --- the pipeline -------------------------------------------------------------

def test_not_yet_moves_the_range_and_regrabs(video, tmp_path):
    fake = FakeVision(moments=[moment(0, start=1, end=2, stills=1)],
                      verdicts=[Verdict(0, False, [], 10, 12, "slide changed"), Verdict(0, True, [0], None, None, "")])
    w = run_walkthrough(video, TRANSCRIPT, tmp_path, fake)
    assert w.entries[0].ok and w.entries[0].stills[0].name.startswith("frame-00h00m1")
    assert w.entries[0].stills[0].parent == tmp_path / "frames"
    assert w.entries[0].note == ""


def test_never_right_still_reported_with_note(video, tmp_path):
    fake = FakeVision(moments=[moment(0)], verdicts=repeat(Verdict(0, False, [], 3, 4, "no")))
    e = run_walkthrough(video, TRANSCRIPT, tmp_path, fake, rounds=2).entries[0]
    assert not e.ok and e.stills and "may not match" in e.note


def test_rounds_are_capped(video, tmp_path):
    fake = FakeVision(moments=[moment(0)], verdicts=repeat(Verdict(0, False, [], 3, 4, "no")))
    run_walkthrough(video, TRANSCRIPT, tmp_path, fake, rounds=3)
    assert len(checks(fake)) == 1 + 3


def test_verdict_range_past_the_end_is_clamped(video, tmp_path):
    fake = FakeVision(moments=[moment(0, stills=1)],
                      verdicts=[Verdict(0, False, [], 30, 40, "later"), Verdict(0, True, [0], None, None, "")])
    e = run_walkthrough(video, TRANSCRIPT, tmp_path, fake).entries[0]
    assert e.ok and e.stills[0].name == "frame-00h00m20.0s.jpg"


@pytest.mark.parametrize("cap", [10, 11])
def test_images_sent_never_exceed_cap(video, tmp_path, cap):
    fake = FakeVision(moments=[moment(i, start=i * 0.5, end=i * 0.5 + 2, stills=2) for i in range(30)],
                      verdicts=lambda m, q, imgs: Verdict(m.id, False, [], 1, 3, "no"))
    w = run_walkthrough(video, TRANSCRIPT, tmp_path, fake, cap=cap)
    assert w.images_sent <= cap and fake.images_seen <= cap
    assert w.images_sent == fake.images_seen
    assert len(w.entries) == 30
    # short budget: no write-up reserve, so as many moments as possible get a still
    assert sum(1 for e in w.entries if e.stills) == cap
    assert w.no_pictures == 30 - cap
    assert all(len(e.stills) <= 1 for e in w.entries)
    assert any(str(30 - cap) in x and "image limit" in x for x in w.warnings)


def test_write_up_images_go_one_each_before_two(video, tmp_path):
    # 5 moments asking 2 each, cap 17: 5 held back, checks get 2 each (10), 7 left
    fake = FakeVision(moments=[moment(i, start=i * 3, end=i * 3 + 2, stills=2) for i in range(5)])
    w = run_walkthrough(video, TRANSCRIPT, tmp_path, fake, cap=17)
    assert [c[2] for c in checks(fake)] == [2, 2, 2, 2, 2]
    assert [c[2] for c in fake.calls if c[0] == "write_up"] == [2, 2, 1, 1, 1]
    assert w.images_sent == 17 and fake.images_seen == 17


def test_write_up_images_are_shared_fairly_when_tight(video, tmp_path):
    fake = FakeVision(moments=[moment(i, start=i, end=i + 1, stills=2) for i in range(10)])
    w = run_walkthrough(video, TRANSCRIPT, tmp_path, fake, cap=30)
    assert all(c[2] >= 2 for c in checks(fake))
    assert all(c[2] >= 1 for c in fake.calls if c[0] == "write_up")
    assert w.images_sent <= 30


def test_duplicate_moment_ids_do_not_collapse(video, tmp_path):
    fake = FakeVision(moments=[moment(0, start=1, end=3, stills=2),
                               moment(0, start=8, end=10, stills=2, line_ids=[5])])
    w = run_walkthrough(video, TRANSCRIPT, tmp_path, fake, cap=3)
    assert [c[2] for c in checks(fake)] == [2, 1]
    assert len(w.entries) == 2 and all(e.stills for e in w.entries)


def test_write_up_sends_only_the_kept_stills(video, tmp_path):
    fake = FakeVision(moments=[moment(0, stills=3)], verdicts=[Verdict(0, True, [1], None, None, "")])
    w = run_walkthrough(video, TRANSCRIPT, tmp_path, fake)
    assert [c for c in fake.calls if c[0] == "write_up"] == [("write_up", 0, 1)]
    assert len(w.entries[0].stills) == 1 and w.images_sent == 4


def test_write_up_is_told_when_the_words_were_said(video, tmp_path):
    fake = FakeVision(moments=[moment(3, start=0.0, end=2.0)])
    w = run_walkthrough(video, TRANSCRIPT, tmp_path, fake)
    assert fake.said_at == [w.entries[0].quote_start] and fake.said_at[0] != 0.0


def test_no_moments_is_an_empty_report_not_a_crash(video, tmp_path):
    assert run_walkthrough(video, TRANSCRIPT, tmp_path, FakeVision(moments=[])).entries == []


def test_bad_line_ids_are_dropped(video, tmp_path):
    w = run_walkthrough(video, TRANSCRIPT, tmp_path, FakeVision(moments=[moment(0, line_ids=[999])]))
    assert w.entries == [] and any("999" in x for x in w.warnings)


def test_mismatched_transcript_warns(video, tmp_path):
    t = copy.deepcopy(TRANSCRIPT)
    t["metadata"]["audio"]["duration_seconds"] = 600
    w = run_walkthrough(video, t, tmp_path, FakeVision(moments=[]))
    assert any("doesn't match" in x for x in w.warnings)


def test_matching_transcript_does_not_warn(video, tmp_path):
    w = run_walkthrough(video, TRANSCRIPT, tmp_path, FakeVision(moments=[]))
    assert w.warnings == [] and w.duration == pytest.approx(20, abs=0.5)
    assert w.speakers == ["Speaker 1", "Speaker 2"]


def test_steps_are_reported(video, tmp_path):
    seen = []
    fake = FakeVision(moments=[moment(0, stills=2)],
                      verdicts=[Verdict(0, False, [], 3, 4, "no"), Verdict(0, True, [0], None, None, "")])
    run_walkthrough(video, TRANSCRIPT, tmp_path, fake, report=lambda lvl, txt: seen.append((lvl, txt)))
    steps = [t for lvl, t in seen if lvl == "step"]
    assert steps == ["Finding the moments", "Grabbing 2 stills", "Checking 1 moment",
                     "Looking again at 1 moment (round 1 of 2)", "Writing up"]


def test_entries_carry_the_verbatim_quote(video, tmp_path):
    w = run_walkthrough(video, TRANSCRIPT, tmp_path, FakeVision(moments=[moment(2, line_ids=[2, 3])]))
    e = w.entries[0]
    assert e.quote == LINES[2].text + " " + LINES[3].text and e.quote_start == LINES[2].start
    assert w.summary == "summary" and e.writeup is not None


def test_same_timestamp_is_one_file(video, tmp_path):
    fake = FakeVision(moments=[moment(0, start=4, end=4), moment(1, start=4, end=4)])
    w = run_walkthrough(video, TRANSCRIPT, tmp_path, fake)
    assert w.entries[0].stills == w.entries[1].stills


@pytest.fixture(scope="module")
def still_video(tmp_path_factory) -> Path:
    """Twenty seconds of one unchanging screen."""
    path = tmp_path_factory.mktemp("still") / "still.mp4"
    _ffmpeg("-f", "lavfi", "-i", "color=c=0x3366cc:size=320x240:rate=25:duration=20",
            "-pix_fmt", "yuv420p", str(path))
    return path


def test_same_screen_at_different_times_is_shared(still_video, tmp_path):
    fake = FakeVision(moments=[moment(0, start=3, end=3), moment(1, start=9, end=9)])
    w = run_walkthrough(still_video, TRANSCRIPT, tmp_path, fake)
    a, b = w.entries[0].stills, w.entries[1].stills
    assert a and a == b
    assert len(list((tmp_path / "frames").glob("*.jpg"))) == 1


# --- the report -----------------------------------------------------------------

def _jpeg(path: Path, colour: str) -> Path:
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (320, 180), colour).save(path, "JPEG")
    return path


def _sample(tmp_path: Path):
    from utileefy.media.vision import WriteUp
    from utileefy.media.walkthrough.pipeline import Entry, Walkthrough
    a = _jpeg(tmp_path / "frames" / "frame-00h12m41.0s.jpg", "navy")
    b = _jpeg(tmp_path / "frames" / "frame-00h13m02.0s.jpg", "teal")
    m1 = Moment(1, "request", "Dana", [1], "Remember the last filter choice", 760.0, 765.0, 1)
    m2 = Moment(2, "question", "Sam", [2], "Is the export slow?", 782.0, 786.0, 1)
    m3 = Moment(3, "comment", "Dana", [3], "Nice colours", 800.0, 801.0, 1)
    entries = [
        Entry(m1, "can this filter remember my last choice?", 761.0, [a], True,
              WriteUp(1, "The Orders page with the status filter open.", "Keep the filter between visits.",
                      ["Per user or per browser?"]), ""),
        Entry(m2, "is the export slow for you?", 782.0, [b], False,
              WriteUp(2, "An export spinner.", "", []), "The picture may not match what was said."),
        Entry(m3, "nice colours", 800.0, [], False, None, "No stills: the image limit was reached before this moment."),
    ]
    return Walkthrough(entries, "Dana wants sticky filters.", ["A warning."], 1, 2, 900.0, ["Dana", "Sam"], over_cap=1)


@pytest.fixture
def sample_walkthrough(tmp_path):
    return _sample(tmp_path)


@pytest.fixture
def written(tmp_path, sample_walkthrough):
    from utileefy.media.walkthrough.report import write_reports
    files, warnings = write_reports(sample_walkthrough, "demo.mp4", tmp_path)
    assert warnings == []
    return files


def test_writes_all_four(tmp_path, written):
    assert [p.name for p in written] == ["report.md", "report.pdf", "report.docx", "moments.json"]
    assert all(p.exists() for p in written)


def test_markdown_has_quote_verbatim_and_images(tmp_path, written):
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "> can this filter remember my last choice? (12:41)" in md
    assert "](frames/frame-00h12m41.0s.jpg)" in md
    assert "# Walkthrough: demo.mp4" in md
    assert "1 request, 1 question, 0 issues, 1 comment" in md
    assert "12:41 Dana: Remember the last filter choice" in md
    assert "### 12:41 · Request · Dana" in md
    assert "**On screen**" in md and "**Being asked**" in md and "**Open questions**" in md
    assert "- Per user or per browser?" in md
    assert "*The picture may not match what was said.*" in md
    assert "1 moment has no pictures" in md
    assert str(tmp_path) not in md


def test_entry_without_stills_or_writeup_has_no_empty_headings(tmp_path, written):
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    last = md.split("### 13:20")[1]
    assert "On screen" not in last and "Being asked" not in last and "Open questions" not in last


def test_docx_embeds_the_images(tmp_path, written):
    import docx
    assert len(docx.Document(tmp_path / "report.docx").inline_shapes) == 2


def test_pdf_embeds_the_images(tmp_path, written):
    import pypdfium2
    pdf = pypdfium2.PdfDocument(tmp_path / "report.pdf")
    images = sum(len(list(page.get_objects(filter=[pypdfium2.raw.FPDF_PAGEOBJ_IMAGE]))) for page in pdf)
    assert images == 2


def test_json_round_trips(tmp_path, written):
    d = json.loads((tmp_path / "moments.json").read_text(encoding="utf-8"))
    e = d["entries"][0]
    assert d["video"] == "demo.mp4" and d["duration"] == 900.0
    assert e["quote"] == "can this filter remember my last choice?"
    assert e["type"] == "request" and e["speaker"] == "Dana" and e["time"] == "12:41"
    assert e["stills"] == ["frames/frame-00h12m41.0s.jpg"] and e["open_questions"] == ["Per user or per browser?"]
    assert d["entries"][2]["on_screen"] == "" and d["entries"][2]["stills"] == []


def test_empty_report_says_so(tmp_path):
    from utileefy.media.walkthrough.pipeline import Walkthrough
    from utileefy.media.walkthrough.report import write_reports
    write_reports(Walkthrough([], "", [], 0, 0, 60.0, []), "demo.mp4", tmp_path)
    assert "No requests, questions or comments were found" in (tmp_path / "report.md").read_text(encoding="utf-8")


def test_no_pictures_line(tmp_path, written):
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "1 moment has no pictures (the image limit was reached); it's listed below." in md


NASTY = '<img src="http://x/y.png"> & <b>hi</b> ] # - | \n next line\x01'


def test_nasty_text_is_shown_literally_and_alters_nothing(tmp_path):
    import dataclasses
    import docx
    import pypdfium2
    from utileefy.media.walkthrough.report import write_reports
    w = _sample(tmp_path)
    e = w.entries[0]
    m = dataclasses.replace(e.moment, summary=NASTY, speaker="Da]na")
    wu = dataclasses.replace(e.writeup, on_screen="# " + NASTY, open_questions=["- " + NASTY])
    w.entries[0] = dataclasses.replace(e, moment=m, quote=NASTY, writeup=wu, note=NASTY)
    w.summary = "- " + NASTY
    write_reports(w, "a <b>video</b>.mp4", tmp_path)
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "<img" not in md and "<b>" not in md and "<script" not in md
    assert "&lt;img src" in md and "- [12:41 Da\\]na:" in md
    assert "\n# " not in md.split("## Moments")[1]
    pdf = pypdfium2.PdfDocument(tmp_path / "report.pdf")
    text = "".join(p.get_textpage().get_text_range() for p in pdf)
    assert '<img src="http://x/y.png"> & <b>hi</b> ] # - | next line' in text.replace("\r\n", " ")
    images = sum(len(list(p.get_objects(filter=[pypdfium2.raw.FPDF_PAGEOBJ_IMAGE]))) for p in pdf)
    assert images == 2  # the quote's <img> was not fetched
    paras = [p.text for p in docx.Document(tmp_path / "report.docx").paragraphs]
    assert any('<img src="http://x/y.png"> & <b>hi</b> ] # - | \n next line' in t for t in paras)
    d = json.loads((tmp_path / "moments.json").read_text(encoding="utf-8"))
    assert d["entries"][0]["quote"] == NASTY


# ── the operation ─────────────────────────────────────────────────────────────

from utileefy import ops  # noqa: E402,F401
from utileefy.registry import MissingDependency, execute, get  # noqa: E402


@pytest.fixture
def transcript_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("tx") / "meeting.json"
    path.write_text(json.dumps(TRANSCRIPT), encoding="utf-8")
    return path


def run(key, inputs, out, **params):
    kind, name = key.split("/")
    op = get(kind, name)
    return execute(op, list(inputs), out, {p.name: p.default for p in op.params} | params)


def test_walkthrough_with_given_transcript_skips_transcribing(video, transcript_path, tmp_path, monkeypatch):
    from utileefy.media.transcribe import cli as tx

    def boom(*a, **k):
        raise AssertionError("transcribed")

    monkeypatch.setattr(tx, "transcribe_file", boom)
    (o,) = run("media/walkthrough", [video, transcript_path], tmp_path, vision=FakeVision(moments=[moment(0)]))
    assert o.ok, o.error
    names = {f.name for f in o.files}
    assert {"report.docx", "report.pdf", "report.md", "moments.json"} <= names
    assert any(f.parent.name == "frames" for f in o.files)
    assert set(o.data) == {"moments", "requests", "images sent", "duration"} and o.data["moments"] == 1


def test_walkthrough_needs_one_video(transcript_path, tmp_path):
    (o,) = run("media/walkthrough", [transcript_path], tmp_path, vision=FakeVision())
    assert not o.ok and "one video" in o.error


def test_walkthrough_refuses_two_videos_and_two_transcripts(video, transcript_path, tmp_path):
    (o,) = run("media/walkthrough", [video, video], tmp_path, vision=FakeVision())
    assert not o.ok and "one video" in o.error
    (o,) = run("media/walkthrough", [video, transcript_path, transcript_path], tmp_path, vision=FakeVision())
    assert not o.ok and "one transcript" in o.error


def test_walkthrough_refuses_audio_only(audio_only, transcript_path, tmp_path):
    (o,) = run("media/walkthrough", [audio_only, transcript_path], tmp_path, vision=FakeVision())
    assert not o.ok and "no video stream" in o.error


def test_walkthrough_without_a_key_stops_before_transcribing(video, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    (o,) = run("media/walkthrough", [video], tmp_path)
    assert not o.ok and "OPENAI_API_KEY" in o.error


def test_walkthrough_transcribes_under_the_lock(video, tmp_path, monkeypatch):
    from utileefy import exclusive
    from utileefy.media.transcribe import cli as tx

    held = []

    def fake_transcribe(src, json_path, txt_path, **kw):
        free = exclusive._lock.acquire(blocking=False)
        if free:
            exclusive._lock.release()
        held.append(not free)
        json_path.write_text(json.dumps(TRANSCRIPT), encoding="utf-8")
        txt_path.write_text("text", encoding="utf-8")
        assert kw["format"] == "segments"
        return TRANSCRIPT

    from utileefy.media.transcribe.util import Log

    monkeypatch.setattr(ops, "_need_transcription", lambda engine, diarize: (tx, Log))
    monkeypatch.setattr(tx, "transcribe_file", fake_transcribe)
    (o,) = run("media/walkthrough", [video], tmp_path, vision=FakeVision(moments=[moment(0)]))
    assert o.ok, o.error
    assert held == [True]
    assert not exclusive._lock.locked()  # released before the AI steps
    assert {"clip.json", "clip.txt"} <= {f.name for f in o.files}


def test_caps_are_clamped(video, transcript_path, tmp_path, monkeypatch):
    import utileefy.media.walkthrough as wt

    seen = {}
    real = wt.run_walkthrough

    def spy(*a, **k):
        seen.update(cap=k["cap"], rounds=k["rounds"])
        return real(*a, **k)

    monkeypatch.setattr(wt, "run_walkthrough", spy)
    (o,) = run("media/walkthrough", [video, transcript_path], tmp_path, vision=FakeVision(), cap=10000, rounds=9)
    assert seen == {"cap": 400, "rounds": 4}
    assert any("400" in m for m in o.messages) and any("4" in m for m in o.messages)
    (o,) = run("media/walkthrough", [video, transcript_path], tmp_path / "b", vision=FakeVision(), cap=0, rounds=-3)
    assert seen == {"cap": 1, "rounds": 0}


# --- final-review fixes -------------------------------------------------------------

import httpx2  # noqa: E402
import openai  # noqa: E402
from types import SimpleNamespace  # noqa: E402

_REQ = httpx2.Request("POST", "https://api.openai.com/v1/responses")


def _rate_limit():
    return openai.RateLimitError("Rate limit reached for sk-proj-SECRET",
                                 response=httpx2.Response(429, request=_REQ), body=None)


def _raising_client(err):
    def create(**kw):
        raise err
    return SimpleNamespace(responses=SimpleNamespace(create=create),
                           models=SimpleNamespace(retrieve=lambda model: SimpleNamespace(id=model)))


@pytest.mark.parametrize("make", [_rate_limit, lambda: openai.APIConnectionError(request=_REQ)])
def test_real_openai_errors_become_per_moment_warnings(video, tmp_path, make):
    from utileefy.media.vision import OpenAIVision

    v = OpenAIVision("sk-test", "m")
    v._client = _raising_client(make())
    v.find_moments = lambda lines, focus, budget, duration: [moment(0, 0, 2), moment(1, 4, 6)]
    w = run_walkthrough(video, TRANSCRIPT, tmp_path, v)
    assert len(w.entries) == 2
    assert sum(x.startswith("Could not check the stills") for x in w.warnings) == 2
    assert sum(x.startswith("Could not write up the moment") for x in w.warnings) == 2
    assert any(x.startswith("Could not write the summary") for x in w.warnings)
    assert not any("SECRET" in x for x in w.warnings)


def _fake_transcription(monkeypatch):
    from utileefy.media.transcribe import cli as tx
    from utileefy.media.transcribe.util import Log

    def fake_transcribe(src, json_path, txt_path, **kw):
        json_path.write_text(json.dumps(TRANSCRIPT), encoding="utf-8")
        txt_path.write_text("text", encoding="utf-8")
        return TRANSCRIPT

    monkeypatch.setattr(ops, "_need_transcription", lambda engine, diarize: (tx, Log))
    monkeypatch.setattr(tx, "transcribe_file", fake_transcribe)


def test_a_failed_find_still_hands_back_the_transcript(video, tmp_path, monkeypatch):
    from utileefy.media.vision import OpenAIVision

    _fake_transcription(monkeypatch)
    v = OpenAIVision("sk-test", "m")
    v._client = _raising_client(_rate_limit())
    (o,) = run("media/walkthrough", [video], tmp_path, vision=v)
    assert o.ok, o.error
    assert {f.name for f in o.files} == {"clip.json", "clip.txt"} and all(f.exists() for f in o.files)
    assert "find_moments" in o.data["error"] and "SECRET" not in o.data["error"]
    assert any("transcript" in m and "find_moments" in m for m in o.messages)


def test_a_failure_with_a_given_transcript_is_an_error(video, transcript_path, tmp_path):
    from utileefy.media.vision import OpenAIVision

    v = OpenAIVision("sk-test", "m")
    v._client = _raising_client(_rate_limit())
    (o,) = run("media/walkthrough", [video, transcript_path], tmp_path, vision=v)
    assert not o.ok and "find_moments" in o.error


def _stub_openai(monkeypatch, err):
    def retrieve(model):
        raise err
    client = SimpleNamespace(models=SimpleNamespace(retrieve=retrieve), responses=SimpleNamespace())
    monkeypatch.setattr(openai, "OpenAI", lambda api_key: client)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    def no_transcribing(engine, diarize):
        raise AssertionError("transcribed before checking the key")

    monkeypatch.setattr(ops, "_need_transcription", no_transcribing)


def test_a_refused_key_is_found_before_transcribing(video, tmp_path, monkeypatch):
    _stub_openai(monkeypatch, openai.AuthenticationError(
        "Incorrect API key provided: sk-proj-SECRET", response=httpx2.Response(401, request=_REQ), body=None))
    (o,) = run("media/walkthrough", [video], tmp_path)
    assert not o.ok and o.error == "The OpenAI key was refused (check the key on Settings, or OPENAI_API_KEY)"


def test_an_unknown_model_is_found_before_transcribing(video, tmp_path, monkeypatch):
    _stub_openai(monkeypatch, openai.NotFoundError(
        "The model `gpt-nope` does not exist", response=httpx2.Response(404, request=_REQ), body=None))
    (o,) = run("media/walkthrough", [video], tmp_path, model="gpt-nope")
    assert not o.ok and "gpt-nope" in o.error and "transcribed" not in o.error


def test_a_failed_pdf_keeps_the_other_reports(tmp_path, monkeypatch):
    from utileefy.media.walkthrough import report

    def boom(self, *a, **k):
        raise RuntimeError("xhtml2pdf fell over")

    monkeypatch.setattr(report.MDToPdfConverter, "convert", boom)
    files, warnings = report.write_reports(_sample(tmp_path), "demo.mp4", tmp_path)
    assert [p.name for p in files] == ["report.md", "report.docx", "moments.json"]
    assert all(p.exists() for p in files) and not (tmp_path / "report.pdf").exists()
    assert len(warnings) == 1 and "PDF" in warnings[0] and "xhtml2pdf fell over" in warnings[0]


def test_a_failed_word_file_keeps_the_other_reports(tmp_path, monkeypatch):
    from utileefy.media.walkthrough import report

    def boom(*a, **k):
        raise ValueError("docx broke")

    monkeypatch.setattr(report, "_docx", boom)
    files, warnings = report.write_reports(_sample(tmp_path), "demo.mp4", tmp_path)
    assert [p.name for p in files] == ["report.md", "report.pdf", "moments.json"]
    assert len(warnings) == 1 and "Word" in warnings[0] and "docx broke" in warnings[0]


def test_a_report_warning_reaches_the_person(video, transcript_path, tmp_path, monkeypatch):
    from utileefy.media.walkthrough import report

    def boom(self, *a, **k):
        raise RuntimeError("xhtml2pdf fell over")

    monkeypatch.setattr(report.MDToPdfConverter, "convert", boom)
    (o,) = run("media/walkthrough", [video, transcript_path], tmp_path, vision=FakeVision(moments=[moment(0)]))
    assert o.ok and any("xhtml2pdf fell over" in m for m in o.messages)
    assert "report.pdf" not in {f.name for f in o.files} and "report.md" in {f.name for f in o.files}


def test_no_pictures_line_names_each_cause(tmp_path):
    from utileefy.media.walkthrough.pipeline import NO_GRAB, Entry, Walkthrough
    from utileefy.media.walkthrough.report import write_reports

    m = Moment(1, "comment", "Dana", [1], "x", 1.0, 2.0, 1)
    grab_failed = Entry(m, "q", 1.0, [], False, None, NO_GRAB)
    w = Walkthrough([grab_failed], "", [], 1, 0, 20.0, ["Dana"], over_cap=0)
    write_reports(w, "demo.mp4", tmp_path)
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "image limit" not in md
    assert "1 moment has no pictures (the stills could not be taken or checked); it's listed below." in md


def test_no_pictures_counts_both_causes(tmp_path):
    w = _sample(tmp_path)
    from utileefy.media.walkthrough.pipeline import NO_GRAB, Entry
    from utileefy.media.walkthrough.report import write_reports
    w.entries.append(Entry(w.entries[2].moment, "q", 810.0, [], False, None, NO_GRAB))
    w.no_pictures = 2
    write_reports(w, "demo.mp4", tmp_path)
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "1 moment has no pictures (the image limit was reached)" in md
    assert "1 moment has no pictures (the stills could not be taken or checked)" in md


def test_pipeline_reports_over_cap_separately(video, tmp_path):
    fake = FakeVision(moments=[moment(i, start=i * 0.5, end=i * 0.5 + 2) for i in range(5)])
    w = run_walkthrough(video, TRANSCRIPT, tmp_path, fake, cap=3)
    assert (w.no_pictures, w.over_cap) == (2, 2)


def test_speaker_names_apply_to_a_dropped_transcript(video, transcript_path, tmp_path):
    seen = []

    def moments(lines, focus, budget, duration):
        seen.extend(ln.speaker for ln in lines)
        return [moment(0)]

    (o,) = run("media/walkthrough", [video, transcript_path], tmp_path, vision=FakeVision(moments=moments),
               speaker_names="1=Dana,2=Sam")
    assert o.ok, o.error
    assert set(seen) == {"Dana", "Sam"}
    named = [f for f in o.files if f.suffix == ".json" and f.name != "moments.json"]
    assert named and json.loads(named[0].read_text(encoding="utf-8"))["segments"][0]["speaker"] in {"Dana", "Sam"}
