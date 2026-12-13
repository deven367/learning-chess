// Sync client: two browsers ("devices") against an in-memory copy of the /api/progress protocol.
import { test } from "node:test";
import assert from "node:assert/strict";
import { Progress, KEYS } from "../static/progress.js";
import * as S from "../static/study.js";

const T0 = Date.UTC(2026, 11, 1, 12);

class MemStorage {
  constructor(init = {}) { this.m = new Map(Object.entries(init)); this.full = false; }
  getItem(k) { return this.m.has(k) ? this.m.get(k) : null; }
  setItem(k, v) {
    if (this.full) throw Object.assign(new Error("The quota has been exceeded."), { name: "QuotaExceededError" });
    this.m.set(k, String(v));
  }
  removeItem(k) { this.m.delete(k); }
  keys() { return [...this.m.keys()]; }
}
const stored = (storage) => JSON.parse(storage.getItem(KEYS.log));

// the server's contract (chess_learning/web.py): union by eid, version = number of stored events, ?since=N delta,
// every event checked on its own (refused ones come back in `rejected`, the rest are stored)
function fakeServer({ absent = false, known = null } = {}) {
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
    if (!Array.isArray(body.events)) return json(400, { error: "expected {\"events\": [...]}" });
    let added = 0;
    const rejected = [];
    body.events.forEach((ev, i) => {
      const why = S.eventError(ev) || (known && !known.has(ev.id) ? `unknown position id '${ev.id}'` : null);
      if (why) { rejected.push({ i, eid: ev.eid, error: why }); return; }
      if (!srv.eids.has(ev.eid)) { srv.eids.add(ev.eid); srv.events.push(ev); added++; }
    });
    return json(200, { ...view(body.since || 0), added, rejected });
  };
  return srv;
}

const timers = { setTimeout: () => 0, clearTimeout: () => {} }; // pushes are driven explicitly in tests
function device(srv, storage = new MemStorage(), now = () => T0) {
  return new Progress({ storage, fetch: srv.fetch, now, timers }).load();
}
const grade = (d, id, g = 3) => d.record({ id, kind: "grade", grade: g, attempts: 1, hints: 0, ok: g > 1 });
const eids = (list) => list.map((e) => e.eid).sort();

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

// ---------------------------------------------------------------- local storage robustness (review bugs 1, 2, 4, 6)

test("two tabs, one stale: the stale tab's write keeps the other tab's synced events, and a reload holds them all", async () => {
  const srv = fakeServer();
  const storage = new MemStorage(); // one browser profile = one localStorage, shared by both tabs
  const tab1 = device(srv, storage);
  const tab2 = device(srv, storage); // opened at the same time; its in-memory log never sees tab 1's events
  for (let k = 0; k < 5; k++) grade(tab1, `g${k}:1`);
  await tab1.sync();
  assert.equal(srv.events.length, 5);
  assert.equal(stored(storage).version, 5);
  grade(tab2, "g9:1"); // ...and it closes before its debounced push
  assert.equal(stored(storage).events.length, 6, "the stale tab must not drop tab 1's events from storage");
  assert.equal(tab2.events.length, 6); // it folded them in (and replayed)
  const reloaded = device(srv, storage);
  assert.equal(reloaded.events.length, 6);
  assert.equal(reloaded.status.pending, 1);
  await reloaded.sync();
  assert.equal(reloaded.status.mode, "synced");
  assert.equal(srv.events.length, 6);
  assert.deepEqual(eids(reloaded.events), eids(srv.events), "the device holds every server event");
  // the cursor stored with the log is never ahead of the events stored with it
  assert.ok(stored(storage).version <= stored(storage).events.length);
});

test("an unsynced event in one tab survives another tab writing while offline", async () => {
  const srv = fakeServer();
  const storage = new MemStorage();
  const tab1 = device(srv, storage), tab2 = device(srv, storage);
  srv.down = true;
  grade(tab1, "a:1");
  grade(tab2, "b:1");
  await tab2.sync(); // offline
  assert.equal(tab2.status.mode, "offline");
  assert.deepEqual(stored(storage).events.map((e) => e.id).sort(), ["a:1", "b:1"]);
  srv.down = false;
  const reloaded = device(srv, storage);
  await reloaded.sync();
  assert.deepEqual(srv.events.map((e) => e.id).sort(), ["a:1", "b:1"]);
});

test("the storage event merges another tab's writes into this tab", async () => {
  const srv = fakeServer();
  const storage = new MemStorage();
  const tab1 = device(srv, storage), tab2 = device(srv, storage);
  const seen = [];
  tab1.onChange((why) => seen.push(why));
  tab2.record({ id: "x:1", kind: "learnt" });
  assert.ok(!tab1.card("x:1"));
  tab1.refresh(); // app.js calls this from window's "storage" event
  assert.ok(tab1.card("x:1").mastered);
  assert.ok(seen.includes("remote"));
  assert.equal(tab1.status.pending, 1);
});

test("a failed localStorage write is reported (not cleared by a sync), and a reload still gets every event", async () => {
  const srv = fakeServer();
  const storage = new MemStorage();
  const a = device(srv, storage);
  for (let k = 0; k < 5; k++) grade(a, `g${k}:1`);
  await a.sync();
  storage.full = true; // quota exceeded from here on
  grade(a, "g5:1");
  assert.match(a.status.storage, /QuotaExceeded/);
  await a.sync();
  assert.equal(a.status.mode, "synced");
  assert.match(a.status.storage, /QuotaExceeded/, "a successful sync must not hide the storage error");
  assert.equal(srv.events.length, 6);
  // the stored copy is the older, consistent one: 5 events + cursor 5
  assert.equal(stored(storage).events.length, 5);
  assert.equal(stored(storage).version, 5);
  storage.full = false;
  const b = device(srv, storage);
  await b.sync();
  assert.deepEqual(eids(b.events), eids(srv.events));
  // a later successful write clears the error
  grade(a, "g6:1");
  assert.equal(a.status.storage, null);
  assert.equal(stored(storage).events.length, 7);
});

test("old format with a cursor ahead of its events (the bug's end state) is healed by one full pull", async () => {
  const srv = fakeServer();
  const a = device(srv);
  for (let k = 0; k < 6; k++) grade(a, `g${k}:1`);
  await a.sync();
  const kept = a.events.slice(0, 1);
  const storage = new MemStorage({
    [KEYS.oldEvents]: JSON.stringify(kept), [KEYS.oldPending]: "[]", [KEYS.oldRejected]: JSON.stringify(a.events.slice(1, 3).map((e) => e.eid)),
    [KEYS.oldSync]: JSON.stringify({ store: "s1", version: 6 }), [KEYS.dev]: JSON.stringify("olddev"), [KEYS.migrated]: "true",
  });
  const d = device(srv, storage);
  assert.equal(d.dev, "olddev");
  assert.equal(d.events.length, 1);
  for (const k of [KEYS.oldEvents, KEYS.oldPending, KEYS.oldRejected, KEYS.oldSync]) assert.equal(storage.getItem(k), null, `${k} migrated`);
  await d.sync();
  assert.equal(d.status.mode, "synced");
  assert.deepEqual(eids(d.events), eids(srv.events));
});

test("old format: events wrongly marked rejected (a whole batch refused for one bad event) are pushed again", async () => {
  const srv = fakeServer();
  const a = device(srv);
  grade(a, "ok:1"); grade(a, "ok:2");
  const storage = new MemStorage({
    [KEYS.oldEvents]: JSON.stringify(a.events), [KEYS.oldPending]: "[]", [KEYS.oldRejected]: JSON.stringify(a.events.map((e) => e.eid)),
    [KEYS.oldSync]: JSON.stringify({ store: "s1", version: 0 }), [KEYS.migrated]: "true",
  });
  const d = device(srv, storage);
  await d.sync();
  assert.equal(srv.events.length, 2);
  assert.equal(d.status.rejected, 0);
});

test("one event the server refuses does not poison the others; the indicator counts it", async () => {
  const srv = fakeServer({ known: new Set(["ok:1", "ok:2"]) });
  const a = device(srv); // its own `known` accepts everything, so only the server can tell
  grade(a, "ok:1");
  a.record({ id: "gone:1", kind: "learnt" }); // a position no longer in the served bundle
  grade(a, "ok:2");
  await a.sync();
  assert.equal(srv.posts, 1);
  assert.deepEqual(srv.events.map((e) => e.id).sort(), ["ok:1", "ok:2"]);
  assert.equal(a.status.mode, "synced");
  assert.equal(a.status.pending, 0);
  assert.equal(a.status.rejected, 1);
  assert.deepEqual(Object.keys(a.status.reasons), ["unknown position id 'gone:1'"]);
  assert.ok(a.card("gone:1").mastered, "a refused event still applies on this device");
  await a.sync(); // never retried on a delta sync
  assert.equal(srv.posts, 1);
  const b = device(srv);
  await b.sync();
  assert.deepEqual(b.events.map((e) => e.id).sort(), ["ok:1", "ok:2"]);
  // the refusal survives a reload
  assert.equal(device(srv, new MemStorage({ [KEYS.log]: JSON.stringify(stored(a.storage)), [KEYS.migrated]: "true" })).status.rejected, 1);
});

test("a 400 for the whole request keeps the events pending (retried later), it does not mark them rejected", async () => {
  const srv = fakeServer();
  const a = device(srv);
  await a.sync();
  const real = srv.fetch;
  srv.fetch = async (url, opts = {}) => (opts.method === "POST" ? { status: 400, ok: false, json: async () => ({ error: "body is not valid JSON" }) } : real(url, opts));
  a.fetchFn = srv.fetch;
  grade(a, "x:1");
  await a.sync();
  assert.equal(a.status.mode, "error");
  assert.equal(a.status.pending, 1);
  assert.equal(a.status.rejected, 0);
  srv.fetch = real; a.fetchFn = real;
  await a.sync();
  assert.equal(srv.events.length, 1);
  assert.equal(a.status.mode, "synced");
});

test("own timestamps are clamped to now; far-future events are not pushed", async () => {
  const srv = fakeServer();
  const a = device(srv);
  const ev = a.record({ id: "x:1", kind: "grade", grade: 3, attempts: 1, hints: 0, ok: true, ts: T0 + 365 * S.DAY });
  assert.equal(ev.ts, T0);
  const pre = a.record(S.makeEvent({ id: "y:1", kind: "learnt", ts: T0 + 10 * S.DAY, dev: a.dev, eid: "fixedeid1" }));
  assert.equal(pre.ts, T0);
  assert.equal(a.card("x:1").due, T0 + S.DAY);
});

for (const [name, init] of [
  ["old cl.events = {}", { [KEYS.oldEvents]: "{}" }],
  ["old cl.pending = 7", { [KEYS.oldPending]: "7" }],
  ["old cl.sync = null", { [KEYS.oldSync]: "null" }],
  ["old cl.events unparseable", { [KEYS.oldEvents]: "[{" }],
  ["cl.log = 7", { [KEYS.log]: "7" }],
  ["cl.log = []", { [KEYS.log]: "[]" }],
  ["cl.log unparseable", { [KEYS.log]: "{\"v\":2,\"events\":[" }],
  ["cl.log.events = {}", { [KEYS.log]: JSON.stringify({ v: 2, store: "s1", version: 3, events: {}, pending: [] }) }],
  ["cl.log.pending = 7", { [KEYS.log]: JSON.stringify({ v: 2, store: "s1", version: 3, events: [], pending: 7 }) }],
  ["cl.log cursor = null", { [KEYS.log]: JSON.stringify({ v: 2, store: 5, version: null, events: [], pending: [] }) }],
  ["cl.log.rejected = 'x'", { [KEYS.log]: JSON.stringify({ v: 2, store: "s1", version: 3, events: [], pending: [], rejected: "x" }) }],
  ["cl.log with a malformed event", { [KEYS.log]: JSON.stringify({ v: 2, store: "s1", version: 3, events: [{ eid: "e1", ts: "soon" }], pending: [] }) }],
  ["cl.dev = 5", { [KEYS.dev]: "5" }],
]) {
  test(`wrong-shaped localStorage (${name}): quarantined, reset, then a full pull`, async () => {
    const srv = fakeServer();
    const seed = device(srv);
    for (let k = 0; k < 3; k++) grade(seed, `g${k}:1`);
    await seed.sync();
    const storage = new MemStorage({ [KEYS.migrated]: "true", ...init });
    let d;
    assert.doesNotThrow(() => { d = device(srv, storage); });
    const key = Object.keys(init)[0];
    assert.ok(d.corrupt.includes(key), `${key} reported corrupt`);
    assert.ok(storage.keys().some((k) => k.startsWith(`cl.corrupt.${key.replace(/^cl\./, "")}.`)), "a copy is kept aside");
    assert.equal(storage.getItem(key) === init[key], false, "the bad value is gone");
    assert.equal(typeof d.dev, "string");
    await d.sync();
    assert.equal(d.status.mode, "synced", d.status.error || "");
    assert.deepEqual(eids(d.events), eids(srv.events));
    grade(d, "new:1");
    await d.sync();
    assert.equal(srv.events.length, 4);
    assert.ok(Array.isArray(stored(storage).events));
  });
}
