"""Issue #5: the same username on chess.com and lichess. Each site's games live in data/<site>/<user>/, legacy
data/<user>/ folders keep working while they hold one site's games, and nothing ever writes into or reads from
the other site's folder. Network and Stockfish are mocked."""

import importlib.util
import json
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from unblunder import cli
from unblunder import refresh as rf
from unblunder.cli import main
from unblunder.games import account_for, detect_user, dir_site, find_account, find_accounts, load_games

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
RAW = [json.loads(line) for line in (FIXTURES / "lichess" / "thibault.ndjson").read_text().splitlines() if line.strip()]


def _script(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


li, cc = _script("fetch_lichess_games"), _script("fetch_chesscom_games")


def chesscom_months(user="thibault") -> dict[str, bytes]:
    """The fixture chess.com months, re-owned by `user`. Like real live games, no record has start_time."""
    out = {}
    for p in sorted((FIXTURES / "data" / "martin9987" / "archives").glob("*.json")):
        text = re.sub(r"(?i)martin9987", user, p.read_text())
        assert all("start_time" not in g for g in json.loads(text)["games"])
        out[p.stem] = text.encode()
    return out


@pytest.fixture
def offline(monkeypatch):
    """Both fetchers with the network mocked: lichess streams the 3 fixture games, chess.com serves 2 months."""
    months = chesscom_months()
    monkeypatch.setattr(li, "fetch_user", lambda user: {"id": "thibault", "perfs": {"rapid": {"rating": 1830}}})
    monkeypatch.setattr(li, "stream_games", lambda user, since_ms, limit: iter(
        [g for g in RAW if since_ms is None or g["createdAt"] >= since_ms]))

    def fetch_json(url):
        if url.endswith("/games/archives"):
            data = {"archives": [f"{cc.API}/thibault/games/{ym.replace('-', '/')}" for ym in months]}
        elif url.endswith("/stats"):
            data = {"chess_rapid": {"last": {"rating": 1280}}}
        else:
            ym = "-".join(url.rsplit("/", 2)[-2:])
            return months[ym], json.loads(months[ym])
        return json.dumps(data).encode(), data

    monkeypatch.setattr(cc, "fetch_json", fetch_json)
    return months


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def sites_of(arch: Path, user="thibault") -> set[str]:
    return {g.site for g in load_games(arch, user, "all")}


def legacy_chesscom(data: Path, user="thibault") -> Path:
    """A data/<user>/ folder as the chess.com fetcher wrote it before sites were kept apart (manifest without site)."""
    root = data / user
    for ym, raw in chesscom_months(user).items():
        (root / "archives").mkdir(parents=True, exist_ok=True)
        (root / "archives" / f"{ym}.json").write_bytes(raw)
    (root / "manifest.json").write_text(json.dumps({"username": user, "months": {}}))
    return root


# ---------------------------------------------------------------- the fetchers keep the sites apart

def test_lichess_then_chesscom_for_the_same_username_keeps_both(tmp_path, offline):
    assert li.main(["thibault", "--out", str(tmp_path)]) == 0
    lichess_before = snapshot(tmp_path / "lichess")
    assert cc.main(["thibault", "--out", str(tmp_path)]) == 0
    assert snapshot(tmp_path / "lichess") == lichess_before  # chess.com did not replace a single lichess month
    assert sites_of(tmp_path / "lichess" / "thibault" / "archives") == {"lichess"}
    assert sites_of(tmp_path / "chesscom" / "thibault" / "archives") == {"chesscom"}
    assert len(load_games(tmp_path / "chesscom" / "thibault" / "archives", "thibault", "all")) == 20
    for site in ("chesscom", "lichess"):
        assert json.loads((tmp_path / site / "thibault" / "manifest.json").read_text())["site"] == site
    assert not (tmp_path / "thibault").exists()
    assert {(a.site, a.user) for a in find_accounts(tmp_path)} == {("chesscom", "thibault"), ("lichess", "thibault")}


def test_chesscom_without_start_time_then_lichess_does_not_crash(tmp_path, offline):
    assert cc.main(["thibault", "--out", str(tmp_path)]) == 0
    chesscom_before = snapshot(tmp_path / "chesscom")
    assert li.main(["thibault", "--out", str(tmp_path)]) == 0  # used to raise KeyError('start_time')
    assert li.main(["thibault", "--out", str(tmp_path)]) == 0  # and the incremental run after it
    assert snapshot(tmp_path / "chesscom") == chesscom_before
    assert len(load_games(tmp_path / "lichess" / "thibault" / "archives", "thibault")) == 3


def test_lichess_next_to_a_legacy_chesscom_folder_leaves_it_alone(tmp_path, offline):
    legacy = legacy_chesscom(tmp_path)
    before = snapshot(legacy)
    assert li.main(["thibault", "--out", str(tmp_path)]) == 0
    assert snapshot(legacy) == before
    assert sites_of(tmp_path / "lichess" / "thibault" / "archives") == {"lichess"}


def test_the_lichess_fetcher_tolerates_records_without_start_time(tmp_path, offline):
    """Even a foreign record inside the lichess folder (hand-copied, say) neither crashes it nor sets the resume point."""
    arch = tmp_path / "lichess" / "thibault" / "archives"
    arch.mkdir(parents=True)
    stray = json.loads(chesscom_months()["2026-11"])["games"][0]
    (arch / "2026-11.json").write_text(json.dumps({"games": [stray]}))
    assert li.main(["thibault", "--out", str(tmp_path)]) == 0
    assert li.started(stray) == stray["end_time"]
    assert li.merge_month(arch, "2026-11", []) >= 1


def test_a_legacy_folder_of_the_fetchers_own_site_is_updated_in_place(tmp_path, offline):
    legacy = legacy_chesscom(tmp_path)
    assert cc.player_root(tmp_path, "thibault") == legacy
    assert li.player_root(tmp_path, "thibault") == tmp_path / "lichess" / "thibault"
    assert cc.main(["thibault", "--out", str(tmp_path)]) == 0
    assert json.loads((legacy / "manifest.json").read_text())["site"] == "chesscom"
    assert not (tmp_path / "chesscom").exists()  # no second copy, no re-download


def test_a_mixed_legacy_folder_is_never_written(tmp_path, offline):
    legacy = legacy_chesscom(tmp_path)
    (legacy / "archives" / "2026-12.json").write_text(json.dumps({"games": [li.convert(RAW[0])]}))
    before = snapshot(legacy)
    assert dir_site(legacy) == cc.dir_site(legacy) == li.dir_site(legacy) == "mixed"
    assert cc.main(["thibault", "--out", str(tmp_path)]) == 0 and li.main(["thibault", "--out", str(tmp_path)]) == 0
    assert snapshot(legacy) == before
    assert sites_of(tmp_path / "chesscom" / "thibault" / "archives") == {"chesscom"}
    assert sites_of(tmp_path / "lichess" / "thibault" / "archives") == {"lichess"}


def test_the_fetchers_and_the_package_agree_on_a_folders_site(tmp_path):
    cases = {
        "empty": ({}, None),
        "chesscom_old_manifest": ({"username": "x"}, "chesscom"),
        "lichess_manifest_no_games": ({"site": "lichess"}, "lichess"),
    }
    for name, (manifest, _) in cases.items():
        (tmp_path / name / "archives").mkdir(parents=True)
        (tmp_path / name / "manifest.json").write_text(json.dumps(manifest))
    (tmp_path / "chesscom_old_manifest" / "archives" / "2026-11.json").write_bytes(chesscom_months()["2026-11"])
    for name, (_, want) in cases.items():
        assert dir_site(tmp_path / name) == cc.dir_site(tmp_path / name) == li.dir_site(tmp_path / name) == want, name


# ---------------------------------------------------------------- reading: legacy folders, ambiguity

def test_a_legacy_single_site_folder_still_works(tmp_path):
    shutil.copytree(FIXTURES / "data", tmp_path / "data")
    data = tmp_path / "data"
    assert detect_user(data) == "martin9987" and detect_user(data, "chesscom") == "martin9987"
    acct = find_account(data, "Martin9987", "chesscom")
    assert (acct.site, acct.root, acct.legacy) == ("chesscom", data / "martin9987", True)
    assert len(load_games(acct.root / "archives", "martin9987")) == 18
    assert rf.player_site(data, "martin9987") == "chesscom"
    assert find_account(data, "martin9987", "lichess") is None  # never served as lichess games
    assert account_for(data, "martin9987", "lichess").root == data / "lichess" / "martin9987"


def test_a_legacy_lichess_folder_still_works(tmp_path, offline):
    li.main(["thibault", "--out", str(tmp_path)])
    (tmp_path / "lichess" / "thibault").rename(tmp_path / "thibault")  # as the old fetcher left it
    (tmp_path / "lichess").rmdir()
    assert li.player_root(tmp_path, "thibault") == tmp_path / "thibault"
    acct = find_account(tmp_path)
    assert (acct.site, acct.user, acct.legacy) == ("lichess", "thibault", True)
    assert rf.player_site(tmp_path, "thibault") == "lichess"


def test_the_same_username_on_both_sites_needs_site(tmp_path, offline):
    li.main(["thibault", "--out", str(tmp_path)])
    cc.main(["thibault", "--out", str(tmp_path)])
    for call in (lambda: detect_user(tmp_path), lambda: find_account(tmp_path, "thibault"),
                 lambda: rf.player_site(tmp_path, "thibault")):
        with pytest.raises(SystemExit, match="pass --site"):
            call()
    assert detect_user(tmp_path, "lichess") == "thibault"
    assert find_account(tmp_path, "thibault", "lichess").root == tmp_path / "lichess" / "thibault"
    args = ["--data", str(tmp_path), "--work", str(tmp_path / "w"), "--out", str(tmp_path / "o"), "--time-class", "all"]
    with pytest.raises(SystemExit, match="pass --site"):
        main(["extract", *args])
    acct = cli._account(SimpleNamespace(data=str(tmp_path), user=None, site="chesscom"))
    assert acct.root == tmp_path / "chesscom" / "thibault"


def test_a_mixed_legacy_folder_fails_clearly_until_the_site_is_fetched(tmp_path, offline):
    legacy = legacy_chesscom(tmp_path)
    (legacy / "archives" / "2026-12.json").write_text(json.dumps({"games": [li.convert(RAW[0])]}))
    for site in (None, "chesscom", "lichess"):
        with pytest.raises(SystemExit, match="holds both chess.com and lichess games"):
            find_account(tmp_path, "thibault", site)
    li.main(["thibault", "--out", str(tmp_path)])
    assert find_account(tmp_path, "thibault", "lichess").root == tmp_path / "lichess" / "thibault"
    with pytest.raises(SystemExit, match="holds both"):  # chess.com still has only the mixed folder
        find_account(tmp_path, "thibault", "chesscom")


# ---------------------------------------------------------------- `start`

def _start(monkeypatch, tmp_path, fetch, *argv):
    monkeypatch.setattr(cli, "find_stockfish", lambda explicit=None: "/usr/bin/stockfish")
    monkeypatch.setattr(rf, "fetch_games", fetch)
    ran = []
    for step in ("cmd_review", "cmd_extract", "cmd_patterns", "cmd_hints", "cmd_report"):
        monkeypatch.setattr(cli, step, lambda args, step=step: ran.append((step, args.user, args.site)))
    monkeypatch.setattr(cli, "cli_command", lambda: "unblunder")
    main(["start", *argv, "--data", str(tmp_path / "data"), "--work", str(tmp_path / "w"), "--out", str(tmp_path / "o")])
    return ran


@pytest.mark.parametrize("layout", ["legacy", "scoped"])
def test_a_failed_lichess_start_does_not_fall_back_to_chesscom_games(tmp_path, monkeypatch, layout):
    data = tmp_path / "data"
    root = legacy_chesscom(data)
    if layout == "scoped":
        (data / "chesscom").mkdir()
        root = root.rename(data / "chesscom" / "thibault")
    before = snapshot(data)

    def failing(user, d, quiet=False, site=None):
        assert site == "lichess"
        (Path(d) / "lichess" / user / "archives").mkdir(parents=True)  # the stream broke before any game
        return False, "scraper exit 1"

    with pytest.raises(SystemExit) as e:
        _start(monkeypatch, tmp_path, failing, "thibault", "--site", "lichess")
    assert "no games for thibault on lichess (scraper exit 1)" in str(e.value.code)
    assert "--site chesscom" in str(e.value.code)
    assert snapshot(data) == before and not (data / "lichess").exists()


def test_start_runs_on_the_requested_site_and_names_it_when_needed(tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    legacy_chesscom(data)

    def lichess_fetch(user, d, quiet=False, site=None):
        dest = Path(d) / site / user / "archives"
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "2026-12.json").write_text(json.dumps({"games": [li.convert(g) for g in RAW]}))
        return True, "ok"

    ran = _start(monkeypatch, tmp_path, lichess_fetch, "Thibault", "--site", "lichess")
    assert ran and all(r[1:] == ("thibault", "lichess") for r in ran)
    out = capsys.readouterr().out
    assert "analysing your rapid games (3 of 3)" in out  # the 20 chess.com games were not counted
    assert "  study app   unblunder web serve --user thibault --site lichess\n" in out
    assert "  later       unblunder refresh --user thibault --site lichess   (" in out


def test_start_for_the_only_player_prints_plain_commands(tmp_path, monkeypatch, capsys):
    def lichess_fetch(user, d, quiet=False, site=None):
        dest = Path(d) / site / user / "archives"
        dest.mkdir(parents=True)
        (dest / "2026-12.json").write_text(json.dumps({"games": [li.convert(g) for g in RAW]}))
        return True, "ok"

    _start(monkeypatch, tmp_path, lichess_fetch, "thibault", "--site", "lichess")
    out = capsys.readouterr().out
    assert "  study app   unblunder web serve\n" in out and "  later       unblunder refresh   (" in out


# ---------------------------------------------------------------- `refresh`

def _refresh(monkeypatch, tmp_path, *argv):
    """Run refresh up to the review; return (fetch calls, the games it would review, exit code)."""
    fetched, reviewed = [], []
    monkeypatch.setattr(rf, "fetch_games", lambda user, d, quiet=False, site=None: fetched.append((user, site)) or (True, "ok"))
    monkeypatch.setattr(rf, "find_stockfish", lambda explicit=None: "/usr/bin/stockfish")

    def review(games, *a, **k):
        reviewed.extend(games)
        raise rf.StepError("stop after the review step")

    monkeypatch.setattr(rf, "review_games", review)
    with pytest.raises(SystemExit) as e:
        main(["refresh", "--data", str(tmp_path), "--work", str(tmp_path / "w"), "--out", str(tmp_path / "o"),
              "--publish", str(tmp_path / "nope"), "--nice", "0", "--time-class", "rapid", *argv])
    return fetched, reviewed, e.value.code


def test_refresh_targets_the_requested_site(tmp_path, monkeypatch, offline, capsys):
    li.main(["thibault", "--out", str(tmp_path)])
    cc.main(["thibault", "--out", str(tmp_path)])
    fetched, reviewed, _ = _refresh(monkeypatch, tmp_path, "--user", "thibault", "--site", "lichess")
    assert fetched == [("thibault", "lichess")] and len(reviewed) == 3 and {g.site for g in reviewed} == {"lichess"}
    fetched, reviewed, _ = _refresh(monkeypatch, tmp_path, "--site", "chesscom")
    assert fetched == [("thibault", "chesscom")] and len(reviewed) == 18 and {g.site for g in reviewed} == {"chesscom"}
    capsys.readouterr()
    fetched, reviewed, code = _refresh(monkeypatch, tmp_path, "--user", "thibault")
    assert code == 1 and fetched == [] and reviewed == []
    assert "pass --site" in capsys.readouterr().err


def test_refresh_detects_the_only_player_and_its_site(tmp_path, monkeypatch, offline):
    li.main(["thibault", "--out", str(tmp_path)])
    fetched, reviewed, _ = _refresh(monkeypatch, tmp_path)
    assert fetched == [("thibault", "lichess")] and {g.site for g in reviewed} == {"lichess"}


def test_refresh_keeps_updating_a_legacy_chesscom_folder(tmp_path, monkeypatch):
    legacy_chesscom(tmp_path)
    fetched, reviewed, _ = _refresh(monkeypatch, tmp_path)
    assert fetched == [("thibault", "chesscom")] and len(reviewed) == 18


def test_refresh_on_a_mixed_legacy_folder_fails_clearly(tmp_path, monkeypatch, capsys):
    legacy = legacy_chesscom(tmp_path)
    (legacy / "archives" / "2026-12.json").write_text(json.dumps({"games": [li.convert(RAW[0])]}))
    before = snapshot(legacy)
    fetched, reviewed, code = _refresh(monkeypatch, tmp_path, "--no-fetch")
    assert code == 1 and reviewed == [] and "holds both chess.com and lichess games" in capsys.readouterr().err
    assert snapshot(legacy) == before


def test_mixed_legacy_folder_no_longer_blocks_once_refetched_with_site(tmp_path, monkeypatch, offline):
    legacy = legacy_chesscom(tmp_path)
    (legacy / "archives" / "2026-12.json").write_text(json.dumps({"games": [li.convert(RAW[0])]}))
    before = snapshot(legacy)
    li.main(["thibault", "--out", str(tmp_path)])
    assert snapshot(legacy) == before
    # Refetching into data/lichess/thibault unblocks lookup, player_site, and refresh without --site
    assert find_account(tmp_path).site == "lichess"
    assert find_account(tmp_path, "thibault").site == "lichess"
    assert rf.player_site(tmp_path, "thibault") == "lichess"
    with pytest.raises(SystemExit, match="holds both"):
        find_account(tmp_path, "thibault", "chesscom")
    fetched, reviewed, _ = _refresh(monkeypatch, tmp_path, "--user", "thibault")
    assert fetched == [("thibault", "lichess")] and len(reviewed) == 3 and {g.site for g in reviewed} == {"lichess"}
