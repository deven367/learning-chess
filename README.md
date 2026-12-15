# learning-chess

Insights from your own chess.com games. The repo fetches every game you have played, reviews each one with Stockfish, finds the tactical patterns you keep missing or allowing, and maps each one to puzzle themes and an over-the-board habit. You then practise those themes on chess.com or lichess.

Stockfish decides what counts as a mistake. An optional LLM only explains positions and can be wrong.

![The report: the top five things to fix, ranked by points lost per 100 games](docs/screenshots/report.png)

<p>
  <img src="docs/screenshots/study-dashboard.png" width="49%" alt="Study app dashboard: rating, peak, distance to the goal and the rating chart">
  <img src="docs/screenshots/study-trainer.png" width="49%" alt="Study app trainer: a position from your own game with two hints revealed">
</p>
<p>
  <img src="docs/screenshots/patterns-phone.png" width="30%" alt="Phone page: your top patterns to practise this month">
  <img src="docs/screenshots/study-phone.png" width="30%" alt="Study app trainer on a phone">
</p>

## Quick start

Prerequisites: [uv](https://docs.astral.sh/uv/) and a Stockfish binary. `scripts/get_stockfish.sh` downloads one into `bin/` on Linux x86-64. On other systems install it yourself (`brew install stockfish`, `sudo apt install stockfish`); any `stockfish` on your `PATH` is picked up.

```bash
git clone https://github.com/deven367/learning-chess && cd learning-chess
uv sync
bash scripts/get_stockfish.sh
uv run python scripts/fetch_chesscom_games.py <username> --out data   # writes data/<username>/
uv run chess-learning all                                             # review, extract, patterns, hints, report
```

Open `reports/out/report.html` when it finishes. The review is the slow step: it runs Stockfish on every position of every rapid game, then caches the result in `work/`, so later runs are quick. Useful flags:

- `--last 300` reviews only your most recent games.
- `--time-class blitz` (or `bullet`, `daily`, `all`) if you do not play rapid.
- `--workers N` sets how many Stockfish processes run in parallel (default 12).
- `--goal 1800`, placed before the subcommand (`uv run chess-learning --goal 1800 all`), sets the rating goal shown in the report. The default is 1500.

Outputs land in `reports/out/` (`report.md`, `report.html`, `patterns.md`, `puzzles.pgn`, `puzzles.csv`) and `work/` (review cache, `critical_positions.jsonl`, `patterns.json`). Both are gitignored. `all` runs `review`, `extract`, `patterns`, `hints` and `report` in order; each is also a subcommand of its own.

## Use it with an AI agent

The repo ships an [AGENTS.md](AGENTS.md) that tells a coding agent (Claude Code, Codex and similar) how to set everything up. Give it your username and it takes it from there:

> Clone https://github.com/deven367/learning-chess, read AGENTS.md, and set it up for my chess.com account `<username>`.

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

To run it every Monday at 06:00 with a systemd user timer (the unit files assume the repo is at `~/projects/learning-chess`; edit them if yours is elsewhere):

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
queen/            optional GPU LLM explanations (the author's cluster setup)
tests/            pytest suite
docs/             reference docs: patterns, refresh, study app; screenshots
data/, work/      fetched games and analysis caches (gitignored)
```

## Development

```bash
STOCKFISH=$PWD/bin/stockfish uv run pytest -q
node --test web/tests/
```

The README screenshots are regenerated with `web/tests/readme_shots.mjs`; its header says how. Contributions are welcome. Keep game data out of commits, and read [AGENTS.md](AGENTS.md) for the rules a change is held to.

## Optional: LLM explanations on GPU

`queen/` runs the `princeton-nlp/queen_pawn-8` chess LLM on a Slurm GPU cluster to explain critical positions in prose. Its output feeds the report (`report --queen work/queen_outputs.jsonl`) and the study app. The scripts and paths there are written for the author's cluster, so treat [queen/README.md](queen/README.md) as a worked example. Nothing else in the repo needs it.

## Known limitations

- Only chess.com accounts are supported. lichess games are not fetched; lichess appears only as a free place to practise puzzle themes.
- `review` reuses cached games even when `--depth` or `--nodes` changes. Pass `--force` to re-analyse them.
- `report` reads the existing `work/critical_positions.jsonl`. Re-run `extract` after changing filters.
- `refresh` never runs `extract`, `hints` or `web build`, so the study app's position deck stays fixed.
- About 56% of errors get no tactical label, because patterns are only recorded when the rule's follow-through is verified.
- chess.com removed several puzzle themes in Sept 2026 (Defense, Deflection and others) and the current names can't be confirmed from outside the app. Each pattern names a chess.com theme only where one likely still exists, and always a free lichess theme as fallback.

## Licence

MIT, see [LICENSE](LICENSE). The code depends on [python-chess](https://github.com/niklasf/python-chess) and [Stockfish](https://stockfishchess.org/), both GPL-3.0; Stockfish is downloaded at setup, not bundled. Game data comes from chess.com's public API. This project is not affiliated with chess.com or lichess.
