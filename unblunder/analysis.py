"""Turn cached engine evals into per-move judgements: win%, classification, phase, tags."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import chess

from .engine import MATE
from .games import GameRecord

THRESHOLDS = (10.0, 20.0, 30.0)  # win% drop for inaccuracy / mistake / blunder
PIECE_VALUES = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}
MATE_LIKE = MATE - 1000  # |cp| above this is a forced mate


def winp(cp: int) -> float:
    """White-POV win% from a centipawn eval (lichess model); forced mates are 0 / 100."""
    if cp >= MATE_LIKE:
        return 100.0
    if cp <= -MATE_LIKE:
        return 0.0
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * cp)) - 1)


def classify(drop: float, thresholds=THRESHOLDS) -> str | None:
    inacc, mistake, blunder = thresholds
    if drop >= blunder:
        return "blunder"
    if drop >= mistake:
        return "mistake"
    if drop >= inacc:
        return "inaccuracy"
    return None


def fmt_eval(cp: int, pov: chess.Color = chess.WHITE) -> str:
    """'+1.25' / '-0.40' / '#3' / '#-2' from the given side's point of view."""
    v = cp if pov == chess.WHITE else -cp
    if abs(v) >= MATE_LIKE:
        n = MATE - abs(v)
        return f"#{n}" if v > 0 else f"#-{n}"
    return f"{v / 100:+.2f}"


def phase(board: chess.Board) -> str:
    """Endgame by material (<= 6 queens/rooks/minors left), else opening through move 12, else middlegame."""
    pieces = sum(len(board.pieces(pt, c)) for pt in (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN) for c in chess.COLORS)
    if pieces <= 6:
        return "endgame"
    return "opening" if board.fullmove_number <= 12 else "middlegame"


def material(board: chess.Board, color: chess.Color) -> int:
    """Material balance from `color`'s point of view, in pawns."""
    return sum(v * (len(board.pieces(pt, color)) - len(board.pieces(pt, not color))) for pt, v in PIECE_VALUES.items())


def material_change(board: chess.Board, move: chess.Move, line: list[chess.Move], plies: int) -> int:
    """Mover's material change after `move` plus the first `plies` moves of the best reply line."""
    color = board.turn
    before = material(board, color)
    b = board.copy(stack=False)
    b.push(move)
    for m in line[:plies]:
        if m not in b.legal_moves:
            break
        b.push(m)
    return material(b, color) - before


@dataclass
class MoveEval:
    ply: int  # index of the position before the move (0 = initial position)
    color: chess.Color
    is_player: bool
    san: str
    uci: str
    fen: str  # position before the move
    cp_before: int  # white POV
    cp_after: int
    wp_before: float  # mover POV
    wp_after: float
    drop: float
    cls: str | None
    phase: str
    best_uci: str | None
    best_san: str | None
    pv_san: list[str]
    clock_before: float | None  # mover's remaining seconds when the move started
    time_spent: float | None
    tags: list[str] = field(default_factory=list)

    @property
    def move_number(self) -> int:
        return self.ply // 2 + 1


@dataclass
class GameAnalysis:
    game: GameRecord
    fens: list[str]  # every position, fens[i] = before move i
    moves: list[MoveEval]
    player_wp: list[float]  # player-POV win% of every position

    @property
    def player_moves(self) -> list[MoveEval]:
        return [m for m in self.moves if m.is_player]


def _san_line(board: chess.Board, ucis: list[str]) -> tuple[list[chess.Move], list[str]]:
    b = board.copy(stack=False)
    moves, sans = [], []
    for u in ucis:
        m = chess.Move.from_uci(u)
        if m not in b.legal_moves:
            break
        sans.append(b.san(m))
        moves.append(m)
        b.push(m)
    return moves, sans


def analyze_game(game: GameRecord, review: dict, thresholds=THRESHOLDS) -> GameAnalysis:
    moves, clocks = game.moves_and_clocks
    evals, pvs = review["evals"], review["pvs"]
    if len(evals) != len(moves) + 1:
        raise ValueError(f"review of {game.uuid} does not match its PGN")
    base, inc = game.base_inc
    player = chess.WHITE if game.color == "white" else chess.BLACK
    board = chess.Board(game.initial_fen)
    fens, out = [], []
    last_clock = {chess.WHITE: base, chess.BLACK: base}
    for i, move in enumerate(moves):
        fens.append(board.fen())
        mover = board.turn
        sign = 1 if mover == chess.WHITE else -1
        wb, wa = winp(sign * evals[i]), winp(sign * evals[i + 1])
        best_moves, best_sans = _san_line(board, pvs[i])
        best = best_moves[0] if best_moves else None
        drop = 0.0 if move == best else max(0.0, wb - wa)
        clock_before = last_clock[mover]
        spent = None
        if clocks[i] is not None and clock_before is not None:
            spent = max(0.0, clock_before - clocks[i] + inc)
            last_clock[mover] = clocks[i]
        me = MoveEval(
            ply=i, color=mover, is_player=mover == player, san=board.san(move), uci=move.uci(), fen=fens[-1],
            cp_before=evals[i], cp_after=evals[i + 1], wp_before=wb, wp_after=wa, drop=drop,
            cls=classify(drop, thresholds), phase=phase(board), best_uci=best.uci() if best else None,
            best_san=best_sans[0] if best_sans else None, pv_san=best_sans, clock_before=clock_before, time_spent=spent,
        )
        me.tags = _tags(board, move, me, out[-1] if out else None, pvs[i + 1], base, thresholds)
        out.append(me)
        board.push(move)
    fens.append(board.fen())
    pw = [winp(cp if player == chess.WHITE else -cp) for cp in evals]
    return GameAnalysis(game, fens, out, pw)


def _tags(board, move, me: MoveEval, prev: MoveEval | None, pv_after: list[str], base, thresholds) -> list[str]:
    if me.cls not in ("mistake", "blunder"):
        return [me.phase]
    tags = [me.phase]
    after = board.copy(stack=False)
    after.push(move)
    reply_line, _ = _san_line(after, pv_after)
    if material_change(board, move, reply_line, 2) <= -2:
        tags.append("hung_piece")
    elif material_change(board, move, reply_line, 4) <= -2:
        tags.append("allowed_tactic")
    if prev is not None and prev.drop >= thresholds[1]:
        tags.append("missed_tactic")  # opponent just erred and this move failed to punish it
    sign = 1 if me.color == chess.WHITE else -1
    if sign * me.cp_before >= MATE_LIKE and sign * me.cp_after < MATE_LIKE:
        tags.append("missed_mate")
    if sign * me.cp_after <= -MATE_LIKE and sign * me.cp_before > -MATE_LIKE:
        tags.append("allowed_mate")
    if base and me.clock_before is not None:
        if me.clock_before < 0.1 * base:
            tags.append("time_trouble")
        elif me.time_spent is not None and me.time_spent < 5 and me.clock_before > 0.3 * base:
            tags.append("hasty")
    return tags
