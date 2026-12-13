"""Recurring patterns: motif detectors on hand-made positions, threat labels, trend/aggregation math, JSON shape."""

from datetime import datetime, timezone

import chess

from chess_learning import hints as H
from chess_learning import patterns as P
from chess_learning.engine import MATE


def line(fen, ucis):
    board = chess.Board(fen)
    moves = H.to_moves(board, ucis)
    assert len(moves) == len(ucis), "test line must be legal"
    return board, moves


def missed(fen, ucis, best_cp=300, played=None, prev_capture=None):
    board, best = line(fen, ucis)
    played = chess.Move.from_uci(played) if played else next(m for m in board.legal_moves if m != best[0])
    return P.missed_labels(board, best, best_cp, played, prev_capture, P.gain_of(board, best, board.turn), 0)


# ---------------------------------------------------------------- line motifs


def test_fork_needs_the_follow_through():
    fen = "r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1"  # Nc7+ hits Ke8 and Ra8
    board, pv = line(fen, ["b5c7", "e8d7", "c7a8"])
    assert P.line_motifs(board, pv, True)["fork"] == "royal knight fork"
    assert missed(fen, ["b5c7", "e8d7", "c7a8"])["fork"] == "royal knight fork"
    # the same jump without taking the rook is not recorded, nor is any motif of a non-decisive line
    board, pv = line(fen, ["b5c7", "e8d7", "c7b5"])
    assert "fork" not in P.line_motifs(board, pv, True)
    board, pv = line(fen, ["b5c7", "e8d7", "c7a8"])
    assert P.line_motifs(board, pv, False) == {}


def test_no_king_fork_and_no_recapture_deflection():
    # Kg5 'attacks' a rook and a pawn; the queen wins the rook: not a fork
    board, pv = line("6k1/8/5rp1/8/3Q2K1/8/8/8 w - - 0 1", ["g4g5", "g8h7", "d4f6"])
    assert "fork" not in P.line_motifs(board, pv, True)
    # Nhg3 Bxg3 Nxg3 is a trade on g3, not a deflection or an overloaded bishop
    board, pv = line("6k1/2b5/8/7N/4N3/8/8/6K1 w - - 0 1", ["h5g3", "c7g3", "e4g3"])
    labels = P.line_motifs(board, pv, True)
    assert "deflection" not in labels and "overloaded_piece" not in labels


def test_removal_of_the_defender():
    # Bxf6 removes the knight guarding the rook on d5, then Qxd5
    board, pv = line("4k3/8/5n2/3r4/8/8/1B1Q4/4K3 w - - 0 1", ["b2f6", "e8f7", "d2d5"])
    assert P.line_motifs(board, pv, True)["removal_of_defender"] == "removes the knight guarding the rook"
    # the guarded rook steps off d5 and is taken elsewhere: not removal of the defender
    board, pv = line("4k3/8/5n2/3r4/8/8/1B1Q4/4K3 w - - 0 1", ["b2f6", "d5d2", "e1d2"])
    assert "removal_of_defender" not in P.line_motifs(board, pv, True)


def test_pin_created_then_won():
    fen = "4k3/p7/4n3/8/3P4/8/8/R5K1 w - - 0 1"  # Re1 pins Ne6 to Ke8, d5 attacks it, dxe6
    labels = missed(fen, ["a1e1", "a7a6", "d4d5", "a6a5", "d5e6"])
    assert labels["pin"] == "absolute pin"
    # a slider move whose 'pin' wins nothing is not a pin
    board, pv = line(fen, ["a1e1", "e8d7", "d4d5", "e6c5"])  # the king steps off the file, the knight escapes
    assert "pin" not in P.line_motifs(board, pv, True)


def test_skewer_through_the_king():
    fen = "4q3/8/8/4k3/8/8/8/K6R w - - 0 1"  # Re1+ Kd4 Rxe8
    labels = missed(fen, ["h1e1", "e5d4", "e1e8"])
    assert labels["skewer"] == "king skewer"
    assert "pin" not in labels


def test_discovered_check_wins_the_queen():
    fen = "q3k3/8/8/8/4B3/8/8/4R1K1 w - - 0 1"  # Bd5+ (rook checks) and Bxa8
    labels = missed(fen, ["e4d5", "e8f8", "d5a8"])
    assert labels["discovered_attack"] == "discovered check"
    assert "fork" not in labels


def test_double_check():
    fen = "3k4/8/8/8/3N4/8/8/3R2K1 w - - 0 1"  # Ne6+ checks with the knight and uncovers the rook
    board, pv = line(fen, ["d4e6", "d8e7"])
    labels = P.line_motifs(board, pv, True)
    assert labels["double_check"] == "double check" and labels["discovered_attack"] == "discovered check"


def test_back_rank_mate_and_mate_buckets():
    labels = missed("6k1/5ppp/8/8/8/8/8/3R2K1 w - - 0 1", ["d1d8"], best_cp=MATE - 1, played="g1f1")
    assert labels == {"mate_in_1": "mate in 1", "back_rank_mate": "back-rank mate"}
    fen = "4k3/8/8/8/8/8/8/R3K2R w - - 0 1"
    assert "mate_in_2" in missed(fen, ["a1a7"], best_cp=MATE - 2)
    assert missed(fen, ["a1a7"], best_cp=MATE - 5)["mate_in_3plus"] == "mate in 5"
    assert not any(k.startswith("mate") for k in missed(fen, ["a1a7"], best_cp=900))


def test_hanging_piece_vs_recapture_vs_capture_up():
    assert missed("4k3/8/8/3n4/8/8/8/3QK3 w - - 0 1", ["d1d5", "e8e7"])["hanging_piece"] == "free knight"
    # the same capture right after the opponent took on d5 is a missed recapture, not a hanging piece
    labels = missed("4k3/8/8/3n4/8/8/8/3QK3 w - - 0 1", ["d1d5", "e8e7"], prev_capture=chess.D5)
    assert labels == {"missed_recapture": "knight"}
    # a defended rook taken by a bishop: capture up
    labels = missed("4k3/8/2p5/3r4/8/8/6B1/4K3 w - - 0 1", ["g2d5", "c6d5"])
    assert labels == {"winning_exchange": "bishop takes rook"}


def test_trapped_piece():
    fen = "7k/7p/8/8/8/8/bP1N4/2K5 w - - 0 1"  # b3, Kb2 and Kxa2: the bishop has no safe square
    labels = missed(fen, ["b2b3", "h7h6", "c1b2", "h6h5", "b2a2"])
    assert labels["trapped_piece"] == "trapped bishop"
    assert P.escape_squares(chess.Board("7k/7p/8/8/8/1P6/bK1N4/8 b - - 0 1"), chess.A2) == 0
    # a bishop that can still run is not trapped
    assert P.escape_squares(chess.Board("7k/7p/8/8/8/8/bK1N4/8 b - - 0 1"), chess.A2) > 0


def test_promotion():
    labels = missed("7k/1P6/8/8/8/8/8/K7 w - - 0 1", ["b7b8q", "h8g7"])
    assert labels["promotion"] == "promotes"


def test_deflection_and_attraction():
    # Bc7! deflects the queen from e8, then Re8# on the back rank
    labels = missed("3q2k1/5ppp/8/4B3/8/8/5PPP/4R1K1 w - - 0 1", ["e5c7", "d8c7", "e1e8"], best_cp=MATE - 2)
    assert labels["deflection"] == "deflects the queen" and labels["back_rank_mate"] == "back-rank mate"
    assert labels["mate_in_2"] == "mate in 2"
    # Rh8+! Kxh8 Qh5+: the king is lured onto h8 and checked
    board, pv = line("6k1/5pp1/8/8/8/8/8/K2Q3R w - - 0 1", ["h1h8", "g8h8", "d1h5"])
    assert P.line_motifs(board, pv, True)["attraction"] == "king lured"


# ---------------------------------------------------------------- allowed side and threats


def test_hung_piece_and_walked_into_mate():
    board = chess.Board("4k3/8/8/4p3/8/8/8/3QK3 w - - 0 1")
    played = chess.Move.from_uci("d1d4")  # Qd4?? exd4
    after = board.copy()
    after.push(played)
    refute = H.to_moves(after, ["e5d4", "e1d2"])
    opp_gain = -P.gain_of(board, [played] + refute, chess.WHITE, P.LINE_CAP + 1)
    assert opp_gain == 9
    assert P.allowed_labels(board, played, refute, 900, -900, opp_gain) == {"hung_piece": "queen"}
    # walking into mate: after-eval is a forced mate for the opponent
    assert P.allowed_labels(board, played, refute, 50, -(MATE - 1), opp_gain)["walked_into_mate"] == "mate in 1"
    # already being mated before the move: not 'walked into' it
    assert "walked_into_mate" not in P.allowed_labels(board, played, refute, -(MATE - 3), -(MATE - 1), opp_gain)


def test_missed_threat_static_piece_already_en_prise():
    board = chess.Board("4k3/8/8/3p4/4N3/8/8/4K3 w - - 0 1")  # ...dxe4 was already threatened
    played = chess.Move.from_uci("e1e2")
    after = board.copy()
    after.push(played)
    refute = H.to_moves(after, ["d5e4"])
    labels = P.allowed_labels(board, played, refute, 200, -100, 3)
    assert labels == {"missed_threat": "knight already en prise"}
    assert P.static_threat(board) == ("knight en prise", chess.E4)
    assert P.static_threat(chess.Board("4k3/8/8/3p4/8/4N3/8/4K3 w - - 0 1")) is None


def _occ(fen, played_uci, refute_uci, best_cp, after_cp, best_gain=0, opp_gain=0, allowed=None, best_uci="h2h3"):
    board = chess.Board(fen)
    return {"id": "x:1", "fen": fen, "best_uci": best_uci, "played_uci": played_uci, "missed": {}, "allowed": dict(allowed or {}), "context": ["middlegame"],
            "_facts": {"best_cp": best_cp, "after_cp": after_cp, "best_gain": best_gain, "opp_gain": opp_gain,
                       "refute": refute_uci, "static_threat": P.static_threat(board)}}


def test_null_move_threat_finalize():
    fen = "3r2k1/5ppp/8/8/8/R7/5PPP/6K1 w - - 0 1"  # ...Rd1# is threatened; Ra7?? allows it
    occ = _occ(fen, "a3a7", ["d8d1"], 0, -(MATE - 1), allowed={"walked_into_mate": "mate in 1"})
    assert P.needs_threat(occ)
    null = {"cp": None, "mate": 1, "pv": ["d8d1"]}
    assert P.engine_threat(chess.Board(fen), null)["kind"] == "mate"
    P.finalize(occ, null)
    assert occ["allowed"] == {"walked_into_mate": "mate in 1", "missed_threat": "mate threat"}
    assert occ["threat_move"] == "…Rd1#"  # the opponent is Black here
    assert occ["missed"] == {}  # the threat was simply executed: missed_threat, not also defensive_resource
    assert occ["threat_checked"] and "_facts" not in occ and "unclassified" not in occ["context"]
    # no engine result: the mate threat cannot be seen, and nothing else fires
    occ = _occ(fen, "a3a7", ["d8d1"], 0, -(MATE - 1))
    P.finalize(occ, None)
    assert occ["missed"] == {} and occ["allowed"] == {} and "unclassified" in occ["context"]


def test_defensive_resource_needs_a_real_parry():
    # the knight on e4 is attacked by ...d5; Nc3 saves it and holds, the played Kd2?? drops it
    fen = "4k3/8/8/3p4/4N3/8/8/4K3 w - - 0 1"
    occ = _occ(fen, "e1d2", ["d5c4"], 0, -300, best_uci="e4c3")  # the refutation is not the en-prise capture
    P.finalize(occ, None)
    assert occ["missed"] == {"defensive_resource": "knight en prise"}
    # a 'best' move that leaves the knight en prise does not parry anything
    occ = _occ(fen, "e1d2", ["d5c4"], 0, -300, best_uci="e1f2")
    P.finalize(occ, None)
    assert "defensive_resource" not in occ["missed"]
    # the played move saved the knight too (it lost for another reason): not a missed defence
    occ = _occ(fen, "e4c3", ["d5d4"], 0, -300, best_uci="e4g3")
    P.finalize(occ, None)
    assert "defensive_resource" not in occ["missed"]
    # in check: the right evasion holds, the played one loses
    fen = "4k3/8/8/8/8/8/4r3/R3K3 w - - 0 1"
    occ = _occ(fen, "e1f1", ["e2e1"], 0, -400, best_uci="e1e2")
    P.finalize(occ, None)
    assert occ["missed"] == {"defensive_resource": "in check"}
    # not holding with the best move either: no defensive resource
    occ = _occ(fen, "e1f1", ["e2e1"], -300, -900, best_uci="e1e2")
    P.finalize(occ, None)
    assert "defensive_resource" not in occ["missed"]


def test_endgame_type():
    assert P.endgame_type(chess.Board("8/5k2/8/8/8/8/4PK2/8 w - - 0 1")) == "pawn"
    assert P.endgame_type(chess.Board("r7/5k2/8/8/8/8/4PK2/R7 w - - 0 1")) == "rook"
    assert P.endgame_type(chess.Board("n7/5k2/8/8/8/8/4PK2/B7 w - - 0 1")) == "minor"
    assert P.endgame_type(chess.Board("q7/5k2/8/8/8/8/4PK2/Q7 w - - 0 1")) == "queen"
    assert P.endgame_type(chess.Board("r7/5k2/8/8/8/8/4PK2/B7 w - - 0 1")) == "mixed"


# ---------------------------------------------------------------- aggregation / trend math


def ts(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def test_trend_z_test():
    up = P.trend(10, 50, 10, 200)
    assert (up["recent_per100"], up["prior_per100"], up["direction"], up["arrow"]) == (20.0, 5.0, "worse", "↑")
    assert P.trend(5, 100, 10, 200)["direction"] == "flat"
    assert P.trend(0, 100, 30, 200)["direction"] == "better"
    assert P.trend(3, 9, 10, 200)["direction"] == "n/a"


def _o(uuid, day, drop=30.0, cls="blunder", score=0.0, missed=None, allowed=None, ply=10):
    return {"id": f"{uuid}:{ply}", "uuid": uuid, "ply": ply, "half_move_index": ply, "move_number": ply // 2 + 1,
            "date": day, "end_time": ts(day) + 3600, "color": "white", "fen": chess.STARTING_FEN, "played_san": "e4",
            "best_san": "d4", "refute_san": ["e5"], "wp_before": 50.0, "wp_after": 50.0 - drop, "win_prob_loss": drop,
            "classification": cls, "phase": "middlegame", "clock_seconds": 300, "game_url": f"https://x/{uuid}",
            "game_score": score, "missed": missed or {}, "allowed": allowed or {}, "context": ["middlegame"]}


def test_aggregate_per100_window_and_points():
    # 10 games in January (prior), 40 in June (recent); as_of = the last game, window 90 days
    games = [{"uuid": f"a{i}", "end_time": ts("2026-01-15") + i, "score": 0.0} for i in range(10)]
    games += [{"uuid": f"b{i}", "end_time": ts("2026-06-15") + i, "score": 0.0} for i in range(40)]
    games[11]["score"] = 0.5
    occs = [_o("a0", "2026-01-15", missed={"fork": "knight fork"}), _o("a1", "2026-01-15", allowed={"fork": "queen fork"})]
    occs += [_o(f"b{i}", "2026-06-15", missed={"fork": "knight fork"}, score=0.5 if i == 1 else 0.0) for i in range(4)]
    # a bigger error in b0 makes it b0's decisive error; an inaccuracy never is
    occs.append(_o("b0", "2026-06-15", drop=45.0, allowed={"hung_piece": "rook"}, ply=20))
    occs.append(_o("b9", "2026-06-15", drop=50.0, cls="inaccuracy", allowed={"pin": "absolute pin"}))
    pj = P.aggregate(occs, games, min_occ=6, min_games=6, as_of=ts("2026-06-20"))
    fork = next(p for p in pj["patterns"] if p["key"] == "fork")
    assert (fork["occurrences"], fork["games"], fork["missed"]["occurrences"], fork["allowed"]["occurrences"]) == (6, 6, 5, 1)
    assert fork["trend"]["recent_per100"] == 10.0 and fork["trend"]["prior_per100"] == 20.0  # 4/40 vs 2/10
    assert [m["per100"] for m in fork["monthly"]] == [20.0, 10.0] and [m["games"] for m in fork["monthly"]] == [10, 40]
    # decisive errors: a0, a1, b1 (draw: 0.5), b2, b3 -> 4.5 points / 50 games; b0's decisive error is the hung rook
    assert fork["points_per_100"] == 9.0
    assert fork["chance_per_100"] == round(6 * 30 / 50, 2)
    assert fork["rank_score"] == round(9.0 + 3.6, 2)
    assert fork["repeated"]
    hung = next(p for p in pj["patterns"] if p["key"] == "hung_piece")
    assert hung["points_per_100"] == 2.0 and not hung["repeated"]
    pin = next(p for p in pj["patterns"] if p["key"] == "pin")
    assert pin["points_per_100"] == 0.0  # an inaccuracy is never the decisive error
    assert [p["key"] for p in pj["patterns"]][0] == "fork" and pj["patterns"][0]["rank"] == 1
    assert pj["totals"]["errors"] == 8 and pj["totals"]["tactical"] == 8 and pj["totals"]["recent_games"] == 40
    assert P.aggregate(occs, games, min_occ=7, min_games=6, as_of=ts("2026-06-20"))["patterns"][0]["repeated"] is False
    # nothing in the window: not 'repeated' however frequent before
    old = P.aggregate(occs, games, min_occ=6, min_games=6, as_of=ts("2026-12-31"))
    assert not next(p for p in old["patterns"] if p["key"] == "fork")["repeated"]


def test_window_boundary_and_examples():
    games = [{"uuid": "g1", "end_time": ts("2026-03-01"), "score": 0.0}, {"uuid": "g2", "end_time": ts("2026-06-01"), "score": 0.0}]
    occs = [_o("g1", "2026-03-01", drop=40.0, missed={"pin": "relative pin"}), _o("g2", "2026-06-01", drop=25.0, missed={"pin": "absolute pin"})]
    occs[0]["end_time"] = ts("2026-03-01")  # exactly at the cut (90 days before as_of): prior
    pj = P.aggregate(occs, games, as_of=ts("2026-03-01") + 90 * 86400)
    pin = pj["patterns"][0]
    assert pin["trend"]["recent_count"] == 1 and pin["trend"]["prior_count"] == 1
    assert [e["date"] for e in pin["examples"]] == ["2026-06-01", "2026-03-01"]  # newest first
    assert pin["examples"][0]["detail"] == "absolute pin" and pin["variants"] == {"relative pin": 1, "absolute pin": 1}


def test_json_shape_and_summary():
    games = [{"uuid": f"g{i}", "end_time": ts("2026-06-01") + i, "score": 0.0} for i in range(12)]
    occs = [_o(f"g{i}", "2026-06-01", allowed={"hung_piece": "knight"}) for i in range(10)]
    occs += [_o("g11", "2026-06-01")]
    pj = P.aggregate(occs, games, min_occ=8, min_games=6)
    assert set(pj) == {"as_of", "window_days", "months", "totals", "patterns", "context", "summary"}
    p = pj["patterns"][0]
    for k in ("key", "name", "rank", "rank_score", "occurrences", "games", "missed", "allowed", "wp_lost_total",
              "wp_lost_mean", "share_of_errors", "points_per_100", "chance_per_100", "trend", "repeated", "monthly",
              "examples", "variants", "practice", "mostly"):
        assert k in p, k
    assert set(p["practice"]) == {"chesscom", "lichess", "chesscom_themes", "chesscom_status", "lichess_theme",
                                  "lichess_url", "habit", "checklist", "line"}
    assert p["practice"]["chesscom_themes"] == ["Hanging Piece"] and p["mostly"] == "allowed"
    assert p["practice"]["chesscom_status"] == "likely" and p["practice"]["lichess_theme"] == "hangingPiece"
    assert set(p["trend"]) >= {"recent_per100", "prior_per100", "direction", "arrow", "z"}
    top = pj["summary"]["top_repeated"]
    assert len(top) == 1 and top[0]["key"] == "hung_piece" and "Hanging Piece" in top[0]["advice"]
    assert pj["totals"]["unclassified"] == 1 and pj["totals"]["tactical_pct"] == round(100 * 10 / 11, 1)
    # every motif has practice advice and a name
    assert set(P.PRACTICE) == set(P.MOTIFS)


# ---------------------------------------------------------------- practice mapping (chess.com themes removed Sept 2026)


def test_practice_mapping_has_no_removed_chesscom_theme_and_a_lichess_key():
    assert set(P.PRACTICE) == set(P.MOTIFS)
    for key, spec in [*P.PRACTICE.items(), ("endgame", P.ENDGAME_PRACTICE)]:
        cc, li = spec["chesscom"], spec["lichess"]
        assert not set(cc["themes"]) & set(P.CHESSCOM_REMOVED), key
        assert cc["status"] == ("likely" if cc["themes"] else "removed" if cc["removed"] else "none"), key
        assert li["theme"] in P.LICHESS_THEMES and li["url"] == f"https://lichess.org/training/{li['theme']}", key
    # the cases the user hit: defence-type patterns point at lichess, not at the removed chess.com Defense theme
    for key in ("missed_threat", "defensive_resource"):
        assert P.PRACTICE[key]["chesscom"]["themes"] == [] and P.PRACTICE[key]["chesscom"]["removed"] == ["Defense"]
        assert P.PRACTICE[key]["lichess"]["theme"] == "defensiveMove"
    assert P.PRACTICE["walked_into_mate"]["lichess"]["theme"] == "defensiveMove"
    assert P.PRACTICE["deflection"]["chesscom"]["status"] == "removed"
    assert P.PRACTICE["removal_of_defender"]["lichess"]["theme"] == "capturingDefender"
    assert P.PRACTICE["zwischenzug"]["lichess"]["theme"] == "intermezzo"
    assert P.PRACTICE["winning_exchange"]["chesscom"]["status"] == "none"


def test_patterns_json_and_markdown_carry_the_lichess_fallback():
    games = [{"uuid": f"g{i}", "end_time": ts("2026-06-01") + i, "score": 0.0} for i in range(12)]
    occs = [_o(f"g{i}", "2026-06-01", allowed={"missed_threat": "x"}, missed={"fork": "knight fork"}) for i in range(10)]
    pj = P.aggregate(occs, games, min_occ=8, min_games=6)
    pj.update(user="u", time_class="rapid", params={"min_class": "mistake", "min_occ": 8, "min_games": 6})
    by_key = {p["key"]: p for p in pj["patterns"]}
    mt, fk = by_key["missed_threat"]["practice"], by_key["fork"]["practice"]
    assert mt["chesscom_themes"] == [] and mt["chesscom_status"] == "removed"
    assert mt["lichess_theme"] == "defensiveMove" and mt["lichess_url"] == "https://lichess.org/training/defensiveMove"
    assert fk["chesscom_themes"] == ["Fork"] and fk["chesscom_status"] == "likely" and "lichess fork" in fk["line"]
    top = {t["key"]: t for t in pj["summary"]["top_repeated"]}
    assert top["missed_threat"]["lichess_theme"] == "defensiveMove" and top["missed_threat"]["chesscom_themes"] == []
    assert "lichess.org/training/defensiveMove" in top["missed_threat"]["advice"]
    assert "chess.com has no theme for this since Sep 2026" in top["missed_threat"]["advice"]
    assert "Custom Puzzles → Fork (or free: lichess fork" in top["fork"]["advice"]
    md = P.onepager(pj)
    assert "lichess.org/training/defensiveMove" in md and "Defense" not in md.replace("Defense, Deflection", "")
    assert "could not be confirmed" in md
    assert P.practice_display(mt) == ("lichess.org/training/defensiveMove (chess.com removed its Defense theme)",
                                      "https://lichess.org/training/defensiveMove")
    assert P.practice_display(fk) == ("chess.com Puzzles → Custom → Fork", "https://www.chess.com/puzzles/learning")
