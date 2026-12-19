#!/usr/bin/env bash
# The utileefy CLI, run from the current directory (so relative paths in the
# arguments mean what you typed) against the repo this scripts folder sits in.
exec uv run --quiet --project "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)" utileefy "$@"
