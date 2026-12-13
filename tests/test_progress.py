"""Study-progress sync API (`web serve`): union of device event logs, atomic store, validation, static files untouched."""

import http.client
import json
import socket
import threading
import time
from pathlib import Path

import pytest

from chess_learning import web
from chess_learning.cli import main
from chess_learning.web import MAX_BODY, ProgressStore, make_server

IDS = ["d6ce2fa3-e505-11f1-86f3-b0464e01000f:92", "0e96e2a4-23dd-11f1-9341-525d3d01000f:77", "abc:3"]
T0 = 1_796_000_000_000


@pytest.fixture
def site(tmp_path):
    root = tmp_path / "dist"
    (root / "data").mkdir(parents=True)
    (root / "index.html").write_text("<!DOCTYPE html><title>t</title>")
    (root / "app.js").write_text("export {};")
    (root / "data" / "index.json").write_text(json.dumps({"positions": [{"id": i} for i in IDS]}))
    return root


class Server:
    def __init__(self, root: Path, progress: Path):
        self.httpd = make_server(root, "127.0.0.1", 0, progress=progress)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def request(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"Content-Type": "application/json"} if body is not None else {}
        hdrs.update(headers or {})
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        c.request(method, path, body=data, headers=hdrs)
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = raw
        return r.status, r.headers, payload

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server(site, tmp_path):
    s = Server(site, tmp_path / "work" / "study_progress.json")
    yield s
    s.close()


def ev(n, pid=IDS[0], dev="mac", kind="grade", **kw):
    e = {"eid": f"{dev}-{n:04d}", "id": pid, "kind": kind, "grade": 3 if kind == "grade" else None,
         "attempts": 1, "hints": 0, "ok": True, "ts": T0 + n, "dev": dev}
    e.update(kw)
    return e


def test_get_empty_then_post_and_union(server, tmp_path):
    st, hdr, body = server.request("GET", "/api/progress")
    assert st == 200 and hdr["Content-Type"].startswith("application/json")
    assert body["events"] == [] and body["version"] == 0 and body["store"]
    assert "Access-Control-Allow-Origin" not in hdr  # same-origin only
    mac = [ev(1), ev(2, IDS[1], kind="learnt"), ev(3, grade=1, ok=False, attempts=2)]
    st, _, body = server.request("POST", "/api/progress", {"events": mac})
    assert st == 200 and body["added"] == 3 and body["version"] == 3 and len(body["events"]) == 3
    # a second device posts overlapping events: only the new ones are added, no duplicates
    pc = [mac[1], ev(1, dev="pc"), ev(9, IDS[2], dev="pc", kind="unretire")]
    st, _, body = server.request("POST", "/api/progress", {"events": pc + pc, "since": 3})
    assert st == 200 and body["added"] == 2 and body["version"] == 5
    assert [e["eid"] for e in body["events"]] == ["pc-0001", "pc-0009"]  # the delta since version 3
    st, _, body = server.request("GET", "/api/progress?since=0")
    eids = [e["eid"] for e in body["events"]]
    assert len(eids) == len(set(eids)) == 5
    st, _, body = server.request("GET", "/api/progress?since=4")
    assert [e["eid"] for e in body["events"]] == ["pc-0009"] and body["since"] == 4
    st, _, body = server.request("GET", "/api/progress?since=99")  # unknown version: everything
    assert body["since"] == 0 and len(body["events"]) == 5
    # persisted, atomically (no temp files left behind)
    store = tmp_path / "work" / "study_progress.json"
    saved = json.loads(store.read_text())
    assert saved["format"] == 1 and len(saved["events"]) == 5 and saved["store"] == body["store"]
    assert sorted(p.name for p in store.parent.iterdir()) == [".study_progress.json.lock", "study_progress.json"]


def test_store_reloads_after_restart(site, tmp_path):
    path = tmp_path / "p.json"
    a = Server(site, path)
    try:
        assert a.request("POST", "/api/progress", {"events": [ev(1), ev(2)]})[0] == 200
        store_id = a.request("GET", "/api/progress")[2]["store"]
    finally:
        a.close()
    b = Server(site, path)
    try:
        st, _, body = b.request("GET", "/api/progress")
        assert st == 200 and body["version"] == 2 and body["store"] == store_id
        assert b.request("POST", "/api/progress", {"events": [ev(2), ev(3)]})[2]["added"] == 1
    finally:
        b.close()
    assert len(json.loads(path.read_text())["events"]) == 3


@pytest.mark.parametrize("text", ["{not json", "[]", '{"store": 5, "events": []}', '{"store": "s", "events": {}}',
                                  '{"events": []}', "[" * 100_000 + "]" * 100_000])
def test_unreadable_store_is_never_overwritten(site, tmp_path, text):
    path = tmp_path / "p.json"
    path.write_text(text)
    with pytest.raises(SystemExit, match="cannot read progress store"):
        make_server(site, "127.0.0.1", 0, progress=path)
    assert path.read_text() == text


@pytest.mark.parametrize("body,headers,why", [
    (b"{not json", None, "not valid JSON"),
    (b"\xff\xfe", None, "not valid JSON"),
    (b"[" * 200_000 + b"]" * 200_000, None, "not valid JSON"),  # deep nesting: RecursionError, not a dropped connection
    ({"events": [ev(1)]}, {"Content-Type": "text/plain"}, "Content-Type"),
    ({"nope": []}, None, "expected"),
    ([ev(1)], None, "expected"),
    ({"events": {"a": ev(1)}}, None, "expected"),
    ({"events": [], "since": -1}, None, "bad since"),
])
def test_rejects_bad_requests(server, body, headers, why, tmp_path):
    st, _, out = server.request("POST", "/api/progress", body, headers)
    assert st == 400 and why in out["error"]
    assert server.request("GET", "/api/progress")[2]["version"] == 0  # nothing stored
    assert not (tmp_path / "work" / "study_progress.json").exists()


@pytest.mark.parametrize("bad,why", [
    (ev(1, kind="explode"), "bad kind"),
    (ev(1, grade=7), "bad grade"),
    (ev(1, kind="learnt", grade=3), "grade only"),
    (ev(1, ts="yesterday"), "bad ts"),
    (ev(1, ts=12), "bad ts"),
    (ev(1, ts=1_577_836_799_999), "bad ts"),  # before 2020
    (ev(1, ts=4_000_000_000_000), "ts in the future"),  # year 2096: would pin the card
    (ev(1, eid="has space"), "bad eid"),
    (ev(1, ok="yes"), "bad ok"),
    (ev(1, attempts=True), "bad attempts"),
    (ev(1, extra=1), "unknown fields"),
    (ev(1, pid="no-such-game:7"), "unknown position id"),
    (ev(1, kind="grade", state={"ease": 2.5}), "bad state"),
    (ev(1, kind="import", grade=None, state={"ease": "x"}), "bad state value"),
    (ev(1, kind="import", grade=None, state={"bogus": 1}), "bad state"),
    (ev(1, kind="import", grade=None, state=[1]), "bad state"),
    ("x", "not an object"),
])
def test_bad_events_are_refused_one_by_one(server, bad, why):
    """One bad event must not block the valid events sent with it (a 400 for the batch would poison them forever)."""
    good = [ev(2), ev(3, IDS[1], kind="learnt")]
    st, _, out = server.request("POST", "/api/progress", {"events": [good[0], bad, good[1]]})
    assert st == 200 and out["added"] == 2 and out["version"] == 2
    assert len(out["rejected"]) == 1 and out["rejected"][0]["i"] == 1 and why in out["rejected"][0]["error"]
    if isinstance(bad, dict) and isinstance(bad.get("eid"), str):
        assert out["rejected"][0]["eid"] == bad["eid"]
    body = server.request("GET", "/api/progress")[2]
    assert [e["eid"] for e in body["events"]] == [good[0]["eid"], good[1]["eid"]]


def test_all_events_refused_stores_nothing(server, tmp_path):
    st, _, out = server.request("POST", "/api/progress", {"events": [ev(1, pid="gone:1")]})
    assert st == 200 and out["added"] == 0 and out["version"] == 0 and out["rejected"][0]["eid"] == "mac-0001"
    assert not (tmp_path / "work" / "study_progress.json").exists()


def test_ts_a_little_ahead_is_accepted(server):
    now = int(time.time() * 1000)
    st, _, out = server.request("POST", "/api/progress", {"events": [ev(1, ts=now + 3_600_000), ev(2, ts=now + 2 * 86_400_000)]})
    assert st == 200 and out["added"] == 1 and out["rejected"][0]["error"] == "ts in the future"


def test_full_store_is_507_and_keeps_nothing(server, monkeypatch):
    monkeypatch.setattr(web, "MAX_EVENTS", 2)
    assert server.request("POST", "/api/progress", {"events": [ev(1), ev(2)]})[0] == 200
    st, _, out = server.request("POST", "/api/progress", {"events": [ev(3)]})
    assert st == 507 and "full" in out["error"]
    assert server.request("GET", "/api/progress")[2]["version"] == 2


def test_rejects_oversized_body_without_reading_it(server):
    c = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    c.putrequest("POST", "/api/progress")
    c.putheader("Content-Type", "application/json")
    c.putheader("Content-Length", str(MAX_BODY + 1))
    c.endheaders()
    r = c.getresponse()
    assert r.status == 400 and b"larger than" in r.read()
    c.close()
    st, _, out = server.request("POST", "/api/progress", b"", {"Content-Length": "abc"})
    assert st == 400


def test_legacy_import_event_accepted(server):
    imp = ev(1, kind="import", grade=None, state={"ease": 2.5, "ivl": 3, "reps": 2, "lapses": 0, "due": T0 + 1})
    assert server.request("POST", "/api/progress", {"events": [imp]})[0] == 200


def test_cross_site_post_refused(server):
    st, _, out = server.request("POST", "/api/progress", {"events": [ev(1)]}, {"Sec-Fetch-Site": "cross-site"})
    assert st == 403


def test_static_files_and_other_methods_unchanged(server):
    st, hdr, body = server.request("GET", "/index.html")
    assert st == 200 and body.startswith(b"<!DOCTYPE html>") and hdr["Cache-Control"] == "no-cache"
    st, hdr, _ = server.request("GET", "/app.js")
    assert st == 200 and "javascript" in hdr["Content-Type"]
    assert server.request("GET", "/data/index.json")[0] == 200
    assert server.request("GET", "/nope.txt")[0] == 404
    assert server.request("GET", "/api/other")[0] == 404
    assert server.request("POST", "/index.html", {"events": []})[0] == 501  # as plain SimpleHTTPRequestHandler
    assert server.request("PUT", "/api/progress", {"events": []})[0] == 501


def test_no_progress_store_means_no_api(site):
    s = Server(site, None)
    try:
        assert s.request("GET", "/api/progress")[0] == 404  # the app falls back to "sync: local only"
        assert s.request("GET", "/index.html")[0] == 200
    finally:
        s.close()


def test_concurrent_posts_keep_every_event(server):
    def post(dev):
        for n in range(10):
            assert server.request("POST", "/api/progress", {"events": [ev(n, dev=dev)]})[0] == 200
    ts = [threading.Thread(target=post, args=(f"d{k}",)) for k in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    body = server.request("GET", "/api/progress")[2]
    assert body["version"] == 60 and len({e["eid"] for e in body["events"]}) == 60


def test_two_processes_on_one_file_keep_each_others_events(tmp_path):
    """Two servers (here: two stores in one process, each with its own flock fd) sharing one progress file."""
    path = tmp_path / "work" / "p.json"
    a, b = ProgressStore(path), ProgressStore(path)
    assert a.add([ev(1, dev="a")])["added"] == 1
    assert b.add([ev(1, dev="b")])["added"] == 1  # b folds in a's event before writing
    assert a.add([ev(2, dev="a")])["added"] == 1
    on_disk = [e["eid"] for e in json.loads(path.read_text())["events"]]
    assert on_disk == ["a-0001", "b-0001", "a-0002"]
    # reads pick up the other process's writes, in the same order (so a `since` index means the same everywhere)
    sa, sb = a.snapshot(), b.snapshot()
    assert [e["eid"] for e in sa["events"]] == [e["eid"] for e in sb["events"]] == on_disk
    assert sa["store"] == sb["store"] and sa["version"] == sb["version"] == 3
    assert [e["eid"] for e in b.snapshot(2)["events"]] == ["a-0002"]
    # duplicates across processes are still one event
    assert b.add([ev(2, dev="a"), ev(1, dev="b")])["added"] == 0
    # and a restart sees everything
    assert [e["eid"] for e in ProgressStore(path).events] == on_disk


def test_two_processes_writing_concurrently_lose_nothing(tmp_path):
    path = tmp_path / "p.json"
    stores = [ProgressStore(path), ProgressStore(path)]

    def post(k):
        for n in range(40):
            stores[k % 2].add([ev(n, dev=f"d{k}")])

    ts = [threading.Thread(target=post, args=(k,)) for k in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    eids = [e["eid"] for e in json.loads(path.read_text())["events"]]
    assert len(eids) == len(set(eids)) == 160
    assert [e["eid"] for e in stores[0].snapshot()["events"]] == [e["eid"] for e in stores[1].snapshot()["events"]] == eids


def test_replaced_file_is_merged_under_a_new_store_id(tmp_path):
    """A file that does not extend our log (replaced, or written by an old server) is unioned, not overwritten, and the
    store id changes so clients fetch everything again."""
    path = tmp_path / "p.json"
    a = ProgressStore(path)
    a.add([ev(1), ev(2)])
    old = a.snapshot()["store"]
    path.write_text(json.dumps({"format": 1, "store": "other", "events": [ev(9, dev="pc")]}))
    snap = a.snapshot()
    assert snap["store"] not in (old, "other")
    assert sorted(e["eid"] for e in snap["events"]) == ["mac-0001", "mac-0002", "pc-0009"]
    assert sorted(e["eid"] for e in json.loads(path.read_text())["events"]) == ["mac-0001", "mac-0002", "pc-0009"]


def _busy_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    return s, s.getsockname()[1]


def test_strict_port_fails_when_taken(site, tmp_path):
    sock, port = _busy_port()
    try:
        with pytest.raises(SystemExit, match="in use"):
            make_server(site, "127.0.0.1", port, progress=tmp_path / "p.json", strict_port=True)
        httpd = make_server(site, "127.0.0.1", port, progress=tmp_path / "p.json")  # default: next free port
        try:
            assert httpd.server_address[1] != port
        finally:
            httpd.server_close()
        with pytest.raises(SystemExit, match="in use"):  # and through the CLI flags
            main(["web", "serve", "--no-build", "--out", str(site), "--port", str(port), "--strict-port",
                  "--progress", str(tmp_path / "p.json")])
    finally:
        sock.close()
