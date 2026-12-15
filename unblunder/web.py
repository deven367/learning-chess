"""Static study app: `unblunder web build` exports a data bundle + the app in web/static; `web serve` serves it.

Bundle layout (all JSON, written to --out, default web/dist):
  index.html, app.js, app.css,     copied from web/static (app.js imports the study.js / progress.js ES modules)
  study.js, progress.js
  data/index.json                  stats, top-5, rating series, critical-position summaries (small, loaded first)
  data/games.json                  game list for the game viewer (loaded when the viewer opens)
  data/pieces.json                 piece SVGs, rendered by python-chess (no third-party JS is used)
  data/games/<uuid>.json           one game: moves, FENs, evals, win%, plus full detail of its critical positions

Hints: work/hints.jsonl (`unblunder hints`: nudge / threat / themes / piece / answer idea / why-not, all from
Stockfish d18 + rules, merged by id into each position as `hints`; ids that match no position are ignored; without the
file the app falls back to the plain Stockfish + LLM view).

Explanations: work/queen_guided.jsonl (the LLM explains Stockfish's move) is preferred; work/queen_outputs.jsonl
(the model's own pick) is the fallback; with neither the app is Stockfish-only.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import http.server
import json
import math
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

try:
    import fcntl
except ImportError:  # not POSIX: no cross-process lock (one server per progress file)
    fcntl = None

import chess
import chess.svg

from .analysis import GameAnalysis, analyze_game, fmt_eval
from .engine import load_review
from .extract import read_jsonl, select_critical
from . import asset_path, report
from .games import GameRecord, opening_family
from .report import (
    conversion_stats,
    ending_stats,
    opening_stats,
    phase_stats,
    tactic_stats,
    time_stats,
    top_fixes,
    _queen_line,
)

STATIC = asset_path("web", "static")
STATIC_FILES = ("index.html", "app.js", "app.css", "study.js", "progress.js")
SECTION_RE = re.compile(r"^(ANALYSIS|BEST_MOVE|CRITICAL_LINE|PROMISING_MOVES|EVALUATION):[ \t]*", re.M)
SECTIONS = ("analysis", "best_move", "critical_line", "promising_moves", "evaluation")


# ---------------------------------------------------------------- analysis (parallel: ~50 s serial for 2.5k games)


def _analyze_one(game: GameRecord, work: str) -> GameAnalysis | None:
    rev = load_review(Path(work), game.uuid)
    if rev is None:
        return None
    try:
        return analyze_game(game, rev)
    except ValueError:
        return None


def analyze_all(games: list[GameRecord], work: Path, workers: int | None = None) -> list[GameAnalysis]:
    workers = workers or os.cpu_count() or 1
    if workers <= 1 or len(games) < 50:
        res = [_analyze_one(g, str(work)) for g in games]
    else:
        with ProcessPoolExecutor(workers) as ex:
            res = list(ex.map(_analyze_one, games, [str(work)] * len(games), chunksize=16))
    return [ga for ga in res if ga is not None]


# ---------------------------------------------------------------- explanations


def split_sections(text: str) -> dict[str, str]:
    """'ANALYSIS: ... BEST_MOVE: ... EVALUATION: ...' -> {analysis, best_move, ...}; untagged text is analysis."""
    out: dict[str, str] = {}
    parts = SECTION_RE.split(text or "")
    if parts[0].strip():
        out["analysis"] = parts[0].strip()
    for key, body in zip(parts[1::2], parts[2::2]):
        out[key.lower()] = body.strip()
    return out


def mentions_move(text: str, uci: str, san: str | None) -> bool:
    """Does a paragraph discuss this move? Matches 'h6-d6', 'h6 takes black rook d6' or the SAN token."""
    if not text or not uci:
        return False
    fr, to = uci[:2], uci[2:4]
    if re.search(rf"\b{fr}(?:-| takes (?:\w+ ){{0,3}}){to}\b", text):
        return True
    if san:
        core = san.rstrip("+#")
        return re.search(rf"(?<![\w]){re.escape(core)}(?![\w])", text) is not None
    return False


def _paragraphs(text: str, played_uci: str, played_san: str) -> list[dict]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    return [{"text": p, "played": mentions_move(p, played_uci, played_san)} for p in paras]


def explanation(rec: dict, guided: dict | None, unguided: dict | None) -> dict | None:
    """Normalise a model record for the app. Guided wins; 'none' match means Stockfish-only (no prose)."""
    if guided and not guided.get("error"):
        match = guided.get("match") or "none"
        if match == "none" or (match == "near" and guided.get("explained_san") != rec.get("best_san")):
            return {"source": "guided", "match": "none", "samples_tried": guided.get("samples_tried")}
        secs = guided.get("sections_san") or guided.get("sections") or split_sections(guided.get("text", ""))
        out = {
            "source": "guided", "match": match,
            "label": "Why Stockfish's move works" + (" (model explained a close alternative)" if match == "near" else ""),
            "explained_san": guided.get("explained_san") or guided.get("target_san"),
            "agrees": True,
            "mentions_played": bool(guided.get("mentions_played")),
            "model_line": list(guided.get("critical_line_san") or []),
            "method": guided.get("method"),
        }
    elif unguided and not unguided.get("error") and unguided.get("text"):
        secs = split_sections(unguided["text"])
        quci = unguided.get("best_move_uci")
        line = _queen_line(rec["fen"], unguided.get("critical_line"))
        out = {
            "source": "unguided", "match": None,
            "label": "Model's own pick — may disagree with Stockfish",
            "explained_san": unguided.get("best_move_san") or quci,
            "explained_uci": quci,
            "agrees": bool(quci) and quci == rec.get("best_uci"),
            "picks_played": bool(quci) and quci == rec.get("played_uci"),
            "model_line": line.split() if line else [],
        }
    else:
        return None
    out["analysis"] = _paragraphs(secs.get("analysis", ""), rec["played_uci"], rec["played_san"])
    out["mentions_played"] = out.get("mentions_played") or any(p["played"] for p in out["analysis"])
    for k in SECTIONS[1:]:
        out[k] = (secs.get(k) or "").strip()
    return out


# ---------------------------------------------------------------- bundle pieces


def _line_fens(fen: str, sans: list[str]) -> tuple[list[str], list[str]]:
    board, fens, ucis = chess.Board(fen), [], []
    for san in sans:
        try:
            mv = board.parse_san(san)
        except (TypeError, ValueError):
            break
        if not mv:  # python-chess also accepts null-move notation.
            break
        ucis.append(mv.uci())
        board.push(mv)
        fens.append(board.fen())
    return ucis, fens


def clean_hints(h: dict | None) -> dict | None:
    """UI hint fields, or None when absent/empty."""
    if not h:
        return None
    out = {k: v for k, v in h.items() if k not in ("id", "pv_san", "best_uci", "depth")}
    return out if any(out.get(k) for k in ("nudge", "threat", "themes", "piece", "answer", "why_not", "outcome")) else None


def position_detail(rec: dict, guided: dict | None, unguided: dict | None, hints: dict | None = None) -> dict:
    board = chess.Board(rec["fen"])
    if hints and "best_uci" in hints and hints["best_uci"] != rec.get("best_uci"):
        hints = None
    hint_pv = hints.get("pv_san") if hints else None
    pv_uci, pv_fens = _line_fens(rec["fen"], hint_pv) if isinstance(hint_pv, list) else ([], [])
    pv_depth = None
    if hints and pv_uci and pv_uci[0] == rec.get("best_uci"):
        pv_san = hint_pv[:len(pv_uci)]
        depth = hints.get("depth")
        pv_depth = depth if type(depth) is int else None
    else:
        pv_san = rec.get("pv_san") or []
        pv_uci, pv_fens = _line_fens(rec["fen"], pv_san)
    after = board.copy(stack=False)
    after.push(chess.Move.from_uci(rec["played_uci"]))
    keep = ("id", "fen", "game_url", "date", "color", "move_number", "played_san", "played_uci", "best_san", "best_uci",
            "eval_before", "eval_after", "win_prob_before", "win_prob_after", "win_prob_loss",
            "classification", "phase", "tags", "opening", "clock_seconds", "rating", "opponent_rating", "priority")
    d = {k: rec.get(k) for k in keep}
    d.update({
        "uuid": rec["id"].rsplit(":", 1)[0], "ply": int(rec["id"].rsplit(":", 1)[1]),
        "legal": {m.uci(): board.san(m) for m in board.legal_moves},
        "pv_san": pv_san, "pv_uci": pv_uci, "pv_fens": pv_fens, "pv_depth": pv_depth, "played_fen": after.fen(),
        "explain": explanation(rec, guided, unguided), "hints": clean_hints(hints),
    })
    return d


def position_summary(d: dict) -> dict:
    ex = d["explain"]
    keep = ("id", "uuid", "ply", "fen", "date", "color", "move_number", "played_san", "best_san", "eval_before",
            "eval_after", "win_prob_before", "win_prob_after", "win_prob_loss", "classification", "phase", "tags",
            "opening", "priority")
    s = {k: d[k] for k in keep}
    s["family"] = opening_family(d["opening"] or "Unknown")
    h = d.get("hints")
    s["themes"] = list(h.get("themes") or []) if h else []
    s["idea"] = ((h.get("answer") or {}).get("idea") if h else None) or None
    s["explain"] = None if ex is None else ex["source"] + ("" if ex["source"] == "unguided" else f":{ex['match']}")
    return s


def game_file(g: GameRecord, ga: GameAnalysis | None, positions: dict[int, dict]) -> dict:
    out = {"uuid": g.uuid, "url": g.url, "date": g.date, "color": g.color, "rating": g.rating, "opp": g.opp_name,
           "opp_rating": g.opp_rating, "result": g.outcome, "how": g.how, "opening": g.opening,
           "time_control": g.time_control, "reviewed": ga is not None,
           "positions": {str(k): v for k, v in sorted(positions.items())}}
    player = chess.WHITE if g.color == "white" else chess.BLACK
    if ga is None:  # critical position without a local review: still show the moves
        board, fens, sans, ucis = chess.Board(g.initial_fen), [], [], []
        for mv in g.moves_and_clocks[0]:
            fens.append(board.fen())
            sans.append(board.san(mv))
            ucis.append(mv.uci())
            board.push(mv)
        fens.append(board.fen())
        out.update(fens=fens, san=sans, uci=ucis)
        return out
    ms = ga.moves
    out.update(
        fens=ga.fens, san=[m.san for m in ms], uci=[m.uci for m in ms],
        ev=[fmt_eval(m.cp_before, player) for m in ms] + [fmt_eval(ms[-1].cp_after, player) if ms else "+0.00"],
        wp=[round(x, 1) for x in ga.player_wp],
        cls=[m.cls for m in ms], drop=[round(m.drop, 1) for m in ms],
        best_san=[m.best_san for m in ms], best_uci=[m.best_uci for m in ms],
        pv=[m.pv_san[:6] if m.cls else None for m in ms],
        clock=[m.clock_before for m in ms],
    )
    for ply, detail in positions.items():
        if 0 <= ply < len(ms) and detail.get("pv_san"):
            out["pv"][ply] = detail["pv_san"][:6]
    return out


def _rating_series(games: list[GameRecord]) -> list[list]:
    by_day: dict[str, int] = {}
    for g in games:
        by_day[g.date] = g.rating
    return [[d, r] for d, r in by_day.items()]


def build_index(user: str, games: list[GameRecord], analyses: list[GameAnalysis], positions: list[dict],
                sources: dict, time_class: str | None = None) -> dict:
    if time_class is None and games:
        candidate = games[0].time_class
        if candidate in {"rapid", "blitz", "bullet", "classical", "daily"} and all(g.time_class == candidate for g in games):
            time_class = candidate
    by_uuid = {ga.game.uuid: ga for ga in analyses}
    openings = {c: opening_stats(games, by_uuid, c) for c in ("white", "black")}
    phases = [dict(zip(("phase", "moves", "inaccuracy", "mistake", "blunder", "avg_drop"), r)) for r in phase_stats(analyses)]
    cs = conversion_stats(analyses)
    thrown = sorted(cs.pop("thrown"), key=lambda ga: -ga.game.end_time)[:12]
    cs["thrown_games"] = [{"uuid": ga.game.uuid, "date": ga.game.date, "result": ga.game.outcome,
                           "opening": ga.game.opening, "opp_rating": ga.game.opp_rating} for ga in thrown]
    end = ending_stats(games)
    end = {k: dict(v.most_common()) if isinstance(v, Counter) else v for k, v in end.items()}
    pm = [m for ga in analyses for m in ga.player_moves]
    cls = Counter(m.cls for m in pm)
    tm = time_stats(analyses)
    last = games[-1] if games else None
    peak = max(games, key=lambda g: g.rating) if games else None
    return {
        "meta": {
            "user": user, "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "games": len(games), "reviewed": len(analyses), "positions": len(positions), "time_class": time_class,
            "rating": last.rating if last else None, "rating_date": last.date if last else None,
            "peak": peak.rating if peak else None, "peak_date": peak.date if peak else None, "target": report.goal(last.rating if last else None),
            "player_moves": len(pm), "per100": {k: round(100 * cls[k] / len(pm), 2) if pm else 0
                                                for k in ("inaccuracy", "mistake", "blunder")},
            "explanations": sources,
        },
        "rating": _rating_series(games),
        "top5": top_fixes(games, analyses, openings) if analyses else [],
        "phases": phases,
        "openings": {c: [{**r, "score": round(r["score"], 3), "deficit": round(r["deficit"], 2),
                          "err100": None if r["err100"] is None else round(r["err100"], 1)} for r in rows[:15]]
                     for c, rows in openings.items()},
        "time": {**tm, "spent_by_phase": {k: round(v, 1) for k, v in tm["spent_by_phase"].items()}},
        "conversion": cs,
        "tactics": tactic_stats(analyses),
        "endings": end,
        "positions": [position_summary(p) for p in positions],
    }


def pieces() -> dict[str, str]:
    """Piece artwork from python-chess (cburnett set), as standalone SVG strings keyed 'wK', 'bQ', ..."""
    out = {}
    for sym in "PNBRQKpnbrqk":
        p = chess.Piece.from_symbol(sym)
        out[("w" if p.color else "b") + sym.upper()] = chess.svg.piece(p)
    return out


def _write(path: Path, obj) -> int:
    data = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
    path.write_text(data)
    return len(data.encode())


class BundleDestinationError(ValueError):
    """The bundle cannot safely be published to this destination."""


def _archive_dirs(data: Path):
    for pattern in ("*/archives", "*/*/archives"):
        yield from (path for path in data.glob(pattern) if path.is_dir())


def _check_bundle_destination(out: Path, data_dir: Path | None) -> None:
    if out.exists() and not out.is_dir():
        raise BundleDestinationError(f"{out} is not a directory; choose a different --out")
    data = out / "data"
    archive = next(_archive_dirs(data), None)
    if archive is not None:
        raise BundleDestinationError(f"{out} contains game archives at {archive}; choose a different --out")
    if data_dir is not None:
        source = Path(data_dir).resolve()
        resolved_data = data.resolve()
        for path in (source, *(archive.resolve() for archive in _archive_dirs(source))):
            if out.is_relative_to(path) or resolved_data.is_relative_to(path) or path.is_relative_to(resolved_data):
                raise BundleDestinationError(f"{out} overlaps the game archives at {path}; choose a different --out")
    for directory in (data, data / "games"):
        if directory.is_symlink():
            raise BundleDestinationError(f"{directory} is a symlink; choose a different --out")


_BUNDLE_PUBLISH_LOCK = threading.Lock()


@contextlib.contextmanager
def _bundle_publish_lock(parent: Path):
    if fcntl is None:
        with _BUNDLE_PUBLISH_LOCK:
            yield
        return
    # Lock the parent so first-time builds also serialize, without adding a file to the bundle.
    fd = os.open(parent, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _publish_bundle(stage: Path, out: Path, data_dir: Path | None) -> None:
    with _bundle_publish_lock(out.parent):
        _check_bundle_destination(out, data_dir)
        if not out.exists():
            stage.rename(out)
            return

        files = sorted(path.relative_to(stage) for path in stage.rglob("*") if path.is_file())
        data = out / "data"
        games = data / "games"
        stale = sorted({path.relative_to(out) for path in games.glob("*.json")
                        if path.is_file() or path.is_symlink()}.difference(files))

        # Save only the files this build can change. Refresh can publish its own files independently.
        backups = {}
        for rel in files + stale:
            destination = out / rel
            if destination.is_symlink() or destination.is_file():
                backup = stage.parent / "previous" / rel
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(destination, backup, follow_symlinks=False)
                backups[rel] = backup
            elif destination.exists():
                raise BundleDestinationError(f"{destination} exists and is not a file; choose a different --out")

        with contextlib.ExitStack() as rollback:
            for directory in (data, games):
                if not directory.is_dir():
                    directory.mkdir()
                    rollback.callback(directory.rmdir)
            for rel in files:
                destination = out / rel
                (stage / rel).replace(destination)
                if rel in backups:
                    rollback.callback(backups[rel].replace, destination)
                else:
                    rollback.callback(destination.unlink)
            for rel in stale:
                destination = out / rel
                destination.unlink()
                rollback.callback(backups[rel].replace, destination)
            rollback.pop_all()


def build_bundle(user: str, games: list[GameRecord], work: Path, out: Path, guided_path: Path | None = None,
                 unguided_path: Path | None = None, max_positions: int = 300, workers: int | None = None,
                 log=print, hints_path: Path | None = None, time_class: str | None = None,
                 *, data_dir: Path | None = None) -> dict:
    t0 = time.perf_counter()
    work, out = Path(work), Path(out).resolve()
    _check_bundle_destination(out, data_dir)
    analyses = analyze_all(games, work, workers)
    log(f"web: analysed {len(analyses)}/{len(games)} games in {time.perf_counter() - t0:.1f}s")
    # only positions of the selected games, each checked against its game, so every one has a game file and ply
    crit = select_critical(work, user, games, analyses, max_positions,
                           warn=lambda msg: print(f"web: {msg}", file=sys.stderr))
    guided = {r["id"]: r for r in read_jsonl(guided_path) if "id" in r} if guided_path else {}
    unguided = {r["id"]: r for r in read_jsonl(unguided_path) if "id" in r} if unguided_path else {}
    hints = {r["id"]: r for r in read_jsonl(hints_path) if "id" in r} if hints_path else {}
    sources = {"hints": 0, "guided": len(guided), "unguided": len(unguided),
               "guided_file": str(guided_path) if guided else None, "unguided_file": str(unguided_path) if unguided else None}

    details = [position_detail(r, guided.get(r["id"]), unguided.get(r["id"]), hints.get(r["id"])) for r in crit]
    sources["hints"] = sum(1 for d in details if d["hints"])
    by_game: dict[str, dict[int, dict]] = {}
    for d in details:
        by_game.setdefault(d["uuid"], {})[d["ply"]] = d
    ga_by = {ga.game.uuid: ga for ga in analyses}
    g_by = {g.uuid: g for g in games}
    if set(by_game) - set(g_by):  # select_critical keeps only the selected games' positions
        raise ValueError(f"positions without a selected game: {sorted(set(by_game) - set(g_by))[:3]}")

    out.parent.mkdir(parents=True, exist_ok=True)
    stage_parent = out if out.is_mount() else out.parent
    with tempfile.TemporaryDirectory(prefix=".unblunder-build-", dir=stage_parent) as temp:
        stage = Path(temp) / "bundle"
        data = stage / "data"
        (data / "games").mkdir(parents=True)
        if STATIC.is_dir():
            for name in STATIC_FILES:
                shutil.copy2(STATIC / name, stage / name)

        sizes = {"index.json": _write(data / "index.json", build_index(user, games, analyses, details, sources, time_class)),
                 "pieces.json": _write(data / "pieces.json", pieces())}
        listing, game_bytes = [], 0
        for uuid in sorted(set(ga_by) | (set(by_game) & set(g_by)), key=lambda u: -g_by[u].end_time):
            g, ga = g_by[uuid], ga_by.get(uuid)
            filename = f"{uuid}.json"
            if Path(filename).name != filename:
                raise ValueError(f"invalid game ID: {uuid!r}")
            game_bytes += _write(data / "games" / filename, game_file(g, ga, by_game.get(uuid, {})))
            pm = ga.player_moves if ga else []
            listing.append({"uuid": uuid, "date": g.date, "color": g.color, "opp": g.opp_name, "opp_rating": g.opp_rating,
                            "rating": g.rating, "result": g.outcome, "how": g.how, "opening": g.opening,
                            "reviewed": ga is not None, "mistakes": sum(m.cls == "mistake" for m in pm),
                            "blunders": sum(m.cls == "blunder" for m in pm), "positions": len(by_game.get(uuid, {}))})
        sizes["games.json"] = _write(data / "games.json", listing)
        _publish_bundle(stage, out, data_dir)
    sizes[f"games/*.json ({len(listing)} files)"] = game_bytes
    stats = {"games": len(games), "reviewed": len(analyses), "positions": len(details), "game_files": len(listing),
             "hints": sources["hints"],
             "guided": sum(1 for d in details if d["explain"] and d["explain"]["source"] == "guided"),
             "unguided": sum(1 for d in details if d["explain"] and d["explain"]["source"] == "unguided"),
             "sizes": sizes, "seconds": time.perf_counter() - t0}
    return stats


# ---------------------------------------------------------------- study progress (sync between devices)
#
# The app records every SRS-changing action (grade, mark learnt, un-retire, legacy import) as an event
# {eid, id, kind, grade, attempts, hints, ok, ts, dev[, state]}. Card state is derived by replaying events, so the
# server only has to keep the union of every device's events: append-only, de-duplicated by eid, conflict-free.
# GET  /api/progress?since=N  -> {store, version, since, events: events[since:]}
# POST /api/progress {events: [...], since?: N} -> same shape, after adding the valid new events, plus
#      "added": count and "rejected": [{i, eid, error}] for events that failed the checks (200: the others are kept).
#      400 only for a bad request as a whole (not JSON, wrong Content-Type, too large, no events list, bad since).
# `version` is the number of stored events (the log only grows); `store` changes if the file is replaced, which
# tells clients to fetch everything again.

_REPO_ROOT = Path(__file__).resolve().parents[1]
PROGRESS_DEFAULT = (_REPO_ROOT / "work" / "study_progress.json") if (_REPO_ROOT / "pyproject.toml").exists() else Path("work/study_progress.json")
MAX_BODY = 1 << 20  # bytes per POST
MAX_EVENTS = 50_000  # events in the store
EVENT_KINDS = ("grade", "learnt", "unretire", "import")
_TOKEN_RE = re.compile(r"[A-Za-z0-9:._-]{1,128}")
_EVENT_KEYS = {"eid", "id", "kind", "grade", "attempts", "hints", "ok", "ts", "dev", "state"}
_STATE_KEYS = {"ease", "ivl", "reps", "lapses", "due"}
_TS_MIN = 1_577_836_800_000  # 2020-01-01 in ms: nothing older is a real review
_TS_AHEAD = 86_400_000  # an event may be at most one day ahead of the server's clock (a far-future ts pins a card)


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def check_event(ev, known_ids: set[str] | None = None, now_ms: int | None = None) -> str | None:
    """None if `ev` is a well-formed progress event, else why not (mirrors eventError in web/static/study.js)."""
    if not isinstance(ev, dict):
        return "event is not an object"
    extra = set(ev) - _EVENT_KEYS
    if extra:
        return f"unknown fields {str(sorted(extra))[:120]}"
    if not isinstance(ev.get("eid"), str) or not _TOKEN_RE.fullmatch(ev["eid"]):
        return "bad eid"
    pid = ev.get("id")
    if not isinstance(pid, str) or not 0 < len(pid) <= 128:
        return "bad id"
    if known_ids is not None and pid not in known_ids:
        return f"unknown position id {pid[:64]!r}"
    kind = ev.get("kind")
    if kind not in EVENT_KINDS:
        return "bad kind"
    grade = ev.get("grade")
    if kind == "grade":
        if not _is_int(grade) or not 1 <= grade <= 4:
            return "bad grade"
    elif grade is not None:
        return "grade only belongs to kind 'grade'"
    for k in ("attempts", "hints"):
        if not _is_int(ev.get(k)) or not 0 <= ev[k] <= 20:
            return f"bad {k}"
    if not isinstance(ev.get("ok"), bool):
        return "bad ok"
    if not _is_int(ev.get("ts")) or ev["ts"] < _TS_MIN:
        return "bad ts"
    if ev["ts"] > (int(time.time() * 1000) if now_ms is None else now_ms) + _TS_AHEAD:
        return "ts in the future"
    if not isinstance(ev.get("dev"), str) or not _TOKEN_RE.fullmatch(ev["dev"]):
        return "bad dev"
    if "state" in ev:
        st = ev["state"]
        if kind != "import" or not isinstance(st, dict) or set(st) - _STATE_KEYS:
            return "bad state"
        if not all(_is_num(v) for v in st.values()):
            return "bad state value"
    return None


class ProgressFileError(Exception):
    """The progress file exists but is not a readable store. It is never overwritten: the user's progress may be in it."""


class ProgressStoreFull(Exception):
    """Adding the events would exceed MAX_EVENTS."""


def _read_store(path: Path) -> tuple[str, list[dict], tuple] | None:
    """(store id, events, file signature) of a progress file, or None if there is none."""
    try:
        f = open(path, "rb")
    except FileNotFoundError:
        return None
    except OSError as e:
        raise ProgressFileError(e.strerror or str(e)) from e
    with f:
        st = os.fstat(f.fileno())
        raw = f.read()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        raise ProgressFileError(f"not valid JSON ({str(e)[:80]})") from e
    if not isinstance(data, dict):
        raise ProgressFileError("not a JSON object")
    store, events = data.get("store"), data.get("events")
    if not isinstance(store, str) or not store:
        raise ProgressFileError("no 'store' id")
    if not isinstance(events, list):
        raise ProgressFileError("no 'events' list")
    out, seen = [], set()
    for e in events:
        if isinstance(e, dict) and isinstance(e.get("eid"), str) and e["eid"] not in seen:
            seen.add(e["eid"])
            out.append(e)
    return store, out, (st.st_ino, st.st_size, st.st_mtime_ns)


class ProgressStore:
    """The union of all devices' progress events, persisted atomically to one JSON file.

    Several server processes may share the file. Every write holds an exclusive flock on a sidecar lock file, first
    folds in what is on disk, then replaces the file atomically; reads notice another process's write (the file's
    inode/size/mtime changed) and fold it in. While the file only grows by such appends, every process sees one order,
    so a client's `version` index means the same thing whichever process it talks to.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock_path = self.path.with_name(f".{self.path.name}.lock")
        self.lock = threading.Lock()
        self._sig: tuple | None = None  # signature of the file as we last read or wrote it
        self._dirty = False  # memory holds events the file lacks (after merging a diverged file)
        try:
            disk = _read_store(self.path)
        except ProgressFileError as e:
            raise SystemExit(f"web: cannot read progress store {self.path}: {e}; move it aside to start fresh") from None
        if disk is None:
            self.store_id, self.events = secrets.token_hex(8), []
        else:
            self.store_id, self.events, self._sig = disk
        self.eids = {e["eid"] for e in self.events}

    @contextlib.contextmanager
    def _flock(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a") as f:
            if fcntl is not None:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)

    def _disk_changed(self) -> bool:
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return False  # never written, or moved aside: keep serving memory; the next write creates it again
        return (st.st_ino, st.st_size, st.st_mtime_ns) != self._sig

    def _refresh(self) -> None:
        """Fold in what another process wrote since we last read or wrote the file (hold the flock)."""
        if not self._disk_changed():
            return
        disk = _read_store(self.path)
        if disk is None:
            return
        store, events, sig = disk
        mine = [e["eid"] for e in self.events]
        if [e["eid"] for e in events[:len(mine)]] == mine:
            # the file extends what we serve (the normal case): adopt it, store id included
            self.store_id, self.events, self._sig = store, events, sig
        else:
            # the file does not start with our log (replaced, or written by a server without this lock): keep the union
            # under a new store id, so clients fetch everything again instead of trusting an index into another order
            on_disk = {e["eid"] for e in events}
            self.events = events + [e for e in self.events if e["eid"] not in on_disk]
            self.store_id = secrets.token_hex(8)
            self._dirty = True
        self.eids = {e["eid"] for e in self.events}

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        data = json.dumps({"format": 1, "store": self.store_id, "events": self.events}, separators=(",", ":"))
        try:
            with open(tmp, "w") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        finally:
            if tmp.exists():
                tmp.unlink()
        st = os.stat(self.path)
        self._sig, self._dirty = (st.st_ino, st.st_size, st.st_mtime_ns), False

    def _view(self, since: int) -> dict:
        n = len(self.events)
        since = since if 0 <= since <= n else 0
        return {"store": self.store_id, "version": n, "since": since, "events": self.events[since:]}

    def snapshot(self, since: int = 0) -> dict:
        with self.lock:
            if self._disk_changed() or self._dirty:
                try:
                    with self._flock():
                        self._refresh()
                        if self._dirty:
                            self._write()
                except (ProgressFileError, OSError) as e:
                    sys.stderr.write(f"web: progress store {self.path}: {e}; serving the copy in memory\n")
            return self._view(since)

    def add(self, events: list[dict], since: int = 0) -> dict:
        """Union `events` (already validated) into the store; returns the snapshot since `since` plus 'added'."""
        with self.lock, self._flock():
            self._refresh()
            new, seen = [], set()
            for ev in events:
                if ev["eid"] not in self.eids and ev["eid"] not in seen:
                    seen.add(ev["eid"])
                    new.append(ev)
            if len(self.events) + len(new) > MAX_EVENTS:
                raise ProgressStoreFull(f"progress store is full ({MAX_EVENTS} events)")
            if new or self._dirty:
                before = self.events
                self.events = before + new
                try:
                    self._write()
                except OSError:
                    self.events = before
                    raise
                self.eids.update(seen)
            return {**self._view(since), "added": len(new)}


class _KnownIds:
    """Position ids of the bundle being served, re-read when data/index.json changes (a rebuild while serving)."""

    def __init__(self, directory: Path):
        self.path = Path(directory) / "data" / "index.json"
        self.lock = threading.Lock()
        self.mtime: float | None = None
        self.ids: set[str] | None = None

    def get(self) -> set[str] | None:
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return None  # no bundle index: fall back to the length check only
        with self.lock:
            if mtime != self.mtime:
                try:
                    self.ids = {p["id"] for p in json.loads(self.path.read_text()).get("positions", [])}
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    self.ids = None
                self.mtime = mtime
            return self.ids


# ---------------------------------------------------------------- serve


class _Handler(http.server.SimpleHTTPRequestHandler):
    API = "/api/progress"

    def __init__(self, *args, progress: ProgressStore | None = None, known: _KnownIds | None = None, **kw):
        self.progress, self.known = progress, known  # set before super().__init__, which handles the request
        super().__init__(*args, **kw)

    def log_message(self, fmt, *args):  # only log errors
        if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
            sys.stderr.write("web: " + fmt % args + "\n")

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _json(self, code: int, obj) -> None:
        body = json.dumps(obj, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _api_path(self) -> str | None:
        path = urlsplit(self.path).path
        return path if path == self.API or path.startswith("/api/") else None

    def do_GET(self):
        path = self._api_path()
        if path is None:
            return super().do_GET()
        if path != self.API or self.progress is None:
            return self._json(404, {"error": "not found"})
        try:
            since = int(parse_qs(urlsplit(self.path).query).get("since", ["0"])[0])
        except ValueError:
            since = 0
        self._json(200, self.progress.snapshot(since))

    def do_HEAD(self):
        if self._api_path() is None:
            return super().do_HEAD()
        self.send_error(405)

    def do_POST(self):
        path = self._api_path()
        if path != self.API or self.progress is None:
            if path is None:
                return self.send_error(501, "Unsupported method ('POST')")  # as plain SimpleHTTPRequestHandler
            return self._json(404, {"error": "not found"})
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            return self._json(403, {"error": "cross-site request"})
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return self._json(400, {"error": "Content-Type must be application/json"})
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._json(400, {"error": "Content-Length required"})
        if length < 0 or length > MAX_BODY:
            self.close_connection = True  # do not read the body
            return self._json(400, {"error": f"body larger than {MAX_BODY} bytes"})
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):  # RecursionError: absurdly deep nesting
            return self._json(400, {"error": "body is not valid JSON"})
        if not isinstance(body, dict) or not isinstance(body.get("events"), list):
            return self._json(400, {"error": "expected {\"events\": [...]}"})
        events, since = body["events"], body.get("since", 0)
        if len(events) > MAX_EVENTS:
            return self._json(400, {"error": f"more than {MAX_EVENTS} events"})
        if not _is_int(since) or since < 0:
            return self._json(400, {"error": "bad since"})
        known = self.known.get() if self.known else None
        now_ms = int(time.time() * 1000)
        good, rejected = [], []  # each event is judged on its own: one bad event must not block the rest
        for i, ev in enumerate(events):
            why = check_event(ev, known, now_ms)
            if why is None:
                good.append(ev)
            else:
                eid = ev.get("eid") if isinstance(ev, dict) else None
                rejected.append({"i": i, "eid": eid[:128] if isinstance(eid, str) else None, "error": why})
        try:
            out = self.progress.add(good, since) if good else {**self.progress.snapshot(since), "added": 0}
        except ProgressStoreFull as e:
            return self._json(507, {"error": str(e)})
        except ProgressFileError as e:
            return self._json(500, {"error": f"could not save progress: the store file is unreadable ({e})"})
        except OSError as e:
            return self._json(500, {"error": f"could not save progress: {e.strerror or e}"})
        self._json(200, {**out, "rejected": rejected})


def make_server(directory: Path, host: str = "127.0.0.1", port: int = 8765, tries: int = 10,
                progress: Path | None = PROGRESS_DEFAULT, strict_port: bool = False) -> http.server.ThreadingHTTPServer:
    """Bind the static + progress server. Busy port: try the next ones, or with strict_port exit with an error."""
    store = ProgressStore(progress) if progress is not None else None
    handler = functools.partial(_Handler, directory=str(directory), progress=store, known=_KnownIds(directory))
    for p in range(port, port + (1 if strict_port or port == 0 else tries)):
        try:
            httpd = http.server.ThreadingHTTPServer((host, p), handler)
            break
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
            if strict_port:
                raise SystemExit(f"web: port {p} is in use (--strict-port)") from None
            print(f"web: port {p} is in use, trying {p + 1}", file=sys.stderr)
    else:
        raise SystemExit(f"web: ports {port}-{port + tries - 1} are all in use; pass --port")
    httpd.progress = store
    return httpd


def serve(directory: Path, host: str = "127.0.0.1", port: int = 8765, tries: int = 10,
          progress: Path | None = PROGRESS_DEFAULT, strict_port: bool = False) -> None:
    """Serve the bundle plus /api/progress; if the port is taken, say so and try the next few ports."""
    httpd = make_server(directory, host, port, tries, progress, strict_port)
    with httpd:
        h, p = httpd.server_address[:2]
        print(f"web: serving {directory} at http://{host}:{p}/  (Ctrl-C to stop)", flush=True)
        if progress is not None:
            print(f"web: study progress synced via {progress} ({len(httpd.progress.events)} events)", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nweb: stopped")
