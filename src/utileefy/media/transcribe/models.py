"""
Model registry and downloader.

Every model here is ungated - no HuggingFace token, no license click-through -
so a fresh machine can run the tool unattended.
"""

from __future__ import annotations

import os
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

from . import __version__
from .util import Log

SEGMENTATION_MODEL = {
    "name": "pyannote-segmentation-3.0",
    "url": (
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
        "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
    ),
    "archive_member": "sherpa-onnx-pyannote-segmentation-3-0/model.onnx",
    "filename": "sherpa-onnx-pyannote-segmentation-3-0.onnx",
}

EMBEDDING_MODELS = {
    # Default. Small (27 MB) and, on real meeting audio, markedly more accurate
    # than titanet-large - see "Speaker accuracy" in the README.
    "campplus": "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
    # English-centric. Strong on clean audio, weaker on compressed VoIP.
    "titanet-large": "nemo_en_titanet_large.onnx",
    # Multilingual, mid-size.
    "eres2netv2": "3dspeaker_speech_eres2netv2_sv_zh-cn_16k-common.onnx",
    # Largest, and the worst performer measured here. Kept for completeness.
    "resnet293": "wespeaker_en_voxceleb_resnet293_LM.onnx",
}
EMBEDDING_BASE_URL = (
    "https://huggingface.co/csukuangfj/speaker-embedding-models/resolve/main/"
)


def default_cache_dir() -> Path:
    env = os.environ.get("TRANSCRIBER_CACHE")
    if env:
        return Path(env)
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(root) / "transcriber" / "models"
    return Path.home() / ".cache" / "transcriber" / "models"


def _download(url: str, dest: Path) -> None:
    """Download to a .part file and rename, so an interrupted run can't poison the cache."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "transcriber/" + __version__})
    with urllib.request.urlopen(req, timeout=120) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        last = 0.0
        with open(tmp, "wb") as fh:
            while True:
                chunk = resp.read(1 << 18)
                if not chunk:
                    break
                fh.write(chunk)
                done += len(chunk)
                now = time.time()
                if now - last > 0.25:
                    last = now
                    if total:
                        Log.progress("    %s: %5.1f%%  (%.1f/%.1f MB)" % (
                            dest.name, 100.0 * done / total, done / 1e6, total / 1e6))
                    else:
                        Log.progress("    %s: %.1f MB" % (dest.name, done / 1e6))
    Log.end_progress()
    tmp.replace(dest)


def ensure_segmentation_model(cache: Path) -> Path:
    dest = cache / SEGMENTATION_MODEL["filename"]
    if dest.exists():
        return dest
    Log.info("    downloading %s (~7 MB)" % SEGMENTATION_MODEL["name"])
    with tempfile.TemporaryDirectory() as td:
        arc = Path(td) / "seg.tar.bz2"
        _download(SEGMENTATION_MODEL["url"], arc)
        with tarfile.open(arc, "r:bz2") as tf:
            src = tf.extractfile(tf.getmember(SEGMENTATION_MODEL["archive_member"]))
            if src is None:
                raise SystemExit("segmentation archive is missing model.onnx")
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".part")
            with open(tmp, "wb") as fh:
                shutil.copyfileobj(src, fh)
            tmp.replace(dest)
    return dest


def ensure_embedding_model(cache: Path, key: str) -> Path:
    filename = EMBEDDING_MODELS.get(key, key)
    dest = cache / filename
    if dest.exists():
        return dest
    Log.info("    downloading speaker embedding model %s" % filename)
    _download(EMBEDDING_BASE_URL + filename, dest)
    return dest
