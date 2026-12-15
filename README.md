# unblunder

[![Tests](https://github.com/deven367/unblunder/actions/workflows/tests.yml/badge.svg)](https://github.com/deven367/unblunder/actions/workflows/tests.yml)
[![PyPI](https://img.shields.io/pypi/v/unblunder)](https://pypi.org/project/unblunder/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Setup builder](https://img.shields.io/badge/setup%20builder-stilltrying.io%2Funblunder-8a2be2)](https://stilltrying.io/unblunder/)

Find the tactical mistakes you keep making in your Chess.com or Lichess games. Reviews your recent games locally with Stockfish and turns them into a ranked report, puzzle themes to practice, and an interactive trainer.

> Stockfish decides what counts as a mistake. The optional LLM output only explains positions and can be wrong. Want the commands filled in with your username? Use the [interactive command builder](https://stilltrying.io/unblunder/#start).

## Use it with an AI agent

Install the [skill](SKILL.md) for your agent with one line.

**Claude Code**

```bash
curl -fsSL --create-dirs -o .claude/skills/unblunder/SKILL.md https://raw.githubusercontent.com/deven367/unblunder/main/SKILL.md
```

**Codex**

```bash
curl -fsSL --create-dirs -o .agents/skills/unblunder/SKILL.md https://raw.githubusercontent.com/deven367/unblunder/main/SKILL.md
```

Run it from your workspace root, then tell the agent your Chess.com or Lichess username. It runs `uvx unblunder start` (no clone needed) and reports your top three patterns.

**Without installing the skill**, paste this prompt into Claude Code, Codex or another coding agent:

```text
Set up https://github.com/deven367/unblunder for my lichess account <username>: follow its SKILL.md and show me my top three patterns.
```

Swap `lichess` for `chess.com` if that is where you play, or let the [builder](https://stilltrying.io/unblunder/#start) write it for you.

## Quick start

You only need [`uv`](https://docs.astral.sh/uv/) (or Python 3.11+ with `pip install unblunder`). No clone required: run it from the folder where you want your games and report to live.

**Chess.com**

```bash
uvx unblunder start <username>
```

**Lichess**

```bash
uvx unblunder start <username> --site lichess
```

With pip: `pip install unblunder`, then `unblunder start <username>` (add `--site lichess` for Lichess).

`start` fetches your games, picks the time class you play most, reviews your 500 most recent games of it with Stockfish (cached in `work/`, so re-running is quick) and writes `reports/out/report.html`, all under the current folder. The review is the slow step; let it finish, then open the report.

If Stockfish is missing, `start` downloads it to `bin/` on Linux (x86-64 / ARM64) and macOS (Apple Silicon & Intel). For other platforms or offline setup, use a separately installed Stockfish (`brew install stockfish` on macOS or `sudo apt install stockfish` on Debian or Ubuntu) or pass `--engine PATH`.

<details>
<summary>From source (development, systemd or launchd)</summary>

You need Git and `uv`. In a clone, every command runs as `uv run unblunder …`, which is the form `start` prints:

```bash
git clone https://github.com/deven367/unblunder && cd unblunder
uv sync
uv run unblunder start <username>                  # add --site lichess for Lichess
```

</details>

<details>
<summary>Useful flags & manual pipeline</summary>

- `--last 2000` reviews more games; `--last 0` reviews all of them.
- `--time-class blitz` (or `rapid`, `bullet`, `classical`, `daily`) overrides the automatic choice.
- `--workers N` sets how many Stockfish processes run in parallel (default 12, or your CPU count if lower).
- `--goal 1800`, placed **before** the subcommand (`uvx unblunder --goal 1800 start <username>`), sets the rating goal in the report title. By default it is the next round hundred at least 150 above your current rating.

Outputs land in `reports/out/` (`report.md`, `report.html`, `patterns.md`, `puzzles.pgn`, `puzzles.csv`) and `work/` (review cache, `critical_positions.jsonl`, `patterns.json`). Both are gitignored.

To run the steps yourself from a clone:

```bash
bash scripts/get_stockfish.sh
uv run python scripts/fetch_chesscom_games.py <username> --out data
uv run unblunder all
```

For Lichess, fetch with `scripts/fetch_lichess_games.py` instead. `all` runs review, extract, patterns, hints and report, and analyzes rapid games unless you pass `--time-class`. Each step is also a subcommand of its own.

</details>

## What you get

<p align="center">
  <a href="docs/screenshots/report.png"><img src="docs/screenshots/report.png" width="760" alt="The report: the top five things to fix, ranked by points lost per 100 games"></a>
</p>

| Output | What it is |
|---|---|
| **Report** | `reports/out/report.html`: your weaknesses ranked by the points they cost per 100 games, plus openings, time management, conversion and the positions to study. |
| **Recurring patterns** | `reports/out/patterns.md`, `work/patterns.json`: each missed or allowed motif (fork, pin, hung piece, back-rank mate…) with its frequency, cost, trend, a puzzle theme to practice (Chess.com where one likely exists, always a free Lichess fallback) and one habit. See [docs/patterns.md](docs/patterns.md). |
| **Puzzles** | `reports/out/puzzles.pgn`, `puzzles.csv`: positions from your own games where you went wrong, with Stockfish's line as the solution. Import the PGN into a chess app or the CSV into Anki. |
| **Study app** | A local spaced-repetition trainer on your critical positions, with a dashboard and game viewer. See [docs/study-app.md](docs/study-app.md). |

<details>
<summary>More screenshots (study app & phone view)</summary>

<p align="center">
  <img src="docs/screenshots/study-dashboard.png" width="48%" alt="Study app dashboard: rating, peak, distance to the goal and the rating chart">
  <img src="docs/screenshots/study-trainer.png" width="48%" alt="Study app trainer: a position from your own game with two hints revealed">
</p>
<p align="center">
  <img src="docs/screenshots/patterns-phone.png" width="26%" alt="Phone page: your top patterns to practice this month">
  <img src="docs/screenshots/study-phone.png" width="26%" alt="Study app trainer on a phone">
</p>

</details>

## Study app & weekly refresh

**Study app.** Builds `web/dist/` and serves it at http://127.0.0.1:8765/:

```bash
uvx unblunder web serve
```

Keys: <kbd>H</kbd> hint, <kbd>Space</kbd> show answer, <kbd>S</kbd> skip, <kbd>Enter</kbd> next, <kbd>1</kbd>–<kbd>4</kbd> grade, <kbd>F</kbd> flip, <kbd>?</kbd> help. Progress is stored in the browser and synced between devices through the server (`work/study_progress.json`). The server has **no login**: keep it on loopback or a private network. The app works but is maintenance-only (bug fixes, no new features). Details: [docs/study-app.md](docs/study-app.md).

**Weekly refresh.** One command that is cheap to repeat:

```bash
uvx unblunder refresh
```

Run both from the folder where you ran `start`. `start` prints them matching how you launched it (`uvx unblunder …`, `uv run unblunder …` in a clone, or plain `unblunder …` after `pip install unblunder` or `uv tool install unblunder`).

It fetches new games incrementally, Stockfish-reviews only the uncached games inside the reviewed window, recomputes the patterns and report, and publishes them to `web/dist/` if that folder exists. It analyzes rapid games unless you pass `--time-class` (`start` prints the exact command to use). It does not rebuild the study app's position deck. Flags, locking, the `insights.json` schema and failure statuses: [docs/refresh.md](docs/refresh.md).

<details>
<summary>Schedule weekly refresh on Linux or macOS</summary>

Both options run every Monday at 06:00 from a clone of the repo (see *From source* above). On Linux with systemd, enable the user timer from the repo root.

```bash
uv sync
systemctl --user link "$PWD/deploy/systemd/unblunder-refresh.service" "$PWD/deploy/systemd/unblunder-refresh.timer"
systemctl --user enable --now unblunder-refresh.timer
```

The systemd units assume the repo is at `~/projects/unblunder`. On macOS, install the [launchd user agent](docs/refresh.md#macos-launchd-user-agent) from your checkout and read its log in `work/refresh.log`.

Both publish `report.html`, a phone-friendly `patterns.html`, `data/patterns.json` and `data/insights.json` under `web/dist/` when that folder exists.

</details>

## Repo layout & docs

| Path | What's there |
|---|---|
| [`unblunder/`](unblunder/) | CLI and analysis code (review, extract, patterns, hints, report, refresh, web) |
| [`scripts/`](scripts/) | `fetch_chesscom_games.py`, `fetch_lichess_games.py` (stdlib-only, incremental), `get_stockfish.sh` |
| [`docs/`](docs/) | [patterns](docs/patterns.md), [refresh](docs/refresh.md), [study app](docs/study-app.md), screenshots; `index.html` is the landing page |
| [`web/`](web/) | Study app (`web/static/`, plain HTML/CSS/JS) and its node tests and browser scripts (`web/tests/`) |
| [`reports/`](reports/) | HTML report template; outputs go to `reports/out/` |
| [`deploy/`](deploy/) | Weekly refresh via a systemd user timer or a macOS launchd user agent |
| [`queen/`](queen/) | Optional GPU LLM explanations (the author's cluster setup) |
| [`tests/`](tests/) | pytest suite |
| [`.github/workflows/tests.yml`](.github/workflows/tests.yml) | Python and Node.js tests on Linux and macOS |
| [`SKILL.md`](SKILL.md) | Drop-in skill for coding agents |
| [`AGENTS.md`](AGENTS.md) | Rules for agents and contributors working on this repo |

`data/` and `work/` hold your fetched games and analysis caches; both are gitignored.

<details>
<summary>Optional: GPU LLM explanations (queen/)</summary>

`queen/` runs the `princeton-nlp/queen_pawn-8` chess LLM on a Slurm GPU cluster to explain critical positions in prose. Its output feeds the report (`report --queen work/queen_outputs.jsonl`) and the study app. The scripts and paths there are written for the author's cluster, so treat [queen/README.md](queen/README.md) as a worked example. Nothing else in the repo needs it.

</details>

<details>
<summary>Known limitations</summary>

- The first Lichess fetch downloads your whole history at about 20 games per second, so an account with tens of thousands of games takes a while. Later fetches only ask for new games.
- `start` reviews your 500 most recent games, and `refresh` never reaches further back than the oldest reviewed game. Run `review` without `--last` to analyze your whole history.
- One player per clone: the commands look for the only player under `data/`. Pass `--user` if you keep several, and `--site` if one username has games from both sites. Each site's games are stored apart, in `data/chesscom/<user>/` and `data/lichess/<user>/`; a `data/<user>/` folder from an older version keeps working while it holds games from one site only.
- `review` reuses cached games even when `--depth` or `--nodes` changes. Pass `--force` to re-analyze them.
- `report` and `web build` read the existing `work/critical_positions.jsonl` and keep only the positions of the games they selected. A file extracted for another player or site is ignored and the positions are recomputed. Re-run `extract` after changing filters.
- `report` shows `work/patterns.json` only when it was computed for the same player, site, time class and reviewed games; otherwise it skips the patterns section and says why. Re-run `patterns` with the same `--last`/`--since`.
- `refresh` never runs `extract`, `hints` or `web build`, so the study app's position deck stays fixed.
- About 56% of errors get no tactical label, because patterns are only recorded when the rule's follow-through is verified.
- Chess.com removed several puzzle themes in September 2026 (Defense, Deflection and others), and the current names can't be confirmed from outside the app. Each pattern names a Chess.com theme only where one likely still exists, and always a free Lichess theme as a fallback.

</details>

## Development

```bash
STOCKFISH=$PWD/bin/stockfish uv run pytest -q
node --test 'web/tests/*.test.mjs'
```

The README screenshots are regenerated with `web/tests/readme_shots.mjs`; its header says how. Contributions are welcome. Keep game data out of commits, and read [AGENTS.md](AGENTS.md) for the rules a change is held to.

## License

MIT, see [LICENSE](LICENSE). The code depends on [python-chess](https://github.com/niklasf/python-chess) and [Stockfish](https://stockfishchess.org/), both GPL-3.0; Stockfish is downloaded at setup, not bundled. Game data comes from the public Chess.com and Lichess APIs. This project is not affiliated with Chess.com or Lichess.
