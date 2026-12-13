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

# 6. CUDA forward compatibility. The pinned wheels are cu130 (need driver >= 580); lair's
#    nodes run 570.x (CUDA 12.8). NVIDIA's cuda-compat package ships a newer user-space
#    libcuda that datacenter GPUs (L40S, H100) can use on an older kernel driver. It is
#    unpacked (no root) into $DIR/cuda-compat; queen/qpython.sh puts it on LD_LIBRARY_PATH.
COMPAT_DEB="cuda-compat-13-0_580.95.05-0ubuntu1_amd64.deb"
COMPAT_URL="https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2204/x86_64/$COMPAT_DEB"
COMPAT_DIR="$DIR/cuda-compat"
export QUEEN_MODEL_DIR="$DIR"   # for qpython.sh
DRV="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -1 || true)"
if [ -n "$DRV" ] && [ "${DRV%%.*}" -lt 580 ] && [ ! -e "$COMPAT_DIR/libcuda.so.1" ]; then
  echo "[setup] driver $DRV < 580: installing $COMPAT_DEB into $COMPAT_DIR"
  TMP="$(mktemp -d "${XDG_CACHE_HOME:-/tmp}/queen-compat.XXXXXX")"
  curl -fsSL -o "$TMP/$COMPAT_DEB" "$COMPAT_URL"
  dpkg-deb -x "$TMP/$COMPAT_DEB" "$TMP/x"
  mkdir -p "$COMPAT_DIR"
  cp -a "$TMP"/x/usr/local/cuda-*/compat/. "$COMPAT_DIR/"
  rm -rf "$TMP"
fi
[ -e "$COMPAT_DIR/libcuda.so.1" ] && echo "[setup] cuda-compat: $(ls "$COMPAT_DIR" | tr '\n' ' ')"

"$(dirname "$0")/qpython.sh" -c 'import torch; ok = torch.cuda.is_available(); print("[setup] torch", torch.__version__, "cuda", torch.version.cuda, "| cuda available:", ok); x = torch.ones(1024, 1024, device="cuda", dtype=torch.bfloat16) if ok else None; print("[setup] bf16 matmul ok:", float((x @ x)[0, 0]) == 1024.0 if ok else "skipped (no GPU)")'
"$(dirname "$0")/qpython.sh" -c 'import vllm, transformers, chess; print("[setup] vllm", vllm.__version__, "| transformers", transformers.__version__, "| chess", chess.__version__)'
echo "[setup] done"
