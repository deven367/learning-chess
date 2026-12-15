"""`unblunder start | review | extract | patterns | hints | report | all | refresh | web`."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .analysis import analyze_game
from .engine import ReviewError, Settings, find_stockfish, load_review, review_games
from .extract import critical_positions, read_jsonl, save_critical, select_critical, write_puzzles
from .games import SITE_NAMES, SITES, account_for, find_account, load_games, selection_fingerprint
from . import asset_path, report
from .report import build_markdown, render_html

REPO_TEMPLATE = asset_path("reports", "template.html")


def _account(args):
    """The player the command is about: --user / --site, or the only one under --data."""
    return account_for(Path(args.data), args.user, getattr(args, "site", None))


def _games(args, acct=None):
    acct = acct or _account(args)
    arch = acct.root / "archives"
    games = load_games(arch, acct.user, args.time_class, args.since, args.last)
    if not games:
        sys.exit(f"no {args.time_class} games for {acct.user} on {SITE_NAMES.get(acct.site, acct.site)} under {arch}")
    return acct.user, games


def _analyses(games, work):
    out = []
    for g in games:
        rev = load_review(work, g.uuid)
        if rev is None:
            continue
        try:
            out.append(analyze_game(g, rev))
        except ValueError as e:
            print(f"  skipping: {e}", file=sys.stderr)
    return out


def cmd_review(args):
    _, games = _games(args)
    settings = Settings(depth=args.depth, nodes=args.nodes, hash_mb=args.hash)
    print(f"review: {len(games)} {args.time_class} games, {settings.key()}, {args.workers} workers")
    try:
        st = review_games(games, Path(args.work), find_stockfish(args.engine), settings, args.workers, args.force)
    except (ReviewError, OSError) as e:
        raise SystemExit(f"review: {e}") from e
    if st["reviewed"]:
        print(f"review: {st['reviewed']} new games ({st['cached']} cached), {st['positions']} positions in "
              f"{st['seconds']:.1f}s = {st['positions'] / st['seconds']:.0f} pos/s, {st['reviewed'] / st['seconds'] * 60:.1f} games/min")


def cmd_extract(args):
    acct = _account(args)
    user, games = _games(args, acct)
    work = Path(args.work)
    analyses = _analyses(games, work)
    crit = critical_positions(analyses)[: args.max]
    save_critical(crit, work, user, acct.site, args.time_class, analyses)
    out = Path(args.out)
    write_puzzles(crit, out / "puzzles.pgn", out / "puzzles.csv")
    if not crit:
        (work / "hints.jsonl").unlink(missing_ok=True)
    print(f"extract: {len(crit)} critical positions from {len(analyses)} reviewed games -> "
          f"{args.work}/critical_positions.jsonl, {out}/puzzles.pgn, {out}/puzzles.csv")


def cmd_hints(args):
    """Progressive hints (nudge / threat / themes / piece / idea) for the critical positions, from Stockfish."""
    work = Path(args.work)
    source = work / "critical_positions.jsonl"
    if not source.exists():
        sys.exit(f"hints: {source} is missing. Run `unblunder extract` first.")
    records = read_jsonl(source)
    out = work / "hints.jsonl"
    if not records:
        out.unlink(missing_ok=True)
        print("hints: no puzzles or hints generated because there are no extracted critical positions")
        return

    from .hints import generate_hints

    t0 = time.perf_counter()
    guided = Path(args.guided) if args.guided else None
    unguided = Path(args.unguided) if args.unguided else None
    hs = generate_hints(records, out, args.hints_depth, args.workers, getattr(args, "engine", None),
                        work / "hints_cache", guided, unguided)
    print(f"hints: {len(hs)}/{len(records)} positions at depth {args.hints_depth} -> {out} in {time.perf_counter() - t0:.1f}s")


def cmd_patterns(args):
    """Recurring missed/allowed tactical patterns across all reviewed games -> work/patterns.json, <out>/patterns.md."""
    from .patterns import run_patterns, summary_text

    user, games = _games(args)
    engine = None
    if not args.no_engine:
        try:
            engine = find_stockfish(getattr(args, "engine", None))
        except SystemExit as e:
            print(f"patterns: {e}; continuing without null-move threat checks", file=sys.stderr)
    pj = run_patterns(user, games, Path(args.work), Path(args.out), time_class=args.time_class, since=args.since,
                      min_class=args.min_class, min_occ=args.min_occ, min_games=args.min_games, engine_path=engine,
                      threat_depth=args.threat_depth, workers=args.workers, max_engine=args.max_engine)
    e, sec = pj["engine"], pj["seconds"]
    print(f"patterns: {len(games)} {args.time_class} games, labelling {sec['label']}s; null-move threat checks: "
          f"{e['threat_candidates']} candidates, {e['cached']} cached, {e['searched']} searched at depth {args.threat_depth} "
          f"in {sec['engine']}s, {e['skipped_cap']} over the cap, {e['no_engine']} without engine; total {sec['total']}s")
    print(summary_text(pj))
    print(f"patterns: {args.work}/patterns.json, {args.work}/pattern_occurrences.jsonl, {args.out}/patterns.md")


def _load_patterns(args, acct, analyses) -> dict | None:
    """work/patterns.json if it was computed for this player, site, time class and these reviewed games."""
    path = Path(args.work) / "patterns.json"
    if not path.exists():
        return None
    pj = json.loads(path.read_text())
    sel = pj.get("selection") or {}
    if str(pj.get("user", "")).lower() != acct.user.lower() or pj.get("site", "chesscom") != acct.site:
        why = f"is for {pj.get('user')} on {SITE_NAMES.get(pj.get('site', 'chesscom'), pj.get('site'))}"
    elif pj.get("time_class") != args.time_class:
        why = f"is for {pj.get('time_class')} games"
    elif "fingerprint" in sel and sel["fingerprint"] != selection_fingerprint(ga.game.uuid for ga in analyses):
        why = f"covers a different set of reviewed games ({sel.get('games')} there, {len(analyses)} here)"
    elif (pj.get("totals") or {}).get("games") != len(analyses):
        why = f"covers {(pj.get('totals') or {}).get('games')} reviewed games, this report {len(analyses)}"
    else:
        return pj
    print(f"report: {path} {why}; skipping the patterns section (run `unblunder patterns` with the same "
          "--user/--site/--time-class/--since/--last to include it)", file=sys.stderr)
    return None


def cmd_report(args):
    acct = _account(args)
    user, games = _games(args, acct)
    all_games = load_games(acct.root / "archives", user, args.time_class, args.since)
    analyses = _analyses(games, Path(args.work))
    crit = select_critical(Path(args.work), user, games, analyses, args.max,
                           warn=lambda msg: print(f"report: {msg}", file=sys.stderr))
    queen = {r["id"]: r for r in read_jsonl(Path(args.queen))} if args.queen else {}
    if args.queen and not queen:
        print(f"report: {args.queen} missing or empty; continuing without model explanations", file=sys.stderr)
    md, series = build_markdown(user, args.time_class, all_games, analyses, crit, queen, args.study,
                                 _load_patterns(args, acct, analyses))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text(md)
    (out / "report.html").write_text(render_html(md, series, f"Road to {report.goal(all_games[-1].rating if all_games else None)} — {user}", REPO_TEMPLATE))
    print(f"report: {out}/report.md, {out}/report.html ({len(analyses)} reviewed games, {len(queen)} model explanations)")


def cmd_all(args):
    t0 = time.perf_counter()
    for step in (cmd_review, cmd_extract, cmd_patterns, cmd_hints, cmd_report):
        step(args)
    print(f"all: done in {time.perf_counter() - t0:.1f}s")


def cli_command() -> str:
    """Return the command prefix for this installation."""
    if (Path(__file__).resolve().parents[1] / "pyproject.toml").is_file():
        return "uv run unblunder"
    # uvx stores ephemeral tool environments under archive-v0 (or environments-v* in older uv),
    # even with a custom cache.
    env_parent = Path(sys.prefix).resolve().parent.name
    if env_parent == "archive-v0" or env_parent.startswith("environments-v"):
        return "uvx unblunder"
    return "unblunder"


def cmd_start(args):
    """Everything from a username: get Stockfish, fetch your chess.com or lichess games, review, patterns, hints, report."""
    from collections import Counter

    from .refresh import SCRIPTS, fetch_games

    user, data, site = args.username.strip().lower(), Path(args.data), args.site
    site_name = SITE_NAMES[site]
    try:
        find_stockfish(args.engine)
    except SystemExit:
        bin_path = Path("bin/stockfish").resolve()
        print(f"start: no Stockfish found; downloading one into {bin_path.parent}/", flush=True)
        if subprocess.run(
            ["bash", str(SCRIPTS / "get_stockfish.sh")],
            env={**os.environ, "PYTHON": sys.executable, "STOCKFISH_BIN": str(bin_path)},
        ).returncode != 0:
            sys.exit("start: could not download Stockfish for this system. Install it (`brew install stockfish`, "
                     "`sudo apt install stockfish`) or pass --engine PATH, then run this again.")
        args.engine = str(bin_path)

    print(f"start: fetching {user}'s games from {site_name}", flush=True)
    ok, msg = fetch_games(user, data, site=site)
    # only this site's folder: a failed lichess fetch must not fall back to chess.com games of the same name
    acct = account_for(data, user, site)
    arch = acct.root / "archives"
    counts = Counter(g.time_class for g in load_games(arch, user, "all")) if arch.is_dir() else Counter()
    if not counts:
        # a failed first fetch must not leave an empty player (or an empty data/<site>/) behind
        for d in (arch, acct.root, *((acct.root.parent,) if acct.root.parent != data else ())):
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        other = next(s for s in SITES if s != site)
        sys.exit(f"start: no games for {user} on {site_name}" + ("" if ok else f" ({msg})")
                 + f". Check the spelling, and pass --site {other} for a {SITE_NAMES[other]} account.")
    if not ok:
        print(f"start: WARNING the download did not finish ({msg}); continuing with the games on disk", file=sys.stderr)
    tc = args.time_class
    if not tc:
        tc = counts.most_common(1)[0][0]
        print(f"start: analysing your {tc} games ({counts[tc]} of {sum(counts.values())}); change with --time-class")
    args.user, args.site, args.time_class, args.last = user, site, tc, args.last or None

    t0 = time.perf_counter()
    for step in (cmd_review, cmd_extract, cmd_patterns, *(() if args.no_hints else (cmd_hints,)), cmd_report):
        step(args)
    flag = "" if tc == "rapid" else f" --time-class {tc}"
    try:  # name the player only when later commands could not find it alone (several players under --data)
        alone = find_account(data)
    except SystemExit:
        alone = None
    if alone is None or (alone.site, alone.user) != (site, user):
        flag = f" --user {user} --site {site}{flag}"
    cmd = cli_command()
    print(f"start: done in {time.perf_counter() - t0:.0f}s. {user} on {site_name}, {tc} games")
    print(f"  report      {args.out}/report.html")
    print(f"  patterns    {args.out}/patterns.md")
    print(f"  study app   {cmd} web serve{flag}")
    print(f"  later       {cmd} refresh{flag}   (fetches and reviews only new games)")


def cmd_refresh(args):
    """Fetch new games, review only those, refresh patterns + report, publish for the web server / dashboard."""
    from .refresh import run_refresh

    rc = run_refresh(args)
    if rc:
        sys.exit(rc)


def cmd_web(args):
    """Build the static study app bundle; `serve` also starts a local web server."""
    from .web import BundleDestinationError, PROGRESS_DEFAULT, build_bundle, serve

    out = Path(args.out)
    if args.action == "build" or not args.no_build or not (out / "data" / "index.json").exists():
        user, games = _games(args)
        guided = Path(args.guided) if args.guided else None
        unguided = Path(args.queen) if args.queen else None
        hints = Path(args.hints) if args.hints else None
        try:
            st = build_bundle(user, games, Path(args.work), out, guided, unguided, args.max, args.workers,
                              hints_path=hints, time_class=args.time_class, data_dir=Path(args.data))
        except BundleDestinationError as e:
            raise SystemExit(f"web build: {e}") from None
        print(f"web build: {out}/ ({st['reviewed']} reviewed games, {st['positions']} positions: "
              f"{st['hints']} with hints, {st['guided']} guided, {st['unguided']} unguided explanations) in {st['seconds']:.1f}s")
        for name, size in st["sizes"].items():
            print(f"  {name:<28} {size / 1024:>9.1f} KiB")
    if args.action == "serve":
        serve(out, args.host, args.port, progress=Path(args.progress) if args.progress else PROGRESS_DEFAULT,
              strict_port=args.strict_port)


def main(argv=None):
    p = argparse.ArgumentParser(prog="unblunder", description=__doc__)
    p.add_argument("--goal", type=int, help="rating goal shown in the report and study app (default: the next round "
                   "hundred at least 150 above your current rating); goes before the subcommand")
    sub = p.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--user", help="username (default: the only player under --data)")
    common.add_argument("--site", choices=SITES, help="chesscom | lichess (default: the site --user's games are from)")
    common.add_argument("--data", default="data", help="dir holding <site>/<user>/archives/YYYY-MM.json")
    common.add_argument("--work", default="work", help="cache + critical_positions.jsonl dir")
    common.add_argument("--out", default="reports/out", help="report / puzzle output dir")
    common.add_argument("--time-class", default="rapid", help="rapid | blitz | bullet | classical | daily | all")
    common.add_argument("--last", type=int, help="only the N most recent games")
    common.add_argument("--since", help="only games ending on/after YYYY-MM-DD")
    rv = argparse.ArgumentParser(add_help=False)
    rv.add_argument("--workers", type=int, default=min(12, os.cpu_count() or 4),
                    help="parallel single-threaded Stockfish processes (default: 12, or the CPU count if lower)")
    rv.add_argument("--depth", type=int, default=13, help="search depth per position (default 13)")
    rv.add_argument("--nodes", type=int, help="nodes per position (overrides --depth)")
    rv.add_argument("--hash", type=int, default=32, help="hash MB per engine")
    rv.add_argument("--engine", help="Stockfish path (default bin/stockfish, $STOCKFISH, PATH)")
    rv.add_argument("--force", action="store_true", help="re-review games cached with different settings")
    ex = argparse.ArgumentParser(add_help=False)
    ex.add_argument("--max", type=int, default=200, help="max critical positions to write")
    rp = argparse.ArgumentParser(add_help=False)
    rp.add_argument("--queen", help="optional queen_outputs.jsonl to merge by id")
    rp.add_argument("--study", type=int, default=12, help="positions in 'Study these positions'")
    llm = argparse.ArgumentParser(add_help=False)
    llm.add_argument("--guided", default="work/queen_guided.jsonl", help="LLM explanations of Stockfish's move (hint ideas)")
    llm.add_argument("--unguided", default="work/queen_outputs.jsonl", help="unguided LLM output (fallback for hint ideas)")
    hs = argparse.ArgumentParser(add_help=False)  # `hints` subcommand: --depth/--workers are the hint run's own
    hs.add_argument("--depth", dest="hints_depth", type=int, default=18, help="Stockfish depth for hint facts (default 18)")
    hs.add_argument("--workers", type=int, default=8, help="parallel single-threaded Stockfish processes")
    hs.add_argument("--engine", help="Stockfish path (default bin/stockfish, $STOCKFISH, PATH)")
    ha = argparse.ArgumentParser(add_help=False)  # `all`: --depth/--workers already belong to review
    ha.add_argument("--hints-depth", dest="hints_depth", type=int, default=18, help="Stockfish depth for hint facts (default 18)")
    pt = argparse.ArgumentParser(add_help=False)  # `patterns` options shared with `all`
    pt.add_argument("--min-class", choices=("inaccuracy", "mistake", "blunder"), default="mistake",
                    help="weakest error class analysed (default mistake)")
    pt.add_argument("--min-occ", type=int, default=8, help="'repeated' needs at least this many occurrences (default 8)")
    pt.add_argument("--min-games", type=int, default=6, help="... in at least this many games (default 6)")
    pt.add_argument("--threat-depth", type=int, default=10, help="null-move threat search depth (default 10)")
    pt.add_argument("--max-engine", type=int, default=6000, help="max null-move searches per run (newest first)")
    pt.add_argument("--no-engine", action="store_true", help="skip null-move searches (static threat rules only)")
    pw = argparse.ArgumentParser(add_help=False)  # `patterns` alone: its own --workers/--engine
    pw.add_argument("--workers", type=int, help="processes / Stockfish instances (default: all CPUs)")
    pw.add_argument("--engine", help="Stockfish path (default bin/stockfish, $STOCKFISH, PATH)")
    for name, fn, parents in (("review", cmd_review, [common, rv]), ("extract", cmd_extract, [common, ex]),
                              ("patterns", cmd_patterns, [common, pt, pw]),
                              ("hints", cmd_hints, [common, hs, llm]), ("report", cmd_report, [common, ex, rp]),
                              ("all", cmd_all, [common, rv, ex, rp, ha, llm, pt])):
        sp = sub.add_parser(name, parents=parents, help=fn.__doc__)
        sp.set_defaults(func=fn)
    st = sub.add_parser("start", parents=[rv, ex, rp, ha, llm, pt], help=cmd_start.__doc__)
    st.set_defaults(func=cmd_start, since=None)
    st.add_argument("username", help="your chess.com or lichess username")
    st.add_argument("--site", choices=("chesscom", "lichess"), default="chesscom", help="where you play (default chesscom)")
    st.add_argument("--data", default="data", help="dir the games are saved under, as <site>/<user>/archives/YYYY-MM.json")
    st.add_argument("--work", default="work", help="cache + critical_positions.jsonl dir")
    st.add_argument("--out", default="reports/out", help="report / puzzle output dir")
    st.add_argument("--time-class", help="rapid | blitz | bullet | classical | daily (default: the one you play most)")
    st.add_argument("--last", type=int, default=500, help="review only your N most recent games (default 500; 0 = all)")
    st.add_argument("--no-hints", action="store_true", help="skip the study app's progressive hints (saves a few minutes)")
    rf = sub.add_parser("refresh", help=cmd_refresh.__doc__)
    rf.set_defaults(func=cmd_refresh)
    rf.add_argument("--user", help="username (default: the only player under --data)")
    rf.add_argument("--site", choices=SITES, help="chesscom | lichess (default: the site --user's games are from)")
    rf.add_argument("--data", default="data", help="dir holding <site>/<user>/archives/YYYY-MM.json")
    rf.add_argument("--work", default="work", help="review cache / patterns dir (also holds work/.refresh.lock)")
    rf.add_argument("--out", default="reports/out", help="report output dir")
    rf.add_argument("--time-class", default="rapid", help="rapid | blitz | bullet | classical | daily (default rapid)")
    rf.add_argument("--workers", type=int, help="parallel single-threaded Stockfish processes (default: half the CPUs)")
    rf.add_argument("--depth", type=int, default=13, help="search depth per position (default 13)")
    rf.add_argument("--engine", help="Stockfish path (default bin/stockfish, $STOCKFISH, PATH)")
    rf.add_argument("--no-fetch", action="store_true", help="skip the download; use the games on disk")
    rf.add_argument("--publish", default="web/dist", help="dir the web server serves; outputs are copied there "
                                                          "(skipped with a warning if it does not exist)")
    rf.add_argument("--nice", type=int, default=10, help="CPU niceness for the run and its engines (default 10)")
    rf.add_argument("--quiet", action="store_true", help="only the final summary (for systemd)")
    web_common = argparse.ArgumentParser(add_help=False)
    for a in ("--user", "--site", "--data", "--work", "--time-class", "--last", "--since"):
        act = next(x for x in common._actions if a in x.option_strings)
        web_common.add_argument(a, default=act.default, type=act.type, choices=act.choices, help=act.help)
    web_common.add_argument("--out", default="web/dist", help="bundle output dir")
    web_common.add_argument("--guided", default="work/queen_guided.jsonl",
                            help="LLM explanations of Stockfish's move (preferred when present)")
    web_common.add_argument("--hints", default="work/hints.jsonl", help="progressive hints (unblunder hints); optional")
    web_common.add_argument("--queen", default="work/queen_outputs.jsonl", help="unguided LLM output (fallback)")
    web_common.add_argument("--max", type=int, default=300,
                            help="positions when critical_positions.jsonl is missing or is for another player or site")
    web_common.add_argument("--workers", type=int, help="analysis processes (default: all CPUs)")
    wp = sub.add_parser("web", help=cmd_web.__doc__)
    wsub = wp.add_subparsers(dest="action", required=True)
    wsub.add_parser("build", parents=[web_common], help="export the data bundle + app to --out")
    ws = wsub.add_parser("serve", parents=[web_common], help="build, then serve --out over HTTP")
    ws.add_argument("--host", default="127.0.0.1")
    ws.add_argument("--port", type=int, default=8765)
    ws.add_argument("--no-build", action="store_true", help="serve the existing bundle without rebuilding")
    ws.add_argument("--progress", help="study-progress store shared by all browsers via /api/progress "
                                       "(default: work/study_progress.json in the repo)")
    ws.add_argument("--strict-port", action="store_true", help="fail if --port is taken instead of trying the next ports")
    wp.set_defaults(func=cmd_web, no_build=False)
    args = p.parse_args(argv)
    report.GOAL = args.goal
    args.func(args)


if __name__ == "__main__":
    main()
