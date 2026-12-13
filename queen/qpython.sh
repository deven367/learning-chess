#!/bin/bash
# Run the queen runtime's python (the uv project in queen/pyproject.toml).
#   queen/qpython.sh $QUEEN_MODEL_DIR/infer.py --fen '...'
#   queen/qpython.sh queen/batch_explain.py --input in.jsonl --output out.jsonl
# The venv's CUDA wheels are CUDA 12 builds that run on lair's driver 570 (CUDA 12.8)
# natively: no cuda-compat libs, no LD_LIBRARY_PATH changes.
# QUEEN_VENV overrides the venv (default: queen/.venv next to this script).
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="${QUEEN_VENV:-$HERE/.venv}"
if [ ! -x "$VENV/bin/python" ]; then
  echo "qpython.sh: no venv at $VENV; on a compute node run: uv sync --project $HERE --frozen" >&2
  exit 2
fi
exec "$VENV/bin/python" "$@"
