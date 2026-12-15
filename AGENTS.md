# AGENTS.md

Guide for coding agents working in this repo. People should start with [README.md](README.md).

## What this is

`chess-learning` turns a player's chess.com games into a Stockfish-backed improvement plan: a report, the tactical patterns they keep missing or allowing (each with a puzzle theme to practise and one habit), puzzles from their own games, and a local study app.

## Setting it up for a person

When someone asks you to set this up or to analyse their games:

1. Ask one question: "What is your chess.com username?" Do not guess it. Only chess.com is supported. If they only play on lichess, say that lichess games cannot be fetched yet and stop.
2. From the repo root, run:

   ```bash
   uv sync
   bash scripts/get_stockfish.sh      # Linux x86-64 only; elsewhere: brew install stockfish / sudo apt install stockfish
   uv run python scripts/fetch_chesscom_games.py <username> --out data
   uv run chess-learning all          # review, extract, patterns, hints, report
   ```

   - `all` analyses rapid games. Check `counts_by_time_class` in `data/<username in lower case>/manifest.json`; if they mostly play something else, add `--time-class blitz` (or `bullet`, `daily`).
   - The review runs Stockfish on every position and is the slow step. Let it finish. It is cached in `work/review/`, so re-running is cheap. `--last 300` limits it to recent games and `--workers N` sets the number of Stockfish processes (default 12; use at most the CPU count).
   - The report is titled around a rating goal, 1500 by default. If the person has a different goal, pass it before the subcommand: `uv run chess-learning --goal 1800 all`.
3. When it finishes, tell the person:
   - their top three patterns, taken from `reports/out/patterns.md`
   - that the full report is `reports/out/report.html`
   - that `uv run chess-learning web serve` opens the study app at http://127.0.0.1:8765/
4. For later updates, `uv run chess-learning refresh` fetches new games, reviews only those and rebuilds the patterns and report. With one player under `data/` it needs no flags.

## Rules

- Stockfish is the ground truth for what counts as a mistake. LLM text (`queen/` output) only explains and can be wrong; never present it as fact.
- `data/`, `work/`, `reports/out/`, `web/dist/` and `bin/` hold a person's games, caches and binaries. They are gitignored. Never commit them.
- chess.com removed several puzzle themes in September 2026. Do not invent theme names, and keep the lichess fallback for every pattern. See [docs/patterns.md](docs/patterns.md).
- The study app in `web/static/` is frozen: bug fixes only.
- The web server has no login. Bind it to loopback or a private network.
- The fetcher is stdlib-only and the package depends only on `chess`. Do not add runtime dependencies without a clear reason.
- `queen/` is the author's cluster-specific setup. The main pipeline must keep working without it.

## Map

```text
chess_learning/cli.py        subcommands: review, extract, patterns, hints, report, all, refresh, web
chess_learning/games.py      loads data/<user>/archives/YYYY-MM.json into GameRecord
chess_learning/engine.py     Stockfish review and its cache (work/review/)
chess_learning/analysis.py   per-move classification from the review
chess_learning/patterns.py   recurring tactical patterns and the practice mapping
chess_learning/report.py     report.md and report.html
chess_learning/refresh.py    fetch, review new games, patterns, report, publish
chess_learning/web.py        study app bundle and server
scripts/                     fetch_chesscom_games.py, get_stockfish.sh
web/static/, web/tests/      study app and its tests
docs/                        patterns.md, refresh.md, study-app.md
```

## Tests

```bash
STOCKFISH=$PWD/bin/stockfish uv run pytest -q
node --test web/tests/
```

Run both before you call a change done.
