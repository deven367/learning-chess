"""End-to-end on the fixture archives: review (shallow Stockfish) -> extract -> report, with and without queen outputs."""

import csv
import io
import json
import shutil
from pathlib import Path

import chess
import chess.pgn
import pytest

from chess_learning.cli import main
from chess_learning.engine import find_stockfish
from chess_learning.games import load_games
from chess_learning import patterns as P
from chess_learning.patterns import CONTEXT, MOTIFS

FIXTURES = Path(__file__).parent / "fixtures" / "data"
REPO = Path(__file__).resolve().parents[1]


def _stockfish():
    try:
        return find_stockfish(str(REPO / "bin" / "stockfish"))
    except SystemExit:
        return None


def test_load_games_filters():
    rapid = load_games(FIXTURES / "martin9987" / "archives", "martin9987")
    assert len(rapid) == 18 and all(g.time_class == "rapid" for g in rapid)
    assert [g.end_time for g in rapid] == sorted(g.end_time for g in rapid)
    assert len(load_games(FIXTURES / "martin9987" / "archives", "martin9987", last=5)) == 5
    everything = load_games(FIXTURES / "martin9987" / "archives", "martin9987", time_class="all")
    assert len(everything) == 20
    moves, clocks = rapid[0].moves_and_clocks
    assert len(moves) == len(clocks) and all(0 <= c <= 600 for c in clocks)


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    sf = _stockfish()
    if not sf:
        pytest.skip("no Stockfish binary (run scripts/get_stockfish.sh)")
    tmp = tmp_path_factory.mktemp("run")
    args = ["--data", str(FIXTURES), "--work", str(tmp / "work"), "--out", str(tmp / "out")]
    main(["all", *args, "--depth", "6", "--workers", "4", "--engine", sf])
    return tmp, args


def test_review_cache_and_incremental(run, capsys):
    tmp, args = run
    caches = list((tmp / "work" / "review").glob("*.json"))
    assert len(caches) == 18
    main(["review", *args, "--depth", "6", "--engine", _stockfish()])
    assert "already cached" in capsys.readouterr().out


def test_critical_positions_file(run):
    tmp, _ = run
    lines = (tmp / "work" / "critical_positions.jsonl").read_text().splitlines()
    assert lines
    recs = [json.loads(line) for line in lines]
    assert len({r["id"] for r in recs}) == len(recs)
    for r in recs:
        uuid, ply = r["id"].rsplit(":", 1)
        assert len(r["history"]) == int(ply)
        board = chess.Board(r["fen"])
        assert board.turn == (chess.WHITE if r["color"] == "white" else chess.BLACK)
        assert chess.Move.from_uci(r["played_uci"]) in board.legal_moves
        assert r["classification"] in ("mistake", "blunder")
        assert r["win_prob_loss"] >= 20


def test_puzzle_exports(run):
    tmp, _ = run
    pgn = io.StringIO((tmp / "out" / "puzzles.pgn").read_text())
    n = 0
    while (game := chess.pgn.read_game(pgn)) is not None:
        assert game.headers["SetUp"] == "1" and game.headers["FEN"]
        assert not game.errors
        n += 1
    rows = list(csv.DictReader(open(tmp / "out" / "puzzles.csv")))
    assert n == len(rows) > 0
    assert set(rows[0]) == {"fen", "side", "solution_san", "game_url", "tags"}


def test_report_without_queen(run):
    tmp, _ = run
    md = (tmp / "out" / "report.md").read_text()
    for section in ("## Top 5 things to fix", "## Rating trend", "## Openings", "## Errors by phase", "## How games end",
                    "## Time management", "## Conversion and comebacks", "## Study these positions",
                    "## Recurring patterns"):
        assert section in md
    assert "Model (" not in md
    html = (tmp / "out" / "report.html").read_text()
    assert "<svg" in html and "<table>" in html


def test_report_with_queen(run, tmp_path):
    tmp, args = run
    recs = [json.loads(line) for line in (tmp / "work" / "critical_positions.jsonl").read_text().splitlines()]
    other = next(m for m in chess.Board(recs[0]["fen"]).legal_moves if m.uci() != recs[0]["best_uci"])
    queen = [
        {"id": recs[0]["id"], "best_move_uci": other.uci(), "best_move_san": chess.Board(recs[0]["fen"]).san(other),
         "text": "The knight is undefended.", "move_source": "best_move",
         # real queen_pawn-8 shape: a dict whose legal_steps carry UCI moves
         "critical_line": {"line": "<tok>", "parsed_move_count": 1, "illegal_at": None, "terminal": None,
                           "legal_steps": [{"ply": 1, "fen": recs[0]["fen"], "uci": other.uci(), "token_text": "<tok>"}]}},
        {"id": "unknown:1", "best_move_uci": "e2e4", "best_move_san": "e4", "text": "ignored", "critical_line": "", "move_source": "queen"},
    ]
    if len(recs) > 1:
        queen.append({"id": recs[1]["id"], "best_move_uci": recs[1]["best_uci"], "best_move_san": recs[1]["best_san"],
                      "text": "Take the pawn.", "critical_line": [], "move_source": "queen"})
    qpath = tmp_path / "queen_outputs.jsonl"
    if len(recs) > 2:  # an error record must not render as a disagreement
        queen.append({"id": recs[2]["id"], "fen": recs[2]["fen"], "error": "invalid FEN"})
    # torn last line (job still writing) must be skipped, not crash
    qpath.write_text("".join(json.dumps(q) + "\n" for q in queen) + '{"id": "torn", "te')
    out = tmp_path / "out"
    main(["report", *args[:4], "--out", str(out), "--queen", str(qpath)])
    md = (out / "report.md").read_text()
    assert "The knight is undefended." in md and "⚠" in md
    san = chess.Board(recs[0]["fen"]).san(other)
    assert f"- Model line: {san}" in md and "legal_steps" not in md and "'line'" not in md
    assert md.count("Model (") == len(recs[:2])
    if len(recs) > 1:
        assert "agrees with Stockfish" in md
    # a missing queen file degrades gracefully
    main(["report", *args[:4], "--out", str(out), "--queen", str(tmp_path / "nope.jsonl")])
    assert "Model (" not in (out / "report.md").read_text()


def test_patterns_outputs_and_cache(run):
    tmp, args = run
    pj = json.loads((tmp / "work" / "patterns.json").read_text())
    assert {"schema_version", "generated", "user", "time_class", "params", "engine", "as_of", "window_days", "months",
            "totals", "summary", "patterns", "context", "seconds"} <= set(pj)
    assert pj["schema_version"] == 1 and pj["time_class"] == "rapid" and pj["params"]["min_class"] == "mistake"
    t = pj["totals"]
    occs = [json.loads(line) for line in (tmp / "work" / "pattern_occurrences.jsonl").read_text().splitlines()]
    assert t["games"] == 18 and t["errors"] == len(occs) > 0
    assert t["tactical"] + t["unclassified"] == t["errors"]
    assert len({o["id"] for o in occs}) == len(occs)
    for o in occs:
        board = chess.Board(o["fen"])
        assert board.turn == (chess.WHITE if o["color"] == "white" else chess.BLACK)
        assert chess.Move.from_uci(o["played_uci"]) in board.legal_moves
        assert set(o["missed"]) | set(o["allowed"]) <= set(MOTIFS) and set(o["context"]) <= set(CONTEXT)
        assert o["classification"] in ("mistake", "blunder") and "_facts" not in o
        assert ("unclassified" in o["context"]) == (not o["missed"] and not o["allowed"])
    ranks = [p["rank"] for p in pj["patterns"]]
    assert ranks == list(range(1, len(ranks) + 1))
    assert [p["rank_score"] for p in pj["patterns"]] == sorted((p["rank_score"] for p in pj["patterns"]), reverse=True)
    for p in pj["patterns"]:
        assert len(p["monthly"]) == len(pj["months"]) and len(p["examples"]) <= 5
        assert p["occurrences"] <= p["missed"]["occurrences"] + p["allowed"]["occurrences"]
    assert len(pj["summary"]["top_repeated"]) <= 3
    md = (tmp / "out" / "patterns.md").read_text()
    assert md.startswith("# Your top patterns to practice on chess.com this month")
    assert "| " not in md  # phone-readable: no tables
    assert "lichess.org/training/" in md  # every practice line carries the free lichess theme
    removed = set(P.CHESSCOM_REMOVED)
    assert all(not removed & set(p["practice"]["chesscom_themes"]) and p["practice"]["lichess_theme"] in P.LICHESS_THEMES
               for p in pj["patterns"])
    assert all(not removed & set(s["chesscom_themes"]) for s in pj["summary"]["top_repeated"])
    # a re-run reuses the cached null-move searches and gives the same patterns
    main(["patterns", *args, "--engine", _stockfish()])
    pj2 = json.loads((tmp / "work" / "patterns.json").read_text())
    assert pj2["engine"]["searched"] == 0
    assert pj2["engine"]["cached"] == pj["engine"]["cached"] + pj["engine"]["searched"]
    assert pj2["patterns"] == pj["patterns"] and pj2["totals"] == pj["totals"]
    # without the engine the static rules still produce a valid file
    main(["patterns", *args[:4], "--out", str(tmp / "out_noengine"), "--no-engine", "--min-class", "blunder"])
    pj3 = json.loads((tmp / "work" / "patterns.json").read_text())
    assert pj3["params"]["engine"] is False and pj3["params"]["min_class"] == "blunder"
    assert pj3["totals"]["errors"] <= t["errors"]
