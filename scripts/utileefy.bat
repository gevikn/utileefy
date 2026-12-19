@echo off
rem The utileefy CLI, run from the current directory against the repo this
rem scripts folder sits in, so a clone anywhere works without installing.
uv run --quiet --project "%~dp0.." utileefy %*
