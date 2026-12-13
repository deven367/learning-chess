/* Study progress: an append-only event log kept in localStorage and synced through the server (`/api/progress`).
   Card state, mastery and daily counts are derived by replaying the log (study.js). Merging two devices' logs is a
   set union by event id, so syncing is conflict-free and order-independent.
   Storage, fetch and timers are injected so web/tests can drive two "devices" against a fake server under Node. */

import { makeEvent, mergeEvents, migrateLegacy, randomId, replay, validEvent, localDay } from "./study.js";

export const KEYS = { events: "cl.events", dev: "cl.dev", pending: "cl.pending", rejected: "cl.rejected", sync: "cl.sync",
                      migrated: "cl.migrated", legacy: "cl.srs" };
const CHUNK = 2000; // events per POST: well under the server's 1 MB body limit
const MAX_BACKOFF = 60e3;

export class Progress {
  constructor({ storage, fetch, now = () => Date.now(), canon = (id) => id, known = () => true, api = "api/progress",
                debounceMs = 400, timers = globalThis, rng = globalThis.crypto } = {}) {
    Object.assign(this, { storage, fetchFn: fetch, now, canon, known, api, debounceMs, timers, rng });
    this.listeners = new Set();
    this.status = { mode: "init", lastSync: null, error: null, pending: 0 };
    this._timer = null; this._inflight = null; this._again = false; this._backoff = 0;
  }

  // ---------------------------------------------------------------- local state

  _get(k, d) { try { const v = this.storage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } }
  _set(k, v) {
    try { this.storage.setItem(k, JSON.stringify(v)); }
    catch (err) { this.status.error = `browser storage: ${err.message}`; } // quota: keep going in memory
  }

  /** Read the log, create this browser's device id, and migrate the old cl.srs cards once. */
  load() {
    this.dev = this._get(KEYS.dev, null);
    if (typeof this.dev !== "string" || !this.dev) { this.dev = randomId(6, this.rng); this._set(KEYS.dev, this.dev); }
    this.events = mergeEvents(this._get(KEYS.events, []));
    this.pending = new Set(this._get(KEYS.pending, []));
    this.rejected = new Set(this._get(KEYS.rejected, []));
    this.syncState = this._get(KEYS.sync, { store: null, version: 0 });
    if (!this._get(KEYS.migrated, false)) {
      const legacy = migrateLegacy(this._get(KEYS.legacy, {}), this.dev);
      const have = new Set(this.events.map((e) => e.eid));
      for (const ev of legacy) if (!have.has(ev.eid)) this.pending.add(ev.eid);
      this.events = mergeEvents(this.events, legacy);
      this._saveLog();
      this._set(KEYS.migrated, true);
    }
    this._replay();
    return this;
  }

  _replay() { const r = replay(this.events, this.canon); this.cards = r.cards; this.days = r.days; this.status.pending = this.pending.size; }
  _saveLog() { this._set(KEYS.events, this.events); this._set(KEYS.pending, [...this.pending]); this._set(KEYS.rejected, [...this.rejected]); }
  _emit(why) { for (const fn of this.listeners) { try { fn(why, this); } catch (err) { console.error(err); } } }
  onChange(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }

  card(id) { return this.cards.get(this.canon(id) ?? id); }
  reviewedOn(ts = this.now()) { return this.days.get(localDay(ts)) || 0; }

  /** Store a new event (grade, learnt, unretire): localStorage at once, server push debounced. Returns the event. */
  record(fields) {
    const ev = fields.eid ? fields : makeEvent({ ...fields, ts: fields.ts ?? Math.round(this.now()), dev: this.dev, eid: randomId(16, this.rng) });
    this.events = mergeEvents(this.events, [ev]);
    this.pending.add(ev.eid);
    this._saveLog(); this._replay(); this._emit("local");
    if (this.status.mode !== "local") this.schedule(this.debounceMs);
    return ev;
  }

  _absorb(incoming) {
    if (!incoming || !incoming.length) return false;
    const n = this.events.length;
    this.events = mergeEvents(this.events, incoming);
    if (this.events.length === n) return false;
    this._replay();
    return true;
  }

  // ---------------------------------------------------------------- sync

  schedule(ms) {
    if (this._timer) this.timers.clearTimeout(this._timer);
    this._timer = this.timers.setTimeout(() => { this._timer = null; this.sync(); }, ms);
  }

  _setStatus(patch) { Object.assign(this.status, patch, { pending: this.pending.size }); this._emit("status"); }

  async _call(method, body, since) {
    const url = `${this.api}?since=${since}`;
    const opts = method === "GET" ? { method, cache: "no-store" }
      : { method, cache: "no-store", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
    const r = await this.fetchFn(url, opts); // network failure throws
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
    let changed = false;
    try {
      let since = this.syncState.store ? this.syncState.version || 0 : 0;
      let r = await this._call("GET", null, since);
      if ([404, 405, 501].includes(r.status) || (r.ok && !(r.data && Array.isArray(r.data.events)))) {
        this._setStatus({ mode: "local", error: null }); // a plain static server: no API, progress stays in this browser
        return;
      }
      if (!r.ok) throw Object.assign(new Error(r.data?.error || `HTTP ${r.status}`), { status: r.status });
      if (r.data.store !== this.syncState.store && since > 0) { since = 0; r = await this._call("GET", null, 0); }
      if (!r.ok) throw Object.assign(new Error(r.data?.error || `HTTP ${r.status}`), { status: r.status });
      changed = this._absorb(r.data.events) || changed;
      if (since === 0 || r.data.since === 0) { // full copy of the server log: anything it lacks must be pushed
        const server = new Set(r.data.events.map((e) => e.eid));
        for (const ev of this.events) if (!server.has(ev.eid) && !this.rejected.has(ev.eid)) this.pending.add(ev.eid);
      }
      let version = r.data.version, store = r.data.store;
      for (const ev of r.data.events) this.pending.delete(ev.eid);

      // push, skipping events the server would refuse (unknown position ids, malformed): they stay local
      const out = [];
      for (const ev of this.events) {
        if (!this.pending.has(ev.eid)) continue;
        if (validEvent(ev) && this.known(ev.id)) out.push(ev);
        else { this.pending.delete(ev.eid); this.rejected.add(ev.eid); }
      }
      let pushError = null;
      for (let i = 0; i < out.length; i += CHUNK) {
        const chunk = out.slice(i, i + CHUNK);
        const p = await this._call("POST", { events: chunk, since: version }, version);
        if (p.status === 400) { // the server refused this batch: keep it locally, never retry it
          for (const ev of chunk) { this.pending.delete(ev.eid); this.rejected.add(ev.eid); }
          pushError = p.data?.error || "server refused events";
          continue;
        }
        if (!p.ok || !p.data) throw Object.assign(new Error(p.data?.error || `HTTP ${p.status}`), { status: p.status });
        for (const ev of chunk) this.pending.delete(ev.eid);
        changed = this._absorb(p.data.events) || changed;
        version = p.data.version; store = p.data.store;
      }
      this.syncState = { store, version };
      this._set(KEYS.sync, this.syncState);
      this._saveLog();
      this._backoff = 0;
      this._setStatus({ mode: pushError ? "error" : "synced", lastSync: this.now(), error: pushError });
    } catch (err) {
      this._saveLog();
      const offline = err.status == null; // fetch threw: no network / server down
      this._backoff = Math.min(MAX_BACKOFF, this._backoff ? this._backoff * 2 : 1000);
      this._setStatus({ mode: offline ? "offline" : "error", error: err.message });
      if (!wasLocal) this.schedule(this._backoff);
    } finally {
      if (changed) { this._replay(); this._emit("remote"); }
    }
  }
}
