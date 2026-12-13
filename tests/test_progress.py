"""Study-progress sync API (`web serve`): union of device event logs, atomic store, validation, static files untouched."""

import http.client
import json
import socket
import threading
from pathlib import Path

import pytest

from chess_learning.cli import main
from chess_learning.web import MAX_BODY, make_server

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
    assert [p.name for p in store.parent.iterdir()] == ["study_progress.json"]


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


def test_unreadable_store_is_never_overwritten(site, tmp_path):
    path = tmp_path / "p.json"
    path.write_text("{not json")
    with pytest.raises(SystemExit, match="cannot read progress store"):
        make_server(site, "127.0.0.1", 0, progress=path)
    assert path.read_text() == "{not json"


@pytest.mark.parametrize("body,headers,why", [
    (b"{not json", None, "not valid JSON"),
    (b"\xff\xfe", None, "not valid JSON"),
    ({"events": [ev(1)]}, {"Content-Type": "text/plain"}, "Content-Type"),
    ({"nope": []}, None, "expected"),
    ([ev(1)], None, "expected"),
    ({"events": [ev(1, kind="explode")]}, None, "bad kind"),
    ({"events": [ev(1, grade=7)]}, None, "bad grade"),
    ({"events": [ev(1, kind="learnt", grade=3)]}, None, "grade only"),
    ({"events": [ev(1, ts="yesterday")]}, None, "bad ts"),
    ({"events": [ev(1, ts=12)]}, None, "bad ts"),
    ({"events": [ev(1, eid="has space")]}, None, "bad eid"),
    ({"events": [ev(1, ok="yes")]}, None, "bad ok"),
    ({"events": [ev(1, attempts=True)]}, None, "bad attempts"),
    ({"events": [ev(1, extra=1)]}, None, "unknown fields"),
    ({"events": [ev(1, pid="no-such-game:7")]}, None, "unknown position id"),
    ({"events": [ev(1, kind="grade", state={"ease": 2.5})]}, None, "bad state"),
    ({"events": [ev(1, kind="import", grade=None, state={"ease": "x"})]}, None, "bad state value"),
    ({"events": [ev(1), "x"]}, None, "event 1"),
    ({"events": [], "since": -1}, None, "bad since"),
])
def test_rejects_bad_requests(server, body, headers, why, tmp_path):
    st, _, out = server.request("POST", "/api/progress", body, headers)
    assert st == 400 and why in out["error"]
    assert server.request("GET", "/api/progress")[2]["version"] == 0  # nothing stored
    assert not (tmp_path / "work" / "study_progress.json").exists()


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
