"""utileefy as an MCP server: one tool per registered operation, over stdio.

The tools are generated from the same registry as the CLI and the web UI, so a
new operation shows up here without any change. Each tool takes absolute paths
of local files or folders (``inputs``), an optional ``output_dir`` and
``recursive``, plus the operation's own parameters; it returns what the run
produced (files, data, notes, errors) as JSON.

Runs that would call OpenAI cost money on the user's key, so they are off
unless the server is started with ``--allow-paid``: operations that always
call it are not listed, and the paid options of the others are refused. As a
backstop, runs then see no OpenAI key at all.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import anyio
import anyio.from_thread
import anyio.lowlevel
import anyio.to_thread
import mcp_types as types
from mcp.server.lowlevel import Server

from utileefy import __version__, exclusive, ops, runctx  # noqa: F401  (ops registers the operations)
from utileefy.cli import select_inputs
from utileefy.registry import REGISTRY, Operation, execute

OUTPUT_FOLDER = "utileefy-out"
PAID_OFF = "Calling OpenAI is off on this server; start it with --allow-paid to allow it (it costs money on your key)."

_JSON_TYPES = {"str": "string", "text": "string", "int": "integer", "float": "number", "bool": "boolean",
               "choice": "string"}

INSTRUCTIONS = (
    "File utilities that run on this machine: images, PDFs, Markdown, audio/video and transcripts. "
    "Pass absolute paths of files or folders in `inputs`. Results are written to `output_dir`, by default a "
    f"`{OUTPUT_FOLDER}` folder next to the first input, and each tool returns the paths it wrote."
)


def tool_name(op: Operation) -> str:
    return f"{op.kind}_{op.name}".replace("-", "_")


def input_schema(op: Operation) -> dict[str, Any]:
    kinds = " or ".join(op.accepted_kinds)
    properties: dict[str, Any] = {
        "inputs": {
            "type": "array", "items": {"type": "string"}, "minItems": op.min_inputs,
            "description": f"Absolute paths of {kinds} files, or of folders holding them.",
        },
        "output_dir": {
            "type": "string",
            "description": f"Absolute path of the folder for the results (default: {OUTPUT_FOLDER} next to the "
                           "first input).",
        },
        "recursive": {"type": "boolean", "default": False, "description": "Also take files from subfolders."},
    }
    required = ["inputs"]
    for param in op.params:
        prop: dict[str, Any] = {"type": _JSON_TYPES[param.type], "description": param.help}
        if param.choices:
            prop["enum"] = list(param.choices)
        if param.default is not None:
            prop["default"] = param.default
        properties[param.name] = prop
        if param.required:
            required.append(param.name)
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def _description(op: Operation, allow_paid: bool) -> str:
    text = f"{op.summary}. Takes {' or '.join(op.accepted_kinds)} files."
    if op.batch == "all":
        text += " All inputs are handled together in one run."
    if op.paid is True:
        text += " Calls OpenAI on your key, which costs money."
    elif op.paid:
        text += " Some options call OpenAI on your key, which costs money."
        if not allow_paid:
            text += " " + PAID_OFF
    return text


def _tool(op: Operation, allow_paid: bool) -> types.Tool:
    return types.Tool(
        name=tool_name(op),
        title=f"{op.kind} {op.name}",
        description=_description(op, allow_paid),
        input_schema=input_schema(op),
        annotations=types.ToolAnnotations(
            read_only_hint=op.name == "info",
            destructive_hint=False,  # results go to new files; inputs are never changed
            idempotent_hint=False,
            open_world_hint=op.paid is not False,
        ),
    )


@contextmanager
def key_for_runs(allow_paid: bool) -> Iterator[None]:
    """The OpenAI key runs may use: the environment's, or none at all."""
    with runctx.use_key(None if allow_paid else ""):
        yield


class _Refused(Exception):
    pass


def _absolute(raw: Any, what: str) -> Path:
    if not isinstance(raw, str) or not raw:
        raise _Refused(f"{what} must be a path")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise _Refused(f"{what} must be an absolute path: {raw}")
    return path


def _error(text: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=True)


def _prepare(op: Operation, arguments: dict[str, Any], allow_paid: bool):
    args = dict(arguments)
    raw_inputs = args.pop("inputs", None)
    raw_out = args.pop("output_dir", None)
    recursive = bool(args.pop("recursive", False))
    known = {p.name for p in op.params}
    unknown = sorted(set(args) - known)
    if unknown:
        raise _Refused(f"Unknown argument(s): {', '.join(unknown)}")
    try:
        params = {p.name: p.coerce(args.get(p.name)) for p in op.params}
    except (TypeError, ValueError) as err:
        raise _Refused(str(err)) from None
    if op.is_paid(params) and not allow_paid:
        raise _Refused(PAID_OFF)
    if not isinstance(raw_inputs, list) or not raw_inputs:
        raise _Refused("inputs must be a list of absolute paths")
    paths = [_absolute(raw, "each input") for raw in raw_inputs]
    inputs, notes = select_inputs(op, paths, recursive)
    if not inputs:
        raise _Refused("\n".join([*notes, f"No {op.kind} files to process."]))
    out_dir = _absolute(raw_out, "output_dir") if raw_out else inputs[0].parent / OUTPUT_FOLDER
    return inputs, notes, out_dir, params


def _run(op: Operation, inputs: list[Path], out_dir: Path, params: dict[str, Any], allow_paid: bool,
         reporter) -> list:
    with key_for_runs(allow_paid):
        if op.exclusive:
            with exclusive.turn(op.name, reporter):
                return execute(op, inputs, out_dir, params, reporter=reporter)
        return execute(op, inputs, out_dir, params, reporter=reporter)


def build_server(allow_paid: bool = False) -> Server:
    ops_by_tool = {tool_name(op): op for op in REGISTRY.values() if allow_paid or op.paid is not True}

    async def list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=[_tool(op, allow_paid) for op in ops_by_tool.values()])

    async def call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        op = ops_by_tool.get(params.name)
        if op is None:
            return _error(f"No tool named {params.name}")
        try:
            inputs, notes, out_dir, values = _prepare(op, params.arguments or {}, allow_paid)
        except _Refused as err:
            return _error(str(err))

        token = anyio.lowlevel.current_token()
        steps = 0

        def reporter(level: str, text: str) -> None:
            # Engines report from their own threads too, so go through the loop's token.
            nonlocal steps
            steps += 1
            try:
                anyio.from_thread.run(ctx.session.report_progress, steps, None, f"{level}: {text}", token=token)
            except Exception:
                pass  # progress must never break a run

        outcomes = await anyio.to_thread.run_sync(_run, op, inputs, out_dir, values, allow_paid, reporter)
        payload = {
            "output_dir": str(out_dir),
            "outcomes": [
                {"input": o.input, "ok": o.ok, "files": [str(f) for f in o.files], "data": o.data,
                 "messages": o.messages, "error": runctx.redact(o.error) if o.error else None}
                for o in outcomes
            ],
            "skipped": notes,
        }
        payload = json.loads(json.dumps(payload, default=str))  # dates, paths… as plain JSON
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(payload, indent=2))],
            structured_content=payload,
            is_error=not any(o.ok for o in outcomes),
        )

    return Server("utileefy", version=__version__, instructions=INSTRUCTIONS,
                  on_list_tools=list_tools, on_call_tool=call_tool)


def serve(allow_paid: bool = False) -> None:
    from mcp.server.stdio import stdio_server

    server = build_server(allow_paid)

    async def main() -> None:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    anyio.run(main)
