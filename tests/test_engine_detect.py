from __future__ import annotations

import warnings
from pathlib import Path

import pytest
from PIL import Image

from utileefy.image.detect import FormatMismatchWarning
from utileefy.image.engine import bulk_convert_dir, convert_image


def test_convert_image_detects_png_in_txt(tmp_path: Path) -> None:
    src = tmp_path / "actually.txt"
    Image.new("RGBA", (20, 20), (255, 0, 0, 255)).save(src, format="PNG")
    dst = tmp_path / "out.png"

    with pytest.warns(FormatMismatchWarning):
        written = convert_image(src, dst)

    assert written == [dst]
    with Image.open(dst) as im:
        assert im.format == "PNG"


def test_bulk_convert_filters_by_content(tmp_path: Path) -> None:
    input_dir = tmp_path / "in"
    input_dir.mkdir()
    good = input_dir / "mislabeled.dat"
    Image.new("RGB", (10, 10), (0, 0, 255)).save(good, format="PNG")
    bad = input_dir / "notes.dat"
    bad.write_text("just some text")
    out_dir = tmp_path / "out"

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        converted, skipped = bulk_convert_dir(input_dir, out_dir, ".png")

    assert (out_dir / "mislabeled.png") in converted
    assert any(p.name == "notes.dat" for p, _ in skipped)
