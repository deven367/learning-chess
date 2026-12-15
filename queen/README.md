# QUEEN (queen_pawn-8) on lair

> This directory documents the author's own Slurm cluster (`lair`). The paths and job scripts are
> specific to that cluster, and nothing in the main pipeline needs any of it. Treat it as a worked example.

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
| `guided_explain.py` | Makes the model explain **Stockfish's** move for each critical position (steered sampling, Stockfish-checked tiers, frontend JSON) |
| `guided.sbatch` | `sbatch` wrapper for `guided_explain.py` (defaults: `work/critical_positions.jsonl` → `work/queen_guided.jsonl`) |
| `pilot_report.py` | Summarises a `--dump-samples` file: best-of-k vs prompt-hint hit rates and prose-quality proxies |

**The model's explanations and variations can be wrong.** Treat the text as a
suggestion and check it with an engine before you rely on it. The `best_move_uci` is
checked for legality, not for quality.

## Install (once)

Run from a compute node, so uv and HF caches go to `/scratch/local/demistry/.cache`:

```bash
cd /data/user/demistry/chess-learning
mkdir -p work/logs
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

## Explaining Stockfish's move (`guided_explain.py`)

Without steering, a single sample names Stockfish's best move in 219 of 300 critical
positions (73%). The rest of the time the model explains a move of its own choosing. The
guided runner treats Stockfish as ground truth. It steers the model towards the input's
`best_uci` and keeps only explanations whose parsed `BEST_MOVE` is that move. It also checks
the result against Stockfish 19 (MultiPV 3, depth 16).

```bash
cd /data/user/demistry/chess-learning
mkdir -p work/logs   # Slurm opens --output before the script runs
sbatch queen/guided.sbatch                       # work/critical_positions.jsonl -> work/queen_guided.jsonl
sbatch queen/guided.sbatch in.jsonl out.jsonl --schedule native:4,native:16 --until exact
```

Logs go to `work/logs/queen-guided-<jobid>.log`. A rerun skips ids already in the
output. Results are appended and fsynced per `--chunk` (100) positions. The model loads
once, and Stockfish (4 engines × 2 threads) runs while the model loads and decodes.

### Two ways to steer, measured on 60 positions

The pilot took every 5th line of `critical_positions.jsonl` (60 positions) and generated
8 native, 4 `hint` and 4 `hintb` samples for each one, with no early stop (job 239105,
one L40S, temperature 0.6, 960 generations, 228 s). The table is
`queen/pilot_report.py work/pilot/pilot_samples.jsonl`.

- **(a) best-of-k, native prompt.** Uses the model's own prompt with distinct seeds and
  keeps a sample whose `BEST_MOVE` equals the target.
- **(b) prompt hint.** The target move is written in the model's own POV tokens, which
  `Translator.move` builds and the tokenizer keeps as single special tokens:
  `Analyze the position carefully and explain why <PIECE_MK><SQUARE_36><SQUARE_45> is the best move for player.`
  The variant `hintb` appends ` The best move is <tokens>.` to the native prompt.

| Method | Exact per sample | Positions exact in first k samples | Exact and mentions played move, k = max |
|---|---|---|---|
| (a) native | 72.9% | k=1 42/60, k=2 48, k=4 54, k=8 55 | 33/60 |
| (b) `hint` | **94.2%** | k=1 **56/60**, k=2 58, k=4 59 | 38/60 (k=4) |
| (b) `hintb` | 94.2% | k=1 57/60, k=2 59, k=3 60 | 34/60 (k=4) |

Prose-quality proxies, over samples whose `BEST_MOVE` is exactly the target:

| Method (exact samples) | n | All 5 sections | ANALYSIS "best move is" = BEST_MOVE | Critical line fully legal | Move phrases that replay legally | Median \|model win% − Stockfish\| | Mentions played move | Tokens |
|---|---|---|---|---|---|---|---|---|
| (a) native | 350 | 100% | 95.7% | 93.4% | 85.0% | 6.0 | 50.6% | 740 |
| (b) `hint` | 226 | 100% | **96.0%** | 92.5% | 84.8% | 6.1 | 48.7% | 741 |
| (b) `hintb` | 226 | 100% | 86.7% | 91.2% | 85.0% | 5.4 | 46.9% | 734 |

- **The hint is followed, and the prose still argues for the move.** With `hint`, the
  analysis paragraph says "The best move is …" about the hinted move in 96% of samples,
  the same rate at which native samples agree with themselves. Its critical lines are as
  legal and its text is the same length. No sample refers to the prompt or "the given
  move". `hintb` matches the target as often, but its prose contradicts its own
  `BEST_MOVE` in 13% of samples, so it is not used.
- In one pilot position, the hint never matched. The target (`a7a6`, from the input's
  depth-13 Stockfish) was not even in depth-16 Stockfish's top three. The model kept
  playing other moves.
- **Decision:** combine the two methods. The default schedule is `hint:4,hint:8,native:8`
  with `--until exact_played`:
  1. Four hinted samples for every position.
  2. Eight more hinted samples, only for positions that still lack an exact sample which
     also mentions the player's actual move.
  3. Eight native samples, only for positions still in that state.

  The chosen sample is ranked by tier (exact, then near, then none), then by whether it
  mentions the played move, then by `finish_reason == "stop"`, then by the smaller win%
  gap, then by generation order. `--schedule native:4,native:16 --until exact` reproduces
  pure (a).

### Tiers

| `match` | Meaning |
|---|---|
| `exact` | Parsed `BEST_MOVE` == `target_uci` (the input's `best_uci`) |
| `near` | `BEST_MOVE` is one of depth-16 Stockfish's MultiPV-3 moves and is within 3 win% (`--near-win`) of its top move. The win% uses the same lichess curve as `chess_learning.analysis.winp`. `explained_win_gap` holds the gap. |
| `none` | Neither tier matched. `explained_*`, `text`, `raw_text`, `finish_reason`, `generated_tokens` and `request_seed` are null, the sections are empty strings, `critical_line_san` is `[]`, and `method` lists the methods tried. The frontend shows Stockfish only. |

### Output (`work/queen_guided.jsonl`)

Each record carries every input key plus:

- `target_uci`, `target_san`, `match`, `explained_uci`, `explained_san`
- `explained_win_gap`: an extra key; 0 for exact, otherwise the gap for near
- `samples_tried`, `method` (`best_of_k` or `prompt_hint`), `mentions_played`
- `sections` and `sections_san`, each holding `analysis`, `best_move`, `critical_line`,
  `promising_moves` and `evaluation`
- `critical_line_san`, `text`, `raw_text`, `finish_reason`, `generated_tokens`,
  `request_seed`

Bad input lines get `error` instead; so do lines whose `best_uci` is missing or illegal.

- `mentions_played` is true when the player's `played_uci` appears as a legal root move
  in ANALYSIS, BEST_MOVE or PROMISING_MOVES.
- `sections_san` replays the move tokens. Each move is tried at the newest position of the
  current variation first, then at earlier positions; after `1...` the root is tried
  first. That turns "white king d5-e6" into `Ke6` and "black rook d8 takes white rook d6"
  into `Rxd6`. A phrase that does not replay legally keeps its decoded words. About 85%
  of move phrases replay. The rest are mostly moves after the model's line has already
  gone illegal.
- `request_seed`: the first native sample uses `batch_explain.py`'s seed. Every other
  sample hashes `<id>#<method><i>` into the key.

### Full run: 300 critical positions

Job 239124 used one L40S on lair-g3, the default schedule, temperature 0.6 and
`--max-num-seqs 128`. Measured on 2026-12-12.

| `match` | Count | Note |
|---|---|---|
| exact | **297** (99.0%) | 290 from `prompt_hint`, 7 from `best_of_k` |
| near | 1 | Explains Kg6 for target d5; the win% gap is 0.05 |
| none | 2 | Qxf2 and a6. Neither was matched in 20 samples. a6 (depth-13 input) is not in depth-16 Stockfish's top 3. |

| Metric | Value |
|---|---|
| `mentions_played` | 210 / 300 |
| Samples per position | Mean 10.05; histogram {4: 171, 12: 31, 20: 98} |
| Generations | 3,016, 2.18 M tokens, 3,199 tok/s |
| Model load | 73.8 s |
| Generate | 682 s, **26.4 positions/min** |
| Job wall-clock | 778 s |
| Rerun (resume) | `processed 0`, 3 s |

- **The cost goes to chasing the played move, not to matching Stockfish.** Stage 1 alone
  (4 hinted samples) already gives an exact sample in almost every position. The 12 and
  20 sample counts are positions whose exact samples never mention the player's move.
  `--until exact` stops at the first exact sample. It needs about 4 samples per position
  and runs about 2.5 times faster, at the cost of fewer explanations that mention the
  played move.
- The pilot run, without early stop, took 228 s to generate 960 samples.
- About 85% of the model's move phrases replay legally to SAN.
- `--rebuild` re-derives `text`, `sections`, `sections_san` and `critical_line_san` from
  `raw_text` without a GPU, for example after a parser change:

  ```bash
  srun -A cogneuroai -p general --cpus-per-task=2 --mem=8G --time=00:10:00 \
    zsh -c 'queen/qpython.sh queen/guided_explain.py --rebuild --output work/queen_guided.jsonl'
  ```

**Caveats.**

- The explanation now argues for the right move, but its variations and its EVALUATION
  prose are still unverified model text.
- The example record's critical line reads `Ke6 R8xd4 Rh8#`: the model gives the
  opponent a reply that allows mate and does not notice the mate. `critical_line_san`
  stops at the mate.
- Show Stockfish's eval next to the explanation, not the model's number.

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
