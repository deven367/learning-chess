"""Parallel Stockfish review of every position of every game, cached per game in work/review/<uuid>.json."""

from __future__ import annotations

import json
import os
import queue
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.engine

from .games import GameRecord

MATE = 100_000  # mate scores are stored as +-(MATE - moves_to_mate), white point of view
PV_PLIES = 10


def find_stockfish(explicit: str | None = None) -> str:
    for cand in (
        explicit,
        os.environ.get("STOCKFISH"),
        "bin/stockfish",
        shutil.which("stockfish"),
        "/opt/homebrew/bin/stockfish",
        "/usr/local/bin/stockfish",
    ):
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return str(cand)
    raise SystemExit("Stockfish not found: run `bash scripts/get_stockfish.sh` or pass --engine / $STOCKFISH")


@dataclass(frozen=True)
class Settings:
    depth: int | None = 13
    nodes: int | None = None
    hash_mb: int = 32

    def limit(self) -> chess.engine.Limit:
        return chess.engine.Limit(nodes=self.nodes) if self.nodes else chess.engine.Limit(depth=self.depth)

    def key(self) -> dict:
        return {"nodes": self.nodes} if self.nodes else {"depth": self.depth}


def cache_path(work: Path, uuid: str) -> Path:
    return Path(work) / "review" / f"{uuid}.json"


def load_review(work: Path, uuid: str) -> dict | None:
    p = cache_path(work, uuid)
    return json.loads(p.read_text()) if p.exists() else None


def analyse_game(engine: chess.engine.SimpleEngine, game: GameRecord, settings: Settings) -> dict:
    """Evaluate the position before every move and the final position."""
    board = chess.Board(game.initial_fen)
    moves, _ = game.moves_and_clocks
    evals, pvs = [], []
    limit = settings.limit()
    for i in range(len(moves) + 1):
        if board.is_checkmate():
            cp, pv = (-MATE if board.turn == chess.WHITE else MATE), []
        elif board.is_game_over():
            cp, pv = 0, []
        else:
            info = engine.analyse(board, limit, game=game.uuid)
            cp = info["score"].white().score(mate_score=MATE)
            pv = [m.uci() for m in info.get("pv", [])[:PV_PLIES]]
        evals.append(cp)
        pvs.append(pv)
        if i < len(moves):
            board.push(moves[i])
    return {"uuid": game.uuid, "settings": settings.key(), "evals": evals, "pvs": pvs}


def review_games(
    games: list[GameRecord],
    work: Path,
    engine_path: str,
    settings: Settings,
    workers: int,
    force: bool = False,
    log=print,
) -> dict:
    """Review games missing from the cache (or cached with other settings when force=True)."""
    todo = []
    for g in games:
        cached = load_review(work, g.uuid)
        if cached is None or (force and cached.get("settings") != settings.key()):
            todo.append(g)
    stats = {"games": len(games), "cached": len(games) - len(todo), "reviewed": 0, "positions": 0, "seconds": 0.0}
    if not todo:
        log(f"review: all {len(games)} games already cached")
        return stats
    (Path(work) / "review").mkdir(parents=True, exist_ok=True)
    q: queue.Queue[GameRecord] = queue.Queue()
    for g in todo:
        q.put(g)
    lock = threading.Lock()
    errors: list[str] = []
    t0 = time.perf_counter()

    def worker():
        try:
            engine = chess.engine.SimpleEngine.popen_uci(engine_path)
            engine.configure({"Threads": 1, "Hash": settings.hash_mb})
        except Exception as e:  # noqa: BLE001
            errors.append(f"engine start failed: {e}")
            return
        try:
            while True:
                try:
                    g = q.get_nowait()
                except queue.Empty:
                    return
                try:
                    res = analyse_game(engine, g, settings)
                except Exception as e:  # noqa: BLE001 - one bad PGN must not kill the run
                    errors.append(f"{g.url}: {e!r}")
                    continue
                tmp = cache_path(work, g.uuid).with_suffix(".tmp")
                tmp.write_text(json.dumps(res, separators=(",", ":")))
                tmp.replace(cache_path(work, g.uuid))
                with lock:
                    stats["reviewed"] += 1
                    stats["positions"] += len(res["evals"])
                    n = stats["reviewed"]
                    if n % 25 == 0 or n == len(todo):
                        dt = time.perf_counter() - t0
                        log(f"  {n}/{len(todo)} games  {stats['positions'] / dt:.0f} pos/s  {n / dt * 60:.1f} games/min")
        finally:
            engine.quit()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, min(workers, len(todo))))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    stats["seconds"] = time.perf_counter() - t0
    for e in errors[:10]:
        log(f"  error: {e}")
    if errors and not stats["reviewed"]:
        raise SystemExit("review failed for every game")
    return stats
