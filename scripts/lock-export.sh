#!/usr/bin/env bash
# Writes requirements-lock.txt, the pinned and hashed set the Dockerfile installs, from uv.lock.
# Run after every `uv lock`. Fails when uv.lock is out of date with pyproject.toml.
set -euo pipefail
cd "$(dirname "$0")/.."

uv export --locked --no-emit-project \
  --extra assistant --extra langgraph --extra s3 \
  --extra modules --extra youtube --extra slack \
  --output-file requirements-lock.txt >/dev/null
