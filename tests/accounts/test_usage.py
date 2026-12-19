"""Usage measurement: approximate, and never in the way."""

from __future__ import annotations

import subprocess
import sys
import time

from utileefy.accounts import usage


def test_meter_counts_thread_cpu_child_cpu_and_memory():
    m = usage.Meter()
    end = time.thread_time() + 0.2
    while time.thread_time() < end:
        pass
    subprocess.run([sys.executable, "-c", "sum(range(3_000_000))"], check=True)
    duration, cpu, peak = m.stop()
    assert duration > 0.2 and cpu >= 0.2 and peak > 0


def test_meter_survives_a_broken_probe(monkeypatch):
    m = usage.Meter()
    m._proc = object()  # every psutil call on it raises
    duration, cpu, peak = m.stop()
    assert duration >= 0 and cpu >= 0


def test_folder_bytes(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f").write_bytes(b"12345")
    assert usage.folder_bytes(tmp_path) == 5
    assert usage.folder_bytes(tmp_path / "missing") == 0
