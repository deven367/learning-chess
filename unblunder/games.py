"""Load monthly archive files into GameRecords: chess.com's Published-Data API JSON, or lichess games that
scripts/fetch_lichess_games.py saved in the same shape."""

from __future__ import annotations

import hashlib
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


def selection_fingerprint(uuids) -> str:
    """A short, order-independent fingerprint of a set of game UUIDs: which reviewed games a saved artifact covers."""
    return hashlib.sha256("\n".join(sorted(set(uuids))).encode()).hexdigest()[:16]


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


# --------------------------------------------------------------------------- where a player's games live
#
# A player is an account: (site, lowercase username). The fetchers write <data>/<site>/<user>/{archives/,
# manifest.json, stats.json}, so the same username on chess.com and lichess never shares a folder.
# Folders from before this layout, <data>/<user>/, stay usable: they are read (and the fetchers keep
# updating them in place) while every game and the manifest in them belong to one site. A legacy folder
# that holds both sites' games is never read or written; fetching again puts that site's games in
# <data>/<site>/<user>/. scripts/fetch_*_games.py mirror `dir_site` and the legacy rule (they are stdlib-only
# standalone scripts and cannot import this package).

SITES = ("chesscom", "lichess")
SITE_NAMES = {"chesscom": "chess.com", "lichess": "lichess"}
MIXED = "mixed"


@dataclass(frozen=True)
class Account:
    site: str | None  # 'chesscom' | 'lichess'; 'mixed' or None only for a legacy <data>/<user>/ folder
    user: str  # lowercase
    root: Path  # holds archives/, manifest.json, stats.json
    legacy: bool = False


def player_dir(data: Path, site: str, user: str) -> Path:
    """Where the fetcher of `site` puts a new player: <data>/<site>/<user>."""
    return Path(data) / site / user.lower()


def dir_site(root: Path) -> str | None:
    """The site of the games under root/archives (and of root/manifest.json): 'chesscom', 'lichess', 'mixed' when
    they disagree, None when there is nothing to tell (no games and no manifest site)."""
    found: set[str] = set()
    try:
        site = json.loads((Path(root) / "manifest.json").read_text(encoding="utf-8")).get("site")
        if site in SITES:
            found.add(site)
    except (OSError, ValueError, AttributeError):
        pass
    for path in sorted((Path(root) / "archives").glob("*.json")):
        try:
            games = json.loads(path.read_text(encoding="utf-8")).get("games") or []
        except (OSError, ValueError, AttributeError):
            continue
        for g in games:
            if isinstance(g, dict):
                found.add("lichess" if "lichess.org" in str(g.get("url", "")) else "chesscom")
        if len(found) > 1:
            break
    return MIXED if len(found) > 1 else next(iter(found), None)


def find_accounts(data: Path) -> list[Account]:
    """Every player under `data`: site folders first, then legacy <data>/<user>/ folders a site folder does not
    already cover (a legacy folder of unknown site is dropped once the same username has a site folder)."""
    data = Path(data)
    if not data.is_dir():
        return []
    out = [Account(site, p.name.lower(), p) for site in SITES if (data / site).is_dir()
           for p in sorted((data / site).iterdir()) if (p / "archives").is_dir()]
    scoped = {(a.site, a.user) for a in out}
    scoped_users = {a.user for a in out}
    for p in sorted(data.iterdir()):
        if p.name in SITES or not (p / "archives").is_dir():
            continue
        user, site = p.name.lower(), dir_site(p)
        if (site, user) in scoped or (site is None and user in scoped_users):
            continue
        out.append(Account(site, user, p, legacy=True))
    return out


def _label(a: Account) -> str:
    where = "chess.com and lichess games mixed" if a.site == MIXED else SITE_NAMES.get(a.site or "", "unknown site")
    return f"{a.user} ({where})"


def find_account(data: Path, user: str | None = None, site: str | None = None) -> Account | None:
    """The one player under `data` matching `user` / `site` (either may be None), or None when nothing matches.
    Raises SystemExit, saying what to pass, when several match or the only match mixes both sites' games."""
    user = user.strip().lower() if user else None
    accs = [a for a in find_accounts(data) if user is None or a.user == user]
    if site:
        accs = [a for a in accs if a.site == site] or [a for a in accs if a.site in (None, MIXED)]
    resolved_users = {a.user for a in accs if a.site != MIXED}
    accs = [a for a in accs if a.site != MIXED or a.user not in resolved_users]
    if len(accs) == 1 and accs[0].site != MIXED:
        a = accs[0]
        return a if a.site else Account(site or "chesscom", a.user, a.root, a.legacy)  # unknown: the old default
    if not accs:
        return None
    mixed = [a for a in accs if a.site == MIXED]
    if mixed:
        a = mixed[0]
        raise SystemExit(
            f"{a.root}/archives holds both chess.com and lichess games, so unblunder will not guess which are "
            f"{a.user}'s. Fetch again with --site chesscom or --site lichess (`unblunder start {a.user} --site ...`): "
            f"each site's games then go to {Path(data)}/<site>/{a.user}/ and the old folder is left as it is.")
    flags = "--site" if len({a.user for a in accs}) == 1 else "--user" + ("" if site else " (and --site)")
    raise SystemExit(f"pass {flags} (found {', '.join(_label(a) for a in accs)} under {data}/)")


def account_for(data: Path, user: str | None = None, site: str | None = None) -> Account:
    """Like `find_account`, but never None: with `user` and `site` given and nothing on disk yet, the folder a fetch
    would create; otherwise SystemExit."""
    a = find_account(data, user, site)
    if a:
        return a
    if user and site:
        return Account(site, user.strip().lower(), player_dir(data, site, user.strip()))
    if user:
        raise SystemExit(f"no games for {user.strip().lower()} under {data}/ (pass --site, or fetch them first)")
    raise SystemExit(f"pass --user (found no {SITE_NAMES[site] + ' ' if site else ''}players under {data}/)")


def detect_user(data_dir: Path, site: str | None = None) -> str:
    """The only player under `data_dir` (optionally only `site`'s); SystemExit when none or several."""
    return account_for(Path(data_dir), None, site).user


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
