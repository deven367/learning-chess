"""Select the player's mistakes/blunders as critical positions; export JSONL, puzzle PGN and Anki CSV."""

from __future__ import annotations

import csv
import json
import sys
import time
from pathlib import Path

import chess
import chess.pgn

from .analysis import GameAnalysis, fmt_eval

HALF_LIFE_DAYS = 180  # recency weighting: a blunder from 6 months ago counts half as much as today's


def critical_positions(analyses: list[GameAnalysis], now: float | None = None, min_cls=("mistake", "blunder")) -> list[dict]:
    """One record per player mistake/blunder, sorted by priority = win% loss x recency weight."""
    now = now or time.time()
    out = []
    for ga in analyses:
        g = ga.game
        age_days = max(0.0, (now - g.end_time) / 86400)
        recency = 0.5 ** (age_days / HALF_LIFE_DAYS)
        for m in ga.player_moves:
            if m.cls not in min_cls:
                continue
            out.append({
                "id": f"{g.uuid}:{m.ply}",
                "fen": m.fen,
                "history": ga.fens[: m.ply],
                "game_url": g.url,
                "date": g.date,
                "time_class": g.time_class,
                "color": g.color,
                "move_number": m.move_number,
                "played_san": m.san,
                "played_uci": m.uci,
                "best_san": m.best_san,
                "best_uci": m.best_uci,
                "pv_san": m.pv_san,
                "eval_before": fmt_eval(m.cp_before, m.color),
                "eval_after": fmt_eval(m.cp_after, m.color),
                "win_prob_before": round(m.wp_before, 1),
                "win_prob_after": round(m.wp_after, 1),
                "win_prob_loss": round(m.drop, 1),
                "classification": m.cls,
                "phase": m.phase,
                "tags": m.tags,
                "opening": g.opening,
                "clock_seconds": m.clock_before,
                "rating": g.rating,
                "opponent_rating": g.opp_rating,
                "priority": round(m.drop * recency, 2),
            })
    out.sort(key=lambda r: (r["priority"], r["date"]), reverse=True)
    return out


def write_jsonl(records: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        for r in records:
            f.write(json.dumps(r, separators=(",", ":")) + "\n")


def read_jsonl(path: Path) -> list[dict]:
    if not path or not Path(path).exists():
        return []
    out = []
    with open(path) as f:
        lines = [ln for ln in f if ln.strip()]
    for i, line in enumerate(lines):
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            if i != len(lines) - 1:
                raise
            print(f"warning: skipping torn last line of {path}", file=sys.stderr)
    return out


def write_puzzles(records: list[dict], pgn_path: Path, csv_path: Path) -> None:
    """Each critical position as a puzzle: SetUp/FEN headers, solution = Stockfish PV."""
    pgn_path.parent.mkdir(parents=True, exist_ok=True)
    with open(pgn_path, "w") as f:
        for i, r in enumerate(records, 1):
            game = chess.pgn.Game()
            game.setup(chess.Board(r["fen"]))  # sets [SetUp "1"] and [FEN]
            game.headers.update({
                "Event": f"Puzzle {i}: {r['classification']} ({', '.join(r['tags'])})",
                "Site": r["game_url"], "Date": r["date"].replace("-", "."), "Round": str(i),
                "White": "?", "Black": "?", "Result": "*",
                "Annotator": f"Stockfish; you played {r['played_san']} ({r['eval_before']} -> {r['eval_after']})",
                "PuzzleId": r["id"],
            })
            node = game
            board = chess.Board(r["fen"])
            for san in r["pv_san"]:
                move = board.parse_san(san)
                node = node.add_variation(move)
                board.push(move)
            if r["pv_san"]:
                game.variations[0].comment = f"Best: {r['best_san']}. You played {r['played_san']}."
            print(game, file=f, end="\n\n")
    with open(csv_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["fen", "side", "solution_san", "game_url", "tags"])
        for r in records:
            side = "white" if chess.Board(r["fen"]).turn == chess.WHITE else "black"
            w.writerow([r["fen"], side, " ".join(r["pv_san"]), r["game_url"], " ".join(r["tags"])])

