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
| `web/static/` | Study app (vanilla HTML/CSS/JS); `uv run chess-learning web serve`. See [Study app](#study-app). |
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

## Study app

A local web app to see and study your analysed games. Stockfish picks the move; the LLM only explains it.

```bash
uv run chess-learning web serve          # builds web/dist, then serves http://127.0.0.1:8765/
uv run chess-learning web build          # just export the bundle (static files, open with any web server)
```

- **Dashboard:** rating trend, Top 5 fixes (each links to matching trainer positions), errors by phase, openings with weak ones flagged, time-management and conversion stats.
- **Trainer:** one critical position at a time from your colour's side. Drag or click your move. It is correct only if it matches Stockfish's move. The bundle has engine numbers only for the best move and your game move, so other tries can't be scored. The reveal shows Stockfish's move (green arrow), your game move (red arrow) with its win% drop, a stepper for the Stockfish line, and the LLM explanation. Paragraphs about your move are highlighted. Grade yourself again/hard/good/easy for spaced repetition, stored in your browser's localStorage. Filters: phase, tag, opening, type, colour, explanation.
- **Positions:** a searchable, filterable list that opens the same study view (`#/pos/<id>`, `?reveal=1` or `?move=<uci>` for deep links).
- **Games:** every reviewed game, with its move list, board and win% graph. Your mistakes are marked on the graph. Click one to jump there and see its study position.
- **Keys:** <kbd>←</kbd>/<kbd>→</kbd> moves or Stockfish line, <kbd>Space</kbd> reveal, <kbd>H</kbd> hint, <kbd>1</kbd>–<kbd>4</kbd> grade, <kbd>F</kbd> flip, <kbd>?</kbd> help.

Explanations come from `work/queen_guided.jsonl` when it exists. There the LLM explains Stockfish's move ("Why Stockfish's move works"), and a `none` match shows Stockfish only. Otherwise they come from `work/queen_outputs.jsonl`, labelled "model's own pick, may disagree", with a check of whether it matches Stockfish. With neither file the app is Stockfish-only. The model's own evaluation sentence is shown greyed out next to Stockfish's number, because it is often wrong.

The build needs the review cache in `work/review/` (`chess-learning review`, or rsync it from lair). It takes about 10 s for 2,500 games and writes about 25 MB, mostly per-game files that load only when opened. The first page load is about 200 KB. It uses no Node and no CDN, and the app is plain HTML/CSS/JS. Piece artwork comes from python-chess (`chess.svg`, Colin M.L. Burnett's set) at build time. If the port is taken, `serve` tries the next free one. Pass `--port`, `--host`, `--out` or `--no-build` to change that behaviour.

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
