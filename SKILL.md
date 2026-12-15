---
name: unblunder
description: Review a player's own chess.com or lichess games with Stockfish and find the tactical patterns they keep missing or allowing, with what to practice. Use when the user gives a chess.com or lichess username, asks for their games to be analyzed, or asks what to work on to improve their rating.
---

# unblunder: agent skill

Use this skill when the user wants their own chess games analyzed. It fetches every game they have played on chess.com or lichess, reviews the games locally with Stockfish, and produces a report, the recurring tactical patterns to practice, puzzles from their own games and a local study app.

> Stockfish decides what counts as a mistake. Report what the tool found; do not add your own chess analysis as fact, and do not invent puzzle-theme names.

## Workflow

1. **Ask only what is missing.** You need the username and the site (chess.com or lichess). If the user already gave both, ask nothing. Never guess a username.

2. **Pick where to run it.** No clone is needed: `unblunder` is on PyPI and runs with [`uv`](https://docs.astral.sh/uv/)'s `uvx`. Everything it writes (`data/`, `work/`, `reports/out/`, `bin/`) lands in the current folder, so run every command from the same folder. If you are already inside a clone of the repo, run `uv sync` and use `uv run unblunder` wherever this skill says `uvx unblunder`. Without `uv`, `pip install unblunder` (Python 3.11+) and use plain `unblunder`.

3. **Run one command and let it finish:**

   ```bash
   uvx unblunder start <username>                  # chess.com
   uvx unblunder start <username> --site lichess   # lichess
   ```

   If Stockfish is missing, `start` downloads it to `bin/` on Linux (x86-64 / ARM64) and macOS (Apple Silicon & Intel). It fetches the games, picks the time class the player plays most, reviews their 500 most recent games of it, and writes the report. Let the review finish. Everything is cached, so running the command again is safe and quick.

   - If you see `could not download Stockfish`, use a separately installed Stockfish (`brew install stockfish` on macOS or `sudo apt install stockfish` on Debian or Ubuntu) or pass `--engine PATH`. Use the same fallback for other platforms or offline setup.
   - `no games for <username>`: check the spelling and the site with the user.
   - Options: `--time-class blitz` (or `rapid`, `bullet`, `classical`, `daily`), `--last N` (`0` reviews every game), `--workers N`, `--no-hints`.
   - The report is titled "Road to <goal>". The goal defaults to the next round hundred at least 150 above the current rating. For the user's own goal, put `--goal` before the subcommand: `uvx unblunder --goal 1800 start <username>`.

4. **Tell the user what it found.** The command ends with a summary block. From it:
   - Read `reports/out/patterns.md` and give the top three patterns: the name, how often it happened, what to practice and the one habit.
   - Give the path of the full report, `reports/out/report.html`.
   - Offer the study app: run the `study app` command that `start` prints (for example `uvx unblunder web serve`, plus `--time-class` when shown). It serves on http://127.0.0.1:8765/ and has no login, so keep it on this machine or a private network.

5. **Later updates.** Run the `later` command that `start` prints (for example `uvx unblunder refresh`) to fetch new games and review only those.

## Rules

- `data/`, `work/`, `reports/out/`, `web/dist/` and `bin/` hold the user's games, caches and binaries. Never commit or upload them.
- One player per folder: the commands look for the only player under `data/`. For a second person use another folder (or pass `--user`). If the same username was fetched from both sites, pass `--site chesscom` or `--site lichess`.
- Game data comes from the public chess.com and lichess APIs. No account, password or API key is needed; never ask for one.
