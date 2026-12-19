# Third-party notices

utileefy's own code is MIT-licensed (see [LICENSE](LICENSE)). It relies on
other people's software, which keeps its own licence. This page lists the
parts whose terms go beyond "keep the copyright notice".

## Python packages

Every package that `uv sync` installs carries its licence in its own
`*.dist-info` folder. Most are MIT, BSD or Apache-2.0. None are GPL or AGPL.
These have weak copyleft and are used unmodified, as separate libraries:

| Package | Licence | Pulled in by |
|---|---|---|
| CairoSVG | LGPL-3.0-or-later | the `svg` extra |
| svglib, python-bidi | LGPL-3.0-or-later / LGPL | xhtml2pdf (Markdown to PDF) |
| pikepdf | MPL-2.0 | PDF split and merge |
| certifi, tqdm | MPL-2.0 | requests, faster-whisper |

Some wheels bundle native libraries under their own licences, listed in each
wheel: pi-heif (libheif, libde265: LGPL-3.0), PyAV (FFmpeg: LGPL-2.1),
pypdfium2 (PDFium: BSD-3-Clause / Apache-2.0).

The optional `cuda` extra installs NVIDIA's cuBLAS and cuDNN libraries,
which are proprietary and redistributable under the
[NVIDIA software licence](https://docs.nvidia.com/cuda/eula/) shipped in
each wheel. Installing them means accepting it.

## The Docker image

`ghcr.io/gevikn/utileefy` is built on `python:3.11-slim-bookworm`
(Debian 12) and also contains:

| Component | Version | Licence |
|---|---|---|
| FFmpeg (Debian package `ffmpeg`) | 7:5.1.9-0+deb12u1 | **GPL-2.0-or-later**. Debian builds it with `--enable-gpl` and links x264 and x265 |
| x264 (`libx264-164`) | 2:0.164.3095+gitbaee400-3 | GPL-2.0-or-later |
| x265 (`libx265-199`) | 3.5-2+b1 | GPL-2.0-or-later |
| Tesseract OCR (`tesseract-ocr`) | 5.3.0-2 | Apache-2.0 |
| Cairo (`libcairo2`) | 1.16.0-7 | LGPL-2.1 or MPL-1.1 |
| NVIDIA cuBLAS, cuDNN, NVRTC | from the `cuda` extra | NVIDIA proprietary, redistributable |
| Python | 3.11 | PSF-2.0 |

utileefy runs FFmpeg as a separate program and does not link to it, so the
GPL applies to FFmpeg itself, not to utileefy.

**Source for the GPL and LGPL packages in the image** is Debian's, for the
versions above. Get it from <https://sources.debian.org> or
<https://snapshot.debian.org>, or with `apt-get source <package>=<version>`
on Debian 12. Each package's full copyright file is in the image at
`/usr/share/doc/<package>/copyright`. If you can't get a source package
that way, open an issue and it will be provided.

## Models

Transcription models download at run time from their publishers (OpenAI
Whisper via Hugging Face, sherpa-onnx releases, speaker-embedding models on
Hugging Face) and are used under their own licences. They are not part of
this repository or the image.
