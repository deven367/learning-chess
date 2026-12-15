"""Short, progressive study hints for each critical position, grounded in Stockfish + python-chess.

Hint ladder per position (every text field is a few words, never prose):
  nudge   -> a question that points at the key without giving it away
  threat  -> what the opponent threatens right now (null-move search)
  themes  -> 1-3 motif labels detected on Stockfish's best move + PV
  piece   -> which piece to use
  answer  -> best move + one short idea (an LLM clause only when the LLM explained Stockfish's exact move)
  why_not -> what Stockfish does against the move actually played
  outcome -> what the best line achieves (mate / material / eval)

Engine facts per position (depth 18 by default, cached in work/hints_cache/<sha1>.json):
  null  : the position with the player to move passed (skipped when in check) -> the opponent's threat
  after : the position after the played move -> the refutation
  best  : the position searched with root_moves=[best_uci] -> a fresh PV for the recorded best move

Run: uv run python -m unblunder.hints [--input ...] [--output work/hints.jsonl] [--depth 18] [--workers 8]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import queue
import re
import sys
import threading
import time
from pathlib import Path

import chess
import chess.engine

from .analysis import winp
from .engine import MATE, find_stockfish
from .extract import read_jsonl

VAL = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}
NAME = {chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop", chess.ROOK: "rook", chess.QUEEN: "queen", chess.KING: "king"}
PLURAL_NUM = {2: "two", 3: "three", 4: "four"}
MAX_WORDS = {"threat": 12, "idea": 12, "why_not": 14, "outcome": 10, "nudge": 12, "piece": 8, "llm_clause": 10}
LINE_CAP = 8  # plies of a PV used for material accounting (best line / refutation)
THREAT_CAP = 6  # plies of the null-move PV used for material accounting
THREAT_MATERIAL = 1.5  # pawns the opponent must gain for a null-move line to count as a threat
THREAT_SWING = 15.0  # ... or win% swing against the player
PREFIX = "…"  # marks the opponent's moves


# ---------------------------------------------------------------- small helpers


def words(s: str | None) -> int:
    return len(s.split()) if s else 0


def score_cp(res: dict) -> int:
    """Engine result (side-to-move POV) -> centipawns with mates as +-(MATE - n), like engine.py."""
    if res.get("mate") is not None:
        n = res["mate"]
        return MATE - n if n > 0 else -(MATE + n)  # mate 0 (side to move mated) -> -MATE
    return int(res.get("cp") or 0)


def fmt(cp: int) -> str:
    if abs(cp) >= MATE - 1000:
        n = MATE - abs(cp)
        return f"#{n}" if cp > 0 else f"#-{n}"
    return f"{cp / 100:+.1f}"


def side_name(color: chess.Color) -> str:
    return "White" if color == chess.WHITE else "Black"


def to_moves(board: chess.Board, ucis: list[str]) -> list[chess.Move]:
    b, out = board.copy(stack=False), []
    for u in ucis:
        try:
            mv = chess.Move.from_uci(u)
        except ValueError:
            break
        if mv not in b.legal_moves:
            break
        out.append(mv)
        b.push(mv)
    return out


def sans(board: chess.Board, moves: list[chess.Move]) -> list[str]:
    b, out = board.copy(stack=False), []
    for mv in moves:
        out.append(b.san(mv))
        b.push(mv)
    return out


def counts(board: chess.Board) -> dict[chess.Color, dict[int, int]]:
    return {c: {pt: len(board.pieces(pt, c)) for pt in VAL if pt != chess.KING} for c in chess.COLORS}


def line_material(board: chess.Board, moves: list[chess.Move], pov: chess.Color, cap: int = LINE_CAP) -> tuple[dict[int, int], int]:
    """Net material per piece type for `pov` after the first `cap` plies, measured at the last quiet point
    (a position whose next move is not a capture/promotion) so a half-finished exchange is not counted.
    Returns ({ptype: net count}, index of the measured position)."""
    b = board.copy(stack=False)
    start = counts(b)
    snap, idx = start, 0
    for i, mv in enumerate(moves[:cap]):
        if not (b.is_capture(mv) or mv.promotion):
            snap, idx = counts(b), i
        b.push(mv)
    if len(moves) <= cap:
        snap, idx = counts(b), len(moves)
    for color, _f, pt in promotions(board, moves, idx):  # promotions are reported separately, not as material
        snap[color][chess.PAWN] += 1
        snap[color][pt] -= 1
    net = {}
    for pt in start[pov]:
        d = (snap[pov][pt] - start[pov][pt]) - (snap[not pov][pt] - start[not pov][pt])
        if d:
            net[pt] = d
    return net, idx


def promotions(board: chess.Board, moves: list[chess.Move], upto: int) -> list[tuple[chess.Color, str, int]]:
    """(color, file, promoted piece type) for each promotion among moves[:upto]."""
    b, out = board.copy(stack=False), []
    for mv in moves[:upto]:
        if mv.promotion:
            out.append((b.turn, chess.square_name(mv.from_square)[0], mv.promotion))
        b.push(mv)
    return out


def promo_value(board: chess.Board, moves: list[chess.Move], upto: int, pov: chess.Color) -> int:
    return sum((VAL[pt] - 1) * (1 if c == pov else -1) for c, _f, pt in promotions(board, moves, upto))


def net_value(net: dict[int, int]) -> int:
    return sum(VAL[pt] * n for pt, n in net.items())


def _items(net: dict[int, int], sign: int, yours: bool) -> list[str]:
    out = []
    types = [p for p, n in net.items() if n * sign > 0]
    if any(p != chess.PAWN for p in types):  # pawns are noise next to pieces
        types = [p for p in types if p != chess.PAWN]
    for pt in sorted(types, key=lambda p: -VAL[p]):
        n = abs(net[pt])
        if n == 1:
            out.append(f"{'your' if yours else 'a'} {NAME[pt]}")
        else:
            out.append(f"{PLURAL_NUM.get(n, str(n))} {'of your ' if yours else ''}{NAME[pt]}s")
    return out


def material_phrase(net: dict[int, int], yours: bool = False) -> str | None:
    """{KNIGHT: +1} -> 'a knight'; {ROOK: +1, BISHOP: -1} -> 'the exchange'; yours=True -> 'your knight'.
    None when the gain is under a pawn."""
    if net_value(net) < 1:
        return None
    gains, losses = _items(net, 1, yours), _items(net, -1, False)
    pos = {p: n for p, n in net.items() if n > 0}
    neg = {p: n for p, n in net.items() if n < 0}
    if pos == {chess.ROOK: 1} and len(neg) == 1 and list(neg.values()) == [-1] and next(iter(neg)) in (chess.KNIGHT, chess.BISHOP):
        return "the exchange"
    if not losses:
        return _join(gains)
    return f"{_join(gains)} for {_join(losses)}"


def _join(items: list[str]) -> str:
    """['your queen', 'your knight'] -> 'your queen and knight'; at most two items."""
    if len(items) < 2:
        return items[0] if items else ""
    a, b = items[:2]
    for pre in ("your ", "a "):
        if a.startswith(pre) and b.startswith(pre):
            b = b[len(pre):]
    return f"{a} and {b}"


def key_capture(board: chess.Board, moves: list[chess.Move], gainer: chess.Color, net: dict[int, int], upto: int) -> int | None:
    """Index of the gainer's first capture (within `upto` plies) of a piece type it nets, else its first capture."""
    b, first = board.copy(stack=False), None
    targets = {pt for pt, n in net.items() if n > 0}
    for i, mv in enumerate(moves[:max(upto, 1)]):
        if b.turn == gainer and b.is_capture(mv):
            if victim_type(b, mv) in targets:
                return i
            first = i if first is None else first
        b.push(mv)
    return first


def victim_type(board: chess.Board, mv: chess.Move) -> int | None:
    if board.is_en_passant(mv):
        return chess.PAWN
    return board.piece_type_at(mv.to_square)


def move_text(board: chess.Board, moves: list[chess.Move], i: int, player: chess.Color) -> str:
    """SAN of moves[i] with '…' when it is the opponent's move."""
    b = board.copy(stack=False)
    for mv in moves[:i]:
        b.push(mv)
    s = b.san(moves[i])
    return s if b.turn == player else PREFIX + s


def clip(s: str | None, n: int) -> str | None:
    """Last-resort word cap (templates are written to fit; this only guards odd SAN-heavy cases)."""
    if s is None:
        return None
    w = s.split()
    return s if len(w) <= n else " ".join(w[:n])


# ---------------------------------------------------------------- motif detection


def _defended(board: chess.Board, sq: int, color: chess.Color) -> bool:
    """Is the piece on `sq` (of `color`) defended by its own side?"""
    return bool(board.attackers(color, sq))


def fork_targets(board: chess.Board, sq: int) -> list[int]:
    """Squares of enemy pieces the piece on `sq` attacks that matter: the king, anything worth more, or a
    loose minor/major piece."""
    pc = board.piece_at(sq)
    if pc is None:
        return []
    out = []
    for t in board.attacks(sq):
        tp = board.piece_at(t)
        if tp is None or tp.color == pc.color:
            continue
        if tp.piece_type == chess.KING or VAL[tp.piece_type] > VAL[pc.piece_type] or (
            VAL[tp.piece_type] >= 3 and not _defended(board, t, tp.color)
        ):
            out.append(t)
    return out


def is_fork(board_after: chess.Board, sq: int) -> bool:
    return len(fork_targets(board_after, sq)) >= 2


RAYS = {
    chess.BISHOP: [(1, 1), (1, -1), (-1, 1), (-1, -1)],
    chess.ROOK: [(1, 0), (-1, 0), (0, 1), (0, -1)],
}
RAYS[chess.QUEEN] = RAYS[chess.BISHOP] + RAYS[chess.ROOK]


def ray_pairs(board: chess.Board, sq: int) -> list[tuple[int, int]]:
    """(front, back) squares of the first two pieces on each ray of the slider on `sq`, for rays where both
    belong to the enemy (the raw material of pins and skewers)."""
    pc = board.piece_at(sq)
    if pc is None or pc.piece_type not in RAYS:
        return []
    out = []
    for df, dr in RAYS[pc.piece_type]:
        f, r = chess.square_file(sq), chess.square_rank(sq)
        seen: list[int] = []
        while len(seen) < 2:
            f, r = f + df, r + dr
            if not (0 <= f < 8 and 0 <= r < 8):
                break
            if board.piece_at(chess.square(f, r)) is not None:
                seen.append(chess.square(f, r))
        if len(seen) < 2 or any(board.color_at(s) == pc.color for s in seen):
            continue
        out.append((seen[0], seen[1]))
    return out


def ray_kind(front: chess.Piece, back: chess.Piece) -> str | None:
    """'Pin' / 'Skewer' / None for two enemy pieces standing one behind the other on a slider's ray."""
    if front.piece_type == chess.KING:
        return "Skewer" if VAL[back.piece_type] >= 3 else None
    if back.piece_type == chess.KING and front.piece_type != chess.PAWN:
        return "Pin"
    if VAL[back.piece_type] >= 5 and VAL[back.piece_type] > VAL[front.piece_type] and front.piece_type != chess.PAWN:
        return "Pin"
    if VAL[front.piece_type] >= 5 and VAL[front.piece_type] > VAL[back.piece_type] >= 3:
        return "Skewer"
    return None


def line_tactic(board: chess.Board, sq: int) -> str | None:
    """'Pin' or 'Skewer' made by the slider on `sq` (for its owner), by walking each ray to the first two pieces."""
    found = None
    for front, back in ray_pairs(board, sq):
        kind = ray_kind(board.piece_at(front), board.piece_at(back))
        if kind == "Skewer" and board.piece_type_at(front) == chess.KING:
            return "Skewer"
        found = found or kind
    return found


def discovered_targets(before: chess.Board, mv: chess.Move) -> list[tuple[int, int]]:
    """(slider, target) squares: moving a piece uncovers an attack by another of the mover's sliders on the king
    or a worthwhile target (worth more than the slider, or an undefended minor/major piece)."""
    me = before.turn
    after = before.copy(stack=False)
    after.push(mv)
    out = []
    for s in chess.SquareSet(after.pieces(chess.BISHOP, me) | after.pieces(chess.ROOK, me) | after.pieces(chess.QUEEN, me)):
        if s == mv.to_square:
            continue
        new = after.attacks(s) & ~before.attacks(s)
        sval = VAL[after.piece_type_at(s)]
        for t in new:
            tp = after.piece_at(t)
            if tp is None or tp.color == me:
                continue
            if tp.piece_type == chess.KING or VAL[tp.piece_type] > sval or (VAL[tp.piece_type] >= 3 and not _defended(after, t, tp.color)):
                out.append((s, t))
    return out


def discovered_attack(before: chess.Board, mv: chess.Move) -> bool:
    """Moving a piece uncovers an attack by another of the mover's sliders on the king or a worthwhile target."""
    return bool(discovered_targets(before, mv))


def back_rank_mate(final: chess.Board) -> bool:
    """Is `final` a checkmate by a rook/queen along the mated king's back rank?"""
    if not final.is_checkmate():
        return False
    loser = final.turn
    k = final.king(loser)
    home = 0 if loser == chess.WHITE else 7
    if k is None or chess.square_rank(k) != home:
        return False
    return any(final.piece_type_at(c) in (chess.ROOK, chess.QUEEN) and chess.square_rank(c) == home for c in final.checkers())


def end_board(board: chess.Board, moves: list[chess.Move]) -> chess.Board:
    b = board.copy(stack=False)
    for mv in moves:
        b.push(mv)
    return b


def detect_themes(board: chess.Board, pv: list[chess.Move], best_cp: int, threat: dict | None, phase: str) -> list[str]:
    """1-3 motif labels for the player's best move (pv[0]) and its line."""
    me = board.turn
    net, idx = line_material(board, pv, me)
    gain = net_value(net) + promo_value(board, pv, idx, me)
    mate_n = MATE - best_cp if best_cp >= MATE - 1000 else None
    out: list[str] = []

    def add(t):
        if t not in out:
            out.append(t)

    if not pv:
        return ["Quiet move"]
    if mate_n:
        add(f"Mate in {mate_n}")
        if back_rank_mate(end_board(board, pv)):
            add("Back rank")
    decisive = mate_n is not None or gain >= 2
    b = board.copy(stack=False)
    for ply, mv in enumerate(pv[:5]):
        if b.turn != me:
            b.push(mv)
            continue
        before = b.copy(stack=False)
        b.push(mv)
        first = ply == 0
        # tactical shapes count on the first move, or on the player's next moves when the line pays off
        if first or decisive:
            if is_fork(b, mv.to_square) and decisive:
                add("Fork")
            lt = line_tactic(b, mv.to_square)
            if lt and (decisive or first and (lt == "Skewer" or gain >= 1)):
                add(lt)
            if discovered_attack(before, mv) and (decisive or b.is_check()):
                add("Discovered attack")
        if mv.promotion and ply <= 4:
            add("Promotion")
    first = pv[0]
    if board.is_capture(first):
        victim = victim_type(board, first)
        mover = board.piece_type_at(first.from_square)
        defenders = board.attackers(not me, first.to_square)
        if not defenders and VAL[victim] >= 1 and gain >= 1:
            add("Hanging piece")
        elif gain >= 2 and len(pv) >= 3:
            # the captured piece guarded something the player takes later in the line
            guarded = {t for t in board.attacks(first.to_square) if board.color_at(t) == (not me)}
            bb = board.copy(stack=False)
            for ply, mv in enumerate(pv[:5]):
                if ply > 0 and bb.turn == me and bb.is_capture(mv) and mv.to_square in guarded:
                    add("Remove the defender")
                    break
                bb.push(mv)
        if VAL[victim] > VAL[mover] and gain >= 2 and "Remove the defender" not in out and "Hanging piece" not in out:
            add("Win material")
    if len(pv) >= 3 and (gain >= 2 or mate_n):
        # deflection: the opponent captures our piece and the capturing piece abandons a square we then use
        b1 = board.copy(stack=False)
        b1.push(pv[0])
        reply = pv[1]
        if b1.is_capture(reply) and reply.to_square == pv[0].to_square:
            guarded_before = b1.attacks(reply.from_square)
            b2 = b1.copy(stack=False)
            b2.push(reply)
            nxt = pv[2]
            if nxt.to_square in guarded_before and nxt.to_square not in b2.attacks(reply.to_square) and (
                b2.is_capture(nxt) or b2.gives_check(nxt)
            ):
                add("Deflection")
    threat_real = threat is not None and threat.get("san") is not None
    if threat_real and gain < 2 and not mate_n:
        add(defence_kind(board, first, threat))
        if threat.get("back_rank"):
            add("Back rank")
    if board.piece_type_at(first.from_square) == chess.KING and not board.is_capture(first) and phase == "endgame":
        add("King activity")
    if board.is_capture(first) and abs(gain) < 1 and best_cp >= 250 and not mate_n:
        end = end_board(board, pv[:LINE_CAP])
        minors_majors = sum(len(end.pieces(pt, c)) for pt in (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN) for c in chess.COLORS)
        if minors_majors <= 6:
            add("Trade into won endgame")
    if not out:
        if gain >= 2:
            add("Win material")
        elif board.gives_check(first):
            add("Forcing check")
        else:
            add("Quiet move")
    return out[:3]


def defence_kind(board: chess.Board, best: chess.Move, threat: dict) -> str:
    """'Defend' when the best move visibly meets the threat (moves/guards the target, takes or blocks the attacker,
    or it is a mate threat), 'Counterattack' when it answers with a check or a bigger threat of its own."""
    me = board.turn
    if threat.get("mate"):
        return "Defend"
    tmove = chess.Move.from_uci(threat["move"]) if threat.get("move") else None
    target = chess.parse_square(threat["square"]) if threat.get("square") else None
    after = board.copy(stack=False)
    after.push(best)
    if target is not None and best.from_square == target:
        return "Defend"
    if tmove is not None and best.to_square == tmove.from_square:
        return "Defend"
    if after.is_check():
        return "Counterattack"
    if tmove is not None and tmove not in after.legal_moves:
        return "Defend"
    if target is not None and after.piece_at(target) is not None and after.color_at(target) == me and \
            len(after.attackers(me, target)) > len(board.attackers(me, target)):
        return "Defend"
    if after.is_check() or fork_targets(after, best.to_square):
        return "Counterattack"
    return "Defend"


# ---------------------------------------------------------------- threat / refutation / best line


def null_board(board: chess.Board) -> chess.Board | None:
    if board.is_check():
        return None
    b = board.copy(stack=False)
    b.push(chess.Move.null())
    return chess.Board(b.fen())


def describe_threat(board: chess.Board, null_res: dict | None, player_cp: int) -> dict:
    """Threat from the null-move search. `player_cp` = the real eval for the player (to measure the swing)."""
    if board.is_check():
        return {"san": None, "text": "You are in check"}
    nb = null_board(board)
    if nb is None or not null_res or not null_res.get("pv"):
        return {"san": None, "text": None}
    me = board.turn
    moves = to_moves(nb, null_res["pv"])
    if not moves:
        return {"san": None, "text": None}
    opp_cp = score_cp(null_res)
    first = PREFIX + nb.san(moves[0])
    if opp_cp >= MATE - 1000:
        n = MATE - opp_cp
        br = back_rank_mate(end_board(nb, moves))
        if n == 1:
            text = f"{first} is back-rank mate" if br else f"{first} is mate"
        elif n <= 3:
            text = f"{first} threatens {'back-rank ' if br else ''}mate in {n}"
        else:
            text = f"{first} starts a mating attack"
        return {"san": nb.san(moves[0]), "text": text, "mate": n, "back_rank": br, "move": moves[0].uci(),
                "square": chess.square_name(nb.king(me)) if nb.king(me) is not None else None}
    net, idx = line_material(nb, moves, not me, THREAT_CAP)
    gain = net_value(net)
    swing = winp(player_cp) - winp(-opp_cp)
    opp_promos = [f for c, f, _pt in promotions(nb, moves, idx) if c != me]
    if opp_promos and gain > -3:
        text = f"{first} queens the {opp_promos[0]}-pawn" if moves[0].promotion else f"{first} and the {opp_promos[0]}-pawn queens"
        return {"san": nb.san(moves[0]), "text": text, "move": moves[0].uci(), "square": chess.square_name(moves[0].to_square)}
    if gain >= THREAT_MATERIAL:
        phrase = material_phrase(net, yours=True) or "material"
        k = key_capture(nb, moves, not me, net, idx)
        if k is None or k == 0:
            text = f"{first} wins {phrase}"
        else:
            text = f"{first} then {move_text(nb, moves, k, me)} wins {phrase}"
        sq = chess.square_name(moves[k if k is not None else 0].to_square)
        return {"san": nb.san(moves[0]), "text": clip(text, MAX_WORDS["threat"]), "square": sq, "move": moves[0].uci()}
    if swing >= THREAT_SWING:
        after = nb.copy(stack=False)
        after.push(moves[0])
        tgts = [t for t in after.attacks(moves[0].to_square) if after.color_at(t) == me and after.piece_type_at(t) != chess.KING
                and (not _defended(after, t, me) or VAL[after.piece_type_at(t)] > VAL[after.piece_type_at(moves[0].to_square)])]
        grab = victim_type(nb, moves[0]) if nb.is_capture(moves[0]) else None
        t = max(tgts, key=lambda s: VAL[after.piece_type_at(s)]) if tgts else None
        hit = f"{NAME[after.piece_type_at(t)]} on {chess.square_name(t)}" if t is not None else None
        nxt = next((i for i in range(2, min(len(moves), THREAT_CAP), 2) if end_board(nb, moves[:i]).is_capture(moves[i])), None)
        if grab:
            text = f"{first} grabs your {NAME[grab]}" + (f" and hits your {hit}" if hit else (" with check" if after.is_check() else ""))
        elif after.is_check():
            text = f"{first} with check" + (f" hits your {hit}" if hit else " is strong")
        elif hit:
            text = f"{first} attacks your {hit}"
        elif nxt is not None:
            text = f"{first} then {move_text(nb, moves, nxt, me)} is strong"
        else:
            text = f"{first} is a strong threat"
        return {"san": nb.san(moves[0]), "text": text, "move": moves[0].uci(),
                "square": chess.square_name(t if t is not None else moves[0].to_square)}
    return {"san": None, "text": None}


def describe_refutation(board: chess.Board, played: chess.Move, played_san: str, after_res: dict | None,
                        best_net: dict[int, int], best_cp: int) -> str | None:
    """Why the played move fails, from Stockfish's best reply to it and the material along that line."""
    me = board.turn
    after = board.copy(stack=False)
    after.push(played)
    p = played_san.rstrip("?!")
    if after.is_stalemate():
        return f"{p}? stalemate — only a draw"
    if after.is_game_over() or not after_res:
        return None
    reply_moves = to_moves(after, after_res.get("pv") or [])
    if not reply_moves:
        return None
    reply = PREFIX + after.san(reply_moves[0])
    opp_cp = score_cp(after_res)
    if opp_cp >= MATE - 1000:
        n = MATE - opp_cp
        return f"{p}? allows {reply} mate" if n == 1 else f"{p}? allows mate in {n}: {reply}!"
    line = [played] + reply_moves
    net, idx = line_material(board, line, me, LINE_CAP + 1)
    got = net_value(net)
    best_net_value = net_value(best_net)
    after_cp = -opp_cp
    opp_promos = [f for c, f, _pt in promotions(board, line, idx) if c != me]
    if opp_promos and got > -3:
        return f"{p}? {reply}! and the {opp_promos[0]}-pawn queens"
    if best_cp >= MATE - 1000 and got > -3:
        return f"{p} misses mate in {MATE - best_cp}; {reply} escapes"
    if best_net_value >= 2 and best_net_value >= -2 * got and after_cp < best_cp - 150 and after_cp >= -100:
        miss = material_phrase(best_net)
        if got < 0:
            lost = material_phrase({pt: -n for pt, n in net.items()}, yours=True) or "material"
            text = f"{p} misses winning {miss}; {reply} even wins {lost}"
            return text if words(text) <= MAX_WORDS["why_not"] else f"{p} misses winning {miss}; {reply}!"
        return f"{p} misses winning {miss}; {reply} holds"
    if got <= -1 and best_net_value - got >= 1:
        lost = material_phrase({pt: -n for pt, n in net.items()}, yours=True) or "material"
        k = key_capture(board, line, not me, {pt: -n for pt, n in net.items()}, idx)
        if k is None or k == 1:
            text = f"{p}? {reply}! wins {lost}"
        else:
            text = f"{p}? {reply}! then {move_text(board, line, k, me)} — you lose {lost}"
        return clip(text, MAX_WORDS["why_not"])
    if best_cp >= MATE - 1000:
        return f"{p} misses mate in {MATE - best_cp}; {reply} escapes"
    promo = promotion_in(after, reply_moves, not me)
    if promo:
        return f"{p}? {reply}! and the {promo}-pawn queens"
    return f"{p}? {reply}! and {fmt(best_cp)} drops to {fmt(after_cp)}"


def promotion_in(board: chess.Board, moves: list[chess.Move], color: chess.Color, plies: int = 16) -> str | None:
    """File of the first pawn of `color` that promotes along the line, if any."""
    b = board.copy(stack=False)
    for mv in moves[:plies]:
        if mv.promotion and b.turn == color:
            return chess.square_name(mv.from_square)[0]
        b.push(mv)
    return None


def describe_outcome(best_cp: int, net: dict[int, int], promo_file: str | None = None) -> str:
    if best_cp >= MATE - 1000:
        return f"mate in {MATE - best_cp}"
    if best_cp <= -(MATE - 1000):
        return f"longest defence vs mate in {MATE + best_cp}"
    phrase = material_phrase(net)
    e = fmt(best_cp)
    if promo_file:
        return f"queens the {promo_file}-pawn, {e}"
    if phrase:
        return f"wins {phrase}, {e}"
    if best_cp >= 300:
        return f"keeps a winning {e}"
    if best_cp >= 100:
        return f"keeps an edge, {e}"
    if best_cp > -100:
        return f"holds the balance, {e}"
    if best_cp > -300:
        return f"limits the damage, {e}"
    return f"best defence, still {e}"


def describe_piece(board: chess.Board, mv: chess.Move) -> str:
    pt = board.piece_type_at(mv.from_square)
    if pt == chess.KING:
        return "Move your king"
    if pt == chess.PAWN:
        return f"Push your {chess.square_name(mv.from_square)[0]}-pawn" if not board.is_capture(mv) else \
            f"Use your {chess.square_name(mv.from_square)[0]}-pawn"
    return f"Use your {NAME[pt]} on {chess.square_name(mv.from_square)}"


def rule_idea(board: chess.Board, pv: list[chess.Move], best_cp: int, net: dict[int, int], idx: int,
              themes: list[str], threat: dict) -> str:
    me = board.turn
    e = fmt(best_cp)
    follow = " ".join(move_text(board, pv, i, me) for i in range(1, min(3, len(pv))))
    if best_cp >= MATE - 1000:
        n = MATE - best_cp
        if n == 1:
            return "mate on the spot"
        return f"forces mate in {n}" + (f" after {follow}" if follow else "")
    phrase = material_phrase(net)
    own_promos = [f for c, f, _pt in promotions(board, pv, idx) if c == me]
    if own_promos and not phrase:
        return f"the {own_promos[0]}-pawn runs through and queens"
    if phrase:
        k = key_capture(board, pv, me, net, idx)
        vt = victim_type(board, pv[0])
        if k == 0 and vt and len(net) == 1 and net.get(vt) == 1:
            victim = NAME[vt]
            return f"grabs the free {victim}" if "Hanging piece" in themes else f"takes the {victim} and keeps it"
        if k is not None and 1 <= k <= 4:
            line = " ".join(move_text(board, pv, i, me) for i in range(1, k + 1))
            if words(line) <= 4:
                return f"wins {phrase} after {line}"
        return f"wins {phrase}" + (f" after {follow}" if follow else "")
    if "Defend" in themes and threat.get("san"):
        return f"meets the {PREFIX}{threat['san']} threat, keeps {e}"
    if "Counterattack" in themes and threat.get("san"):
        return f"ignores {PREFIX}{threat['san']} and hits back, keeps {e}"
    if "King activity" in themes:
        return f"activates the king, keeps {e}"
    if "Trade into won endgame" in themes:
        return f"trades into a winning endgame, {e}"
    if "Promotion" in themes:
        return f"pushes for a new queen, {e}"
    return f"keeps {e}" + (f"; next {follow}" if follow else "")


def nudge(board: chess.Board, themes: list[str], threat: dict, best: chess.Move) -> str:
    me = board.turn
    opp = side_name(not me)
    pt = board.piece_type_at(best.from_square)
    tactical = {"Fork", "Pin", "Skewer", "Hanging piece", "Discovered attack", "Remove the defender", "Deflection", "Counterattack"}
    if threat.get("text") == "You are in check" and not (tactical & set(themes) or themes[0].startswith("Mate")):
        return "You're in check — which reply keeps the most?"
    if "Counterattack" in themes:
        return f"{opp} has a threat — can you hit back harder?"
    if "Defend" in themes or (threat.get("san") and not any(t.startswith("Mate") for t in themes)
                              and not {"Fork", "Pin", "Skewer", "Hanging piece", "Discovered attack"} & set(themes)):
        if threat.get("mate"):
            return f"What is {opp} threatening against your king?"
        sq = threat.get("square")
        return f"What is {opp} threatening on {sq}?" if sq else f"What is {opp} threatening?"
    t = themes[0] if themes else "Quiet move"
    if t.startswith("Mate"):
        return "Look at every check — is there a mate?" if board.gives_check(best) else "Is the enemy king boxed in? Look for mate."
    return {
        "Back rank": "Is the enemy back rank safe?",
        "Fork": f"Can your {NAME[pt]} attack two things at once?",
        "Pin": "Which enemy pieces stand on one line?",
        "Skewer": "Which enemy pieces stand on one line?",
        "Discovered attack": "What opens up if one of your pieces moves?",
        "Remove the defender": "Who defends the piece you want? Remove it.",
        "Deflection": "Can you lure a defender away?",
        "Hanging piece": "Is anything undefended?",
        "Promotion": "Can a pawn reach the last rank?",
        "King activity": "Can your king help?",
        "Trade into won endgame": "Which trade leaves you a won endgame?",
        "Win material": "Which capture actually wins material?" if board.is_capture(best) else "Which move wins material by force?",
        "Forcing check": "Which check helps you most?",
    }.get(t, f"What does {opp} want to play next?")


# ---------------------------------------------------------------- LLM clause (intuition only, never its evaluation)

PIECE_RE = r"(?:king|queen|rook|bishop|knight|pawn)"
SQ = r"[a-h][1-8]"
EVAL_WORDS = re.compile(
    r"advantage|winning|winnable|decisive|equal|material|\bup\b|\bdown\b|draw|los[ei]|losing|\d+\.\d|evaluat|"
    r"consolidat|edge|similar|pawns? ahead|better|worse|best|most |resilient|accurate|precise|strong move|tempo", re.I)
BAD_TEXT = re.compile(rf"\b{SQ}-{SQ}\b|\btakes\b|PIECE_|SQUARE_|<|>")
STOP_END = {"the", "a", "an", "and", "or", "to", "of", "on", "in", "with", "for", "into", "at", "by", "from", "toward",
            "towards", "its", "his", "their", "your", "while", "where", "which", "that", "as", "it", "against", "around",
            "behind", "across", "through", "near", "along", "over", "under", "onto", "after", "than", "about", "immediate",
            "this", "these", "those", "both", "more", "very"}
CUTS = (" and ", ", ", "; ", " while ", " where ", " which ", " that ", " so ", " because ", " as ", " but ", " — ", " - ", " before ")
TRIVIAL_VERBS = {"capturing", "taking", "recapturing", "moving", "playing", "checking", "giving", "delivering", "making",
                 "maintaining", "keeping", "retaining", "preserving", "continuing", "allowing", "eliminating", "winning"}
VAGUE = re.compile(r"\b(?:strong|good|ideal|excellent|dominant|key|important|better|safer|optimal|active|natural|useful|"
                   r"powerful|more active|great)\s+(?:(?:central|light|dark)\s+)?(?:square|position|post|outpost|diagonal|spot)\b", re.I)
SECTION_RE = re.compile(r"^(ANALYSIS|BEST_MOVE|CRITICAL_LINE|PROMISING_MOVES|EVALUATION):[ \t]*", re.M)
COLOR_PIECE = re.compile(rf"\b(?:the\s+)?(white|black)\s+({PIECE_RE})(?:\s+on)?\s+({SQ})\b", re.I)
PIECE_SYM = {"king": chess.KING, "queen": chess.QUEEN, "rook": chess.ROOK, "bishop": chess.BISHOP, "knight": chess.KNIGHT, "pawn": chess.PAWN}


def split_sections(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    parts = SECTION_RE.split(text or "")
    if parts[0].strip():
        out["analysis"] = parts[0].strip()
    for key, body in zip(parts[1::2], parts[2::2]):
        out[key.lower()] = body.strip()
    return out


def _move_patterns(board: chess.Board, uci: str, san: str) -> list[str]:
    fr, to = uci[:2], uci[2:4]
    core = re.escape(san.rstrip("+#"))
    num = r"(?:\d+\.(?:\.\.)?\s*)?"
    return [
        rf"{num}(?:white|black)\s+{PIECE_RE}\s+{fr}(?:-|\s+takes\s+(?:(?:white|black)\s+)?(?:{PIECE_RE}\s+)?){to}(?:=?[QRBN])?[+#]?",
        rf"(?<![\w.]){num}{core}[+#]?(?![\w])",
    ]


def _grounded(clause: str, boards: list[chess.Board]) -> bool:
    """Every 'white/black <piece> on <sq>' the clause mentions must be true on the board (before or after the move)."""
    for m in COLOR_PIECE.finditer(clause):
        color = chess.WHITE if m.group(1).lower() == "white" else chess.BLACK
        pt = PIECE_SYM[m.group(2).lower()]
        sq = chess.parse_square(m.group(3))
        if not any(b.piece_at(sq) == chess.Piece(pt, color) for b in boards):
            return False
    return True


def trim_clause(clause: str, limit: int = MAX_WORDS["llm_clause"]) -> str | None:
    c = " " + clause.strip().rstrip(".") + " "
    cut = len(c)
    for sep in CUTS:
        i = c.find(sep, 1)
        if 0 < i < cut:
            cut = i
    c = c[:cut].strip()
    c = COLOR_PIECE.sub(lambda m: (m.group(0)[:4] if m.group(0).lower().startswith("the ") else "") + f"{m.group(2).lower()} on {m.group(3)}", c)
    c = re.sub(r"\b(?:white|black)\s+", "", c, flags=re.I)
    c = re.sub(r"\bthe opponent's\b", "the enemy", c, flags=re.I)
    c = re.sub(r"\bthe player's\b", "your", c, flags=re.I)
    c = re.sub(r"\bthe the\b", "the", c)
    w = c.split()[:limit]
    while w and w[-1].lower().strip(",.") in STOP_END:
        w.pop()
    if len(w) < 2:
        return None
    out = " ".join(w).rstrip(",;:")
    return out[0].upper() + out[1:]


def extract_llm_idea(text: str, board: chess.Board, best_uci: str, best_san: str) -> str | None:
    """The participial clause right after the best move's mention ('…Ke6, activating the king toward…'),
    trimmed to a few words; None if absent, ungrounded, or making evaluation/material claims."""
    if not text or not best_uci or not best_san:
        return None
    try:
        after = board.copy(stack=False)
        after.push_uci(best_uci)
    except ValueError:
        return None
    clause_re = r"\s*[,;:]\s*(?:which\s+|thereby\s+)?(?P<clause>[^.;:]+?)(?:\.(?=\s|$)|;|:|$)"
    candidates = []
    for pat in _move_patterns(board, best_uci, best_san):
        for m in re.finditer(pat + clause_re, text, re.I):
            ctx = text[max(0, m.start() - 80):m.start()].lower()
            prio = 0 if re.search(r"best move|strongest|key move|correct move|best is|recommended|stockfish", ctx) else 1
            candidates.append((prio, m.start(), m.group("clause")))
    for _, _, raw in sorted(candidates):
        first = raw.strip().split()[0].lower() if raw.strip() else ""
        if not first.endswith("ing") or first in TRIVIAL_VERBS:
            continue
        if EVAL_WORDS.search(raw.split(",")[0]) or BAD_TEXT.search(raw.split(",")[0]):
            continue
        if not _grounded(raw, [board, after]):
            continue
        out = trim_clause(raw)
        if out:
            v = VAGUE.search(out)
            if v:  # drop the whole vague prepositional phrase ('… to a strong square')
                head = out[:v.start()]
                cut = max(head.rfind(f" {p} ") for p in ("on", "to", "in", "toward", "towards", "onto", "into"))
                out = head[:cut] if cut > 0 else head
            out = re.sub(r"\s+(?:to|on|onto)\s+an?\s+square\b", "", out)
            w = out.split()
            while w and w[-1].lower() in STOP_END:
                w.pop()
            out = " ".join(w)
        if out and (words(out) >= 4 or re.search(rf"\b{SQ}\b", out)) and not EVAL_WORDS.search(out) and not BAD_TEXT.search(out):
            return out
    return None


def load_llm(guided_path: Path | None, unguided_path: Path | None) -> tuple[dict, dict]:
    guided = {r["id"]: r for r in read_jsonl(guided_path) if r.get("id")} if guided_path else {}
    unguided = {r["id"]: r for r in read_jsonl(unguided_path) if r.get("id")} if unguided_path else {}
    return guided, unguided


def llm_idea_for(rec: dict, guided: dict | None, unguided: dict | None) -> tuple[str | None, str | None]:
    """(clause or None, llm_match). Only an LLM that explained Stockfish's exact best move may contribute."""
    board = chess.Board(rec["fen"])
    best_uci, best_san = rec.get("best_uci"), rec.get("best_san")
    if guided and not guided.get("error"):
        match = guided.get("match") or "none"
        if match != "exact":
            return None, match
        secs = guided.get("sections_san") or guided.get("sections") or split_sections(guided.get("text", ""))
        for key in ("analysis", "best_move", "critical_line", "promising_moves"):
            idea = extract_llm_idea(secs.get(key) or "", board, best_uci, best_san)
            if idea:
                return idea, match
        return None, match
    if unguided and not unguided.get("error") and unguided.get("text"):
        if unguided.get("best_move_uci") != best_uci:
            return None, "unguided"
        secs = split_sections(unguided["text"])
        return extract_llm_idea(secs.get("analysis") or unguided["text"], board, best_uci, best_san), "unguided"
    return None, None


# ---------------------------------------------------------------- assemble one hint


CONCRETE_THEMES = {"Fork", "Pin", "Skewer", "Discovered attack", "Hanging piece", "Remove the defender", "Deflection",
                   "Promotion", "Back rank", "Win material"}


def build_hint(rec: dict, facts: dict, llm: tuple[str | None, str | None] = (None, None)) -> dict:
    """Pure: record + engine facts {null, after, best} (+ optional LLM clause) -> hint record."""
    board = chess.Board(rec["fen"])
    me = board.turn
    best_res = facts.get("best") or {}
    depth = best_res.get("depth")
    best_mv = chess.Move.from_uci(rec["best_uci"]) if rec.get("best_uci") else None
    pv = to_moves(board, best_res.get("pv") or [])
    if best_mv and (not pv or pv[0] != best_mv):
        pv = [best_mv] + to_moves(end_board(board, [best_mv]), (best_res.get("pv") or [])[1:]) if best_mv in board.legal_moves else pv
    best_cp = score_cp(best_res) if best_res else 0
    best_mv = best_mv or (pv[0] if pv else None)
    threat = describe_threat(board, facts.get("null"), best_cp)
    net, idx = line_material(board, pv, me)
    own_promos = [f for c, f, _pt in promotions(board, pv, idx) if c == me]
    themes = detect_themes(board, pv, best_cp, threat, rec.get("phase") or "")
    idea_llm, llm_match = llm
    # the LLM's clause is intuition for quiet/defensive moves; concrete tactics and won material use the facts
    concrete = best_cp >= MATE - 1000 or bool(own_promos) or bool(CONCRETE_THEMES & set(themes))
    if idea_llm and not concrete:
        idea, src = idea_llm, "llm"
        if "Defend" in themes and threat.get("san"):
            extra = f"{idea}, meets {PREFIX}{threat['san']}"
            idea = extra if words(extra) <= MAX_WORDS["idea"] else idea
    else:
        idea, src = rule_idea(board, pv, best_cp, net, idx, themes, threat), "rules"
    why = None
    if rec.get("played_uci"):
        played = chess.Move.from_uci(rec["played_uci"])
        if played in board.legal_moves:
            why = describe_refutation(board, played, rec.get("played_san") or board.san(played), facts.get("after"),
                                      net, best_cp)
    return {
        "id": rec["id"],
        "threat": {"san": threat.get("san"), "text": clip(threat.get("text"), MAX_WORDS["threat"])},
        "themes": themes,
        "piece": describe_piece(board, best_mv) if best_mv else None,
        "answer": {"san": rec.get("best_san") or (board.san(best_mv) if best_mv else None), "idea": clip(idea, MAX_WORDS["idea"])},
        "why_not": clip(why, MAX_WORDS["why_not"]),
        "outcome": clip(describe_outcome(best_cp, net, own_promos[0] if own_promos else None), MAX_WORDS["outcome"]),
        "nudge": clip(nudge(board, themes, threat, best_mv), MAX_WORDS["nudge"]) if best_mv else None,
        "source": {"idea": src, "llm_match": llm_match},
        "best_uci": best_mv.uci() if best_mv else None,
        "pv_san": sans(board, pv),
        "depth": depth if type(depth) is int else None,
    }


# ---------------------------------------------------------------- engine work (parallel, cached)


def _key(kind: str, fen: str, move: str | None, depth: int) -> str:
    return hashlib.sha1(f"{kind}|{fen}|{move or ''}|{depth}".encode()).hexdigest()[:24]


def analyse(engine: chess.engine.SimpleEngine, board: chess.Board, depth: int, root: chess.Move | None = None) -> dict:
    if board.is_game_over():
        return {"cp": None, "mate": 0, "pv": []} if board.is_checkmate() else {"cp": 0, "mate": None, "pv": []}
    info = engine.analyse(board, chess.engine.Limit(depth=depth), root_moves=[root] if root else None, game=object())
    sc = info["score"].relative
    return {"cp": sc.score(), "mate": sc.mate(), "pv": [m.uci() for m in info.get("pv", [])[:16]], "depth": info.get("depth")}


def position_facts(engine, rec: dict, depth: int, cache_dir: Path | None) -> dict:
    board = chess.Board(rec["fen"])
    jobs = {"null": (null_board(board), None)}
    if rec.get("played_uci"):
        pm = chess.Move.from_uci(rec["played_uci"])
        if pm in board.legal_moves:
            jobs["after"] = (end_board(board, [pm]), None)
    if rec.get("best_uci"):
        bm = chess.Move.from_uci(rec["best_uci"])
        jobs["best"] = (board, bm if bm in board.legal_moves else None)
    else:
        jobs["best"] = (board, None)
    out = {}
    for kind, (b, root) in jobs.items():
        if b is None:
            out[kind] = None
            continue
        path = cache_dir / f"{_key(kind, b.fen(), root.uci() if root else None, depth)}.json" if cache_dir else None
        if path and path.exists():
            out[kind] = json.loads(path.read_text())
            continue
        res = analyse(engine, b, depth, root)
        if path:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(res))
            tmp.replace(path)
        out[kind] = res
    return out


def collect_facts(records: list[dict], depth: int, workers: int, engine_path: str, cache_dir: Path, log=print) -> dict:
    cache_dir.mkdir(parents=True, exist_ok=True)
    q: queue.Queue = queue.Queue()
    for r in records:
        q.put(r)
    facts: dict[str, dict] = {}
    errors: list[str] = []
    lock = threading.Lock()
    t0 = time.perf_counter()

    def worker():
        engine = None
        try:
            while True:
                try:
                    r = q.get_nowait()
                except queue.Empty:
                    return
                try:
                    if engine is None:
                        engine = chess.engine.SimpleEngine.popen_uci(engine_path)
                        engine.configure({"Threads": 1, "Hash": 64})
                    f = position_facts(engine, r, depth, cache_dir)
                except Exception as e:  # noqa: BLE001 - one bad position must not kill the run
                    errors.append(f"{r.get('id')}: {e!r}")
                    continue
                with lock:
                    facts[r["id"]] = f
                    n = len(facts)
                    if n % 50 == 0 or n == len(records):
                        log(f"  hints: {n}/{len(records)} positions  {time.perf_counter() - t0:.1f}s")
        finally:
            if engine is not None:
                engine.quit()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, min(workers, len(records))))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for e in errors[:10]:
        log(f"  error: {e}")
    return facts


def generate_hints(records: list[dict], output: Path | None = None, depth: int = 18, workers: int = 8,
                   engine_path: str | None = None, cache_dir: Path = Path("work/hints_cache"),
                   guided_path: Path | None = Path("work/queen_guided.jsonl"),
                   unguided_path: Path | None = Path("work/queen_outputs.jsonl"), log=print) -> list[dict]:
    """Engine facts (cached) + optional LLM clause -> hint records; written as JSONL when `output` is given."""
    engine_path = find_stockfish(engine_path)
    facts = collect_facts(records, depth, workers, engine_path, Path(cache_dir), log)
    guided, unguided = load_llm(guided_path, unguided_path)
    out = []
    for r in records:
        f = facts.get(r["id"])
        if f is None:
            continue
        try:
            llm = llm_idea_for(r, guided.get(r["id"]), unguided.get(r["id"]))
            out.append(build_hint(r, f, llm))
        except Exception as e:  # noqa: BLE001
            log(f"  error building hint {r['id']}: {e!r}")
    if output:
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        tmp = output.with_suffix(".tmp")
        with open(tmp, "w") as fh:
            for h in out:
                fh.write(json.dumps(h, ensure_ascii=False, separators=(",", ":")) + "\n")
        tmp.replace(output)
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", default="work/critical_positions.jsonl")
    ap.add_argument("--output", default="work/hints.jsonl")
    ap.add_argument("--depth", type=int, default=18)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--engine", default=None)
    ap.add_argument("--cache", default="work/hints_cache")
    ap.add_argument("--guided", default="work/queen_guided.jsonl")
    ap.add_argument("--unguided", default="work/queen_outputs.jsonl")
    a = ap.parse_args(argv)
    records = read_jsonl(Path(a.input))
    if not records:
        sys.exit(f"no records in {a.input}")
    t0 = time.perf_counter()
    hints = generate_hints(records, Path(a.output), a.depth, a.workers, a.engine, Path(a.cache),
                           Path(a.guided), Path(a.unguided))
    print(f"wrote {len(hints)}/{len(records)} hints to {a.output} in {time.perf_counter() - t0:.1f}s")


if __name__ == "__main__":
    main()
