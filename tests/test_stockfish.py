"""Offline tests for Stockfish discovery, downloads, and scheduling."""

import json
import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

from chess_learning import engine

REPO = Path(__file__).resolve().parents[1]
ASSET_BASE = "https://example.invalid/Stockfish/"
MAC_UNIVERSAL = "stockfish-macos-universal.tar.gz"
LINUX_X86_UNIVERSAL = "stockfish-linux-x86-64-universal.tar.gz"
LINUX_ARM_UNIVERSAL = "stockfish-linux-arm64-universal.tar.gz"
MAC_M1 = "stockfish-macos-m1-apple-silicon.tar"
MAC_AVX2 = "stockfish-macos-x86-64-avx2.tar"
LINUX_AVX2 = "stockfish-ubuntu-x86-64-avx2.tar"
SF19 = (MAC_UNIVERSAL, LINUX_X86_UNIVERSAL, LINUX_ARM_UNIVERSAL)
SF18 = (MAC_M1, MAC_AVX2, LINUX_AVX2)


def print_asset(tmp_path, os_name, arch, assets):
    release = tmp_path / "release.json"
    release.write_text(json.dumps({"assets": [
        {"name": name, "browser_download_url": ASSET_BASE + name}
        for name in assets
    ]}))
    return subprocess.run(
        ["bash", str(REPO / "scripts" / "get_stockfish.sh"), "--print-asset"],
        cwd=tmp_path,
        env={**os.environ, "PYTHON": sys.executable, "STOCKFISH_OS": os_name,
             "STOCKFISH_ARCH": arch, "STOCKFISH_RELEASE_JSON": release.name},
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("os_name,arch,expected_sf19,expected_sf18", [
    ("Darwin", "arm64", MAC_UNIVERSAL, MAC_M1),
    ("Darwin", "x86_64", MAC_UNIVERSAL, MAC_AVX2),
    ("Linux", "x86_64", LINUX_X86_UNIVERSAL, LINUX_AVX2),
    ("Linux", "aarch64", LINUX_ARM_UNIVERSAL, None),
])
def test_release_assets(tmp_path, os_name, arch, expected_sf19, expected_sf18):
    for assets, expected in ((SF19, expected_sf19), (SF18, expected_sf18)):
        result = print_asset(tmp_path, os_name, arch, assets)
        if expected is None:
            assert result.returncode != 0
            assert f"no Stockfish asset for {os_name}/{arch}" in result.stderr
        else:
            assert result.returncode == 0, result.stderr
            assert result.stdout == ASSET_BASE + expected + "\n"


@pytest.mark.parametrize("os_name,arch,fallback,preferred", [
    ("Darwin", "arm64", "stockfish-macos-legacy-arm64.tar.gz", MAC_M1),
    ("Darwin", "x86_64", "stockfish-macos-x86-64.tar.gz", MAC_AVX2),
    ("Linux", "amd64", "stockfish-linux-x86-64.tar.gz", LINUX_AVX2),
    ("Linux", "arm64", "stockfish-ubuntu-aarch64-neon.tar", LINUX_ARM_UNIVERSAL),
])
def test_asset_priority_and_fallback(tmp_path, os_name, arch, fallback, preferred):
    for assets, expected in (((fallback,), fallback), ((fallback, preferred), preferred)):
        result = print_asset(tmp_path, os_name, arch, (expected + ".sha256", *assets))
        assert result.returncode == 0, result.stderr
        assert result.stdout == ASSET_BASE + expected + "\n"


def test_asset_priority_across_release_formats(tmp_path):
    for os_name, arch, expected in (("Darwin", "arm64", MAC_UNIVERSAL),
                                    ("Darwin", "x86_64", MAC_UNIVERSAL),
                                    ("Linux", "x86_64", LINUX_AVX2)):
        assets = (*SF18, *SF19) if os_name == "Darwin" else (*SF19, *SF18)
        result = print_asset(tmp_path, os_name, arch, assets)
        assert result.returncode == 0, result.stderr
        assert result.stdout == ASSET_BASE + expected + "\n"


@pytest.mark.parametrize("os_name,arch", [("FreeBSD", "x86_64"), ("Linux", "riscv64")])
def test_unsupported_platform(tmp_path, os_name, arch):
    result = print_asset(tmp_path, os_name, arch, SF19)
    assert result.returncode != 0
    assert f"unsupported Stockfish platform: {os_name}/{arch}" in result.stderr


def test_find_stockfish_precedence(monkeypatch):
    explicit = "/custom/stockfish"
    configured = "/configured/stockfish"
    on_path = "/on-path/stockfish"
    candidates = (explicit, configured, "bin/stockfish", on_path,
                  "/opt/homebrew/bin/stockfish", "/usr/local/bin/stockfish")
    files = set(candidates)
    executable = set(candidates)
    monkeypatch.setenv("STOCKFISH", configured)
    monkeypatch.setattr(engine.shutil, "which", lambda name: on_path if name == "stockfish" else None)
    monkeypatch.setattr(engine.Path, "is_file", lambda path: str(path) in files)
    monkeypatch.setattr(engine.os, "access", lambda path, mode: mode == os.X_OK and path in executable)

    for candidate in candidates:
        assert engine.find_stockfish(explicit) == candidate
        if candidate in (explicit, on_path):
            files.remove(candidate)
        else:
            executable.remove(candidate)

    with pytest.raises(SystemExit, match="Stockfish not found"):
        engine.find_stockfish(explicit)


def test_launchd_refresh_schedule():
    label = "io.stilltrying.learning-chess.refresh"
    agent = plistlib.loads((REPO / "deploy" / "launchd" / f"{label}.plist").read_bytes())
    assert agent["Label"] == label
    assert agent["ProgramArguments"] == ["__REPO__/.venv/bin/chess-learning", "refresh", "--quiet"]
    assert agent["WorkingDirectory"] == "__REPO__"
    assert agent["StartCalendarInterval"] == {"Weekday": 1, "Hour": 6, "Minute": 0}
    assert agent["StandardOutPath"] == agent["StandardErrorPath"] == "__REPO__/work/refresh.log"
    assert agent["EnvironmentVariables"]["PATH"] == "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    assert agent["Nice"] == 10
    assert agent["LowPriorityIO"] is True
    assert agent["ProcessType"] == "Background"
