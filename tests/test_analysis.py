import chess
import pytest

from chess_learning.analysis import analyze_game, classify, fmt_eval, material_change, phase, winp
from chess_learning.engine import MATE
from chess_learning.extract import critical_positions
from chess_learning.games import GameRecord, opening_family, opening_from_url, parse_time_control

# 1.e4 d5?! 2.Qg4?? hangs the queen to Bc8xg4 -- started with 58 s left of a 600 s clock.
PGN = """[Event "Live Chess"]
[TimeControl "600"]

1. e4 {[%clk 0:00:58]} 1... d5 {[%clk 0:09:50]} 2. Qg4 {[%clk 0:00:52]} 2... Bxg4 {[%clk 0:09:45]} 0-1
"""
EVALS = [20, 30, 300, -900, -950]  # white POV; black's 1...d5 is itself a mistake (+0.30 -> +3.00)
PVS = [["e2e4"], ["e7e5"], ["e4d5", "d8d5"], ["c8g4", "g1f3"], []]


def make_game(color="white", pgn=PGN) -> GameRecord:
    return GameRecord(uuid="g1", url="https://www.chess.com/game/live/1", end_time=1_790_000_000, time_class="rapid",
                      rated=True, time_control="600", color=color, rating=1280, opp_rating=1300, opp_name="opp",
                      result_code="resigned", opp_result_code="win", eco_url="https://www.chess.com/openings/Scandinavian-Defense-2.Qg4",
                      initial_fen=chess.STARTING_FEN, pgn=pgn)


def test_winp_formula():
    assert winp(0) == pytest.approx(50)
    assert winp(300) == pytest.approx(75.11, abs=0.01)
    assert winp(-300) == pytest.approx(100 - winp(300))
    assert winp(MATE - 3) == 100 and winp(-(MATE - 3)) == 0
    assert winp(100) < winp(200) < winp(2000) < 100


def test_classify_thresholds():
    assert classify(9.9) is None
    assert classify(10) == "inaccuracy"
    assert classify(20) == "mistake"
    assert classify(29.9) == "mistake"
    assert classify(30) == "blunder"


def test_fmt_eval_mate_and_pov():
    assert fmt_eval(125) == "+1.25"
    assert fmt_eval(125, chess.BLACK) == "-1.25"
    assert fmt_eval(MATE - 3) == "#3"
    assert fmt_eval(MATE - 3, chess.BLACK) == "#-3"


def test_phase_detection():
    assert phase(chess.Board()) == "opening"
    b = chess.Board()
    b.fullmove_number = 20
    assert phase(b) == "middlegame"
    assert phase(chess.Board("8/5k2/8/8/8/8/3R4/4K3 w - - 0 40")) == "endgame"
    # 5 queens/rooks/minors left -> endgame even at move 10
    assert phase(chess.Board("r1b1k3/8/8/8/8/8/8/R1B1K1N1 w - - 0 10")) == "endgame"


def test_material_change_hung_queen():
    b = chess.Board("rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2")
    line = [chess.Move.from_uci("c8g4"), chess.Move.from_uci("g1f3")]
    assert material_change(b, chess.Move.from_uci("d1g4"), line, 2) == -9
    # a capture that gets recaptured is not a loss
    assert material_change(b, chess.Move.from_uci("e4d5"), [chess.Move.from_uci("d8d5")], 2) == 0


def test_pgn_clock_parsing():
    moves, clocks = make_game().moves_and_clocks
    assert [m.uci() for m in moves] == ["e2e4", "d7d5", "d1g4", "c8g4"]
    assert clocks == [58, 590, 52, 585]
    assert parse_time_control("600") == (600, 0)
    assert parse_time_control("180+2") == (180, 2)
    assert parse_time_control("1/86400") == (None, 0)


def test_move_classification_and_tags():
    ga = analyze_game(make_game(), {"evals": EVALS, "pvs": PVS})
    e4, d5, qg4, bxg4 = ga.moves
    assert e4.cls is None and e4.drop == 0  # played the engine's best move
    assert d5.cls == "mistake" and not d5.is_player
    assert qg4.cls == "blunder" and qg4.is_player
    assert {"hung_piece", "missed_tactic", "time_trouble", "opening"} <= set(qg4.tags)
    assert qg4.clock_before == 58 and qg4.time_spent == 6
    assert qg4.best_san == "exd5" and qg4.pv_san == ["exd5", "Qxd5"]
    assert bxg4.cls is None


def test_critical_positions_contract():
    ga = analyze_game(make_game(), {"evals": EVALS, "pvs": PVS})
    recs = critical_positions([ga], now=1_790_000_000)
    assert [r["id"] for r in recs] == ["g1:2"]
    r = recs[0]
    assert isinstance(r["id"], str) and isinstance(r["fen"], str) and isinstance(r["history"], list)
    assert chess.Board(r["fen"]).turn == chess.WHITE  # player (white) to move, before the bad move
    assert r["history"][0] == chess.STARTING_FEN and len(r["history"]) == 2
    b = chess.Board()
    for i, u in enumerate(["e2e4", "d7d5"]):
        assert b.fen() == r["history"][i]
        b.push_uci(u)
    assert b.fen() == r["fen"]
    assert r["played_san"] == "Qg4" and r["best_san"] == "exd5" and r["win_prob_loss"] > 30
    assert r["eval_before"] == "+3.00" and r["eval_after"] == "-9.00"


def test_opening_names():
    url = "https://www.chess.com/openings/Italian-Game-Two-Knights-Defense-Modern-Bishops-Opening-4.d3"
    assert opening_from_url(url) == "Italian Game Two Knights Defense Modern Bishops Opening"
    assert opening_family(opening_from_url(url)) == "Italian Game"
    assert opening_family("Sicilian Defense Alapin Variation") == "Sicilian Defense"
    assert opening_from_url("https://www.chess.com/openings/Kings-Pawn-Opening-1...e5") == "Kings Pawn Opening"
    assert opening_from_url(None) == "Unknown"
