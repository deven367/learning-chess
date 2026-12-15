---
name: learning-chess
description: Review a player's own chess.com or lichess games with Stockfish and find the tactical patterns they keep missing or allowing, with what to practise. Use when the user gives a chess.com or lichess username, asks for their games to be analysed, or asks what to work on to improve their rating.
---

# learning-chess: agent skill

Use this skill when the user wants their own chess games analysed. It fetches every game they have played on chess.com or lichess, reviews the games locally with Stockfish, and produces a report, the recurring tactical patterns to practise, puzzles from their own games and a local study app.

> Stockfish decides what counts as a mistake. Report what the tool found; do not add your own chess analysis as fact, and do not invent puzzle-theme names.

## Workflow

1. **Ask only what is missing.** You need the username and the site (chess.com or lichess). If the user already gave both, ask nothing. Never guess a username.

2. **Get the code.** Skip `git clone` if you are already inside a clone, but still run `uv sync`:

   ```bash
   git clone https://github.com/deven367/learning-chess && cd learning-chess
   uv sync
   ```

   This needs `git` and [`uv`](https://docs.astral.sh/uv/).

3. **Run one command and let it finish:**

   ```bash
   uv run chess-learning start <username>                  # chess.com
   uv run chess-learning start <username> --site lichess   # lichess
   ```

   If Stockfish is missing, `start` downloads it to `bin/` on Linux (x86-64 / ARM64) and macOS (Apple Silicon & Intel). It fetches the games, picks the time class the player plays most, reviews their 500 most recent games of it, and writes the report. Let the review finish. Everything is cached, so running the command again is safe and quick.

   - If you see `could not download Stockfish`, use a separately installed Stockfish (`brew install stockfish` on macOS or `sudo apt install stockfish` on Debian or Ubuntu) or pass `--engine PATH`. Use the same fallback for other platforms or offline setup.
   - `no games for <username>`: check the spelling and the site with the user.
   - Options: `--time-class blitz` (or `rapid`, `bullet`, `classical`, `daily`), `--last N` (`0` reviews every game), `--workers N`, `--no-hints`.
   - The report is titled "Road to <goal>". The goal defaults to the next round hundred at least 150 above the current rating. For the user's own goal, put `--goal` before the subcommand: `uv run chess-learning --goal 1800 start <username>`.

4. **Tell the user what it found.** The command ends with a summary block. From it:
   - Read `reports/out/patterns.md` and give the top three patterns: the name, how often it happened, what to practise and the one habit.
   - Give the path of the full report, `reports/out/report.html`.
   - Offer the study app: run the `study app` command from the summary (`uv run chess-learning web serve`, plus `--time-class` when the summary shows it). It serves on http://127.0.0.1:8765/ and has no login, so keep it on this machine or a private network.

5. **Later updates.** The `later` command from the summary (`uv run chess-learning refresh`) fetches new games and reviews only those.

## Rules

- `data/`, `work/`, `reports/out/`, `web/dist/` and `bin/` hold the user's games, caches and binaries. Never commit or upload them.
- One player per clone: the commands look for the only player under `data/`. For a second person use another clone.
- Game data comes from the public chess.com and lichess APIs. No account, password or API key is needed; never ask for one.
