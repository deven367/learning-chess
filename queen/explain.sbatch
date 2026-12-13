#!/bin/zsh
# Batch-explain chess positions with queen_pawn-8 on one L40S.
#   cd /data/user/demistry/chess-learning
#   mkdir -p work/logs   # Slurm opens --output before the script runs
#   sbatch queen/explain.sbatch <in.jsonl> <out.jsonl> [extra batch_explain.py args...]
# Relative paths resolve against the submit directory. Rerunning resumes (skips done ids).
# H100 fallback: sbatch --gres=gpu:H100:1 -w lair-g1 queen/explain.sbatch ...
#SBATCH --job-name=queen-explain
#SBATCH --account=cogneuroai
#SBATCH --partition=general
#SBATCH --gres=gpu:L40S:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=64G
#SBATCH --time=02:00:00
#SBATCH --output=/data/user/demistry/chess-learning/work/logs/queen-explain-%j.log
set -eu

if (( $# < 2 )); then
  echo "usage: sbatch queen/explain.sbatch <in.jsonl> <out.jsonl> [batch_explain.py args...]" >&2
  exit 2
fi
IN="$1"; OUT="$2"; shift 2
REPO="${QUEEN_REPO:-/data/user/demistry/chess-learning}"
MODEL_DIR="${QUEEN_MODEL_DIR:-/data/user/demistry/models/queen_pawn-8}"
cd "${SLURM_SUBMIT_DIR:-$REPO}"

echo "[sbatch] job ${SLURM_JOB_ID:-local} on $(hostname) at $(date -Is)"
echo "[sbatch] commit $(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo '?')  in=$IN out=$OUT"
echo "[sbatch] caches: HF_HOME=${HF_HOME:-unset} TRITON_CACHE_DIR=${TRITON_CACHE_DIR:-unset}"
nvidia-smi --query-gpu=name,driver_version,memory.used,memory.total --format=csv
nvidia-smi | sed -n '3p'   # header line with driver + CUDA version

start=$(date +%s)
rc=0
QUEEN_MODEL_DIR="$MODEL_DIR" "$REPO/queen/qpython.sh" "$REPO/queen/batch_explain.py" \
  --model-dir "$MODEL_DIR" --input "$IN" --output "$OUT" "$@" || rc=$?
echo "[sbatch] exit $rc, wall-clock $(( $(date +%s) - start ))s; output lines: $(wc -l < "$OUT")"
nvidia-smi --query-compute-apps=pid,used_memory --format=csv
exit $rc
