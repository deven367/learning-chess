# Study app

A local web app to see and study your analysed games: a trainer with spaced repetition, a dashboard, a positions list and a game viewer. Stockfish picks the move; the LLM only explains it. The app works and is kept as it is; the repo's focus is the [recurring patterns](patterns.md) and the [weekly refresh](refresh.md).

```bash
uv run unblunder web serve          # builds web/dist, then serves http://127.0.0.1:8765/
uv run unblunder web build          # just export the bundle (static files, open with any web server)
uv run unblunder hints              # (re)generate the progressive hints: work/hints.jsonl (Stockfish d18, ~minutes)
```

## Screens

- **Dashboard:** rating trend, Top 5 fixes (each links to matching trainer positions), errors by phase, openings with weak ones flagged, time-management and conversion stats, and a study tile: "N due · M new · K mastered" with a mastered-of-total bar.
- **Trainer:** critical positions from your colour's side, in sessions of 10 (see below).
- **Positions:** a searchable, filterable list with a one-line hint column (the answer idea, or the themes), a study-status column and filter (new / due / scheduled / mastered, with un-retire). Each row opens the same study view (`#/pos/<id>`, `?reveal=1` or `?move=<uci>` for deep links). There the answer is logged once, as soon as you reveal it ("Saved — Solved (1st try) · retired"), and the page stays put. An answer opened by a deep link is not logged. `#/train?id=<id>` shows that position once as the next trainer card, then the id drops out of the URL.
- **Games:** every reviewed game, with its move list, board and win% graph. Your mistakes are marked on the graph. Click one to jump there and see its study position.

## Keys

- Before answering: <kbd>H</kbd> hint, <kbd>Space</kbd> show answer, <kbd>S</kbd> skip (show answer after a wrong try).
- After: <kbd>Enter</kbd>/<kbd>N</kbd> next puzzle, <kbd>1</kbd> retry now, <kbd>4</kbd> mark learnt, <kbd>←</kbd>/<kbd>→</kbd> Stockfish line. Any key stops a pending auto-advance.
- Summary: <kbd>Enter</kbd> next 10, <kbd>R</kbd> retry misses.
- Anywhere: <kbd>F</kbd> flip, <kbd>?</kbd> help (shortcuts are ignored while it is open). Held keys don't repeat an action.

## Trainer

Drag or click your move. It is correct only if it matches Stockfish's move. The bundle has engine numbers only for the best move and your game move, so other tries can't be scored.

### Flow

Before you answer, the card shows the side to move and the game context, but no eval, win chance or move classification, because those give the answer away. A first wrong move gets "Not quite — try again", plus "that's what you played in the game" when it was your game move. The board resets with your try drawn faintly, and a second wrong move reveals the answer.

<kbd>S</kbd> / **Skip** moves on without logging anything, and the card stays out of new sessions for 24 h (kept in this browser under `cl.skips`). When only skipped puzzles are left, the trainer says so and offers **Clear skips** instead of quietly bringing them back. After a wrong first try there is no Skip: the card is a miss, so <kbd>S</kbd> shows the answer instead.

The moment the answer is revealed (a correct move, a second wrong move, or **Show answer**), the result is logged, once, and the card says what was logged: "Logged: Solved (1st try) · retired", "Logged: Solved on 2nd try · due in 1 d", "Logged: Missed · due in 20 h". Nothing else is needed. From there:

- **After a clean solve** (right on the first try, no hints) the trainer moves on by itself after 1.8 s. Any key, click, tap or scroll, or leaving the tab or window, cancels that and keeps the card on screen, and so does **Stay**. After anything else it waits for you, so you can study the line.
- **Next puzzle** (<kbd>Enter</kbd> or <kbd>N</kbd>) only moves on. It logs nothing.
- **1 · Retry now** puts the same puzzle back on the board for a fresh try, with the same card number. After a miss it logs nothing more. After a solve it means "I didn't really know it" and logs one Again. The retry itself is practice: it is never logged and never retires the card.
- **4 · Mark learnt** (hidden when the card is already retired) logs one `learnt` event, which retires the card, and moves on.

The ◀ ▶ buttons under the board step through Stockfish's line, and only appear after the answer. An answer that a deep link opened (`?reveal=1`, `?move=<uci>`) was not your attempt, so it is not logged, and neither is a retry of it.

### Sessions

A session takes due reviews first (oldest due first), then never-seen positions by priority. Positions that are not due yet are never pulled forward. Cards from the same game are not shown back to back when that can be avoided, and identical boards appear once. Two positions share one board (same game, plies 73 and 77). They are treated as one card, kept under the higher-priority id, and progress recorded on either drives both.

The header shows "Card 3 / 10". Leaving the trainer and coming back resumes the same session; a card you had already answered is not shown again, the next one is. An unfinished session is dropped, and a new one built, after an hour without any action or when the local day changes. Two trainer tabs share the session, and a card answered in one is not logged again in the other.

Each card appears once per session. A missed card is not put back into the queue: it is due again 20 h later, and **Retry misses** offers it at the end. Before a card is shown, its current state is checked: one that has been retired, or is scheduled for later, is passed over. That covers progress synced from another device, even when it arrives late or that device's clock is wrong.

At the end, a summary shows first-try solves, solved with hints / on the 2nd try, missed, skipped and newly mastered, with **Next 10** (<kbd>Enter</kbd>) and **Retry misses** (<kbd>R</kbd>). Retry misses holds the cards whose last result was a miss, so not those you then solved on a retry, marked learnt or retired elsewhere. "All caught up" appears only when nothing due or new is left. When no position matches the filters, the trainer says that instead. Changing the filters starts a new session.

Filters: phase, tag, opening, type, colour, theme, explanation. The trainer and Positions remember their filters separately. A Dashboard "Train these →" link replaces the trainer's filters instead of narrowing them.

### Progressive hints, before the answer

A compact Hints strip reveals one level per press (<kbd>H</kbd> or the button): (1) a nudge question, (2) the opponent's threat (skipped when there is none; "You are in check" when you are), (3) theme chips such as Fork or Defend, (4) which piece to move, which also highlights that piece's square. Then <kbd>Space</kbd> / "Show answer".

### Answer card, after reveal

Stockfish's move in large type, a one-line idea (≤12 words), the outcome ("wins a rook, +6.7"), and "Your move: Rd6? …Rxd6+! and +5.5 drops to -5.5" in red. Numbers on the card come from the depth-18 hint run and are labelled "Stockfish d18"; the position header and win-chance numbers come from the depth-13 review, so they can differ slightly. Below it: the Stockfish line stepper (green arrow = Stockfish, red = your game move; the heading shows the line's search depth, such as d18, when the bundle has it) and the old long LLM explanation, now a collapsed "Full model analysis (long, may contain errors)" block. Whether it is open is remembered in localStorage (default closed; open when the bundle has no hints). The model's own evaluation stays greyed inside it.

After the reveal, **Analyze on Lichess** and **Analyze on Chess.com** open the puzzle's starting position. In the game viewer they open the position at the selected move. **Copy PGN (with line)** includes the starting position, a study note, Stockfish's line when available, and the game move as a variation when it differs from that line.

### Grading

Grades are worked out from what you did; there are no self-grade buttons. A clean first-try solve is **Good** (3). Solving with hints or on the 2nd try is **Hard** (2). Revealing or missing is **Again** (1). Again is due in 20 h, so a miss comes back in the next day's session and not in the same sitting. A solve that does not retire the card is due in 1 day at first, and later intervals follow SM-2.

### Mastery (retirement)

A position is **mastered** and never scheduled again when either:

- you solve it cleanly (right on the first try, no hints) and did not miss it in the 20 h before; or
- you press **4 · Mark learnt**.

A clean solve less than 20 h after a miss is only scheduled, for the next day, and the next clean solve retires the card. Mastered positions leave sessions and due counts. Positions shows a "mastered" chip with **un-retire**, which puts the card back as due now. The trainer's opt-in **include mastered** checkbox practises them anyway. Missing a mastered position, there or in its study view, un-retires it. The thresholds are constants at the top of `web/static/study.js`.

The rule is applied to the whole log each time it is replayed, so a change to it also re-judges past reviews.

## Progress sync between devices

Study progress is an append-only log of events: a grade, "learnt" or un-retire, each with a random event id, the position, the grade, attempts, hints, a timestamp and a per-browser device id. Card state, mastery and the daily count are recomputed from the log. Two devices merge by taking the union of their events by id, so the merge never conflicts and gives the same result whatever the order.

- **Where it is stored.** Each browser keeps the log in localStorage under one key (`cl.log`), together with the sync cursor, so the cursor never claims events that are not stored next to it. Every write first merges what is already stored, so a second tab never drops the first tab's events, and tabs pick up each other's writes at once. Unreadable or wrong-shaped values are copied to `cl.corrupt.<key>.<time>` and reset, and the next sync fetches the whole server log. `web serve` also stores the union in `work/study_progress.json` (gitignored), served at `GET/POST /api/progress`. A puzzle learnt on the Mac therefore disappears on the desktop once that tab syncs. A tab syncs on load, on focus, when it becomes visible, every minute while visible, and shortly after each answer.
- **Indicator.** The top bar shows "synced ✓" (hover for the last sync time). With offline edits it shows "sync: offline · N pending": events stay queued and are pushed with backoff. "· N not synced" counts events the server refused, for example a position missing from the served bundle. They still count in this browser, and the tooltip lists the reasons. "sync: local storage error" means the browser could not save the log (e.g. storage full). It stays up until a later save works, even if syncs succeed. Served by a plain static server (no API), the app says "sync: local only" and keeps working from localStorage.
- **Migration.** Progress from the old localStorage format (`cl.srs`) is converted once into events, so nothing is lost.
- **Server checks.** The file is written atomically (temp file + `os.replace`) while holding an `flock` on a sidecar `.study_progress.json.lock`. Before each write the server merges what is on disk, so two server processes on one file keep each other's events. A file the server cannot read is never overwritten. Requests must be same-origin JSON (no CORS headers; cross-site requests are refused), at most 1 MB per request and 50,000 events in the store. A bad request as a whole (not JSON, wrong type, too large, no event list) gets a 400. Each event is then checked on its own: a strict schema, a position id that exists in the served bundle, and a time between 2020 and one day after the server's clock. Valid events are stored. Refused ones come back in `rejected` with the reason, so one bad event never blocks the rest.
- **Daily counts.** "Reviewed today" uses your local date.

## On your phone

Open the same URL in your phone's browser (e.g. over Tailscale; the server has no login, so keep it on a private network). The layout is made for ~360–430 px portraits: the board fills the width, Show answer / Next puzzle sit in a bar pinned to the bottom of the screen, the filters fold behind a "Filters (n active)" button, and the Positions and Games lists become cards. Drag a piece with your finger, or tap it and then tap its target square. In the game viewer, swipe the board left or right to step through the moves. Held sideways, the board is sized to the screen height with the panel beside it. Keyboard hints are hidden on touch screens.

## Data sources

- **Hints** come from `work/hints.jsonl`. `unblunder hints` reads `work/critical_positions.jsonl`, runs Stockfish at `--depth 18` with `--workers N`, caches in `work/hints_cache/`, and takes its one-line ideas from the guided/unguided LLM files when present, else from rules. `web build` merges them by id (ids with no matching position are ignored) and prints how many positions have hints. Without the file the app still works: the Hint key just highlights the piece to move and the answer card shows Stockfish's move and eval.
- **Explanations** come from `work/queen_guided.jsonl` when it exists. There the LLM explains Stockfish's move ("Why Stockfish's move works"), and a `none` match shows Stockfish only. Otherwise they come from `work/queen_outputs.jsonl`, labelled "model's own pick, may disagree", with a check of whether it matches Stockfish. With neither file the app is Stockfish-only. The model's own evaluation sentence is shown greyed out next to Stockfish's number, because it is often wrong. The files come from the optional GPU runs in [`queen/README.md`](../queen/README.md).
- **Build.** It needs the review cache in `work/review/` (`unblunder review`). It takes about 10 s for 2,500 games and writes about 25 MB, mostly per-game files that load only when opened. The first page load is about 200 KB. The app needs no Node (only its tests use it) and no CDN; it is plain HTML/CSS/JS. Piece artwork comes from python-chess (`chess.svg`, Colin M.L. Burnett's set) at build time.

## Serve flags

If the port is taken, `serve` tries the next free one; `--strict-port` fails instead (for a service unit, so the URL never moves). `--progress PATH` moves the progress store. Pass `--port`, `--host`, `--out`, `--hints` or `--no-build` to change the rest. The server binds 127.0.0.1 by default and has no login, so expose it only on a private network.

## Tests

- `node --test web/tests/` covers the study logic and the sync client with no dependencies.
- `tests/test_progress.py` covers the API.
- `node web/tests/smoke_shots.mjs http://127.0.0.1:8791/ web/tests/shots` drives two headless Chromium profiles through the trainer and cross-device sync against a running `web serve`, and saves screenshots there.
- `node web/tests/mobile_shots.mjs http://127.0.0.1:8794/ web/tests/shots` checks the phone layout in an emulated Pixel-class phone against a running `web serve`.
