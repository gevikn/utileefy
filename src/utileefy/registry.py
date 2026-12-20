"""The operation registry: the one list both the CLI and the web UI are built from.

An Operation says which kind of file it accepts, what parameters it takes and
how to run it. ``execute`` runs it over a batch of inputs, turning each failure
into an Outcome instead of aborting the batch.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from utileefy import progress


class MissingDependency(RuntimeError):
    """An optional library, binary or API key an operation needs is absent."""


@dataclass
class Param:
    name: str
    type: str = "str"  # str | text | int | float | bool | choice
    default: Any = None
    help: str = ""
    choices: list[str] | None = None
    required: bool = False
    short: str | None = None  # CLI short flag letter, e.g. "s" -> -s

    @property
    def flag(self) -> str:
        return "--" + self.name.replace("_", "-")

    def coerce(self, raw: Any) -> Any:
        """Turn a raw (usually string, from a web form) value into this param's type."""
        if raw is None or raw == "":
            if self.required:
                raise ValueError(f"{self.flag} is required")
            return self.default
        if self.type == "bool":
            if isinstance(raw, bool):
                return raw
            return str(raw).strip().lower() in {"1", "true", "on", "yes"}
        if self.type == "int":
            return int(raw)
        if self.type == "float":
            return float(raw)
        if self.type == "choice":
            value = str(raw)
            if self.choices and value not in self.choices:
                raise ValueError(f"{self.flag} must be one of: {', '.join(self.choices)}")
            return value
        return str(raw)

    def to_json(self) -> dict:
        return {
            "name": self.name,
            "type": self.type,
            "default": self.default,
            "help": self.help,
            "choices": self.choices,
            "required": self.required,
        }


@dataclass
class Result:
    """What one run of an operation produced."""

    files: list[Path] = field(default_factory=list)
    data: Any = None
    messages: list[str] = field(default_factory=list)


@dataclass
class Operation:
    kind: str
    name: str
    summary: str
    func: Callable[..., Result]
    params: list[Param] = field(default_factory=list)
    # "each": func(input: Path, out_dir, **params) once per input.
    # "all":  func(inputs: list[Path], out_dir, **params) once for the batch.
    batch: str = "each"
    min_inputs: int = 1
    # False hides the operation from the web UI (e.g. "info", which the UI
    # shows on every dropped file anyway).
    ui: bool = True
    # True: at most one run of any exclusive operation at a time (the web UI
    # queues the rest). For heavy ones such as transcription, which loads a
    # multi-GB model onto the GPU per run.
    exclusive: bool = False
    # Kinds besides ``kind`` the operation takes as inputs (a video plus its transcript).
    also_accepts: tuple[str, ...] = ()
    # Whether a run calls a paid API (OpenAI) on the user's key: True for every
    # run, or a test on the run's coerced params for operations where only some
    # options do (engine=openai, ai=describe).
    paid: bool | Callable[[dict[str, Any]], bool] = False

    def is_paid(self, params: dict[str, Any]) -> bool:
        return bool(self.paid(params)) if callable(self.paid) else bool(self.paid)

    @property
    def accepted_kinds(self) -> tuple[str, ...]:
        return (self.kind, *self.also_accepts)

    @property
    def key(self) -> str:
        return f"{self.kind}/{self.name}"

    def to_json(self) -> dict:
        return {
            "kind": self.kind,
            "name": self.name,
            "summary": self.summary,
            "batch": self.batch,
            "min_inputs": self.min_inputs,
            "ui": self.ui,
            "params": [p.to_json() for p in self.params],
        }


@dataclass
class Outcome:
    input: str | None  # None for batch="all" operations
    ok: bool
    files: list[Path] = field(default_factory=list)
    data: Any = None
    messages: list[str] = field(default_factory=list)
    error: str | None = None


REGISTRY: dict[str, Operation] = {}


def operation(
    kind: str,
    name: str,
    summary: str,
    params: list[Param] | None = None,
    batch: str = "each",
    min_inputs: int = 1,
    ui: bool = True,
    exclusive: bool = False,
    also_accepts: tuple[str, ...] = (),
    paid: bool | Callable[[dict[str, Any]], bool] = False,
) -> Callable[[Callable[..., Result]], Callable[..., Result]]:
    """Decorator registering *func* as the ``kind name`` operation."""

    def register(func: Callable[..., Result]) -> Callable[..., Result]:
        op = Operation(kind, name, summary, func, list(params or []), batch, min_inputs, ui, exclusive, also_accepts,
                       paid)
        if op.key in REGISTRY:
            raise ValueError(f"Operation {op.key} registered twice")
        REGISTRY[op.key] = op
        return func

    return register


def get(kind: str, name: str) -> Operation:
    try:
        return REGISTRY[f"{kind}/{name}"]
    except KeyError:
        raise KeyError(f"No operation '{kind} {name}'") from None


def ops_for(kind: str) -> list[Operation]:
    return [op for op in REGISTRY.values() if op.kind == kind]


def _run_one(call: Callable[[], Result], label: str | None) -> Outcome:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            result = call()
        except (Exception, SystemExit) as err:  # engines raise SystemExit for missing cairosvg
            message = str(err) or err.__class__.__name__
            return Outcome(label, False, error=message)
    notes = [str(w.message) for w in caught if not issubclass(w.category, DeprecationWarning)]
    return Outcome(label, True, result.files, result.data, notes + result.messages)


def execute(
    op: Operation,
    inputs: list[Path],
    out_dir: Path,
    params: dict[str, Any],
    reporter: progress.Reporter | None = None,
) -> list[Outcome]:
    """Run *op* over *inputs*, writing into *out_dir*. Never raises for a bad input.

    *reporter* receives progress messages (see utileefy.progress).
    """
    if len(inputs) < op.min_inputs:
        plural = "s" if op.min_inputs > 1 else ""
        return [Outcome(None, False, error=f"{op.kind} {op.name} needs at least {op.min_inputs} file{plural}")]
    out_dir.mkdir(parents=True, exist_ok=True)
    with progress.reporting(reporter):
        if op.batch == "all":
            progress.report("step", f"{op.name}: {len(inputs)} file{'s' if len(inputs) != 1 else ''}")
            return [_run_one(lambda: op.func(list(inputs), out_dir, **params), None)]
        outcomes = []
        for n, p in enumerate(inputs, 1):
            progress.report("step", f"{op.name} {p.name}" + (f" ({n}/{len(inputs)})" if len(inputs) > 1 else ""))
            outcomes.append(_run_one(lambda p=p: op.func(p, out_dir, **params), p.name))
        return outcomes
