"""Load monthly archive files into GameRecords: chess.com's Published-Data API JSON, or lichess games that
scripts/fetch_lichess_games.py saved in the same shape."""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path

import chess
import chess.pgn

STANDARD_FEN = chess.STARTING_FEN

# chess.com result codes for the side that did not win.
DRAW_CODES = {"agreed", "repetition", "stalemate", "insufficient", "50move", "timevsinsufficient"}
FAMILY_WORDS = {"Game", "Opening", "Defense", "Gambit", "Attack", "System"}


def opening_from_url(url: str | None) -> str:
    """'https://www.chess.com/openings/Sicilian-Defense-Alapin-Variation-2...d5' -> 'Sicilian Defense Alapin Variation'."""
    if not url:
        return "Unknown"
    words = []
    for tok in url.rstrip("/").rsplit("/", 1)[-1].split("-"):
        if not tok or tok[0].isdigit() or "." in tok:  # move-order suffix like '3.Nc3' or '...Nf6'
            break
        words.append(tok)
    return " ".join(words) or "Unknown"


def opening_family(name: str) -> str:
    """Collapse a specific variation to its family: 'Italian Game Two Knights Defense' -> 'Italian Game'."""
    words = name.split()
    for i, w in enumerate(words):
        if w in FAMILY_WORDS:
            return " ".join(words[: i + 1])
    return " ".join(words[:3]) or "Unknown"


def parse_time_control(tc: str) -> tuple[int | None, int]:
    """'600' -> (600, 0); '180+2' -> (180, 2); daily '1/86400' -> (None, 0)."""
    if "/" in tc or not tc or tc == "-":
        return None, 0
    base, _, inc = tc.partition("+")
    return int(base), int(inc or 0)


@dataclass
class GameRecord:
    uuid: str
    url: str
    end_time: int
    time_class: str
    rated: bool
    time_control: str
    color: str  # player's colour: 'white' | 'black'
    rating: int
    opp_rating: int
    opp_name: str
    result_code: str  # player's chess.com result code
    opp_result_code: str
    eco_url: str
    initial_fen: str
    pgn: str = field(repr=False)

    @property
    def site(self) -> str:
        """'lichess' or 'chesscom', from the game URL."""
        return "lichess" if "lichess.org" in self.url else "chesscom"

    @property
    def date(self) -> str:
        return datetime.fromtimestamp(self.end_time, timezone.utc).strftime("%Y-%m-%d")

    @property
    def score(self) -> float:
        if self.result_code == "win":
            return 1.0
        if self.result_code in DRAW_CODES:
            return 0.5
        return 0.0

    @property
    def outcome(self) -> str:
        return {1.0: "win", 0.5: "draw", 0.0: "loss"}[self.score]

    @property
    def how(self) -> str:
        """How the game ended: the loser's (or drawer's) chess.com code, e.g. 'resigned', 'timeout'."""
        return self.opp_result_code if self.result_code == "win" else self.result_code

    @property
    def base_inc(self) -> tuple[int | None, int]:
        return parse_time_control(self.time_control)

    @property
    def opening(self) -> str:
        return opening_from_url(self.eco_url)

    @property
    def family(self) -> str:
        return opening_family(self.opening)

    @cached_property
    def moves_and_clocks(self) -> tuple[list[chess.Move], list[float | None]]:
        """Mainline moves and the mover's remaining clock (seconds) after each move, from [%clk]."""
        game = chess.pgn.read_game(io.StringIO(self.pgn))
        moves, clocks = [], []
        if game is not None:
            for node in game.mainline():
                moves.append(node.move)
                clocks.append(node.clock())
        return moves, clocks

    @classmethod
    def from_api(cls, g: dict, username: str) -> GameRecord | None:
        user = username.lower()
        if g["white"]["username"].lower() == user:
            color, me, opp = "white", g["white"], g["black"]
        elif g["black"]["username"].lower() == user:
            color, me, opp = "black", g["black"], g["white"]
        else:
            return None
        url = g.get("eco") or ""
        if not url:
            m = re.search(r'\[ECOUrl "([^"]+)"\]', g.get("pgn", ""))
            url = m.group(1) if m else ""
        return cls(
            uuid=g.get("uuid") or g["url"].rsplit("/", 1)[-1],
            url=g["url"],
            end_time=int(g["end_time"]),
            time_class=g["time_class"],
            rated=bool(g.get("rated", True)),
            time_control=g.get("time_control", ""),
            color=color,
            rating=int(me.get("rating", 0)),
            opp_rating=int(opp.get("rating", 0)),
            opp_name=opp.get("username", "?"),
            result_code=me.get("result", "?"),
            opp_result_code=opp.get("result", "?"),
            eco_url=url,
            initial_fen=g.get("initial_setup") or STANDARD_FEN,
            pgn=g.get("pgn", ""),
        )


def detect_user(data_dir: Path) -> str:
    users = [p.name for p in data_dir.iterdir() if (p / "archives").is_dir()] if data_dir.is_dir() else []
    if len(users) != 1:
        raise SystemExit(f"pass --user (found {users or 'no'} players under {data_dir}/)")
    return users[0]


def load_games(
    archive_dir: Path,
    username: str,
    time_class: str | None = "rapid",
    since: str | None = None,
    last: int | None = None,
) -> list[GameRecord]:
    """All standard-chess games of `username`, oldest first, filtered by time class / date / recency."""
    games: dict[str, GameRecord] = {}
    for path in sorted(Path(archive_dir).glob("*.json")):
        for g in json.loads(path.read_text()).get("games", []):
            if g.get("rules", "chess") != "chess" or "pgn" not in g:
                continue
            if time_class and time_class != "all" and g.get("time_class") != time_class:
                continue
            rec = GameRecord.from_api(g, username)
            if rec is None or rec.initial_fen != STANDARD_FEN:
                continue
            if since and rec.date < since:
                continue
            games[rec.uuid] = rec
    out = sorted(games.values(), key=lambda r: r.end_time)
    return out[-last:] if last else out
