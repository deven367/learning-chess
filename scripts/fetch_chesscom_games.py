#!/usr/bin/env python3
"""Download every game of a chess.com user via the public Published-Data API.

Usage:
    python3 fetch_chesscom_games.py <username> [--out data] [--force] [--since YYYY-MM]

Output layout (under <out>/chesscom/<username_lowercase>/; an existing <out>/<username_lowercase>/ from
older versions is updated in place while it holds only chess.com games):
    archives/YYYY-MM.json   month JSON exactly as returned by the API
    stats.json              /pub/player/{user}/stats response
    games.pgn               all games' `pgn` fields, chronological, blank-line separated
    manifest.json           {username, site: "chesscom", fetched_at, months, total_games, counts_by_time_class}

Incremental: months already on disk are skipped, except the most recent archive
month and the current UTC month, which are always re-fetched. --force refetches all.

Stdlib only. Requests are strictly serial (chess.com 429s parallel calls) with
exponential backoff on 429/5xx/network errors.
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
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

API = "https://api.chess.com/pub/player"
# chess.com's Cloudflare returns 403 for custom/unknown User-Agents (and curl's),
# but allows urllib's stock UA, which is generic and carries no personal info.
USER_AGENT = f"Python-urllib/{sys.version_info.major}.{sys.version_info.minor}"
TIMEOUT = 30  # seconds per request
MAX_ATTEMPTS = 6
BACKOFF_BASE = 2.0  # seconds; doubles each retry
POLITE_DELAY = 0.25  # seconds between successful requests
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
USER_RE = re.compile(r"^[A-Za-z0-9_-]+$")
SITE = "chesscom"


class FetchError(Exception):
    pass


def http_get(url: str) -> bytes:
    """GET url, retrying 429/5xx/network errors with exponential backoff."""
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    last: Exception | None = None
    for attempt in range(MAX_ATTEMPTS):
        wait = BACKOFF_BASE * (2**attempt)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                data = resp.read()
            time.sleep(POLITE_DELAY)
            return data
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 429 or 500 <= e.code < 600:
                ra = e.headers.get("Retry-After") if e.headers else None
                if ra and ra.isdigit():
                    wait = max(wait, float(ra))
            else:
                raise FetchError(f"HTTP {e.code} for {url}") from e
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError,
                http.client.HTTPException) as e:
            last = e
        if attempt < MAX_ATTEMPTS - 1:
            print(f"  retry {attempt + 1}/{MAX_ATTEMPTS - 1} in {wait:.0f}s "
                  f"({last}) {url}", file=sys.stderr)
            time.sleep(wait)
    raise FetchError(f"giving up on {url} after {MAX_ATTEMPTS} attempts: {last}")


def month_complete(path: Path, ym: str) -> bool:
    """True if the file was written after month `ym` ended (+1 day grace for late
    indexing), i.e. it cannot still be missing games from that month."""
    y, m = map(int, ym.split("-"))
    end = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=timezone.utc)
    return path.stat().st_mtime >= end.timestamp() + 86400


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def fetch_json(url: str) -> tuple[bytes, dict]:
    raw = http_get(url)
    try:
        return raw, json.loads(raw)
    except json.JSONDecodeError as e:
        raise FetchError(f"invalid JSON from {url}: {e}") from e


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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("username")
    ap.add_argument("--out", default="data", help="output root (default: data)")
    ap.add_argument("--force", action="store_true", help="refetch every month")
    ap.add_argument("--since", metavar="YYYY-MM",
                    help="only fetch months >= this (existing files are still "
                         "included in games.pgn/manifest)")
    args = ap.parse_args(argv)

    user = args.username.strip().lower()
    if not USER_RE.match(user):
        print(f"error: invalid username {args.username!r}", file=sys.stderr)
        return 2
    if args.since and not MONTH_RE.match(args.since):
        print("error: --since must be YYYY-MM", file=sys.stderr)
        return 2

    root = player_root(Path(args.out), user)
    arch_dir = root / "archives"
    arch_dir.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []

    # 1. archive list
    try:
        _, idx = fetch_json(f"{API}/{user}/games/archives")
    except FetchError as e:
        print(f"error: cannot list archives: {e}", file=sys.stderr)
        return 1
    months: dict[str, str] = {}
    for url in idx.get("archives", []):
        m = re.search(r"/games/(\d{4})/(\d{2})/?$", url)
        if m:
            months[f"{m.group(1)}-{m.group(2)}"] = url
    ordered = sorted(months)
    if not ordered:
        print(f"error: no archives for {user}", file=sys.stderr)
        return 1

    # 2. fetch months
    current = datetime.now(timezone.utc).strftime("%Y-%m")
    always = {ordered[-1], current}
    fetched, skipped = [], []
    for ym in ordered:
        if args.since and ym < args.since:
            continue
        path = arch_dir / f"{ym}.json"
        if (path.exists() and not args.force and ym not in always
                and month_complete(path, ym)):
            skipped.append(ym)
            continue
        try:
            raw, data = fetch_json(months[ym])
            if not isinstance(data.get("games"), list):
                raise FetchError(f"no 'games' list in {months[ym]}")
            atomic_write(path, raw)
            fetched.append(ym)
            print(f"fetched {ym}: {len(data['games'])} games")
        except FetchError as e:
            failures.append(f"{ym}: {e}")
            print(f"FAILED {ym}: {e}", file=sys.stderr)

    # 3. stats
    try:
        raw, _ = fetch_json(f"{API}/{user}/stats")
        atomic_write(root / "stats.json", raw)
    except FetchError as e:
        failures.append(f"stats: {e}")
        print(f"FAILED stats: {e}", file=sys.stderr)

    # 4. aggregate from everything on disk that the archive list knows about
    month_counts: dict[str, int] = {}
    games: list[dict] = []
    for ym in ordered:
        path = arch_dir / f"{ym}.json"
        if not path.exists():
            continue
        g = json.loads(path.read_text(encoding="utf-8")).get("games", [])
        month_counts[ym] = len(g)
        games.extend(g)
    games.sort(key=lambda g: g.get("end_time", 0))
    no_pgn = sum(1 for g in games if not g.get("pgn"))
    pgn = "\n\n".join(g["pgn"].strip() for g in games if g.get("pgn"))
    atomic_write(root / "games.pgn", (pgn + "\n" if pgn else "").encode("utf-8"))

    by_class = Counter(g.get("time_class", "unknown") for g in games)
    manifest = {
        "username": user,
        "site": SITE,
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "months": month_counts,
        "total_games": len(games),
        "counts_by_time_class": dict(sorted(by_class.items())),
    }
    atomic_write(root / "manifest.json",
                 (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))

    # 5. summary
    print(f"\n{user}: months fetched {len(fetched)}, skipped {len(skipped)}, "
          f"failed {len(failures)}; total games {len(games)}"
          + (f" ({no_pgn} without pgn)" if no_pgn else ""))
    print("by time_class: " + ", ".join(f"{k}={v}" for k, v in sorted(by_class.items())))
    print(f"output: {root}")
    if failures:
        print("failures:\n  " + "\n  ".join(failures), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
