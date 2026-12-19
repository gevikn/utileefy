"""Served under a real hostname: ALLOWED_HOSTS and CSRF_TRUSTED_ORIGINS come from the environment."""

from __future__ import annotations

import runpy
from pathlib import Path

SETTINGS_PY = Path(__file__).resolve().parents[2] / "src" / "utileefy" / "web" / "settings.py"
LOOPBACK = ["127.0.0.1", "localhost", "[::1]", "testserver"]


def load_settings(monkeypatch, tmp_path, **env) -> dict:
    monkeypatch.setenv("UTILEEFY_DATA_DIR", str(tmp_path / "data"))
    for name in ("UTILEEFY_ALLOWED_HOSTS", "UTILEEFY_SITE_URL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return runpy.run_path(str(SETTINGS_PY))


def test_loopback_only_by_default(monkeypatch, tmp_path):
    s = load_settings(monkeypatch, tmp_path)
    assert s["ALLOWED_HOSTS"] == LOOPBACK
    assert s["CSRF_TRUSTED_ORIGINS"] == []


def test_allowed_hosts_adds_to_loopback(monkeypatch, tmp_path):
    s = load_settings(monkeypatch, tmp_path, UTILEEFY_ALLOWED_HOSTS=" tools.example.com, ,box.lan ")
    assert s["ALLOWED_HOSTS"] == LOOPBACK + ["tools.example.com", "box.lan"]


def test_site_url_host_is_allowed_and_its_https_origin_trusted(monkeypatch, tmp_path):
    s = load_settings(monkeypatch, tmp_path, UTILEEFY_SITE_URL="https://Tools.Example.com:8443/")
    assert "tools.example.com" in s["ALLOWED_HOSTS"]
    assert s["CSRF_TRUSTED_ORIGINS"] == ["https://tools.example.com:8443"]


def test_plain_http_site_url_is_allowed_but_not_a_trusted_origin(monkeypatch, tmp_path):
    s = load_settings(monkeypatch, tmp_path, UTILEEFY_SITE_URL="http://box.lan:8765")
    assert "box.lan" in s["ALLOWED_HOSTS"]
    assert s["CSRF_TRUSTED_ORIGINS"] == []


def test_no_duplicates(monkeypatch, tmp_path):
    s = load_settings(monkeypatch, tmp_path, UTILEEFY_ALLOWED_HOSTS="tools.example.com,localhost",
                      UTILEEFY_SITE_URL="https://tools.example.com")
    assert s["ALLOWED_HOSTS"].count("tools.example.com") == 1
    assert s["ALLOWED_HOSTS"].count("localhost") == 1
