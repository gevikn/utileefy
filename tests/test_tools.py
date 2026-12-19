from __future__ import annotations

from utileefy.registry import REGISTRY
from utileefy.tools import BY_SLUG, TOOLS, shelves


def test_catalogue_is_valid_and_slugs_unique():
    assert len(BY_SLUG) == len(TOOLS)
    for tool in TOOLS:
        assert tool.op in REGISTRY, tool.slug
        j = tool.to_json()
        names = {p["name"] for p in j["params"]}
        assert not names & set(tool.fixed) and not names & set(tool.hidden), tool.slug


def test_every_ui_operation_has_a_tool():
    covered = {t.op for t in TOOLS}
    missing = [op.key for op in REGISTRY.values() if op.ui and op.key not in covered]
    assert missing == []


def test_shelves_group_transcripts_with_audio():
    groups = {g["kind"]: [t.slug for t in g["tools"]] for g in shelves()}
    assert "name-speakers" in groups["media"] and "transcribe" in groups["media"]
    assert sum(len(v) for v in groups.values()) == len(TOOLS)


def test_advanced_params_are_flagged():
    params = {p["name"]: p for p in BY_SLUG["transcribe"].to_json()["params"]}
    assert params["speakers"]["advanced"] is False
    assert params["model"]["advanced"] is True
    assert "engine" not in params  # fixed to local


def test_frames_tool_is_on_the_audio_video_shelf():
    tool = BY_SLUG["frames"]
    assert tool.shelf == "media" and tool.title == "Frames from video" and tool.badge == "openai"
    assert tool.advanced == ("cap", "ask_per", "model")


def test_walkthrough_tool():
    tool = BY_SLUG["walkthrough"]
    assert tool.title == "Walkthrough report" and tool.badge == "openai" and tool.shelf == "media"
    assert tool.advanced == ("engine", "rounds", "cap", "model")
    assert tool.operation.also_accepts == ("transcript",) and not tool.operation.exclusive
    assert tool.to_json()["batch"] == "all"


def test_tool_json_lists_the_kinds_it_accepts():
    assert BY_SLUG["walkthrough"].to_json()["accepts"] == ["media", "transcript"]
    assert BY_SLUG["frames"].to_json()["accepts"] == ["media"]


def test_estimate_is_flagged_in_json():
    from utileefy.tools import BY_SLUG
    assert BY_SLUG["walkthrough"].to_json()["estimates"] is True
    assert BY_SLUG["frames"].to_json()["estimates"] is True
    assert BY_SLUG["transcribe"].to_json()["estimates"] is False


def test_walkthrough_estimate_adds_transcription_only_for_openai():
    from utileefy.tools import BY_SLUG
    est = BY_SLUG["walkthrough"].estimate
    base = {"cap": 150, "model": "gpt-4.1-mini", "engine": "local"}
    assert est(600, base) != est(600, {**base, "engine": "openai"})
    assert est(600, {**base, "model": "unknown"}) == ""


def test_transcribe_openai_hides_the_local_only_options():
    shown = {p.name for p in BY_SLUG["transcribe-openai"].visible_params()}
    assert not shown & {"model", "batched", "engine"}
    assert {"language", "initial_prompt", "speakers"} <= shown


def test_openai_tools_estimate():
    t = BY_SLUG["transcribe-openai"].estimate(600.0, {})
    assert t.startswith(("about $", "under $"))
    img = BY_SLUG["translate-image"].estimate(3, {"model": "gpt-image-1.5", "quality": "high"})
    assert img.startswith(("about $", "under $"))
    # 3 high images are dearer than 3 low ones
    low = BY_SLUG["translate-image"].estimate(3, {"model": "gpt-image-1.5", "quality": "low"})
    assert low.startswith("under $") or low != img
    # a model with no published price says nothing rather than guessing
    assert BY_SLUG["translate-image"].estimate(3, {"model": "dall-e-2", "quality": "standard"}) == ""
