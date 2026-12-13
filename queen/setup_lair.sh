#!/bin/bash
# Idempotent install of princeton-nlp/queen_pawn-8 (README "Run" commands) on lair.
#
# Run on a COMPUTE node so uv/hf caches land in /scratch/local/demistry/.cache:
#   srun -p general --gres=gpu:L40S:1 --cpus-per-task=8 --mem=64G --time=01:00:00 \
#        zsh -c 'queen/setup_lair.sh'            # optional arg: model dir
#
# Steps (each skipped when already done):
#   1. uv venv --python 3.12.12 $DIR/.venv
#   2. huggingface-hub==1.27.0 into the venv
#   3. hf download princeton-nlp/queen_pawn-8 --local-dir $DIR   (resumable)
#   4. sha256 + size check of every file against $DIR/release.json
#   5. uv pip sync requirements-inference.txt  (re-run only when the lock changes)
set -euo pipefail

DIR="${1:-/data/user/demistry/models/queen_pawn-8}"
REPO="princeton-nlp/queen_pawn-8"
PY="$DIR/.venv/bin/python"

if [ ! -d /scratch/local ]; then
  echo "ERROR: /scratch/local missing: run this on a compute node via srun ... zsh -c '...'" >&2
  exit 2
fi
case "${UV_CACHE_DIR:-}:${HF_HOME:-}" in
  /scratch/local/*:/scratch/local/*) ;;
  *) echo "ERROR: UV_CACHE_DIR/HF_HOME not on /scratch/local (env.zsh not sourced?); use zsh -c" >&2
     exit 2 ;;
esac
command -v uv >/dev/null || { echo "ERROR: uv not on PATH" >&2; exit 2; }

mkdir -p "$DIR"
echo "[setup] model dir: $DIR  host: $(hostname)  uv: $(uv --version)"

if [ ! -x "$PY" ]; then
  echo "[setup] creating venv"
  uv venv --python 3.12.12 "$DIR/.venv"
fi

if ! "$PY" -c 'import huggingface_hub as h; assert h.__version__ == "1.27.0"' 2>/dev/null; then
  echo "[setup] installing huggingface-hub==1.27.0"
  uv pip install --python "$PY" huggingface-hub==1.27.0
fi

# hf download is itself idempotent/resumable (skips files already up to date).
echo "[setup] hf download $REPO"
"$DIR/.venv/bin/hf" download "$REPO" --local-dir "$DIR"

echo "[setup] verifying checksums from release.json"
"$PY" - "$DIR" <<'EOF'
import hashlib, json, sys
from pathlib import Path
root = Path(sys.argv[1])
files = json.loads((root / 'release.json').read_text())['files']
bad = []
for rel, meta in sorted(files.items()):
    p = root / rel
    if not p.is_file():
        bad.append(f'missing {rel}'); continue
    if p.stat().st_size != meta['bytes']:
        bad.append(f'size {rel}: {p.stat().st_size} != {meta["bytes"]}'); continue
    h = hashlib.sha256()
    with p.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 24), b''):
            h.update(chunk)
    if h.hexdigest() != meta['sha256']:
        bad.append(f'sha256 {rel}')
if bad:
    print('\n'.join(bad)); sys.exit(1)
print(f'[setup] {len(files)} files OK')
EOF

REQ="$DIR/requirements-inference.txt"
STAMP="$DIR/.venv/.queen-requirements.sha256"
REQ_SHA="$(sha256sum "$REQ" | cut -d' ' -f1)"
if [ "$(cat "$STAMP" 2>/dev/null || true)" != "$REQ_SHA" ]; then
  echo "[setup] uv pip sync $REQ"
  uv pip sync --python "$PY" "$REQ"
  echo "$REQ_SHA" > "$STAMP"
else
  echo "[setup] requirements already synced"
fi

"$PY" -c 'import torch, vllm, transformers, chess; print("[setup] torch", torch.__version__, "cuda", torch.version.cuda, "| vllm", vllm.__version__, "| transformers", transformers.__version__, "| cuda available:", torch.cuda.is_available())'
echo "[setup] done"
