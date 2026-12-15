# learning-chess

Insights from your own chess.com or lichess games. The repo fetches every game you have played, reviews each one with Stockfish, finds the tactical patterns you keep missing or allowing, and maps each one to puzzle themes and an over-the-board habit. You then practise those themes on chess.com or lichess.

Landing page, with a box that builds the setup command for your username: [stilltrying.io/learning-chess](https://stilltrying.io/learning-chess/).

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

You need [uv](https://docs.astral.sh/uv/) and git. One command then does everything from your username:

```bash
git clone https://github.com/deven367/learning-chess && cd learning-chess
uv sync
uv run chess-learning start <username>                  # chess.com
uv run chess-learning start <username> --site lichess   # lichess
```

`start` downloads Stockfish into `bin/` if you have none (Linux x86-64; elsewhere run `brew install stockfish` or `sudo apt install stockfish` first), fetches your games, picks the time class you play most, reviews your 500 most recent games of it and writes the report. Open `reports/out/report.html` when it finishes. The review is the slow step; it is cached in `work/`, so running `start` again is quick. Useful flags:

- `--last 2000` reviews more games; `--last 0` reviews all of them.
- `--time-class blitz` (or `rapid`, `bullet`, `classical`, `daily`) overrides the automatic choice.
- `--workers N` sets how many Stockfish processes run in parallel (default 12, or your CPU count if lower).
- `--goal 1800`, placed before the subcommand (`uv run chess-learning --goal 1800 start <username>`), sets the rating goal in the report title. By default it is the next round hundred at least 150 above your current rating.

Outputs land in `reports/out/` (`report.md`, `report.html`, `patterns.md`, `puzzles.pgn`, `puzzles.csv`) and `work/` (review cache, `critical_positions.jsonl`, `patterns.json`). Both are gitignored.

### Run the steps yourself

```bash
bash scripts/get_stockfish.sh
uv run python scripts/fetch_chesscom_games.py <username> --out data   # or scripts/fetch_lichess_games.py
uv run chess-learning all                                             # review, extract, patterns, hints, report
```

`all` analyses rapid games unless you pass `--time-class`. Each of its steps is also a subcommand of its own.

## Use it with an AI agent

One line installs the [skill](SKILL.md) into the folder where you start your agent:

```bash
# Claude Code
curl -fsSL --create-dirs -o .claude/skills/learning-chess/SKILL.md https://raw.githubusercontent.com/deven367/learning-chess/main/SKILL.md

# Codex
curl -fsSL --create-dirs -o .agents/skills/learning-chess/SKILL.md https://raw.githubusercontent.com/deven367/learning-chess/main/SKILL.md
```

Then tell the agent your chess.com or lichess username. It clones the repo, runs `start` and reports your top three patterns. Without installing anything, this prompt does the same:

> Set up https://github.com/deven367/learning-chess for my lichess account `<username>`: clone it, follow its SKILL.md, and show me my top three patterns.

## Weekly refresh

```bash
uv run chess-learning refresh
```

One command that is cheap to repeat. It runs these steps in order and stops at the first failure:

1. Fetch new games from chess.com or lichess (incremental).
2. Stockfish-review only the games without a cache entry.
3. Recompute the recurring patterns.
4. Rebuild the report.
5. Publish the results to `web/dist`.

It analyses rapid games unless you pass `--time-class`; `start` prints the exact command to use. To run it every Monday at 06:00 with a systemd user timer (the unit files assume the repo is at `~/projects/learning-chess`; edit them if yours is elsewhere):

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
scripts/          fetch_chesscom_games.py, fetch_lichess_games.py (stdlib-only, incremental), get_stockfish.sh
deploy/systemd/   weekly refresh service and timer
web/static/       study app (plain HTML/CSS/JS); web/tests/ holds its node tests and browser scripts
reports/          HTML report template (outputs go to reports/out/)
queen/            optional GPU LLM explanations (the author's cluster setup)
tests/            pytest suite
docs/             reference docs: patterns, refresh, study app; screenshots; index.html is the landing page
SKILL.md          drop-in skill for coding agents; AGENTS.md has the rules for working on this repo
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

- The first lichess fetch downloads your whole history at about 20 games per second, so an account with tens of thousands of games takes a while. Later fetches only ask for new games.
- `start` reviews your 500 most recent games, and `refresh` never reaches further back than the oldest reviewed game. Run `review` without `--last` to analyse your whole history.
- One player per clone: the commands look for the only player under `data/`. Pass `--user` if you keep several.
- `review` reuses cached games even when `--depth` or `--nodes` changes. Pass `--force` to re-analyse them.
- `report` reads the existing `work/critical_positions.jsonl`. Re-run `extract` after changing filters.
- `refresh` never runs `extract`, `hints` or `web build`, so the study app's position deck stays fixed.
- About 56% of errors get no tactical label, because patterns are only recorded when the rule's follow-through is verified.
- chess.com removed several puzzle themes in Sept 2026 (Defense, Deflection and others) and the current names can't be confirmed from outside the app. Each pattern names a chess.com theme only where one likely still exists, and always a free lichess theme as fallback.

## Licence

MIT, see [LICENSE](LICENSE). The code depends on [python-chess](https://github.com/niklasf/python-chess) and [Stockfish](https://stockfishchess.org/), both GPL-3.0; Stockfish is downloaded at setup, not bundled. Game data comes from the public chess.com and lichess APIs. This project is not affiliated with chess.com or lichess.
