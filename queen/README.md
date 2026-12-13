# QUEEN (queen_pawn-8) on lair

[`princeton-nlp/queen_pawn-8`](https://huggingface.co/princeton-nlp/queen_pawn-8) is a chess
LLM: a SmolLM3-3B decoder fine-tuned with cross-attention to an LC0 BT5 board encoder. It
writes a prose analysis of a position and names a move. The weights and the vLLM
inference code ship in the HF repo. This folder installs it on lair and adds a batch
runner that loads the model once and explains many positions.

| File | Purpose |
|---|---|
| `setup_lair.sh` | Idempotent install of the README commands into `/data/user/demistry/models/queen_pawn-8`, plus sha256/size checks against `release.json` |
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

The script refuses to run on the login node. It creates the venv (Python 3.12.12),
downloads the model (about 8.4 GiB), verifies the 30 files listed in `release.json`, and
syncs the pinned environment (torch 2.13.0+cu130, vLLM 0.27.1, transformers 5.15.0). A
rerun skips each step that is already done. The model directory plus its venv take
about 16 GB.

## Single position (upstream `infer.py`)

```bash
M=/data/user/demistry/models/queen_pawn-8
srun -A cogneuroai -p general --gres=gpu:L40S:1 --cpus-per-task=8 --mem=64G --time=00:30:00 \
  zsh -c "$M/.venv/bin/python $M/infer.py --fen 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1'"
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

MEASUREMENTS_PLACEHOLDER

## Caveats

- **The driver is older than the model card asks for.** The card requires a
  CUDA-13-compatible driver. The L40S nodes run driver 570.195.03, which reports CUDA
  12.8. The cu130 wheels still worked here (see the measurements above).
- The model card validates only the H100 80GB. The L40S 48GB results above are this
  setup's own check.
- Sampled text is not bit-reproducible across hardware, library versions or batch
  composition.
- The prose is generated by the model and may be wrong. It is not a UCI engine and has
  no search.
