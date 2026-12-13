// Pressing Again retries the SAME puzzle at once: one Again event per card visit, no in-session re-queue, summary
// counts it as missed (retried), and a solve on the retry never earns mastery credit. Run: node --test web/tests/
import { test } from "node:test";
import assert from "node:assert/strict";
import * as S from "../static/study.js";

const T0 = Date.UTC(2026, 11, 1, 12);
let seq = 0;
const eid = () => `r${String(++seq).padStart(6, "0")}`;
function positions(n = 12) {
  return Array.from({ length: n }, (_, k) => ({ id: `g${k}:0`, uuid: `g${k}`, priority: 100 - k, fen: `8/8/8/8/8/8/${k}/K7 w - - 0 1` }));
}
const ctx = (cards, id, now = T0) => ({ now, dev: "d", eid: eid(), card: cards.get(id) });
const roundTrip = (x) => JSON.parse(JSON.stringify(x));
const MISS = { ok: false, attempts: 2, hints: 0 }, CLEAN = { ok: true, attempts: 1, hints: 0 };

function fresh(n = 12) {
  const cards = new Map(), sess = S.buildSession({ positions: positions(n), cards, now: T0 });
  return { cards, sess };
}

test("Again (retry): one Again event, the same card stays current, counter unchanged", () => {
  const { cards, sess } = fresh();
  const id = S.sessionCurrent(sess, cards, { now: T0 });
  const before = S.sessionProgress(sess);
  const out = S.commitRetry(sess, id, MISS, ctx(cards, id));
  assert.ok(out && out.event);
  assert.equal(out.event.grade, 1);
  assert.equal(out.event.kind, "grade");
  cards.set(id, out.card);
  assert.equal(out.card.due, T0 + S.AGAIN_WAIT_MS); // due again in 10 min
  assert.equal(out.card.streak, 0);
  assert.equal(S.sessionCurrent(sess, cards, { now: T0 + 1 }), id); // not advanced, not "reviewed elsewhere"
  assert.deepEqual(S.sessionProgress(sess), before);
  assert.ok(S.retrying(sess, id));
});

test("Again again during the retry: no second event (one per card visit); a stale id records nothing", () => {
  const { cards, sess } = fresh();
  const id = S.sessionCurrent(sess, cards, { now: T0 });
  const a = S.commitRetry(sess, id, MISS, ctx(cards, id));
  cards.set(id, a.card);
  const b = S.commitRetry(sess, id, MISS, ctx(cards, id, T0 + 1000));
  assert.ok(b);
  assert.equal(b.event, null);
  assert.equal(S.sessionCurrent(sess, cards, { now: T0 }), id);
  assert.equal(S.commitRetry(sess, "nope", MISS, ctx(cards, "nope")), null);
  assert.equal(S.commitPass(sess, "nope", CLEAN), false);
});

test("retry survives a reload (localStorage round trip) without another event", () => {
  const { cards, sess } = fresh();
  const id = S.sessionCurrent(sess, cards, { now: T0 });
  cards.set(id, S.commitRetry(sess, id, MISS, ctx(cards, id)).card);
  const back = roundTrip(sess);
  assert.equal(S.sessionCurrent(back, cards, { now: T0 + 5000 }), id);
  assert.ok(S.retrying(back, id));
  assert.equal(S.commitRetry(back, id, MISS, ctx(cards, id)).event, null);
});

test("Next after a retry: advances to a different card with no event; the card is never re-queued", () => {
  const { cards, sess } = fresh();
  const id = S.sessionCurrent(sess, cards, { now: T0 });
  const len = sess.queue.length;
  cards.set(id, S.commitRetry(sess, id, MISS, ctx(cards, id)).card);
  assert.ok(S.commitPass(sess, id, CLEAN));
  assert.equal(S.retrying(sess, id), null);
  const next = S.sessionCurrent(sess, cards, { now: T0 });
  assert.notEqual(next, id);
  assert.equal(sess.queue.length, len); // no re-queue
  assert.equal(sess.queue.filter((x) => x === id).length, 1);
  assert.equal(S.commitPass(sess, next, CLEAN), false); // not retrying the new card: Next must grade as usual
  // play the rest; the retried card does not come back
  const shown = [];
  for (let g = 0; g < 50; g++) {
    const cur = S.sessionCurrent(sess, cards, { now: T0 });
    if (!cur) break;
    shown.push(cur);
    cards.set(cur, S.commitGrade(sess, cur, { grade: 3, ...CLEAN }, ctx(cards, cur)).card);
  }
  assert.ok(!shown.includes(id));
});

test("explicit upgrade after a retry: one more event, never clean (no mastery credit), no re-queue", () => {
  const { cards, sess } = fresh();
  const id = S.sessionCurrent(sess, cards, { now: T0 });
  cards.set(id, S.commitRetry(sess, id, MISS, ctx(cards, id)).card);
  const len = sess.queue.length;
  const out = S.commitGrade(sess, id, { grade: 3, ...CLEAN }, ctx(cards, id, T0 + 60e3));
  assert.ok(out && out.event);
  assert.ok(out.event.attempts >= 2);
  assert.equal(S.isClean(out.event), false);
  assert.equal(out.card.streak, 0);
  assert.equal(out.mastered, false);
  assert.equal(sess.queue.length, len);
  assert.notEqual(S.sessionCurrent(sess, cards, { now: T0 }), id);
});

test("a clean retry solve does not count toward mastery: replay of the whole log keeps the streak at 0", () => {
  const { cards, sess } = fresh();
  const id = S.sessionCurrent(sess, cards, { now: T0 });
  const log = [];
  // earlier clean review a day before: streak 1
  const prior = S.makeEvent({ id, kind: "grade", grade: 3, attempts: 1, hints: 0, ok: true, ts: T0 - S.DAY, dev: "d", eid: eid() });
  log.push(prior); cards.set(id, S.applyEvent(undefined, prior));
  assert.equal(cards.get(id).streak, 1);
  const a = S.commitRetry(sess, id, MISS, ctx(cards, id)); log.push(a.event); cards.set(id, a.card);
  assert.equal(a.card.streak, 0); // the Again resets it
  assert.ok(S.commitPass(sess, id, CLEAN)); // clean solve on the retry, then Next: nothing recorded
  const replayed = S.replay(log).cards.get(id);
  assert.equal(replayed.streak, 0);
  assert.equal(replayed.mastered, false);
  assert.equal(log.length, 2);
});

test("summary: a retried card counts as missed (retriedNow), and Retry misses includes it", () => {
  const { cards, sess } = fresh(3);
  const [a, b, c] = sess.queue;
  cards.set(a, S.commitRetry(sess, a, MISS, ctx(cards, a)).card);
  S.commitPass(sess, a, CLEAN);
  cards.set(b, S.commitGrade(sess, b, { grade: 3, ...CLEAN }, ctx(cards, b)).card);
  cards.set(c, S.commitRetry(sess, c, { ok: true, attempts: 1, hints: 0 }, ctx(cards, c)).card); // solved, still pressed Again
  S.commitPass(sess, c, null);
  assert.equal(S.sessionCurrent(sess, cards, { now: T0 }), null);
  const sm = S.sessionSummary(sess);
  assert.equal(sm.missed, 2);
  assert.equal(sm.clean, 1);
  assert.equal(sm.retriedNow, 2);
  assert.equal(sm.misses, 2);
  assert.deepEqual(S.retrySession(sess, T0).queue.sort(), [a, c].sort());
});

test("Next puzzle that records Again (not a retry) still re-queues as before", () => {
  const { cards, sess } = fresh();
  const id = S.sessionCurrent(sess, cards, { now: T0 });
  S.commitGrade(sess, id, { grade: 1, ...MISS }, ctx(cards, id));
  assert.equal(sess.queue.lastIndexOf(id), 1 + S.AGAIN_REQUEUE_GAP); // sess.i is 1 after the grade
  assert.deepEqual(sess.requeued, [id]);
});

test("skip or a moved-on session clears the retry", () => {
  const { cards, sess } = fresh();
  const id = S.sessionCurrent(sess, cards, { now: T0 });
  cards.set(id, S.commitRetry(sess, id, MISS, ctx(cards, id)).card);
  assert.ok(S.commitSkip(sess, id));
  assert.equal(sess.retrying, null);
  const next = S.sessionCurrent(sess, cards, { now: T0 });
  assert.equal(S.retrying(sess, next), null);
});
