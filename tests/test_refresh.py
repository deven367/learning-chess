"""`unblunder refresh` on the fixture archives: outputs, idempotence, lock, fetch failure, markdown -> html."""

import fcntl
import json
import shutil
from pathlib import Path

import pytest

from unblunder import engine as eng
from unblunder import refresh as rf
from unblunder.cli import main
from unblunder.games import load_games

FIXTURES = Path(__file__).parent / "fixtures" / "data"
REPO = Path(__file__).resolve().parents[1]
INSIGHT_KEYS = {"schema_version", "generated", "as_of", "user", "time_class", "rating", "peak", "games_reviewed",
                "new_games_this_run", "top", "last_refresh_status", "status_detail"}
TOP_KEYS = {"name", "occurrences", "games", "points_per_100", "trend", "arrow", "themes", "habit", "practice", "practice_url"}


def _stockfish():
    try:
        return eng.find_stockfish(str(REPO / "bin" / "stockfish"))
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


@pytest.mark.parametrize("failure", ["write", "replace", "startup"])
def test_refresh_review_failure_preserves_publication(first_run, tmp_path, monkeypatch, capsys, failure):
    src, args = first_run
    args = [str(tmp_path / Path(a).name) if a in {str(src / d) for d in ("work", "out", "dist")} else a for a in args]
    args[args.index("--workers") + 1] = "1"
    for directory in ("work", "out", "dist"):
        shutil.copytree(src / directory, tmp_path / directory)

    work, dist = tmp_path / "work", tmp_path / "dist"
    completed, failed = load_games(src / "data/martin9987/archives", "martin9987")[-2:]
    completed_cache, failed_cache = (eng.cache_path(work, g.uuid) for g in (completed, failed))
    completed_cache.unlink()
    failed_cache.unlink()
    previous = {dist / name: (dist / name).read_bytes() for name in ("data/patterns.json", "report.html", "patterns.html")}
    insights = dist / "data/insights.json"
    previous_insights = json.loads(insights.read_text())

    message = f"simulated {failure} error"
    write_text, replace = Path.write_text, Path.replace

    def fail_write(path, data, *args, **kwargs):
        if path.parent == failed_cache.parent and path.suffix == ".tmp" and json.loads(data)["uuid"] == failed.uuid:
            write_text(path, data[:5], *args, **kwargs)
            raise OSError(message)
        return write_text(path, data, *args, **kwargs)

    def fail_replace(path, target):
        if target == failed_cache:
            assert json.loads(path.read_text())["uuid"] == failed.uuid
            raise OSError(message)
        return replace(path, target)

    def fail_start(*args, **kwargs):
        raise OSError(message)

    if failure == "write":
        monkeypatch.setattr(Path, "write_text", fail_write)
    elif failure == "replace":
        monkeypatch.setattr(Path, "replace", fail_replace)
    else:
        monkeypatch.setattr(eng.chess.engine.SimpleEngine, "popen_uci", fail_start)

    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        main(["refresh", *args, "--quiet"])
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert "FAILED at step 'review'" in output.err and message in output.err
    assert "published" not in output.out
    after = json.loads(insights.read_text())
    if failure != "startup":
        assert failed.uuid in output.err and failed.uuid in after["status_detail"]
        assert json.loads(completed_cache.read_text())["uuid"] == completed.uuid
    assert after == {**previous_insights, "last_refresh_status": "failed: review", "status_detail": after["status_detail"]}
    assert message in after["status_detail"]
    for path, data in previous.items():
        assert path.read_bytes() == data
    assert not failed_cache.exists()
    assert not list(failed_cache.parent.glob("*.tmp"))


def test_review_accounts_for_partial_failure_with_quiet_logging(first_run, tmp_path, monkeypatch, capsys):
    src, args = first_run
    games = load_games(src / "data/martin9987/archives", "martin9987")[:3]
    cached, good, bad = games
    cache = eng.cache_path(tmp_path, cached.uuid)
    cache.parent.mkdir()
    shutil.copyfile(eng.cache_path(src / "work", cached.uuid), cache)
    analyse_game = eng.analyse_game

    def fail_analysis(engine, game, settings):
        if game.uuid == bad.uuid:
            raise ValueError("invalid PGN")
        return analyse_game(engine, game, settings)

    monkeypatch.setattr(eng, "analyse_game", fail_analysis)
    capsys.readouterr()
    stats = eng.review_games(games, tmp_path, args[args.index("--engine") + 1], eng.Settings(depth=6),
                             workers=2, log=lambda *_: None)
    assert (stats["games"], stats["cached"], stats["reviewed"], stats["failed"]) == (3, 1, 1, 1)
    assert stats["positions"] == len(good.moves_and_clocks[0]) + 1 and stats["seconds"] > 0
    assert len(stats["errors"]) == 1 and bad.uuid in stats["errors"][0] and "invalid PGN" in stats["errors"][0]
    assert eng.load_review(tmp_path, good.uuid) is not None and eng.load_review(tmp_path, bad.uuid) is None
    output = capsys.readouterr()
    assert not output.out
    assert "1 of 2 uncached games failed" in output.err and bad.uuid in output.err and "invalid PGN" in output.err


def test_review_cli_preserves_old_cache_on_replace_failure(first_run, tmp_path, monkeypatch):
    src, args = first_run
    data, work = src / "data", tmp_path / "work"
    game = load_games(data / "martin9987/archives", "martin9987")[-1]
    cache = eng.cache_path(work, game.uuid)
    cache.parent.mkdir(parents=True)
    old = eng.cache_path(src / "work", game.uuid).read_bytes()
    cache.write_bytes(old)

    def fail_replace(path, target):
        assert target == cache
        raise OSError("simulated replace error")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(SystemExit, match=f"review: .*{game.uuid}.*simulated replace error"):
        main(["review", "--data", str(data), "--work", str(work), "--last", "1", "--workers", "1",
              "--engine", args[args.index("--engine") + 1], "--depth", "5", "--force"])
    assert cache.read_bytes() == old
    assert list(cache.parent.iterdir()) == [cache]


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

    def fake_fetch(user, d, quiet=False, site=None):  # the "download" brings the month back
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
    from unblunder import patterns as P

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


def test_refresh_marks_partial_review_failure_in_insights(first_run, tmp_path, monkeypatch, capsys):
    src, args = first_run
    args = [str(tmp_path / Path(a).name) if a in {str(src / d) for d in ("work", "out", "dist")} else a for a in args]
    args[args.index("--workers") + 1] = "1"
    for directory in ("work", "out", "dist"):
        shutil.copytree(src / directory, tmp_path / directory)
    work, dist = tmp_path / "work", tmp_path / "dist"
    good, bad = load_games(src / "data/martin9987/archives", "martin9987")[-2:]
    for g in (good, bad):
        eng.cache_path(work, g.uuid).unlink()
    real_analyse = eng.analyse_game

    def fail_one(engine, game, settings):
        if game.uuid == bad.uuid:
            raise ValueError("corrupt pgn")
        return real_analyse(engine, game, settings)

    monkeypatch.setattr(eng, "analyse_game", fail_one)
    capsys.readouterr()
    main(["refresh", *args, "--quiet"])
    ins = json.loads((dist / "data/insights.json").read_text())
    assert ins["last_refresh_status"] == "review_partial"
    assert "1 game failed review" in (ins["status_detail"] or "")
    assert bad.uuid in capsys.readouterr().err


def test_review_stops_promptly_on_keyboard_interrupt(first_run, tmp_path, monkeypatch):
    import threading
    from concurrent.futures import Future

    src, _ = first_run
    games = load_games(src / "data/martin9987/archives", "martin9987")[:4]
    entered = threading.Event()
    calls = 0

    class DummyEngine:
        def configure(self, _opts):
            pass

        def close(self):
            pass

    def slow_analyse(engine, game, settings):
        nonlocal calls
        calls += 1
        entered.set()
        stop = getattr(eng._WORKER_STATE, "stop", None)
        if stop is not None:
            stop.wait(5)
        return None

    monkeypatch.setattr(eng.chess.engine.SimpleEngine, "popen_uci", lambda _p: DummyEngine())
    monkeypatch.setattr(eng, "analyse_game", slow_analyse)
    orig_result = Future.result

    def interrupt_once(self, timeout=None):
        entered.wait(2)
        raise KeyboardInterrupt()

    monkeypatch.setattr(Future, "result", interrupt_once)
    t0 = eng.time.perf_counter()
    with pytest.raises(KeyboardInterrupt):
        eng.review_games(games, tmp_path, "/bin/true", eng.Settings(depth=1), workers=1)
    assert eng.time.perf_counter() - t0 < 2.0
    assert calls <= 1
    monkeypatch.setattr(Future, "result", orig_result)
