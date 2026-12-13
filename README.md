# learning-chess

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
| `chess_learning/` | `uv run chess-learning review / extract / patterns / report / all / refresh` |
| `queen/` | Lair install, batch runner and sbatch script for queen_pawn-8. See [queen/README.md](queen/README.md). |
| `web/static/` | Study app (vanilla HTML/CSS/JS ES modules; `study.js` = study rules, `progress.js` = synced progress log); `uv run chess-learning web serve`. See [Study app](#study-app). |
| `web/tests/` | `node --test web/tests/` (study logic + sync client) and a headless-Chromium smoke script |
| `tests/` | `uv run pytest -q` |

## Run it

Locally, or on any lair compute node, always inside the project's uv venv:

```bash
uv sync
uv run python scripts/fetch_chesscom_games.py martin9987 --out data   # writes data/martin9987/
bash scripts/get_stockfish.sh
uv run chess-learning all --workers 12 --max 300                      # all rapid games: review -> extract -> patterns -> hints -> report
# outputs: reports/out/report.{md,html}, reports/out/patterns.md, reports/out/puzzles.{pgn,csv},
#          work/critical_positions.jsonl, work/patterns.json, work/hints.jsonl
```

To add LLM explanations on lair (one L40S, about 250 positions/min with `--max-num-seqs 128`):

```bash
mkdir -p work/logs
sbatch queen/explain.sbatch work/critical_positions.jsonl work/queen_outputs.jsonl --chunk 128 --max-num-seqs 128
uv run chess-learning report --queen work/queen_outputs.jsonl
```

## Recurring patterns (what to practise on chess.com)

```bash
uv run chess-learning patterns                     # all reviewed rapid games -> work/patterns.json, reports/out/patterns.md
uv run chess-learning patterns --min-class inaccuracy --since 2026-01-01 --min-occ 8 --min-games 6
uv run chess-learning report                       # report.md/html gain a "Recurring patterns" section when work/patterns.json exists
```

For every move of yours that Stockfish classed a mistake or worse (`--min-class`), `patterns` labels:

- **missed**: the motif sits in Stockfish's best line from the position before your move (what you should have played);
- **allowed**: the opponent's refutation of your move uses it, plus *hung a piece*, *walked into mate* and *missed opponent's threat*;
- **context**: time trouble, hasty, phase, blown win (≥80% → ≤50%), endgame type.

Motifs: fork, pin, skewer, discovered attack/check, double check, remove the defender, deflection, attraction, overloaded piece, trapped piece, promotion, back-rank mate, mate in 1/2/3+, free (hanging) piece, missed recapture, capture up, zwischenzug, defensive resource. Each is one documented rule (see the docstring of `chess_learning/patterns.py`). Precision comes first: a motif counts only when the line pays off (≥2 pawns or mate) and its own follow-through happens (the forked piece really falls, and so on). Anything else is "unclassified" rather than guessed: on the real data, 44% of errors get a tactical label and 56% stay unclassified.

- **Cost.** `points_per_100` uses the Top 5's units: when the labelled error was the decisive error of a game you didn't win, it counts 1 point for a loss and 0.5 for a draw, per 100 reviewed games. `chance_per_100` is the total win chance lost per 100 games. `rank_score` = the sum of the two. Both scale with frequency × cost, so a pattern ranks high only when it is costly *and* recurring.
- **Trend.** Rate per 100 games in the last 90 days before your latest reviewed game vs the rest, using a pooled Poisson z-test: ↑ (more often) or ↓ only when |z| ≥ 1.64. Each pattern also has a monthly per-100-games series, so changes in how much you play don't fake a trend.
- **Repeated** (★): ≥8 occurrences in ≥6 games and at least one in the last 90 days.
- **Cheap and incremental.** Patterns read the cached Stockfish review. The only extra engine work is a depth-10 null-move "what was the opponent threatening?" search, and only where it can change a label. It is capped by `--max-engine`, newest first, and cached per game in `work/patterns_cache/<uuid>.json` by ply and depth. `--no-engine` keeps the static rules only. Each search starts a fresh engine game, so results don't depend on search order. On the 2,455 reviewed rapid games, the first run takes about 22 s (1,894 searches on 12 workers) and later runs about 8.5 s.

Outputs:
- `reports/out/patterns.md`: a one-page "top patterns to practise on chess.com this month" for your phone. It shows the top 3 repeated patterns with the chess.com puzzle theme, one over-the-board habit and two recent examples each.
- `work/patterns.json` (`schema_version` 1), for a dashboard or Glance widget:
  - `summary.top_repeated[]`: `{key, name, occurrences, missed, allowed, games, points_per_100, trend, arrow, chesscom_themes, advice}`.
  - `patterns[]` (ranked): `{key, name, rank, rank_score, occurrences, games, missed{…}, allowed{…}, wp_lost_total, wp_lost_mean, share_of_errors, points_per_100, chance_per_100, trend{recent_per100, prior_per100, recent_count, prior_count, z, direction, arrow}, repeated, mostly, variants, monthly[{month, games, count, per100}], examples[≤5], practice{chesscom_themes, habit, checklist, line}}`.
  - Also: `context[]` (same stats for time trouble, phase and so on), `totals`, `params`, `engine` and `months`.
- `work/pattern_occurrences.jsonl`: one line per error, with the position, moves, win% lost, clock, `missed`/`allowed` labels with details, `context`, `game_url` and `half_move_index`. Use it to audit labels.

Caveats:
- The chess.com puzzle theme names in `PRACTICE` are the ones known at the time of writing. chess.com reworked its theme list in September 2026, so check them under Puzzles → Custom Puzzles.
- chess.com's `?move=` game-URL parameter is undocumented, so examples link the game and give the move number.
- The review keeps one line per position, so *defensive resource* means "Stockfish's move parried the threat and held, yours didn't". It does not prove there was only one move.

## Weekly refresh (`chess-learning refresh`)

One command keeps the insights current: fetch new chess.com games, Stockfish-review only the games without a cache entry, recompute the recurring patterns, rebuild the report and publish the outputs.

```bash
uv run chess-learning refresh                       # user martin9987, rapid, depth 13, half the CPUs, publish to web/dist
uv run chess-learning refresh --no-fetch --workers 4 --publish /tmp/dist --quiet
```

Options: `--user`, `--time-class` (default rapid), `--workers` (default: half the CPUs), `--depth` (default 13), `--no-fetch`, `--publish DIR` (default `web/dist`; skipped with a warning when the dir doesn't exist), `--quiet` (final summary only), plus `--data`, `--work`, `--out`, `--engine`, `--nice`.

- **Steps, in order:** `scripts/fetch_chesscom_games.py` (incremental) → `review` (new games only) → `patterns` → `report` (adds `--queen work/queen_outputs.jsonl` when that file exists) → publish. A failing step prints `refresh: FAILED at step '<name>'` and exits 1 without running later steps. A fetch network failure only warns: refresh continues with the games on disk and records `fetch_failed` in `insights.json`.
- **It never runs `extract`, `hints` or `web build`.** The trainer's position deck is frozen, because rebuilding it would reshuffle the deck and orphan study progress. `report` keeps reading the existing `work/critical_positions.jsonl`.
- **Idempotent and cheap.** With no new games nothing is re-reviewed. The patterns step reuses `work/patterns_cache/`, and the report step re-reads the cached reviews (about a minute on 2,455 games).
- **No overlap.** `work/.refresh.lock` is held with `flock`; a second run prints `already running` and exits 0.
- **Low priority.** The process and its Stockfish children run at `nice 10` (`--nice 0` to disable).
- **Atomic publish.** Each file is written to a temp name and renamed, so the web server never serves half a file.

Published under `--publish`:

| file | content |
| --- | --- |
| `data/patterns.json` | copy of `work/patterns.json` |
| `data/insights.json` | tiny summary for a dashboard widget (below) |
| `report.html` | copy of `reports/out/report.html` |
| `patterns.html` | `reports/out/patterns.md` as a standalone, phone-friendly page (light/dark) |

`data/insights.json` (`schema_version` 1; keys are stable):

```json
{
  "schema_version": 1,
  "generated": "2026-12-13T17:00:00Z",   // UTC time of this refresh
  "as_of": "2026-12-12",                  // date of the newest game in the patterns
  "user": "martin9987", "time_class": "rapid",
  "rating": 1280,                          // current rating of that time class (stats.json), null if unknown
  "peak": 1414,                            // best rating of that time class
  "games_reviewed": 2455,                  // games behind the patterns
  "new_games_this_run": 0,                 // games downloaded by this run (0 with --no-fetch)
  "top": [                                 // up to 3 repeated patterns, worst first
    {"name": "Hung a piece", "occurrences": 457, "games": 421, "points_per_100": 8.92,
     "trend": "flat",                      // up | down | flat (last 90 days vs before)
     "arrow": "→",
     "themes": ["Hanging Piece"],          // chess.com puzzle themes to practise
     "habit": "Blunder check before you let go: ..."}
  ],
  "last_refresh_status": "ok",             // ok | fetch_failed | failed: <step>
  "status_detail": null                    // error text when the status is not ok
}
```

If a later step fails, the previous `insights.json` is kept but its `last_refresh_status` becomes `failed: <step>`.

### Run it weekly (systemd user units)

The units in `deploy/systemd/` run `refresh --quiet` from `~/projects/chess-learning/.venv` every Monday at 06:00 (`Persistent=true` catches up after downtime; up to 15 minutes of random delay), at `Nice=10` with idle I/O priority.

```bash
uv sync                                                   # creates .venv/bin/chess-learning
systemctl --user link  $PWD/deploy/systemd/learning-chess-refresh.service $PWD/deploy/systemd/learning-chess-refresh.timer
systemctl --user enable --now learning-chess-refresh.timer
systemctl --user list-timers learning-chess-refresh.timer
systemctl --user start learning-chess-refresh.service     # run it now
journalctl --user -u learning-chess-refresh.service -e    # last run's summary
```

## Study app

A local web app to see and study your analysed games. Stockfish picks the move; the LLM only explains it.

```bash
uv run chess-learning web serve          # builds web/dist, then serves http://127.0.0.1:8765/
uv run chess-learning web build          # just export the bundle (static files, open with any web server)
uv run chess-learning hints              # (re)generate the progressive hints: work/hints.jsonl (Stockfish d18, ~minutes)
```

- **Dashboard:** rating trend, Top 5 fixes (each links to matching trainer positions), errors by phase, openings with weak ones flagged, time-management and conversion stats, and a study tile: "N due · M new · K mastered" with a mastered-of-total bar.
- **Trainer:** critical positions from your colour's side, in **sessions of 10**. Drag or click your move. It is correct only if it matches Stockfish's move. The bundle has engine numbers only for the best move and your game move, so other tries can't be scored.
  - **Flow.** Before you answer, the card shows the side to move and the game context, but no eval, win chance or move classification, because those give the answer away. A first wrong move gets "Not quite — try again", plus "that's what you played in the game" when it was your game move. The board resets with your try drawn faintly, and a second wrong move reveals the answer. <kbd>S</kbd> / **Skip** moves on without recording anything, and the card does not come back this session. After a wrong first try there is no Skip: the card is a miss, so <kbd>S</kbd> shows the answer instead. After the answer, the big **Next puzzle** button (<kbd>Enter</kbd> or <kbd>N</kbd>) records the suggested grade once and moves on. The grade buttons below it record your own grade; each shows the resulting interval. **2–4** move on. **1 · Again — retry now** records one Again (due in 10 minutes, mastery streak reset) and puts the same puzzle back on the board immediately for a fresh try ("Retry — try it again from the start", same card number); pressing Again again only retries, Next puzzle then moves on without recording more, and a solve on the retry never counts toward mastery. A card retried this way is not re-queued later in the session; the summary counts it as missed, and **Retry misses** includes it. The ◀ ▶ buttons under the board step through Stockfish's line, and only appear after the answer.
  - **Sessions.** A session takes due reviews first (oldest due first), then never-seen positions by priority. Positions that are not due yet are never pulled forward. Cards from the same game are not shown back to back when that can be avoided, and identical boards appear once. Two positions share one board (same game, plies 73 and 77). They are treated as one card, kept under the higher-priority id, and progress recorded on either drives both. The header shows "Card 3 / 10". Leaving the trainer and coming back resumes the same session at the same card. Two trainer tabs share the session, and a card graded in one is not graded again in the other. A card graded **Again** by **Next puzzle** comes back once in the same session, 5 cards later, if at least 5 cards are left. Nearer the end it is not re-queued, because it would come back too soon. It is due again in 10 minutes anyway, and **Retry misses** offers it. It is not repeated immediately unless you press **Again** yourself. At the end, a summary shows first-try solves, solved with hints / on the 2nd try, missed, skipped and newly mastered, with **Next 10** (<kbd>Enter</kbd>) and **Retry misses** (<kbd>R</kbd>). "All caught up" appears only when nothing due or new is left. When no position matches the filters, the trainer says that instead. Changing the filters starts a new session.
  - **Progressive hints, before the answer.** A compact Hints strip reveals one level per press (<kbd>H</kbd> or the button): (1) a nudge question, (2) the opponent's threat (skipped when there is none; "You are in check" when you are), (3) theme chips such as Fork or Defend, (4) which piece to move, which also highlights that piece's square. Then <kbd>Space</kbd> / "Show answer".
  - **Concise answer card, after reveal.** Stockfish's move in large type, a one-line idea (≤12 words), the outcome ("wins a rook, +6.7"), and "Your move: Rd6? …Rxd6+! and +5.5 drops to -5.5" in red. Numbers on the card come from the depth-18 hint run and are labelled "Stockfish d18"; the position header and win-chance numbers come from the depth-13 review, so they can differ slightly. Below it: the Stockfish line stepper (green arrow = Stockfish, red = your game move) and the old long LLM explanation, now a collapsed "Full model analysis (long, may contain errors)" block. Whether it is open is remembered in localStorage (default closed; open when the bundle has no hints). The model's own evaluation stays greyed inside it.
  - **Grading.** The grading row says how many hints you used ("Solved with 2 hints") and highlights the suggested grade. A clean first-try solve suggests **Good**. Solving with hints or on the 2nd try suggests **Hard**. Revealing or missing suggests **Again**. **4 · Easy · learnt** is only ever your explicit choice. Intervals follow SM-2: Again is due in 10 minutes, and a new card is due in 1 day after Good or Hard, then 3 days, then interval × ease.
  - **Mastery (retirement).** A position is **mastered** and never scheduled again when either:
    - you press **4 · Easy · learnt**; or
    - you solve it cleanly (right on the first try, no hints, graded Good) on **2 reviews in a row at least 20 h apart**.

    A non-clean review resets the streak. A clean solve less than 20 h after the previous one neither counts nor resets. Mastered positions leave sessions and due counts. Positions shows a "mastered" chip with **un-retire**, which puts the card back as due now. The trainer's opt-in **include mastered** checkbox practises them anyway, and missing one there (Again) un-retires it. The thresholds are constants at the top of `web/static/study.js`.
  - Filters: phase, tag, opening, type, colour, theme, explanation. The trainer and Positions remember their filters separately. A Dashboard "Train these →" link replaces the trainer's filters instead of narrowing them.
- **Positions:** a searchable, filterable list with a one-line hint column (the answer idea, or the themes), a study-status column and filter (new / due / scheduled / mastered, with un-retire). Each row opens the same study view (`#/pos/<id>`, `?reveal=1` or `?move=<uci>` for deep links). There a grade is saved once ("Saved — next review in 3 d") and cannot be re-graded. `#/train?id=<id>` shows that position once as the next trainer card, then the id drops out of the URL.
- **Games:** every reviewed game, with its move list, board and win% graph. Your mistakes are marked on the graph. Click one to jump there and see its study position.
- **Keys:** before answering: <kbd>H</kbd> hint, <kbd>Space</kbd> show answer, <kbd>S</kbd> skip (show answer after a wrong try). After: <kbd>Enter</kbd>/<kbd>N</kbd> next puzzle, <kbd>1</kbd>–<kbd>4</kbd> grade and move on, <kbd>←</kbd>/<kbd>→</kbd> Stockfish line. Summary: <kbd>Enter</kbd> next 10, <kbd>R</kbd> retry misses. Anywhere: <kbd>F</kbd> flip, <kbd>?</kbd> help (shortcuts are ignored while it is open). Held keys don't repeat a grade.

**On your phone.** Open the same URL in your phone's browser (e.g. over Tailscale; the server has no login, so keep it on a private network). The layout is made for ~360–430 px portraits: the board fills the width, Show answer / Next puzzle sit in a bar pinned to the bottom of the screen, the filters fold behind a "Filters (n active)" button, and the Positions and Games lists become cards. Drag a piece with your finger, or tap it and then tap its target square. In the game viewer, swipe the board left or right to step through the moves. Held sideways, the board is sized to the screen height with the panel beside it. Keyboard hints are hidden on touch screens. `node web/tests/mobile_shots.mjs http://127.0.0.1:8794/ web/tests/shots` checks all of this in an emulated Pixel-class phone against a running `web serve`.

**Progress sync between devices.** Study progress is an append-only log of events: a grade, "learnt" or un-retire, each with a random event id, the position, the grade, attempts, hints, a timestamp and a per-browser device id. Card state, mastery and the daily count are recomputed from the log. Two devices merge by taking the union of their events by id, so the merge never conflicts and gives the same result whatever the order.
- **Where it is stored.** Each browser keeps the log in localStorage under one key (`cl.log`), together with the sync cursor, so the cursor never claims events that are not stored next to it. Every write first merges what is already stored, so a second tab never drops the first tab's events, and tabs pick up each other's writes at once. Unreadable or wrong-shaped values are copied to `cl.corrupt.<key>.<time>` and reset, and the next sync fetches the whole server log. `web serve` also stores the union in `work/study_progress.json` (gitignored), served at `GET/POST /api/progress`. A puzzle learnt on the Mac therefore disappears on the desktop once that tab syncs. A tab syncs on load, on focus, when it becomes visible, every minute while visible, and shortly after each grade.
- **Indicator.** The top bar shows "synced ✓" (hover for the last sync time). With offline edits it shows "sync: offline · N pending": events stay queued and are pushed with backoff. "· N not synced" counts events the server refused, for example a position missing from the served bundle. They still count in this browser, and the tooltip lists the reasons. "sync: local storage error" means the browser could not save the log (e.g. storage full). It stays up until a later save works, even if syncs succeed. Served by a plain static server (no API), the app says "sync: local only" and keeps working from localStorage.
- **Migration.** Progress from the old localStorage format (`cl.srs`) is converted once into events, so nothing is lost.
- **Server checks.** The file is written atomically (temp file + `os.replace`) while holding an `flock` on a sidecar `.study_progress.json.lock`. Before each write the server merges what is on disk, so two server processes on one file keep each other's events. A file the server cannot read is never overwritten. Requests must be same-origin JSON (no CORS headers; cross-site requests are refused), at most 1 MB per request and 50,000 events in the store. A bad request as a whole (not JSON, wrong type, too large, no event list) gets a 400. Each event is then checked on its own: a strict schema, a position id that exists in the served bundle, and a time between 2020 and one day after the server's clock. Valid events are stored. Refused ones come back in `rejected` with the reason, so one bad event never blocks the rest.
- **Daily counts.** "Reviewed today" uses your local date.

Hints come from `work/hints.jsonl` (`chess-learning hints` reads `work/critical_positions.jsonl`, runs Stockfish at `--depth 18` with `--workers N`, caches in `work/hints_cache/`, and takes its one-line ideas from the guided/unguided LLM files when present, else from rules). `web build` merges them by id (ids with no matching position are ignored) and prints how many positions have hints. Without the file the app still works: the Hint key just highlights the piece to move and the answer card shows Stockfish's move and eval.

Explanations come from `work/queen_guided.jsonl` when it exists. There the LLM explains Stockfish's move ("Why Stockfish's move works"), and a `none` match shows Stockfish only. Otherwise they come from `work/queen_outputs.jsonl`, labelled "model's own pick, may disagree", with a check of whether it matches Stockfish. With neither file the app is Stockfish-only. The model's own evaluation sentence is shown greyed out next to Stockfish's number, because it is often wrong.

The build needs the review cache in `work/review/` (`chess-learning review`, or rsync it from lair). It takes about 10 s for 2,500 games and writes about 25 MB, mostly per-game files that load only when opened. The first page load is about 200 KB. The app needs no Node (only its tests use it) and no CDN; it is plain HTML/CSS/JS. Piece artwork comes from python-chess (`chess.svg`, Colin M.L. Burnett's set) at build time. If the port is taken, `serve` tries the next free one; `--strict-port` fails instead (for a service unit, so the URL never moves). `--progress PATH` moves the progress store. Pass `--port`, `--host`, `--out`, `--hints` or `--no-build` to change the rest. The server binds 127.0.0.1 by default and has no login, so expose it only on a private network.

App tests: `node --test web/tests/` covers the study logic and the sync client with no dependencies. `tests/test_progress.py` covers the API. `node web/tests/smoke_shots.mjs http://127.0.0.1:8791/ web/tests/shots` drives two headless Chromium profiles through the trainer and cross-device sync against a running `web serve`, and saves screenshots there.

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
