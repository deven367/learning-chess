"""Issue #4: the report's patterns and the study app's puzzles must come from the games the command selected.

Saved work/patterns.json and work/critical_positions.jsonl can be left over from another player, site, time class or
a wider selection in the same --work folder; `report` and `web build` must check them, and every indexed puzzle must
resolve to an exported game file and ply."""

import json
import re
import shutil
from pathlib import Path

import chess
import pytest

from unblunder.cli import main
from unblunder.engine import find_stockfish
from unblunder.extract import CRITICAL_META
from unblunder.games import load_games, selection_fingerprint

FIXTURES = Path(__file__).parent / "fixtures" / "data"
REPO = Path(__file__).resolve().parents[1]
USER = "martin9987"


def _stockfish():
    try:
        return find_stockfish(str(REPO / "bin" / "stockfish"))
    except SystemExit:
        return None


def fake_review(game) -> dict:
    """Evals swing +-300 cp every 7 plies (both sides blunder); the 'best' move is the first other legal move."""
    moves, _ = game.moves_and_clocks
    board = chess.Board(game.initial_fen)
    evals, pvs = [], []
    for i in range(len(moves) + 1):
        evals.append(300 if (i // 7) % 2 == 0 else -300)
        if i < len(moves):
            other = sorted((m for m in board.legal_moves if m != moves[i]), key=lambda m: m.uci())
            pvs.append([other[0].uci()] if other else [])
            board.push(moves[i])
        else:
            pvs.append([])
    return {"uuid": game.uuid, "settings": {"depth": 1}, "evals": evals, "pvs": pvs}


def _write_account(data: Path, site: str, user: str, edit) -> Path:
    arch = data / site / user / "archives"
    arch.mkdir(parents=True)
    for p in sorted((FIXTURES / USER / "archives").glob("*.json")):
        doc = json.loads(p.read_text())
        doc["games"] = [edit(g) for g in doc["games"]]
        (arch / p.name).write_text(json.dumps(doc))
    return arch


def _to_lichess(g: dict) -> dict:
    g = json.loads(json.dumps(g))
    g["uuid"] = "li" + g["uuid"].replace("-", "")[:8]
    g["url"] = f"https://lichess.org/{g['uuid']}"
    return g


def _rival(g: dict) -> dict:
    """The same game seen from the opponent's side: same UUID, the other colour."""
    g = json.loads(json.dumps(g))
    side = "white" if g["black"]["username"].lower() == USER else "black"
    g["pgn"] = re.sub(rf'\[{side.title()} "[^"]*"\]', f'[{side.title()} "rival"]', g["pgn"])
    g[side]["username"] = "rival"
    return g


def _blitz(g: dict) -> dict:
    return {**g, "time_class": "blitz" if g["time_class"] == "bullet" else g["time_class"]}


@pytest.fixture
def ws(tmp_path):
    """One --work folder shared by martin9987 on chess.com (18 rapid, 2 blitz) and lichess, and a rival who played
    martin9987's chess.com games from the other side; fake reviews for all of them."""
    data = tmp_path / "data"
    accounts = {("chesscom", USER): _write_account(data, "chesscom", USER, _blitz),
                ("lichess", USER): _write_account(data, "lichess", USER, lambda g: _to_lichess(_blitz(g))),
                ("chesscom", "rival"): _write_account(data, "chesscom", "rival", lambda g: _rival(_blitz(g)))}
    (tmp_path / "work" / "review").mkdir(parents=True)
    for (_, user), arch in accounts.items():
        for g in load_games(arch, user, "all"):
            (tmp_path / "work" / "review" / f"{g.uuid}.json").write_text(json.dumps(fake_review(g)))
    return tmp_path


def _args(tmp: Path, user=USER, site="chesscom", out="out", *rest) -> list[str]:
    return ["--data", str(tmp / "data"), "--work", str(tmp / "work"), "--out", str(tmp / out), "--user", user,
            "--site", site, *rest]


def _web(tmp: Path, *argv, out="dist") -> list[str]:
    return ["web", "build", "--data", str(tmp / "data"), "--work", str(tmp / "work"), "--out", str(tmp / out),
            "--workers", "1", "--guided", str(tmp / "none1.jsonl"), "--queen", str(tmp / "none2.jsonl"),
            "--hints", str(tmp / "none3.jsonl"), *argv]


def _saved(tmp: Path) -> list[dict]:
    return [json.loads(line) for line in (tmp / "work" / "critical_positions.jsonl").read_text().splitlines()]


def check_bundle(out: Path, games) -> list[dict]:
    """Every indexed position resolves to its exported game file and ply, and is the player's own move there."""
    index = json.loads((out / "data" / "index.json").read_text())
    by = {g.uuid: g for g in games}
    files = {p.stem for p in (out / "data" / "games").glob("*.json")}
    listing = {row["uuid"] for row in json.loads((out / "data" / "games.json").read_text())}
    assert files == listing and files <= set(by)
    for p in index["positions"]:
        path = out / "data" / "games" / f"{p['uuid']}.json"
        assert path.is_file(), f"{p['id']} has no game file"
        game = json.loads(path.read_text())
        d = game["positions"][str(p["ply"])]
        assert d["id"] == p["id"] == f"{p['uuid']}:{p['ply']}"
        assert d["fen"] == game["fens"][p["ply"]] and d["played_uci"] == game["uci"][p["ply"]]
        assert d["color"] == by[p["uuid"]].color and chess.Board(d["fen"]).turn == (d["color"] == "white")
    assert index["meta"]["positions"] == len(index["positions"])
    return index["positions"]


def _report(tmp: Path, out="out") -> str:
    return (tmp / out / "report.md").read_text()


def _reviewed(md: str) -> int:
    return int(re.search(r"Stockfish-reviewed: \*\*(\d+)\*\*", md).group(1))


# ------------------------------------------------------------------------------------- the issue as reported


def test_issue_4_reproduction_with_stockfish(tmp_path, capsys):
    sf = _stockfish()
    if not sf:
        pytest.skip("no Stockfish binary (run scripts/get_stockfish.sh)")
    args = ["--data", str(FIXTURES), "--work", str(tmp_path / "work"), "--out", str(tmp_path / "out")]
    main(["review", *args, "--depth", "4", "--workers", "2", "--engine", sf])
    main(["extract", *args])
    main(["patterns", *args, "--no-engine"])
    capsys.readouterr()
    main(["report", *args, "--last", "1"])
    err = capsys.readouterr().err
    md = _report(tmp_path)
    assert _reviewed(md) == 1
    # the 18-game patterns are not shown next to a 1-game report
    assert "## Recurring patterns" not in md and "skipping the patterns section" in err and "18" in err
    games = load_games(FIXTURES / USER / "archives", USER)
    main(["web", "build", *args[:4], "--out", str(tmp_path / "dist"), "--last", "1", "--workers", "1",
          "--guided", str(tmp_path / "x"), "--queen", str(tmp_path / "y"), "--hints", str(tmp_path / "z")])
    positions = check_bundle(tmp_path / "dist", games)
    last = games[-1].uuid
    assert {p["uuid"] for p in positions} <= {last}
    saved = [r["id"] for r in _saved(tmp_path) if r["id"].startswith(last + ":")]
    if saved:  # the extracted positions of that game, with their ids (hints and model outputs match them)
        assert [p["id"] for p in positions] == saved
    # patterns for the same selection are shown again
    main(["patterns", *args, "--no-engine", "--last", "1"])
    main(["report", *args, "--last", "1"])
    md = _report(tmp_path)
    assert "## Recurring patterns" in md
    pj = json.loads((tmp_path / "work" / "patterns.json").read_text())
    assert pj["totals"]["games"] == pj["selection"]["games"] == 1
    assert pj["selection"]["fingerprint"] == selection_fingerprint([last])


# ------------------------------------------------------------------------------------- narrower selections


def _selected(tmp: Path, narrow: list[str]):
    opt = dict(zip(narrow[::2], narrow[1::2]))
    return load_games(tmp / "data" / "chesscom" / USER / "archives", USER, since=opt.get("--since"),
                      last=int(opt["--last"]) if "--last" in opt else None)


@pytest.mark.parametrize("narrow", [["--last", "3"], ["--since", "2026-11-04"]])
def test_narrower_selection_reuses_matching_saved_positions(ws, capsys, narrow):
    main(["extract", *_args(ws)])
    main(["patterns", *_args(ws), "--no-engine"])
    saved = _saved(ws)
    meta = json.loads((ws / "work" / CRITICAL_META).read_text())
    assert (meta["user"], meta["site"], meta["count"], meta["games"]) == (USER, "chesscom", len(saved), 18)
    games = load_games(ws / "data" / "chesscom" / USER / "archives", USER)
    picked = {g.uuid for g in _selected(ws, narrow)}
    capsys.readouterr()
    main(["report", *_args(ws), *narrow])
    err = capsys.readouterr().err
    md = _report(ws)
    assert _reviewed(md) == len(picked) < 18
    assert "## Recurring patterns" not in md and "skipping the patterns section" in err
    main(_web(ws, "--user", USER, "--site", "chesscom", *narrow))
    positions = check_bundle(ws / "dist", games)
    # exactly the saved positions of the selected games, in the saved order
    assert [p["id"] for p in positions] == [r["id"] for r in saved if r["id"].rsplit(":", 1)[0] in picked]
    assert positions and {p["uuid"] for p in positions} <= picked
    # once the patterns are recomputed for the same selection, the report shows them
    main(["patterns", *_args(ws), "--no-engine", *narrow])
    main(["report", *_args(ws), *narrow])
    assert "## Recurring patterns" in _report(ws)


def test_wider_selection_keeps_the_extracted_deck(ws, capsys):
    """After `extract --last 1` the deck is that game's positions; a wider report or bundle shows that deck (as a
    refresh does), not positions nobody extracted."""
    main(["extract", *_args(ws), "--last", "1"])
    saved = _saved(ws)
    capsys.readouterr()
    main(_web(ws, "--user", USER, "--site", "chesscom"))
    assert "recomputing" not in capsys.readouterr().err
    games = load_games(ws / "data" / "chesscom" / USER / "archives", USER)
    assert [p["id"] for p in check_bundle(ws / "dist", games)] == [r["id"] for r in saved]
    main(["report", *_args(ws)])
    md = _report(ws)
    assert _reviewed(md) == 18 and "## Study these positions" in md


def test_selected_games_cut_by_max_are_recomputed(ws, capsys):
    """extract --max 1 kept one position; a selection without that game still gets its own positions."""
    from unblunder.web import build_bundle

    games = load_games(ws / "data" / "chesscom" / USER / "archives", USER)
    main(["extract", *_args(ws), "--max", "1"])
    (only,) = _saved(ws)
    rest = [g for g in games if g.uuid != only["id"].rsplit(":", 1)[0]]
    capsys.readouterr()
    st = build_bundle(USER, rest, ws / "work", ws / "dist", workers=1, log=lambda *a: None)
    assert "recomputing" in capsys.readouterr().err
    positions = check_bundle(ws / "dist", rest)
    assert st["positions"] == len(positions) > 1 and only["id"] not in {p["id"] for p in positions}


# ------------------------------------------------------------------------------------- switching accounts


def test_switching_site_ignores_the_other_sites_artifacts(ws, capsys):
    main(["extract", *_args(ws)])
    main(["patterns", *_args(ws), "--no-engine"])
    capsys.readouterr()
    main(["report", *_args(ws, site="lichess")])
    err = capsys.readouterr().err
    md = _report(ws)
    assert "## Recurring patterns" not in md and "chess.com" in err.lower() and "skipping the patterns section" in err
    assert "recomputing" in err and "lichess.org/" in md and "chess.com/game" not in md
    main(_web(ws, "--user", USER, "--site", "lichess"))
    li_games = load_games(ws / "data" / "lichess" / USER / "archives", USER)
    positions = check_bundle(ws / "dist", li_games)
    assert positions
    for p in positions:
        assert json.loads((ws / "dist" / "data" / "games" / f"{p['uuid']}.json").read_text())["url"].startswith("https://lichess.org/")


@pytest.mark.parametrize("legacy", [False, True], ids=["with-provenance", "legacy-jsonl"])
def test_switching_player_ignores_the_other_players_positions(ws, capsys, legacy):
    """rival played martin9987's games from the other side: same UUIDs, so only the player and colour tell them apart."""
    main(["extract", *_args(ws)])
    main(["patterns", *_args(ws), "--no-engine"])
    if legacy:
        (ws / "work" / CRITICAL_META).unlink()
    capsys.readouterr()
    main(["report", *_args(ws, user="rival")])
    err = capsys.readouterr().err
    assert "## Recurring patterns" not in _report(ws) and "skipping the patterns section" in err
    main(_web(ws, "--user", "rival", "--site", "chesscom"))
    rival = load_games(ws / "data" / "chesscom" / "rival" / "archives", "rival")
    positions = check_bundle(ws / "dist", rival)
    mine = {r["id"] for r in _saved(ws)}
    assert positions and not mine & {p["id"] for p in positions}
    assert all(p["color"] == {g.uuid: g for g in rival}[p["uuid"]].color for p in positions)


def test_switching_time_class(ws, capsys):
    main(["extract", *_args(ws)])
    main(["patterns", *_args(ws), "--no-engine"])
    capsys.readouterr()
    main(["report", *_args(ws), "--time-class", "blitz"])
    err = capsys.readouterr().err
    md = _report(ws)
    assert "## Recurring patterns" not in md and "rapid games" in err
    assert _reviewed(md) == 2
    main(_web(ws, "--user", USER, "--site", "chesscom", "--time-class", "blitz"))
    blitz = load_games(ws / "data" / "chesscom" / USER / "archives", USER, "blitz")
    positions = check_bundle(ws / "dist", blitz)
    assert positions and {p["uuid"] for p in positions} <= {g.uuid for g in blitz}
    # blitz patterns for the blitz report
    main(["patterns", *_args(ws), "--no-engine", "--time-class", "blitz"])
    main(["report", *_args(ws), "--time-class", "blitz"])
    assert "## Recurring patterns" in _report(ws)


def test_matching_artifacts_are_used_as_saved(ws, capsys):
    main(["extract", *_args(ws)])
    main(["patterns", *_args(ws), "--no-engine"])
    capsys.readouterr()
    main(["report", *_args(ws)])
    main(_web(ws, "--user", USER, "--site", "chesscom"))
    err = capsys.readouterr().err
    assert "skipping" not in err and "recomputing" not in err
    assert "## Recurring patterns" in _report(ws)
    games = load_games(ws / "data" / "chesscom" / USER / "archives", USER)
    assert [p["id"] for p in check_bundle(ws / "dist", games)] == [r["id"] for r in _saved(ws)]


def test_foreign_and_broken_records_are_dropped(ws, capsys):
    """A JSONL written by hand or by an older version (no sidecar): bad records never reach the bundle."""
    main(["extract", *_args(ws)])
    good = _saved(ws)
    bad = [
        {**good[0], "id": "no-such-game:3"},
        {**good[1], "id": good[1]["id"].rsplit(":", 1)[0] + ":9999"},  # ply past the end of the game
        {**good[2], "fen": chess.STARTING_FEN},  # not the position at that ply
        {**good[3], "played_uci": "a1a1"},
        {**good[4], "time_class": "blitz"},
    ]
    path = ws / "work" / "critical_positions.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in [*bad, *good[5:]]))
    capsys.readouterr()
    main(_web(ws, "--user", USER, "--site", "chesscom"))
    assert f"{len(good) - 5} of {len(good)}" in capsys.readouterr().err
    games = load_games(ws / "data" / "chesscom" / USER / "archives", USER)
    assert [p["id"] for p in check_bundle(ws / "dist", games)] == [r["id"] for r in good[5:]]


# ------------------------------------------------------------------------------------- refresh


def test_refresh_keeps_the_frozen_deck_and_shows_patterns(tmp_path, capsys):
    sf = _stockfish()
    if not sf:
        pytest.skip("no Stockfish binary (run scripts/get_stockfish.sh)")
    shutil.copytree(FIXTURES, tmp_path / "data")
    work, dist = tmp_path / "work", tmp_path / "dist"
    args = ["--data", str(tmp_path / "data"), "--work", str(work), "--out", str(tmp_path / "out")]
    # what `start --last 3` leaves behind, plus a study deck and progress
    main(["review", *args, "--depth", "4", "--workers", "2", "--engine", sf, "--last", "3"])
    main(["extract", *args, "--last", "3"])
    main(["patterns", *args, "--no-engine", "--last", "3"])
    main(["web", "build", *args[:4], "--out", str(dist), "--last", "3", "--workers", "1", "--guided", str(tmp_path / "x"),
          "--queen", str(tmp_path / "y"), "--hints", str(tmp_path / "z")])
    progress = work / "study_progress.json"
    progress.write_text('{"store":"s1","events":[]}')
    deck = {p.relative_to(dist): p.read_bytes() for p in (dist / "data").rglob("*") if p.is_file()}
    deck_mtimes = {p: p.stat().st_mtime_ns for p in (dist / "data").rglob("*") if p.is_file()}
    crit = (work / "critical_positions.jsonl").read_bytes()
    capsys.readouterr()

    main(["refresh", "--no-fetch", *args, "--publish", str(dist), "--depth", "4", "--workers", "2", "--engine", sf,
          "--nice", "0"])
    err = capsys.readouterr().err
    assert "skipping the patterns section" not in err
    # the deck (index, game files, games list) and the progress are untouched; refresh does not extract
    after = {p.relative_to(dist): p.read_bytes() for p in (dist / "data").rglob("*") if p.is_file()}
    for rel in ("index.json", "games.json", "pieces.json"):
        assert after[Path("data") / rel] == deck[Path("data") / rel]
    assert {k: v for k, v in after.items() if k.parts[1] == "games"} == {k: v for k, v in deck.items() if k.parts[1] == "games"}
    assert all(p.stat().st_mtime_ns == m for p, m in deck_mtimes.items() if p.parent.name == "games" or p.name == "index.json")
    assert progress.read_text() == '{"store":"s1","events":[]}'
    assert (work / "critical_positions.jsonl").read_bytes() == crit
    # patterns, report and insights are refreshed for the reviewed games, and the report shows the patterns
    games = load_games(tmp_path / "data" / USER / "archives", USER)[-3:]
    pj = json.loads((work / "patterns.json").read_text())
    assert pj["selection"] == {"games": 3, "fingerprint": selection_fingerprint(g.uuid for g in games)}
    md = _report(tmp_path)
    assert _reviewed(md) == 3 and "## Recurring patterns" in md
    assert "Recurring patterns" in (dist / "report.html").read_text()
    assert json.loads((dist / "data" / "insights.json").read_text())["games_reviewed"] == 3
    assert (dist / "data" / "patterns.json").read_bytes() == (work / "patterns.json").read_bytes()
