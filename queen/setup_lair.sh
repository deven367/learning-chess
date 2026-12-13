#!/bin/bash
# Idempotent install of princeton-nlp/queen_pawn-8 on lair.
#
# Run on a COMPUTE node so uv/hf caches land in /scratch/local/demistry/.cache:
#   srun -A cogneuroai -p general --gres=gpu:L40S:1 --cpus-per-task=8 --mem=64G --time=01:00:00 \
#        zsh -c 'queen/setup_lair.sh'            # optional arg: model dir
#
# Steps (each a no-op when already done):
#   1. uv sync --project queen --frozen  -> queen/.venv, from queen/uv.lock. lair's GPU nodes
#      run driver 570 = CUDA 12.8, so the lock holds CUDA 12 wheels only: never cu13x, and no
#      cuda-compat / LD_LIBRARY_PATH libraries.
#   2. hf download princeton-nlp/queen_pawn-8 --local-dir $DIR   (resumable)
#   3. sha256 + size check of every file against $DIR/release.json
#   4. smoke test: CUDA 12 torch sees the GPU, BF16 matmul, imports, no cu13 packages
set -euo pipefail

DIR="${1:-/data/user/demistry/models/queen_pawn-8}"
REPO="princeton-nlp/queen_pawn-8"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="${QUEEN_VENV:-$HERE/.venv}"
PY="$VENV/bin/python"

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
echo "[setup] model dir: $DIR  venv: $VENV  host: $(hostname)  uv: $(uv --version)"

# uv sync is itself idempotent: it only installs what differs from uv.lock.
echo "[setup] uv sync --project $HERE --frozen"
UV_PROJECT_ENVIRONMENT="$VENV" uv sync --project "$HERE" --frozen

# hf download is itself idempotent/resumable (skips files already up to date).
echo "[setup] hf download $REPO"
"$VENV/bin/hf" download "$REPO" --local-dir "$DIR"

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

QUEEN_VENV="$VENV" "$HERE/qpython.sh" - <<'EOF'
import importlib.metadata as md
import os
import torch
assert "cuda-compat" not in os.environ.get("LD_LIBRARY_PATH", ""), "cuda-compat on LD_LIBRARY_PATH"
cu = torch.version.cuda
ok = torch.cuda.is_available()
print("[setup] torch", torch.__version__, "cuda", cu, "| cuda available:", ok)
assert cu and cu.startswith("12."), f"expected a CUDA 12 torch build, got {cu}"
names = {d.metadata["Name"].lower(): d.version for d in md.distributions()}
cu13 = sorted(n for n, v in names.items()
              if "cu13" in n or (n.startswith(("nvidia-cuda-runtime", "cuda-toolkit")) and v.startswith("13")))
assert not cu13, f"CUDA 13 packages in the venv: {cu13}"
# A package name need not say cu13 (PyPI torchcodec 0.16.0 links libnvrtc.so.13), so also
# check what every shared library in the venv links against.
import pathlib, re, sysconfig
from elftools.elf.dynamic import DynamicSection
from elftools.elf.elffile import ELFFile
pat = re.compile(r"lib(cudart|nvrtc|cublas|cudnn|cusparse|cufft|curand|cusolver|nvJitLink|nccl|nvshmem|cupti)\w*\.so\.13")
linked13 = set()
for p in pathlib.Path(sysconfig.get_paths()["purelib"]).rglob("*.so*"):
    try:
        with p.open("rb") as f:
            if f.read(4) != b"\x7fELF":
                continue
            f.seek(0)
            for sec in ELFFile(f).iter_sections():
                if isinstance(sec, DynamicSection):
                    linked13 |= {f"{p.name} -> {t.needed}" for t in sec.iter_tags()
                                 if t.entry.d_tag == "DT_NEEDED" and pat.search(t.needed)}
    except Exception:  # unreadable or odd ELF: skip
        continue
assert not linked13, f"libraries linked against CUDA 13: {sorted(linked13)}"
print("[setup] no CUDA 13 packages or CUDA-13-linked libraries in the venv")
if ok:
    x = torch.ones(1024, 1024, device="cuda", dtype=torch.bfloat16)
    print("[setup]", torch.cuda.get_device_name(), "| bf16 matmul ok:", float((x @ x)[0, 0]) == 1024.0)
else:
    print("[setup] bf16 matmul skipped (no GPU visible)")
EOF
QUEEN_VENV="$VENV" "$HERE/qpython.sh" -c 'import vllm, transformers, chess; print("[setup] vllm", vllm.__version__, "| transformers", transformers.__version__, "| chess", chess.__version__)'
echo "[setup] done"
