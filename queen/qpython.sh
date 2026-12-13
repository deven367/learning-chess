#!/bin/bash
# Run the queen_pawn-8 venv python with CUDA forward-compat libs on LD_LIBRARY_PATH
# (needed on lair: driver 570 / CUDA 12.8 vs the cu130 wheels; see setup_lair.sh).
#   queen/qpython.sh $QUEEN_MODEL_DIR/infer.py --fen '...'
#   queen/qpython.sh queen/batch_explain.py --input in.jsonl --output out.jsonl
M="${QUEEN_MODEL_DIR:-/data/user/demistry/models/queen_pawn-8}"
if [ -e "$M/cuda-compat/libcuda.so.1" ]; then
  export LD_LIBRARY_PATH="$M/cuda-compat${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
exec "$M/.venv/bin/python" "$@"
