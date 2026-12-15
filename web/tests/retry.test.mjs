// Retry now puts the SAME puzzle back at once: the miss is logged once per card visit, the retry itself logs nothing
// and never earns mastery, and the summary still counts the card as missed. Run: node --test web/tests/
import { test } from "node:test";
import assert from "node:assert/strict";
import * as S from "../static/study.js";

const T0 = Date.UTC(2026, 11, 1, 12);
let seq = 0;
const eid = () => `r${String(++seq).padStart(6, "0")}`;
function positions(n = 12) {
  return Array.from({ length: n }, (_, k) => ({ id: `g${k}:0`, uuid: `g${k}`, priority: 100 - k, fen: `8/8/8/8/8/8/${k}/K7 w - - 0 1` }));
}
const roundTrip = (x) => JSON.parse(JSON.stringify(x));
const MISS = { ok: false, attempts: 2, hints: 0 }, CLEAN = { ok: true, attempts: 1, hints: 0 }, SECOND = { ok: true, attempts: 2, hints: 0 };

// a session plus the log it produced; every act stores its event the way the app does
function start(n = 12) {
  const cards = new Map(), log = [], sess = S.buildSession({ positions: positions(n), cards, now: T0 });
  const t = { cards, log, sess, now: T0, id: () => S.sessionCurrent(t.sess, cards, { now: t.now }) };
  const ctx = (id) => ({ now: (t.now += 1000), dev: "d", eid: eid(), card: cards.get(id) });
  const store = (id, out) => { if (out?.event) { log.push(out.event); cards.set(id, out.card); } return out; };
  t.reveal = (r, id = t.id()) => store(id, S.commitReveal(t.sess, id, r, ctx(id)));
  t.retry = (id = t.sess.queue[t.sess.i]) => store(id, S.commitRetry(t.sess, id, ctx(id)));
  t.next = (id = t.sess.queue[t.sess.i]) => S.commitAdvance(t.sess, id, { now: t.now });
  return t;
}

test("Retry now after a miss: no extra event, the same card stays current, counter unchanged", () => {
  const t = start(), id = t.id(), before = S.sessionProgress(t.sess);
  t.reveal(MISS);
  const out = t.retry();
  assert.equal(out.event, null);
  assert.deepEqual(t.log.map((e) => e.grade), [1]);
  assert.equal(t.cards.get(id).due, t.log[0].ts + S.AGAIN_WAIT_MS);
  assert.equal(t.id(), id); // not advanced, although the card is scheduled for tomorrow
  assert.deepEqual(S.sessionProgress(t.sess), before);
  assert.ok(S.retrying(t.sess, id).logged);
  assert.equal(S.answered(t.sess), null);
});

test("Retry now after a solve: exactly one Again is added, and a card that solve had retired is back", () => {
  for (const r of [CLEAN, SECOND]) {
    const t = start(), id = t.id();
    t.reveal(r);
    assert.equal(t.cards.get(id).mastered, r === CLEAN);
    assert.equal(t.retry().event.grade, 1);
    assert.equal(S.eventError(t.log[1], { now: t.now }), null);
    assert.deepEqual(t.log.map((e) => [e.kind, e.grade]), [["grade", r === CLEAN ? 3 : 2], ["grade", 1]]);
    assert.ok(!t.cards.get(id).mastered);
    assert.equal(t.cards.get(id).lastMiss, t.log[1].ts);
    assert.equal(t.id(), id);
    t.next(); t.sess.i = t.sess.queue.length;
    assert.equal(t.id(), null);
    const sm = S.sessionSummary(t.sess, t.cards);
    assert.deepEqual([sm.missed, sm.clean, sm.mastered, sm.retriedNow, sm.misses], [1, 0, 0, 1, 1]);
  }
});

test("revealing on the retry, and retrying again, log nothing; a stale id does nothing", () => {
  const t = start(), id = t.id();
  t.reveal(MISS); t.retry();
  for (const r of [CLEAN, MISS, SECOND]) {
    const out = t.reveal(r);
    assert.ok(out); assert.equal(out.event, null); assert.equal(out.mastered, false);
    assert.equal(t.sess.results[id].last, S.outcomeOf(r));
    assert.equal(t.retry().event, null);
  }
  assert.equal(t.log.length, 1);
  assert.equal(t.id(), id);
  assert.equal(t.retry("nope"), null);
  assert.equal(t.next("nope"), false);
});

test("a retry survives a reload; once it is answered, a reload moves on", () => {
  const t = start(), id = t.id();
  t.reveal(MISS); t.retry();
  t.sess = roundTrip(t.sess);
  assert.equal(t.id(), id);
  assert.ok(S.retrying(t.sess, id));
  t.reveal(CLEAN);
  t.sess = roundTrip(t.sess);
  assert.notEqual(t.id(), id);
  assert.equal(S.retrying(t.sess), null);
  assert.equal(t.log.length, 1);
});

test("Next after a retry moves on with no event, and the card does not come back", () => {
  for (const answered of [true, false]) { // also "Move on" before answering the retry
    const t = start(), id = t.id(), len = t.sess.queue.length;
    t.reveal(MISS); t.retry();
    if (answered) t.reveal(CLEAN);
    assert.ok(t.next());
    assert.equal(t.sess.results[id].last, answered ? "clean" : "missed");
    const shown = [];
    for (let cur = t.id(); cur; cur = t.id()) { shown.push(cur); t.reveal(CLEAN); t.next(); }
    assert.equal(shown.length, len - 1);
    assert.ok(!shown.includes(id));
    assert.equal(t.sess.queue.length, len);
    assert.equal(t.log.filter((e) => e.id === id).length, 1);
  }
});

test("a clean retry solve does not retire the card: replaying the log leaves it scheduled", () => {
  const t = start(), id = t.id();
  t.reveal(MISS); t.retry(); t.reveal(CLEAN); t.next();
  const c = S.replay(t.log).cards.get(id);
  assert.equal(c.mastered, false);
  assert.equal(c.due, t.log[0].ts + S.AGAIN_WAIT_MS);
});

test("summary: a retried card counts as missed; Retry misses has it only if the retry was missed too", () => {
  const t = start(3), [a, b, c] = t.sess.queue;
  t.reveal(MISS, a); t.retry(); t.reveal(CLEAN, a); t.next();
  t.reveal(CLEAN, b); t.next();
  t.reveal(MISS, c); t.retry(); t.reveal(MISS, c); t.next();
  assert.equal(t.id(), null);
  const sm = S.sessionSummary(t.sess, t.cards);
  assert.deepEqual([sm.missed, sm.clean, sm.retriedNow, sm.misses], [2, 1, 2, 1]);
  assert.deepEqual(S.retrySession(t.sess, t.now, t.cards).queue, [c]);
});

test("moving on clears the retry", () => {
  const t = start(), id = t.id();
  t.reveal(MISS); t.retry();
  assert.ok(S.commitSkip(t.sess, id, { now: t.now }));
  assert.equal(t.sess.retrying, null);
  assert.equal(S.retrying(t.sess, t.id()), null);
});

test("retrying a deep-linked retired card stays on that card across repeated retries", () => {
  const t = start(3), [a] = t.sess.queue;
  t.log.push(S.makeEvent({ id: a, kind: "learnt", ts: t.now - 1000, dev: "d", eid: "m0" }));
  t.cards = S.replay(t.log).cards;
  t.sess.pinned = a;
  assert.equal(t.id(), a);
  t.retry();
  assert.equal(t.id(), a);
  t.reveal(MISS, a);
  t.retry();
  assert.equal(t.id(), a);
});
