#!/usr/bin/env python3
"""Download every standard game of a lichess user via the public lichess API.

Usage:
    python3 fetch_lichess_games.py <username> [--out data] [--force] [--max N]

The games are converted to the layout the chess.com fetcher produces, so the rest of the
pipeline reads both sites the same way. Output (under <out>/lichess/<username_lowercase>/; an existing
<out>/<username_lowercase>/ from older versions is updated in place while it holds only lichess games):
    archives/YYYY-MM.json   {"games": [...]} in chess.com's game shape, one file per start month
    stats.json              chess.com-shaped ratings: {"chess_rapid": {"last": {...}, "best": {...}}, ...}
    manifest.json           {username, site: "lichess", fetched_at, months, total_games, counts_by_time_class}

Incremental: a later run only asks lichess for games started after the newest one on disk
(minus two days, for games that were still in progress). --force downloads everything again.

Stdlib only. One request at a time, as the lichess API asks; a 429 waits a full minute.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

API = "https://lichess.org/api"
USER_AGENT = "unblunder-fetch/1.0"  # generic: carries no personal info
TIMEOUT = 60  # seconds without data before a request is retried
MAX_ATTEMPTS = 5
RATE_LIMIT_WAIT = 60  # lichess: after a 429, wait a full minute
OVERLAP_MS = 2 * 86400 * 1000
USER_RE = re.compile(r"^[A-Za-z0-9_-]{2,30}$")
SITE = "lichess"
NETWORK_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, OSError, http.client.HTTPException)

# lichess speed -> the time_class names the pipeline uses (chess.com's, plus "classical")
TIME_CLASS = {"ultraBullet": "bullet", "bullet": "bullet", "blitz": "blitz", "rapid": "rapid",
              "classical": "classical", "correspondence": "daily"}
PERF_TYPES = ",".join(TIME_CLASS)  # standard chess only: leaves the variants out
PERF_OF_CLASS = {"bullet": "bullet", "blitz": "blitz", "rapid": "rapid", "classical": "classical",
                 "daily": "correspondence"}
UNFINISHED = {"created", "started", "aborted", "noStart", "unknownFinish"}
# lichess status -> chess.com result code of the side that lost
LOSS_CODE = {"mate": "checkmated", "resign": "resigned", "outoftime": "timeout", "timeout": "abandoned"}


class FetchError(Exception):
    pass


def opening_url(name: str | None) -> str:
    """'Sicilian Defense: Alapin Variation' -> a URL whose last segment reads 'Sicilian-Defense-Alapin-Variation'
    (the form games.opening_from_url parses)."""
    words = re.sub(r"[^A-Za-z0-9' -]", "", name or "").replace("-", " ").split()
    return "https://lichess.org/opening/" + "-".join(words) if words else ""


def convert(g: dict) -> dict | None:
    """One lichess game (API JSON with pgnInJson) -> chess.com's game shape; None for games the pipeline skips."""
    if g.get("variant") != "standard" or g.get("status") in UNFINISHED or not g.get("pgn"):
        return None
    if g.get("speed") not in TIME_CLASS or "lastMoveAt" not in g:
        return None
    status, winner = g.get("status"), g.get("winner")
    sides = {}
    for color in ("white", "black"):
        p = (g.get("players") or {}).get(color) or {}
        name = (p.get("user") or {}).get("name") or (f"Stockfish level {p['aiLevel']}" if p.get("aiLevel") else "Anonymous")
        if winner == color:
            result = "win"
        elif winner:
            result = LOSS_CODE.get(status, "abandoned")
        else:  # drawn: stalemate, flag fall against bare material, or agreement/repetition/50 moves
            result = {"stalemate": "stalemate", "outoftime": "timevsinsufficient"}.get(status, "agreed")
        sides[color] = {"username": name, "rating": int(p.get("rating") or 0), "result": result}
    clock = g.get("clock") or {}
    if clock.get("initial") is not None:
        tc = f"{clock['initial']}+{clock['increment']}" if clock.get("increment") else str(clock["initial"])
    else:
        tc = f"1/{86400 * int(g.get('daysPerTurn') or 1)}"
    return {
        "url": f"https://lichess.org/{g['id']}",
        "uuid": g["id"],
        "pgn": g["pgn"],
        "time_control": tc,
        "start_time": int(g.get("createdAt", g["lastMoveAt"])) // 1000,
        "end_time": int(g["lastMoveAt"]) // 1000,
        "rated": bool(g.get("rated")),
        "time_class": TIME_CLASS[g["speed"]],
        "rules": "chess",
        "eco": opening_url((g.get("opening") or {}).get("name")),
        "white": sides["white"],
        "black": sides["black"],
    }


def started(game: dict) -> int:
    """Start time in epoch seconds; records without one (a chess.com month file has only end_time) use end_time."""
    return int(game.get("start_time") or game.get("end_time") or 0)


def month_of(game: dict) -> str:
    return datetime.fromtimestamp(game["start_time"], timezone.utc).strftime("%Y-%m")


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def merge_month(arch_dir: Path, ym: str, new: list[dict]) -> int:
    """Add `new` to archives/<ym>.json (replacing games with the same id). Returns the month's game count."""
    path = arch_dir / f"{ym}.json"
    old = json.loads(path.read_text(encoding="utf-8")).get("games", []) if path.exists() else []
    games = {g.get("uuid") or g.get("url"): g for g in old}
    games.update((g["uuid"], g) for g in new)
    ordered = sorted(games.values(), key=started)
    atomic_write(path, json.dumps({"games": ordered}, separators=(",", ":")).encode("utf-8"))
    return len(ordered)


def load_all(arch_dir: Path) -> dict[str, list[dict]]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")).get("games", []) for p in sorted(arch_dir.glob("*.json"))}


def dir_site(root: Path) -> str | None:
    """Site of the games under root/archives and of root/manifest.json: 'chesscom', 'lichess', 'mixed' when they
    disagree, None when there is nothing to tell. Mirrors unblunder/games.py:dir_site."""
    found: set[str] = set()
    try:
        site = json.loads((root / "manifest.json").read_text(encoding="utf-8")).get("site")
        if site in ("chesscom", "lichess"):
            found.add(site)
    except (OSError, ValueError, AttributeError):
        pass
    for path in sorted((root / "archives").glob("*.json")):
        try:
            games = json.loads(path.read_text(encoding="utf-8")).get("games") or []
        except (OSError, ValueError, AttributeError):
            continue
        found.update("lichess" if "lichess.org" in str(g.get("url", "")) else "chesscom"
                     for g in games if isinstance(g, dict))
        if len(found) > 1:
            break
    return "mixed" if len(found) > 1 else next(iter(found), None)


def player_root(out: Path, user: str) -> Path:
    """<out>/<SITE>/<user>, so the same username on chess.com and lichess never shares a folder. A pre-existing
    <out>/<user>/ (the layout before sites were kept apart) is updated in place only while everything in it is
    this site's; a folder with the other site's games, or both, is never touched."""
    scoped, legacy = out / SITE / user, out / user
    if not (scoped / "archives").is_dir() and (legacy / "archives").is_dir() and dir_site(legacy) == SITE:
        return legacy
    return scoped


def _open(url: str, accept: str):
    """urlopen with retries: 429 waits a minute, 5xx and network errors back off; other HTTP errors raise."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    last: Exception | None = None
    for attempt in range(MAX_ATTEMPTS):
        try:
            return urllib.request.urlopen(req, timeout=TIMEOUT)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = RATE_LIMIT_WAIT
            elif 500 <= e.code < 600:
                wait = 2.0 * 2**attempt
            else:
                raise FetchError(f"HTTP {e.code} for {url}") from e
            last = e
        except NETWORK_ERRORS as e:
            last, wait = e, 2.0 * 2**attempt
        if attempt < MAX_ATTEMPTS - 1:
            print(f"  retry {attempt + 1}/{MAX_ATTEMPTS - 1} in {wait:.0f}s ({last})", file=sys.stderr)
            time.sleep(wait)
    raise FetchError(f"giving up on {url} after {MAX_ATTEMPTS} attempts: {last}")


def fetch_user(user: str) -> dict:
    try:
        with _open(f"{API}/user/{user}", "application/json") as resp:
            return json.loads(resp.read())
    except FetchError as e:
        if "HTTP 404" in str(e):
            raise FetchError(f"no lichess user named {user!r}") from e
        raise


def stream_games(user: str, since_ms: int | None, limit: int | None):
    """Yield the user's games as lichess streams them (one JSON object per line): oldest first, or with
    `limit` only the newest `limit` games."""
    q = {"perfType": PERF_TYPES, "pgnInJson": "true", "clocks": "true", "opening": "true", "evals": "false",
         "sort": "dateDesc" if limit else "dateAsc"}
    if since_ms is not None:
        q["since"] = str(since_ms)
    if limit:
        q["max"] = str(limit)
    with _open(f"{API}/games/user/{user}?{urllib.parse.urlencode(q)}", "application/x-ndjson") as resp:
        for line in resp:
            if line.strip():
                yield json.loads(line)


def download(user: str, arch_dir: Path, since_ms: int | None, limit: int | None) -> tuple[int, int]:
    """Stream the games into month files, writing each month as soon as the stream moves past it, so an
    interrupted run keeps what it has and the next one resumes from there. Returns (stored, skipped)."""
    stored = skipped = 0
    last_ms = since_ms
    for attempt in range(MAX_ATTEMPTS):
        month, batch = None, []
        try:
            for raw in stream_games(user, last_ms, limit):
                if limit and stored + skipped >= limit:  # lichess can send a few more than `max`
                    break
                last_ms = max(last_ms or 0, int(raw.get("createdAt", 0)))
                game = convert(raw)
                if game is None:
                    skipped += 1
                    continue
                if month_of(game) != month and batch:
                    print(f"fetched {month}: {merge_month(arch_dir, month, batch)} games", flush=True)
                    batch = []
                month = month_of(game)
                batch.append(game)
                stored += 1
            if batch:
                print(f"fetched {month}: {merge_month(arch_dir, month, batch)} games", flush=True)
            return stored, skipped
        except (*NETWORK_ERRORS, json.JSONDecodeError) as e:  # stream cut: keep the batch, resume after it
            if batch:
                merge_month(arch_dir, month, batch)
            if limit or attempt == MAX_ATTEMPTS - 1:  # a newest-first run cannot resume from `since`
                raise FetchError(f"download interrupted ({e}); run again to resume") from e
            print(f"  stream interrupted ({e}); resuming", file=sys.stderr)
            time.sleep(2.0 * 2**attempt)
    return stored, skipped


def build_stats(profile: dict, user: str, months: dict[str, list[dict]]) -> dict:
    """chess.com-shaped stats.json: current rating from the lichess profile, best from the games on disk."""
    best: dict[str, int] = {}
    for games in months.values():
        for g in games:
            for side in (g.get("white") or {}, g.get("black") or {}):
                if str(side.get("username", "")).lower() == user and g.get("rated") and g.get("time_class"):
                    best[g["time_class"]] = max(best.get(g["time_class"], 0), int(side.get("rating") or 0))
    now = int(time.time())
    stats = {}
    for tclass, perf in PERF_OF_CLASS.items():
        rating = ((profile.get("perfs") or {}).get(perf) or {}).get("rating")
        if rating is not None:
            stats[f"chess_{tclass}"] = {"last": {"rating": rating, "date": now},
                                        "best": {"rating": max(best.get(tclass, 0), rating)}}
    return stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("username")
    ap.add_argument("--out", default="data", help="output root (default: data)")
    ap.add_argument("--force", action="store_true", help="download every game again")
    ap.add_argument("--max", type=int, metavar="N", help="only the N most recent games (a quick first look)")
    args = ap.parse_args(argv)

    if not USER_RE.match(args.username.strip()):
        print(f"error: invalid username {args.username!r}", file=sys.stderr)
        return 2
    try:
        profile = fetch_user(args.username.strip())
    except FetchError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    user = profile.get("id") or args.username.strip().lower()
    root = player_root(Path(args.out), user)
    arch_dir = root / "archives"
    arch_dir.mkdir(parents=True, exist_ok=True)

    newest = max((started(g) for games in load_all(arch_dir).values() for g in games
                  if "lichess.org" in str(g.get("url", ""))), default=None)  # only lichess games set the resume point
    since_ms = None if args.force or newest is None else newest * 1000 - OVERLAP_MS
    print(f"{user}: downloading {'all games' if since_ms is None else 'games since ' + datetime.fromtimestamp(since_ms / 1000, timezone.utc).strftime('%Y-%m-%d')}"
          " from lichess (about 20 games per second)", flush=True)
    failure = None
    try:
        stored, skipped = download(user, arch_dir, since_ms, args.max)
    except FetchError as e:
        failure, stored, skipped = str(e), 0, 0
        print(f"FAILED: {e}", file=sys.stderr)

    months = load_all(arch_dir)
    games = [g for gs in months.values() for g in gs]
    by_class = Counter(g.get("time_class", "unknown") for g in games)
    atomic_write(root / "stats.json", (json.dumps(build_stats(profile, user, months), indent=2) + "\n").encode("utf-8"))
    manifest = {
        "username": user,
        "site": SITE,
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "months": {ym: len(gs) for ym, gs in months.items()},
        "total_games": len(games),
        "counts_by_time_class": dict(sorted(by_class.items())),
    }
    atomic_write(root / "manifest.json", (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))

    print(f"\n{user}: {stored} games downloaded this run ({skipped} unfinished or non-standard skipped); "
          f"total on disk {len(games)}")
    print("by time_class: " + ", ".join(f"{k}={v}" for k, v in sorted(by_class.items())))
    print(f"output: {root}")
    return 1 if failure else 0


if __name__ == "__main__":
    sys.exit(main())
