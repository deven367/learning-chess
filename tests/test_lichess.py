"""lichess support: game conversion, the incremental fetcher (network mocked), site-aware wording, `start`."""

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

from unblunder import cli
from unblunder import patterns as P
from unblunder import refresh as rf
from unblunder import report
from unblunder.cli import main
from unblunder.engine import find_stockfish
from unblunder.games import DRAW_CODES, GameRecord, load_games

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
RAW = [json.loads(line) for line in (FIXTURES / "lichess" / "thibault.ndjson").read_text().splitlines() if line.strip()]

spec = importlib.util.spec_from_file_location("fetch_lichess_games", REPO / "scripts" / "fetch_lichess_games.py")
li = importlib.util.module_from_spec(spec)
spec.loader.exec_module(li)


def raw(**changes) -> dict:
    g = json.loads(json.dumps(RAW[0]))  # deep copy of a real rapid game that White (thibault) won by mate
    g.update(changes)
    return g


def record(g: dict, user: str = "thibault") -> GameRecord:
    return GameRecord.from_api(li.convert(g), user)


# ---------------------------------------------------------------- conversion

def test_a_win_converts_to_the_chesscom_shape():
    g = li.convert(RAW[0])
    assert g["url"] == "https://lichess.org/fTNjuEAP" and g["uuid"] == "fTNjuEAP" and g["rules"] == "chess"
    assert g["time_class"] == "rapid" and g["time_control"] == "600" and g["rated"] is True
    assert g["white"] == {"username": "thibault", "rating": 1822, "result": "win"}
    assert g["black"]["result"] == "checkmated" and g["end_time"] > g["start_time"]
    r = record(RAW[0])
    assert (r.color, r.rating, r.opp_rating, r.outcome, r.how, r.site) == ("white", 1822, 1802, "win", "checkmated", "lichess")
    assert r.base_inc == (600, 0) and r.family == "King's Gambit" and r.opening.startswith("King's Gambit Accepted")
    moves, clocks = r.moves_and_clocks
    assert len(moves) > 20 and clocks[0] == 600 and all(c is not None for c in clocks)  # [%clk] survives


def test_losses_and_draws_use_codes_the_pipeline_knows():
    lost = record(raw(winner="black", status="resign"))
    assert (lost.outcome, lost.how) == ("loss", "resigned")
    assert record(raw(winner="black", status="outoftime")).how == "timeout"
    for status in ("draw", "stalemate", "outoftime"):
        g = raw(status=status)
        del g["winner"]
        r = record(g)
        assert r.outcome == "draw" and r.result_code in DRAW_CODES and r.opp_result_code in DRAW_CODES


def test_time_classes_and_time_controls():
    assert li.convert(raw(speed="ultraBullet"))["time_class"] == "bullet"
    assert li.convert(raw(speed="classical"))["time_class"] == "classical"
    assert li.convert(raw(clock={"initial": 180, "increment": 2}))["time_control"] == "180+2"
    daily = raw(speed="correspondence", daysPerTurn=3)
    del daily["clock"]
    assert li.convert(daily)["time_class"] == "daily" and record(daily).base_inc == (None, 0)


def test_games_the_pipeline_cannot_use_are_dropped():
    assert li.convert(raw(variant="chess960")) is None
    assert li.convert(raw(status="aborted")) is None and li.convert(raw(status="started")) is None
    assert li.convert(raw(pgn="")) is None


def test_anonymous_and_engine_opponents_get_a_name():
    g = raw()
    g["players"]["black"] = {}
    assert record(g).opp_name == "Anonymous" and record(g).opp_rating == 0
    g["players"]["black"] = {"aiLevel": 5}
    assert record(g).opp_name == "Stockfish level 5"


def test_opening_names_survive_the_url_round_trip():
    assert li.opening_url(None) == ""
    for name, family in (("Sicilian Defense: Alapin Variation, Barmakian", "Sicilian Defense"),
                         ("Caro-Kann Defense", "Caro Kann Defense"), ("St. George Defense", "St George Defense")):
        g = raw(opening={"eco": "B00", "name": name, "ply": 2})
        assert record(g).family == family


# ---------------------------------------------------------------- the fetcher, with the network mocked

@pytest.fixture
def offline(monkeypatch):
    calls = []
    monkeypatch.setattr(li, "fetch_user", lambda user: {"id": "thibault", "perfs": {"rapid": {"rating": 1830},
                                                                                     "blitz": {"rating": 1765}}})

    def stream(user, since_ms, limit):
        calls.append((since_ms, limit))
        yield from (g for g in RAW if since_ms is None or g["createdAt"] >= since_ms)

    monkeypatch.setattr(li, "stream_games", stream)
    return calls


def test_fetch_writes_archives_stats_and_manifest(tmp_path, offline, capsys):
    assert li.main(["Thibault", "--out", str(tmp_path)]) == 0
    root = tmp_path / "lichess" / "thibault"
    manifest = json.loads((root / "manifest.json").read_text())
    assert manifest["site"] == "lichess" and manifest["total_games"] == 3 == sum(manifest["months"].values())
    assert manifest["counts_by_time_class"] == {"rapid": 3}
    stats = json.loads((root / "stats.json").read_text())
    assert stats["chess_rapid"]["last"]["rating"] == 1830 and stats["chess_rapid"]["best"]["rating"] >= 1830
    assert stats["chess_blitz"]["last"]["rating"] == 1765 and "chess_bullet" not in stats
    games = load_games(root / "archives", "thibault")
    assert len(games) == 3 and {g.site for g in games} == {"lichess"} and {g.outcome for g in games} <= {"win", "loss", "draw"}
    assert rf.player_site(tmp_path, "thibault") == "lichess"


def test_second_fetch_is_incremental_and_does_not_duplicate(tmp_path, offline):
    li.main(["thibault", "--out", str(tmp_path)])
    li.main(["thibault", "--out", str(tmp_path)])
    newest = max(g["createdAt"] for g in RAW)
    assert offline[0] == (None, None)  # first run: everything
    assert offline[1][0] == newest // 1000 * 1000 - li.OVERLAP_MS  # then: only since the newest game, with overlap
    assert len(load_games(tmp_path / "lichess" / "thibault" / "archives", "thibault")) == 3
    li.main(["thibault", "--out", str(tmp_path), "--force"])
    assert offline[2][0] is None


def test_unknown_user_fails_without_leaving_a_player_dir(tmp_path, monkeypatch, capsys):
    def missing(user):
        raise li.FetchError(f"no lichess user named {user!r}")

    monkeypatch.setattr(li, "fetch_user", missing)
    assert li.main(["nobody-here", "--out", str(tmp_path)]) == 1
    assert "no lichess user" in capsys.readouterr().err and not list(tmp_path.iterdir())
    assert li.main(["bad name;rm", "--out", str(tmp_path)]) == 2


# ---------------------------------------------------------------- the rest of the pipeline follows the site

def test_refresh_picks_the_fetcher_of_the_players_site(tmp_path, monkeypatch):
    assert rf.player_site(tmp_path, "someone") == "chesscom"  # no manifest: the original behaviour
    (tmp_path / "li").mkdir()
    (tmp_path / "li" / "manifest.json").write_text(json.dumps({"site": "lichess"}))
    seen = []

    class Done:
        returncode, stderr = 0, ""

    monkeypatch.setattr(rf.subprocess, "run", lambda cmd, **kw: seen.append(Path(cmd[1]).name) or Done())
    assert rf.fetch_games("li", tmp_path) == (True, "ok") and rf.fetch_games("someone", tmp_path) == (True, "ok")
    assert rf.fetch_games("someone", tmp_path, site="lichess") == (True, "ok")
    assert seen == ["fetch_lichess_games.py", "fetch_chesscom_games.py", "fetch_lichess_games.py"]


def test_practice_advice_names_only_lichess_for_a_lichess_player():
    for key, spec_ in P.PRACTICE.items():
        block = P.practice_block(spec_, "habit", "lichess")
        assert "chess.com" not in block["line"] and spec_["lichess"]["url"] in block["line"], key
        text, url = P.practice_display(block, "lichess")
        assert "chess.com" not in text and url == spec_["lichess"]["url"]
    fork = P.practice_block(P.PRACTICE["fork"], "habit")
    assert fork["line"].startswith("chess.com Puzzles")  # chess.com players keep the chess.com theme first


def test_default_goal_follows_the_rating(monkeypatch):
    monkeypatch.setattr(report, "GOAL", None)
    assert [report.goal(r) for r in (1280, 1350, 1351, 1770, 2400, None)] == [1500, 1500, 1600, 2000, 2600, 1500]
    monkeypatch.setattr(report, "GOAL", 1800)
    assert report.goal(1280) == 1800


# ---------------------------------------------------------------- `start`

def _stockfish():
    try:
        return find_stockfish(str(REPO / "bin" / "stockfish"))
    except SystemExit:
        return None


@pytest.mark.parametrize("command", ["uv run unblunder", "uvx unblunder"], ids=["checkout", "uvx"])
def test_start_runs_everything_and_refresh_stays_inside_the_reviewed_window(tmp_path, monkeypatch, capsys, command):
    sf = _stockfish()
    if not sf:
        pytest.skip("no Stockfish binary (run scripts/get_stockfish.sh)")
    data, work, out = tmp_path / "data", tmp_path / "work", tmp_path / "out"
    fetched = []

    def fake_fetch(user, d, quiet=False, site=None):
        fetched.append((user, site))
        shutil.copytree(FIXTURES / "data" / user, Path(d) / user, dirs_exist_ok=True)
        return True, "ok"

    monkeypatch.setattr(rf, "fetch_games", fake_fetch)
    monkeypatch.setattr(report, "GOAL", None)
    if command == "uvx unblunder":
        monkeypatch.setattr(cli, "cli_command", lambda: command)
    common = ["--data", str(data), "--work", str(work), "--out", str(out), "--depth", "6", "--workers", "4", "--engine", sf]
    main(["start", "Martin9987", *common, "--last", "3", "--no-hints"])
    printed = capsys.readouterr().out
    assert fetched == [("martin9987", "chesscom")]
    assert "analysing your rapid games (18 of 20)" in printed  # the most-played time class, picked without a flag
    assert "start: done" in printed and f"report      {out}/report.html" in printed
    assert f"  study app   {command} web serve\n" in printed
    assert f"  later       {command} refresh   (fetches and reviews only new games)\n" in printed
    assert len(list((work / "review").glob("*.json"))) == 3
    assert (out / "report.html").exists() and (out / "patterns.md").exists() and (work / "critical_positions.jsonl").exists()
    assert not (work / "hints.jsonl").exists()

    main(["refresh", "--no-fetch", *common, "--publish", str(tmp_path / "nope"), "--nice", "0", "--quiet"])
    assert len(list((work / "review").glob("*.json"))) == 3  # the 15 older games stay unreviewed


def test_start_with_an_unknown_user_leaves_nothing_behind(tmp_path, monkeypatch, capsys):
    def failing_fetch(user, d, quiet=False, site=None):
        (Path(d) / site / user / "archives").mkdir(parents=True)  # what the chess.com fetcher does before its first request
        return False, "scraper exit 1"

    monkeypatch.setattr(rf, "fetch_games", failing_fetch)
    with pytest.raises(SystemExit) as e:
        main(["start", "nobody-here", "--data", str(tmp_path / "data"), "--work", str(tmp_path / "w"),
              "--out", str(tmp_path / "o"), "--engine", _stockfish() or "/bin/true"])
    assert "no games for nobody-here on chess.com" in str(e.value.code) and "--site lichess" in str(e.value.code)
    assert not (tmp_path / "data" / "chesscom").exists() and not (tmp_path / "data" / "nobody-here").exists()
