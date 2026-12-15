"""`unblunder refresh`: keep the recurring-pattern insights current with one command.

fetch new chess.com or lichess games -> Stockfish-review only the new ones -> recurring patterns -> report -> publish.

It deliberately does NOT run extract / hints / web build: the trainer's position deck is frozen, and
rebuilding it would reshuffle the deck and orphan study progress.

Published files (under --publish, default web/dist; skipped with a warning when that dir is missing):
  data/patterns.json   copy of work/patterns.json
  data/insights.json   tiny summary for a dashboard widget (keys documented in the README)
  report.html          copy of reports/out/report.html
  patterns.html        reports/out/patterns.md rendered as a standalone phone-friendly page
"""

from __future__ import annotations

import contextlib
import fcntl
import html
import io
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from . import asset_path
from .engine import ReviewError, Settings, cache_path, find_stockfish, review_games
from .games import SITE_NAMES, account_for, find_account, load_games
from .patterns import practice_display

SCRIPTS = asset_path("scripts")
FETCH_SCRIPTS = {"chesscom": SCRIPTS / "fetch_chesscom_games.py", "lichess": SCRIPTS / "fetch_lichess_games.py"}
INSIGHTS_VERSION = 1


class StepError(Exception):
    """A pipeline step failed; the message says what to look at."""


# --------------------------------------------------------------------------- files


def atomic_write(path: Path, data: bytes | str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


# --------------------------------------------------------------------------- markdown -> html

_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITAL_STAR = re.compile(r"(?<![\*\w])\*(?![\s\*])(.+?)(?<![\s\*])\*(?![\*\w])")
_ITAL_UNDER = re.compile(r"(?<![\w_])_(?![\s_])(.+?)(?<![\s_])_(?![\w_])")


def inline_html(text: str) -> str:
    """Escape `text`, then render [label](http(s) url), **bold**, *italic* and _italic_."""
    esc = html.escape(text, quote=True)
    stash: list[str] = []

    def keep(m):
        stash.append(f'<a href="{m.group(2)}" rel="noopener noreferrer">{m.group(1)}</a>')
        return f"\x00{len(stash) - 1}\x00"

    esc = _LINK.sub(keep, esc)  # stashed so emphasis never rewrites a URL (underscores, stars)
    esc = _BOLD.sub(r"<strong>\1</strong>", esc)
    esc = _ITAL_STAR.sub(r"<em>\1</em>", esc)
    esc = _ITAL_UNDER.sub(r"<em>\1</em>", esc)
    return re.sub(r"\x00(\d+)\x00", lambda m: stash[int(m.group(1))], esc)


PAGE_CSS = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1d2024;--muted:#5d6670;--link:#0b5fd1;--line:#dfe3e8;--card:#f5f7fa}
@media (prefers-color-scheme:dark){:root{--bg:#14171a;--fg:#e6e9ec;--muted:#9aa4ae;--link:#7ab4ff;--line:#2b3138;--card:#1c2025}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:17px/1.55 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:42rem;margin:0 auto;padding:1rem 1rem 3rem}
h1{font-size:1.45rem;line-height:1.25;margin:.4rem 0 .6rem}
h2{font-size:1.15rem;margin:1.8rem 0 .5rem;padding-top:.8rem;border-top:1px solid var(--line)}
h3{font-size:1.02rem;margin:1.2rem 0 .3rem}
p{margin:.6rem 0}
ul{padding-left:1.15rem;margin:.5rem 0}
li{margin:.35rem 0}
a{color:var(--link);overflow-wrap:anywhere}
em{color:var(--muted)}
p>em:only-child{display:block;font-size:.85rem}
"""


def markdown_to_html(md: str, title: str | None = None) -> str:
    """Minimal markdown (headings, bullets, **bold**, *italic*, [links](https://..), paragraphs) -> standalone page."""
    out: list[str] = []
    para: list[str] = []
    in_list = False
    h1: str | None = None

    def flush_para():
        if para:
            out.append(f"<p>{inline_html(' '.join(para))}</p>")
            para.clear()

    def close_list():
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    for raw in md.splitlines():
        line = raw.rstrip()
        m = re.match(r"^(#{1,6})\s+(.*\S)\s*$", line)
        b = re.match(r"^\s*[-*+]\s+(.*\S)\s*$", line)
        if m:
            flush_para()
            close_list()
            level = len(m.group(1))
            if level == 1 and h1 is None:
                h1 = m.group(2)
            out.append(f"<h{level}>{inline_html(m.group(2))}</h{level}>")
        elif b:
            flush_para()
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline_html(b.group(1))}</li>")
        elif not line.strip():
            flush_para()
            close_list()
        else:
            close_list()
            para.append(line.strip())
    flush_para()
    close_list()
    page_title = html.escape(title or re.sub(r"[*_`]", "", h1 or "Chess patterns"))
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{page_title}</title>\n<style>{PAGE_CSS}</style></head>\n<body><main>\n"
        + "\n".join(out)
        + "\n</main></body></html>\n"
    )


# --------------------------------------------------------------------------- insights


def build_insights(pj: dict, stats: dict | None, time_class: str, new_games: int, status: str,
                   detail: str | None, now: datetime | None = None) -> dict:
    """The stable machine summary for a dashboard widget. Keys are documented in the README."""
    now = now or datetime.now(timezone.utc)
    by_key = {p["key"]: p for p in pj.get("patterns", [])}
    top = []
    for t in pj.get("summary", {}).get("top_repeated", [])[:3]:
        full = by_key.get(t["key"], {})
        practice, practice_url = practice_display(full.get("practice") or {}, pj.get("site", "chesscom"))
        top.append({
            "name": t["name"],
            "occurrences": t["occurrences"],
            "games": t["games"],
            "points_per_100": t["points_per_100"],
            "trend": (full.get("trend") or {}).get("direction") or t.get("trend"),
            "arrow": t.get("arrow", ""),
            "themes": t.get("chesscom_themes", []),
            "habit": (full.get("practice") or {}).get("habit", ""),
            "practice": practice,
            "practice_url": practice_url,
        })
    cls = (stats or {}).get(f"chess_{time_class}") or {}
    return {
        "schema_version": INSIGHTS_VERSION,
        "generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of": pj.get("as_of"),
        "user": pj.get("user"),
        "time_class": time_class,
        "rating": (cls.get("last") or {}).get("rating"),
        "peak": (cls.get("best") or {}).get("rating"),
        "games_reviewed": pj.get("totals", {}).get("games"),
        "new_games_this_run": new_games,
        "top": top,
        "last_refresh_status": status,
        "status_detail": detail,
    }


def publish(publish_dir: Path, work: Path, out: Path, insights: dict, log=print) -> list[str]:
    """Copy the outputs where the web server / dashboard read them. Returns the files written."""
    publish_dir = Path(publish_dir)
    if not publish_dir.is_dir():
        log(f"refresh: WARNING publish dir {publish_dir}/ does not exist; skipping publish "
            f"(run `unblunder web build` once, or pass --publish DIR)")
        return []
    written = []
    for src, rel in ((Path(work) / "patterns.json", "data/patterns.json"),
                     (Path(out) / "report.html", "report.html")):
        atomic_write(publish_dir / rel, src.read_bytes())
        written.append(rel)
    md = (Path(out) / "patterns.md").read_text()
    atomic_write(publish_dir / "patterns.html", markdown_to_html(md))
    written.append("patterns.html")
    atomic_write(publish_dir / "data" / "insights.json", json.dumps(insights, indent=2, ensure_ascii=False) + "\n")
    written.append("data/insights.json")
    return written


def mark_failed(publish_dir: Path, step: str, detail: str) -> None:
    """Keep the last good insights but flag the failure so a dashboard shows it."""
    path = Path(publish_dir) / "data" / "insights.json"
    try:
        ins = json.loads(path.read_text())
        ins["last_refresh_status"] = f"failed: {step}"
        ins["status_detail"] = detail
        atomic_write(path, json.dumps(ins, indent=2, ensure_ascii=False) + "\n")
    except (OSError, ValueError):
        pass


# --------------------------------------------------------------------------- steps


def player_site(data: Path, user: str) -> str:
    """The site `user`'s games under `data` come from: data/<site>/<user>/ or a single-site legacy data/<user>/.
    With nothing on disk, a legacy manifest.json's site, else 'chesscom'. SystemExit when the username is on both
    sites (pass --site) or its legacy folder mixes them."""
    acct = find_account(data, user)
    if acct:
        return acct.site
    try:
        site = json.loads((Path(data) / user.lower() / "manifest.json").read_text()).get("site")
    except (OSError, ValueError, AttributeError):
        site = None
    return site if site in FETCH_SCRIPTS else "chesscom"


def fetch_games(user: str, data: Path, quiet: bool = False, site: str | None = None) -> tuple[bool, str]:
    """Run the incremental scraper of the player's site (default: the one that fetched them before, else chess.com).
    Returns (ok, message); never raises on network trouble."""
    cmd = [sys.executable, str(FETCH_SCRIPTS[site or player_site(data, user)]), user, "--out", str(data)]
    try:
        r = subprocess.run(cmd, capture_output=quiet, text=True, timeout=1800)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"{type(e).__name__}: {e}"
    if r.returncode != 0:
        tail = (r.stderr or "").strip().splitlines()[-1:] if quiet else []
        return False, f"scraper exit {r.returncode}" + (f": {tail[0]}" if tail else "")
    return True, "ok"


def _uuids(data: Path, user: str, time_class: str, site: str | None = None) -> set[str]:
    try:
        acct = find_account(data, user, site)
    except SystemExit:  # e.g. only a legacy folder that mixes both sites: nothing of this account's yet
        return set()
    arch = acct.root / "archives" if acct else None
    return {g.uuid for g in load_games(arch, user, time_class)} if arch and arch.is_dir() else set()


def _top_text(pj: dict) -> list[str]:
    return [f"  {t['rank']}. {t['name']}: {t['occurrences']}x in {t['games']} games, ~{t['points_per_100']} pts/100 games "
            f"{t.get('arrow', '')}" for t in pj.get("summary", {}).get("top_repeated", [])[:3]]


def run_refresh(args, log=print) -> int:
    """Run all steps; returns the process exit code (0 ok, 1 a step failed)."""
    work, out, data = Path(args.work), Path(args.out), Path(args.data)
    work.mkdir(parents=True, exist_ok=True)
    lock_fd = open(work / ".refresh.lock", "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("refresh: already running (work/.refresh.lock is held); exiting")
        lock_fd.close()
        return 0
    try:
        return _run_locked(args, work, out, data, log)
    finally:
        lock_fd.close()  # releases the flock


def _run_locked(args, work: Path, out: Path, data: Path, log) -> int:
    quiet = args.quiet
    plog = (lambda *a, **k: None) if quiet else log
    workers = args.workers or max(1, (os.cpu_count() or 2) // 2)
    if args.nice:
        try:
            os.nice(args.nice)  # engine child processes inherit it
        except OSError as e:
            log(f"refresh: WARNING could not lower priority: {e}")
    tc = args.time_class
    timings: dict[str, float] = {}
    status, detail = "ok", None
    new_games = 0
    t_all = time.perf_counter()
    step = "start"

    def timed(name):
        nonlocal step
        step = name
        return time.perf_counter()

    try:
        timed("review" if args.no_fetch else "fetch")
        site = getattr(args, "site", None)
        if args.user:
            user = args.user.strip().lower()
            site = site or player_site(data, user)  # SystemExit when the username is on both sites
        else:  # the only (site, player) under --data, optionally only --site's
            acct = account_for(data, None, site)
            user, site = acct.user, acct.site
        # 1. fetch (a network failure is not fatal: continue with the data on disk)
        if args.no_fetch:
            plog("refresh: fetch skipped (--no-fetch)")
        else:
            t = timed("fetch")
            before = _uuids(data, user, tc, site)
            ok, msg = fetch_games(user, data, quiet, site=site)
            new_games = len(_uuids(data, user, tc, site) - before)
            timings["fetch"] = time.perf_counter() - t
            if not ok:
                status, detail = "fetch_failed", msg
                log(f"refresh: WARNING fetch failed ({msg}); continuing with the games already on disk")

        # 2. review only games without a cache entry
        t = timed("review")
        acct = account_for(data, user, site)  # this site's folder only: never another site's games
        arch = acct.root / "archives"
        games = load_games(arch, user, tc) if arch.is_dir() else []
        # after `start --last N` only recent games are reviewed: do not reach further back than the oldest of them
        oldest = min((g.end_time for g in games if cache_path(work, g.uuid).exists()), default=None)
        if oldest is not None:
            games = [g for g in games if g.end_time >= oldest]
        if not games:
            raise StepError(f"no {tc} games for {user} on {SITE_NAMES[site]} under {arch}"
                            + ("; run without --no-fetch or check the network" if args.no_fetch else ""))
        engine = find_stockfish(args.engine)
        st = review_games(games, work, engine, Settings(depth=args.depth), workers, log=plog)
        reviewed = st["reviewed"]
        if st.get("failed"):
            fail_note = f"{st['failed']} game{'s' if st['failed'] != 1 else ''} failed review"
            if status == "ok":
                status, detail = "review_partial", fail_note
            else:
                detail = f"{detail}; {fail_note}" if detail else fail_note
        timings["review"] = time.perf_counter() - t

        # 3. recurring patterns (reads the cached reviews; cheap and incremental)
        t = timed("patterns")
        from .patterns import run_patterns

        pj = run_patterns(user, games, work, out, time_class=tc, engine_path=engine, workers=workers, log=plog)
        timings["patterns"] = time.perf_counter() - t

        # 4. report (with model explanations when queen_outputs.jsonl exists)
        t = timed("report")
        from .cli import cmd_report

        queen = work / "queen_outputs.jsonl"
        rargs = SimpleNamespace(user=user, site=site, data=str(data), work=str(work), out=str(out), time_class=tc, last=None,
                                since=None, max=200, study=12, queen=str(queen) if queen.exists() else None)
        with contextlib.redirect_stdout(io.StringIO() if quiet else sys.stdout):
            cmd_report(rargs)
        timings["report"] = time.perf_counter() - t

        # 5. publish
        t = timed("publish")
        stats_path = acct.root / "stats.json"
        stats = json.loads(stats_path.read_text()) if stats_path.exists() else None
        insights = build_insights(pj, stats, tc, new_games, status, detail)
        written = publish(Path(args.publish), work, out, insights, log)
        timings["publish"] = time.perf_counter() - t
    except (StepError, ReviewError, SystemExit, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        msg = e.code if isinstance(e, SystemExit) and e.code not in (None, 0) else str(e) or type(e).__name__
        print(f"refresh: FAILED at step '{step}': {msg}", file=sys.stderr)
        if step in ("review", "patterns", "report", "publish") and Path(args.publish).is_dir():
            mark_failed(Path(args.publish), step, str(msg))
        return 1

    total = time.perf_counter() - t_all
    failed_part = f", {st['failed']} failed" if st.get("failed") else ""
    log(f"refresh: {user} {tc}: {new_games} new games fetched, {reviewed} reviewed this run "
        f"({st['cached']} already cached{failed_part}), {pj['totals']['games']} games in the patterns, status {status}")
    log("refresh: seconds " + ", ".join(f"{k} {v:.1f}" for k, v in timings.items()) + f", total {total:.1f}")
    log("refresh: top patterns")
    for line in _top_text(pj):
        log(line)
    if written:
        log(f"refresh: published {', '.join(written)} -> {args.publish}/")
    return 0
