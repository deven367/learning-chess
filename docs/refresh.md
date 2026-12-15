# Weekly refresh

`unblunder refresh` keeps the insights current with one command: it fetches new games from chess.com or lichess, Stockfish-reviews only the games without a cache entry, recomputes the recurring patterns, rebuilds the report and publishes the outputs.

```bash
uv run unblunder refresh                       # the only player under data/, rapid, depth 13, half the CPUs, publish to web/dist
uv run unblunder refresh --no-fetch --workers 4 --publish /tmp/dist --quiet
```

## Options

`--user` (default: the only player under `--data`), `--site` (chesscom or lichess; needed only when one username has games from both sites), `--time-class` (default rapid), `--workers` (default: half the CPUs), `--depth` (default 13), `--no-fetch`, `--publish DIR` (default `web/dist`; skipped with a warning when the dir doesn't exist), `--quiet` (final summary only), plus `--data`, `--work`, `--out`, `--engine`, `--nice`.

## Behaviour

- **Steps, in order:** fetch (incremental; picks `scripts/fetch_lichess_games.py` or `scripts/fetch_chesscom_games.py` from `--site` or the player's folder under `data/<site>/<user>/`, falling back to a single-site legacy `data/<user>/`) → `review` (new games only) → `patterns` → `report` (adds `--queen work/queen_outputs.jsonl` when that file exists) → publish.
- **Failures.** A failing step prints `refresh: FAILED at step '<name>'` and exits 1 without running later steps. A fetch network failure only warns: refresh continues with the games on disk and records `fetch_failed` in `insights.json`.
- **It never runs `extract`, `hints` or `web build`.** The trainer's position deck is frozen, because rebuilding it would reshuffle the deck and orphan study progress. `report` keeps reading the existing `work/critical_positions.jsonl`. The patterns it just computed cover the same reviewed games as the report, so the report always includes them.
- **It stays inside the reviewed window.** Games older than the oldest game already reviewed are left alone, so a refresh after `start --last 500` does not grind through your whole history. Run `unblunder review` without `--last` to go further back.
- **Idempotent and cheap.** With no new games nothing is re-reviewed. The patterns step reuses `work/patterns_cache/`, and the report step re-reads the cached reviews (about a minute on 2,455 games).
- **No overlap.** `work/.refresh.lock` is held with `flock`; a second run prints `already running` and exits 0.
- **Low priority.** The process and its Stockfish children run at `nice 10` (`--nice 0` to disable).
- **Atomic publish.** Each file is written to a temp name and renamed, so the web server never serves half a file.

## Published files

Written under `--publish`:

| file | content |
| --- | --- |
| `data/patterns.json` | copy of `work/patterns.json` |
| `data/insights.json` | tiny summary for a dashboard widget (below) |
| `report.html` | copy of `reports/out/report.html` |
| `patterns.html` | `reports/out/patterns.md` as a standalone, phone-friendly page (light/dark) |

### `data/insights.json`

`schema_version` 1; keys are stable.

```json
{
  "schema_version": 1,
  "generated": "2026-12-13T17:00:00Z",   // UTC time of this refresh
  "as_of": "2026-12-12",                  // date of the newest game in the patterns
  "user": "<username>", "time_class": "rapid",
  "rating": 1280,                          // current rating of that time class (stats.json), null if unknown
  "peak": 1414,                            // best rating of that time class
  "games_reviewed": 2455,                  // games behind the patterns
  "new_games_this_run": 0,                 // games downloaded by this run (0 with --no-fetch)
  "top": [                                 // up to 3 repeated patterns, worst first
    {"name": "Hung a piece", "occurrences": 457, "games": 421, "points_per_100": 8.92,
     "trend": "flat",                      // up | down | flat (last 90 days vs before)
     "arrow": "→",
     "themes": ["Hanging Piece"],          // chess.com puzzle themes to practise ([] when chess.com has none)
     "practice": "chess.com Puzzles → Custom → Hanging Piece", // ready-to-show line; a lichess theme when chess.com has none
     "practice_url": "https://www.chess.com/puzzles/learning", // or https://lichess.org/training/<key>
     "habit": "Blunder check before you let go: ..."}
  ],
  "last_refresh_status": "ok",             // ok | fetch_failed | failed: <step>
  "status_detail": null                    // error text when the status is not ok
}
```

If a later step fails, the previous `insights.json` is kept but its `last_refresh_status` becomes `failed: <step>`.

## systemd user units

The units in `deploy/systemd/` run `refresh --quiet` from `~/projects/unblunder/.venv` every Monday at 06:00 (`Persistent=true` catches up after downtime; up to 15 minutes of random delay), at `Nice=10` with idle I/O priority. The service has a 2 h timeout, because the first run over a few thousand new games is the worst case; a weekly delta takes a minute or two. If `start` selected a time class other than `rapid`, add `--time-class <class>` to `ExecStart` in `deploy/systemd/unblunder-refresh.service`.

```bash
uv sync                                                   # creates .venv/bin/unblunder
systemctl --user link  $PWD/deploy/systemd/unblunder-refresh.service $PWD/deploy/systemd/unblunder-refresh.timer
systemctl --user enable --now unblunder-refresh.timer
systemctl --user list-timers unblunder-refresh.timer
systemctl --user start unblunder-refresh.service     # run it now
journalctl --user -u unblunder-refresh.service -e    # last run's summary
```

## macOS launchd user agent

The launchd agent runs `refresh --quiet` every Monday at 06:00. Install it from the repository root after setting up your player with `start`. Keep the clone outside `~/Documents`, `~/Desktop` and `~/Downloads`, because macOS privacy controls block launchd agents from reading those folders.

```bash
uv sync
mkdir -p "$HOME/Library/LaunchAgents" work
agent="$HOME/Library/LaunchAgents/io.stilltrying.unblunder.refresh.plist"
domain="gui/$(id -u)"
job="$domain/io.stilltrying.unblunder.refresh"
repo=$(printf '%s\n' "$PWD" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g; s/[\\&|]/\\&/g')
sed "s|__REPO__|$repo|g" deploy/launchd/io.stilltrying.unblunder.refresh.plist > "$agent"
launchctl bootout "$job" 2>/dev/null || true
launchctl bootstrap "$domain" "$agent"
launchctl kickstart "$job"  # run it now
tail -n 30 work/refresh.log  # check the log after it starts
```

If `start` selected a time class other than `rapid` (for example `blitz`), add `<string>--time-class</string><string>blitz</string>` after `<string>--quiet</string>` in `$agent` before running `launchctl bootstrap`.

To unload the agent and remove its scheduled job, run `launchctl bootout "$job"` and `rm "$agent"` in the same shell.
