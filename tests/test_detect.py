from __future__ import annotations

import warnings
from pathlib import Path

import pytest

from utileefy.image.detect import (
    FormatMismatchWarning,
    _detect_input_format,
    _is_supported_input,
    _sniff_format,
)


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


def test_sniff_png(tmp_path: Path) -> None:
    p = _write(tmp_path / "a.bin", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    assert _sniff_format(p) == "png"


def test_sniff_jpeg(tmp_path: Path) -> None:
    p = _write(tmp_path / "a.bin", b"\xff\xd8\xff\xe0" + b"\x00" * 32)
    assert _sniff_format(p) == "jpeg"


def test_sniff_gif(tmp_path: Path) -> None:
    assert _sniff_format(_write(tmp_path / "a.bin", b"GIF87a" + b"\x00" * 8)) == "gif"
    assert _sniff_format(_write(tmp_path / "b.bin", b"GIF89a" + b"\x00" * 8)) == "gif"


def test_sniff_bmp(tmp_path: Path) -> None:
    assert _sniff_format(_write(tmp_path / "a.bin", b"BM" + b"\x00" * 32)) == "bmp"


def test_sniff_tiff_both_endians(tmp_path: Path) -> None:
    assert _sniff_format(_write(tmp_path / "le.bin", b"II*\x00" + b"\x00" * 8)) == "tiff"
    assert _sniff_format(_write(tmp_path / "be.bin", b"MM\x00*" + b"\x00" * 8)) == "tiff"


def test_sniff_ico(tmp_path: Path) -> None:
    assert _sniff_format(_write(tmp_path / "a.bin", b"\x00\x00\x01\x00" + b"\x00" * 8)) == "ico"


def test_sniff_svg_plain_and_with_prolog(tmp_path: Path) -> None:
    plain = b'<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>'
    assert _sniff_format(_write(tmp_path / "a.bin", plain)) == "svg"
    with_prolog = b'<?xml version="1.0" encoding="UTF-8"?>\n<svg><rect/></svg>'
    assert _sniff_format(_write(tmp_path / "b.bin", with_prolog)) == "svg"


def test_sniff_unknown_returns_none(tmp_path: Path) -> None:
    assert _sniff_format(_write(tmp_path / "a.bin", b"not an image at all")) is None


def test_detect_matches_extension_no_warning(tmp_path: Path) -> None:
    p = _write(tmp_path / "logo.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # any warning would fail the test
        assert _detect_input_format(p) == "png"


def test_detect_mismatch_warns_and_content_wins(tmp_path: Path) -> None:
    p = _write(tmp_path / "logo.txt", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    with pytest.warns(FormatMismatchWarning):
        assert _detect_input_format(p) == "png"


def test_detect_unsupported_raises(tmp_path: Path) -> None:
    p = _write(tmp_path / "sample.xyz", b"not-an-image")
    with pytest.raises(ValueError, match="Unsupported input format"):
        _detect_input_format(p)


def test_detect_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="not found"):
        _detect_input_format(tmp_path / "nope.png")


def test_detect_unrecognized_content_falls_back_to_extension(tmp_path: Path) -> None:
    # A file whose bytes we cannot sniff but whose extension is supported.
    p = _write(tmp_path / "weird.svg", b"\x00\x01\x02 not really svg bytes")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert _detect_input_format(p) == "svg"


def test_is_supported_input(tmp_path: Path) -> None:
    good = _write(tmp_path / "x.dat", b"\x89PNG\r\n\x1a\n")
    bad = _write(tmp_path / "y.dat", b"nope")
    assert _is_supported_input(good) is True
    assert _is_supported_input(bad) is False
