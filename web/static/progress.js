/* Study progress: an append-only event log kept in localStorage and synced through the server (`/api/progress`).
   Card state, mastery and daily counts are derived by replaying the log (study.js). Merging two devices' logs is a
   set union by event id, so syncing is conflict-free and order-independent.
   Storage, fetch and timers are injected so web/tests can drive two "devices" against a fake server under Node.

   Local state lives under ONE key, cl.log = {v, store, version, events, pending, rejected}, written in one setItem:
   the sync cursor (store, version: "this log holds the server's first `version` events") can then never describe
   events that are not stored next to it. Every write first folds in what is already stored (another tab may have
   written since), so a stale tab never drops events, and a failed write leaves the previous, consistent value. */

import { makeEvent, mergeEvents, migrateLegacy, randomId, replay, eventError, localDay } from "./study.js";

export const KEYS = {
  log: "cl.log", dev: "cl.dev", migrated: "cl.migrated", legacy: "cl.srs",
  // the first synced format kept these apart, so its cursor could outlive the events it described; migrated into cl.log
  oldEvents: "cl.events", oldPending: "cl.pending", oldRejected: "cl.rejected", oldSync: "cl.sync",
};
const LOG_V = 2;
const CHUNK = 2000; // events per POST: well under the server's 1 MB body limit
const MAX_BACKOFF = 60e3;
const TOKEN_RE = /^[A-Za-z0-9:._-]{1,128}$/;

const isObj = (v) => v != null && typeof v === "object" && !Array.isArray(v);
const noCursor = () => ({ store: null, version: 0 });
const storedShape = (ev) => eventError(ev, { now: Infinity }) === null; // shape only: stored events are not re-judged by age
const parse = (raw) => { try { return { ok: true, v: JSON.parse(raw) }; } catch { return { ok: false }; } };
const httpError = (r) => Object.assign(new Error((isObj(r.data) && typeof r.data.error === "string" && r.data.error) || `HTTP ${r.status}`), { status: r.status });
const isView = (d) => isObj(d) && typeof d.store === "string" && Number.isInteger(d.version) && d.version >= 0 && Array.isArray(d.events);

/** Of two cursors that both hold for a log, keep the more useful one (same store: the larger version). */
function pickCursor(mine, theirs) {
  if (!theirs || theirs.store == null) return mine;
  if (mine.store == null) return theirs;
  if (mine.store === theirs.store) return theirs.version > mine.version ? theirs : mine;
  return mine;
}

export class Progress {
  constructor({ storage, fetch, now = () => Date.now(), canon = (id) => id, known = () => true, api = "api/progress",
                debounceMs = 400, timers = globalThis, rng = globalThis.crypto } = {}) {
    Object.assign(this, { storage, fetchFn: fetch, now, canon, known, api, debounceMs, timers, rng });
    this.listeners = new Set();
    // storage: why the last localStorage write failed (null once a later write succeeds); rejected: events the server
    // refused (kept and applied here, never pushed again); reasons: refusal reason -> count
    this.status = { mode: "init", lastSync: null, error: null, pending: 0, rejected: 0, reasons: {}, storage: null };
    this.events = []; this.pending = new Set(); this.rejected = new Map(); this.syncState = noCursor();
    this.corrupt = []; // keys found unusable at load (copied to cl.corrupt.<key>.<ts>, then reset)
    this._timer = null; this._inflight = null; this._again = false; this._backoff = 0;
    this._full = false; // next sync pulls everything (since=0): set when local state was found or left inconsistent
    this._lastRaw = null; // the cl.log string this tab last read or wrote; unchanged means no other tab wrote since
    this._acked = new Set(); // eids seen on the server during this page load (never pending again)
  }

  // ---------------------------------------------------------------- local state

  _raw(k) { try { return this.storage.getItem(k); } catch { return null; } }
  _remove(k) { try { this.storage.removeItem(k); } catch { /* best effort */ } }

  /** Keep an unusable stored value aside (best effort; it may not fit) and remove it, so the app starts clean. */
  _quarantine(key, raw) {
    this.corrupt.push(key);
    try { this.storage.setItem(`cl.corrupt.${key.replace(/^cl\./, "")}.${Math.round(this.now())}`, String(raw)); }
    catch (err) { console.warn(`progress: could not keep a copy of corrupt ${key}:`, err); }
    this._remove(key);
    this._full = true;
  }

  /** Parse a stored cl.log. Unusable parts are dropped (the raw value is quarantined), and then the cursor is not
      trusted. Returns null when there is nothing usable. */
  _readLog(raw) {
    if (raw == null) return null;
    const p = parse(raw);
    if (!p.ok || !isObj(p.v) || !Array.isArray(p.v.events)) { this._quarantine(KEYS.log, raw); return null; }
    const d = p.v;
    const events = d.events.filter(storedShape);
    let bad = events.length !== d.events.length;
    const pending = Array.isArray(d.pending) ? d.pending.filter((e) => typeof e === "string") : [];
    bad ||= d.pending !== undefined && (!Array.isArray(d.pending) || pending.length !== d.pending.length);
    const rejected = isObj(d.rejected) ? Object.entries(d.rejected).filter(([eid, why]) => TOKEN_RE.test(eid) && typeof why === "string") : [];
    bad ||= d.rejected !== undefined && (!isObj(d.rejected) || rejected.length !== Object.keys(d.rejected).length);
    const cursorOk = typeof d.store === "string" && d.store && Number.isInteger(d.version) && d.version >= 0;
    bad ||= !cursorOk && !(d.store === null && d.version === 0);
    if (bad) this._quarantine(KEYS.log, raw);
    return { events, pending, rejected, cursor: cursorOk && !bad ? { store: d.store, version: d.version } : noCursor() };
  }

  /** Fold the stored log (this tab's last write, or another tab's) into memory. True if it added events. */
  _mergeStored() {
    const raw = this._raw(KEYS.log);
    if (raw === this._lastRaw) return false;
    const before = this.corrupt.length;
    const d = this._readLog(raw);
    this._lastRaw = this.corrupt.length > before ? null : raw; // quarantined: the key is gone now
    if (!d) return false;
    const n = this.events.length;
    this.events = mergeEvents(this.events, d.events);
    for (const eid of d.pending) if (!this._acked.has(eid)) this.pending.add(eid);
    for (const [eid, why] of d.rejected) if (!this._acked.has(eid) && !this.rejected.has(eid)) this.rejected.set(eid, why);
    this.syncState = pickCursor(this.syncState, d.cursor);
    return this.events.length !== n;
  }

  /** Read-union-write of cl.log. A failed write (quota) is reported in status.storage until a later write succeeds,
      and the next sync re-checks everything against the server. Returns true if stored events were merged in. */
  _save() {
    const added = this._mergeStored();
    const raw = JSON.stringify({ v: LOG_V, store: this.syncState.store, version: this.syncState.version, events: this.events,
                                 pending: [...this.pending], rejected: Object.fromEntries(this.rejected) });
    try {
      this.storage.setItem(KEYS.log, raw);
      this._lastRaw = raw;
      this.status.storage = null;
    } catch (err) {
      if (!this.status.storage) this._full = true;
      this.status.storage = `${err && err.name ? `${err.name}: ` : ""}${(err && err.message) || err}`;
    }
    return added;
  }

  /** Read the log, create this browser's device id, and migrate older formats once. Never throws on bad storage. */
  load() {
    this.corrupt = [];
    const devRaw = this._raw(KEYS.dev);
    let dev = null;
    if (devRaw != null) {
      const p = parse(devRaw);
      if (p.ok && typeof p.v === "string" && TOKEN_RE.test(p.v)) dev = p.v;
      else this._quarantine(KEYS.dev, devRaw);
    }
    if (!dev) {
      dev = randomId(6, this.rng);
      try { this.storage.setItem(KEYS.dev, JSON.stringify(dev)); } catch { /* a new id per load: harmless */ }
    }
    this.dev = dev;
    this.events = []; this.pending = new Set(); this.rejected = new Map(); this.syncState = noCursor();
    const raw = this._raw(KEYS.log);
    const d = this._readLog(raw);
    this._lastRaw = this.corrupt.includes(KEYS.log) ? null : raw;
    if (d) { this.events = mergeEvents(d.events); this.pending = new Set(d.pending); this.rejected = new Map(d.rejected); this.syncState = d.cursor; }
    let dirty = this.corrupt.includes(KEYS.log);
    const oldKeys = this._migrateOld();
    dirty ||= oldKeys.length > 0;
    const migrated = parse(this._raw(KEYS.migrated));
    if (!(migrated.ok && migrated.v === true)) {
      const srs = parse(this._raw(KEYS.legacy));
      const legacy = migrateLegacy(srs.ok && isObj(srs.v) ? srs.v : {}, this.dev).filter(storedShape);
      const have = new Set(this.events.map((e) => e.eid));
      for (const ev of legacy) if (!have.has(ev.eid)) this.pending.add(ev.eid);
      this.events = mergeEvents(this.events, legacy);
      dirty = true;
    }
    if (dirty) {
      this._save();
      if (!this.status.storage) {
        for (const k of oldKeys) this._remove(k);
        try { this.storage.setItem(KEYS.migrated, "true"); } catch { /* retried next load; the import is idempotent */ }
      }
    }
    this._replay();
    return this;
  }

  /** The first synced format (cl.events / cl.pending / cl.rejected / cl.sync): carry the events and pending ids over.
      Its rejected ids and cursor are dropped on purpose: that client could refuse a whole batch for one bad event, and
      its cursor could outlive its events, so one full pull re-pushes and re-checks whatever the server lacks. */
  _migrateOld() {
    const present = [];
    const take = (key, ok) => {
      const raw = this._raw(key);
      if (raw == null) return null;
      present.push(key);
      const p = parse(raw);
      if (p.ok && ok(p.v)) return p.v;
      this._quarantine(key, raw);
      return null;
    };
    const events = take(KEYS.oldEvents, Array.isArray);
    if (events) {
      const good = events.filter(storedShape);
      if (good.length !== events.length) this._quarantine(KEYS.oldEvents, JSON.stringify(events.filter((e) => !storedShape(e))));
      this.events = mergeEvents(this.events, good);
    }
    const pending = take(KEYS.oldPending, Array.isArray);
    if (pending) for (const eid of pending) if (typeof eid === "string") this.pending.add(eid);
    take(KEYS.oldRejected, Array.isArray);
    take(KEYS.oldSync, isObj);
    if (present.length) this._full = true;
    return present;
  }

  _counts() {
    const reasons = {};
    for (const why of this.rejected.values()) reasons[why] = (reasons[why] || 0) + 1;
    Object.assign(this.status, { pending: this.pending.size, rejected: this.rejected.size, reasons });
  }
  _replay() { const r = replay(this.events, this.canon); this.cards = r.cards; this.days = r.days; this._counts(); }
  _emit(why) { for (const fn of this.listeners) { try { fn(why, this); } catch (err) { console.error(err); } } }
  onChange(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }

  card(id) { return this.cards.get(this.canon(id) ?? id); }
  reviewedOn(ts = this.now()) { return this.days.get(localDay(ts)) || 0; }

  /** Store a new event (grade, learnt, unretire): localStorage at once, server push debounced. Returns the event.
      Its time is never later than now (a far-future time would pin the card). */
  record(fields) {
    const now = Math.round(this.now());
    const ts = Number.isFinite(fields.ts) ? Math.min(Math.round(fields.ts), now) : now;
    const ev = fields.eid ? { ...fields, ts } : makeEvent({ ...fields, ts, dev: this.dev, eid: randomId(16, this.rng) });
    this.events = mergeEvents(this.events, [ev]);
    this.pending.add(ev.eid);
    const merged = this._save();
    this._replay(); this._emit("local");
    if (merged) this._emit("remote");
    if (this.status.mode !== "local") this.schedule(this.debounceMs);
    return ev;
  }

  /** Another tab wrote cl.log (the window `storage` event): fold its events in. */
  refresh() {
    const added = this._mergeStored();
    this._replay();
    this._emit(added ? "remote" : "status");
  }

  _absorb(incoming) {
    const good = (incoming || []).filter(storedShape);
    for (const ev of good) { this._acked.add(ev.eid); this.pending.delete(ev.eid); this.rejected.delete(ev.eid); }
    if (!good.length) return false;
    const n = this.events.length;
    this.events = mergeEvents(this.events, good);
    return this.events.length !== n;
  }

  // ---------------------------------------------------------------- sync

  schedule(ms) {
    if (this._timer) this.timers.clearTimeout(this._timer);
    this._timer = this.timers.setTimeout(() => { this._timer = null; this.sync(); }, ms);
  }

  _setStatus(patch) { Object.assign(this.status, patch); this._counts(); this._emit("status"); }

  async _call(method, body, since) {
    const url = `${this.api}?since=${since}`;
    const opts = method === "GET" ? { method, cache: "no-store" }
      : { method, cache: "no-store", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
    let r;
    try { r = await this.fetchFn(url, opts); }
    catch (err) { throw Object.assign(new Error((err && err.message) || "network error"), { offline: true }); } // no network / server down
    let data = null;
    try { data = await r.json(); } catch { data = null; }
    return { status: r.status, ok: r.ok, data };
  }

  /** Pull what the server has that we lack, then push what it lacks. Safe to call any time; calls coalesce. */
  sync() {
    if (this._inflight) { this._again = true; return this._inflight; }
    this._inflight = this._sync().finally(() => {
      this._inflight = null;
      if (this._again) { this._again = false; this.sync(); }
    });
    return this._inflight;
  }

  async _sync() {
    if (this._timer) { this.timers.clearTimeout(this._timer); this._timer = null; }
    const wasLocal = this.status.mode === "local";
    this._setStatus({ mode: this.status.mode === "synced" || this.status.mode === "local" ? this.status.mode : "syncing" });
    const forced = this._full;
    this._full = false;
    let changed = this._mergeStored(); // another tab may have pulled already
    try {
      let since = forced || !this.syncState.store ? 0 : this.syncState.version || 0;
      let r = await this._call("GET", null, since);
      if ([404, 405, 501].includes(r.status) || (r.ok && !(isObj(r.data) && Array.isArray(r.data.events)))) {
        if (forced) this._full = true;
        this._setStatus({ mode: "local", error: null }); // a plain static server: no API, progress stays in this browser
        return;
      }
      if (!r.ok) throw httpError(r);
      if (r.data.store !== this.syncState.store && since > 0) { since = 0; r = await this._call("GET", null, 0); }
      if (!r.ok) throw httpError(r);
      if (!isView(r.data)) throw Object.assign(new Error("malformed reply from the progress server"), { status: r.status });
      changed = this._absorb(r.data.events) || changed;
      if (r.data.since === 0) { // a full copy of the server log: push whatever it lacks, re-checking earlier refusals
        const server = new Set(r.data.events.map((e) => e && e.eid));
        this.rejected.clear();
        for (const ev of this.events) if (!server.has(ev.eid)) this.pending.add(ev.eid);
      }
      let cursor = { store: r.data.store, version: r.data.version };

      // push; events this client can already tell the server would refuse stay local, with the reason
      const out = [], now = this.now();
      for (const ev of this.events) {
        if (!this.pending.has(ev.eid)) continue;
        const why = eventError(ev, { now }) || (this.known(ev.id) ? null : `unknown position id ${String(ev.id).slice(0, 64)}`);
        if (why) { this.pending.delete(ev.eid); this.rejected.set(ev.eid, why); } else out.push(ev);
      }
      for (let i = 0; i < out.length; i += CHUNK) {
        const chunk = out.slice(i, i + CHUNK);
        const p = await this._call("POST", { events: chunk, since: cursor.version }, cursor.version);
        // a non-2xx reply refuses the request as a whole: the events stay pending and are retried with backoff
        if (!p.ok || !isView(p.data)) throw p.ok ? Object.assign(new Error("malformed reply from the progress server"), { status: p.status }) : httpError(p);
        const refused = new Map();
        for (const x of Array.isArray(p.data.rejected) ? p.data.rejected : []) {
          if (isObj(x) && typeof x.eid === "string") refused.set(x.eid, typeof x.error === "string" ? x.error.slice(0, 200) : "refused");
        }
        for (const ev of chunk) {
          this.pending.delete(ev.eid);
          if (refused.has(ev.eid)) this.rejected.set(ev.eid, refused.get(ev.eid)); else this._acked.add(ev.eid);
        }
        if (p.data.store !== cursor.store) { this._full = true; this._again = true; break; } // the server log was replaced mid-sync
        changed = this._absorb(p.data.events) || changed;
        cursor = { store: p.data.store, version: p.data.version };
      }
      this.syncState = pickCursor(cursor, this.syncState);
      changed = this._save() || changed;
      this._backoff = 0;
      this._setStatus({ mode: "synced", lastSync: this.now(), error: null });
    } catch (err) {
      if (forced) this._full = true;
      changed = this._save() || changed;
      this._backoff = Math.min(MAX_BACKOFF, this._backoff ? this._backoff * 2 : 1000);
      this._setStatus({ mode: err.offline ? "offline" : "error", error: err.message });
      if (!wasLocal) this.schedule(this._backoff);
    } finally {
      if (changed) { this._replay(); this._emit("remote"); }
    }
  }
}
