"""Shell scripts keep LF endings: a CRLF shebang makes Linux look for an
interpreter literally named 'bash\\r', which breaks WSL, Linux and the container."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHELL = sorted(
    [*ROOT.joinpath("scripts").glob("*.sh"), ROOT / "scripts" / "utileefy", ROOT / "docker-entrypoint.sh"]
)


@pytest.mark.parametrize("path", SHELL, ids=lambda p: p.name)
def test_shell_script_has_no_carriage_returns(path):
    assert b"\r" not in path.read_bytes()


def test_gitattributes_pins_them_to_lf():
    attrs = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert re.search(r"^\*\.sh\s+text\s+eol=lf", attrs, re.M)
    assert re.search(r"^scripts/utileefy\s+text\s+eol=lf", attrs, re.M)
