#!/bin/sh
set -eu
cd "$(dirname "$0")"
exec docker run -i --rm --pull=never --cpus=2 --memory=1500m \
  --network container:ak-m3-pg-01a29d0a --read-only --cap-drop ALL \
  --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,size=64m \
  -v "$PWD/eval30:/lab:ro" -v "$PWD/reader:/lab/output:ro" \
  -v "$PWD/output/knowledge-m3-local/models:/lab/output/knowledge-m3-local/models:ro" \
  -v "$PWD/lib:/deps:ro" -w /lab -e PYTHONPATH=/deps:/lab/ai-knowledge/src:/lab/ai-knowledge/tools \
  -e OPENBLAS_NUM_THREADS=1 python:3.12-slim-bookworm python -B ai-knowledge/tools/m3_console.py "$@"
