"""`chess-learning refresh` on the fixture archives: outputs, idempotence, lock, fetch failure, markdown -> html."""

import fcntl
import json
import shutil
from pathlib import Path

import pytest

from chess_learning import refresh as rf
from chess_learning.cli import main
from chess_learning.engine import find_stockfish

FIXTURES = Path(__file__).parent / "fixtures" / "data"
REPO = Path(__file__).resolve().parents[1]
INSIGHT_KEYS = {"schema_version", "generated", "as_of", "user", "time_class", "rating", "peak", "games_reviewed",
                "new_games_this_run", "top", "last_refresh_status", "status_detail"}
TOP_KEYS = {"name", "occurrences", "games", "points_per_100", "trend", "arrow", "themes", "habit", "practice", "practice_url"}


def _stockfish():
    try:
        return find_stockfish(str(REPO / "bin" / "stockfish"))
    except SystemExit:
        return None


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    sf = _stockfish()
    if not sf:
        pytest.skip("no Stockfish binary (run scripts/get_stockfish.sh)")
    tmp = tmp_path_factory.mktemp("refresh")
    shutil.copytree(FIXTURES, tmp / "data")
    (tmp / "data" / "martin9987" / "stats.json").write_text(json.dumps(
        {"chess_rapid": {"last": {"rating": 1280}, "best": {"rating": 1414}}}))
    (tmp / "dist" / "data").mkdir(parents=True)
    args = ["--no-fetch", "--data", str(tmp / "data"), "--work", str(tmp / "work"), "--out", str(tmp / "out"),
            "--publish", str(tmp / "dist"), "--depth", "6", "--workers", "4", "--engine", sf, "--nice", "0"]
    return tmp, args


@pytest.fixture(scope="module")
def first_run(env):
    tmp, args = env
    main(["refresh", *args])
    return tmp, args


def test_refresh_publishes_everything(first_run):
    tmp, _ = first_run
    dist = tmp / "dist"
    assert len(list((tmp / "work" / "review").glob("*.json"))) == 18
    assert json.loads((dist / "data" / "patterns.json").read_text())["schema_version"] == 1
    assert (dist / "report.html").read_text().lstrip().lower().startswith("<!doctype html")
    page = (dist / "patterns.html").read_text()
    assert 'name="viewport"' in page and "prefers-color-scheme" in page and "<h1>" in page
    ins = json.loads((dist / "data" / "insights.json").read_text())
    assert set(ins) == INSIGHT_KEYS
    assert ins["user"] == "martin9987" and ins["time_class"] == "rapid"
    assert (ins["rating"], ins["peak"], ins["games_reviewed"]) == (1280, 1414, 18)
    assert ins["new_games_this_run"] == 0 and ins["last_refresh_status"] == "ok"
    assert len(ins["top"]) <= 3 and all(set(t) == TOP_KEYS for t in ins["top"])
    assert not list(dist.rglob("*.tmp*")), "atomic writes must not leave temp files"


def test_second_run_is_idempotent(first_run, capsys):
    tmp, args = first_run
    caches = {p: p.stat().st_mtime_ns for p in (tmp / "work" / "review").glob("*.json")}
    capsys.readouterr()
    main(["refresh", *args])
    out = capsys.readouterr().out
    assert "all 18 games already cached" in out and "0 reviewed this run (18 already cached)" in out
    assert {p: p.stat().st_mtime_ns for p in (tmp / "work" / "review").glob("*.json")} == caches


def test_quiet_prints_only_the_summary(first_run, capsys):
    _, args = first_run
    capsys.readouterr()
    main(["refresh", *args, "--quiet"])
    out = capsys.readouterr().out
    assert "already cached" in out.splitlines()[0] and "all 18 games already cached" not in out


def test_lock_prevents_overlap(first_run, capsys):
    tmp, args = first_run
    before = (tmp / "dist" / "data" / "insights.json").read_text()
    with open(tmp / "work" / ".refresh.lock", "w") as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        capsys.readouterr()
        main(["refresh", *args])  # returns normally = exit 0
    assert "already running" in capsys.readouterr().out
    assert (tmp / "dist" / "data" / "insights.json").read_text() == before
    main(["refresh", *args, "--quiet"])  # the lock is free again


def test_fetch_failure_continues_with_existing_data(first_run, monkeypatch, capsys):
    tmp, args = first_run
    monkeypatch.setattr(rf, "fetch_games", lambda *a, **k: (False, "scraper exit 1: no network"))
    capsys.readouterr()
    main(["refresh", *[a for a in args if a != "--no-fetch"]])
    cap = capsys.readouterr()
    assert "fetch failed" in cap.out and "continuing" in cap.out
    ins = json.loads((tmp / "dist" / "data" / "insights.json").read_text())
    assert ins["last_refresh_status"] == "fetch_failed" and "no network" in ins["status_detail"]
    assert ins["games_reviewed"] == 18


def test_new_games_after_fetch_are_counted(first_run, monkeypatch):
    tmp, args = first_run
    data = tmp / "data"
    removed = data / "martin9987" / "archives" / "2026-11.json"
    saved = removed.read_bytes()
    removed.unlink()

    def fake_fetch(user, d, quiet=False):  # the "download" brings the month back
        removed.write_bytes(saved)
        return True, "ok"

    monkeypatch.setattr(rf, "fetch_games", fake_fetch)
    work = tmp / "work2"
    shutil.copytree(tmp / "work" / "review", work / "review")
    # reviews of the missing month's games are cached, so nothing is re-reviewed; only the count changes
    main(["refresh", *[a if a != str(tmp / "work") else str(work) for a in args if a != "--no-fetch"], "--quiet"])
    ins = json.loads((tmp / "dist" / "data" / "insights.json").read_text())
    assert ins["new_games_this_run"] > 0 and ins["last_refresh_status"] == "ok"


def test_missing_publish_dir_is_skipped(first_run, capsys):
    tmp, args = first_run
    a = list(args)
    a[a.index("--publish") + 1] = str(tmp / "nope")
    capsys.readouterr()
    main(["refresh", *a])
    assert "does not exist; skipping publish" in capsys.readouterr().out
    assert not (tmp / "nope").exists()


def test_no_games_fails_clearly(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        main(["refresh", "--no-fetch", "--data", str(tmp_path / "d"), "--work", str(tmp_path / "w"),
              "--out", str(tmp_path / "o"), "--publish", str(tmp_path), "--nice", "0"])
    assert e.value.code == 1
    assert "FAILED at step 'review'" in capsys.readouterr().err


# ---- markdown -> html

def test_markdown_escapes_html():
    page = rf.markdown_to_html("# T <script>alert(1)</script>\n\n- **<b>x</b>** & \"q\"\n")
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert "<strong>&lt;b&gt;x&lt;/b&gt;</strong> &amp; &quot;q&quot;" in page


def test_markdown_renders_links_bold_bullets_headings():
    md = ("# Title *x*\n\nintro line one\nline two\n\n## 1. Fork\n\n"
          "- **607×** in 496 games · ~10.3 points\n"
          "- **On chess.com:** Puzzles → theme *Defense* and _Pins_\n"
          "- [game, move 21](https://www.chess.com/game/live/1?a=1&b=2_x_y)\n\n_footer note_\n")
    page = rf.markdown_to_html(md)
    assert "<h1>Title <em>x</em></h1>" in page and "<h2>1. Fork</h2>" in page
    assert "<p>intro line one line two</p>" in page
    assert page.count("<ul>") == 1 and page.count("<li>") == 3
    assert "<strong>607×</strong>" in page and "<em>Defense</em>" in page and "<em>Pins</em>" in page
    assert '<a href="https://www.chess.com/game/live/1?a=1&amp;b=2_x_y" rel="noopener noreferrer">game, move 21</a>' in page
    assert "<p><em>footer note</em></p>" in page
    assert "<title>Title x</title>" in page


def test_markdown_rejects_non_http_links():
    page = rf.markdown_to_html("[bad](javascript:alert(1)) and [ok](https://example.com)")
    assert "href=\"javascript" not in page and 'href="https://example.com"' in page


def test_insights_top_has_a_ready_to_display_practice_string():
    from chess_learning import patterns as P

    def entry(key, name):
        pr = P.practice_block(P.PRACTICE[key], "habit")
        return ({"key": key, "name": name, "practice": pr, "trend": {"direction": "flat"}},
                {"key": key, "name": name, "occurrences": 9, "games": 7, "points_per_100": 1.0, "arrow": "→",
                 "trend": "flat", "chesscom_themes": pr["chesscom_themes"]})
    (mt, mt_top), (fk, fk_top) = entry("missed_threat", "Missed opponent's threat"), entry("fork", "Fork")
    pj = {"patterns": [mt, fk], "summary": {"top_repeated": [mt_top, fk_top]}, "totals": {"games": 5}}
    top = rf.build_insights(pj, None, "rapid", 0, "ok", None)["top"]
    assert all(set(t) == TOP_KEYS for t in top)
    assert top[0]["themes"] == [] and top[0]["practice_url"] == "https://lichess.org/training/defensiveMove"
    assert top[0]["practice"] == "lichess.org/training/defensiveMove (chess.com removed its Defense theme)"
    assert top[1]["themes"] == ["Fork"] and top[1]["practice"] == "chess.com Puzzles → Custom → Fork"
    assert top[1]["practice_url"] == "https://www.chess.com/puzzles/learning"
