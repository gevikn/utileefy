from __future__ import annotations

import shutil
from pathlib import Path
from zipfile import ZipFile

import pikepdf
import pytest
from PIL import Image

from conftest import make_pdf, make_png, pdf_pages
from utileefy import ops  # noqa: F401
from utileefy.kinds import expand, kind_of
from utileefy.pdf.pages import parse_page_ranges
from utileefy.registry import REGISTRY, Param, execute, get


def run(key: str, inputs, out: Path, **params):
    kind, name = key.split("/")
    op = get(kind, name)
    full = {p.name: p.default for p in op.params} | params
    return execute(op, list(inputs), out, full)


# ── registry / kinds ─────────────────────────────────────────────────────────

def test_every_operation_is_json_describable():
    assert len(REGISTRY) >= 14
    for op in REGISTRY.values():
        j = op.to_json()
        assert j["kind"] in {"image", "pdf", "markdown", "media", "transcript"} and j["summary"]


def test_kind_of_uses_content_before_extension(tmp_path, png, pdf3, md):
    disguised = tmp_path / "really-a-pdf.png"
    disguised.write_bytes(pdf3.read_bytes())
    assert kind_of(png) == "image"
    assert kind_of(pdf3) == "pdf"
    assert kind_of(md) == "markdown"
    assert kind_of(disguised) == "pdf"
    (tmp_path / "x.txt").write_text("hello")
    assert kind_of(tmp_path / "x.txt") is None


def test_expand_walks_folders_and_skips_hidden(tmp_path):
    (tmp_path / "a" / "sub").mkdir(parents=True)
    make_png(tmp_path / "a" / "1.png")
    make_png(tmp_path / "a" / "sub" / "2.png")
    (tmp_path / "a" / ".hidden.png").write_bytes(b"x")
    assert [p.name for p in expand([tmp_path / "a"])] == ["1.png"]
    assert [p.name for p in expand([tmp_path / "a"], recursive=True)] == ["1.png", "2.png"]


def test_param_coerce():
    assert Param("x", "bool").coerce("true") is True
    assert Param("x", "bool", True).coerce("false") is False
    assert Param("x", "int", 5).coerce("") == 5
    with pytest.raises(ValueError):
        Param("x", "choice", choices=["a"]).coerce("b")
    with pytest.raises(ValueError):
        Param("x", required=True).coerce("")


def test_page_ranges():
    assert parse_page_ranges("1-3,5, 5", 6) == [1, 2, 3, 5]
    assert parse_page_ranges("", 2) == [1, 2]
    for bad in ("0", "3-2", "9", "a"):
        with pytest.raises(ValueError):
            parse_page_ranges(bad, 5)


def test_failure_in_one_input_does_not_stop_the_batch(tmp_path, png):
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"\x89PNG\r\n\x1a\nnope")
    outcomes = run("image/convert", [broken, png], tmp_path / "out", to="jpeg")
    assert [o.ok for o in outcomes] == [False, True]
    assert outcomes[0].error
    assert (tmp_path / "out" / "logo.jpeg").exists()


def test_min_inputs_enforced(tmp_path, pdf3):
    [o] = run("pdf/merge", [pdf3], tmp_path / "out")
    assert not o.ok and "at least 2" in o.error


# ── image ────────────────────────────────────────────────────────────────────

def test_image_convert_and_resize(tmp_path, png):
    [o] = run("image/convert", [png], tmp_path / "out", to="webp", size="60")
    assert o.ok, o.error
    with Image.open(o.files[0]) as im:
        assert im.format == "WEBP" and max(im.size) == 60


def test_image_convert_refuses_to_overwrite_input(tmp_path, png):
    [o] = run("image/convert", [png], tmp_path, to="png")
    assert not o.ok and "overwrite" in o.error


def test_image_remove_bg_makes_corners_transparent(tmp_path, png):
    [o] = run("image/remove-bg", [png], tmp_path / "out")
    with Image.open(o.files[0]) as im:
        assert im.getpixel((0, 0))[3] == 0


def test_image_bundle_zip(tmp_path, png):
    [o] = run("image/bundle", [png], tmp_path / "out")
    names = ZipFile(o.files[0]).namelist()
    assert "favicon.ico" in names and "icon.svg" in names


def test_images_to_one_pdf_in_order(tmp_path):
    a = make_png(tmp_path / "a.png", (100, 50))
    b = make_png(tmp_path / "b.png", (50, 100))
    [o] = run("image/to-pdf", [b, a], tmp_path / "out", name="combo")
    assert o.files[0].name == "combo.pdf"
    pages = pdf_pages(o.files[0])
    assert len(pages) == 2
    assert pages[0]["height"] > pages[0]["width"]  # b came first


def test_heic_input(tmp_path):
    pytest.importorskip("pi_heif")
    # A 40 x 30 green HEIC, committed: pi-heif decodes but cannot encode one.
    src = Path(__file__).parent / "fixtures" / "green.heic"
    assert kind_of(src) == "image"
    [o] = run("image/convert", [src], tmp_path / "out", to="jpeg")
    assert o.ok, o.error


def test_translate_without_key_explains(tmp_path, png, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    [o] = run("image/translate", [png], tmp_path / "out", prompt="x")
    assert not o.ok and "OPENAI_API_KEY" in o.error


# ── pdf ──────────────────────────────────────────────────────────────────────

def test_info_ops_for_every_kind(tmp_path, pdf3, png, md):
    [p] = run("pdf/info", [pdf3], tmp_path / "out")
    assert p.data["Pages"] == 3 and p.data["Page size"].startswith("4.17 × 5.56 in")
    [i] = run("image/info", [png], tmp_path / "out")
    assert i.data["Format"] == "PNG"
    [m] = run("markdown/info", [md], tmp_path / "out")
    assert m.data["Title"] == "Notes"


def test_pdf_to_images_page_selection(tmp_path, pdf3):
    [o] = run("pdf/to-images", [pdf3], tmp_path / "out", pages="1,3", dpi=72, format="jpeg")
    assert [f.name for f in o.files] == ["doc_page_0001.jpeg", "doc_page_0003.jpeg"]
    with Image.open(o.files[0]) as im:
        assert im.size == (300, 400)


def test_pdf_split_and_merge_roundtrip(tmp_path, pdf3):
    [split] = run("pdf/split", [pdf3], tmp_path / "out", every=2)
    assert [f.name for f in split.files] == ["doc_p1-2.pdf", "doc_p3-3.pdf"]
    [merged] = run("pdf/merge", split.files, tmp_path / "out")
    with pikepdf.open(merged.files[0]) as pdf:
        assert len(pdf.pages) == 3


def test_pdf_to_docx(tmp_path, pdf3):
    [o] = run("pdf/to-docx", [pdf3], tmp_path / "out", pages="2")
    assert o.ok, o.error
    from docx import Document

    text = "\n".join(p.text for p in Document(o.files[0]).paragraphs)
    assert "Page 2" in text and "Page 1" not in text


def test_pdf_layers_and_analyze(tmp_path, pdf3):
    [layers] = run("pdf/layers", [pdf3], tmp_path / "out")
    assert layers.ok, layers.error
    assert layers.files[0].suffix == ".json"
    [analysis] = run("pdf/analyze", [pdf3], tmp_path / "out")
    assert analysis.ok, analysis.error
    assert analysis.data["pages"] == 3


def test_pdf_ocr(tmp_path):
    pytest.importorskip("pytesseract")
    if not (shutil.which("tesseract") or Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe").exists()):
        pytest.skip("tesseract not installed")
    src = make_pdf(tmp_path / "scan.pdf", 1, text="HELLO")
    [o] = run("pdf/ocr", [src], tmp_path / "out", dpi=150, visualize=True)
    assert o.ok, o.error
    assert "HELLO" in o.data["text_preview"].upper()
    assert any(f.suffix == ".png" for f in o.files)


# ── markdown ─────────────────────────────────────────────────────────────────

def test_markdown_to_pdf(tmp_path, md):
    [o] = run("markdown/to-pdf", [md], tmp_path / "out", toc=True)
    assert o.ok, o.error
    assert "Section" in "".join(p["text"] for p in pdf_pages(o.files[0]))


@pytest.mark.parametrize("body_is_json", [True, False])
def test_image_translate_never_logs_a_key_from_an_openai_error(tmp_path, png, monkeypatch, caplog, body_is_json):
    import json as _json

    import requests

    from utileefy.image import translate

    secret = "sk-test-leakleakleakleakleak9999"

    class Response:
        status_code = 401
        text = _json.dumps({"error": {"message": f"Incorrect API key provided: {secret}"}})

        def json(self):
            if not body_is_json:
                raise ValueError("not json")
            return _json.loads(self.text)

        def raise_for_status(self):
            raise requests.HTTPError(f"401 for key {secret}", response=self)

    monkeypatch.setattr(translate.requests, "post", lambda *a, **k: Response())
    with caplog.at_level("DEBUG"), pytest.raises(requests.HTTPError):
        translate.ImageTranslator(api_key=secret).translate_image(png, "x", output_path=tmp_path / "o.png")
    assert caplog.text and "401" in caplog.text
    assert secret not in caplog.text


def test_image_translate_error_path_works_without_django(tmp_path, png):
    """CLI and library use: no Django settings. An API error must surface as itself,
    redacted in the log, not as a Django configuration error."""
    import os
    import subprocess
    import sys

    script = r'''
import json, logging, sys
import requests
from utileefy.image import translate

logging.basicConfig(level=logging.ERROR, stream=sys.stderr)
secret = "sk-test-cliclicliclicliclicli7777"

class Response:
    status_code = 401
    text = json.dumps({"error": {"message": "Incorrect API key provided: " + secret}})
    def json(self):
        return json.loads(self.text)
    def raise_for_status(self):
        raise requests.HTTPError("401 for key " + secret, response=self)

translate.requests.post = lambda *a, **k: Response()
try:
    translate.ImageTranslator(api_key=secret).translate_image(__import__("pathlib").Path(sys.argv[1]), "x")
except requests.HTTPError:
    print("HTTPError", "django" in " ".join(sys.modules))
'''
    env = {k: v for k, v in os.environ.items() if k != "DJANGO_SETTINGS_MODULE"}
    done = subprocess.run([sys.executable, "-c", script, str(png)], capture_output=True, text=True, env=env,
                          timeout=60)
    assert done.stdout.strip() == "HTTPError False", done.stderr
    assert "Error details (HTTP 401)" in done.stderr
    assert "sk-test-cliclicliclicliclicli7777" not in done.stderr
