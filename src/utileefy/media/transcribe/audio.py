"""ffmpeg-backed demux, decode, and container metadata."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import SAMPLE_RATE
from .util import Log


def find_binary(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    # imageio-ffmpeg ships a bundled ffmpeg binary as a fallback.
    if name == "ffmpeg":
        try:
            import imageio_ffmpeg

            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return None
    return None


def ffprobe_metadata(path: Path) -> dict[str, Any]:
    """Container/stream metadata. Returns {} when ffprobe is unavailable."""
    ffprobe = find_binary("ffprobe")
    if not ffprobe:
        return {}
    cmd = [
        ffprobe, "-v", "error",
        "-print_format", "json",
        "-show_format", "-show_streams",
        str(path),
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, check=True).stdout
        return json.loads(out.decode("utf-8", "replace"))
    except Exception as exc:
        Log.warn("ffprobe failed (%s); continuing without container metadata" % exc)
        return {}


def summarize_media(path: Path, probe: dict[str, Any]) -> dict[str, Any]:
    fmt = probe.get("format") or {}
    streams = probe.get("streams") or []
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    video = next((s for s in streams if s.get("codec_type") == "video"), None)

    def _f(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    info: dict[str, Any] = {
        "path": str(path.resolve()),
        "filename": path.name,
        "size_bytes": path.stat().st_size,
        "container": fmt.get("format_name"),
        "duration_seconds": _f(fmt.get("duration")),
        "bit_rate": _f(fmt.get("bit_rate")),
    }
    if audio:
        info["audio_stream"] = {
            "codec": audio.get("codec_name"),
            "sample_rate": _f(audio.get("sample_rate")),
            "channels": audio.get("channels"),
            "channel_layout": audio.get("channel_layout"),
            "bit_rate": _f(audio.get("bit_rate")),
        }
    if video:
        info["video_stream"] = {
            "codec": video.get("codec_name"),
            "width": video.get("width"),
            "height": video.get("height"),
            "frame_rate": video.get("avg_frame_rate"),
        }
    tags = fmt.get("tags") or {}
    if tags:
        info["container_tags"] = {k: v for k, v in tags.items() if isinstance(v, str)}
    return info


def decode_audio(path: Path):
    """Decode any container to mono float32 @16 kHz as a numpy array."""
    import numpy as np

    ffmpeg = find_binary("ffmpeg")
    if not ffmpeg:
        raise SystemExit(
            "ffmpeg was not found on PATH.\n"
            "Install it (winget install Gyan.FFmpeg / brew install ffmpeg / apt install ffmpeg)\n"
            "or run `pip install imageio-ffmpeg` for a bundled build."
        )
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-threads", "0",
        "-i", str(path),
        "-vn", "-sn", "-dn",
        "-map", "0:a:0",
        "-f", "f32le", "-acodec", "pcm_f32le",
        "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        if "matches no streams" in err or "does not contain any stream" in err:
            raise SystemExit("%s contains no audio stream - nothing to transcribe." % path.name)
        raise SystemExit("ffmpeg failed to decode %s:\n%s" % (path.name, err))
    audio = np.frombuffer(proc.stdout, dtype=np.float32).copy()
    if audio.size == 0:
        raise SystemExit("%s decoded to zero audio samples." % path.name)
    # Guard against NaN/Inf from broken sources; the models dislike them.
    np.nan_to_num(audio, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
    return audio


def encode_wav(audio, path: Path) -> None:
    """Write mono float32 @16 kHz to a 16-bit PCM wav (used by the OpenAI path)."""
    import wave

    import numpy as np

    pcm = np.clip(audio, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())
