# syntax=docker/dockerfile:1
# utileefy web UI: image, PDF and Markdown tools plus speaker-attributed
# transcription (GPU when the container is given one, CPU otherwise).
#
#   docker compose up -d --build        # from this folder; see compose.yaml

FROM python:3.11-slim-bookworm

# ffmpeg: audio/video decode + ffprobe · tesseract: pdf ocr · libcairo2: SVG input
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg tesseract-ocr libcairo2 \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first (cached layer): everything except the project itself.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project --all-extras

COPY README.md cli.py ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --all-extras

# CTranslate2 (Whisper) finds the pip-installed CUDA libraries through the
# loader path on Linux; the Windows DLL shim in the transcriber doesn't apply.
ENV PATH="/app/.venv/bin:$PATH" \
    LD_LIBRARY_PATH="/app/.venv/lib/python3.11/site-packages/nvidia/cublas/lib:/app/.venv/lib/python3.11/site-packages/nvidia/cudnn/lib" \
    UTILEEFY_JOBS_ROOT=/data/jobs \
    TRANSCRIBER_CACHE=/models

COPY --chmod=755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN useradd --create-home --uid 1000 utileefy \
 && mkdir -p /data/jobs /data/utileefy-data /models \
 && chown -R utileefy /data /models
USER utileefy

EXPOSE 8765
# Any answer short of a server error means it's up. Redirects aren't followed: with
# sign-in on, a signed-out request is sent to the login page and on to Google.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import http.client as h; c = h.HTTPConnection('127.0.0.1', 8765, timeout=4); c.request('GET', '/api/ops'); raise SystemExit(c.getresponse().status >= 500)"

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["utileefy", "serve", "--host", "0.0.0.0", "--port", "8765", "--no-browser"]
