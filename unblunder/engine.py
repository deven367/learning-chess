"""Parallel Stockfish review of every position of every game, cached per game in work/review/<uuid>.json."""

from __future__ import annotations

import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.engine

from .games import GameRecord

MATE = 100_000  # mate scores are stored as +-(MATE - moves_to_mate), white point of view
PV_PLIES = 10
_WORKER_STATE = threading.local()


class ReviewError(RuntimeError):
    """The review could not complete safely."""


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


def analyse_game(engine: chess.engine.SimpleEngine, game: GameRecord, settings: Settings) -> dict | None:
    """Evaluate the position before every move and the final position."""
    board = chess.Board(game.initial_fen)
    moves, _ = game.moves_and_clocks
    evals, pvs = [], []
    limit = settings.limit()
    stop = getattr(_WORKER_STATE, "stop", None)
    for i in range(len(moves) + 1):
        if stop is not None and stop.is_set():
            return None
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


def _write_review(path: Path, game: GameRecord, review: dict) -> None:
    tmp = None
    try:
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")
        tmp = Path(name)
        os.close(fd)
        tmp.write_text(json.dumps(review, separators=(",", ":")))
        tmp.replace(path)
    except (OSError, TypeError, ValueError) as e:
        msg = f"cache write failed for {game.url} ({game.uuid}): {e}"
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError as cleanup_error:
                msg += f" (could not remove {tmp}: {cleanup_error})"
        raise ReviewError(msg) from e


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
    stats = {"games": len(games), "cached": len(games) - len(todo), "reviewed": 0, "failed": 0,
             "positions": 0, "seconds": 0.0, "errors": []}
    if not todo:
        log(f"review: all {len(games)} games already cached")
        return stats
    (Path(work) / "review").mkdir(parents=True, exist_ok=True)
    q: queue.Queue[GameRecord] = queue.Queue()
    for g in todo:
        q.put(g)
    lock = threading.Lock()
    stop = threading.Event()
    startup_errors: list[Exception] = []
    t0 = time.perf_counter()

    def worker():
        engine = None
        try:
            engine = chess.engine.SimpleEngine.popen_uci(engine_path)
            engine.configure({"Threads": 1, "Hash": settings.hash_mb})
        except Exception as e:  # noqa: BLE001
            if engine is not None:
                engine.close()
            with lock:
                startup_errors.append(e)
            return
        _WORKER_STATE.stop = stop
        try:
            while not stop.is_set():
                try:
                    g = q.get_nowait()
                except queue.Empty:
                    break
                try:
                    res = analyse_game(engine, g, settings)
                except chess.engine.EngineTerminatedError as e:
                    raise ReviewError(f"engine terminated while reviewing {g.url} ({g.uuid}): {e}") from e
                except Exception as e:  # noqa: BLE001 - one bad PGN must not kill the run
                    with lock:
                        stats["failed"] += 1
                        stats["errors"].append(f"{g.url} ({g.uuid}): {e!r}")
                    continue
                if res is None or stop.is_set():
                    break
                _write_review(cache_path(work, g.uuid), g, res)
                with lock:
                    stats["reviewed"] += 1
                    stats["positions"] += len(res["evals"])
                    n = stats["reviewed"]
                    if n % 25 == 0 or n == len(todo):
                        dt = time.perf_counter() - t0
                        log(f"  {n}/{len(todo)} games  {stats['positions'] / dt:.0f} pos/s  {n / dt * 60:.1f} games/min")
        except ReviewError:
            stop.set()
            raise
        finally:
            _WORKER_STATE.stop = None
            engine.close()

    worker_count = max(1, min(workers, len(todo)))
    pool = ThreadPoolExecutor(max_workers=worker_count)
    try:
        tasks = [pool.submit(worker) for _ in range(worker_count)]
        for task in tasks:
            task.result()
    except KeyboardInterrupt:
        stop.set()
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    except BaseException:
        stop.set()
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    else:
        pool.shutdown(wait=True)
    stats["seconds"] = time.perf_counter() - t0
    if len(startup_errors) == worker_count:
        raise ReviewError(f"engine start failed for all {worker_count} review workers: {startup_errors[0]}") from startup_errors[0]
    if stats["failed"] and not stats["reviewed"]:
        raise ReviewError(f"review failed for all {stats['failed']} uncached games: {stats['errors'][0]}")
    stats["errors"].extend(f"engine start failed: {e!r}" for e in startup_errors)
    if stats["errors"]:
        print(f"review: {stats['failed']} of {len(todo)} uncached games failed, "
              f"{len(startup_errors)} worker startup errors", file=sys.stderr)
        for error in stats["errors"][:10]:
            print(f"  error: {error}", file=sys.stderr)
    return stats
