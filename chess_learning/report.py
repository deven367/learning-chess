"""Weakness statistics, 'Top 5 things to fix', study positions -> report.md / report.html."""

from __future__ import annotations

import html
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

import chess
import chess.svg

from .analysis import THRESHOLDS, GameAnalysis
from .games import GameRecord

GOAL: int | None = None  # rating goal in the title, summary and chart; set by the CLI's --goal


def goal(rating: int | None) -> int:
    """The rating goal: --goal when given, else the next round hundred at least 150 above the current rating
    (1280 -> 1500), so the report suits any player."""
    if GOAL is not None:
        return GOAL
    return 1500 if rating is None else -(-(rating + 150) // 100) * 100

WIN_WP, LOST_WP = 80.0, 20.0  # "clearly winning" / "clearly lost" thresholds (player-POV win%)


def pct(a: float, b: float) -> str:
    return f"{100 * a / b:.0f}%" if b else "–"


def per100(a: float, b: float) -> str:
    return f"{100 * a / b:.1f}" if b else "–"


def table(headers: list[str], rows: list[list]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def decisive_error(ga: GameAnalysis):
    """The player's single worst move of a game (if it was at least a mistake)."""
    moves = [m for m in ga.player_moves if m.cls in ("mistake", "blunder")]
    return max(moves, key=lambda m: m.drop) if moves else None


# ---------------------------------------------------------------- statistics


def results_by_color(games: list[GameRecord]) -> list[list]:
    rows = []
    for color in ("white", "black", None):
        gs = [g for g in games if color is None or g.color == color]
        c = Counter(g.outcome for g in gs)
        rows.append([color or "**total**", len(gs), c["win"], c["draw"], c["loss"], pct(sum(g.score for g in gs), len(gs))])
    return rows


def opening_stats(games: list[GameRecord], by_uuid: dict[str, GameAnalysis], color: str) -> list[dict]:
    gs = [g for g in games if g.color == color]
    base_score = sum(g.score for g in gs) / len(gs) if gs else 0
    min_n = max(8, round(0.02 * len(gs)))
    groups: dict[str, list[GameRecord]] = defaultdict(list)
    for g in gs:
        groups[g.family].append(g)
    out = []
    for fam, items in groups.items():
        score = sum(g.score for g in items) / len(items)
        reviewed = [by_uuid[g.uuid] for g in items if g.uuid in by_uuid]
        pm = [m for ga in reviewed for m in ga.player_moves]
        errs = sum(m.cls in ("mistake", "blunder") for m in pm)
        out.append({
            "family": fam, "n": len(items), "score": score, "reviewed": len(reviewed),
            "err100": 100 * errs / len(pm) if pm else None,
            "flag": len(items) >= min_n and score <= base_score - 0.05,
            "deficit": (base_score - score) * len(items),
        })
    out.sort(key=lambda r: -r["n"])
    return out


def phase_stats(analyses: list[GameAnalysis]) -> list[list]:
    rows = []
    for ph in ("opening", "middlegame", "endgame"):
        pm = [m for ga in analyses for m in ga.player_moves if m.phase == ph]
        c = Counter(m.cls for m in pm)
        rows.append([ph, len(pm), per100(c["inaccuracy"], len(pm)), per100(c["mistake"], len(pm)),
                     per100(c["blunder"], len(pm)), f"{mean(m.drop for m in pm):.1f}" if pm else "–"])
    return rows


def ending_stats(games: list[GameRecord]) -> dict:
    losses = [g for g in games if g.outcome == "loss"]
    wins = [g for g in games if g.outcome == "win"]
    return {"losses": Counter(g.how for g in losses), "wins": Counter(g.how for g in wins),
            "n_losses": len(losses), "n_wins": len(wins)}


def time_stats(analyses: list[GameAnalysis]) -> dict:
    pm, tt, games_tt = [], [], 0
    for ga in analyses:
        base = ga.game.base_inc[0]
        if not base:
            continue
        moves = [m for m in ga.player_moves if m.clock_before is not None]
        low = [m for m in moves if m.clock_before < 0.1 * base]
        pm += moves
        tt += low
        games_tt += bool(low)
    low_ids = {id(m) for m in tt}
    calm = [m for m in pm if id(m) not in low_ids]
    blunders = [m for m in pm if m.cls == "blunder"]
    by_phase = {ph: mean([m.time_spent for m in pm if m.phase == ph and m.time_spent is not None] or [0])
                for ph in ("opening", "middlegame", "endgame")}
    return {"moves": len(pm), "tt_moves": len(tt), "games_tt": games_tt, "games": len(analyses), "calm": len(calm),
            "blunder_tt": sum(m.cls == "blunder" for m in tt), "blunder_calm": sum(m.cls == "blunder" for m in calm),
            "err_tt": sum(m.cls in ("mistake", "blunder") for m in tt),
            "err_calm": sum(m.cls in ("mistake", "blunder") for m in calm),
            "blunders": len(blunders), "hasty_blunders": sum("hasty" in m.tags for m in blunders),
            "spent_by_phase": by_phase}


def after_own_moves(ga: GameAnalysis) -> list[float]:
    """Player-POV win% right after each of the player's moves (positions the player actually reached;
    a one-ply opponent blunder the player never exploited does not count as 'winning')."""
    return [ga.player_wp[m.ply + 1] for m in ga.player_moves] or [50.0]


def conversion_stats(analyses: list[GameAnalysis]) -> dict:
    winning = [ga for ga in analyses if max(after_own_moves(ga)) >= WIN_WP]
    lost = [ga for ga in analyses if min(after_own_moves(ga)) <= LOST_WP]
    return {"winning": len(winning), "converted": sum(ga.game.score == 1 for ga in winning),
            "winning_drawn": sum(ga.game.score == 0.5 for ga in winning),
            "winning_lost": sum(ga.game.score == 0 for ga in winning),
            "thrown": [ga for ga in winning if ga.game.score < 1],
            "lost": len(lost), "saved": sum(ga.game.score >= 0.5 for ga in lost),
            "comeback_wins": sum(ga.game.score == 1 for ga in lost)}


def tactic_stats(analyses: list[GameAnalysis], thresholds=THRESHOLDS) -> dict:
    chances = punished = 0
    for ga in analyses:
        for prev, cur in zip(ga.moves, ga.moves[1:]):
            if not prev.is_player and cur.is_player and prev.drop >= thresholds[1]:
                chances += 1
                punished += cur.drop < thresholds[0]
    pm = [m for ga in analyses for m in ga.player_moves]
    return {"chances": chances, "punished": punished, "missed": chances - punished,
            "hung": sum("hung_piece" in m.tags for m in pm), "allowed_tactic": sum("allowed_tactic" in m.tags for m in pm),
            "games": len(analyses)}


# ---------------------------------------------------------------- top 5

ADVICE = {
    "hung": ("Stop hanging pieces",
             "Before every move, a 5-second blunder check: what does this move leave undefended, and what are ALL "
             "of the opponent's checks, captures and threats after it?"),
    "tactic": ("Spot the opponent's tactics",
               "Your mistakes let the opponent win material a few moves later (forks, pins, mates). Daily tactics "
               "puzzles (15-20 min) and asking 'what is my opponent threatening?' after each of their moves."),
    "missed": ("Punish your opponent's mistakes",
               "When the opponent's move changes the position, look first for checks, captures and attacks; at 1300 "
               "most games are decided by who notices the free piece."),
    "clock": ("Manage the clock",
              "Keep >= 2 minutes for the last phase of a 10+0 game: play known openings quickly, spend time only "
              "in critical (tactical) positions, and simplify when ahead."),
    "hasty": ("Slow down in critical moments",
              "Many blunders were played in under 5 seconds with plenty of time left. Sit on your hands when "
              "there are captures or checks on the board."),
    "convert": ("Convert winning positions",
                "Once you are clearly winning, trade pieces, remove counterplay and check every opponent check "
                "and capture before moving; avoid 'hope' attacks."),
    "endgame": ("Endgame technique",
                "Practise basic endgames (king activity, passed pawns, rook endings) - many decisive errors came "
                "with few pieces left."),
    "middlegame": ("Middlegame calculation",
                   "Most decisive errors came between move 13 and the endgame: before each move list the "
                   "opponent's forcing replies (checks, captures, threats) and calculate them one move deeper."),
    "opening": ("Opening play",
                "Decisive errors already in the first 12 moves: learn the main ideas and traps of your 2-3 main "
                "openings rather than more lines."),
}


def top_fixes(games: list[GameRecord], analyses: list[GameAnalysis], openings: dict[str, list[dict]]) -> list[dict]:
    """Rank weaknesses by estimated points lost per 100 games (categories overlap, so do not add them up)."""
    n = len(analyses)
    lost_pts: dict[str, float] = defaultdict(float)
    counts: dict[str, int] = defaultdict(int)
    for ga in analyses:
        if ga.game.score == 1:
            continue
        pts = 1 - ga.game.score
        err = decisive_error(ga)
        tags = set(err.tags) if err else set()
        cats = set()
        if "hung_piece" in tags:
            cats.add("hung")
        if tags & {"allowed_tactic", "allowed_mate"}:
            cats.add("tactic")
        if tags & {"missed_tactic", "missed_mate"}:
            cats.add("missed")
        if "time_trouble" in tags or (ga.game.how == "timeout" and ga.player_wp[-1] >= 30):
            cats.add("clock")
        if "hasty" in tags:
            cats.add("hasty")
        if max(after_own_moves(ga)) >= WIN_WP:
            cats.add("convert")
        if err:
            cats.add(err.phase)
        for c in cats:
            lost_pts[c] += pts
            counts[c] += 1
    out = []
    ts, cs, tm = tactic_stats(analyses), conversion_stats(analyses), time_stats(analyses)
    ph = {r[0]: r for r in phase_stats(analyses)}
    non_won = sum(ga.game.score < 1 for ga in analyses)
    evidence = {
        "hung": f"{ts['hung']} hung-piece mistakes/blunders in {n} reviewed games ({ts['hung'] / max(n, 1):.2f} per game)",
        "tactic": f"{ts['allowed_tactic']} mistakes that allowed a tactic winning material within 4 plies",
        "missed": f"you punished only {ts['punished']}/{ts['chances']} ({pct(ts['punished'], ts['chances'])}) of the opponent's mistakes/blunders",
        "clock": f"{pct(tm['games_tt'], tm['games'])} of games reach <10% clock; blunders per 100 moves "
                 f"{per100(tm['blunder_tt'], tm['tt_moves'])} in time trouble vs {per100(tm['blunder_calm'], tm['calm'])} otherwise",
        "hasty": f"{tm['hasty_blunders']}/{tm['blunders']} blunders played in <5 s with >30% of the clock left",
        "convert": f"converted {cs['converted']}/{cs['winning']} ({pct(cs['converted'], cs['winning'])}) games where you reached >=80% win chance "
                   f"({cs['winning_drawn']} drawn, {cs['winning_lost']} lost)",
        "endgame": f"the decisive error of {counts['endgame']}/{non_won} non-won games came in the endgame; blunders per 100 moves: "
                   f"endgame {ph['endgame'][4]} vs opening {ph['opening'][4]}, middlegame {ph['middlegame'][4]}",
        "middlegame": f"the decisive error of {counts['middlegame']}/{non_won} non-won games came in the middlegame; "
                      f"blunders per 100 moves: middlegame {ph['middlegame'][4]} vs endgame {ph['endgame'][4]}",
        "opening": f"the decisive error of {counts['opening']}/{non_won} non-won games came by move 12; opening blunders per 100 moves: "
                   f"{ph['opening'][4]}",
    }
    for c, pts in lost_pts.items():
        title, advice = ADVICE[c]
        out.append({"title": title, "points": 100 * pts / n, "games": counts[c], "evidence": evidence[c], "advice": advice})
    total = len(games)
    for color, rows in openings.items():
        flagged = [r for r in rows if r["flag"]]
        if flagged and total:
            worst = max(flagged, key=lambda r: r["deficit"])
            out.append({"title": f"Fix or replace the {worst['family']} as {color.title()}",
                        "points": 100 * worst["deficit"] / total, "games": worst["n"],
                        "evidence": f"{worst['n']} games, score {worst['score']:.0%} vs your {color} average",
                        "advice": "Either study its typical plans and traps or switch to a simpler line you understand."})
    out.sort(key=lambda r: -r["points"])
    return out[:5]



def _queen_line(fen: str, cl) -> str:
    """queen's critical_line is a dict with legal_steps[*].uci; render it as SAN from `fen`."""
    if isinstance(cl, str):
        return cl
    if isinstance(cl, list):
        return " ".join(map(str, cl))
    if not isinstance(cl, dict):
        return ""
    board, sans = chess.Board(fen), []
    for step in cl.get("legal_steps") or []:
        try:
            mv = chess.Move.from_uci(step["uci"])
        except (KeyError, TypeError, ValueError):
            break
        if mv not in board.legal_moves:
            break
        sans.append(board.san(mv))
        board.push(mv)
    return " ".join(sans)

# ---------------------------------------------------------------- markdown


def rating_trend(games: list[GameRecord]) -> tuple[str, list[tuple[str, int]]]:
    if not games:
        return "No games.", []
    months: dict[str, list[GameRecord]] = defaultdict(list)
    for g in games:
        months[g.date[:7]].append(g)
    series = [(m, gs[-1].rating) for m, gs in sorted(months.items())]
    peak = max(games, key=lambda g: g.rating)
    cutoff = games[-1].end_time - 90 * 86400
    ago = next((g for g in games if g.end_time >= cutoff), games[0])
    target = goal(games[-1].rating)
    lines = [f"Current **{games[-1].rating}** ({games[-1].date}), peak **{peak.rating}** ({peak.date}), "
             f"last 90 days {games[-1].rating - ago.rating:+d}. Distance to {target}: **{target - games[-1].rating}**.",
             "", "<!--chart:rating-->", ""]
    rows = [[m, len(months[m]), r, pct(sum(g.score for g in months[m]), len(months[m]))] for m, r in series[-18:]]
    lines.append(table(["month", "games", "rating at month end", "score"], rows))
    return "\n".join(lines), series


def study_section(critical: list[dict], queen: dict[str, dict], n: int) -> str:
    parts = []
    for i, r in enumerate(critical[:n], 1):
        side = "White" if r["color"] == "white" else "Black"
        parts += [f"### {i}. {r['opening']} — move {r['move_number']} as {side} ({r['date']})", "",
                  f"<!--board:{r['fen']}|{r['color']}-->", "",
                  f"- FEN: `{r['fen']}`",
                  f"- You played **{r['played_san']}** ({r['classification']}, win chance {r['win_prob_before']:.0f}% → "
                  f"{r['win_prob_after']:.0f}%, eval {r['eval_before']} → {r['eval_after']})",
                  f"- Stockfish: **{r['best_san']}** — line: {' '.join(r['pv_san'])}",
                  f"- Tags: {', '.join(r['tags'])} · clock {_clock(r['clock_seconds'])} · [game]({r['game_url']})"]
        q = queen.get(r["id"])
        if q and not q.get("error"):
            quci = q.get("best_move_uci")
            if not quci:
                parts.append(f"- Model ({q.get('move_source', 'queen')}): no legal move parsed")
            else:
                qmove = q.get("best_move_san") or quci
                if quci == r["best_uci"]:
                    flag = "agrees with Stockfish"
                elif quci == r["played_uci"]:
                    flag = "⚠ suggests the move you actually played — Stockfish disagrees"
                else:
                    flag = f"⚠ disagrees with Stockfish ({r['best_san']})"
                parts.append(f"- Model ({q.get('move_source', 'queen')}): **{qmove}** — {flag}")
            line = _queen_line(r["fen"], q.get("critical_line"))
            if line:
                parts.append(f"- Model line: {line}")
            if q.get("text"):
                parts += ["", "> " + q["text"].strip().replace("\n", "\n> ")]
        parts.append("")
    return "\n".join(parts) if parts else "No critical positions (run `extract` first)."


def _clock(s) -> str:
    return "–" if s is None else f"{int(s) // 60}:{int(s) % 60:02d}"


def _trend_cell(t: dict) -> str:
    if t["recent_per100"] is None or t["prior_per100"] is None:
        return "·"
    return f"{t['arrow']} {t['recent_per100']:.1f} vs {t['prior_per100']:.1f}"


def _practice_cell(pr: dict) -> str:
    """chess.com themes that are likely still there, plus the free lichess theme (always)."""
    li = f"[lichess: {pr['lichess']['theme']}]({pr['lichess']['url']})"
    return f"chess.com: {' / '.join(pr['chesscom']['themes'])}; {li}" if pr["chesscom"]["themes"] else li


def patterns_section(pj: dict, n: int = 12, n_examples: int = 3) -> list[str]:
    """'Recurring patterns' from work/patterns.json (chess-learning patterns)."""
    from .patterns import example_line

    t, prm = pj["totals"], pj["params"]
    top = {s["key"] for s in pj["summary"]["top_repeated"]}
    md = ["## Recurring patterns", "",
          f"Across {t['games']} reviewed games, {t['errors']} of your moves were a {prm['min_class']} or worse. "
          f"**{t['tactical_pct']:.0f}%** of them match a tactical pattern; {t['unclassified_pct']:.0f}% are unclassified "
          "(no rule fired: positional, or too deep for the cached line). *Missed* = the motif was in Stockfish's best line; "
          "*allowed* = the opponent's refutation of your move used it. Cost = points lost per 100 games when it was the "
          "game's decisive error (as in the Top 5), plus win chance lost per 100 games; labels overlap. "
          f"Trend = per 100 games, last {pj['window_days']} days before {pj['as_of']} ({t['recent_games']} games) vs the "
          f"{t['prior_games']} games before (↑ more often = worse, ↓ better, → no significant change). ★ = repeated: ≥{prm['min_occ']} times in ≥{prm['min_games']} games and "
          f"still seen in the last {pj['window_days']} days. One-page version: `patterns.md`.", "",
          table(["#", "pattern", "missed", "allowed", "games", "pts/100 games", "win chance/100", "trend (90 d)",
                 "practice (chess.com / lichess)"],
                [[p["rank"], f"{p['name']}{' ★' if p['repeated'] else ''}", p["missed"]["occurrences"],
                  p["allowed"]["occurrences"], p["games"], f"{p['points_per_100']:.1f}", f"{p['chance_per_100']:.1f}",
                  _trend_cell(p["trend"]),
                  _practice_cell(p["practice"])] for p in pj["patterns"][:n]]), ""]
    if pj["summary"]["top_repeated"]:
        md += ["**Practise first:**", ""]
        md += [f"{i}. {s['advice']}" for i, s in enumerate(pj["summary"]["top_repeated"], 1)]
        md.append("")
    ctx = [c for c in pj["context"] if c["key"] != "unclassified"]
    if ctx:
        md += ["Context of the same errors:", "",
               table(["context", "errors", "share", "per 100 games", "trend (90 d)"],
                     [[c["name"], c["occurrences"], f"{100 * c['share_of_errors']:.0f}%",
                       f"{100 * c['occurrences'] / max(t['games'], 1):.1f}",
                       _trend_cell(c["trend"])] for c in ctx]), ""]
    for p in pj["patterns"][:n]:
        if p["key"] not in top or not p["examples"]:
            continue
        md += [f"### {p['name']} — examples", ""]
        md += [f"- {example_line(e)}" for e in p["examples"][:n_examples]]
        md.append("")
    return md


def build_markdown(user: str, time_class: str, games: list[GameRecord], analyses: list[GameAnalysis],
                   critical: list[dict], queen: dict[str, dict], study_n: int = 12,
                   patterns: dict | None = None) -> tuple[str, list]:
    by_uuid = {ga.game.uuid: ga for ga in analyses}
    trend_md, series = rating_trend(games)
    openings = {c: opening_stats(games, by_uuid, c) for c in ("white", "black")}
    end, tm, cs, ts = ending_stats(games), time_stats(analyses), conversion_stats(analyses), tactic_stats(analyses)
    pm = [m for ga in analyses for m in ga.player_moves]
    rv = sorted(ga.game.date for ga in analyses)
    target = goal(games[-1].rating if games else None)
    md = [f"# Road to {target} — {user} ({time_class})", "",
          f"Generated {datetime.now(timezone.utc):%Y-%m-%d}. {len(games)} {time_class} games"
          + (f" ({games[0].date} → {games[-1].date})" if games else "")
          + f"; Stockfish-reviewed: **{len(analyses)}**" + (f" ({rv[0]} → {rv[-1]})" if rv else "") + ". "
          "Engine-based numbers use the reviewed games only. Inaccuracy/mistake/blunder = a drop of "
          f"{THRESHOLDS[0]:.0f}/{THRESHOLDS[1]:.0f}/{THRESHOLDS[2]:.0f} points of win chance.", ""]
    if pm:
        c = Counter(m.cls for m in pm)
        md += [f"Per game you average **{c['blunder'] / len(analyses):.2f} blunders**, {c['mistake'] / len(analyses):.2f} mistakes "
               f"and {c['inaccuracy'] / len(analyses):.2f} inaccuracies; mean win chance lost per move {mean(m.drop for m in pm):.1f}.", ""]

    md += [f"## Top 5 things to fix to reach {target}", "",
           "Ranked by estimated points lost per 100 reviewed games (a lost game whose decisive error has that cause = 1 point, "
           "a draw = 0.5; causes overlap, so do not add them up).", ""]
    for i, f in enumerate(top_fixes(games, analyses, openings), 1):
        md += [f"{i}. **{f['title']}** — ~{f['points']:.1f} points / 100 games ({f['games']} games). "
               f"Evidence: {f['evidence']}. *{f['advice']}*"]
    md.append("")
    if patterns:
        md += patterns_section(patterns)
    md += ["## Rating trend", "", trend_md, "",
           "## Results by colour", "", table(["colour", "games", "W", "D", "L", "score"], results_by_color(games)), ""]

    md += ["## Openings", "", "Grouped by opening family. ⚠ = played often and scoring ≥5 points "
           "below your average with that colour. Errors = mistakes+blunders per 100 moves (reviewed games).", ""]
    for color, rows in openings.items():
        md += [f"### As {color.title()}", "",
               table(["opening", "games", "score", "reviewed", "errors/100", ""],
                     [[r["family"], r["n"], f"{r['score']:.0%}", r["reviewed"],
                       "–" if r["err100"] is None else f"{r['err100']:.1f}", "⚠" if r["flag"] else ""] for r in rows[:12]]), ""]

    md += ["## Errors by phase", "", "Opening = moves 1–12, endgame = ≤6 queens/rooks/minors on the board.", "",
           table(["phase", "your moves", "inaccuracies/100", "mistakes/100", "blunders/100", "avg win% lost/move"],
                 phase_stats(analyses)), ""]

    md += ["## How games end", "",
           table(["", "games", "resigned", "checkmated", "timeout", "abandoned", "other"],
                 [[k, end[f"n_{k}"], *(pct(end[k][c], end[f"n_{k}"]) for c in ("resigned", "checkmated", "timeout", "abandoned")),
                   pct(end[f"n_{k}"] - sum(end[k][c] for c in ("resigned", "checkmated", "timeout", "abandoned")), end[f"n_{k}"])]
                  for k in ("losses", "wins")]),
           "", f"Timeouts are **{pct(end['losses']['timeout'], end['n_losses'])}** of your losses "
           "('wins' row = how your opponents lost).", ""]

    sp = tm["spent_by_phase"]
    md += ["## Time management", "",
           f"- {pct(tm['games_tt'], tm['games'])} of reviewed games reach time trouble (<10% of the base clock); "
           f"{pct(tm['tt_moves'], tm['moves'])} of your moves are played there.",
           f"- Blunders per 100 moves: **{per100(tm['blunder_tt'], tm['tt_moves'])}** in time trouble vs "
           f"**{per100(tm['blunder_calm'], tm['calm'])}** otherwise (mistakes+blunders: {per100(tm['err_tt'], tm['tt_moves'])} vs "
           f"{per100(tm['err_calm'], tm['calm'])}).",
           f"- {tm['hasty_blunders']} of {tm['blunders']} blunders were played in <5 s with >30% of the clock left.",
           f"- Average seconds per move: opening {sp['opening']:.1f}, middlegame {sp['middlegame']:.1f}, endgame {sp['endgame']:.1f}.", ""]

    md += ["## Conversion and comebacks", "",
           f"- Conversion: won **{cs['converted']}/{cs['winning']}** ({pct(cs['converted'], cs['winning'])}) games in which you "
           f"reached ≥{WIN_WP:.0f}% win chance (≈ +3.8) after one of your moves; {cs['winning_drawn']} drawn, {cs['winning_lost']} lost.",
           f"- Comebacks: saved **{cs['saved']}/{cs['lost']}** ({pct(cs['saved'], cs['lost'])}) games in which you were at "
           f"≤{LOST_WP:.0f}% after one of your moves ({cs['comeback_wins']} won).", ""]

    md += ["## Tactics", "",
           f"- Opponent mistakes/blunders you faced: {ts['chances']} ({ts['chances'] / max(ts['games'], 1):.1f} per game); you "
           f"punished **{pct(ts['punished'], ts['chances'])}** (next move lost <{THRESHOLDS[0]:.0f} win% points), missed "
           f"{ts['missed']}.",
           f"- Your own mistakes that hung material (lost ≥2 pawns within 2 plies): {ts['hung']} "
           f"({ts['hung'] / max(ts['games'], 1):.2f} per game); that allowed a tactic within 4 plies: {ts['allowed_tactic']}.", ""]

    md += ["## Study these positions", "",
           "Your costliest recent mistakes (priority = win chance lost × recency). All of them are in `puzzles.pgn` / `puzzles.csv`.", "",
           study_section(critical, queen, study_n)]
    return "\n".join(md), series


# ---------------------------------------------------------------- html


def _inline(s: str) -> str:
    s = html.escape(s, quote=False)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<![\w*])\*([^*]+)\*(?![\w*])", r"<em>\1</em>", s)
    return re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', s)


def rating_svg(series: list[tuple[str, int]], w: int = 760, h: int = 220) -> str:
    if len(series) < 2:
        return ""
    pad_l, pad_r, pad_t, pad_b = 44, 12, 12, 26
    lo, hi = min(r for _, r in series), max(r for _, r in series)
    lo, hi = (lo // 50) * 50, (hi // 50 + 1) * 50
    x = lambda i: pad_l + i * (w - pad_l - pad_r) / (len(series) - 1)  # noqa: E731
    y = lambda r: pad_t + (hi - r) * (h - pad_t - pad_b) / (hi - lo)  # noqa: E731
    grid = "".join(f'<line x1="{pad_l}" x2="{w - pad_r}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grid"/>'
                   f'<text x="{pad_l - 6}" y="{y(v) + 4:.1f}" text-anchor="end">{v}</text>'
                   for v in range(lo, hi + 1, max(50, ((hi - lo) // 4 // 50) * 50)))
    years = "".join(f'<text x="{x(i):.1f}" y="{h - 6}" text-anchor="middle">{m[:4]}</text>'
                    for i, (m, _) in enumerate(series) if m.endswith("-01") or i == 0)
    pts = " ".join(f"{x(i):.1f},{y(r):.1f}" for i, (_, r) in enumerate(series))
    dots = "".join(f'<circle cx="{x(i):.1f}" cy="{y(r):.1f}" r="7" class="hit"><title>{m}: {r}</title></circle>'
                   for i, (m, r) in enumerate(series))
    target = goal(series[-1][1] if series else None)
    goal_line = f'<line x1="{pad_l}" x2="{w - pad_r}" y1="{y(target):.1f}" y2="{y(target):.1f}" class="goal"/>' if lo <= target <= hi else ""
    return (f'<svg class="chart" viewBox="0 0 {w} {h}" role="img" aria-label="Rating at the end of each month">'
            f'{grid}{goal_line}{years}<polyline points="{pts}" class="line"/>{dots}</svg>')


def board_svg(fen: str, color: str) -> str:
    return chess.svg.board(chess.Board(fen), orientation=chess.WHITE if color == "white" else chess.BLACK, size=320)


def md_to_html(md: str, series: list) -> str:
    out, para, in_list, in_table, quote = [], [], None, False, []

    def flush():
        nonlocal in_list, in_table
        if para:
            out.append("<p>" + _inline(" ".join(para)) + "</p>")
            para.clear()
        if quote:
            out.append("<blockquote>" + "<br>".join(_inline(q) for q in quote) + "</blockquote>")
            quote.clear()
        if in_list:
            out.append(f"</{in_list}>")
            in_list = None
        if in_table:
            out.append("</tbody></table>")
            in_table = False

    for line in md.splitlines():
        if m := re.match(r"<!--board:(.+)\|(\w+)-->", line):
            flush()
            out.append('<div class="board">' + board_svg(m.group(1), m.group(2)) + "</div>")
        elif line.strip() == "<!--chart:rating-->":
            flush()
            out.append(rating_svg(series))
        elif m := re.match(r"(#{1,4}) (.*)", line):
            flush()
            n = len(m.group(1))
            out.append(f"<h{n}>{_inline(m.group(2))}</h{n}>")
        elif line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if all(set(c) <= {"-"} for c in cells):
                continue
            if not in_table:
                flush()
                out.append("<table><thead><tr>" + "".join(f"<th>{_inline(c)}</th>" for c in cells) + "</tr></thead><tbody>")
                in_table = True
            else:
                out.append("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in cells) + "</tr>")
        elif m := re.match(r"(- |\d+\. )(.*)", line):
            kind = "ul" if m.group(1) == "- " else "ol"
            if in_list != kind:
                flush()
                out.append(f"<{kind}>")
                in_list = kind
            out.append(f"<li>{_inline(m.group(2))}</li>")
        elif line.startswith("> "):
            quote.append(line[2:])
        elif not line.strip():
            flush()
        else:
            para.append(line)
    flush()
    return "\n".join(out)


FALLBACK_TEMPLATE = "<!DOCTYPE html><html><head><meta charset='utf-8'><title>{{title}}</title></head><body>{{body}}</body></html>"


def render_html(md: str, series: list, title: str, template: Path | None) -> str:
    tpl = template.read_text() if template and template.exists() else FALLBACK_TEMPLATE
    return tpl.replace("{{title}}", html.escape(title)).replace("{{body}}", md_to_html(md, series))
