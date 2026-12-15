import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from unblunder import cli, hints
from unblunder import refresh as rf
from unblunder.engine import cache_path


def test_cli_command_from_source_checkout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.cli_command() == "uv run unblunder"


@pytest.mark.parametrize(("environment", "command"), [
    (Path("cache/uv/archive-v0/FxbqsKoNshOutPl9"), "uvx unblunder"),
    (Path("cache/uv/environments-v2/abc12345"), "uvx unblunder"),
    (Path("share/uv/tools/unblunder"), "unblunder"),
    (Path("venv"), "unblunder"),
], ids=["uvx-archive", "uvx-environments", "uv-tool-install", "installed-wheel"])
def test_cli_command_from_wheel(environment, command, tmp_path, monkeypatch):
    prefix = tmp_path / environment
    cli_path = prefix / "lib" / "python3.13" / "site-packages" / "unblunder" / "cli.py"
    monkeypatch.setattr(cli, "__file__", str(cli_path))
    monkeypatch.setattr(cli.sys, "prefix", str(prefix))

    assert cli.cli_command() == command


def test_cli_command_follows_symlinked_uvx_prefix(tmp_path, monkeypatch):
    real_prefix = tmp_path / "cache" / "uv" / "archive-v0" / "FxbqsKoNshOutPl9"
    real_prefix.mkdir(parents=True)
    link_prefix = tmp_path / "current-env"
    link_prefix.symlink_to(real_prefix)
    cli_path = link_prefix / "lib" / "python3.13" / "site-packages" / "unblunder" / "cli.py"
    monkeypatch.setattr(cli, "__file__", str(cli_path))
    monkeypatch.setattr(cli.sys, "prefix", str(link_prefix))

    assert cli.cli_command() == "uvx unblunder"


def test_start_summary_includes_non_rapid_time_class(tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    (data / "alice" / "archives").mkdir(parents=True)
    monkeypatch.setattr(cli, "find_stockfish", lambda explicit=None: "/usr/bin/stockfish")
    monkeypatch.setattr(rf, "fetch_games", lambda user, d, site=None: (True, "ok"))
    monkeypatch.setattr(cli, "load_games", lambda *a, **kw: [SimpleNamespace(time_class="blitz")])
    for step in ("cmd_review", "cmd_extract", "cmd_patterns", "cmd_hints", "cmd_report"):
        monkeypatch.setattr(cli, step, lambda args: None)
    monkeypatch.setattr(cli, "cli_command", lambda: "uvx unblunder")

    cli.main(["start", "alice", "--data", str(data), "--work", str(tmp_path / "work"), "--out", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert "  study app   uvx unblunder web serve --time-class blitz\n" in out
    assert "  later       uvx unblunder refresh --time-class blitz   (fetches and reviews only new games)\n" in out


@pytest.fixture
def forbid_hint_generation(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("hint generation ran without critical positions")

    monkeypatch.setattr(hints, "generate_hints", fail)


@pytest.mark.parametrize("argv", [
    pytest.param(["start", "alice"], id="start"),
    pytest.param(["all"], id="all"),
    pytest.param(["start", "alice", "--no-hints"], id="start-no-hints"),
])
def test_report_with_no_critical_positions(argv, tmp_path, monkeypatch, capsys, forbid_hint_generation):
    data, work, out = (tmp_path / name for name in ("data", "work", "out"))
    archive = data / "chesscom" / "alice" / "archives" / "2026-10.json"
    archive.parent.mkdir(parents=True)
    archive.write_text(json.dumps({"games": [{
        "uuid": "short-game", "url": "https://www.chess.com/game/live/1", "end_time": 1791584000,
        "time_class": "rapid", "time_control": "600", "pgn": "1. e4 e5 2. Nf3 Nc6 *",
        "white": {"username": "alice", "rating": 1200}, "black": {"username": "bob", "rating": 1200},
    }]}))
    # Seed a depth-6 review so the result stays independent of Stockfish versions.
    review = cache_path(work, "short-game")
    review.parent.mkdir(parents=True)
    review.write_text(json.dumps({"uuid": "short-game", "settings": {"depth": 6},
                                  "evals": [0] * 5, "pvs": [[] for _ in range(5)]}))
    (work / "hints.jsonl").write_text('{"id":"old-game:2"}\n')
    monkeypatch.setattr(cli, "find_stockfish", lambda explicit=None: "/usr/bin/stockfish")
    monkeypatch.setattr(rf, "fetch_games", lambda user, data, site=None: (True, "ok"))

    cli.main([*argv, "--data", str(data), "--work", str(work), "--out", str(out),
              "--depth", "6", "--workers", "1"])

    printed = capsys.readouterr().out
    assert f"{argv[0]}: done" in printed
    assert "extract: 0 critical positions from 1 reviewed games" in printed
    if "--no-hints" not in argv:
        assert "no puzzles or hints generated because there are no extracted critical positions" in printed
    assert (work / "critical_positions.jsonl").read_text() == ""
    assert not (work / "hints.jsonl").exists()
    assert (out / "puzzles.pgn").read_text() == ""
    assert "## Study these positions" in (out / "report.md").read_text()
    assert "<html" in (out / "report.html").read_text()


def test_hints_with_empty_extract(tmp_path, capsys, forbid_hint_generation):
    (tmp_path / "critical_positions.jsonl").touch()
    (tmp_path / "hints.jsonl").write_text('{"id":"old-game:2"}\n')

    cli.main(["hints", "--work", str(tmp_path)])

    assert "no puzzles or hints generated because there are no extracted critical positions" in capsys.readouterr().out
    assert not (tmp_path / "hints.jsonl").exists()


def test_hints_with_missing_extract(tmp_path):
    with pytest.raises(SystemExit, match=r"critical_positions\.jsonl is missing\. Run `unblunder extract` first\.") as error:
        cli.main(["hints", "--work", str(tmp_path)])

    assert error.value.code
