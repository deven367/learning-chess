"""`chess-learning review | extract | hints | report | all | web`."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from .analysis import analyze_game
from .engine import Settings, find_stockfish, load_review, review_games
from .extract import critical_positions, read_jsonl, write_jsonl, write_puzzles
from .games import detect_user, load_games
from .report import build_markdown, render_html

REPO_TEMPLATE = Path(__file__).resolve().parents[1] / "reports" / "template.html"


def _games(args):
    user = args.user or detect_user(Path(args.data))
    games = load_games(Path(args.data) / user / "archives", user, args.time_class, args.since, args.last)
    if not games:
        sys.exit(f"no {args.time_class} games for {user} under {args.data}/{user}/archives")
    return user, games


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
    st = review_games(games, Path(args.work), find_stockfish(args.engine), settings, args.workers, args.force)
    if st["reviewed"]:
        print(f"review: {st['reviewed']} new games ({st['cached']} cached), {st['positions']} positions in "
              f"{st['seconds']:.1f}s = {st['positions'] / st['seconds']:.0f} pos/s, {st['reviewed'] / st['seconds'] * 60:.1f} games/min")


def cmd_extract(args):
    _, games = _games(args)
    analyses = _analyses(games, Path(args.work))
    crit = critical_positions(analyses)[: args.max]
    write_jsonl(crit, Path(args.work) / "critical_positions.jsonl")
    out = Path(args.out)
    write_puzzles(crit, out / "puzzles.pgn", out / "puzzles.csv")
    print(f"extract: {len(crit)} critical positions from {len(analyses)} reviewed games -> "
          f"{args.work}/critical_positions.jsonl, {out}/puzzles.pgn, {out}/puzzles.csv")


def cmd_hints(args):
    """Progressive hints (nudge / threat / themes / piece / idea) for the critical positions, from Stockfish."""
    from .hints import generate_hints

    work = Path(args.work)
    records = read_jsonl(work / "critical_positions.jsonl")
    if not records:
        sys.exit(f"hints: {work}/critical_positions.jsonl is missing or empty; run `chess-learning extract` first")
    t0 = time.perf_counter()
    guided = Path(args.guided) if args.guided else None
    unguided = Path(args.unguided) if args.unguided else None
    out = work / "hints.jsonl"
    hs = generate_hints(records, out, args.hints_depth, args.workers, getattr(args, "engine", None),
                        work / "hints_cache", guided, unguided)
    print(f"hints: {len(hs)}/{len(records)} positions at depth {args.hints_depth} -> {out} in {time.perf_counter() - t0:.1f}s")


def cmd_report(args):
    user, games = _games(args)
    all_games = load_games(Path(args.data) / user / "archives", user, args.time_class, args.since)
    analyses = _analyses(games, Path(args.work))
    crit_path = Path(args.work) / "critical_positions.jsonl"
    crit = read_jsonl(crit_path) or critical_positions(analyses)[: args.max]
    queen = {r["id"]: r for r in read_jsonl(Path(args.queen))} if args.queen else {}
    if args.queen and not queen:
        print(f"report: {args.queen} missing or empty; continuing without model explanations", file=sys.stderr)
    md, series = build_markdown(user, args.time_class, all_games, analyses, crit, queen, args.study)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text(md)
    (out / "report.html").write_text(render_html(md, series, f"Road to 1500 — {user}", REPO_TEMPLATE))
    print(f"report: {out}/report.md, {out}/report.html ({len(analyses)} reviewed games, {len(queen)} model explanations)")


def cmd_all(args):
    t0 = time.perf_counter()
    for step in (cmd_review, cmd_extract, cmd_hints, cmd_report):
        step(args)
    print(f"all: done in {time.perf_counter() - t0:.1f}s")


def cmd_web(args):
    """Build the static study app bundle; `serve` also starts a local web server."""
    from .web import PROGRESS_DEFAULT, build_bundle, serve

    out = Path(args.out)
    if args.action == "build" or not args.no_build or not (out / "data" / "index.json").exists():
        user, games = _games(args)
        guided = Path(args.guided) if args.guided else None
        unguided = Path(args.queen) if args.queen else None
        hints = Path(args.hints) if args.hints else None
        st = build_bundle(user, games, Path(args.work), out, guided, unguided, args.max, args.workers, hints_path=hints)
        print(f"web build: {out}/ ({st['reviewed']} reviewed games, {st['positions']} positions: "
              f"{st['hints']} with hints, {st['guided']} guided, {st['unguided']} unguided explanations) in {st['seconds']:.1f}s")
        for name, size in st["sizes"].items():
            print(f"  {name:<28} {size / 1024:>9.1f} KiB")
    if args.action == "serve":
        serve(out, args.host, args.port, progress=Path(args.progress) if args.progress else PROGRESS_DEFAULT,
              strict_port=args.strict_port)


def main(argv=None):
    p = argparse.ArgumentParser(prog="chess-learning", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--user", help="chess.com username (default: the only player under --data)")
    common.add_argument("--data", default="data", help="dir holding <user>/archives/YYYY-MM.json")
    common.add_argument("--work", default="work", help="cache + critical_positions.jsonl dir")
    common.add_argument("--out", default="reports/out", help="report / puzzle output dir")
    common.add_argument("--time-class", default="rapid", help="rapid | blitz | bullet | daily | all")
    common.add_argument("--last", type=int, help="only the N most recent games")
    common.add_argument("--since", help="only games ending on/after YYYY-MM-DD")
    rv = argparse.ArgumentParser(add_help=False)
    rv.add_argument("--workers", type=int, default=12, help="parallel single-threaded Stockfish processes")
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
    for name, fn, parents in (("review", cmd_review, [common, rv]), ("extract", cmd_extract, [common, ex]),
                              ("hints", cmd_hints, [common, hs, llm]), ("report", cmd_report, [common, ex, rp]),
                              ("all", cmd_all, [common, rv, ex, rp, ha, llm])):
        sp = sub.add_parser(name, parents=parents, help=fn.__doc__)
        sp.set_defaults(func=fn)
    web_common = argparse.ArgumentParser(add_help=False)
    for a in ("--user", "--data", "--work", "--time-class", "--last", "--since"):
        act = next(x for x in common._actions if a in x.option_strings)
        web_common.add_argument(a, default=act.default, type=act.type, help=act.help)
    web_common.add_argument("--out", default="web/dist", help="bundle output dir")
    web_common.add_argument("--guided", default="work/queen_guided.jsonl",
                            help="LLM explanations of Stockfish's move (preferred when present)")
    web_common.add_argument("--hints", default="work/hints.jsonl", help="progressive hints (chess-learning hints); optional")
    web_common.add_argument("--queen", default="work/queen_outputs.jsonl", help="unguided LLM output (fallback)")
    web_common.add_argument("--max", type=int, default=300, help="positions when critical_positions.jsonl is missing")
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
    args.func(args)


if __name__ == "__main__":
    main()
