"""utileefy command line: ``utileefy <image|pdf|markdown> <operation> INPUT... [options]``.

The subcommands and their options are generated from the operation registry,
so they always match what the web UI offers.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from utileefy import __version__, ops  # noqa: F401  (importing ops registers every operation)
from utileefy.kinds import KINDS, expand, kind_of
from utileefy.registry import Operation, execute, ops_for

DEFAULT_OUT = Path("utileefy-out")

KIND_HELP = {
    "image": "Images: png jpeg gif bmp tiff ico webp heic svg",
    "pdf": "PDF documents",
    "markdown": "Markdown (.md) documents",
    "media": "Audio and video: mp3 wav m4a flac mp4 mov mkv webm …",
    "transcript": "Transcripts (the JSON `media transcribe` writes)",
}

EPILOG = """\
examples:
  utileefy image convert photos/ --to jpeg --size 1600
  utileefy image bundle logo.svg -t
  utileefy image to-pdf scans/*.heic -n receipts.pdf
  utileefy pdf to-images manual.pdf -p 1-3 -d 150
  utileefy pdf split big.pdf --every 10
  utileefy pdf merge a.pdf b.pdf c.pdf
  utileefy markdown to-pdf README.md --toc
  utileefy ops                      # list everything
  utileefy serve                    # drag-and-drop web UI
"""


def _add_param(parser: argparse.ArgumentParser, param) -> None:
    flags = [param.flag] + ([f"-{param.short}"] if param.short else [])
    help_text = param.help
    if param.type == "bool":
        parser.add_argument(*flags, dest=param.name, action=argparse.BooleanOptionalAction,
                            default=param.default, help=help_text)
        return
    kwargs: dict = {"dest": param.name, "default": param.default, "help": help_text}
    if param.type == "int":
        kwargs["type"] = int
    elif param.type == "float":
        kwargs["type"] = float
    if param.choices:
        kwargs["choices"] = param.choices
        kwargs["metavar"] = param.name.upper()
        help_text = kwargs["help"] = f"{help_text} One of: {', '.join(param.choices)}."
    if param.required:
        kwargs["required"] = True
    elif param.default is not None:
        kwargs["help"] = f"{help_text} (default: {param.default})"
    parser.add_argument(*flags, **kwargs)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="utileefy",
        description="Image, PDF and Markdown utilities. Inputs can be files or folders.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"utileefy {__version__}")
    groups = parser.add_subparsers(dest="kind", metavar="COMMAND", required=True)

    for kind in KINDS:
        kind_parser = groups.add_parser(kind, help=KIND_HELP[kind], description=KIND_HELP[kind])
        op_parsers = kind_parser.add_subparsers(dest="op", metavar="OPERATION", required=True)
        for op in ops_for(kind):
            p = op_parsers.add_parser(op.name, help=op.summary, description=op.summary)
            p.add_argument("inputs", nargs="+", type=Path, metavar="INPUT", help="Files and/or folders.")
            p.add_argument("-o", "--output-dir", type=Path, default=DEFAULT_OUT,
                           help=f"Where results go (default: ./{DEFAULT_OUT}).")
            p.add_argument("-r", "--recursive", action="store_true", help="Descend into subfolders.")
            p.add_argument("--json", action="store_true", help="Print outcomes as JSON.")
            for param in op.params:
                _add_param(p, param)
            p.set_defaults(operation=op)

    groups.add_parser("ops", help="List every operation, by file kind.")
    serve = groups.add_parser("serve", help="Start the drag-and-drop web UI on localhost.")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--host", default="127.0.0.1",
                       help="Interface to listen on (default: 127.0.0.1; the Docker image uses 0.0.0.0).")
    serve.add_argument("--no-browser", action="store_true", help="Don't open a browser tab.")
    mcp = groups.add_parser("mcp", help="Run as an MCP server over stdio, for AI assistants.")
    mcp.add_argument("--allow-paid", action="store_true",
                     help="Allow runs that call OpenAI on OPENAI_API_KEY (they cost money).")
    return parser


def _list_ops() -> None:
    for kind in KINDS:
        print(f"{kind}: {KIND_HELP[kind]}")
        for op in ops_for(kind):
            print(f"  {op.name:<11} {op.summary}")
        print()


def select_inputs(op: Operation, paths: list[Path], recursive: bool) -> tuple[list[Path], list[str]]:
    """Inputs matching the op's kind, plus human-readable skip notes."""
    chosen: list[Path] = []
    notes: list[str] = []
    for path in paths:
        if not path.exists():
            notes.append(f"✗ {path}: not found")
    for path in expand([p for p in paths if p.exists()], recursive):
        kind = kind_of(path)
        if kind in op.accepted_kinds:
            chosen.append(path)
        else:
            notes.append(f"- skipped {path}: {kind or 'unsupported'} file, not {' or '.join(op.accepted_kinds)}")
    return chosen, notes


def _print_data(data) -> None:
    def scalar(v) -> bool:
        return not isinstance(v, (dict, list)) or (isinstance(v, list) and all(scalar(x) for x in v))

    if isinstance(data, dict) and all(scalar(v) for v in data.values()):
        width = max((len(k) for k in data), default=0)
        for key, value in data.items():
            shown = " x ".join(map(str, value)) if isinstance(value, list) else value
            print(f"    {key:<{width}}  {shown}")
    else:
        for line in json.dumps(data, indent=2, default=str).splitlines():
            print(f"    {line}")


def run_operation(args: argparse.Namespace) -> int:
    op: Operation = args.operation
    inputs, notes = select_inputs(op, args.inputs, args.recursive)
    missing = any(n.startswith("✗") for n in notes)
    params = {p.name: getattr(args, p.name) for p in op.params}

    if not inputs:
        for note in notes:
            print(note, file=sys.stderr)
        print(f"No {op.kind} files to process.", file=sys.stderr)
        return 1

    outcomes = execute(op, inputs, args.output_dir, params)

    if args.json:
        print(json.dumps([
            {**o.__dict__, "files": [str(f) for f in o.files]} for o in outcomes
        ], indent=2, default=str))
    else:
        for note in notes:
            print(note, file=sys.stderr)
        for o in outcomes:
            label = o.input or f"{len(inputs)} files"
            if not o.ok:
                print(f"✗ {label}: {o.error}", file=sys.stderr)
                continue
            print(f"✓ {label}")
            for note in o.messages:
                print(f"    note: {note}")
            for f in o.files:
                print(f"    → {f}")
            if o.data is not None:
                _print_data(o.data)
    return 1 if missing or any(not o.ok for o in outcomes) else 0


def _serve(port: int, open_browser: bool, host: str) -> int:
    try:
        from utileefy.web.server import serve
    except ImportError as err:
        print(f"The web UI needs Django: uv sync --extra web  ({err})", file=sys.stderr)
        return 1
    serve(port=port, open_browser=open_browser, host=host)
    return 0


def _mcp(allow_paid: bool) -> int:
    try:
        from utileefy.mcp_server import serve
    except ImportError as err:
        print(f"The MCP server needs the mcp extra: uv sync --extra mcp  ({err})", file=sys.stderr)
        return 1
    serve(allow_paid=allow_paid)
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # Consoles get Unicode natively; pipes and files would otherwise use
        # the legacy ANSI code page and choke on the ✓/✗/→ markers.
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    if args.kind == "ops":
        _list_ops()
        return 0
    if args.kind == "serve":
        return _serve(args.port, not args.no_browser, args.host)
    if args.kind == "mcp":
        return _mcp(args.allow_paid)
    return run_operation(args)


if __name__ == "__main__":
    raise SystemExit(main())
