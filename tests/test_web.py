"""Study-app bundle export on the fixture archives with a fake (deterministic, Stockfish-free) review cache."""

import json
import shutil
from dataclasses import replace
from pathlib import Path

import chess
import pytest

from unblunder import web
from unblunder.cli import main
from unblunder.games import load_games
from unblunder.web import build_bundle, explanation, mentions_move, split_sections

FIXTURES = Path(__file__).parent / "fixtures" / "data"
USER = "martin9987"


def fake_review(game) -> dict:
    """Evals swing +-300 cp every 7 plies (so both sides blunder); the 'best' move is the first other legal move."""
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


def fake_guided(rec: dict, match: str) -> dict:
    """A queen_guided.jsonl record (the LLM explaining Stockfish's move), per the guided-output contract."""
    explained = rec["best_san"] if match != "none" else None
    analysis = (f"{rec['best_san']} keeps the position together.\n\n"
                f"The alternative {rec['played_san']} is worse because it drops material.")
    sections_san = {"analysis": analysis, "best_move": rec["best_san"], "critical_line": " ".join(rec["pv_san"]),
                    "promising_moves": f"{rec['best_san']} {rec['played_san']}", "evaluation": "White is up a whole rook."}
    return {**rec, "target_uci": rec["best_uci"], "target_san": rec["best_san"], "match": match,
            "explained_uci": rec["best_uci"] if explained else None, "explained_san": explained, "samples_tried": 4,
            "method": "forced_prefix", "mentions_played": match != "none", "sections": sections_san,
            "sections_san": sections_san, "critical_line_san": list(rec["pv_san"]),
            "text": "ANALYSIS:\n" + analysis, "raw_text": "<raw>"}


@pytest.fixture(scope="module")
def setup(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("web")
    games = load_games(FIXTURES / USER / "archives", USER)
    (tmp / "work" / "review").mkdir(parents=True)
    for g in games:
        (tmp / "work" / "review" / f"{g.uuid}.json").write_text(json.dumps(fake_review(g)))
    return tmp, games


def _load(out: Path, name: str):
    return json.loads((out / "data" / name).read_text())


def _snapshot(root: Path):
    return {path.relative_to(root): path.read_bytes() if path.is_file() else None for path in root.rglob("*")}


def test_bundle_without_queen(setup):
    tmp, games = setup
    out = tmp / "plain"
    st = build_bundle(USER, games, tmp / "work", out, None, None, workers=1)
    assert st["reviewed"] == len(games) == 18 and st["positions"] > 0 and st["guided"] == st["unguided"] == 0
    assert (out / "index.html").exists() and (out / "app.js").exists() and (out / "app.css").exists()
    # the app's ES modules ship with it, and index.html loads app.js as a module
    for name in ("study.js", "progress.js"):
        assert (out / name).read_text() == (Path(__file__).parents[1] / "web" / "static" / name).read_text()
    assert '<script type="module" src="app.js">' in (out / "index.html").read_text()
    assert 'from "./study.js"' in (out / "app.js").read_text() and not (out / "tests").exists()
    idx = _load(out, "index.json")
    assert set(idx) >= {"meta", "rating", "top5", "phases", "openings", "time", "conversion", "tactics", "endings", "positions"}
    assert idx["meta"]["user"] == USER and idx["meta"]["reviewed"] == 18
    assert idx["meta"]["time_class"] == "rapid"
    assert [p["phase"] for p in idx["phases"]] == ["opening", "middlegame", "endgame"]
    assert idx["top5"] and all({"title", "points", "evidence", "advice"} <= set(f) for f in idx["top5"])
    assert idx["rating"] == sorted(idx["rating"])
    assert all(p["explain"] is None and p["family"] for p in idx["positions"])
    # the index stays small: no per-move history or prose in it
    assert "history" not in idx["positions"][0] and "legal" not in idx["positions"][0]
    assert len(_load(out, "pieces.json")) == 12

    listing = _load(out, "games.json")
    assert len(listing) == 18 and listing[0]["date"] >= listing[-1]["date"]
    for row in listing:
        g = _load(out, f"games/{row['uuid']}.json")
        assert g["url"].startswith("https://www.chess.com/")
        n = len(g["san"])
        assert len(g["fens"]) == len(g["wp"]) == len(g["ev"]) == n + 1 and len(g["cls"]) == n
        assert row["positions"] == len(g["positions"])
        for ply, d in g["positions"].items():
            assert d["fen"] == g["fens"][int(ply)] and d["played_uci"] == g["uci"][int(ply)]
            assert d["played_uci"] in d["legal"] and (d["best_uci"] is None or d["best_uci"] in d["legal"])
            assert len(d["pv_fens"]) == len(d["pv_uci"]) == len(d["pv_san"])
            assert d["explain"] is None


@pytest.mark.parametrize("action", ["build", "serve"])
def test_rebuild_preserves_published_files(setup, tmp_path, monkeypatch, action):
    tmp, games = setup
    out = tmp_path / "dist"
    options = ["--data", str(FIXTURES), "--work", str(tmp / "work"), "--out", str(out), "--workers", "1"]
    main(["web", "build", *options])
    stale = out / "data" / "games" / f"{games[0].uuid}.json"
    assert stale.is_file()
    retained = {
        "data/insights.json": '{"game_count":18}',
        "data/patterns.json": '{"patterns":[]}',
        "report.html": "<h1>Report</h1>",
        "patterns.html": "<h1>Patterns</h1>",
        "data/custom.json": '{"keep":true}',
        "data/games/notes.txt": "Study notes",
        "data/games/backup.json/notes.json": '{"keep":true}',
    }
    for name, contents in retained.items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
    served = []
    monkeypatch.setattr(web, "serve", lambda directory, *args, **kw: served.append(directory))

    main(["web", action, *options, "--last", "1"])

    assert served == ([out] if action == "serve" else [])
    assert [row["uuid"] for row in _load(out, "games.json")] == [games[-1].uuid]
    assert (out / "data" / "games" / f"{games[-1].uuid}.json").is_file()
    assert not stale.exists()
    assert {name: (out / name).read_text() for name in retained} == retained


@pytest.mark.parametrize("out", [".", "nested/..", "alias", "data/build", "publish"])
def test_cli_web_build_rejects_archive_overlap(tmp_path, monkeypatch, out):
    monkeypatch.chdir(tmp_path)
    shutil.copytree(FIXTURES, tmp_path / "data")
    (tmp_path / "nested").mkdir()
    (tmp_path / "alias").symlink_to(tmp_path, target_is_directory=True)
    (tmp_path / "publish").mkdir()
    (tmp_path / "publish" / "data").symlink_to(tmp_path / "data", target_is_directory=True)
    before = _snapshot(tmp_path)

    with pytest.raises(SystemExit, match="game archives"):
        main(["web", "build", "--out", out])

    assert _snapshot(tmp_path) == before


def test_web_build_protects_resolved_input_archive_dir(tmp_path):
    source, out = tmp_path / "source", tmp_path / "dist"
    archives = out / "data" / "months"
    shutil.copytree(FIXTURES / USER / "archives", archives)
    (source / USER).mkdir(parents=True)
    (source / USER / "archives").symlink_to(archives, target_is_directory=True)
    before = _snapshot(tmp_path)

    with pytest.raises(web.BundleDestinationError, match="game archives"):
        build_bundle(USER, [], tmp_path / "work", out, data_dir=source)

    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("layout", [Path(USER), Path("lichess") / USER])
def test_bundle_rejects_archives_without_data_dir(tmp_path, layout):
    shutil.copytree(FIXTURES / USER / "archives", tmp_path / "data" / layout / "archives")
    before = _snapshot(tmp_path)

    with pytest.raises(web.BundleDestinationError, match="game archives"):
        build_bundle(USER, [], tmp_path / "work", tmp_path)

    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("failure", ["write", "publish"])
def test_failed_rebuild_keeps_previous_bundle(setup, tmp_path, monkeypatch, failure):
    tmp, games = setup
    out = tmp_path / "dist"
    build_bundle(USER, games[:1], tmp / "work", out, workers=1)
    (out / "data" / "insights.json").write_text('{"game_count":1}')
    before = _snapshot(tmp_path)

    if failure == "write":
        write = web._write

        def fail_write(path, obj):
            if path.name == "games.json":
                path.write_text("[")
                raise OSError("simulated failed rebuild")
            return write(path, obj)

        monkeypatch.setattr(web, "_write", fail_write)
    else:
        replace = Path.replace

        def fail_replace(path, target):
            if target == out / "data" / "pieces.json":
                raise OSError("simulated failed rebuild")
            return replace(path, target)

        monkeypatch.setattr(Path, "replace", fail_replace)

    with pytest.raises(OSError, match="simulated failed rebuild"):
        build_bundle(USER, games[1:2], tmp / "work", out, workers=1)

    assert _snapshot(tmp_path) == before


def test_bundle_infers_lichess_blitz(setup, tmp_path):
    tmp, games = setup
    game = replace(games[0], time_class="blitz", url="https://lichess.org/Ab12Cd34")
    build_bundle(USER, [game], tmp / "work", tmp_path, workers=1)
    assert _load(tmp_path, "index.json")["meta"]["time_class"] == "blitz"
    assert _load(tmp_path, f"games/{game.uuid}.json")["url"] == game.url


def test_bundle_leaves_mixed_classes_neutral(setup, tmp_path):
    tmp, games = setup
    mixed = [games[0], replace(games[1], time_class="blitz")]
    build_bundle(USER, mixed, tmp / "work", tmp_path, workers=1)
    assert _load(tmp_path, "index.json")["meta"]["time_class"] is None


def test_cli_web_build_preserves_all_selection(setup, tmp_path):
    tmp, _ = setup
    main(["web", "build", "--data", str(FIXTURES), "--work", str(tmp / "work"), "--out", str(tmp_path),
          "--workers", "1", "--time-class", "all", "--last", "1"])
    meta = _load(tmp_path, "index.json")["meta"]
    assert meta["games"] == 1 and meta["time_class"] == "all"


def test_guided_preferred_over_unguided(setup, tmp_path):
    tmp, games = setup
    base = _load(tmp / "plain", "index.json")["positions"]
    assert len(base) >= 4
    recs = []
    for s in base[:4]:
        recs.append(_load(tmp / "plain", f"games/{s['uuid']}.json")["positions"][str(s["ply"])])
    a, b, c, e = recs
    guided = [fake_guided(a, "exact"), fake_guided(b, "none"), {"id": e["id"], "error": "timeout"}]
    other = next(u for u in c["legal"] if u not in (c["best_uci"], c["played_uci"]))
    unguided = [
        {"id": r["id"], "best_move_uci": r["played_uci"], "best_move_san": r["played_san"], "move_source": "best_move",
         "text": f"ANALYSIS:\nYou should play it.\n\nBEST_MOVE: x\nEVALUATION: equal", "critical_line": {"legal_steps": []}}
        for r in (a, b, e)
    ] + [{"id": c["id"], "best_move_uci": other, "best_move_san": c["legal"][other], "move_source": "best_move",
          "text": "ANALYSIS:\nSome prose.\nEVALUATION: winning", "critical_line": {"legal_steps": [{"uci": other}]}}]
    gpath, upath = tmp_path / "queen_guided.jsonl", tmp_path / "queen_outputs.jsonl"
    gpath.write_text("".join(json.dumps(r) + "\n" for r in guided))
    upath.write_text("".join(json.dumps(r) + "\n" for r in unguided) + '{"id": "torn')
    out = tmp_path / "dist"
    st = build_bundle(USER, games, tmp / "work", out, gpath, upath, workers=1)
    assert st["guided"] == 2 and st["unguided"] == 2

    def detail(r):
        return _load(out, f"games/{r['uuid']}.json")["positions"][str(r["ply"])]["explain"]

    ga = detail(a)  # guided exact wins over the unguided record for the same id
    assert ga["source"] == "guided" and ga["match"] == "exact" and ga["explained_san"] == a["best_san"]
    assert ga["label"] == "Why Stockfish's move works" and ga["evaluation"] == "White is up a whole rook."
    assert [p["played"] for p in ga["analysis"]] == [False, True] and ga["mentions_played"]
    assert ga["model_line"] == a["pv_san"]
    gb = detail(b)  # 'none' -> Stockfish-only, no prose
    assert gb["source"] == "guided" and gb["match"] == "none" and "analysis" not in gb
    gc = detail(c)  # unguided fallback, model disagrees
    assert gc["source"] == "unguided" and not gc["agrees"] and not gc["picks_played"]
    assert gc["label"].startswith("Model's own pick") and gc["model_line"] == [c["legal"][other]]
    assert gc["evaluation"] == "winning"
    ge = detail(e)  # guided error record -> falls back to unguided, which picks the played move
    assert ge["source"] == "unguided" and ge["picks_played"]
    summaries = {p["id"]: p["explain"] for p in _load(out, "index.json")["positions"]}
    assert summaries[a["id"]] == "guided:exact" and summaries[b["id"]] == "guided:none"
    assert summaries[c["id"]] == "unguided"
    if len(base) > 4:  # no model record at all -> Stockfish-only
        assert summaries[base[4]["id"]] is None
    meta = _load(out, "index.json")["meta"]["explanations"]
    assert meta["guided"] == 3 and meta["unguided"] == 4  # records in each file, error rows included


def fake_hint(rec: dict, **kw) -> dict:
    """A hints.jsonl row (unblunder.hints output contract)."""
    h = {"id": rec["id"], "nudge": "What is Black threatening?", "threat": {"san": "Nxd7", "text": "…Nxd7 wins your queen"},
         "themes": ["Defend", "Pin"], "piece": "Use your queen on d7",
         "answer": {"san": rec["best_san"], "idea": "meets the threat, keeps +5.6"},
         "why_not": f"{rec['played_san']}? …Rxb2! wins a piece", "outcome": "keeps a winning +5.6",
         "source": {"idea": "rules", "llm_match": "exact"}}
    return {**h, **kw}


@pytest.fixture
def opening_position():
    return {"id": "opening:0", "fen": chess.STARTING_FEN, "played_uci": "d2d4", "played_san": "d4",
            "best_uci": "e2e4", "best_san": "e4", "pv_san": ["e4", "e5"]}


@pytest.mark.parametrize("suffix", [[], ["Bb5"], ["--"]])
def test_position_detail_uses_legal_hint_pv(opening_position, suffix):
    hints = fake_hint(opening_position, best_uci="e2e4", pv_san=["e4", "c5", "Nf3", *suffix], depth=18)

    detail = web.position_detail(opening_position, None, None, hints)

    board = chess.Board(opening_position["fen"])
    expected_fens = []
    for san in ("e4", "c5", "Nf3"):
        board.push_san(san)
        expected_fens.append(board.fen())
    assert detail["pv_san"] == ["e4", "c5", "Nf3"]
    assert detail["pv_uci"] == ["e2e4", "c7c5", "g1f3"]
    assert detail["pv_fens"] == expected_fens
    assert detail["pv_depth"] == 18
    assert detail["hints"] == {k: v for k, v in fake_hint(opening_position).items() if k != "id"}


@pytest.mark.parametrize(("best_uci", "pv_san", "keep_text"), [
    ("d2d4", ["e4", "c5"], False),
    ("e2e4", ["d4", "d5"], True),
    ("e2e4", ["Ra3"], True),
])
def test_position_detail_falls_back_to_review_pv(opening_position, best_uci, pv_san, keep_text):
    hints = fake_hint(opening_position, best_uci=best_uci, pv_san=pv_san, depth=18)

    detail = web.position_detail(opening_position, None, None, hints)

    board = chess.Board(opening_position["fen"])
    expected_fens = []
    for san in opening_position["pv_san"]:
        board.push_san(san)
        expected_fens.append(board.fen())
    assert detail["pv_san"] == ["e4", "e5"]
    assert detail["pv_uci"] == ["e2e4", "e7e5"]
    assert detail["pv_fens"] == expected_fens
    assert detail["pv_depth"] is None
    assert (detail["hints"] is not None) == keep_text


def test_game_file_uses_study_position_pv_at_its_ply(setup):
    _, games = setup
    game = games[0]
    analysis = web.analyze_game(game, fake_review(game))
    ply = next(i for i, move in enumerate(analysis.moves) if move.cls and move.pv_san)
    move = analysis.moves[ply]
    board = chess.Board(analysis.fens[ply])
    pv = [move.best_san]
    board.push_san(pv[0])
    for _ in range(6):
        reply = next(iter(board.legal_moves))
        pv.append(board.san(reply))
        board.push(reply)

    detail = {"pv_san": pv}
    plain_pv = web.game_file(game, analysis, {})["pv"]
    result = web.game_file(game, analysis, {ply: detail, -1: detail, len(analysis.moves): detail})

    assert plain_pv[ply] == move.pv_san
    assert result["pv"] == plain_pv[:ply] + [pv[:6]] + plain_pv[ply + 1:]


def test_explanation_suppresses_near_match_for_different_move(opening_position):
    guided = fake_guided(opening_position, "near") | {"explained_san": "Nf3", "explained_uci": "g1f3"}

    assert explanation(opening_position, guided, None) == {"source": "guided", "match": "none", "samples_tried": 4}


def test_hints_merged_by_id(setup, tmp_path):
    tmp, games = setup
    base = _load(tmp / "plain", "index.json")["positions"]
    recs = [_load(tmp / "plain", f"games/{s['uuid']}.json")["positions"][str(s["ply"])] for s in base[:3]]
    a, b, c = recs
    rows = [fake_hint(a), fake_hint(b, threat={"san": None, "text": None}, themes=[], why_not=None),
            {"id": "no-such-game:7", "nudge": "ghost"}, {"id": c["id"], "nudge": None, "threat": None, "themes": [],
                                                           "piece": None, "answer": None, "why_not": None, "outcome": None}]
    hpath = tmp_path / "hints.jsonl"
    hpath.write_text("".join(json.dumps(r) + "\n" for r in rows) + '{"id": "torn')
    out = tmp_path / "dist"
    st = build_bundle(USER, games, tmp / "work", out, None, None, workers=1, hints_path=hpath)
    assert st["hints"] == 2 and st["positions"] == len(base)  # unknown id ignored, all-empty row counts as no hints

    def detail(r):
        return _load(out, f"games/{r['uuid']}.json")["positions"][str(r["ply"])]

    ha = detail(a)["hints"]
    assert "id" not in ha and ha["nudge"] == "What is Black threatening?" and ha["themes"] == ["Defend", "Pin"]
    assert ha["threat"]["san"] == "Nxd7" and ha["answer"]["idea"] == "meets the threat, keeps +5.6"
    assert ha["why_not"].startswith(a["played_san"]) and ha["outcome"] == "keeps a winning +5.6"
    hb = detail(b)["hints"]  # null threat / empty themes are kept as-is for the app to skip
    assert hb["threat"] == {"san": None, "text": None} and hb["themes"] == [] and hb["why_not"] is None
    assert detail(c)["hints"] is None
    summ = {p["id"]: p for p in _load(out, "index.json")["positions"]}
    assert summ[a["id"]]["themes"] == ["Defend", "Pin"] and summ[a["id"]]["idea"] == "meets the threat, keeps +5.6"
    assert summ[c["id"]]["themes"] == [] and summ[c["id"]]["idea"] is None
    assert "hints" not in summ[a["id"]]  # the long fields stay out of the first-load index
    assert _load(out, "index.json")["meta"]["explanations"]["hints"] == 2
    assert not any("ghost" in (out / "data" / "games" / f.name).read_text() for f in (out / "data" / "games").iterdir())


def test_bundle_without_hints_file(setup, tmp_path):
    tmp, games = setup
    out = tmp_path / "dist"
    st = build_bundle(USER, games, tmp / "work", out, None, None, workers=1, hints_path=tmp_path / "absent.jsonl")
    assert st["hints"] == 0
    for p in _load(out, "index.json")["positions"]:
        assert p["themes"] == [] and p["idea"] is None
        assert _load(out, f"games/{p['uuid']}.json")["positions"][str(p["ply"])]["hints"] is None


def test_cli_web_build_reports_hints(setup, tmp_path, capsys):
    tmp, _ = setup
    base = _load(tmp / "plain", "index.json")["positions"]
    rec = _load(tmp / "plain", f"games/{base[0]['uuid']}.json")["positions"][str(base[0]["ply"])]
    hpath = tmp_path / "hints.jsonl"
    hpath.write_text(json.dumps(fake_hint(rec)) + "\n")
    out = tmp_path / "cli"
    main(["web", "build", "--data", str(FIXTURES), "--work", str(tmp / "work"), "--out", str(out), "--workers", "1",
          "--guided", str(tmp_path / "nope.jsonl"), "--queen", str(tmp_path / "nope2.jsonl"), "--hints", str(hpath)])
    assert "1 with hints" in capsys.readouterr().out


def test_cli_all_runs_hints_after_extract(monkeypatch):
    import unblunder.cli as cli

    calls = []
    for name in ("review", "extract", "patterns", "hints", "report"):
        monkeypatch.setattr(cli, f"cmd_{name}", lambda a, n=name: calls.append(n))
    cli.main(["all", "--data", "x"])
    assert calls == ["review", "extract", "patterns", "hints", "report"]


def test_cli_hints_requires_extract(tmp_path):
    with pytest.raises(SystemExit) as e:
        main(["hints", "--work", str(tmp_path)])
    assert "extract" in str(e.value)


def test_cli_web_build_missing_queen_files(setup, capsys):
    tmp, _ = setup
    out = tmp / "cli"
    main(["web", "build", "--data", str(FIXTURES), "--work", str(tmp / "work"), "--out", str(out), "--workers", "1",
          "--guided", str(tmp / "nope.jsonl"), "--queen", str(tmp / "nope2.jsonl")])
    text = capsys.readouterr().out
    assert "0 guided, 0 unguided" in text and "index.json" in text
    assert (out / "data" / "index.json").exists()


def test_section_parsing_and_move_mentions():
    s = split_sections("ANALYSIS:\nPara one.\n\nPara two.\nBEST_MOVE: white king d5-e6\nEVALUATION: up 3 pawns")
    assert s == {"analysis": "Para one.\n\nPara two.", "best_move": "white king d5-e6", "evaluation": "up 3 pawns"}
    assert mentions_move("The alternative 1...white rook h6-d6 is inferior.", "h6d6", "Rd6")
    assert mentions_move("2.black rook d8 takes white rook d6, eliminating", "d8d6", "Rxd6")
    assert mentions_move("After Rxd6+ the game is over", "d8d6", "Rxd6+")
    assert not mentions_move("white king d5-e6 activates the king", "h6d6", "Rd6")
    assert not mentions_move("Qd6 is strong", "h6d6", "Rd6")
    rec = {"fen": chess.STARTING_FEN, "played_uci": "e2e4", "played_san": "e4", "best_uci": "d2d4"}
    assert explanation(rec, None, None) is None
    assert explanation(rec, None, {"id": "x", "error": "bad"}) is None
