"""Behaviour tests carried over from imageutils' CLI suite.

Engine behaviour is tested against utileefy.image.engine directly; CLI-surface
validation is tested against the new ``utileefy image ...`` CLI.
"""

from __future__ import annotations

import io
import warnings
from pathlib import Path
from zipfile import ZipFile

import pytest
from PIL import Image, ImageDraw

from utileefy.cli import main
from utileefy.image.detect import FormatMismatchWarning
from utileefy.image.engine import build_icon_bundle, bulk_convert_dir, convert_image

def _cairo_works() -> bool:
    """cairosvg installed *and* the Cairo library it loads present (Windows often has neither)."""
    try:
        import cairosvg  # noqa: F401  (cairocffi loads the Cairo library on import)
    except (ImportError, OSError):
        return False
    return True


needs_cairosvg = pytest.mark.skipif(not _cairo_works(), reason="cairosvg or the Cairo library not installed")

SVG_CIRCLE = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
    '<circle cx="50" cy="50" r="40" fill="teal"/></svg>'
)
SVG_RECT = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100">'
    '<rect width="100" height="100" fill="blue"/></svg>'
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_sample_image(path: Path, *, mode: str = "RGBA", size: tuple[int, int] = (500, 320)) -> None:
    image = Image.new(mode, size, (0, 0, 0, 0) if mode == "RGBA" else (245, 245, 245))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((20, 20, size[0] - 20, size[1] - 20), radius=40, fill=(34, 120, 220, 255) if mode == "RGBA" else (34, 120, 220))
    draw.ellipse((170, 90, 330, 230), fill=(255, 180, 40, 255) if mode == "RGBA" else (255, 180, 40))
    image.save(path)


def _starts_with_pdf_header(path: Path) -> bool:
    with open(path, "rb") as fh:
        return fh.read(5) == b"%PDF-"


def _zip_names(zip_path: Path) -> set[str]:
    with ZipFile(zip_path) as archive:
        return set(archive.namelist())


# ---------------------------------------------------------------------------
# bundle
# ---------------------------------------------------------------------------


def test_bundle_creates_zip_with_common_icon_files(tmp_path: Path) -> None:
    src = tmp_path / "sample.png"
    _create_sample_image(src)

    output_zip = build_icon_bundle(src, output_dir=tmp_path / "out")

    assert output_zip == tmp_path / "out" / "sample.zip"
    names = _zip_names(output_zip)
    for expected in (
        "favicon.ico", "icon.ico", "favicon-16x16.png", "favicon-32x32.png",
        "apple-touch-icon.png", "android-chrome-192x192.png",
        "android-chrome-512x512.png", "icon-16x16.png", "icon-256x256.png",
        "icon-512x512.png",
    ):
        assert expected in names


def test_bundle_rejects_unsupported_extension(tmp_path: Path) -> None:
    src = tmp_path / "sample.xyz"
    src.write_bytes(b"not-an-image")

    with pytest.raises(ValueError, match="Unsupported input format"):
        build_icon_bundle(src, output_dir=tmp_path)


def test_cli_bundle_skips_non_image(tmp_path: Path, capsys) -> None:
    src = tmp_path / "sample.xyz"
    src.write_bytes(b"not-an-image")

    assert main(["image", "bundle", str(src), "-o", str(tmp_path / "out")]) == 1
    assert "No image files" in capsys.readouterr().err


def test_bundle_transparent_auto_creates_normal_and_transparent_sets(tmp_path: Path) -> None:
    src = tmp_path / "logo.jpg"
    _create_sample_image(src, mode="RGB")

    output_zip = build_icon_bundle(src, transparent_auto=True, output_dir=tmp_path)

    with ZipFile(output_zip) as archive:
        names = set(archive.namelist())
        assert "normal/favicon.ico" in names
        assert "normal/icon-512x512.png" in names
        assert "transparent/favicon.ico" in names
        assert "transparent/icon-512x512.png" in names
        image_bytes = archive.read("transparent/icon-512x512.png")

    with Image.open(io.BytesIO(image_bytes)) as icon:
        icon = icon.convert("RGBA")
        assert icon.getpixel((5, 5))[3] < 20
        assert icon.getpixel((256, 256))[3] > 200


def test_bundle_includes_svg(tmp_path: Path) -> None:
    src = tmp_path / "sample.png"
    _create_sample_image(src)

    output_zip = build_icon_bundle(src, output_dir=tmp_path)

    with ZipFile(output_zip) as archive:
        assert "icon.svg" in archive.namelist()
        content = archive.read("icon.svg").decode("utf-8")
    assert "<svg" in content
    assert "data:image/png;base64," in content


def test_bundle_transparent_auto_includes_both_svgs(tmp_path: Path) -> None:
    src = tmp_path / "logo.jpg"
    _create_sample_image(src, mode="RGB")

    names = _zip_names(build_icon_bundle(src, transparent_auto=True, output_dir=tmp_path))

    assert "normal/icon.svg" in names
    assert "transparent/icon.svg" in names


@needs_cairosvg
def test_bundle_svg_input_passes_vector_through(tmp_path: Path) -> None:
    src = tmp_path / "vector.svg"
    src.write_text(SVG_CIRCLE, encoding="utf-8")

    with ZipFile(build_icon_bundle(src, output_dir=tmp_path / "out")) as archive:
        content = archive.read("icon.svg").decode("utf-8")

    assert "<circle" in content
    assert "data:image/png;base64," not in content


@needs_cairosvg
def test_bundle_svg_input_transparent_set_is_wrapper(tmp_path: Path) -> None:
    src = tmp_path / "shape.svg"
    src.write_text(SVG_CIRCLE, encoding="utf-8")

    with ZipFile(build_icon_bundle(src, transparent_auto=True, output_dir=tmp_path / "out")) as archive:
        normal = archive.read("normal/icon.svg").decode("utf-8")
        transparent = archive.read("transparent/icon.svg").decode("utf-8")

    assert "<circle" in normal
    assert "data:image/png;base64," not in normal
    assert "data:image/png;base64," in transparent


def test_cli_bundle_with_transparent_flag(tmp_path: Path) -> None:
    src = tmp_path / "sample.png"
    _create_sample_image(src)
    out = tmp_path / "out"

    assert main(["image", "bundle", str(src), "-t", "-o", str(out)]) == 0
    assert "transparent/icon.ico" in _zip_names(out / "sample.zip")


# ---------------------------------------------------------------------------
# convert — raster formats
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("src_name", "src_mode", "dst_name", "pil_format"),
    [
        ("input.png", "RGBA", "output.bmp", "BMP"),
        ("input.png", "RGBA", "output.gif", "GIF"),
        ("input.png", "RGBA", "output.tiff", "TIFF"),
        ("input.png", "RGBA", "output.ico", "ICO"),
        ("input.jpg", "RGB", "output.png", "PNG"),
        ("input.bmp", "RGB", "output.png", "PNG"),
    ],
)
def test_convert_raster_formats(tmp_path: Path, src_name, src_mode, dst_name, pil_format) -> None:
    src = tmp_path / src_name
    dst = tmp_path / dst_name
    _create_sample_image(src, mode=src_mode)

    assert convert_image(src, dst) == [dst]
    with Image.open(dst) as img:
        assert img.format == pil_format


def test_convert_png_to_jpeg(tmp_path: Path) -> None:
    src = tmp_path / "input.png"
    dst = tmp_path / "output.jpg"
    _create_sample_image(src)

    convert_image(src, dst)

    with Image.open(dst) as img:
        assert img.format == "JPEG"
        assert img.mode == "RGB"  # alpha should have been flattened


def test_convert_with_size_square(tmp_path: Path) -> None:
    src = tmp_path / "input.png"
    dst = tmp_path / "output.png"
    _create_sample_image(src)

    convert_image(src, dst, size=(128, 128))

    with Image.open(dst) as img:
        assert max(img.size) <= 128


def test_convert_with_size_explicit(tmp_path: Path) -> None:
    src = tmp_path / "input.png"
    dst = tmp_path / "output.png"
    _create_sample_image(src)

    convert_image(src, dst, size=(200, 100))

    with Image.open(dst) as img:
        assert img.width <= 200
        assert img.height <= 100


def test_convert_with_transparent_auto(tmp_path: Path) -> None:
    src = tmp_path / "input.jpg"
    dst = tmp_path / "output.png"
    _create_sample_image(src, mode="RGB")

    convert_image(src, dst, transparent_auto=True)

    with Image.open(dst) as img:
        assert img.convert("RGBA").getpixel((5, 5))[3] < 20


def test_transparent_auto_clears_enclosed_background_regions(tmp_path: Path) -> None:
    src = tmp_path / "ring.png"
    dst = tmp_path / "ring_out.png"
    image = Image.new("RGB", (200, 200), (255, 255, 255))
    ImageDraw.Draw(image).ellipse((30, 30, 170, 170), outline=(0, 184, 107), width=20)
    image.save(src)

    convert_image(src, dst, transparent_auto=True)

    with Image.open(dst) as img:
        img = img.convert("RGBA")
        assert img.getpixel((5, 5))[3] < 20
        assert img.getpixel((100, 100))[3] < 20
        assert img.getpixel((100, 35))[3] > 200


def test_convert_rejects_missing_input(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="not found"):
        convert_image(tmp_path / "nonexistent.png", tmp_path / "out.png")


def test_cli_convert_rejects_missing_input(tmp_path: Path, capsys) -> None:
    code = main(["image", "convert", str(tmp_path / "nonexistent.png"), "--to", "png", "-o", str(tmp_path)])
    assert code == 1
    assert "not found" in capsys.readouterr().err


def test_convert_rejects_unsupported_output_format(tmp_path: Path) -> None:
    src = tmp_path / "input.png"
    _create_sample_image(src)

    with pytest.raises(ValueError, match="Unsupported output format"):
        convert_image(src, tmp_path / "output.xyz")


def test_cli_convert_rejects_unsupported_output_format(tmp_path: Path) -> None:
    src = tmp_path / "input.png"
    _create_sample_image(src)

    with pytest.raises(SystemExit) as exc:  # argparse choices -> usage error
        main(["image", "convert", str(src), "--to", "xyz", "-o", str(tmp_path)])
    assert exc.value.code == 2


# ---------------------------------------------------------------------------
# convert — SVG
# ---------------------------------------------------------------------------


def test_convert_png_to_svg(tmp_path: Path) -> None:
    src = tmp_path / "input.png"
    dst = tmp_path / "output.svg"
    _create_sample_image(src)

    convert_image(src, dst)

    content = dst.read_text(encoding="utf-8")
    assert "<svg" in content
    assert "data:image/png;base64," in content


@needs_cairosvg
def test_convert_svg_to_png(tmp_path: Path) -> None:
    src = tmp_path / "input.svg"
    dst = tmp_path / "output.png"
    src.write_text(SVG_RECT, encoding="utf-8")

    convert_image(src, dst)

    with Image.open(dst) as img:
        assert img.format == "PNG"
        assert img.width == 100


# ---------------------------------------------------------------------------
# bulk convert
# ---------------------------------------------------------------------------


def test_bulk_convert_converts_all_valid_images(tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    input_dir.mkdir()
    _create_sample_image(input_dir / "a.png")
    _create_sample_image(input_dir / "b.png")
    _create_sample_image(input_dir / "c.jpg", mode="RGB")

    converted, skipped = bulk_convert_dir(input_dir, output_dir, "png")

    assert sorted(p.name for p in converted) == ["a.png", "b.png", "c.png"]
    assert all(p.exists() for p in converted)
    assert skipped == []


def test_cli_convert_folder(tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    input_dir.mkdir()
    _create_sample_image(input_dir / "a.png")
    _create_sample_image(input_dir / "c.jpg", mode="RGB")
    (input_dir / "readme.txt").write_text("not an image")

    assert main(["image", "convert", str(input_dir), "-f", "bmp", "-t", "-o", str(output_dir)]) == 0
    assert (output_dir / "a.bmp").exists()
    assert (output_dir / "c.bmp").exists()


def test_bulk_convert_skips_unsupported_files(tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    input_dir.mkdir()
    _create_sample_image(input_dir / "logo.png")
    (input_dir / "readme.txt").write_text("not an image")
    (input_dir / "data.csv").write_text("a,b,c")

    converted, skipped = bulk_convert_dir(input_dir, output_dir, "jpeg")

    assert converted == [output_dir / "logo.jpeg"]
    assert (output_dir / "logo.jpeg").exists()
    assert sorted(src.name for src, _ in skipped) == ["data.csv", "readme.txt"]


def test_bulk_convert_skips_same_format_same_dir(tmp_path: Path) -> None:
    input_dir = tmp_path / "icons"
    input_dir.mkdir()
    _create_sample_image(input_dir / "a.png")
    _create_sample_image(input_dir / "b.jpg", mode="RGB")

    converted, skipped = bulk_convert_dir(input_dir, input_dir, "png")

    assert converted == [input_dir / "b.png"]
    assert len(skipped) == 1
    assert skipped[0][0].name == "a.png"
    assert "already target format" in skipped[0][1]


def test_bulk_convert_output_to_same_dir_different_format(tmp_path: Path) -> None:
    input_dir = tmp_path / "assets"
    input_dir.mkdir()
    _create_sample_image(input_dir / "icon.png")

    converted, _ = bulk_convert_dir(input_dir, input_dir, "bmp")

    assert converted == [input_dir / "icon.bmp"]
    assert (input_dir / "icon.bmp").exists()


def test_bulk_convert_rejects_invalid_output_format(tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    _create_sample_image(input_dir / "logo.png")

    with pytest.raises(ValueError, match="Unsupported output format"):
        bulk_convert_dir(input_dir, tmp_path / "output", "xyz")


def test_bulk_convert_rejects_missing_input_dir(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="not found"):
        bulk_convert_dir(tmp_path / "nonexistent", tmp_path, "png")


def test_bulk_convert_to_pdf(tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    output_dir = tmp_path / "output"
    input_dir.mkdir()
    _create_sample_image(input_dir / "a.png")
    _create_sample_image(input_dir / "b.jpg", mode="RGB")

    converted, _ = bulk_convert_dir(input_dir, output_dir, "pdf", dpi=300)

    assert sorted(p.name for p in converted) == ["a.pdf", "b.pdf"]
    assert all(_starts_with_pdf_header(p) for p in converted)


# ---------------------------------------------------------------------------
# convert — PDF output
# ---------------------------------------------------------------------------


def test_convert_png_to_pdf(tmp_path: Path) -> None:
    src = tmp_path / "input.png"
    dst = tmp_path / "output.pdf"
    _create_sample_image(src)

    assert convert_image(src, dst, dpi=300) == [dst]
    assert _starts_with_pdf_header(dst)


def test_cli_convert_rejects_nonpositive_dpi(tmp_path: Path, capsys) -> None:
    src = tmp_path / "input.png"
    _create_sample_image(src)

    code = main(["image", "convert", str(src), "--to", "pdf", "-o", str(tmp_path / "out"), "--dpi", "0"])

    assert code == 1
    assert "dpi" in capsys.readouterr().err.lower()


def test_cli_convert_short_flag_dpi_pdf(tmp_path: Path) -> None:
    src = tmp_path / "in.png"
    _create_sample_image(src)
    out = tmp_path / "out"

    assert main(["image", "convert", str(src), "-f", "pdf", "-d", "300", "-o", str(out)]) == 0
    assert _starts_with_pdf_header(out / "in.pdf")


def test_convert_pdf_input_rejected(tmp_path: Path) -> None:
    src = tmp_path / "input.pdf"
    src.write_bytes(b"%PDF-1.4 fake")

    with pytest.raises(ValueError, match="Unsupported input format"):
        convert_image(src, tmp_path / "output.png")


def test_cli_convert_skips_pdf_input(tmp_path: Path, capsys) -> None:
    src = tmp_path / "input.pdf"
    src.write_bytes(b"%PDF-1.4 fake")

    assert main(["image", "convert", str(src), "--to", "png", "-o", str(tmp_path / "out")]) == 1
    err = capsys.readouterr().err
    assert "pdf file, not image" in err


@needs_cairosvg
def test_convert_svg_to_pdf_writes_vector_and_raster(tmp_path: Path) -> None:
    src = tmp_path / "logo.svg"
    dst = tmp_path / "logo.pdf"
    src.write_text(SVG_RECT, encoding="utf-8")

    written = convert_image(src, dst, dpi=300)

    assert written == [tmp_path / "logo.pdf", tmp_path / "logo-300dpi.pdf"]
    assert all(_starts_with_pdf_header(p) for p in written)


# ---------------------------------------------------------------------------
# short flags, content detection
# ---------------------------------------------------------------------------


def test_cli_convert_short_flags_size_and_transparent(tmp_path: Path) -> None:
    src = tmp_path / "in.png"
    _create_sample_image(src)
    out = tmp_path / "out"

    assert main(["image", "convert", str(src), "-f", "png", "-s", "64", "-t", "-o", str(out)]) == 0
    with Image.open(out / "in.png") as img:
        assert max(img.size) <= 64


def test_convert_detects_content_and_warns_mismatch(tmp_path: Path) -> None:
    # PNG bytes in a .txt file — converts, warning about the mismatch.
    src = tmp_path / "actually.txt"
    Image.new("RGBA", (500, 320), (0, 0, 0, 0)).save(src, format="PNG")
    dst = tmp_path / "out.png"

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        convert_image(src, dst)

    assert dst.exists()
    assert any(issubclass(w.category, FormatMismatchWarning) for w in caught)


def test_cli_convert_notes_content_mismatch(tmp_path: Path, capsys) -> None:
    src = tmp_path / "actually.txt"
    Image.new("RGBA", (500, 320), (0, 0, 0, 0)).save(src, format="PNG")
    out = tmp_path / "out"

    assert main(["image", "convert", str(src), "--to", "png", "-o", str(out)]) == 0
    assert (out / "actually.png").exists()
    assert "note:" in capsys.readouterr().out
