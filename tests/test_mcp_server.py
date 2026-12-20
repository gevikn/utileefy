"""The MCP server: one tool per registered operation, run in-process through the SDK's client."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import anyio
import pytest

pytest.importorskip("mcp")

from mcp.client import Client  # noqa: E402
from PIL import Image  # noqa: E402

from utileefy import mcp_server, ops  # noqa: E402,F401  (ops registers the operations)
from utileefy.registry import REGISTRY  # noqa: E402

ALWAYS_PAID = {"image/translate", "media/walkthrough"}


def _png(folder: Path, name: str = "pic.png") -> Path:
    path = folder / name
    Image.new("RGB", (40, 20), "red").save(path)
    return path


def _list(allow_paid: bool = False):
    async def go():
        async with Client(mcp_server.build_server(allow_paid=allow_paid)) as client:
            return (await client.list_tools()).tools

    return anyio.run(go)


def _call(name: str, arguments: dict, allow_paid: bool = False, progress: list | None = None):
    async def on_progress(value, total, message):
        if progress is not None:
            progress.append(message)

    async def go():
        async with Client(mcp_server.build_server(allow_paid=allow_paid)) as client:
            return await client.call_tool(name, arguments, progress_callback=on_progress)

    return anyio.run(go)


def _payload(result) -> dict:
    return json.loads(result.content[0].text)


# ── which operations cost money ───────────────────────────────────────────────


def test_paid_operations_are_marked_in_the_registry():
    assert {key for key, op in REGISTRY.items() if op.paid is True} == ALWAYS_PAID
    transcribe, frames = REGISTRY["media/transcribe"], REGISTRY["media/frames"]
    assert not transcribe.is_paid({"engine": "local"})
    assert transcribe.is_paid({"engine": "openai"})
    assert not frames.is_paid({"ai": "off"})
    assert frames.is_paid({"ai": "describe"})
    assert not REGISTRY["image/convert"].is_paid({})


# ── the tool list ─────────────────────────────────────────────────────────────


def test_every_free_operation_is_a_tool_and_paid_ones_need_allow_paid():
    free = {mcp_server.tool_name(op) for key, op in REGISTRY.items() if key not in ALWAYS_PAID}
    assert {t.name for t in _list()} == free
    assert {t.name for t in _list(allow_paid=True)} == {mcp_server.tool_name(op) for op in REGISTRY.values()}


def test_tool_names_are_unique_and_valid():
    names = [mcp_server.tool_name(op) for op in REGISTRY.values()]
    assert len(names) == len(set(names))
    assert all(n.replace("_", "").isalnum() for n in names)
    assert "image_to_pdf" in names


def test_no_operation_param_clashes_with_the_common_arguments():
    for op in REGISTRY.values():
        assert not {p.name for p in op.params} & {"inputs", "output_dir", "recursive"}, op.key


def test_schema_is_built_from_the_params():
    tool = {t.name: t for t in _list()}["image_convert"]
    schema = tool.input_schema
    assert schema["required"] == ["inputs"]
    assert schema["properties"]["inputs"]["type"] == "array"
    assert schema["properties"]["to"]["enum"] == REGISTRY["image/convert"].params[0].choices
    assert schema["properties"]["to"]["default"] == "png"
    assert schema["properties"]["transparent"]["type"] == "boolean"
    assert schema["properties"]["dpi"]["type"] == "integer"
    assert schema["additionalProperties"] is False


def test_required_params_are_required():
    tool = {t.name: t for t in _list()}["media_frames"]
    assert tool.input_schema["required"] == ["inputs", "ranges"]


def test_annotations():
    tools = {t.name: t for t in _list(allow_paid=True)}
    assert tools["image_info"].annotations.read_only_hint is True
    assert tools["image_convert"].annotations.read_only_hint is False
    assert tools["image_convert"].annotations.open_world_hint is False
    assert tools["image_translate"].annotations.open_world_hint is True
    assert tools["media_frames"].annotations.open_world_hint is True


def test_descriptions_say_when_openai_is_off():
    tools = {t.name: t for t in _list()}
    assert "--allow-paid" in tools["media_frames"].description
    assert "--allow-paid" not in tools["image_convert"].description


# ── calling tools ─────────────────────────────────────────────────────────────


def test_info_returns_data(tmp_path):
    src = _png(tmp_path)
    result = _call("image_info", {"inputs": [str(src)]})
    assert not result.is_error
    outcome = _payload(result)["outcomes"][0]
    assert outcome["ok"] and outcome["input"] == "pic.png"
    assert result.structured_content == _payload(result)


def test_convert_writes_into_output_dir(tmp_path):
    src = _png(tmp_path)
    out = tmp_path / "out"
    progress: list = []
    result = _call("image_convert", {"inputs": [str(src)], "output_dir": str(out), "to": "webp", "size": "10"},
                   progress=progress)
    assert not result.is_error, result.content
    files = [Path(f) for f in _payload(result)["outcomes"][0]["files"]]
    assert files == [out / "pic.webp"] and files[0].exists()
    assert Image.open(files[0]).size == (10, 5)
    assert any("convert" in (m or "") for m in progress)


def test_default_output_dir_is_next_to_the_first_input(tmp_path):
    src = _png(tmp_path)
    result = _call("image_convert", {"inputs": [str(src)]})
    assert _payload(result)["output_dir"] == str(tmp_path / "utileefy-out")
    assert (tmp_path / "utileefy-out" / "pic.png").exists()


def test_folders_and_wrong_kinds(tmp_path):
    _png(tmp_path, "a.png")
    (tmp_path / "notes.txt").write_text("hi", encoding="utf-8")
    result = _call("image_info", {"inputs": [str(tmp_path)]})
    payload = _payload(result)
    assert [o["input"] for o in payload["outcomes"]] == ["a.png"]
    assert any("notes.txt" in n for n in payload["skipped"])


def test_nothing_to_process_is_an_error(tmp_path):
    (tmp_path / "notes.txt").write_text("hi", encoding="utf-8")
    result = _call("image_info", {"inputs": [str(tmp_path / "notes.txt")]})
    assert result.is_error
    assert "No image files" in result.content[0].text


def test_relative_paths_are_refused(tmp_path):
    result = _call("image_info", {"inputs": ["pic.png"]})
    assert result.is_error and "absolute" in result.content[0].text


def test_bad_param_value_is_an_error(tmp_path):
    src = _png(tmp_path)
    result = _call("image_convert", {"inputs": [str(src)], "to": "nope"})
    assert result.is_error


def test_unknown_tool_is_an_error():
    result = _call("image_nope", {"inputs": []})
    assert result.is_error


def test_failed_operation_is_an_error_with_the_reason(tmp_path):
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not an image")
    result = _call("image_convert", {"inputs": [str(broken)]})
    assert result.is_error
    outcome = _payload(result)["outcomes"][0]
    assert not outcome["ok"] and outcome["error"]


# ── paid runs ─────────────────────────────────────────────────────────────────


def test_paid_option_is_refused_without_allow_paid(tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"")
    result = _call("media_frames", {"inputs": [str(video)], "ranges": "0:00-0:01 n=1", "ai": "describe"})
    assert result.is_error
    assert "--allow-paid" in result.content[0].text


def test_always_paid_tool_is_refused_without_allow_paid(tmp_path):
    src = _png(tmp_path)
    result = _call("image_translate", {"inputs": [str(src)], "prompt": "x"})
    assert result.is_error


def test_runs_get_no_openai_key_without_allow_paid(monkeypatch):
    from utileefy import runctx

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-server")
    seen = {}

    def spy(*args, **kwargs):
        seen["key"] = runctx.openai_key()
        return []

    monkeypatch.setattr(mcp_server, "execute", spy)
    with mcp_server.key_for_runs(False):
        spy()
    assert seen["key"] == ""
    with mcp_server.key_for_runs(True):
        spy()
    assert seen["key"] == "sk-test-server"


# ── over real stdio ───────────────────────────────────────────────────────────


def test_cli_starts_a_stdio_server(tmp_path):
    from mcp.client.stdio import StdioServerParameters

    src = _png(tmp_path)
    params = StdioServerParameters(command=sys.executable, args=["-m", "utileefy", "mcp"])

    async def go():
        async with Client(params) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            result = await client.call_tool("image_info", {"inputs": [str(src)]})
            return names, result

    names, result = anyio.run(go)
    assert "image_convert" in names
    assert not result.is_error
