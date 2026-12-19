from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile

from PIL import Image

from utileefy.image import engine
from utileefy.image.engine import _write_svg_variant


def test_write_svg_variant_wraps_raster_image(tmp_path: Path) -> None:
    image = Image.new("RGBA", (200, 120), (10, 120, 220, 255))

    _write_svg_variant(image, tmp_path)

    out = tmp_path / "icon.svg"
    assert out.exists()
    content = out.read_text(encoding="utf-8")
    assert "<svg" in content
    assert "data:image/png;base64," in content
    # square canvas at BUNDLE_SVG_SIZE
    assert 'width="512"' in content
    assert 'height="512"' in content


def test_write_svg_variant_copies_source_svg_verbatim(tmp_path: Path) -> None:
    source = tmp_path / "logo.svg"
    source_text = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
        '<circle cx="50" cy="50" r="40" fill="teal"/></svg>'
    )
    source.write_text(source_text, encoding="utf-8")
    out_dir = tmp_path / "out"
    placeholder = Image.new("RGBA", (100, 100), (0, 0, 0, 0))

    _write_svg_variant(placeholder, out_dir, source_svg=source)

    content = (out_dir / "icon.svg").read_text(encoding="utf-8")
    assert content == source_text
    assert "data:image/png;base64," not in content


def test_write_svg_variant_writes_into_subdir(tmp_path: Path) -> None:
    image = Image.new("RGBA", (64, 64), (255, 0, 0, 255))

    _write_svg_variant(image, tmp_path, subdir="transparent")

    assert (tmp_path / "transparent" / "icon.svg").exists()


def test_bundle_svg_source_normal_is_vector_transparent_is_wrapper(tmp_path, monkeypatch):
    src = tmp_path / "logo.svg"
    src.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        '<circle cx="5" cy="5" r="4" fill="teal"/></svg>',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        engine,
        "_load_image",
        lambda p, size=None, is_svg=None: Image.new("RGBA", (10, 10), (0, 0, 0, 0)),
    )
    monkeypatch.chdir(tmp_path)

    zip_path = engine.build_icon_bundle(src, transparent_auto=True)

    with ZipFile(zip_path) as archive:
        normal = archive.read("normal/icon.svg").decode("utf-8")
        transparent = archive.read("transparent/icon.svg").decode("utf-8")

    assert "<circle" in normal
    assert "data:image/png;base64," not in normal
    assert "data:image/png;base64," in transparent
