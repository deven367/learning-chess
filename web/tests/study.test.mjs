// Pure study logic: sessions, auto-log, resume, expiry, skip, mastery, merge, counts. Run: node --test web/tests/
import { test } from "node:test";
import assert from "node:assert/strict";
import * as S from "../static/study.js";

const H = S.HOUR, D = S.DAY;
const T0 = Date.UTC(2026, 11, 1, 12); // a fixed "now"
let seq = 0;
const eid = () => `e${String(++seq).padStart(6, "0")}`;

// positions: n games x k positions each, distinct boards, descending priority
function positions(games = 6, perGame = 3) {
  const out = [];
  let pr = 1000;
  for (let g = 0; g < games; g++) for (let k = 0; k < perGame; k++) {
    out.push({ id: `g${g}:${k}`, uuid: `g${g}`, priority: pr--, fen: `8/8/8/8/8/8/${g}/${k}K5 w - - 0 1` });
  }
  return out;
}
const ev = (id, kind, ts, extra = {}) => S.makeEvent({ id, kind, ts, dev: "devA", eid: eid(), attempts: 1, hints: 0, ok: true, ...extra });
const grade = (id, g, ts, extra = {}) => ev(id, "grade", ts, { grade: g, ...extra });
const roundTrip = (x) => JSON.parse(JSON.stringify(x)); // what localStorage does to a session

const CLEAN = { ok: true, attempts: 1, hints: 0 }, MISS = { ok: false, attempts: 2, hints: 0 }, SECOND = { ok: true, attempts: 2, hints: 0 };
const ctx = (card, now = T0) => ({ now, dev: "devA", eid: eid(), card });
// one card: its answer is revealed (logged at once), then Next
function answer(sess, cards, id, r, now = T0) {
  const out = S.commitReveal(sess, id, r, ctx(cards.get(id), now));
  assert.ok(out);
  cards.set(id, out.card);
  assert.ok(S.commitAdvance(sess, id, { now }));
  return out;
}
const summaryOf = (sess, cards) => { assert.equal(S.sessionCurrent(sess, cards, { now: T0 }), null); return S.sessionSummary(sess, cards); };

// play the session: answer each card with `respond(id)` -> result or "skip", until it ends
function play(sess, cards, respond, now = T0) {
  const shown = [];
  for (let guard = 0; guard < 100; guard++) {
    const id = S.sessionCurrent(sess, cards, { now });
    if (!id) break;
    shown.push(id);
    const r = respond(id);
    if (r === "skip") assert.ok(S.commitSkip(sess, id, { now })); else answer(sess, cards, id, r, now);
  }
  return shown;
}

test("session: due first (oldest due first), then fresh by priority, size 10, never pulls future cards forward", () => {
  const P = positions(6, 3);
  const day = (id, ts) => grade(id, 2, ts, { attempts: 2 }); // solved on the 2nd try: due a day later
  const events = [
    day("g5:2", T0 - 3 * D), // due T0-2d
    day("g4:2", T0 - 2 * D), // due T0-1d
    day("g3:2", T0 - 0.5 * D), // due T0+0.5d: not due
    day("g0:0", T0 - 0.99 * D), // due in ~15 min: still not pulled forward
  ];
  const { cards } = S.replay(events);
  const sess = S.buildSession({ positions: P, cards, now: T0 });
  assert.equal(sess.queue.length, S.SESSION_SIZE);
  assert.ok(!sess.queue.includes("g3:2") && !sess.queue.includes("g0:0"));
  assert.ok(sess.queue.includes("g5:2") && sess.queue.includes("g4:2"));
  const big = S.buildSession({ positions: P, cards, now: T0, size: 100 });
  assert.equal(big.queue.length, P.length - 2); // everything except the two not-yet-due cards
  // with only not-yet-due cards left there is nothing to do: an empty, finished session ("all caught up")
  const later = new Map(P.map((p) => [p.id, { ...S.newCard(), due: T0 + H, last: T0 - H }]));
  const none = S.buildSession({ positions: P, cards: later, now: T0 });
  assert.deepEqual(none.queue, []);
  assert.ok(none.done);
});

test("session order: due before fresh; within the picked set no two neighbours share a game when avoidable", () => {
  const P = positions(4, 5); // 20 positions, clustered 5 per game in priority order
  const sess = S.buildSession({ positions: P, cards: new Map(), now: T0 });
  // top 10 by priority = games 0 and 1 (5 each): interleaving must alternate
  for (let i = 1; i < sess.queue.length; i++) assert.notEqual(sess.queue[i].split(":")[0], sess.queue[i - 1].split(":")[0], sess.queue.join(","));
  // a forced case: 3 of one game + 1 other cannot avoid a repeat, but uses the other card to break it once
  const it = S.interleave([{ uuid: "a" }, { uuid: "a" }, { uuid: "a" }, { uuid: "b" }].map((x, i) => ({ ...x, i })));
  assert.deepEqual(it.map((x) => x.uuid), ["a", "b", "a", "a"]);
  // the greedy must not paint itself into a corner: a,a,b,b,c -> no adjacent pair
  const it2 = S.interleave(["a", "a", "b", "b", "c"].map((u, i) => ({ uuid: u, i })));
  for (let i = 1; i < it2.length; i++) assert.notEqual(it2[i].uuid, it2[i - 1].uuid);
});

test("identical boards: one card (canonical = higher priority) and never twice in a session", () => {
  const P = positions(3, 2);
  const dupFen = P[0].fen.replace(" 0 1", " 7 40"); // same board, different move counters
  P.push({ id: "g9:77", uuid: "g9", priority: 5, fen: dupFen });
  P.push({ id: "g9:73", uuid: "g9", priority: 4, fen: dupFen.replace(" 7 40", " 3 38") });
  const canon = S.canonicalMap(P);
  assert.equal(canon.get("g9:77"), P[0].id);
  assert.equal(canon.get("g9:73"), P[0].id);
  // a session over raw positions (not pre-deduplicated) still shows the board once
  const sess = S.buildSession({ positions: P, cards: new Map(), now: T0, size: 100 });
  const keys = sess.queue.map((id) => S.fenKey(P.find((p) => p.id === id).fen));
  assert.equal(new Set(keys).size, keys.length);
  // events on the duplicate drive the canonical card
  const { cards } = S.replay([grade("g9:73", 4, T0)], (id) => canon.get(id));
  assert.ok(cards.get(P[0].id).mastered);
});

test("resume: leaving and returning continues the same session at the same card", () => {
  const P = positions(6, 3);
  const cards = new Map();
  let sess = S.buildSession({ positions: P, cards, now: T0 });
  for (let k = 0; k < 3; k++) answer(sess, cards, S.sessionCurrent(sess, cards, { now: T0 }), CLEAN, T0 + k);
  const expected = sess.queue[3];
  sess = roundTrip(sess); // leave the trainer: the session lives in localStorage
  assert.equal(S.sessionCurrent(sess, cards, { now: T0 + H / 2 }), expected);
  assert.deepEqual(S.sessionProgress(sess), { at: 4, of: 10 });
  // a card retired on another device while away is skipped on resume
  cards.set(expected, { ...S.newCard(), mastered: true, last: T0 + 2 * H });
  const next = S.sessionCurrent(sess, cards, { now: T0 + 3 * H });
  assert.notEqual(next, expected);
  assert.deepEqual(sess.elsewhere, [expected]);
  // and one graded on another device after the session started is skipped too
  cards.set(next, { ...S.newCard(), due: T0 + D, last: T0 + 2 * H });
  assert.notEqual(S.sessionCurrent(sess, cards, { now: T0 + 3 * H }), next);
});

test("a miss is never re-queued: every card is shown once, whatever its slot", () => {
  const P = positions(6, 3);
  for (let slot = 0; slot < S.SESSION_SIZE; slot++) {
    const cards = new Map(), sess = S.buildSession({ positions: P, cards, now: T0 });
    const order = [...sess.queue], missed = order[slot];
    const shown = play(sess, cards, (id) => (id === missed ? MISS : CLEAN));
    assert.deepEqual(shown, order);
    assert.deepEqual(sess.queue, order);
    const sm = S.sessionSummary(sess, cards);
    assert.deepEqual([sm.missed, sm.clean, sm.misses], [1, 9, 1]);
    // the next session does not bring it back the same day either; only the explicit "Retry misses" does
    assert.ok(!S.buildSession({ positions: P, cards, now: T0 + 12 * H, size: 100 }).queue.includes(missed));
    const again = S.retrySession(sess, T0 + 60e3, cards);
    assert.deepEqual(again.queue, [missed]);
    assert.equal(S.sessionCurrent(again, cards, { now: T0 + 60e3 }), missed); // although it is due only tomorrow
  }
});

test("skip: advances, writes no event, and the card does not come back this session", () => {
  const P = positions(6, 3);
  const cards = new Map();
  const sess = S.buildSession({ positions: P, cards, now: T0 });
  const skipped = sess.queue[0];
  const shown = play(sess, cards, (id) => {
    if (id === skipped) return "skip";
    return CLEAN;
  });
  assert.equal(shown.filter((x) => x === skipped).length, 1);
  assert.ok(!cards.has(skipped), "skip must not create SRS state");
  assert.equal(S.sessionSummary(sess).skipped, 1);
  // skipping a card twice / out of turn is refused
  assert.equal(S.commitSkip(sess, skipped, { now: T0 }), false);
  // an answered card cannot be skipped away
  const s2 = S.buildSession({ positions: P, cards: new Map(), now: T0 });
  assert.ok(S.commitReveal(s2, s2.queue[0], MISS, ctx()));
  assert.equal(S.commitSkip(s2, s2.queue[0], { now: T0 }), false);
});

test("skips persist for 24 h and stay out of every new session, even when nothing else is left", () => {
  const P = positions(1, 3), [a, b, c] = P.map((p) => p.id), cards = new Map();
  const stored = roundTrip({ [a]: T0, [b]: T0 - 23 * H, [c]: T0 - S.SKIP_TTL_MS, junk: "x", future: T0 + H });
  const skips = S.activeSkips(stored, T0);
  assert.deepEqual(Object.keys(skips).sort(), [a, b].sort()); // expired and malformed entries are pruned
  assert.deepEqual(S.activeSkips(null, T0), {}); assert.deepEqual(S.activeSkips([1], T0), {});
  const opts = { positions: P, cards, now: T0, exclude: Object.keys(skips) };
  assert.deepEqual(S.buildSession(opts).queue, [c]);
  // no silent fallback to the skipped cards: an empty session, and the counts tell the trainer why
  const only = { ...opts, positions: P.slice(0, 2) };
  assert.deepEqual(S.buildSession(only).queue, []);
  assert.ok(S.buildSession(only).done);
  assert.equal(S.available(only), 0);
  assert.equal(S.available({ ...only, exclude: [] }), 2); // "All matching puzzles skipped"
  assert.deepEqual(S.buildSession({ ...only, exclude: [] }).queue.sort(), [a, b].sort()); // skips cleared
  assert.equal(S.buildSession({ ...only, exclude: Object.keys(S.activeSkips(stored, T0 + 2 * H)) }).queue.length, 1); // b's ran out
});

test("revealed, then marked learnt: newly mastered, not a miss, not retried; one grade and one learnt event", () => {
  const P = positions(2, 2), cards = new Map(), log = [];
  const sess = S.buildSession({ positions: P, cards, now: T0 });
  const id = S.sessionCurrent(sess, cards, { now: T0 });
  const a = S.commitReveal(sess, id, { ok: false, attempts: 0, hints: 0 }, ctx());
  cards.set(id, a.card); log.push(a.event);
  const b = S.commitLearnt(sess, id, ctx(cards.get(id), T0 + 1000));
  cards.set(id, b.card); log.push(b.event);
  assert.equal(b.event.kind, "learnt"); assert.equal(S.eventError(b.event, { now: T0 + D }), null);
  assert.ok(b.card.mastered); assert.equal(b.card.masteredBy, "learnt");
  assert.equal(sess.i, 1); // and the session moved on
  assert.equal(S.commitLearnt(sess, id, ctx(cards.get(id))), null);
  play(sess, cards, () => CLEAN);
  const sm = S.sessionSummary(sess, cards);
  assert.deepEqual([sm.missed, sm.learnt, sm.misses, sm.mastered], [0, 1, 0, 4]);
  assert.deepEqual(S.retrySession(sess, T0 + 1, cards).queue, []);
  // the day's review count and the schedule are those of the one grade: `learnt` only retires
  const r = S.replay(log);
  assert.equal(r.days.get(S.localDay(T0)), 1);
  assert.deepEqual({ ...r.cards.get(id), mastered: 0, masteredAt: 0, masteredBy: 0 }, { ...a.card, mastered: 0, masteredAt: 0, masteredBy: 0 });
  // a retired card has nothing to mark
  const s2 = S.buildSession({ positions: P, cards, now: T0, includeMastered: true });
  assert.equal(S.commitLearnt(s2, s2.queue[0], ctx(cards.get(s2.queue[0]))), null);
});

test("auto-log: the reveal logs one grade at once and the card stays; Next only advances", () => {
  for (const [r, g] of [[CLEAN, 3], [SECOND, 2], [{ ...CLEAN, hints: 1 }, 2], [MISS, 1], [{ ok: false, attempts: 0, hints: 0 }, 1]]) {
    const sess = S.buildSession({ positions: positions(2, 2), cards: new Map(), now: T0 });
    const id = S.sessionCurrent(sess, new Map(), { now: T0 });
    const c = ctx(undefined, T0 + 5000), out = S.commitReveal(sess, id, r, c);
    assert.deepEqual([out.event.kind, out.event.grade, out.event.eid], ["grade", g, c.eid]);
    assert.equal(S.eventError(out.event, { now: T0 + D }), null); // the existing schema, nothing added
    assert.equal(sess.i, 0);
    assert.deepEqual(sess.answered, { id, i: 0, eid: c.eid, grade: g, ...r });
    assert.equal(sess.updated, T0 + 5000);
    // a second reveal (stale screen, second tab) logs nothing
    assert.equal(S.commitReveal(sess, id, r, ctx(out.card)), null);
    assert.equal(S.commitReveal(sess, "nope", r, ctx()), null);
    assert.equal(S.commitAdvance(sess, id, { now: T0 + 6000 }), true); // a boolean: there is no event to store
    assert.deepEqual([sess.i, sess.answered, sess.updated], [1, null, T0 + 6000]);
    assert.equal(S.commitAdvance(sess, id, { now: T0 }), false); // double press
    assert.equal(sess.i, 1);
  }
});

test("resume after a reload moves past the card that was already answered, clean or missed, also in a retry session", () => {
  for (const r of [CLEAN, MISS]) for (const retry of [false, true]) {
    const P = positions(3, 2), cards = new Map();
    let sess = S.buildSession({ positions: P, cards, now: T0 });
    if (retry) sess.retry = true; // due dates do not protect against a repeat there
    const id = S.sessionCurrent(sess, cards, { now: T0 });
    cards.set(id, S.commitReveal(sess, id, r, ctx()).card);
    sess = roundTrip(sess);
    const want = sess.queue[1];
    assert.equal(S.sessionCurrent(sess, cards, { now: T0 + 1000 }), want);
    assert.deepEqual([sess.i, sess.answered, sess.elsewhere], [1, null, []]);
    assert.equal(S.sessionCurrent(sess, cards, { now: T0 + 1000 }), want); // once
  }
  // the last card: the session is over, its summary is complete
  const cards = new Map(), P = positions(1, 1), one = S.buildSession({ positions: P, cards, now: T0 });
  cards.set(P[0].id, S.commitReveal(one, P[0].id, MISS, ctx()).card);
  assert.equal(S.resumeSession(one).i, 1);
  assert.equal(summaryOf(one, cards).misses, 1);
});

test("the event log alone also protects: an answer whose session was never saved is not asked again", () => {
  const P = positions(3, 2), cards = new Map();
  const sess = S.buildSession({ positions: P, cards, now: T0 }), saved = roundTrip(sess), id = sess.queue[0];
  cards.set(id, S.commitReveal(sess, id, MISS, ctx()).card); // the event was stored, then the tab died
  assert.notEqual(S.sessionCurrent(saved, cards, { now: T0 + 1000 }), id);
});

test("sessionCurrent judges by state: late syncs and wrong clocks count, whatever the event time", () => {
  const P = positions(6, 3), old = T0 - 10 * D;
  const sess = S.buildSession({ positions: P, cards: new Map(), now: T0 });
  const [a, b, c, d] = sess.queue;
  const { cards } = S.replay([
    S.makeEvent({ id: a, kind: "import", ts: old, dev: "pc", eid: eid(), state: { ease: 2.5, ivl: 30, reps: 4, lapses: 0, due: T0 + 20 * D } }), // imported late
    ev(b, "learnt", old), // retired before this session existed, synced only now
    grade(c, 2, T0 - H, { attempts: 2 }), // reviewed before the session was created by this clock
    grade(d, 2, old, { attempts: 2 }), // reviewed long ago and due again: still wanted
  ]);
  assert.ok(cards.get(a).last < sess.created && cards.get(c).last < sess.created);
  assert.equal(S.peekCurrent(sess, cards, { now: T0 }), d);
  assert.equal(sess.i, 0); // peeking does not move the session
  assert.equal(S.sessionCurrent(sess, cards, { now: T0 }), d);
  assert.deepEqual(sess.elsewhere, [a, b, c]);
  // a result of this session does not exempt a card (a reveal that raced with a sync)
  const s2 = S.buildSession({ positions: P, cards: new Map(), now: T0 });
  s2.results[a] = { first: "missed", last: "missed" };
  assert.equal(S.sessionCurrent(s2, cards, { now: T0 }), d);
  // "Retry misses" ignores due dates, but not retirement
  const s3 = S.retrySession({ sig: "", queue: [a, b, c], results: { [a]: { last: "missed" }, [b]: { last: "missed" }, [c]: { last: "missed" } } }, T0);
  assert.equal(S.sessionCurrent(s3, cards, { now: T0 }), a);
  s3.i = 1;
  assert.equal(S.sessionCurrent(s3, cards, { now: T0 }), c);
});

test("include mastered: retired cards are shown although their old due date is in the future", () => {
  const P = positions(1, 1), id = P[0].id, { cards } = S.replay([grade(id, 3, T0)]);
  assert.ok(cards.get(id).mastered && cards.get(id).due > T0);
  const sess = S.buildSession({ positions: P, cards, now: T0, includeMastered: true });
  assert.equal(S.sessionCurrent(sess, cards, { now: T0, includeMastered: true }), id);
  assert.equal(S.sessionCurrent(sess, cards, { now: T0 }), null);
});

test("an unfinished session expires after an idle hour or on a new local day; v1 sessions are discarded", () => {
  const noon = new Date(2026, 11, 12, 12).getTime(), late = new Date(2026, 11, 12, 23, 50).getTime();
  const at = (now) => S.buildSession({ positions: positions(3, 2), cards: new Map(), now });
  let sess = at(noon);
  assert.equal(sess.v, S.SESSION_VERSION); assert.equal(sess.updated, noon);
  assert.equal(S.sessionExpired(sess, noon + S.SESSION_IDLE_TTL_MS), false);
  assert.equal(S.sessionExpired(sess, noon + S.SESSION_IDLE_TTL_MS + 1), true);
  // every action keeps it alive: reveal, Next, skip, retry
  S.commitReveal(sess, sess.queue[0], MISS, ctx(undefined, noon + 50 * 60e3));
  assert.equal(S.sessionExpired(sess, noon + 100 * 60e3), false);
  S.commitRetry(sess, sess.queue[0], ctx(undefined, noon + 100 * 60e3));
  assert.equal(S.sessionExpired(sess, noon + 150 * 60e3), false);
  S.commitAdvance(sess, sess.queue[0], { now: noon + 150 * 60e3 });
  S.commitSkip(sess, sess.queue[1], { now: noon + 200 * 60e3 });
  assert.equal(S.sessionExpired(sess, noon + 250 * 60e3), false);
  assert.equal(S.sessionExpired(sess, noon + 261 * 60e3), true);
  // 20 minutes later, but past midnight
  sess = at(late);
  assert.equal(S.sessionExpired(sess, late + 5 * 60e3), false);
  assert.equal(S.sessionExpired(sess, late + 20 * 60e3), true);
  // without `updated` the creation time counts; a finished session keeps its summary for SUMMARY_TTL_MS; an empty one never resumes
  assert.equal(S.sessionExpired({ ...at(noon), updated: undefined }, noon + 2 * H), true);
  const done = { ...at(late), done: true, finishedAt: late };
  assert.equal(S.sessionExpired(done, late + 20 * 60e3), false);
  assert.equal(S.sessionExpired(done, late + S.SUMMARY_TTL_MS + 1), true);
  assert.equal(S.sessionExpired(S.buildSession({ positions: [], cards: new Map(), now: noon }), noon), true);
  // stored shape
  assert.ok(S.isSession(roundTrip(at(noon))));
  assert.ok(!S.isSession({ v: 1, sig: "", created: noon, queue: ["a"], i: 0, results: {}, requeued: ["a"], skipped: [], elsewhere: [] }));
  assert.ok(!S.isSession({ ...at(noon), v: 1 }));
  for (const bad of [null, 3, {}, { ...at(noon), queue: [1] }, { ...at(noon), i: -1 }, { ...at(noon), skipped: null }]) assert.ok(!S.isSession(bad));
});

test("Retry misses: only cards whose final outcome is a miss, not ones solved on a retry, learnt or retired since", () => {
  const P = positions(5, 1), cards = new Map();
  const sess = S.buildSession({ positions: P, cards, now: T0 });
  const [a, b, c, d, e] = sess.queue;
  const reveal = (id, r) => { const o = S.commitReveal(sess, id, r, ctx(cards.get(id))); cards.set(id, o.card); };
  const retry = (id) => { const o = S.commitRetry(sess, id, ctx(cards.get(id))); cards.set(id, o.card); };
  answer(sess, cards, a, MISS); // stays a miss
  reveal(b, MISS); retry(b); reveal(b, CLEAN); S.commitAdvance(sess, b, { now: T0 }); // missed, then solved on the retry
  reveal(c, MISS); cards.set(c, S.commitLearnt(sess, c, ctx(cards.get(c))).card);
  answer(sess, cards, d, MISS); // missed here, retired on another device afterwards
  reveal(e, MISS); retry(e); reveal(e, MISS); S.commitAdvance(sess, e, { now: T0 }); // missed twice
  assert.deepEqual(S.sessionMisses(sess, cards), [a, d, e]);
  cards.set(d, { ...cards.get(d), mastered: true });
  const sm = summaryOf(sess, cards);
  assert.equal(sm.misses, 2);
  assert.deepEqual(S.retrySession(sess, T0, cards).queue, [a, e]);
});

test("reveal plan: a deep link (?reveal=1, ?move=) logs nothing; only a clean first-try solve in the trainer auto-advances", () => {
  const plan = (r, o = {}) => S.revealPlan({ user: true, train: true, retry: false, ...r, ...o });
  assert.deepEqual(plan(CLEAN), { record: true, autoAdvance: true });
  for (const r of [CLEAN, SECOND, MISS, { ok: false, attempts: 0, hints: 0 }]) assert.deepEqual(plan(r, { user: false }), { record: false, autoAdvance: false });
  for (const r of [SECOND, MISS, { ...CLEAN, hints: 1 }, { ok: false, attempts: 0, hints: 0 }]) assert.deepEqual(plan(r), { record: true, autoAdvance: false });
  assert.deepEqual(plan(CLEAN, { train: false }), { record: true, autoAdvance: false }); // #/pos
  assert.deepEqual(plan(CLEAN, { retry: true }), { record: true, autoAdvance: false });
});

test("an answer opened from a link: Next moves on and Retry practises, both without an event or a result", () => {
  const sess = S.buildSession({ positions: positions(3, 2), cards: new Map(), now: T0, first: "g2:1" });
  const r = S.commitRetry(sess, "g2:1", ctx()); // not revealed by the user: nothing was logged
  assert.equal(r.event, null);
  assert.equal(S.retrying(sess).logged, false);
  assert.equal(S.commitReveal(sess, "g2:1", CLEAN, ctx()).event, null); // the answer had been seen
  assert.ok(S.commitAdvance(sess, "g2:1", { now: T0 }));
  const s2 = S.buildSession({ positions: positions(3, 2), cards: new Map(), now: T0, first: "g2:1" });
  assert.ok(S.commitAdvance(s2, "g2:1", { now: T0 }));
  assert.deepEqual([s2.results, s2.pinned], [{}, null]);
});

test("auto-advance: a stale timer never skips a card", () => {
  const sess = S.buildSession({ positions: positions(3, 2), cards: new Map(), now: T0 });
  const id = sess.queue[0], c = ctx();
  S.commitReveal(sess, id, CLEAN, c);
  const token = { created: sess.created, i: sess.i, id, eid: c.eid };
  assert.ok(S.canAutoAdvance(sess, token));
  assert.ok(S.canAutoAdvance(roundTrip(sess), token)); // the same session, re-read from storage
  assert.ok(!S.canAutoAdvance({ ...roundTrip(sess), created: T0 + 1 }, token)); // another session
  const moved = roundTrip(sess); S.commitAdvance(moved, id, { now: T0 });
  assert.ok(!S.canAutoAdvance(moved, token)); // Next was pressed (here or in another tab)
  S.commitReveal(moved, moved.queue[1], CLEAN, ctx());
  assert.ok(!S.canAutoAdvance(moved, token)); // ...and the next card is answered too
  const retried = roundTrip(sess); S.commitRetry(retried, id, ctx());
  assert.ok(!S.canAutoAdvance(retried, token));
});

test("the logged line says what was logged and where the card stands", () => {
  const line = (r, at = T0) => S.logLine(r, S.applyEvent(undefined, grade("a", S.suggestGrade(r), T0, r)), at);
  assert.equal(line(CLEAN), "Solved (1st try) · retired");
  assert.equal(line(SECOND), "Solved on 2nd try · due in 1 d");
  assert.equal(line(SECOND, T0 + 40), "Solved on 2nd try · due in 1 d"); // drawn a moment later: not "24 h"
  assert.equal(line(MISS, T0 + 40), "Missed · due in 20 h");
  assert.equal(line({ ok: false, attempts: 0, hints: 0 }), "Revealed · due in 20 h");
  assert.equal(line({ ok: true, attempts: 1, hints: 2 }), "Solved with 2 hints · due in 1 d");
  assert.equal(S.logLine(CLEAN, S.applyEvent(undefined, ev("a", "unretire", T0)), T0 + 5), "Solved (1st try) · due now");
});

test("deep link: the linked card is shown first even if retired, then the session continues", () => {
  const P = positions(3, 3);
  const cards = new Map([["g2:2", { ...S.newCard(), mastered: true, last: T0 - D }]]);
  const sess = S.buildSession({ positions: P, cards, now: T0, first: "g2:2" });
  assert.equal(S.sessionCurrent(sess, cards), "g2:2");
  assert.equal(sess.queue.filter((x) => x === "g2:2").length, 1);
});

test("mastery: explicit learnt (grade 4 or 'learnt' event) retires at once; un-retire puts it back as due", () => {
  let c = S.applyEvent(undefined, grade("a", 4, T0, { ok: false, attempts: 0 }));
  assert.ok(c.mastered); assert.equal(c.masteredBy, "learnt");
  c = S.applyEvent(undefined, ev("a", "learnt", T0));
  assert.ok(c.mastered);
  c = S.applyEvent(c, ev("a", "unretire", T0 + D));
  assert.ok(!c.mastered); assert.equal(c.due, T0 + D);
  const P = [{ id: "a", uuid: "g", priority: 1, fen: "8/8/8/8/8/8/8/K7 w - - 0 1" }];
  assert.deepEqual(S.counts(P, new Map([["a", c]]), T0 + D), { due: 1, fresh: 0, mastered: 0, later: 0, total: 1, nextDue: null });
});

test("mastery: the first clean solve retires, unless the card was missed less than 20 h before", () => {
  const clean = (ts) => grade("a", 3, ts), miss = (ts) => grade("a", 1, ts, MISS);
  const after = (...evs) => S.replay(evs).cards.get("a");
  let c = after(clean(T0));
  assert.ok(c.mastered); assert.deepEqual([c.masteredBy, c.masteredAt, c.lastMiss], ["clean", T0, null]);
  // missed, then clean too soon: scheduled as usual (1 d), and the next clean one >= 20 h after the miss retires it
  c = after(miss(T0), clean(T0 + 10 * 60e3));
  assert.ok(!c.mastered); assert.equal(c.lastMiss, T0); assert.equal(c.due, T0 + 10 * 60e3 + D);
  assert.ok(!after(miss(T0), clean(T0 + S.MASTERY_MIN_GAP_MS - 1)).mastered);
  assert.ok(after(miss(T0), clean(T0 + S.MASTERY_MIN_GAP_MS)).mastered);
  c = after(miss(T0), clean(T0 + 10 * 60e3), clean(T0 + 10 * 60e3 + D));
  assert.ok(c.mastered); assert.equal(c.masteredAt, T0 + 10 * 60e3 + D);
  // the last miss counts, not the first
  assert.ok(!after(miss(T0), miss(T0 + 30 * H), clean(T0 + 40 * H)).mastered);
  // hints, a second attempt, or an old manual Hard do not retire, and do not count as a miss
  for (const bad of [{ hints: 1 }, { attempts: 2 }, { grade: 2 }]) {
    assert.ok(!after(grade("a", 3, T0, bad)).mastered, JSON.stringify(bad));
    assert.ok(after(grade("a", 2, T0, bad), clean(T0 + H)).mastered, JSON.stringify(bad));
  }
  // missing a retired card un-retires it; hints on one do not
  c = after(clean(T0), miss(T0 + D));
  assert.ok(!c.mastered); assert.equal(c.due, T0 + D + S.AGAIN_WAIT_MS);
  assert.ok(after(clean(T0), grade("a", 2, T0 + D, { hints: 1 })).mastered);
  // retired cards stay out of sessions and due counts
  const cards = new Map([["a", after(clean(T0))]]);
  const P = [{ id: "a", uuid: "g", priority: 1, fen: "8/8/8/8/8/8/8/K7 w - - 0 1" }, { id: "b", uuid: "h", priority: 0, fen: "8/8/8/8/8/8/8/1K6 w - - 0 1" }];
  assert.deepEqual(S.buildSession({ positions: P, cards, now: T0 + 30 * D }).queue, ["b"]);
  assert.deepEqual(S.buildSession({ positions: P, cards, now: T0 + 30 * D, includeMastered: true }).queue.sort(), ["a", "b"]);
});

test("a miss is due again 20 h later, not the same sitting", () => {
  assert.equal(S.AGAIN_WAIT_MS, 20 * H);
  const { cards } = S.replay([grade("g0:0", 1, T0, MISS)]), P = positions(1, 1);
  const queue = (now) => S.buildSession({ positions: P, cards, now }).queue;
  assert.deepEqual(queue(T0 + 11 * 60e3), []);
  assert.deepEqual(queue(T0 + 20 * H - 1), []);
  assert.deepEqual(queue(T0 + 20 * H), ["g0:0"]);
});

test("grade suggestion: clean -> Good, hints or 2nd try -> Hard, missed -> Again", () => {
  assert.equal(S.suggestGrade({ ok: true, attempts: 1, hints: 0 }), 3);
  assert.equal(S.suggestGrade({ ok: true, attempts: 1, hints: 2 }), 2);
  assert.equal(S.suggestGrade({ ok: true, attempts: 2, hints: 0 }), 2);
  assert.equal(S.suggestGrade({ ok: false, attempts: 2, hints: 0 }), 1);
  assert.equal(S.suggestGrade({ ok: false, attempts: 0, hints: 4 }), 1);
});

test("merge: union by eid is order-independent and idempotent; replay agrees on both devices", () => {
  const A = [grade("a", 3, T0, { dev: "mac" }), grade("b", 1, T0 + 5, { dev: "mac" }), ev("c", "learnt", T0 + 9, { dev: "mac" })];
  const B = [grade("a", 3, T0 + 2, { dev: "pc" }), grade("b", 3, T0 + 7, { dev: "pc" }), A[0]]; // B already has one of A's
  const ab = S.mergeEvents(A, B), ba = S.mergeEvents(B, A);
  assert.deepEqual(ab, ba);
  assert.equal(ab.length, 5);
  assert.deepEqual(S.mergeEvents(ab, ab, A), ab);
  const ra = S.replay([...A, ...B]), rb = S.replay([...B.reverse(), ...A.reverse()]);
  assert.deepEqual([...ra.cards.entries()].sort(), [...rb.cards.entries()].sort());
  assert.ok(ra.cards.get("c").mastered);
  // ts ties break by eid, so the order is total
  const t1 = { ...grade("x", 1, T0), eid: "zz" }, t2 = { ...grade("x", 3, T0), eid: "aa" };
  assert.deepEqual(S.mergeEvents([t1, t2]).map((e) => e.eid), ["aa", "zz"]);
});

test("counts: dashboard and trainer use the same numbers; new cards are not 'due'", () => {
  const P = positions(5, 4);
  const events = [grade("g0:0", 2, T0 - 2 * D, { hints: 1 }), grade("g0:1", 1, T0 - H, { ok: false }), ev("g1:0", "learnt", T0 - D), grade("g1:1", 1, T0 - 21 * H, { ok: false })];
  const { cards } = S.replay(events);
  const c = S.counts(P, cards, T0);
  assert.deepEqual({ due: c.due, fresh: c.fresh, mastered: c.mastered, later: c.later, total: c.total }, { due: 2, fresh: 16, mastered: 1, later: 1, total: 20 });
  // the trainer with no filters draws from exactly due + fresh
  const all = S.buildSession({ positions: P, cards, now: T0, size: 1000 });
  assert.equal(all.queue.length, c.due + c.fresh);
});

test("daily review counts use the local calendar day", () => {
  const prev = process.env.TZ;
  process.env.TZ = "America/Indiana/Indianapolis"; // UTC-5 in December
  try {
    const late = new Date(2026, 11, 12, 22, 30).getTime(); // 22:30 local = 03:30 UTC next day
    assert.equal(S.localDay(late), "2026-12-12");
    assert.notEqual(new Date(late).toISOString().slice(0, 10), "2026-12-12");
    const { days } = S.replay([grade("a", 3, late), grade("b", 3, late + 60e3), ev("c", "learnt", late)]);
    assert.equal(days.get("2026-12-12"), 2); // grades only
  } finally {
    if (prev === undefined) delete process.env.TZ; else process.env.TZ = prev;
  }
});

test("legacy cl.srs cards become import events that replay to the same schedule", () => {
  const srs = { "g0:0": { ease: 2.35, ivl: 3, reps: 2, lapses: 1, due: T0 + 3 * D, last: T0 }, "g0:1": { ease: 2.5, ivl: 0, reps: 0, lapses: 1, due: T0 + 60e3, last: T0 }, junk: null };
  const evs = S.migrateLegacy(srs, "devA");
  assert.equal(evs.length, 2);
  assert.ok(evs.every(S.validEvent));
  assert.deepEqual(S.migrateLegacy(srs, "devA").map((e) => e.eid), evs.map((e) => e.eid)); // deterministic eids
  const { cards } = S.replay(evs);
  const c = cards.get("g0:0");
  assert.equal(c.due, T0 + 3 * D); assert.equal(c.ivl, 3); assert.equal(c.reps, 2); assert.equal(c.ease, 2.35);
  // and the next review continues from the imported state (reps 2 -> ivl * ease)
  const c2 = S.applyEvent(c, grade("g0:0", 3, T0 + 3 * D));
  assert.equal(Math.round(c2.ivl * 100) / 100, Math.round(3 * 2.35 * 100) / 100);
});

test("validEvent mirrors the server schema", () => {
  const good = grade("g0:0", 3, T0);
  assert.ok(S.validEvent(good));
  assert.ok(!S.validEvent({ ...good, kind: "nope" }));
  assert.ok(!S.validEvent({ ...good, grade: 5 }));
  assert.ok(!S.validEvent({ ...ev("a", "learnt", T0), grade: 3 }));
  assert.ok(!S.validEvent({ ...good, ts: 12 }));
  assert.ok(!S.validEvent({ ...good, eid: "has space" }));
  assert.ok(!S.validEvent({ ...good, ok: 1 }));
  // strict: unknown keys, `state` only on import events and only with known numeric fields, a sane time window
  assert.equal(S.eventError({ ...good, extra: 1 }), "unknown fields extra");
  assert.equal(S.eventError({ ...good, state: { ease: 2.5 } }), "bad state");
  const imp = S.makeEvent({ id: "g0:0", kind: "import", ts: T0, dev: "devA", eid: "legacy:devA:g0:0", state: { ease: 2.5, due: T0 } });
  assert.equal(S.eventError(imp), null);
  assert.equal(S.eventError({ ...imp, state: { bogus: 1 } }), "bad state");
  assert.equal(S.eventError({ ...imp, state: [2.5] }), "bad state");
  assert.equal(S.eventError({ ...imp, state: null }), "bad state");
  assert.equal(S.eventError({ ...imp, state: { ease: "2.5" } }), "bad state value");
  assert.equal(S.eventError({ ...imp, state: { ease: Infinity } }), "bad state value");
  assert.equal(S.eventError({ ...good, ts: Date.UTC(2019, 11, 31) }), "bad ts");
  assert.equal(S.eventError({ ...good, ts: T0 + 2 * D }, { now: T0 }), "ts in the future");
  assert.equal(S.eventError({ ...good, ts: T0 + H }, { now: T0 }), null); // a little clock skew is fine
  assert.equal(S.eventError({ ...good, ts: 4e12 }, { now: Infinity }), null); // shape-only check
  assert.ok([good, imp].every(S.validEvent)); // safe as an array callback (the index is not taken as `now`)
});
