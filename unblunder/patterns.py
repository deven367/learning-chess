"""Recurring patterns: the tactical motifs the player keeps MISSING or ALLOWING, what they cost, whether that is
improving, and how to practise each one on chess.com.

For every player move classified at least `min_class` (default: mistake) in the reviewed games:

* MISSED  = motifs in Stockfish's best line from the position before the move (what you should have played).
            Source: the review cache's PV for that position (work/review/<uuid>.json `pvs[ply]`, depth 13).
* ALLOWED = motifs in the opponent's refutation of the move actually played (`pvs[ply + 1]`), executed by the
            opponent, plus "hung a piece", "walked into mate" and "missed opponent's threat".
* context = time trouble, hasty, phase, conversion failure, endgame type (not tactics; for context only).

Every label is a documented rule below. Precision comes first: a motif is only recorded when the line actually
pays off (the executing side nets >= 2 pawns of material within 8 plies, measured at a quiet point, or mates)
AND the motif's own follow-through happens in the line (e.g. a forked piece is really captured). Errors with no
rule firing are counted as "unclassified", never guessed.

Line motifs (executor = you on the best line, the opponent on the refutation; the executor's first three moves,
plies 0/2/4, are inspected; "captured later" = the executor captures that very piece, followed through the line):
  fork                 a non-king piece moves where it attacks >= 2 targets (hints.fork_targets: the king, a piece
                       worth more, or an undefended minor/major) and a non-king target is captured later while the
                       forking piece still stands there attacking it.
                       Variant: '<piece> fork', 'royal' when the king is one of the targets.
  pin                  a slider move that lines up two enemy pieces (hints.ray_kind == Pin: front piece not a pawn,
                       back piece the king = absolute, or a rook/queen worth more = relative) and one of them is
                       captured later; or a move attacking a piece already pinned to its king that is captured later.
  skewer               a slider move with ray_kind == Skewer (front = king, or front worth more than a >= minor
                       behind it) and one of the two pieces is captured later.
  discovered_attack    moving a piece uncovers a slider attack (hints.discovered_targets) on the king (discovered
                       check) or on a piece that is captured later.
  double_check         the move gives check with two pieces.
  removal_of_defender  the executor captures a piece X; a minor/major Y that X defended is captured later on the
                       square X guarded (it did not move off and trade) and is undefended at that moment (plies 0/2 only).
  deflection           a sacrifice (the moved piece is worth more than what it took) on square s; the opponent
                       captures on s with a non-king piece D; the executor's next move goes to another square
                       (not s: that would be a mere recapture) that D covered before and no longer covers, with a
                       capture or check, landing on an undefended square or mating.
  attraction           a sacrifice on s, the enemy KING takes on s, the executor's next move is check.
  overloaded_piece     a non-sacrificial capture on s, the defender D recaptures on s, and the executor then captures an
                       undefended minor/major on another square that D was also guarding.
  trapped_piece        after the move an enemy minor/major (not pinned) is attacked, is lost where it stands (a cheaper
                       attacker or no defender), was not lost before the move, has no safe square to go to (every move
                       of it lands on a losing square, unless it captures something worth as much), and is captured later.
  promotion            the executor promotes a pawn within the first 8 plies of the line.
  back_rank_mate       the line ends in mate by a rook/queen on the mated king's back rank (hints.back_rank_mate).

MISSED-only rules (best line from the position before your move):
  mate_in_1 / mate_in_2 / mate_in_3plus   the eval before the move was a forced mate for you (cached mate score)
                       and the move played lost it (it is a mistake, so the win chance dropped).
  hanging_piece        the best move captures an enemy minor/major with no defenders (not a recapture).
  missed_recapture     the opponent had just captured on s, the best move recaptures on s, you played something else.
  winning_exchange     the best move captures a defended piece worth more than the capturing piece (only when no
                       more specific motif applies).
  zwischenzug          the opponent had just captured on s and you recaptured at once; the best move was a check or
                       capture elsewhere, the best line recaptures on s within your next two moves, and it nets >= 2
                       pawns more than your line.
  defensive_resource   you were in check or under a threat (a piece of yours en prise, or the null-move threat below)
                       and Stockfish's move parries it (any check evasion; the en-prise piece moves to safety or ends
                       up defended; hints.defence_kind == Defend for a material null-move threat; a mate threat is met
                       by holding), held (>= -1.00) without winning material, while your move did not parry it (in
                       check: your evasion) and fell to <= -2.00, and the opponent did not simply execute the threat
                       (that is missed_threat, so the two never overlap).
                       NB: the review has one PV per position, so "the only move" is not verified.
ALLOWED-only rules (the opponent's refutation of your move):
  walked_into_mate     after your move the opponent has a forced mate (and you were not already being mated).
  hung_piece           the refutation's first move captures your minor/major that your move left en prise (attacked
                       by a cheaper piece or undefended), which it was not before your move.
  missed_threat        the threat was already there before your move (detail: '<piece> already en prise', 'mate threat'
                       or 'material threat'; the threatened move is kept as `threat_move`): either the captured minor/major was already en
                       prise before it (same piece, same square, capture legal with you to move skipped), or a null-move
                       search (Stockfish, `--threat-depth`, default 10, cached in work/patterns_cache/<uuid>.json by
                       ply and depth) shows the opponent mating in <= 3 or netting >= 2 pawns, and the refutation starts
                       with that same move (or it is mate and the threat was mate).
  zwischenzug          you captured on s; the opponent's reply is a check/capture elsewhere and the opponent recaptures
                       on s within its next two moves, netting >= 2 pawns.
Context: time_trouble (< 10% of the base clock), hasty (< 5 s spent with > 30% left), opening/middlegame/endgame
(analysis.phase), conversion_failure (win chance >= 80% before the move and <= 50% after), endgame_pawn/rook/minor/
queen/mixed (pieces on the board, endgame errors only), unclassified (no tactical label on either side).

Aggregation (one pattern = one motif; missed and allowed are counted separately and together):
  points_per_100   decisive-error attribution, same units as report.py's Top 5: for every game you did not win, its
                   decisive error (your worst mistake/blunder) carries 1 point for a loss / 0.5 for a draw to each of
                   its labels; per 100 reviewed games. Labels overlap: do not add them up.
  chance_per_100   sum of win chance lost (in game points: 100% = 1 point) over every occurrence, per 100 games.
  rank_score       points_per_100 + chance_per_100. Both are frequency x cost per occurrence, so the ranking rewards
                   patterns that are costly AND recurring; a one-off disaster cannot top it.
  trend            occurrences per 100 games in the last `window_days` (default 90) before the latest reviewed game
                   vs before that; a pooled Poisson z-test, |z| >= 1.64 -> 'worse' (more often) / 'better', else 'flat';
                   'n/a' with < 10 games on either side. monthly = count per 100 games of each month (volume-normalised).
  repeated         >= min_occ occurrences (default 8) in >= min_games distinct games (default 6) and >= 1 in the window.

Practice: PRACTICE maps each pattern to chess.com Custom Puzzles themes (status likely/removed/none; names reported
removed in Sept 2026 are never listed), a free lichess puzzle theme (lichess.org/training/<key>) and a habit; double-check
the chess.com names in Puzzles -> Custom Puzzles. Move links: chess.com's `?move=`
URL parameter is undocumented, so examples link the game and state the move number (the JSON also carries
`half_move_index` = the number of half-moves played before the error).
"""

from __future__ import annotations

import json
import math
import os
import queue
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import chess
import chess.engine

from . import hints as H
from .analysis import MATE_LIKE, analyze_game
from .engine import MATE, load_review
from .games import GameRecord, selection_fingerprint

SCHEMA_VERSION = 1
CLASSES = ("inaccuracy", "mistake", "blunder")
VAL = H.VAL
NAME = H.NAME
DECISIVE = 2  # pawns the executing side must net (or mate) before any line motif is recorded
LINE_CAP = H.LINE_CAP  # plies of a line used for material and follow-through
MOTIF_PLIES = (0, 2, 4)  # the executor's first three moves
HOLD_CP, LOSE_CP = -100, -200  # defensive_resource: the best move holds >= -1.00, the played move falls <= -2.00
THREAT_DEPTH = 10
MAX_ENGINE = 6000  # null-move searches per run (newest errors first); the rest stay static-only
WINDOW_DAYS = 90
Z_TREND = 1.64
HALF_LIFE_DAYS = 180  # example selection: win% lost x recency weight

# name, (missed, allowed) sides it can appear on
MOTIFS = {
    "mate_in_1": ("Mate in 1", "missed"),
    "mate_in_2": ("Mate in 2", "missed"),
    "mate_in_3plus": ("Mate in 3+", "missed"),
    "walked_into_mate": ("Walked into mate", "allowed"),
    "back_rank_mate": ("Back-rank mate", "both"),
    "hung_piece": ("Hung a piece", "allowed"),
    "missed_threat": ("Missed opponent's threat", "allowed"),
    "hanging_piece": ("Free (hanging) piece", "missed"),
    "missed_recapture": ("Missed recapture", "missed"),
    "winning_exchange": ("Capture up (win material)", "missed"),
    "fork": ("Fork", "both"),
    "pin": ("Pin", "both"),
    "skewer": ("Skewer", "both"),
    "discovered_attack": ("Discovered attack / check", "both"),
    "double_check": ("Double check", "both"),
    "removal_of_defender": ("Remove the defender", "both"),
    "deflection": ("Deflection", "both"),
    "attraction": ("Attraction (king lured)", "both"),
    "overloaded_piece": ("Overloaded piece", "both"),
    "trapped_piece": ("Trapped piece", "both"),
    "promotion": ("Promotion / passed pawn", "both"),
    "zwischenzug": ("Zwischenzug (in-between move)", "both"),
    "defensive_resource": ("Defensive resource", "missed"),
}
CONTEXT = {
    "time_trouble": "Time trouble (<10% clock)",
    "hasty": "Hasty (<5 s, >30% clock left)",
    "opening": "Opening (moves 1-12)",
    "middlegame": "Middlegame",
    "endgame": "Endgame",
    "conversion_failure": "Blown win (>=80% -> <=50%)",
    "endgame_pawn": "Pawn endgame",
    "endgame_rook": "Rook endgame",
    "endgame_minor": "Minor-piece endgame",
    "endgame_queen": "Queen endgame",
    "endgame_mixed": "Mixed endgame",
    "unclassified": "Unclassified (no tactical label)",
}
CHECKLIST = "Before every move: checks, captures, threats - for both sides."
# ---- practice mapping -------------------------------------------------------------------------------------------
# chess.com reworked its puzzle themes in Sept 2026 (support.chess.com/en/articles/8708983: "custom puzzles may
# temporarily have fewer themes available"). Members and a staff reply report these were REMOVED, so no pattern may
# list them as a chess.com theme (tests enforce it); where one was the natural fit, `removed` records it and the
# lichess theme is the free fallback. The remaining chess.com names are unconfirmed (the Custom Puzzles menu is
# client-rendered): status "likely" = not reported removed, so check them in the app.
# Lichess keys are lichess.org/training/<key> (free, no account); verified against lila's puzzleTheme.xml.
CHESSCOM_REMOVED = ("Defense", "Clearance", "Sacrifice", "Decoy", "Deflection", "Interference")
LICHESS_THEMES = frozenset((
    "advancedPawn attraction backRankMate capturingDefender clearance defensiveMove deflection discoveredAttack "
    "discoveredCheck doubleCheck endgame exposedKing fork hangingPiece interference intermezzo mateIn1 mateIn2 mateIn3 "
    "mateIn4 mateIn5 pin promotion quietMove sacrifice skewer trappedPiece xRayAttack zugzwang").split())
LICHESS_URL = "https://lichess.org/training/{}"
CHESSCOM_PRACTICE_URL = "https://www.chess.com/puzzles/learning"  # Puzzles -> Custom Puzzles
CHESSCOM_SINCE = "since Sep 2026"


def _practice(themes: list[str], lichess: str, missed: str, allowed: str, removed: tuple[str, ...] = ()) -> dict:
    """chess.com themes (names not reported removed) + status, the free lichess theme, and the two habits."""
    assert lichess in LICHESS_THEMES and not set(themes) & set(CHESSCOM_REMOVED), (themes, lichess)
    return {"chesscom": {"themes": themes, "status": "likely" if themes else "removed" if removed else "none",
                         "removed": list(removed)},
            "lichess": {"theme": lichess, "url": LICHESS_URL.format(lichess)}, "habits": (missed, allowed)}


# per pattern: chess.com themes / lichess theme / habit when you missed it / habit when you allowed it.
PRACTICE = {
    "fork": _practice(["Fork"], "fork", "Every move, look for one piece (knight, queen, pawn) that can hit two targets at once.",
                      "Before moving, check where enemy knights and the queen can jump: any square hitting two of yours?"),
    "pin": _practice(["Pin"], "pin", "Look for enemy pieces lined up with their king or queen and put a bishop/rook on that line.",
                     "Don't park a piece in front of your king or queen on an open line facing an enemy bishop/rook/queen."),
    "skewer": _practice(["Skewer"], "skewer", "When their king or queen stands in front of another piece on a line, check it from behind.",
                        "Keep your king and queen (or king and rook) off the same open line as enemy sliders."),
    "discovered_attack": _practice(["Discovered Attack"], "discoveredAttack",
                                   "Which of your pieces blocks your own rook/bishop/queen? Move it with a threat.",
                                   "Watch enemy pieces standing in front of their own sliders: their move can uncover an attack."),
    # lichess has a dedicated doubleCheck theme; chess.com has none of its own, Discovered Attack is the nearest
    "double_check": _practice(["Discovered Attack"], "doubleCheck",
                              "Look for a move that checks with two pieces: only a king move answers it.",
                              "When an enemy piece screens a slider aimed at your king, expect a double check."),
    # chess.com's only fit was Deflection (removed); lichess capturingDefender = "capture the defender" exactly
    "removal_of_defender": _practice([], "capturingDefender",
                                     "Ask who defends the piece you want, then capture or chase that defender first.",
                                     "Before trading, ask what the piece you give up was defending.", ("Deflection",)),
    "deflection": _practice([], "deflection", "Can a sacrifice drag a defender away from the square it guards?",
                            "Before taking a sacrificed piece, ask what your capturing piece stops guarding.", ("Deflection",)),
    "attraction": _practice(["Attraction"], "attraction", "Can a sacrifice pull the enemy king onto a square where you check it?",
                            "Before taking a sacrifice with your king, look at the checks that follow."),
    # an overloaded piece is exploited by deflection (chess.com's Deflection is gone); lichess has no overload theme
    "overloaded_piece": _practice([], "deflection", "Find an enemy piece guarding two things: take one, then the other.",
                                  "Don't let one piece guard two things; add a second defender.", ("Deflection",)),
    "trapped_piece": _practice(["Trapped Piece"], "trappedPiece", "Look for enemy pieces with no safe squares and attack them.",
                               "Before sending a piece deep (pawn grabs, rim squares), check its way back."),
    # lichess advancedPawn is the other candidate; promotion is the closer match to "pawn race / promote"
    "promotion": _practice(["Promotion", "Endgame"], "promotion", "Count the pawn race: push passed pawns with tempo.",
                           "Stop passed pawns early: blockade with a piece and count the race."),
    "zwischenzug": _practice(["Zwischenzug"], "intermezzo", "Before the automatic recapture, look for a check or bigger threat first.",
                             "Before you capture, check whether they have an in-between check instead of recapturing."),
    # chess.com's Defense theme was removed; lichess defensiveMove = "find the only move that saves the position"
    "defensive_resource": _practice([], "defensiveMove",
                                    "Under threat, list every defence (move, guard, block, counter-check) before giving up.",
                                    "Under threat, list every defence before giving up.", ("Defense",)),
    "missed_threat": _practice([], "defensiveMove", "After every enemy move, ask what it attacks now.",
                               "After every enemy move, ask what it attacks now; answer the threat before your own plan.",
                               ("Defense",)),
    "hung_piece": _practice(["Hanging Piece"], "hangingPiece", "Blunder check before you let go of the piece.",
                            "Blunder check before you let go: what can capture on the square you go to, and what did the piece guard?"),
    "hanging_piece": _practice(["Hanging Piece"], "hangingPiece",
                               "After every enemy move, scan for undefended enemy pieces and take free material.",
                               "Keep your pieces defended."),
    # a recapture is the same "take the loose piece" skill
    "missed_recapture": _practice(["Hanging Piece"], "hangingPiece",
                                  "After they capture, recapture first unless you have a check or a bigger threat.",
                                  "After they capture, recapture first."),
    # chess.com never had a "win material" theme. Lichess has `advantage` but it is not in the verified key list, so
    # hangingPiece (take what is loose / trade up) is the closest verified training theme.
    "winning_exchange": _practice([], "hangingPiece", "Look for captures where a cheaper piece takes a more valuable one.",
                                  "Don't leave pieces where a cheaper enemy piece can take them."),
    "mate_in_1": _practice(["Mate in 1"], "mateIn1", "Checks first: look at every check, every move. Is one of them mate?", ""),
    "mate_in_2": _practice(["Mate in 2"], "mateIn2",
                           "Checks first: look at every check and the replies to it. Is there a forced mate?", ""),
    "mate_in_3plus": _practice(["Mate in 3"], "mateIn3",
                               "When their king is short of squares, calculate the forcing checks to the end.", ""),
    # the skill is seeing the opponent's mating threat, so lichess defensiveMove (not a mate-in-N theme); on chess.com
    # solving Mate in 1/2 builds the pattern recognition
    "walked_into_mate": _practice(["Mate in 1", "Mate in 2"], "defensiveMove", "",
                                  "Before each move, list every enemy check after it, most of all near your king."),
    "back_rank_mate": _practice(["Back Rank Mate"], "backRankMate", "Is their back rank guarded? Look for rook/queen checks on it.",
                                "Give your king air (h3/g3, ...h6/...g6) once the back rank is weak."),
}
ENDGAME_PRACTICE = _practice(["Endgame"], "endgame", "Practise this endgame type with a drill or the Endgame puzzle theme.", "")


# ---------------------------------------------------------------- board helpers


class Step:
    __slots__ = ("before", "move", "after")

    def __init__(self, before: chess.Board, move: chess.Move, after: chess.Board):
        self.before, self.move, self.after = before, move, after


def walk(board: chess.Board, line: list[chess.Move]) -> list[Step]:
    out, b = [], board.copy(stack=False)
    for mv in line:
        before = b.copy(stack=False)
        b.push(mv)
        out.append(Step(before, mv, b.copy(stack=False)))
    return out


def cap_square(board: chess.Board, mv: chess.Move) -> int:
    """Square of the piece a capture removes (differs from to_square only for en passant)."""
    if board.is_en_passant(mv):
        return mv.to_square + (-8 if board.turn == chess.WHITE else 8)
    return mv.to_square


def captured_later(steps: list[Step], executor: chess.Color, start: int, sq: int, upto: int = LINE_CAP) -> int | None:
    """Follow the enemy piece standing on `sq` after steps[start] through the line (it may move); the ply at which
    the executor captures it, else None."""
    for j in range(start + 1, min(len(steps), upto)):
        st = steps[j]
        if st.before.turn == executor:
            if st.before.is_capture(st.move) and cap_square(st.before, st.move) == sq:
                return j
        elif st.move.from_square == sq:
            sq = st.move.to_square
    return None


def _min_attacker(board: chess.Board, color: chess.Color, sq: int) -> int | None:
    vals = [VAL[board.piece_type_at(a)] if board.piece_type_at(a) != chess.KING else 100 for a in board.attackers(color, sq)]
    return min(vals) if vals else None


def lost_on(board: chess.Board, sq: int, owner: chess.Color) -> bool:
    """Is `owner`'s piece on `sq` en prise: attacked by a cheaper piece, or attacked and undefended?
    (A king only counts as an attacker of undefended pieces.)"""
    pt = board.piece_type_at(sq)
    if pt is None:
        return False
    cheapest = _min_attacker(board, not owner, sq)
    if cheapest is None:
        return False
    defended = bool(board.attackers(owner, sq))
    if cheapest == 100:  # only the king attacks
        return not defended
    return cheapest < VAL[pt] or not defended


def escape_squares(board: chess.Board, sq: int) -> int:
    """Moves of the piece on `sq` (its owner to move) that do not land en prise; capturing something worth at least
    as much counts as an escape."""
    pc = board.piece_at(sq)
    n = 0
    for mv in board.legal_moves:
        if mv.from_square != sq:
            continue
        if board.is_capture(mv) and VAL[H.victim_type(board, mv) or chess.PAWN] >= VAL[pc.piece_type]:
            n += 1
            continue
        b = board.copy(stack=False)
        b.push(mv)
        if not lost_on(b, mv.to_square, pc.color):
            n += 1
    return n


def gain_of(board: chess.Board, line: list[chess.Move], pov: chess.Color, cap: int = LINE_CAP) -> int:
    """Net material (pawns, promotions included) for `pov` along the line, at its last quiet point."""
    net, idx = H.line_material(board, line, pov, cap)
    return H.net_value(net) + H.promo_value(board, line, idx, pov)


def endgame_type(board: chess.Board) -> str:
    kinds = {pt for pt in (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN) for c in chess.COLORS if board.pieces(pt, c)}
    if not kinds:
        return "pawn"
    if kinds == {chess.ROOK}:
        return "rook"
    if kinds <= {chess.KNIGHT, chess.BISHOP}:
        return "minor"
    if kinds == {chess.QUEEN}:
        return "queen"
    return "mixed"


def mate_bucket(n: int) -> str:
    return "mate_in_1" if n <= 1 else "mate_in_2" if n == 2 else "mate_in_3plus"


# ---------------------------------------------------------------- line motifs (shared by missed and allowed)


def _fork_pays(steps: list[Step], me: chess.Color, p: int, sq: int, forker: chess.Piece, target: int) -> bool:
    """A fork target is captured later while the forking piece still stands on its square attacking it."""
    j = captured_later(steps, me, p, target)
    if j is None:
        return False
    b = steps[j].before
    return b.piece_at(sq) == forker and cap_square(b, steps[j].move) in b.attacks(sq)


def line_motifs(board: chess.Board, line: list[chess.Move], decisive: bool) -> dict[str, str]:
    """Motifs executed by the side to move in `board` along `line`; only when the line is decisive for it."""
    out: dict[str, str] = {}
    if not line or not decisive:
        return out
    me, opp = board.turn, not board.turn
    steps = walk(board, line)
    add = out.setdefault
    for p in MOTIF_PLIES:
        if p >= len(steps):
            break
        st = steps[p]
        b0, mv, b1 = st.before, st.move, st.after
        to = mv.to_square
        pc = b1.piece_at(to)
        # fork (never by the king: it 'attacks' everything worth more than 0 but can only take loose pieces)
        targets = H.fork_targets(b1, to) if pc.piece_type != chess.KING else []
        if len(targets) >= 2 and any(_fork_pays(steps, me, p, to, pc, t) for t in targets if b1.piece_type_at(t) != chess.KING):
            royal = any(b1.piece_type_at(t) == chess.KING for t in targets)
            add("fork", f"{'royal ' if royal else ''}{NAME[pc.piece_type]} fork")
        # double check / discovered attack
        if len(b1.checkers()) >= 2:
            add("double_check", "double check")
        for _slider, t in H.discovered_targets(b0, mv):
            tp = b1.piece_type_at(t)
            if tp == chess.KING:
                add("discovered_attack", "discovered check")
            elif captured_later(steps, me, p, t) is not None:
                add("discovered_attack", f"uncovers an attack on the {NAME[tp]}")
        # pin / skewer created by a slider move
        for front, back in H.ray_pairs(b1, to):
            kind = H.ray_kind(b1.piece_at(front), b1.piece_at(back))
            if kind is None:
                continue
            if captured_later(steps, me, p, front) is None and captured_later(steps, me, p, back) is None:
                continue
            if kind == "Pin":
                add("pin", "absolute pin" if b1.piece_type_at(back) == chess.KING else "relative pin")
            else:
                add("skewer", "king skewer" if b1.piece_type_at(front) == chess.KING else "skewer")
        # attacking a piece that is already pinned to its king
        for t in b1.attacks(to):
            if b1.color_at(t) == opp and b1.piece_type_at(t) not in (chess.KING, chess.PAWN) and b1.is_pinned(opp, t) \
                    and captured_later(steps, me, p, t) is not None:
                add("pin", "exploits a pin")
        # removal of the defender (the executor's first two moves)
        if p <= 2 and b0.is_capture(mv):
            s = cap_square(b0, mv)
            for t in b0.attacks(s):
                tp = b0.piece_type_at(t)
                if t == s or b0.color_at(t) != opp or tp in (None, chess.KING) or VAL[tp] < 3:
                    continue
                j = captured_later(steps, me, p, t)
                if j is not None and j <= p + 4 and cap_square(steps[j].before, steps[j].move) == t \
                        and not steps[j].before.attackers(opp, t):  # won where it was guarded, not after it moved off
                    add("removal_of_defender", f"removes the {NAME[H.victim_type(b0, mv)]} guarding the {NAME[tp]}")
        # deflection / attraction / overloading: the opponent takes on `to`, then the executor exploits it
        if p + 2 < len(steps):
            r, nx = steps[p + 1], steps[p + 2]
            if r.before.is_capture(r.move) and r.move.to_square == to:
                took = VAL[H.victim_type(b0, mv)] if b0.is_capture(mv) else 0
                sac = VAL[pc.piece_type] > took
                d_from, d_type = r.move.from_square, r.before.piece_type_at(r.move.from_square)
                t = nx.move.to_square
                if d_type == chess.KING:
                    if sac and nx.before.gives_check(nx.move):
                        add("attraction", "king lured")
                elif t != to and t in r.before.attacks(d_from) and t not in nx.before.attacks(to):  # not a recapture
                    free = not nx.before.attackers(opp, t)
                    if sac and (nx.before.is_capture(nx.move) or nx.before.gives_check(nx.move)) and (free or nx.after.is_checkmate()):
                        add("deflection", f"deflects the {NAME[d_type]}")
                    elif not sac and nx.before.is_capture(nx.move) and free and VAL[H.victim_type(nx.before, nx.move) or chess.PAWN] >= 3:
                        add("overloaded_piece", f"overloaded {NAME[d_type]}")
        # trapped piece (the executor's first two moves)
        if p <= 2 and not b1.is_check():
            for t in chess.SquareSet(b1.occupied_co[opp]):
                tp = b1.piece_type_at(t)
                if tp in (chess.KING, chess.PAWN) or not lost_on(b1, t, opp) or lost_on(b0, t, opp) or b1.is_pinned(opp, t):
                    continue
                if escape_squares(b1, t) == 0 and captured_later(steps, me, p, t) is not None:
                    add("trapped_piece", f"trapped {NAME[tp]}")
    for st in steps[:LINE_CAP]:
        if st.before.turn == me and st.move.promotion:
            add("promotion", "promotes")
            break
    end = steps[-1].after
    if end.is_checkmate() and end.turn == opp and H.back_rank_mate(end):
        add("back_rank_mate", "back-rank mate")
    return out


# ---------------------------------------------------------------- per-error labels


def missed_labels(board: chess.Board, best: list[chess.Move], best_cp: int, played: chess.Move,
                  prev_capture: int | None, best_gain: int, played_gain: int) -> dict[str, str]:
    """Motifs of the best line (player to move in `board`). best_cp = player-POV eval with best play."""
    out: dict[str, str] = {}
    if not best:
        return out
    me = board.turn
    mate_n = MATE - best_cp if best_cp >= MATE_LIKE else None
    if mate_n is not None:
        out[mate_bucket(mate_n)] = f"mate in {mate_n}"
    m0 = best[0]
    # zwischenzug: you recaptured at once; the best move inserts a check/capture and recaptures later
    if prev_capture is not None and board.is_capture(played) and cap_square(board, played) == prev_capture \
            and m0.to_square != prev_capture and (board.gives_check(m0) or board.is_capture(m0)) \
            and best_gain - played_gain >= DECISIVE:
        b = board.copy(stack=False)
        for i, mv in enumerate(best[:5]):
            if i in (2, 4) and b.is_capture(mv) and cap_square(b, mv) == prev_capture:
                out["zwischenzug"] = "in-between check" if board.gives_check(m0) else "in-between capture"
                break
            b.push(mv)
    if mate_n is None and best_gain < DECISIVE:
        return out
    simple = None
    if board.is_capture(m0):
        s = cap_square(board, m0)
        victim, mover = H.victim_type(board, m0), board.piece_type_at(m0.from_square)
        played_s = cap_square(board, played) if board.is_capture(played) else None
        if prev_capture is not None and s == prev_capture:
            if played_s != s:
                out["missed_recapture"] = NAME[victim]
        elif VAL[victim] >= 3 and not board.attackers(not me, s):
            out["hanging_piece"] = f"free {NAME[victim]}"
        elif VAL[victim] >= 3 and VAL[victim] > VAL[mover]:
            simple = f"{NAME[mover]} takes {NAME[victim]}"
    motifs = line_motifs(board, best, True)
    for k, v in motifs.items():
        out.setdefault(k, v)
    if simple and not (set(motifs) - {"promotion"}):
        out["winning_exchange"] = simple
    return out


def allowed_labels(board: chess.Board, played: chess.Move, refute: list[chess.Move], best_cp: int, after_cp: int,
                   opp_gain: int) -> dict[str, str]:
    """Motifs of the opponent's refutation of `played`. best_cp/after_cp = player-POV evals before/after the move;
    opp_gain = the opponent's net material over played + refutation, from the position before the move."""
    out: dict[str, str] = {}
    me = board.turn
    after = board.copy(stack=False)
    after.push(played)
    opp_mate = MATE + after_cp if after_cp <= -MATE_LIKE else None
    if opp_mate is not None and best_cp > -MATE_LIKE:
        out["walked_into_mate"] = f"mate in {opp_mate}"
    if not refute or (opp_mate is None and opp_gain < DECISIVE):
        return out
    r0 = refute[0]
    if after.is_capture(r0):
        s = cap_square(after, r0)
        piece = after.piece_at(s)
        if piece is not None and piece.color == me and VAL[piece.piece_type] >= 3:
            nb = H.null_board(board)
            already = (board.piece_at(s) == piece and s != played.to_square and lost_on(board, s, me)
                       and nb is not None and r0 in nb.legal_moves)
            if already:
                out["missed_threat"] = f"{NAME[piece.piece_type]} already en prise"
            elif lost_on(after, s, me):
                out["hung_piece"] = NAME[piece.piece_type]
    if board.is_capture(played):
        s = cap_square(board, played)
        if r0.to_square != s and (after.gives_check(r0) or after.is_capture(r0)):
            b = after.copy(stack=False)
            for i, mv in enumerate(refute[:5]):
                if i in (2, 4) and b.is_capture(mv) and mv.to_square == played.to_square:
                    out["zwischenzug"] = "in-between check" if after.gives_check(r0) else "in-between capture"
                    break
                b.push(mv)
    for k, v in line_motifs(after, refute, True).items():
        out.setdefault(k, v)
    return out


def static_threat(board: chess.Board) -> tuple[str, int] | None:
    """(description, square) of a minor/major of the side to move that is en prise and capturable right now (if it
    were the opponent's turn), the most valuable first."""
    nb = H.null_board(board)
    if nb is None:
        return None
    me = board.turn
    for pt in (chess.QUEEN, chess.ROOK, chess.BISHOP, chess.KNIGHT):
        for s in board.pieces(pt, me):
            if lost_on(board, s, me) and any(m.to_square == s for m in nb.legal_moves if nb.is_capture(m)):
                return f"{NAME[pt]} en prise", s
    return None


def parries(board: chess.Board, best: chess.Move, static: tuple[str, int] | None, threat: dict | None) -> bool:
    """Does the best move visibly meet the check / threat? Check: any legal move does. A piece en prise: it moves to
    a square where it is not en prise, or it is no longer en prise where it stands. A null-move threat: a mate
    threat counts as met when the best move holds (checked by the caller); a material threat when
    hints.defence_kind calls the move a defence."""
    if board.is_check():
        return True
    after = board.copy(stack=False)
    after.push(best)
    me = board.turn
    if static is not None:
        sq = static[1]
        if best.from_square == sq:
            return not lost_on(after, best.to_square, me)
        return not lost_on(after, sq, me)
    if threat is not None:
        if threat["kind"] == "mate":
            return True
        tmove = chess.Move.from_uci(threat["move"])
        t = {"move": threat["move"], "square": chess.square_name(tmove.to_square), "mate": None}
        return H.defence_kind(board, best, t) == "Defend"
    return False


def engine_threat(board: chess.Board, null_res: dict | None) -> dict | None:
    """The opponent's threat from a null-move search (opponent to move in the position before the player's move):
    mate in <= 3, or >= 2 pawns netted within 6 plies."""
    nb = H.null_board(board)
    if nb is None or not null_res or not null_res.get("pv"):
        return None
    moves = H.to_moves(nb, null_res["pv"])
    if not moves:
        return None
    cp = H.score_cp(null_res)
    san = nb.san(moves[0])
    if cp >= MATE_LIKE and MATE - cp <= 3:
        return {"kind": "mate", "n": MATE - cp, "move": moves[0].uci(), "san": san}
    gain = gain_of(nb, moves, nb.turn, H.THREAT_CAP)
    if gain >= DECISIVE:
        return {"kind": "material", "gain": gain, "move": moves[0].uci(), "san": san}
    return None


def finalize(occ: dict, null_res: dict | None = None) -> dict:
    """Add the threat-based labels (missed_threat via the engine, defensive_resource) and the unclassified bucket."""
    f = occ.pop("_facts")
    board = chess.Board(occ["fen"])
    threat = engine_threat(board, null_res) if null_res else None
    refute = f["refute"]
    kind = f"{threat['kind']} threat" if threat else None
    if threat:  # the opponent's threatened move, in game notation ('…' when the opponent is Black)
        occ["threat_move"] = ("…" if board.turn == chess.WHITE else "") + threat["san"]
    if threat and "missed_threat" not in occ["allowed"] and refute and (f["opp_gain"] >= DECISIVE or "walked_into_mate" in occ["allowed"]):
        if refute[0] == threat["move"] or (threat["kind"] == "mate" and "walked_into_mate" in occ["allowed"]):
            occ["allowed"]["missed_threat"] = kind
    static = f["static_threat"]
    under = "in check" if board.is_check() else (static[0] if static else kind)
    best = chess.Move.from_uci(occ["best_uci"]) if occ.get("best_uci") else None
    played = chess.Move.from_uci(occ["played_uci"])
    if under and best is not None and "missed_threat" not in occ["allowed"] and f["best_cp"] >= HOLD_CP \
            and f["after_cp"] <= LOSE_CP and f["best_gain"] < 1 and f["best_cp"] < MATE_LIKE \
            and parries(board, best, None if board.is_check() else static, threat) \
            and (board.is_check() or not parries(board, played, static, threat)):
        occ["missed"].setdefault("defensive_resource", under)
    occ["threat_checked"] = null_res is not None
    if not occ["missed"] and not occ["allowed"]:
        occ["context"].append("unclassified")
    return occ


def needs_threat(occ: dict) -> bool:
    """Is a null-move search worth running? Only where it can change a label."""
    f = occ["_facts"]
    board = chess.Board(occ["fen"])
    if board.is_check():
        return False
    refute = f["refute"]
    walked = "walked_into_mate" in occ["allowed"]
    if "missed_threat" not in occ["allowed"] and refute and (f["opp_gain"] >= DECISIVE or walked):
        nb = H.null_board(board)
        if walked or (nb is not None and chess.Move.from_uci(refute[0]) in nb.legal_moves):
            return True
    return (not f["static_threat"] and f["best_cp"] >= HOLD_CP and f["after_cp"] <= LOSE_CP and f["best_gain"] < 1)


# ---------------------------------------------------------------- per game (runs in worker processes)


def error_record(game: GameRecord, m, prev, best_uci: list[str], refute_uci: list[str], base: int | None) -> dict:
    """One occurrence: position, moves, costs, missed/allowed labels and context (threat labels come in finalize)."""
    board = chess.Board(m.fen)
    me = board.turn
    played = chess.Move.from_uci(m.uci)
    sign = 1 if me == chess.WHITE else -1
    best_cp, after_cp = sign * m.cp_before, sign * m.cp_after
    best = H.to_moves(board, best_uci)
    after = board.copy(stack=False)
    after.push(played)
    refute = H.to_moves(after, refute_uci)
    best_gain = gain_of(board, best, me)
    played_gain = gain_of(board, [played] + refute, me, LINE_CAP + 1)
    prev_capture = None
    if prev is not None:
        pb, pm = chess.Board(prev.fen), chess.Move.from_uci(prev.uci)
        if pb.is_capture(pm):
            prev_capture = cap_square(pb, pm)
    context = [m.phase]
    if base and m.clock_before is not None:
        if m.clock_before < 0.1 * base:
            context.append("time_trouble")
        elif m.time_spent is not None and m.time_spent < 5 and m.clock_before > 0.3 * base:
            context.append("hasty")
    if m.wp_before >= 80 and m.wp_after <= 50:
        context.append("conversion_failure")
    if m.phase == "endgame":
        context.append(f"endgame_{endgame_type(board)}")
    return {
        "id": f"{game.uuid}:{m.ply}",
        "uuid": game.uuid,
        "ply": m.ply,
        "half_move_index": m.ply,
        "move_number": m.move_number,
        "date": game.date,
        "end_time": game.end_time,
        "color": game.color,
        "fen": m.fen,
        "played_san": m.san,
        "played_uci": m.uci,
        "best_san": m.best_san,
        "best_uci": m.best_uci,
        "pv_san": m.pv_san[:6],
        "refute_san": H.sans(after, refute[:4]),
        "wp_before": round(m.wp_before, 1),
        "wp_after": round(m.wp_after, 1),
        "win_prob_loss": round(m.drop, 1),
        "classification": m.cls,
        "phase": m.phase,
        "clock_seconds": m.clock_before,
        "time_spent": m.time_spent,
        "game_url": game.url,
        "game_score": game.score,
        "missed": missed_labels(board, best, best_cp, played, prev_capture, best_gain, played_gain),
        "allowed": allowed_labels(board, played, refute, best_cp, after_cp, -played_gain),
        "context": context,
        "_facts": {"best_cp": best_cp, "after_cp": after_cp, "best_gain": best_gain, "opp_gain": -played_gain,
                   "refute": [mv.uci() for mv in refute], "static_threat": static_threat(board)},
    }


def game_errors(game: GameRecord, work: str, classes: tuple[str, ...]) -> dict | None:
    rev = load_review(Path(work), game.uuid)
    if rev is None:
        return None
    try:
        ga = analyze_game(game, rev)
    except ValueError:
        return None
    base = game.base_inc[0]
    occs = []
    for m in ga.moves:
        if m.is_player and m.cls in classes:
            prev = ga.moves[m.ply - 1] if m.ply else None
            occs.append(error_record(game, m, prev, rev["pvs"][m.ply], rev["pvs"][m.ply + 1], base))
    return {"uuid": game.uuid, "end_time": game.end_time, "date": game.date, "score": game.score, "occurrences": occs}


def collect_errors(games: list[GameRecord], work: Path, classes: tuple[str, ...], workers: int | None = None) -> list[dict]:
    workers = workers or os.cpu_count() or 1
    if workers <= 1 or len(games) < 50:
        res = [game_errors(g, str(work), classes) for g in games]
    else:
        with ProcessPoolExecutor(workers) as ex:
            res = list(ex.map(game_errors, games, [str(work)] * len(games), [classes] * len(games), chunksize=16))
    return [r for r in res if r is not None]


# ---------------------------------------------------------------- bounded, cached null-move searches


def threat_cache_path(work: Path, uuid: str) -> Path:
    return Path(work) / "patterns_cache" / f"{uuid}.json"


def null_search(engine: chess.engine.SimpleEngine, board: chess.Board, depth: int, key: str) -> dict:
    """hints.analyse's result shape; a new engine 'game' per position (ucinewgame clears the hash), so the result
    depends only on the position and depth, not on which positions this engine searched before."""
    if board.is_game_over():
        return {"cp": None, "mate": 0, "pv": []} if board.is_checkmate() else {"cp": 0, "mate": None, "pv": []}
    info = engine.analyse(board, chess.engine.Limit(depth=depth), game=key)
    sc = info["score"].relative
    return {"cp": sc.score(), "mate": sc.mate(), "pv": [m.uci() for m in info.get("pv", [])[:16]], "depth": info.get("depth")}


def null_threats(occs: list[dict], work: Path, depth: int, engine_path: str | None, workers: int,
                 max_engine: int = MAX_ENGINE, log=print) -> tuple[dict[str, dict], dict]:
    """Null-move search results by occurrence id, cached per game as {"<depth>": {"<ply>": result}}.
    Only the newest `max_engine` uncached positions are searched in one run."""
    by_game: dict[str, list[dict]] = defaultdict(list)
    for o in occs:
        by_game[o["uuid"]].append(o)
    out: dict[str, dict] = {}
    todo: list[dict] = []
    caches: dict[str, dict] = {}
    for uuid, items in by_game.items():
        p = threat_cache_path(work, uuid)
        caches[uuid] = json.loads(p.read_text()) if p.exists() else {}
        level = caches[uuid].get(str(depth), {})
        for o in items:
            if str(o["ply"]) in level:
                out[o["id"]] = level[str(o["ply"])]
            else:
                todo.append(o)
    todo.sort(key=lambda o: -o["end_time"])
    skipped = max(0, len(todo) - max_engine)
    todo = todo[:max_engine]
    stats = {"cached": len(out), "searched": 0, "skipped_cap": skipped, "no_engine": 0, "seconds": 0.0}
    if not todo:
        return out, stats
    if engine_path is None:
        stats["no_engine"] = len(todo)
        return out, stats
    q: queue.Queue = queue.Queue()
    for o in todo:
        q.put(o)
    lock = threading.Lock()
    errors: list[str] = []
    fresh: dict[str, dict] = {}
    t0 = time.perf_counter()

    def worker():
        engine = None
        try:
            while True:
                try:
                    o = q.get_nowait()
                except queue.Empty:
                    return
                try:
                    if engine is None:
                        engine = chess.engine.SimpleEngine.popen_uci(engine_path)
                        engine.configure({"Threads": 1, "Hash": 16})
                    res = null_search(engine, H.null_board(chess.Board(o["fen"])), depth, o["id"])
                except Exception as e:  # noqa: BLE001 - one bad position must not kill the run
                    errors.append(f"{o['id']}: {e!r}")
                    continue
                with lock:
                    fresh[o["id"]] = res
                    n = len(fresh)
                    if n % 500 == 0 or n == len(todo):
                        log(f"  patterns: {n}/{len(todo)} null-move searches  {time.perf_counter() - t0:.1f}s")
        finally:
            if engine is not None:
                engine.quit()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, min(workers, len(todo))))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for e in errors[:5]:
        log(f"  patterns: engine error {e}")
    touched = set()
    for o in todo:
        if o["id"] in fresh:
            caches[o["uuid"]].setdefault(str(depth), {})[str(o["ply"])] = fresh[o["id"]]
            out[o["id"]] = fresh[o["id"]]
            touched.add(o["uuid"])
    for uuid in touched:
        p = threat_cache_path(work, uuid)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(caches[uuid], separators=(",", ":")))
        tmp.replace(p)
    stats["searched"] = len(fresh)
    stats["seconds"] = time.perf_counter() - t0
    return out, stats


# ---------------------------------------------------------------- aggregation (pure)


def month_of(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m")


def trend(c1: int, n1: int, c0: int, n0: int, z_min: float = Z_TREND) -> dict:
    """Occurrences per 100 games, recent (c1 in n1 games) vs prior (c0 in n0 games), with a pooled Poisson z-test."""
    r1 = 100 * c1 / n1 if n1 else None
    r0 = 100 * c0 / n0 if n0 else None
    out = {"recent_count": c1, "recent_games": n1, "prior_count": c0, "prior_games": n0,
           "recent_per100": None if r1 is None else round(r1, 2), "prior_per100": None if r0 is None else round(r0, 2),
           "z": None, "direction": "n/a", "arrow": "·"}
    if n1 < 10 or n0 < 10:
        return out
    pooled = (c0 + c1) / (n0 + n1)
    se = math.sqrt(pooled * (1 / n1 + 1 / n0)) if pooled > 0 else 0.0
    z = (c1 / n1 - c0 / n0) / se if se else 0.0
    out["z"] = round(z, 2)
    if z >= z_min:
        out.update(direction="worse", arrow="↑")
    elif z <= -z_min:
        out.update(direction="better", arrow="↓")
    else:
        out.update(direction="flat", arrow="→")
    return out


def _example(o: dict, key: str, side: str) -> dict:
    labels = o[side] if side in ("missed", "allowed") else {}
    return {"id": o["id"], "date": o["date"], "move_number": o["move_number"], "color": o["color"],
            "half_move_index": o["half_move_index"], "side": side, "detail": labels.get(key, ""),
            "played_san": o["played_san"], "best_san": o["best_san"], "refute_san": o["refute_san"],
            "win_prob_loss": o["win_prob_loss"], "wp_before": o["wp_before"], "wp_after": o["wp_after"],
            "classification": o["classification"], "phase": o["phase"], "clock_seconds": o["clock_seconds"],
            "threat_move": o.get("threat_move") if key in ("missed_threat", "defensive_resource") else None,
            "fen": o["fen"], "game_url": o["game_url"]}


def pick_examples(items: list[tuple[dict, str]], key: str, as_of: int, n: int = 5) -> list[dict]:
    """The costliest occurrences weighted by recency (one per game), newest first."""
    def prio(o):
        age = max(0.0, (as_of - o["end_time"]) / 86400)
        return o["win_prob_loss"] * 0.5 ** (age / HALF_LIFE_DAYS)
    seen, chosen = set(), []
    for o, side in sorted(items, key=lambda it: -prio(it[0])):
        if o["uuid"] in seen:
            continue
        seen.add(o["uuid"])
        chosen.append((o, side))
        if len(chosen) == n:
            break
    chosen.sort(key=lambda it: (-it[0]["end_time"], it[0]["ply"]))
    return [_example(o, key, side) for o, side in chosen]


def _stats(items: list[dict], ctx: dict) -> dict:
    n_games = ctx["n_games"]
    games = {o["uuid"] for o in items}
    wp = sum(o["win_prob_loss"] for o in items)
    pts = sum(1 - o["game_score"] for o in items if o["id"] in ctx["decisive"])
    recent = sum(o["end_time"] > ctx["cut"] for o in items)
    return {"occurrences": len(items), "games": len(games), "wp_lost_total": round(wp, 1),
            "wp_lost_mean": round(wp / len(items), 1) if items else 0.0,
            "points_per_100": round(100 * pts / n_games, 2) if n_games else 0.0,
            "chance_per_100": round(wp / n_games, 2) if n_games else 0.0,
            "trend": trend(recent, ctx["n_recent"], len(items) - recent, ctx["n_prior"])}


def _monthly(items: list[dict], ctx: dict) -> list[dict]:
    c = Counter(month_of(o["end_time"]) for o in items)
    return [{"month": mo, "games": g, "count": c[mo], "per100": round(100 * c[mo] / g, 1)} for mo, g in ctx["months"]]


def aggregate(occs: list[dict], games: list[dict], *, min_occ: int = 8, min_games: int = 6, window_days: int = WINDOW_DAYS,
              as_of: int | None = None, n_examples: int = 5, site: str = "chesscom") -> dict:
    """Pure: finalized occurrences + reviewed games [{uuid, end_time, score}] -> pattern/context aggregates and totals."""
    as_of = as_of or max((g["end_time"] for g in games), default=int(time.time()))
    cut = as_of - window_days * 86400
    month_games = Counter(month_of(g["end_time"]) for g in games)
    decisive: set[str] = set()
    worst: dict[str, dict] = {}
    for o in occs:
        if o["classification"] in ("mistake", "blunder") and o["game_score"] < 1:
            w = worst.get(o["uuid"])
            if w is None or o["win_prob_loss"] > w["win_prob_loss"]:
                worst[o["uuid"]] = o
    decisive = {o["id"] for o in worst.values()}
    ctx = {"n_games": len(games), "cut": cut, "decisive": decisive, "months": sorted(month_games.items()),
           "n_recent": sum(g["end_time"] > cut for g in games), "n_prior": sum(g["end_time"] <= cut for g in games)}
    n_err = len(occs)
    patterns = []
    for key, (name, _sides) in MOTIFS.items():
        missed = [o for o in occs if key in o["missed"]]
        allowed = [o for o in occs if key in o["allowed"]]
        both = {o["id"]: o for o in missed + allowed}
        items = list(both.values())
        if not items:
            continue
        st = _stats(items, ctx)
        recent = st["trend"]["recent_count"]
        variants = Counter(o["missed"][key] for o in missed) + Counter(o["allowed"][key] for o in allowed)
        side_items = [(o, "missed") for o in missed] + [(o, "allowed") for o in allowed if key not in o["missed"]]
        habit_m, habit_a = PRACTICE[key]["habits"]
        mostly = "missed" if len(missed) >= len(allowed) else "allowed"
        habit = (habit_m if mostly == "missed" else habit_a) or habit_m or habit_a
        patterns.append({
            "key": key, "name": name, **st,
            "share_of_errors": round(st["occurrences"] / n_err, 4) if n_err else 0.0,
            "rank_score": round(st["points_per_100"] + st["chance_per_100"], 2),
            "missed": _stats(missed, ctx),
            "allowed": _stats(allowed, ctx),
            "mostly": mostly,
            "repeated": st["occurrences"] >= min_occ and st["games"] >= min_games and recent >= 1,
            "variants": dict(variants.most_common(6)),
            "monthly": _monthly(items, ctx),
            "examples": pick_examples(side_items, key, as_of, n_examples),
            "practice": practice_block(PRACTICE[key], habit, site),
        })
    patterns.sort(key=lambda p: (-p["rank_score"], -p["games"], p["key"]))
    for i, p in enumerate(patterns, 1):
        p["rank"] = i
    context = []
    for key, name in CONTEXT.items():
        items = [o for o in occs if key in o["context"]]
        if not items:
            continue
        st = _stats(items, ctx)
        entry = {"key": key, "name": name, **st, "share_of_errors": round(len(items) / n_err, 4) if n_err else 0.0,
                 "monthly": _monthly(items, ctx)}
        if key.startswith("endgame_"):
            entry["practice"] = practice_block(ENDGAME_PRACTICE, ENDGAME_PRACTICE["habits"][0], site)
        context.append(entry)
    tactical = sum(bool(o["missed"] or o["allowed"]) for o in occs)
    totals = {"games": len(games), "errors": n_err, "errors_per_game": round(n_err / len(games), 2) if games else 0.0,
              "tactical": tactical, "tactical_pct": round(100 * tactical / n_err, 1) if n_err else 0.0,
              "unclassified": n_err - tactical, "unclassified_pct": round(100 * (n_err - tactical) / n_err, 1) if n_err else 0.0,
              "with_missed": sum(bool(o["missed"]) for o in occs), "with_allowed": sum(bool(o["allowed"]) for o in occs),
              "recent_games": ctx["n_recent"], "prior_games": ctx["n_prior"],
              "threat_checked": sum(bool(o.get("threat_checked")) for o in occs)}
    return {"as_of": datetime.fromtimestamp(as_of, timezone.utc).strftime("%Y-%m-%d"), "window_days": window_days,
            "months": [m for m, _ in ctx["months"]], "totals": totals, "patterns": patterns, "context": context,
            "summary": summarize(patterns)}


def practice_where(pr: dict, site: str = "chesscom") -> str:
    """One sentence on where to practise. Likely chess.com theme: use it, lichess is the free alternative; removed or no
    theme: say so and point at the lichess theme (chess.com's rated Puzzles + the habit are the fallback there).
    A lichess player just gets the lichess theme."""
    cc, li = pr["chesscom"], pr["lichess"]
    if site == "lichess":
        return f"lichess Puzzles → {li['theme']}: {li['url']}"
    if cc["themes"]:
        return (f"chess.com Puzzles → Custom Puzzles → {' / '.join(cc['themes'])} "
                f"(or free: lichess {li['theme']}, {li['url']})")
    since = f" {CHESSCOM_SINCE}" if cc["status"] == "removed" else ""
    return (f"chess.com has no theme for this{since} → practise free on lichess: {li['url']}; "
            "on chess.com use rated Puzzles plus this pattern's habit")


def practice_block(spec: dict, habit: str, site: str = "chesscom") -> dict:
    """The `practice` object of a pattern/context entry. chesscom_themes stays (flat) for older readers."""
    cc, li = spec["chesscom"], spec["lichess"]
    pr = {"chesscom": cc, "lichess": li, "chesscom_themes": cc["themes"], "chesscom_status": cc["status"],
          "lichess_theme": li["theme"], "lichess_url": li["url"], "habit": habit, "checklist": CHECKLIST}
    pr["line"] = f"{practice_where(pr, site)}. Habit: {habit}"
    return pr


def practice_display(pr: dict, site: str = "chesscom") -> tuple[str, str]:
    """(ready-to-show string, link) for a dashboard widget: 'chess.com Puzzles → Custom → Fork' when chess.com has
    the theme (link: Custom Puzzles), else 'lichess.org/training/defensiveMove (chess.com removed its Defense theme)'."""
    cc, li = pr.get("chesscom") or {}, pr.get("lichess") or {}
    if site == "lichess" and li:
        return li["url"].removeprefix("https://"), li["url"]
    if cc.get("themes"):
        return f"chess.com Puzzles → Custom → {' / '.join(cc['themes'])}", CHESSCOM_PRACTICE_URL
    if not li:
        return "", CHESSCOM_PRACTICE_URL
    gone = (f"chess.com removed its {' / '.join(cc['removed'])} theme" if cc.get("removed")
            else "chess.com has no theme for this")
    return f"{li['url'].removeprefix('https://')} ({gone})", li["url"]


def trend_text(t: dict) -> str:
    if t["direction"] == "n/a":
        return "· too few games to tell"
    word = {"worse": "more often lately", "better": "less often lately", "flat": "about the same"}[t["direction"]]
    return f"{t['arrow']} {word} ({t['recent_per100']:.1f} vs {t['prior_per100']:.1f} per 100 games)"


def summarize(patterns: list[dict], n: int = 3) -> dict:
    top = [p for p in patterns if p["repeated"]][:n]
    return {
        "rule": "repeated = >= min_occ occurrences in >= min_games games, still seen in the window; ranked by rank_score",
        "top_repeated": [{
            "key": p["key"], "name": p["name"], "rank": p["rank"], "mostly": p["mostly"],
            "occurrences": p["occurrences"], "missed": p["missed"]["occurrences"], "allowed": p["allowed"]["occurrences"],
            "games": p["games"], "points_per_100": p["points_per_100"], "chance_per_100": p["chance_per_100"],
            "trend": p["trend"]["direction"], "arrow": p["trend"]["arrow"],
            "chesscom_themes": p["practice"]["chesscom_themes"], "chesscom_status": p["practice"]["chesscom_status"],
            "lichess_theme": p["practice"]["lichess_theme"], "lichess_url": p["practice"]["lichess_url"],
            "advice": f"{p['name']}: {p['occurrences']}× in {p['games']} games, mostly {p['mostly']} "
                      f"({p[p['mostly']]['occurrences']}×), ~{p['points_per_100']:.1f} pts/100 games. {p['practice']['line']}",
        } for p in top],
    }


# ---------------------------------------------------------------- outputs


def _side_word(color: str) -> str:
    return "White" if color == "white" else "Black"


def example_line(e: dict) -> str:
    """'2026-11-03, move 23 (Black): you played Qd7, best Nc2+ — royal knight fork, −34% [game](url)'."""
    dots = "" if e["color"] == "white" else "…"
    if e["side"] == "missed":
        what = f"best was **{dots}{e['best_san']}**"
    else:  # the refutation starts with the opponent's move
        opp_black = e["color"] == "white"
        line = [("…" if (i % 2 == 0) == opp_black else "") + san for i, san in enumerate(e["refute_san"][:2])]
        what = f"opponent answered **{' '.join(line)}**"
    detail = f" ({e['detail']}{': ' + e['threat_move'] if e.get('threat_move') else ''})" if e["detail"] else ""
    return (f"{e['date']}, move {e['move_number']} ({_side_word(e['color'])}): you played {dots}{e['played_san']}, "
            f"{what}{detail}, −{e['win_prob_loss']:.0f}% win chance — [game, move {e['move_number']}]({e['game_url']})")


def onepager(pj: dict, n_top: int = 3, n_more: int = 4) -> str:
    """reports/out/patterns.md: a phone-readable page (no wide tables)."""
    t = pj["totals"]
    month = datetime.strptime(pj["as_of"], "%Y-%m-%d").strftime("%B %Y")
    top_keys = [s["key"] for s in pj["summary"]["top_repeated"]][:n_top]
    by_key = {p["key"]: p for p in pj["patterns"]}
    site = pj.get("site", "chesscom")
    md = [f"# Your top patterns to practice on {'lichess' if site == 'lichess' else 'chess.com'} this month ({month})", "",
          f"{pj['user']} · {pj['time_class']} · {t['games']} reviewed games · {t['errors']} {pj['params']['min_class']}s or worse "
          f"· as of {pj['as_of']}", "",
          f"{t['tactical_pct']:.0f}% of your errors match a tactical pattern below; {t['unclassified_pct']:.0f}% are unclassified "
          "(positional or too deep to label).", ""]
    if not top_keys:
        md += ["No pattern is repeated enough yet (needs "
               f"≥{pj['params']['min_occ']} times in ≥{pj['params']['min_games']} games, still seen in the last {pj['window_days']} days).", ""]
    for i, key in enumerate(top_keys, 1):
        p = by_key[key]
        md += [f"## {i}. {p['name']}", "",
               f"- **{p['occurrences']}×** in {p['games']} games (missed {p['missed']['occurrences']}, allowed "
               f"{p['allowed']['occurrences']}) · ~{p['points_per_100']:.1f} points lost per 100 games",
               f"- Last {pj['window_days']} days: {trend_text(p['trend'])}",
               f"- **Practise:** {practice_where(p['practice'], site)}",
               f"- **Habit:** {p['practice']['habit']}"]
        for e in p["examples"][:2]:
            md.append(f"- {example_line(e)}")
        md.append("")
    more = [p for p in pj["patterns"] if p["key"] not in top_keys][:n_more]
    if more:
        md += ["## Also worth watching", ""]
        for p in more:
            md.append(f"- **{p['name']}**: {p['occurrences']}× in {p['games']} games, ~{p['points_per_100']:.1f} pts/100 games, "
                      f"{p['trend']['arrow']} {p['trend']['direction']}. {practice_where(p['practice'], site)}")
        md.append("")
    md += ["## Every move", "", f"- {CHECKLIST}", ""]
    if site == "lichess":
        return "\n".join(md + ["_Game links open the game: jump to the move number shown._", ""])
    md += ["_chess.com reworked its puzzle themes in Sept 2026 and removed several (Defense, Deflection, Clearance, Sacrifice, "
           "Decoy, Interference). The remaining theme names could not be confirmed (the menu is client-rendered), so check "
           "them under Puzzles → Custom Puzzles; the lichess themes are free and need no account. "
           "Game links open the game: jump to the move number shown._", ""]
    return "\n".join(md)


def summary_text(pj: dict, n: int = 10) -> str:
    t = pj["totals"]
    lines = [f"patterns: {t['errors']} errors in {t['games']} games; {t['tactical']} ({t['tactical_pct']}%) with a tactical label, "
             f"{t['unclassified']} ({t['unclassified_pct']}%) unclassified; as of {pj['as_of']}",
             f"  {'#':>2} {'pattern':<30} {'occ':>5} {'missed':>6} {'allowed':>7} {'games':>5} {'pts/100':>7} {'chance/100':>10}  trend"]
    for p in pj["patterns"][:n]:
        tr = p["trend"]
        lines.append(f"  {p['rank']:>2} {p['name'][:30]:<30} {p['occurrences']:>5} {p['missed']['occurrences']:>6} "
                     f"{p['allowed']['occurrences']:>7} {p['games']:>5} {p['points_per_100']:>7.2f} {p['chance_per_100']:>10.2f}  "
                     f"{tr['arrow']} {tr['direction']} ({tr['recent_per100']} vs {tr['prior_per100']} /100g){' ★' if p['repeated'] else ''}")
    lines.append("  top repeated (★):")
    for s in pj["summary"]["top_repeated"]:
        lines.append(f"   - {s['advice']}")
    return "\n".join(lines)


def run_patterns(user: str, games: list[GameRecord], work: Path, out: Path | None = None, *, time_class: str = "rapid",
                 since: str | None = None, min_class: str = "mistake", min_occ: int = 8, min_games: int = 6,
                 window_days: int = WINDOW_DAYS, engine_path: str | None = None, threat_depth: int = THREAT_DEPTH,
                 workers: int | None = None, max_engine: int = MAX_ENGINE, log=print) -> dict:
    """Label every error of the reviewed games, run the bounded null-move searches, aggregate and write
    work/patterns.json, work/pattern_occurrences.jsonl and (with `out`) out/patterns.md."""
    t0 = time.perf_counter()
    work = Path(work)
    classes = CLASSES[CLASSES.index(min_class):]
    per_game = collect_errors(games, work, classes, workers)
    occs = [o for g in per_game for o in g["occurrences"]]
    t_label = time.perf_counter() - t0
    candidates = [o for o in occs if needs_threat(o)]
    threats, est = null_threats(candidates, work, threat_depth, engine_path, workers or os.cpu_count() or 1, max_engine, log)
    for o in occs:
        finalize(o, threats.get(o["id"]))
    site = games[-1].site if games else "chesscom"
    agg = aggregate(occs, [{"uuid": g["uuid"], "end_time": g["end_time"], "score": g["score"]} for g in per_game],
                    min_occ=min_occ, min_games=min_games, window_days=window_days, site=site)
    pj = {"schema_version": SCHEMA_VERSION, "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
          "user": user, "site": site, "time_class": time_class,
          # which reviewed games produced it: `report` skips the patterns when its own selection differs
          "selection": {"games": len(per_game), "fingerprint": selection_fingerprint(g["uuid"] for g in per_game)},
          "params": {"min_class": min_class, "min_occ": min_occ, "min_games": min_games, "window_days": window_days,
                     "since": since, "threat_depth": threat_depth, "engine": engine_path is not None, "max_engine": max_engine},
          "engine": {"threat_candidates": len(candidates), **{k: round(v, 1) if isinstance(v, float) else v for k, v in est.items()}},
          **agg}
    pj["seconds"] = {"label": round(t_label, 1), "engine": round(est["seconds"], 1), "total": round(time.perf_counter() - t0, 1)}
    work.mkdir(parents=True, exist_ok=True)
    tmp = work / "patterns.json.tmp"
    tmp.write_text(json.dumps(pj, ensure_ascii=False, indent=1))
    tmp.replace(work / "patterns.json")
    with open(work / "pattern_occurrences.jsonl", "w") as f:
        for o in sorted(occs, key=lambda o: (o["end_time"], o["ply"])):
            f.write(json.dumps(o, ensure_ascii=False, separators=(",", ":")) + "\n")
    if out is not None:
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "patterns.md").write_text(onepager(pj))
    return pj
