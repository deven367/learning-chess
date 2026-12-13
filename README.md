# learning-chess

Insights from your own chess.com games, to get from 1280 to 1500 rapid quickly. The repo fetches every game of `martin9987`, reviews it with Stockfish, finds the tactical patterns you keep missing or allowing, and maps each one to chess.com puzzle themes and an over-the-board habit. You then practise those themes on chess.com.

Stockfish decides what counts as a mistake. An optional LLM only explains positions and can be wrong.

## Quick start

Prerequisites: [uv](https://docs.astral.sh/uv/) and a Stockfish binary (`scripts/get_stockfish.sh` downloads one into `bin/`).

```bash
uv sync
bash scripts/get_stockfish.sh
uv run python scripts/fetch_chesscom_games.py martin9987 --out data   # writes data/martin9987/
uv run chess-learning review --workers 12                             # Stockfish review of rapid games (cached)
uv run chess-learning extract                                         # critical positions + puzzles
uv run chess-learning patterns                                        # recurring patterns
uv run chess-learning report                                          # report, with the patterns section
```

Outputs land in `reports/out/` (`report.md`, `report.html`, `patterns.md`, `puzzles.pgn`, `puzzles.csv`) and `work/` (review cache, `critical_positions.jsonl`, `patterns.json`). Both are gitignored. `uv run chess-learning all` runs review, extract, patterns, hints and report in one go.

## Weekly refresh

```bash
uv run chess-learning refresh
```

One command that is cheap to repeat. It runs these steps in order and stops at the first failure:

1. Fetch new chess.com games (incremental).
2. Stockfish-review only the games without a cache entry.
3. Recompute the recurring patterns.
4. Rebuild the report.
5. Publish the results to `web/dist`.

To run it every Monday at 06:00 with a systemd user timer:

```bash
uv sync
systemctl --user link $PWD/deploy/systemd/learning-chess-refresh.service $PWD/deploy/systemd/learning-chess-refresh.timer
systemctl --user enable --now learning-chess-refresh.timer
```

Results appear under `web/dist/`: `report.html`, a phone-friendly `patterns.html`, `data/patterns.json` and `data/insights.json`. The small `insights.json` summary (rating, top 3 patterns, last refresh status) is meant for a dashboard card such as Glance. Flags, locking, the `insights.json` schema and failure statuses are in [docs/refresh.md](docs/refresh.md).

## What the analysis produces

- **Report** (`reports/out/report.html`): your weaknesses ranked by the points they cost per 100 games, openings, time management and conversion, and the positions to study.
- **Recurring patterns** (`reports/out/patterns.md`, `work/patterns.json`): each missed or allowed motif (fork, pin, hung piece, back-rank mate and so on) with its frequency, cost, trend, the chess.com puzzle theme (or a free lichess theme) to practise and one habit. A one-page "top patterns to practise" is made for your phone. Detection rules, the ranking formula and the JSON schema are in [docs/patterns.md](docs/patterns.md).
- **Puzzles** (`reports/out/puzzles.pgn`, `puzzles.csv`): positions from your own games where you went wrong, with Stockfish's line as the solution. Import the PGN into a chess app or the CSV into Anki.

## Study app

A local web app with a spaced-repetition trainer on your critical positions, plus dashboard, positions and game viewer. It works but is no longer under development.

```bash
uv run chess-learning hints        # once: progressive hints (Stockfish depth 18, takes minutes)
uv run chess-learning web serve    # builds web/dist, then serves http://127.0.0.1:8765/
```

Keys: <kbd>H</kbd> hint, <kbd>Space</kbd> show answer, <kbd>S</kbd> skip, <kbd>Enter</kbd> next, <kbd>1</kbd>-<kbd>4</kbd> grade, <kbd>F</kbd> flip, <kbd>?</kbd> help. Progress is stored in the browser and synced between devices through the server (`work/study_progress.json`). The server has no login, so use it only on a private network. Details (flow, mastery rule, sync, flags, phone layout): [docs/study-app.md](docs/study-app.md).

## Repo layout

```text
chess_learning/   CLI and analysis code (review, extract, patterns, hints, report, refresh, web)
scripts/          fetch_chesscom_games.py (stdlib-only, incremental), get_stockfish.sh
deploy/systemd/   weekly refresh service and timer
web/static/       study app (plain HTML/CSS/JS); web/tests/ holds its node tests and browser scripts
reports/          HTML report template (outputs go to reports/out/)
queen/            optional GPU LLM explanations on the lair cluster
tests/            pytest suite
docs/             reference docs: patterns, refresh, study app
data/, work/      fetched games and analysis caches (gitignored)
```

## Development

```bash
STOCKFISH=$PWD/bin/stockfish uv run pytest -q
node --test web/tests/
```

Code moves between machines through git: `origin` is GitHub, and `lair` is a bare repo (`lair:/data/user/demistry/git/chess-learning.git`) used to sync the cluster.

## Optional: LLM explanations on GPU

`queen/` runs the `princeton-nlp/queen_pawn-8` chess LLM on the lair Slurm cluster to explain critical positions in prose. Its output feeds the report (`report --queen work/queen_outputs.jsonl`) and the study app. Setup and usage are in [queen/README.md](queen/README.md).

## Known limitations

- `review` reuses cached games even when `--depth` or `--nodes` changes. Pass `--force` to re-analyse them.
- `report` reads the existing `work/critical_positions.jsonl`. Re-run `extract` after changing filters.
- `refresh` never runs `extract`, `hints` or `web build`, so the study app's position deck stays fixed.
- About 56% of errors get no tactical label, because patterns are only recorded when the rule's follow-through is verified.
- chess.com removed several puzzle themes in Sept 2026 (Defense, Deflection and others) and the current names can't be confirmed from outside the app. Each pattern names a chess.com theme only where one likely still exists, and always a free lichess theme as fallback.
