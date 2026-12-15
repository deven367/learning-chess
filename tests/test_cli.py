from pathlib import Path

import pytest

from unblunder import cli


def test_cli_command_from_source_checkout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.cli_command() == "uv run unblunder"


@pytest.mark.parametrize(("environment", "command"), [
    (Path("cache/uv/archive-v0/FxbqsKoNshOutPl9"), "uvx unblunder"),
    (Path("venv"), "unblunder"),
], ids=["uvx", "installed-wheel"])
def test_cli_command_from_wheel(environment, command, tmp_path, monkeypatch):
    prefix = tmp_path / environment
    cli_path = prefix / "lib" / "python3.13" / "site-packages" / "unblunder" / "cli.py"
    monkeypatch.setattr(cli, "__file__", str(cli_path))
    monkeypatch.setattr(cli.sys, "prefix", str(prefix))

    assert cli.cli_command() == command
