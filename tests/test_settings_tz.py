import runpy
from pathlib import Path

import pytest

SETTINGS_PY = Path(__file__).resolve().parents[1] / "src" / "utileefy" / "web" / "settings.py"


def _settings():
    # run_path, not run_module: the package is already imported, and run_module
    # warns about re-executing a module found in sys.modules.
    return runpy.run_path(str(SETTINGS_PY))


def test_time_zone_honours_env(monkeypatch):
    monkeypatch.setenv("UTILEEFY_TIME_ZONE", "Pacific/Auckland")
    assert _settings()["TIME_ZONE"] == "Pacific/Auckland"


def test_time_zone_defaults_to_machine_zone(monkeypatch):
    import tzlocal

    monkeypatch.delenv("UTILEEFY_TIME_ZONE", raising=False)
    monkeypatch.setattr(tzlocal, "get_localzone_name", lambda: "Asia/Tokyo")
    assert _settings()["TIME_ZONE"] == "Asia/Tokyo"


@pytest.mark.parametrize("answer", ["", None])
def test_time_zone_falls_back_to_utc(monkeypatch, answer):
    import tzlocal

    monkeypatch.delenv("UTILEEFY_TIME_ZONE", raising=False)
    monkeypatch.setattr(tzlocal, "get_localzone_name", lambda: answer)
    assert _settings()["TIME_ZONE"] == "UTC"
