// Sync client: two browsers ("devices") against an in-memory copy of the /api/progress protocol.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Progress, KEYS } from "../static/progress.js";
import * as S from "../static/study.js";

const T0 = Date.UTC(2026, 11, 1, 12);

class MemStorage {
  constructor(init = {}) { this.m = new Map(Object.entries(init)); }
  getItem(k) { return this.m.has(k) ? this.m.get(k) : null; }
  setItem(k, v) { this.m.set(k, String(v)); }
}

// the server's contract (chess_learning/web.py): union by eid, version = number of stored events, ?since=N delta
function fakeServer({ absent = false } = {}) {
  const srv = { store: "s1", events: [], eids: new Set(), down: false, posts: 0, gets: 0 };
  srv.fetch = async (url, opts = {}) => {
    if (srv.down) throw new TypeError("fetch failed");
    const json = (status, body) => ({ status, ok: status < 300, json: async () => body });
    if (absent) return { status: 404, ok: false, json: async () => { throw new Error("html"); } };
    const since0 = Number(new URL(url, "http://x/").searchParams.get("since") || 0);
    const view = (since) => { const n = srv.events.length; since = since >= 0 && since <= n ? since : 0; return { store: srv.store, version: n, since, events: srv.events.slice(since) }; };
    if ((opts.method || "GET") === "GET") { srv.gets++; return json(200, view(since0)); }
    srv.posts++;
    const body = JSON.parse(opts.body);
    for (const ev of body.events) if (!S.validEvent(ev)) return json(400, { error: "bad event" });
    let added = 0;
    for (const ev of body.events) if (!srv.eids.has(ev.eid)) { srv.eids.add(ev.eid); srv.events.push(ev); added++; }
    return json(200, { ...view(body.since || 0), added });
  };
  return srv;
}

const timers = { setTimeout: () => 0, clearTimeout: () => {} }; // pushes are driven explicitly in tests
function device(srv, storage = new MemStorage(), now = () => T0) {
  return new Progress({ storage, fetch: srv.fetch, now, timers }).load();
}

test("a position learnt on one device is mastered on the other after sync", async () => {
  const srv = fakeServer();
  const mac = device(srv), pc = device(srv);
  assert.notEqual(mac.dev, pc.dev);
  await mac.sync(); await pc.sync();
  assert.equal(mac.status.mode, "synced");
  mac.record({ id: "g0:1", kind: "grade", grade: 4, attempts: 1, hints: 0, ok: true });
  assert.ok(mac.card("g0:1").mastered);
  assert.equal(mac.status.pending, 1);
  await mac.sync();
  assert.equal(mac.status.pending, 0);
  assert.equal(srv.events.length, 1);
  assert.ok(!pc.card("g0:1"));
  const seen = [];
  pc.onChange((why) => seen.push(why));
  await pc.sync(); // e.g. on window focus
  assert.ok(pc.card("g0:1").mastered);
  assert.ok(seen.includes("remote"));
  // the session on the other device drops it
  const P = [{ id: "g0:1", uuid: "g0", priority: 2, fen: "8/8/8/8/8/8/8/K7 w - - 0 1" }, { id: "g1:1", uuid: "g1", priority: 1, fen: "8/8/8/8/8/8/8/1K6 w - - 0 1" }];
  assert.deepEqual(S.buildSession({ positions: P, cards: pc.cards, now: T0 }).queue, ["g1:1"]);
  assert.equal(S.counts(P, pc.cards, T0).mastered, 1);
});

test("offline: events queue locally, then push once; repeated syncs are idempotent", async () => {
  const srv = fakeServer();
  const a = device(srv);
  await a.sync();
  srv.down = true;
  a.record({ id: "x", kind: "grade", grade: 3, attempts: 1, hints: 0, ok: true });
  a.record({ id: "y", kind: "learnt" });
  await a.sync();
  assert.equal(a.status.mode, "offline");
  assert.equal(a.status.pending, 2);
  srv.down = false;
  await a.sync(); await a.sync(); await a.sync();
  assert.equal(a.status.mode, "synced");
  assert.equal(srv.events.length, 2);
  // a third device starting from scratch gets everything; the union has no duplicates
  const b = device(srv);
  await b.sync();
  assert.equal(b.events.length, 2);
  assert.deepEqual(b.events.map((e) => e.eid).sort(), a.events.map((e) => e.eid).sort());
});

test("persisted log survives a reload and a server store reset re-pushes everything", async () => {
  const srv = fakeServer();
  const storage = new MemStorage();
  const a = device(srv, storage);
  a.record({ id: "x", kind: "grade", grade: 1, attempts: 2, hints: 0, ok: false });
  await a.sync();
  const again = device(srv, storage); // reload the page
  assert.equal(again.events.length, 1);
  assert.equal(again.dev, a.dev);
  // the server file was replaced: new store id, empty log -> the client pushes its events again
  srv.store = "s2"; srv.events = []; srv.eids = new Set();
  await again.sync();
  assert.equal(srv.events.length, 1);
});

test("plain static server (no API): local-only mode, progress still works", async () => {
  const srv = fakeServer({ absent: true });
  const a = device(srv);
  await a.sync();
  assert.equal(a.status.mode, "local");
  a.record({ id: "x", kind: "learnt" });
  assert.ok(a.card("x").mastered);
  assert.equal(srv.posts, 0);
});

test("legacy cl.srs is migrated once into events that sync", async () => {
  const legacy = { "g0:0": { ease: 2.5, ivl: 1, reps: 1, lapses: 0, due: T0 + S.DAY, last: T0 } };
  const storage = new MemStorage({ [KEYS.legacy]: JSON.stringify(legacy) });
  const srv = fakeServer();
  const a = device(srv, storage);
  assert.equal(a.events.length, 1);
  assert.equal(a.card("g0:0").due, T0 + S.DAY);
  await a.sync();
  assert.equal(srv.events.length, 1);
  // a reload does not migrate again, even if the old key is still there
  const b = device(srv, storage);
  assert.equal(b.events.length, 1);
  assert.equal(JSON.parse(storage.getItem(KEYS.migrated)), true);
});

test("events the server would refuse stay local and do not block later pushes", async () => {
  const srv = fakeServer();
  const a = new Progress({ storage: new MemStorage(), fetch: srv.fetch, timers, known: (id) => id !== "gone:1" }).load();
  a.record({ id: "gone:1", kind: "learnt" }); // position no longer in the bundle
  a.record({ id: "ok:1", kind: "learnt" });
  await a.sync();
  assert.equal(a.status.mode, "synced");
  assert.deepEqual(srv.events.map((e) => e.id), ["ok:1"]);
  assert.equal(a.status.pending, 0);
});

test("daily count and canonical ids flow through the client", () => {
  const srv = fakeServer();
  const a = new Progress({ storage: new MemStorage(), fetch: srv.fetch, timers, canon: (id) => (id === "dup" ? "orig" : id), now: () => T0 }).load();
  a.record({ id: "dup", kind: "grade", grade: 3, attempts: 1, hints: 0, ok: true });
  assert.ok(a.card("orig")); assert.equal(a.card("dup"), a.card("orig"));
  assert.equal(a.reviewedOn(T0), 1);
});
