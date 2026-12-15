"""Hint generation: motif detectors, threat/refutation wording, LLM clause extraction and the field contract."""

import re
from pathlib import Path

import chess
import chess.engine
import pytest

from unblunder import hints as H
from unblunder.engine import find_stockfish

REPO = Path(__file__).resolve().parents[1]
PROSE_MOVE = re.compile(r"\b(?:white|black)\s+(?:king|queen|rook|bishop|knight|pawn)\b|\b[a-h][1-8]-[a-h][1-8]\b", re.I)
LIMITS = {"threat": 12, "idea": 12, "why_not": 14, "outcome": 10, "nudge": 12, "piece": 8}


def _stockfish():
    try:
        return find_stockfish(str(REPO / "bin" / "stockfish"))
    except SystemExit:
        return None


@pytest.fixture(scope="module")
def engine():
    path = _stockfish()
    if path is None:
        pytest.skip("stockfish not installed")
    eng = chess.engine.SimpleEngine.popen_uci(path)
    eng.configure({"Threads": 1})
    yield eng
    eng.quit()


def check_limits(h: dict) -> None:
    fields = {
        "threat": h["threat"]["text"], "idea": h["answer"]["idea"], "why_not": h["why_not"],
        "outcome": h["outcome"], "nudge": h["nudge"], "piece": h["piece"],
    }
    for k, v in fields.items():
        assert H.words(v) <= LIMITS[k], (k, v)
    assert set(h) == {"id", "threat", "themes", "piece", "answer", "why_not", "outcome", "nudge", "source",
                      "best_uci", "pv_san", "depth"}
    assert set(h["threat"]) == {"san", "text"} and set(h["answer"]) == {"san", "idea"}
    assert 1 <= len(h["themes"]) <= 3
    assert h["source"]["idea"] in ("llm", "rules")
    for v in fields.values():  # no prose-style move notation leaks into hints
        assert v is None or (not PROSE_MOVE.search(v) and "..." not in v)


def rec(fen, best, played, rid="t:1", phase="middlegame"):
    b = chess.Board(fen)
    return {"id": rid, "fen": fen, "best_uci": best, "best_san": b.san(chess.Move.from_uci(best)),
            "played_uci": played, "played_san": b.san(chess.Move.from_uci(played)), "phase": phase}


# ---------------------------------------------------------------- motif detectors


def test_fork_detection():
    after = chess.Board("r3k3/2N5/8/8/8/8/8/4K3 b - - 0 1")  # Nc7+ hits Ke8 and Ra8
    assert set(H.fork_targets(after, chess.C7)) == {chess.E8, chess.A8}
    assert H.is_fork(after, chess.C7)
    board = chess.Board("r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1")
    pv = H.to_moves(board, ["b5c7", "e8d7", "c7a8"])
    themes = H.detect_themes(board, pv, 900, {"san": None, "text": None}, "endgame")
    assert themes[0] == "Fork"
    # a knight that only attacks a defended pawn is not a fork
    quiet = chess.Board("4k3/8/3p4/8/2N5/8/8/4K3 b - - 0 1")
    assert not H.is_fork(quiet, chess.C4)


def test_pin_and_skewer():
    pin = chess.Board("4k3/8/2n5/1B6/8/8/8/4K3 b - - 0 1")  # Bb5 pins Nc6 to Ke8
    assert H.line_tactic(pin, chess.B5) == "Pin"
    skewer = chess.Board("4q3/8/8/4k3/8/8/8/K3R3 b - - 0 1")  # Re1+ through Ke5 to Qe8
    assert H.line_tactic(skewer, chess.E1) == "Skewer"
    nothing = chess.Board("4k3/8/2N5/1B6/8/8/8/4K3 b - - 0 1")  # own piece in the way
    assert H.line_tactic(nothing, chess.B5) is None


def test_back_rank_mate_detector():
    assert H.back_rank_mate(chess.Board("6k1/5ppp/8/8/8/8/8/3R2K1 b - - 0 1").copy()) is False  # not mate yet
    mated = chess.Board("3R2k1/5ppp/8/8/8/8/8/6K1 b - - 0 1")
    assert mated.is_checkmate() and H.back_rank_mate(mated)


# ---------------------------------------------------------------- threat / refutation (real engine)


def test_back_rank_mate_threat(engine):
    fen = "3r2k1/5ppp/8/8/8/R7/5PPP/6K1 w - - 0 1"  # ...Rd1# is threatened
    board = chess.Board(fen)
    null = H.analyse(engine, H.null_board(board), 12)
    t = H.describe_threat(board, null, 0)
    assert t["san"] == "Rd1#" and t["mate"] == 1 and t["back_rank"]
    assert t["text"] == "…Rd1# is back-rank mate"
    r = rec(fen, "h2h3", "a3a7")
    facts = H.position_facts(engine, r, 12, None)
    h = H.build_hint(r, facts)
    check_limits(h)
    assert h["threat"]["text"] == "…Rd1# is back-rank mate"
    assert "Defend" in h["themes"] and "Back rank" in h["themes"]
    assert h["nudge"] == "What is Black threatening against your king?"
    assert h["why_not"] == "Ra7? allows …Rd1# mate"


def test_build_hint_includes_legal_depth_18_pv(engine):
    fen = "3r2k1/5ppp/8/8/8/R7/5PPP/6K1 w - - 0 1"
    r = rec(fen, "h2h3", "a3a7")
    facts = H.position_facts(engine, r, 18, None)

    hint = H.build_hint(r, facts)

    board = chess.Board(fen)
    moves = [board.push_san(san).uci() for san in hint["pv_san"]]
    assert hint["depth"] == 18
    assert moves == facts["best"]["pv"]
    assert moves[0] == hint["best_uci"] == r["best_uci"]


def test_null_move_threat_wins_a_piece(engine):
    fen = "4k3/pp6/8/1p6/2B5/8/PP6/4K3 w - - 0 1"  # ...bxc4 is threatened
    board = chess.Board(fen)
    null = H.analyse(engine, H.null_board(board), 12)
    t = H.describe_threat(board, null, 300)
    assert t["san"] == "bxc4"
    assert t["text"] == "…bxc4 wins your bishop"
    assert t["square"] == "c4"


def test_no_threat_in_quiet_position(engine):
    fen = "4k3/8/8/8/8/8/3QP3/4K3 w - - 0 1"  # a queen up, nothing to fear
    board = chess.Board(fen)
    real = H.score_cp(H.analyse(engine, board, 10))
    null = H.analyse(engine, H.null_board(board), 10)
    assert H.describe_threat(board, null, real) == {"san": None, "text": None}


def test_in_check_skips_null_move():
    board = chess.Board("4k3/8/8/8/8/8/4r3/4K3 w - - 0 1")
    assert H.null_board(board) is None
    assert H.describe_threat(board, None, 0)["text"] == "You are in check"


def test_why_not_on_hung_piece():
    fen = "4k3/8/8/4p3/8/8/8/3QK3 w - - 0 1"
    r = rec(fen, "d1d7", "d1d4")  # Qd4?? exd4
    facts = {
        "null": {"cp": -100, "mate": None, "pv": ["e8d8"]},
        "after": {"cp": 800, "mate": None, "pv": ["e5d4", "e1d2", "e8d7"]},
        "best": {"cp": None, "mate": 3, "pv": ["d1d7", "e8f8", "e1f2"]},
    }
    h = H.build_hint(r, facts)
    check_limits(h)
    assert h["depth"] is None  # Older cached results may omit depth.
    assert h["why_not"] == "Qd4? …exd4! wins your queen"
    assert h["outcome"] == "mate in 3" and h["themes"][0] == "Mate in 3"
    assert h["answer"] == {"san": "Qd7+", "idea": "forces mate in 3 after …Kf8 Kf2"}


def test_material_accounting_and_phrases():
    fen = "4k3/8/8/4p3/3q4/8/8/R2NK3 w - - 0 1"
    board = chess.Board(fen)
    line = H.to_moves(board, ["a1a2", "d4d1"])
    assert len(line) == 2
    net, _ = H.line_material(board, line, chess.WHITE)
    assert net == {chess.KNIGHT: -1} and H.material_phrase({chess.KNIGHT: 1}) == "a knight"
    assert H.material_phrase({chess.ROOK: 1, chess.BISHOP: -1}) == "the exchange"
    assert H.material_phrase({chess.QUEEN: -1, chess.ROOK: 1}) is None
    assert H.material_phrase({chess.QUEEN: 1, chess.ROOK: -1}, yours=True) == "your queen for a rook"


# ---------------------------------------------------------------- LLM clause


ENDGAME_FEN = "3rk3/8/7R/p1PK2p1/3B2P1/7P/5P2/3r4 w - - 3 47"  # best Ke6 (d5e6)


def test_llm_idea_unguided_style():
    text = ("ANALYSIS:\nThe player is fine.\n\nThe best move is 1...white king d5-e6, activating the king toward the "
            "center and the black pawn on g5. The opponent's most resilient reply is 1.black rook d1-e1.\n"
            "EVALUATION: the player is winning by approximately 7.02 pawns")
    r = {"id": "x", "fen": ENDGAME_FEN, "best_uci": "d5e6", "best_san": "Ke6"}
    idea, match = H.llm_idea_for(r, None, {"best_move_uci": "d5e6", "text": text})
    assert (idea, match) == ("Activating the king toward the center", "unguided")


def test_llm_idea_guided_sections_san():
    secs = {"analysis": "White is pressing. The best move is 47.Ke6, supporting the c-pawn on its way to c7, while "
                        "the rook stays on h6.", "evaluation": "White is winning by 9 pawns."}
    r = {"id": "x", "fen": ENDGAME_FEN, "best_uci": "d5e6", "best_san": "Ke6"}
    idea, match = H.llm_idea_for(r, {"match": "exact", "target_san": "Ke6", "sections_san": secs}, None)
    assert match == "exact" and idea == "Supporting the c-pawn on its way to c7"
    # near / none matches never contribute an idea
    assert H.llm_idea_for(r, {"match": "near", "sections_san": secs}, None) == (None, "near")
    assert H.llm_idea_for(r, {"match": "none"}, None) == (None, "none")


def test_llm_idea_ignored_when_move_differs():
    text = "The best move is 1...white rook h6-d6, activating the rook on the d-file against the black rook."
    r = {"id": "x", "fen": ENDGAME_FEN, "best_uci": "d5e6", "best_san": "Ke6"}
    assert H.llm_idea_for(r, None, {"best_move_uci": "h6d6", "text": text}) == (None, "unguided")
    # even if the model's pick matched, a clause about a different move is not used for Ke6
    assert H.extract_llm_idea(text, chess.Board(ENDGAME_FEN), "d5e6", "Ke6") is None


def test_llm_idea_rejects_eval_claims_and_false_squares():
    board = chess.Board(ENDGAME_FEN)
    bad_eval = "The best move is 1...white king d5-e6, keeping a decisive material advantage."
    assert H.extract_llm_idea(bad_eval, board, "d5e6", "Ke6") is None
    false_square = "The best move is 1...white king d5-e6, attacking the black knight on f7 immediately."
    assert H.extract_llm_idea(false_square, board, "d5e6", "Ke6") is None
    long_clause = ("The best move is 1...white king d5-e6, marching the king step by step toward the far kingside "
                   "pawns to win them all one after another.")
    out = H.extract_llm_idea(long_clause, board, "d5e6", "Ke6")
    assert out and H.words(out) <= 10 and out.split()[-1].lower() not in H.STOP_END


def test_build_hint_uses_llm_idea_and_limits():
    r = rec(ENDGAME_FEN, "d5e6", "h6d6", phase="endgame")
    facts = {
        "null": None,
        "after": {"cp": 400, "mate": None, "pv": ["d8d6", "c5d6", "a5a4", "d4e3", "a4a3"]},
        "best": {"cp": 550, "mate": None, "pv": ["d5e6", "d1e1", "d4e3", "e8f8"]},
    }
    h = H.build_hint(r, facts, ("Activating the king toward the center", "unguided"))
    check_limits(h)
    assert h["source"] == {"idea": "llm", "llm_match": "unguided"}
    assert h["answer"]["idea"] == "Activating the king toward the center"
    assert h["threat"] == {"san": None, "text": "You are in check"}  # Rd8 checks along the d-file
    assert h["piece"] == "Move your king"
    assert "King activity" in h["themes"]
    assert h["why_not"].startswith("Rd6? …Rxd6+!")
    rules = H.build_hint(r, facts)
    check_limits(rules)
    assert rules["source"]["idea"] == "rules"
    # once the line contains a concrete tactic (Rh8+ skewers king and rook), the rule-based idea wins
    facts["best"]["pv"] += ["h6h8", "f8g7", "h8d8"]
    tactic = H.build_hint(r, facts, ("Activating the king toward the center", "unguided"))
    check_limits(tactic)
    assert "Skewer" in tactic["themes"] and tactic["source"]["idea"] == "rules"
    assert tactic["outcome"] == "wins a rook, +5.5"
