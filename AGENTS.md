# AGENTS.md

Guide for coding agents working in this repo. People should start with [README.md](README.md).

## What this is

`unblunder` turns a player's chess.com or lichess games into a Stockfish-backed improvement plan: a report, the tactical patterns they keep missing or allowing (each with a puzzle theme to practice and one habit), puzzles from their own games, and a local study app.

## Setting it up for a person

When someone asks you to set this up or to analyze their games, follow [SKILL.md](SKILL.md). In short:

1. You need their username and the site (chess.com or lichess). Ask only for what they have not told you; never guess.
2. With `uv` installed, run `uvx unblunder start <username>` (add `--site lichess` for lichess); no clone needed, and outputs land in the current folder. Inside a clone, run `uv sync`, then `uv run unblunder start <username>`. If Stockfish is missing, `start` downloads it to `bin/` on Linux (x86-64 / ARM64) and macOS (Apple Silicon & Intel). For other platforms or offline setup, use a separately installed Stockfish (`brew install stockfish` on macOS or `sudo apt install stockfish` on Debian or Ubuntu) or pass `--engine PATH`. The command fetches the games, picks their most-played time class, reviews the 500 most recent games and writes the report. Let it finish. The review cache makes later runs cheap.
3. Tell them their top three patterns from `reports/out/patterns.md`, point them at `reports/out/report.html`, and offer the `study app` command that `start` prints.
4. For later updates, use the `later` command that `start` prints.

## Rules

- Stockfish is the ground truth for what counts as a mistake. LLM text (`queen/` output) only explains and can be wrong; never present it as fact.
- `data/`, `work/`, `reports/out/`, `web/dist/` and `bin/` hold a person's games, caches and binaries. They are gitignored. Never commit them.
- chess.com removed several puzzle themes in September 2026. Do not invent theme names, and keep the lichess fallback for every pattern. See [docs/patterns.md](docs/patterns.md).
- The study app in `web/static/` is open for trainer bug fixes and workflow polish until solid — do not add unrelated new features.
- The web server has no login. Bind it to loopback or a private network.
- Both fetchers are stdlib-only and the package depends only on `chess`. Do not add runtime dependencies without a clear reason.
- `queen/` is the author's cluster-specific setup. The main pipeline must keep working without it.
- lichess games are stored in chess.com's game shape (`scripts/fetch_lichess_games.py:convert`), so nothing downstream branches on the site except the practice wording. Keep it that way.
- An account is (site, lowercase username). Each site's games live in `data/<site>/<user>/`; never read or write another site's folder, and never write into a legacy `data/<user>/` that holds another site's games (`unblunder/games.py:find_account`, mirrored by `player_root` in both fetchers).
- Keep the quick-start commands in `SKILL.md`, the README and the builder in `docs/index.html` in sync. `cli.py` detects the launch mode and prints follow-up commands with `uv run unblunder` for a clone, `uvx unblunder` for an ephemeral launch, or `unblunder` for a persistent install.

## Map

```text
unblunder/cli.py        subcommands: start, review, extract, patterns, hints, report, all, refresh, web
unblunder/games.py      finds a player's folder, data/<site>/<user>/ (or a single-site legacy data/<user>/), and loads archives/YYYY-MM.json into GameRecord
unblunder/engine.py     Stockfish review and its cache (work/review/)
unblunder/analysis.py   per-move classification from the review
unblunder/patterns.py   recurring tactical patterns and the practice mapping
unblunder/report.py     report.md and report.html
unblunder/refresh.py    fetch, review new games, patterns, report, publish
unblunder/web.py        study app bundle and server
scripts/                     fetch_chesscom_games.py, fetch_lichess_games.py, get_stockfish.sh
web/static/, web/tests/      study app and its tests
docs/                        patterns.md, refresh.md, study-app.md; index.html = landing page (GitHub Pages)
deploy/                      systemd and macOS launchd user jobs for weekly refresh
SKILL.md                     the skill people install into their agent
.github/workflows/tests.yml  CI: pytest and Node.js tests on Linux and macOS
```

## Tests

```bash
STOCKFISH=$PWD/bin/stockfish uv run pytest -q
node --test 'web/tests/*.test.mjs'
```

Run both before you call a change done.
