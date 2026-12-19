import json
from types import SimpleNamespace

import pytest

from utileefy.media.vision import Line, Moment, OpenAIVision, Verdict, render_lines
from utileefy.registry import MissingDependency


class FakeResponses:
    """Stands in for client.responses: records each request, replies from a queue."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, SimpleNamespace):
            return reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return SimpleNamespace(output_text=text)


def vision_with(*replies) -> tuple[OpenAIVision, FakeResponses]:
    v = OpenAIVision("sk-test", "m")
    fake = FakeResponses(*replies)
    v._client = SimpleNamespace(responses=fake)
    return v, fake


def lines(n=3):
    return [Line(i, i * 10.0, i * 10.0 + 5, "Dana", f"line {i}") for i in range(n)]


def raw_moment(**over):
    m = {"type": "request", "line_ids": [1], "summary": "move the button",
         "start": 9.0, "end": 14.0, "stills": 2}
    m.update(over)
    return m


def test_no_key_is_a_missing_dependency():
    with pytest.raises(MissingDependency, match="OpenAI key"):
        OpenAIVision("", "m")


def test_lines_are_rendered_with_ids_for_the_model():
    assert render_lines([Line(7, 65.0, 68.2, "Dana", "can this filter remember?")]) == \
        "[7] 01:05 Dana: can this filter remember?"


def test_long_times_render_with_hours():
    assert render_lines([Line(1, 3725.0, 3726.0, "A", "x")]) == "[1] 1:02:05 A: x"


def test_find_moments_parses_and_drops_bad_ids():
    v, _ = vision_with({"moments": [raw_moment(), raw_moment(line_ids=[999], summary="made up")]})
    got = v.find_moments(lines(), "", budget=10, duration=60.0)
    assert len(got) == 1
    m = got[0]
    assert isinstance(m, Moment)
    assert m.line_ids == [1] and m.type == "request" and m.summary == "move the button"
    assert m.speaker == "Dana"  # from the transcript, not the model


def test_find_moments_drops_unknown_types():
    v, _ = vision_with({"moments": [raw_moment(type="praise"), raw_moment(type="question")]})
    got = v.find_moments(lines(), "", budget=10, duration=60.0)
    assert [m.type for m in got] == ["question"]


def test_ranges_are_clamped_to_the_video():
    v, _ = vision_with({"moments": [raw_moment(start=-3, end=9999, stills=0)]})
    (m,) = v.find_moments(lines(), "", budget=10, duration=60.0)
    assert (m.start, m.end) == (0.0, 60.0)
    assert m.stills == 1


def test_a_backwards_range_is_swapped():
    v, _ = vision_with({"moments": [raw_moment(start=30, end=20)]})
    (m,) = v.find_moments(lines(), "", budget=10, duration=60.0)
    assert (m.start, m.end) == (20.0, 30.0)


def test_stills_are_held_to_the_budget_with_one_each():
    v, _ = vision_with({"moments": [raw_moment(line_ids=[0], stills=5),
                                    raw_moment(line_ids=[1], stills=5),
                                    raw_moment(line_ids=[2], stills=5)]})
    got = v.find_moments(lines(), "", budget=4, duration=60.0)
    assert sum(m.stills for m in got) == 4
    assert all(m.stills >= 1 for m in got)


def test_moments_are_numbered_in_video_order():
    v, _ = vision_with({"moments": [raw_moment(line_ids=[2], start=40, end=45),
                                    raw_moment(line_ids=[0], start=1, end=2)]})
    got = v.find_moments(lines(), "", budget=10, duration=60.0)
    assert [m.id for m in got] == [1, 2]
    assert [m.line_ids for m in got] == [[0], [2]]


def test_the_transcript_is_sent_with_ids_and_a_schema():
    v, fake = vision_with({"moments": []})
    v.find_moments(lines(), "the filters", budget=10, duration=60.0)
    req = fake.calls[0]
    assert req["model"] == "m"
    assert req["text"]["format"]["type"] == "json_schema"
    sent = json.dumps(req["input"])
    assert "[1] 00:10 Dana: line 1" in sent and "the filters" in sent


def test_a_long_transcript_is_chunked_and_overlap_duplicates_merged():
    many = [Line(i, float(i), i + 0.5, "Dana", f"l{i}") for i in range(2500)]
    # both chunks see line 1450 (the overlap) and report it
    first = {"moments": [raw_moment(line_ids=[1450], start=1450, end=1451)]}
    second = {"moments": [raw_moment(line_ids=[1450], start=1449, end=1452),
                          raw_moment(line_ids=[2000], start=2000, end=2001)]}
    v, fake = vision_with(first, second)
    got = v.find_moments(many, "", budget=20, duration=2600.0)
    assert len(fake.calls) == 2
    first_sent = json.dumps(fake.calls[0]["input"])
    second_sent = json.dumps(fake.calls[1]["input"])
    assert "[1499] " in first_sent and "[1500] " not in first_sent
    assert "[1400] " in second_sent and "[1399] " not in second_sent
    assert [m.line_ids for m in got] == [[1450], [2000]]
    assert (got[0].start, got[0].end) == (1449.0, 1452.0)


def test_check_keeps_only_real_still_indexes():
    v, _ = vision_with({"ok": True, "keep": [0, 1, 7], "start": None, "end": None, "reason": "shows it"})
    m = Moment(1, "request", "Dana", [1], "s", 9.0, 14.0, 2)
    verdict = v.check(m, "line 1", [b"a", b"b"])
    assert verdict == Verdict(1, True, [0, 1], None, None, "shows it")


def test_check_fixes_a_backwards_retry_range():
    v, fake = vision_with({"ok": False, "keep": [], "start": 20, "end": -5, "reason": "menu closed"})
    m = Moment(3, "issue", "Dana", [1], "s", 9.0, 14.0, 2)
    verdict = v.check(m, "line 1", [b"a"])
    assert (verdict.ok, verdict.start, verdict.end) == (False, 0.0, 20.0)
    images = [c for c in fake.calls[0]["input"][0]["content"] if c["type"] == "input_image"]
    assert images[0]["image_url"].startswith("data:image/jpeg;base64,")


def test_write_up_parses():
    v, _ = vision_with({"on_screen": "A filter bar", "asked": "Remember it", "open_questions": ["Which one?"]})
    m = Moment(2, "request", "Dana", [1], "s", 9.0, 14.0, 1)
    w = v.write_up(m, "line 1", [b"a"], "")
    assert (w.moment_id, w.on_screen, w.asked, w.open_questions) == (2, "A filter bar", "Remember it", ["Which one?"])


def test_ask_answers_each_image():
    v, fake = vision_with("one", "two")
    assert v.ask([b"a", b"b"], "What is this?") == ["one", "two"]
    assert len(fake.calls) == 2


def test_ask_across_is_one_call():
    v, fake = vision_with("both")
    assert v.ask_across([b"a", b"b"], "Compare") == "both"
    images = [c for c in fake.calls[0]["input"][0]["content"] if c["type"] == "input_image"]
    assert len(images) == 2


def test_two_moments_on_one_line_in_one_chunk_both_survive():
    v, _ = vision_with({"moments": [raw_moment(type="request", summary="move it"),
                                    raw_moment(type="issue", summary="it overlaps")]})
    got = v.find_moments(lines(), "", budget=10, duration=60.0)
    assert sorted((m.type, m.summary) for m in got) == [("issue", "it overlaps"), ("request", "move it")]


def test_overlap_merging_is_transitive():
    many = [Line(i, float(i), i + 0.5, "Dana", f"l{i}") for i in range(2500)]
    first = {"moments": [raw_moment(line_ids=[1450], start=1450, end=1451),
                         raw_moment(line_ids=[1460], start=1460, end=1461)]}
    second = {"moments": [raw_moment(line_ids=[1450, 1460], start=1450, end=1461)]}
    v, _ = vision_with(first, second)
    got = v.find_moments(many, "", budget=20, duration=2600.0)
    assert [m.line_ids for m in got] == [[1450, 1460]]


def test_overlap_moments_of_different_types_are_kept_apart():
    many = [Line(i, float(i), i + 0.5, "Dana", f"l{i}") for i in range(2500)]
    first = {"moments": [raw_moment(type="request", line_ids=[1450])]}
    second = {"moments": [raw_moment(type="question", line_ids=[1450])]}
    v, _ = vision_with(first, second)
    got = v.find_moments(many, "", budget=20, duration=2600.0)
    assert sorted(m.type for m in got) == ["question", "request"]


def test_a_cut_off_answer_names_the_call():
    v, _ = vision_with(SimpleNamespace(status="incomplete", output=[], output_text='{"moments": [{"ty'))
    with pytest.raises(RuntimeError, match="find_moments: the model's answer was cut off"):
        v.find_moments(lines(), "", budget=10, duration=60.0)


def test_a_refusal_names_the_call():
    refusal = SimpleNamespace(content=[SimpleNamespace(type="refusal", refusal="no")])
    v, _ = vision_with(SimpleNamespace(status="completed", output=[refusal], output_text=""))
    m = Moment(1, "request", "Dana", [1], "s", 9.0, 14.0, 1)
    with pytest.raises(RuntimeError, match="check: the model refused"):
        v.check(m, "line 1", [b"a"])


def test_an_empty_answer_names_the_call():
    v, _ = vision_with("")
    with pytest.raises(RuntimeError, match="ask: the model returned nothing"):
        v.ask([b"a"], "What?")


def test_non_integer_ids_are_skipped_not_fatal():
    v, _ = vision_with({"moments": [raw_moment(line_ids=[1, "x", 1.5])]})
    (m,) = v.find_moments(lines(), "", budget=10, duration=60.0)
    assert m.line_ids == [1]


# --- real SDK errors, store=False, preflight, prompts --------------------------------

import httpx2  # noqa: E402
import openai  # noqa: E402

_REQ = httpx2.Request("POST", "https://api.openai.com/v1/responses")


def _status(cls, code, message="Incorrect API key provided: sk-proj-SECRET"):
    return cls(message, response=httpx2.Response(code, request=_REQ), body=None)


@pytest.mark.parametrize("err, words", [
    (lambda: _status(openai.RateLimitError, 429, "Rate limit reached for sk-proj-SECRET"), "rate"),
    (lambda: openai.APIConnectionError(request=_REQ), "reach OpenAI"),
    (lambda: openai.APITimeoutError(request=_REQ), "reach OpenAI"),
    (lambda: _status(openai.AuthenticationError, 401), "key was refused"),
    (lambda: _status(openai.BadRequestError, 400, "Invalid image for sk-proj-SECRET"), "400"),
    (lambda: _status(openai.NotFoundError, 404, "The model `m` does not exist"), "404"),
])
def test_sdk_errors_become_runtime_errors_naming_the_call_without_the_key(err, words):
    v, _ = vision_with(err())
    with pytest.raises(RuntimeError, match=f"^ask: .*{words}") as caught:
        v.ask([b"a"], "What?")
    assert "SECRET" not in str(caught.value) and "sk-" not in str(caught.value)


def test_responses_are_not_stored():
    v, fake = vision_with("one")
    v.ask([b"a"], "What?")
    assert fake.calls[0]["store"] is False


def test_check_prompt_asks_for_still_numbers_not_a_count():
    v, fake = vision_with({"ok": True, "keep": [0], "start": None, "end": None, "reason": ""})
    v.check(Moment(1, "request", "Dana", [1], "s", 9.0, 14.0, 2), "line 1", [b"a", b"b"])
    prompt = fake.calls[0]["input"][0]["content"][0]["text"]
    assert "one to three of them, by their numbers" in prompt and "(1 to 3)" not in prompt


def test_write_up_says_when_the_words_were_said_not_the_look_range():
    v, fake = vision_with({"on_screen": "x", "asked": "y", "open_questions": []})
    v.write_up(Moment(2, "request", "Dana", [1], "s", 9.0, 14.0, 1), "line 1", [b"a"], "", said_at=11.5)
    prompt = fake.calls[0]["input"][0]["content"][0]["text"]
    assert "at 11.5s" in prompt and "9.0s" not in prompt


class _Models:
    def __init__(self, err=None):
        self.err, self.asked = err, []

    def retrieve(self, model):
        self.asked.append(model)
        if self.err:
            raise self.err
        return SimpleNamespace(id=model)


def _with_models(err=None):
    v = OpenAIVision("sk-test", "gpt-x")
    models = _Models(err)
    v._client = SimpleNamespace(models=models, responses=FakeResponses())
    return v, models


def test_preflight_checks_the_model_once():
    v, models = _with_models()
    v.preflight()
    assert models.asked == ["gpt-x"]


def test_preflight_bad_key_is_a_missing_dependency():
    v, _ = _with_models(_status(openai.AuthenticationError, 401))
    with pytest.raises(MissingDependency, match=r"The OpenAI key was refused \(check the key on Settings, or OPENAI_API_KEY\)") as caught:
        v.preflight()
    assert "SECRET" not in str(caught.value)


def test_preflight_unknown_model_names_it():
    v, _ = _with_models(_status(openai.NotFoundError, 404, "The model `gpt-x` does not exist"))
    with pytest.raises(ValueError, match="gpt-x"):
        v.preflight()


def test_missing_openai_package_says_how_to_install_it(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "openai", None)
    with pytest.raises(MissingDependency, match="AI features need the openai package: uv sync --extra transcribe"):
        OpenAIVision("sk-test", "m")
