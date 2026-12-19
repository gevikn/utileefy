#!/bin/sh
# Seed the models volume from the host's transcriber cache, once.
#
# Reading models straight from the Windows host mount runs at ~200 MB/s with no
# caching between runs (15 s per transcription just to read large-v3), so the
# container keeps its own copy in a Docker volume, where reads are local and
# page-cached. Models downloaded later (a model you haven't used before) land
# in the volume.
set -e

# An empty mount (a wrong UTILEEFY_MODELS) copies nothing and is tried again next start.
if [ -d /host-models ] && [ -n "$(ls -A /host-models 2>/dev/null)" ] && [ ! -e /models/.seeded ]; then
    echo "utileefy: copying transcription models from the host cache (one time, a few GB)..."
    # -R keeps the Hugging Face cache's snapshot symlinks as symlinks; -n never
    # overwrites what the volume already has.
    cp -Rn --preserve=timestamps /host-models/. /models/
    touch /models/.seeded
    echo "utileefy: models ready."
fi

exec "$@"
