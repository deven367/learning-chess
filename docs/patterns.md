# Recurring patterns

`chess-learning patterns` finds the tactical motifs you keep missing or allowing, what they cost, whether that is improving, and what to practise. chess.com players get a chess.com puzzle theme where one exists and a lichess theme otherwise; lichess players (games fetched with `scripts/fetch_lichess_games.py`) get the lichess theme only.

```bash
uv run chess-learning patterns                     # all reviewed rapid games -> work/patterns.json, reports/out/patterns.md
uv run chess-learning patterns --min-class inaccuracy --since 2026-01-01 --min-occ 8 --min-games 6
uv run chess-learning report                       # report.md/html gain a "Recurring patterns" section when work/patterns.json exists
```

## What is labelled

For every move of yours that Stockfish classed a mistake or worse (`--min-class`), `patterns` labels:

- **missed**: the motif sits in Stockfish's best line from the position before your move (what you should have played);
- **allowed**: the opponent's refutation of your move uses it, plus *hung a piece*, *walked into mate* and *missed opponent's threat*;
- **context**: time trouble, hasty, phase, blown win (≥80% → ≤50%), endgame type.

Motifs: fork, pin, skewer, discovered attack/check, double check, remove the defender, deflection, attraction, overloaded piece, trapped piece, promotion, back-rank mate, mate in 1/2/3+, free (hanging) piece, missed recapture, capture up, zwischenzug, defensive resource. Each is one documented rule; the full rules are in the docstring of [`chess_learning/patterns.py`](../chess_learning/patterns.py).

Precision comes first: a motif counts only when the line pays off (≥2 pawns or mate) and its own follow-through happens (the forked piece really falls, and so on). Anything else is "unclassified" rather than guessed: on the real data, 44% of errors get a tactical label and 56% stay unclassified.

## Ranking and trend

- **Cost.** `points_per_100` uses the Top 5's units: when the labelled error was the decisive error of a game you didn't win, it counts 1 point for a loss and 0.5 for a draw, per 100 reviewed games. `chance_per_100` is the total win chance lost per 100 games. `rank_score` = the sum of the two. Both scale with frequency × cost, so a pattern ranks high only when it is costly *and* recurring.
- **Trend.** Rate per 100 games in the last 90 days before your latest reviewed game vs the rest, using a pooled Poisson z-test: ↑ (more often) or ↓ only when |z| ≥ 1.64. Each pattern also has a monthly per-100-games series, so changes in how much you play don't fake a trend.
- **Repeated** (★): ≥8 occurrences in ≥6 games and at least one in the last 90 days (`--min-occ`, `--min-games`).

## Cost of running it

Cheap and incremental. Patterns read the cached Stockfish review. The only extra engine work is a depth-10 null-move "what was the opponent threatening?" search (`--threat-depth`), and only where it can change a label. It is capped by `--max-engine`, newest first, and cached per game in `work/patterns_cache/<uuid>.json` by ply and depth. `--no-engine` keeps the static rules only. Each search starts a fresh engine game, so results don't depend on search order. On the 2,455 reviewed rapid games, the first run takes about 22 s (1,894 searches on 12 workers) and later runs about 8.5 s.

## Outputs

- `reports/out/patterns.md`: a one-page "top patterns to practice on chess.com (or lichess) this month" for your phone, titled for the site your games came from. It shows the top 3 repeated patterns with where to practise (a chess.com theme when one likely exists, otherwise a free lichess theme), one over-the-board habit and two recent examples each.
- `work/patterns.json` (`schema_version` 1), for a dashboard or Glance widget:
  - `summary.top_repeated[]`: `{key, name, occurrences, missed, allowed, games, points_per_100, trend, arrow, chesscom_themes, chesscom_status, lichess_theme, lichess_url, advice}`.
  - `patterns[]` (ranked): `{key, name, rank, rank_score, occurrences, games, missed{…}, allowed{…}, wp_lost_total, wp_lost_mean, share_of_errors, points_per_100, chance_per_100, trend{recent_per100, prior_per100, recent_count, prior_count, z, direction, arrow}, repeated, mostly, variants, monthly[{month, games, count, per100}], examples[≤5], practice{chesscom{themes, status, removed}, lichess{theme, url}, chesscom_themes, chesscom_status, lichess_theme, lichess_url, habit, checklist, line}}`.
  - Also: `context[]` (same stats for time trouble, phase and so on), `totals`, `params`, `engine` and `months`.
- `work/pattern_occurrences.jsonl`: one line per error, with the position, moves, win% lost, clock, `missed`/`allowed` labels with details, `context`, `game_url` and `half_move_index`. Use it to audit labels.

The weekly [refresh](refresh.md) also publishes a smaller `data/insights.json` summary of this.

## Caveats

- chess.com reworked its puzzle themes in September 2026 and members/staff report Defense, Deflection, Clearance, Sacrifice, Decoy and Interference were removed ([forum thread](https://www.chess.com/forum/view/general/less-custom-puzzle-themes-why), [help center](https://support.chess.com/en/articles/8708983-how-are-the-next-puzzles-chosen-for-me-when-i-am-training)). The current menu is client-rendered, so the remaining names (status `likely`) are unconfirmed; check them under Puzzles → Custom Puzzles. Every pattern also has a free lichess theme (keys verified against lichess-org/lila `translation/source/puzzleTheme.xml`); `insights.json` `top[*]` carries a ready-to-show `practice` string and `practice_url`.
- chess.com's `?move=` game-URL parameter is undocumented, so examples link the game and give the move number.
- The review keeps one line per position, so *defensive resource* means "Stockfish's move parried the threat and held, yours didn't". It does not prove there was only one move.
