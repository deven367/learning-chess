# chess-learning

Tools to help chess.com user `martin9987` cross 1500 rapid (current ~1280, peak 1414).

The pipeline:
1. **Fetch** every game from the public chess.com API.
2. **Review** each game with Stockfish to find your mistakes, then build a weakness report and puzzles from your own blunders.
3. **Explain** the critical positions in plain English with the `princeton-nlp/queen_pawn-8` chess LLM on the lair cluster.

Stockfish decides what counts as a mistake. The LLM only explains positions. Its explanations can be wrong, so the report flags every case where its move disagrees with Stockfish.

## Layout

| path | what |
|---|---|
| `scripts/fetch_chesscom_games.py` | Stdlib-only scraper with incremental sync. The same script ships as the `chesscom-games` Claude skill. |
| `scripts/get_stockfish.sh` | Downloads the official Stockfish binary into `bin/`. |
| `chess_learning/` | `uv run chess-learning review / extract / report / all` |
| `queen/` | Lair install, batch runner and sbatch script for queen_pawn-8. See [queen/README.md](queen/README.md). |
| `tests/` | `uv run pytest -q` |

## Run it

Locally, or on any lair compute node, always inside the project's uv venv:

```bash
uv sync
uv run python scripts/fetch_chesscom_games.py martin9987 --out data   # writes data/martin9987/
bash scripts/get_stockfish.sh
uv run chess-learning all --workers 12 --max 300                      # all rapid games
# outputs: reports/out/report.{md,html}, reports/out/puzzles.{pgn,csv}, work/critical_positions.jsonl
```

To add LLM explanations on lair (one L40S, about 250 positions/min with `--max-num-seqs 128`):

```bash
mkdir -p work/logs
sbatch queen/explain.sbatch work/critical_positions.jsonl work/queen_outputs.jsonl --chunk 128 --max-num-seqs 128
uv run chess-learning report --queen work/queen_outputs.jsonl
```

## Using the output

- **Study the Top 5 list in the report.** It ranks your weaknesses by the points they cost per 100 games.
- **Import `puzzles.pgn` into a chess app, or `puzzles.csv` into Anki.** Each puzzle is a position from your own games where you went wrong, and the solution is Stockfish's line.
- **Re-run the pipeline every few weeks.** The fetch and review are incremental, so new games are added and you can watch the error rates move.

## Known limitations

- `review` reuses cached games even when `--depth` or `--nodes` changes. Pass `--force` to re-analyse them.
- `report` reads the existing `work/critical_positions.jsonl`. Re-run `extract` after changing filters.

## Git remotes

Code moves between machines via git:
- `origin` is GitHub.
- `lair` is `lair:/data/user/demistry/git/chess-learning.git`.
- The lair working copy is `/data/user/demistry/chess-learning`.
