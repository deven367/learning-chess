# QUEEN (queen_pawn-8) on lair

[`princeton-nlp/queen_pawn-8`](https://huggingface.co/princeton-nlp/queen_pawn-8) is a chess
LLM: a SmolLM3-3B decoder fine-tuned with cross-attention to an LC0 BT5 board encoder. It
writes a prose analysis of a position and names a move. The weights and the vLLM
inference code ship in the HF repo. This folder installs it on lair and adds a batch
runner that loads the model once and explains many positions.

| File | Purpose |
|---|---|
| `pyproject.toml`, `uv.lock` | The Python env (uv project `queen-runtime`): CUDA 12 wheels only, for lair's driver 570 |
| `setup_lair.sh` | Idempotent install: `uv sync` of that env, model download into `/data/user/demistry/models/queen_pawn-8`, sha256/size checks against `release.json`, GPU smoke test |
| `qpython.sh` | Runs `queen/.venv/bin/python` (override with `QUEEN_VENV`) |
| `batch_explain.py` | Batch runner (JSONL in, JSONL out, resumable) |
| `explain.sbatch` | `sbatch` wrapper for `batch_explain.py` |
| `sample_positions.jsonl` | 8 test positions: openings, tactics, endgames, both colours, one with history |

**The model's explanations and variations can be wrong.** Treat the text as a
suggestion and check it with an engine before you rely on it. The `best_move_uci` is
checked for legality, not for quality.

## Install (once)

Run from a compute node, so uv and HF caches go to `/scratch/local/demistry/.cache`:

```bash
cd /data/user/demistry/chess-learning
srun -A cogneuroai -p general --gres=gpu:L40S:1 --cpus-per-task=8 --mem=64G --time=01:00:00 \
  zsh -c 'queen/setup_lair.sh' > work/logs/setup_lair.log 2>&1
```

The script refuses to run on the login node. It runs `uv sync --project queen --frozen`,
which builds `queen/.venv` (Python 3.12.12) from `queen/uv.lock`, downloads the model
(about 8.4 GiB), verifies the 30 files listed in `release.json`, and runs a BF16 matmul on
the GPU as a smoke test. A rerun skips each step that is already done.

## CUDA 12.8 on lair

Every lair GPU node, both L40S and H100, runs NVIDIA driver 570.195.03, which supports
CUDA 12.8 at most. CUDA 13 wheels need driver 580 or newer, and on driver 570
`torch.cuda.is_available()` returns False for them. **Never install cu13x wheels here.**

The model card pins torch 2.13.0, vLLM 0.27.1 and transformers 5.15.0, built for CUDA 13.
`queen/pyproject.toml` keeps those versions but takes the CUDA 12 builds:

| Package | Version | Source |
|---|---|---|
| torch / torchvision / torchaudio / torchcodec | 2.13.0 / 0.28.0 / 2.11.0 / 0.16.0, `+cu129` | `https://download.pytorch.org/whl/cu129` |
| vllm | 0.27.1+cu129 | `https://wheels.vllm.ai/0.27.1/cu129` |
| NVIDIA libs | `nvidia-*-cu12` 12.9.x | PyPI, pulled in by torch cu129 |
| everything else | the model's `requirements-inference.txt` pins | PyPI, as `constraint-dependencies` |

There is no cu128 build of torch 2.13.0 (the cu128 index stops at torch 2.11.0) or of
vLLM 0.27.1 (it ships a default cu130 wheel and a `+cu129` variant). A CUDA 12.9 runtime
runs on a 12.8 driver under CUDA minor-version compatibility, and the wheels carry native
code for sm_89 (L40S) and sm_90 (H100). The pyproject pins the `+cu129` local versions,
caps `cuda-toolkit`, `cuda-bindings`, `cuda-python` and the unsuffixed `nvidia-*` runtime
packages below 13, and forbids every `nvidia-*-cu13` package, so a `uv lock --upgrade`
fails instead of pulling CUDA 13. torchcodec matters too: its PyPI wheel links
`libnvrtc.so.13` even though its name says nothing about CUDA, and vLLM imports it, so
`setup_lair.sh` also checks every shared library in the venv for CUDA 13 links. `nvidia-cuda-nvdisasm` (a disassembler binary that
CuTe-DSL requires, published only as 13.x) is dropped with an override.

No forward-compatibility libraries are needed. The old `cuda-compat` directory and the
model-dir `.venv` from the first install are no longer used.

To check an env:

```bash
srun -A cogneuroai -p general --gres=gpu:L40S:1 --time=00:10:00 zsh -c \
  'queen/qpython.sh -c "import torch; print(torch.version.cuda, torch.cuda.is_available())"'
uv pip list --python queen/.venv/bin/python | grep -i cu13    # must print nothing
```

The first line must print `12.9 True`. Use `--python`, not `--project`, with `uv pip list`:
uv 0.9 on lair ignores `--project` there and lists some other interpreter. `setup_lair.sh`
runs the same checks and also fails if any shared library in the venv links a `.so.13`
CUDA library. If a dependency change needs a new lock, run `uv lock --project queen` and
rerun `setup_lair.sh`.

Checked against the old cu130 + cuda-compat env on 2026-12-12 (L40S, driver 570.195.03):
`sample_positions.jsonl` (8) and the 128-position throughput file gave byte-identical
`raw_text` and the same `best_move_uci` for all 136 positions. In a paired run on one
lair-g2 GPU with `--chunk 128 --max-num-seqs 128`, alternating the two envs, cu129 did
250.2 and 252.0 pos/min, and cu130 did 243.1 and 238.1. A cu129 run on a busier node
(lair-g3) did 192.4 pos/min, so compare throughput only within one node.

## Single position (upstream `infer.py`)

```bash
cd /data/user/demistry/chess-learning
M=/data/user/demistry/models/queen_pawn-8
srun -A cogneuroai -p general --gres=gpu:L40S:1 --cpus-per-task=8 --mem=64G --time=00:30:00 \
  zsh -c "queen/qpython.sh $M/infer.py --fen 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'"
```

It prints JSON after the vLLM logs. Each call reloads the model, so use the batch
runner for more than a few positions.

## Batch

```bash
cd /data/user/demistry/chess-learning
sbatch queen/explain.sbatch queen/sample_positions.jsonl work/sample_out.jsonl
# extra args go to batch_explain.py, e.g. --temperature 0 --chunk 128 --max-num-seqs 64
```

Logs go to `/data/user/demistry/chess-learning/work/logs/queen-explain-<jobid>.log`.

**Input** (one JSON object per line):

```json
{"id": "g12-ply30", "fen": "<current FEN>", "history": ["<oldest prior FEN>", "...", "<FEN just before>"], "any": "extra keys"}
```

- `id` is the resume key. If it is missing, the runner uses `line-<n>`.
- `history` is optional. It lists the prior FENs in chronological order and excludes the
  current position.
- `game_id` is optional and must be an integer. When present, the request seed equals
  `infer.py --game-id <game_id>` for the same FEN.

**Output** (one JSON object per line, with the extra input keys passed through):

`id, fen, best_move_uci, best_move_san, move_source, text, raw_text, critical_line,
finish_reason, generated_tokens, request_seed, history_len`. A line that fails
validation (bad JSON, illegal FEN, bad history, duplicate id) instead gets
`{"id", "fen", "error": "..."}`, and the run carries on.

`move_source` comes from the bundled `utils/eval_policy.choose_move` ("structured"
policy):

| `move_source` | Meaning |
|---|---|
| `best_move` | Parsed from the model's stated best move |
| `critical_line` | First legal move of the model's critical line |
| `promising_or_analysis` | First legal candidate the model mentioned |
| `random_legal_fallback` | Nothing parseable; a seeded random legal move, as in the Elo evaluation |
| `no_legal_moves` | Checkmate or stalemate; `best_move_uci` is null |
| `<source>_illegal` | Added by this runner: the parsed move was illegal, so `best_move_uci` is null |

**Behaviour:**

- The model loads once. Positions go to vLLM in chunks of `--chunk` (default 64), with
  up to `--max-num-seqs` (default 32) decoding at a time. After each chunk the results
  are appended to the output, flushed and fsynced.
- On a rerun, every `id` already in the output is skipped, including error records.
  Delete an error line to retry it. A torn final line from a crash is truncated
  automatically.
- The request seed is `blake2b(f"{seed}|{game_id or id}|{ply}") mod (2^31-1)`, the same
  scheme as `infer.py`. The base seed is 20260823. The same input therefore gives the
  same seeds, although vLLM batching can still change the sampled text slightly.
- The defaults match the model card: temperature 0.6, top-k 20, top-p 0.95, 2048 max
  tokens, BF16, eager V1, prefix caching off, and the `inference_config.json` prompt.

**History handling:** the bundled encoder (`utils/lc0_planes.py`) fills LC0's 8 board
slots from the current position and the **last 7** prior FENs. With no history it
synthesises those slots from the current board. It computes the repetition flags over
the whole list, so the runner passes `history` through without truncating it. History
never enters the token sequence, so a long list costs nothing. Every entry must be a
FEN, because a list without `/` makes the bundled code read it as UCI plies.

## Measured on lair

All runs used one NVIDIA L40S 48 GB on lair-g2 with driver 570.195.03 and the
original cu130 env through cuda-compat 13.0 (since replaced; see CUDA 12.8 on lair), BF16, temperature 0.6 and 2048 max tokens. Measured on 2026-12-12.

| Run | Positions | Model load | Generate | Throughput | Job wall-clock |
|---|---|---|---|---|---|
| `infer.py`, start FEN | 1 | 9.4 s weights, 16.5 s engine init | — | — | 79.5 s (process) |
| `explain.sbatch` on `sample_positions.jsonl` (defaults) | 8 | 27.4 s | 30.5 s | 15.7 pos/min (186 tok/s) | 66 s |
| same, rerun (resume) | 0 new | — | — | — | 0 s |
| 128 positions, `--chunk 128` (`--max-num-seqs 32`, the default) | 128 | 27.4 s | 74.7 s | **102.8 pos/min** (1,105 tok/s) | 111 s |
| 128 positions, `--chunk 128 --max-num-seqs 128` | 128 | 26.3 s | 30.5 s | **251.5 pos/min** (2,773 tok/s) | 66 s |

- Each position averaged about 650 generated tokens, and every generation stopped
  naturally (`finish_reason: stop`).
- In all 264 batch outputs, `best_move_uci` was legal and `move_source` was
  `best_move`; no fallback was used.
- At `--gpu-memory-utilization 0.72`, vLLM reserves 24 GiB of KV cache, which is
  351k tokens or about 152 sequences of 2,304 tokens.
- With 8 positions, the batch is under-filled, so time is set by the slowest
  generation. For large runs, use `--chunk 256 --max-num-seqs 128`. A value of 128
  departs from the model card's batch capacity of 32. It does not change the
  sampling settings, but vLLM batching can change sampled text slightly.

## Caveats

- **The driver is older than the model card asks for.** The card requires a
  CUDA-13-compatible driver, and lair has 570 (CUDA 12.8). This setup runs the same
  library versions built for CUDA 12.9 instead; see CUDA 12.8 on lair.
- The model card validates only the H100 80GB. The L40S 48GB results above are this
  setup's own check.
- Sampled text is not bit-reproducible across hardware, library versions or batch
  composition.
- The prose is generated by the model and may be wrong. It is not a UCI engine and has
  no search. Example from the sample run: in `scholar-threat` (White's Qh5 and Bc4 both
  hit f7), the model answered 3...d5??, which allows Qxf7#. The move was legal and
  `move_source` was `best_move`, but the move loses at once. At the start position, the
  model's prose also invented a move history.
