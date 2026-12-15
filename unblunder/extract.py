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
from .games import GameRecord, selection_fingerprint

HALF_LIFE_DAYS = 180  # recency weighting: a blunder from 6 months ago counts half as much as today's
CRITICAL_FILE = "critical_positions.jsonl"
CRITICAL_META = "critical_positions.meta.json"  # which player and reviewed games the JSONL was extracted from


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


def save_critical(records: list[dict], work: Path, user: str, site: str, time_class: str,
                  analyses: list[GameAnalysis]) -> Path:
    """work/critical_positions.jsonl plus a sidecar naming the player and the reviewed games it was extracted from,
    so `report` and `web build` can tell positions extracted for another player or site from their own."""
    work = Path(work)
    path = work / CRITICAL_FILE
    write_jsonl(records, path)
    meta = {"user": user.lower(), "site": site, "time_class": time_class, "count": len(records),
            "ids": selection_fingerprint(r["id"] for r in records), "games": len(analyses),
            "fingerprint": selection_fingerprint(ga.game.uuid for ga in analyses)}
    tmp = work / (CRITICAL_META + ".tmp")
    tmp.write_text(json.dumps(meta, separators=(",", ":")))
    tmp.replace(work / CRITICAL_META)
    return path


def _game_line(g: GameRecord, ga: GameAnalysis | None) -> tuple[list[str], list[str]]:
    """FEN before each move and the moves (UCI) of a game, from its analysis or else from its PGN."""
    if ga is not None:
        return ga.fens, [m.uci for m in ga.moves]
    board, fens, ucis = chess.Board(g.initial_fen), [], []
    for mv in g.moves_and_clocks[0]:
        fens.append(board.fen())
        ucis.append(mv.uci())
        board.push(mv)
    return fens, ucis


def position_in_game(rec: dict, g: GameRecord, line: tuple[list[str], list[str]]) -> bool:
    """Is `rec` (id = '<uuid>:<ply>') the player's move at that ply of game `g`: same site, time class, colour,
    position and move? A game two players share has one UUID, so the colour tells whose mistake it is."""
    try:
        uuid, ply = rec["id"].rsplit(":", 1)
        ply = int(ply)
    except (KeyError, AttributeError, ValueError):
        return False
    fens, ucis = line
    if uuid != g.uuid or not 0 <= ply < len(ucis):
        return False
    if rec.get("game_url", g.url) != g.url or rec.get("time_class", g.time_class) != g.time_class:
        return False
    if rec.get("color", g.color) != g.color:
        return False
    fen = rec.get("fen")
    if not isinstance(fen, str) or fen.split()[:3] != fens[ply].split()[:3]:  # placement, side to move, castling
        return False
    if fen.split()[1] != ("w" if g.color == "white" else "b"):
        return False  # the opponent's move, not the player's
    return rec.get("played_uci") == ucis[ply]


def _read_meta(work: Path) -> dict | None:
    try:
        meta = json.loads((Path(work) / CRITICAL_META).read_text())
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def select_critical(work: Path, user: str, games: list[GameRecord], analyses: list[GameAnalysis], max_n: int,
                    warn=None) -> list[dict]:
    """The critical positions of the selected games, every one a real player move of one of `games` (same game,
    site, time class, colour, position and move), so each resolves to a game and ply.

    The saved work/critical_positions.jsonl is the study deck (`refresh` keeps it frozen; its ids match hints.jsonl
    and model outputs): its positions in the selected games are reused, in its order. It is ignored, and the
    positions recomputed from the reviews, when it was extracted for another player or site, or when it has none
    of the selected games' positions."""
    warn = warn or (lambda msg: print(msg, file=sys.stderr))
    work = Path(work)
    path = work / CRITICAL_FILE
    g_by = {g.uuid: g for g in games}
    ga_by = {ga.game.uuid: ga for ga in analyses}
    lines: dict[str, tuple[list[str], list[str]]] = {}

    def valid(recs: list[dict]) -> list[dict]:
        out, seen = [], set()
        for r in recs:
            rid = r.get("id") if isinstance(r, dict) else None
            uuid = rid.rsplit(":", 1)[0] if isinstance(rid, str) else None
            g = g_by.get(uuid)
            if g is None or rid in seen:
                continue
            if uuid not in lines:
                lines[uuid] = _game_line(g, ga_by.get(uuid))
            if position_in_game(r, g, lines[uuid]):
                seen.add(rid)
                out.append(r)
        return out

    def fresh() -> list[dict]:
        return valid(critical_positions(analyses)[:max_n])

    saved = read_jsonl(path)
    if not saved:
        return fresh()
    site = games[-1].site if games else None
    meta = _read_meta(work)
    if meta is not None and (meta.get("count") != len(saved)
                             or meta.get("ids") != selection_fingerprint(r.get("id") for r in saved if isinstance(r, dict))):
        meta = None  # the JSONL was rewritten without its sidecar: judge it by its records alone
    if meta is not None:
        who = (str(meta.get("user", "")).lower(), meta.get("site"))
        if who != (user.lower(), site):
            warn(f"{path} was extracted for {who[0]} on {who[1]}, not {user} on {site}; "
                 f"recomputing the positions (run `unblunder extract` to refresh it)")
            return fresh()
    kept = valid(saved)
    if not kept:
        recomputed = fresh()
        if recomputed:
            warn(f"{path} has no positions from the selected games; recomputing them")
        return recomputed
    if len(kept) < len(saved):
        warn(f"{path}: using the {len(kept)} of {len(saved)} positions that belong to the selected games")
    return kept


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

