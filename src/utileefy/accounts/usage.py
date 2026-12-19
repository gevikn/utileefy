"""Run records: one row per run, with what it cost the box."""

from __future__ import annotations

import logging
import time
import uuid

from django.utils import timezone

from utileefy.accounts import audit
from utileefy.accounts.models import Person, RunRecord

logger = logging.getLogger(__name__)


def started(job: str, person: Person | None, tool_slug: str, op_key: str, own_key: bool) -> RunRecord:
    rec = RunRecord.objects.create(job=job, person=person, email=person.email if person else "",
                                   tool=tool_slug, op=op_key, started=timezone.now(),
                                   state="running", own_key=own_key)
    audit.record(None, audit.RUN_STARTED, actor_email=rec.email, target=tool_slug or op_key)
    return rec


def finished(job: str, state: str, duration_s: float | None, cpu_s: float | None,
             peak_mb: float | None, disk_bytes: int | None) -> None:
    for attempt in (1, 2):  # the database can be briefly busy; one retry, then say so
        try:
            RunRecord.objects.filter(job=job).update(state=state, duration_s=duration_s, cpu_s=cpu_s,
                                                     peak_mb=peak_mb, disk_bytes=disk_bytes)
            return
        except Exception as err:
            if attempt == 1:
                time.sleep(0.5)
            else:
                logger.warning("could not update run record for job %s: %s", job, err.__class__.__name__)


def fail_orphans() -> int:
    """At startup: no run survives a restart, so a "running" record is a dead one."""
    return RunRecord.objects.filter(state="running").update(state="failed")


def rename(old_job: str, new_job: str) -> None:
    RunRecord.objects.filter(job=old_job).update(job=new_job)


def discard(job: str) -> None:
    """The run never began (no usable input): it must not count."""
    RunRecord.objects.filter(job=job).delete()


def refused(person: Person | None, tool_slug: str, op_key: str, reason: str) -> RunRecord:
    """A run that never started: kept so the log shows it, never counted by limits."""
    rec = RunRecord.objects.create(job=f"refused-{uuid.uuid4().hex}", person=person,
                                   email=person.email if person else "", tool=tool_slug, op=op_key,
                                   started=timezone.now(), state="refused")
    audit.record(None, audit.RUN_REFUSED, actor_email=rec.email, target=tool_slug or op_key, detail=reason)
    return rec


class Meter:
    """Approximate cost of one run, measured from inside its thread.

    All of it is approximate: Windows reports 0 for reaped children, on Linux
    the reaped-children CPU is process-wide (concurrent runs share it), and
    peak RSS is process-wide too. Good enough to set limits.

    CPU is the thread's own CPU time plus the CPU of child processes (ffmpeg)
    that appeared during the run; memory is the process RSS sampled every
    second. Nothing here may crash or slow a run, so every probe is guarded.
    """

    def __init__(self) -> None:
        import threading
        import time

        self._time = time
        self._t0 = time.monotonic()
        self._thread0 = time.thread_time()
        self.peak_mb = 0.0
        self._stop = threading.Event()
        self._sampler: threading.Thread | None = None
        self._before: set[int] = set()
        self._kids0 = (0.0, 0.0)
        self._proc = None
        self._seen: dict[int, float] = {}  # child pid -> last cpu seconds seen
        try:
            import psutil

            self._proc = psutil.Process()
            self._before = {c.pid for c in self._proc.children(recursive=True)}
            ct = self._proc.cpu_times()
            self._kids0 = (ct.children_user, ct.children_system)
            self._sample()
            self._sampler = threading.Thread(target=self._loop, name="utileefy-meter", daemon=True)
            self._sampler.start()
        except Exception:
            self._proc = None

    def _sample(self) -> None:
        try:
            mb = self._proc.memory_info().rss / 1048576
            self.peak_mb = max(self.peak_mb, mb)
            for c in self._proc.children(recursive=True):
                if c.pid not in self._before:
                    try:
                        t = c.cpu_times()
                        self._seen[c.pid] = t.user + t.system
                    except Exception:
                        pass  # that child went away
        except Exception:
            pass

    def _loop(self) -> None:
        while not self._stop.wait(1.0):
            self._sample()

    def stop(self) -> tuple[float, float, float]:
        """(duration_s, cpu_s, peak_mb); call from the run's thread, in finally."""
        duration = self._time.monotonic() - self._t0
        try:
            self._stop.set()
            if self._sampler is not None:
                self._sampler.join(2)
            cpu = self._time.thread_time() - self._thread0
            if self._proc is not None:
                self._sample()
                live = sum(list(self._seen.values()))
                # Children that already exited were reaped into the process totals.
                ct = self._proc.cpu_times()
                reaped = (ct.children_user - self._kids0[0]) + (ct.children_system - self._kids0[1])
                cpu += max(live, reaped)
            return round(duration, 2), round(max(cpu, 0.0), 2), round(self.peak_mb, 1)
        except Exception:
            return round(duration, 2), 0.0, round(self.peak_mb, 1)


def folder_bytes(path) -> int:
    total = 0
    try:
        for p in path.rglob("*"):
            try:
                if p.is_file():
                    total += p.stat().st_size
            except OSError:
                pass
    except OSError:
        pass
    return total
