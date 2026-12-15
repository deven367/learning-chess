from pathlib import Path
from types import SimpleNamespace

import pytest

from unblunder import cli
from unblunder import refresh as rf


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
