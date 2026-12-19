"""Background runs for the web UI: start an operation in a thread, poll its progress.

A transcription can take minutes, so ``POST /api/run`` returns straight away
and the page polls ``GET /api/runs/<job>``, which reports the log lines the
operation emitted (utileefy.progress) and, once finished, the same result
payload a blocking run returns.

State lives in memory: restarting the server forgets runs (their files stay in
the job folder until swept).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from django import db

from utileefy import exclusive, runctx
from utileefy.accounts import usage
from utileefy.registry import Operation, execute
from utileefy.web import history

MAX_LOG_LINES = 200


@dataclass
class Run:
    job: str
    op: str
    user: str | None = None  # who started it, when sign-in is configured
    state: str = "queued"  # queued | running | done | failed
    log: list[dict] = field(default_factory=list)
    progress: str | None = None  # latest in-place progress line (e.g. "  42.0%")
    result: dict | None = None
    error: str | None = None
    started: float = field(default_factory=time.time)
    finished: float | None = None
    done: threading.Event = field(default_factory=threading.Event)

    def report(self, level: str, text: str) -> None:
        text = runctx.redact(text)  # a key-shaped token never reaches the page or the record
        if level == "progress":
            self.progress = text
            return
        self.progress = None
        self.log.append({"level": level, "text": text, "t": round(time.time() - self.started, 1)})
        del self.log[:-MAX_LOG_LINES]

    def to_json(self, since: int = 0) -> dict:
        return {
            "job": self.job,
            "op": self.op,
            "user": self.user,
            "state": self.state,
            "elapsed": round((self.finished or time.time()) - self.started, 1),
            "log": self.log[since:],
            "log_size": len(self.log),
            "progress": self.progress,
            "result": self.result,
            "error": self.error,
        }


_runs: dict[str, Run] = {}
_runs_lock = threading.Lock()


def get(job: str) -> Run | None:
    with _runs_lock:
        return _runs.get(job)


def start(
    job: str,
    op: Operation,
    inputs: list[Path],
    out_dir: Path,
    params: dict[str, Any],
    finish: Callable[[list], dict],
    user: str | None = None,
    tool: str = "",
    key: str | None = None,
) -> Run:
    """Run *op* in a thread; *finish(outcomes)* builds the result payload.

    *key* is the OpenAI key this run may use (runctx): None for the server's
    (the admin), the person's own key, or "" for a member's run that needs
    none. It lives only in this call and the run thread's context, which ends
    with the run; it is never written to the run's record.
    """
    run = Run(job, op.key, user=user)
    with _runs_lock:
        _runs[job] = run
    # The in-memory Run answers polling; the record is what survives a restart.
    history.started(job, op=op.key, user=user, inputs=[p.name for p in inputs],
                    params=params, title=op.name, tool=tool, own_key=bool(key))

    def work() -> None:
        meter = None
        try:
            meter = usage.Meter()
        except Exception:
            pass
        try:
            # Set here, in the run's own thread: context variables do not cross threads.
            with runctx.use_key(key):
                # Exclusive operations (transcription) take turns; see Operation.exclusive.
                if op.exclusive:
                    with exclusive.turn(op.name, run.report):
                        run.state = "running"
                        outcomes = execute(op, inputs, out_dir, params, reporter=run.report)
                else:
                    run.state = "running"
                    outcomes = execute(op, inputs, out_dir, params, reporter=run.report)
            run.result = finish(outcomes)
            run.state = "done"
        except BaseException as err:  # never let a thread die silently
            run.error = runctx.redact(str(err)) or err.__class__.__name__
            run.state = "failed"
        finally:
            run.finished = time.time()
            run.progress = None
            try:
                duration, cpu, peak = meter.stop() if meter else (time.time() - run.started, None, None)
                usage.finished(job, run.state, duration, cpu, peak, usage.folder_bytes(out_dir.parent))
            except Exception:
                pass  # measuring must never break a run
            finally:
                db.connection.close()  # this thread's own connection
            history.finished(job, state=run.state, error=run.error, log=run.log)
            run.done.set()

    threading.Thread(target=work, name=f"utileefy-run-{job[:8]}", daemon=True).start()
    return run
