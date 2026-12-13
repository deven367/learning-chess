// Pure study logic: sessions, re-queue, skip, mastery, merge, counts. Run: node --test web/tests/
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

// play the session: answer each card with `answer(id, showing)` -> result, until it ends
function play(sess, cards, answer, now = T0) {
  const shown = [];
  for (let guard = 0; guard < 100; guard++) {
    const id = S.sessionCurrent(sess, cards, { now });
    if (!id) break;
    shown.push(id);
    const r = answer(id, shown.filter((x) => x === id).length);
    if (r === "skip") { assert.ok(S.commitSkip(sess, id)); continue; }
    const out = S.commitGrade(sess, id, r, { now, dev: "devA", eid: eid(), card: cards.get(id) });
    assert.ok(out);
    cards.set(id, out.card);
  }
  return shown;
}

test("session: due first (oldest due first), then fresh by priority, size 10, never pulls future cards forward", () => {
  const P = positions(6, 3);
  const events = [
    grade("g5:2", 3, T0 - 3 * D), // due T0-2d
    grade("g4:2", 3, T0 - 2 * D), // due T0-1d
    grade("g3:2", 3, T0 - 0.5 * D), // due T0+0.5d: not due
    grade("g0:0", 3, T0 - 0.99 * D), // due in ~15 min: still not pulled forward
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
  const first3 = [];
  for (let k = 0; k < 3; k++) {
    const id = S.sessionCurrent(sess, cards, { now: T0 });
    first3.push(id);
    const out = S.commitGrade(sess, id, { grade: 3, ok: true, attempts: 1, hints: 0 }, { now: T0 + k, dev: "d", eid: eid(), card: cards.get(id) });
    cards.set(id, out.card);
  }
  const expected = sess.queue[3];
  sess = roundTrip(sess); // leave the trainer: the session lives in localStorage
  assert.equal(S.sessionCurrent(sess, cards, { now: T0 + H }), expected);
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

test("Again: comes back once, at least 5 cards later; never an immediate repeat", () => {
  const P = positions(6, 3);
  const cards = new Map();
  const sess = S.buildSession({ positions: P, cards, now: T0 });
  const failing = new Set([sess.queue[0], sess.queue[2], sess.queue[7], sess.queue[9]]);
  const shown = play(sess, cards, (id) => (failing.has(id) ? { grade: 1, ok: false, attempts: 2, hints: 0 } : { grade: 3, ok: true, attempts: 1, hints: 0 }));
  for (const id of failing) {
    const at = shown.flatMap((x, i) => (x === id ? [i] : []));
    if (id === sess.queue[0] || id === shown[2]) { // early misses: exactly one re-show, >= 5 other cards between
      assert.equal(at.length, 2, `${id} shown ${at}`);
      assert.ok(at[1] - at[0] - 1 >= S.AGAIN_REQUEUE_GAP, `${id} at ${at}`);
    }
    assert.ok(at.length <= 2);
    for (let i = 1; i < shown.length; i++) assert.notEqual(shown[i], shown[i - 1], "immediate repeat");
  }
  // a re-shown card that is missed again does not come back a third time
  const sess2 = S.buildSession({ positions: P, cards: new Map(), now: T0 });
  const c2 = new Map();
  const always = sess2.queue[0];
  const shown2 = play(sess2, c2, (id) => (id === always ? { grade: 1, ok: false, attempts: 0, hints: 0 } : { grade: 3, ok: true, attempts: 1, hints: 0 }));
  assert.equal(shown2.filter((x) => x === always).length, 2);
  // the summary counts the card once, by its first showing
  const sm = S.sessionSummary(sess2);
  assert.equal(sm.missed, 1); assert.equal(sm.clean, 9); assert.equal(sm.misses, 1);
  // and Retry misses builds a session of exactly the missed cards
  assert.deepEqual(S.retrySession(sess2, T0 + H).queue, [always]);
});

test("skip: advances, writes no event, and the card does not come back this session", () => {
  const P = positions(6, 3);
  const cards = new Map();
  const sess = S.buildSession({ positions: P, cards, now: T0 });
  const skipped = sess.queue[0];
  const shown = play(sess, cards, (id) => {
    if (id === skipped) return "skip";
    return { grade: 3, ok: true, attempts: 1, hints: 0 };
  });
  assert.equal(shown.filter((x) => x === skipped).length, 1);
  assert.ok(!cards.has(skipped), "skip must not create SRS state");
  assert.equal(S.sessionSummary(sess).skipped, 1);
  // skipping a card twice / out of turn is refused
  assert.equal(S.commitSkip(sess, skipped), false);
  // Next 10 carries the skipped card over as an exclusion, so the same top card does not come straight back
  const next = S.buildSession({ positions: P, cards, now: T0, exclude: S.carryOver(sess) });
  assert.ok(!next.queue.includes(skipped));
  // ... unless it is all that is left
  const only = S.buildSession({ positions: [P.find((p) => p.id === skipped)], cards, now: T0, exclude: [skipped] });
  assert.deepEqual(only.queue, [skipped]);
});

test("revealed, then marked learnt: newly mastered, not a miss, not retried", () => {
  const P = positions(2, 2);
  const cards = new Map();
  const sess = S.buildSession({ positions: P, cards, now: T0 });
  const first = sess.queue[0];
  play(sess, cards, (id) => (id === first ? { grade: 4, ok: false, attempts: 0, hints: 0 } : { grade: 3, ok: true, attempts: 1, hints: 0 }));
  const sm = S.sessionSummary(sess);
  assert.equal(sm.missed, 0); assert.equal(sm.mastered, 1); assert.equal(sm.learnt, 1); assert.equal(sm.misses, 0);
  assert.deepEqual(S.retrySession(sess, T0 + 1).queue, []);
  assert.ok(cards.get(first).mastered);
});

test("double grade (key repeat, double click, stale screen) records once", () => {
  const P = positions(2, 2);
  const sess = S.buildSession({ positions: P, cards: new Map(), now: T0 });
  const id = S.sessionCurrent(sess, new Map());
  const r = { grade: 3, ok: true, attempts: 1, hints: 0 };
  const a = S.commitGrade(sess, id, r, { now: T0, dev: "d", eid: eid(), card: undefined });
  const b = S.commitGrade(sess, id, r, { now: T0, dev: "d", eid: eid(), card: a.card });
  assert.ok(a); assert.equal(b, null);
  assert.equal(sess.i, 1);
  // a fresh card graded Good once is due in 1 day, not 3 (the old double-press bug)
  assert.equal(a.card.due - T0, D);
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
  assert.ok(!c.mastered); assert.equal(c.due, T0 + D); assert.equal(c.streak, 0);
  const P = [{ id: "a", uuid: "g", priority: 1, fen: "8/8/8/8/8/8/8/K7 w - - 0 1" }];
  assert.deepEqual(S.counts(P, new Map([["a", c]]), T0 + D), { due: 1, fresh: 0, mastered: 0, later: 0, total: 1, nextDue: null });
});

test("mastery: two clean solves >= 20 h apart; too soon does not count; any miss resets", () => {
  const clean = (ts) => grade("a", 3, ts, { ok: true, attempts: 1, hints: 0 });
  // two clean reviews a day apart -> mastered
  let { cards } = S.replay([clean(T0), clean(T0 + 24 * H)]);
  assert.ok(cards.get("a").mastered); assert.equal(cards.get("a").masteredBy, "streak");
  // exactly the threshold counts, just under does not
  assert.ok(S.replay([clean(T0), clean(T0 + S.MASTERY_MIN_GAP_MS)]).cards.get("a").mastered);
  ({ cards } = S.replay([clean(T0), clean(T0 + S.MASTERY_MIN_GAP_MS - 1)]));
  assert.ok(!cards.get("a").mastered); assert.equal(cards.get("a").streak, 1);
  // a miss in between resets the streak
  ({ cards } = S.replay([clean(T0), grade("a", 1, T0 + 22 * H, { ok: false, attempts: 2 }), clean(T0 + 44 * H)]));
  assert.ok(!cards.get("a").mastered); assert.equal(cards.get("a").streak, 1);
  // so do hints, a second attempt, or grading Hard
  for (const bad of [{ hints: 1 }, { attempts: 2 }, { grade: 2 }]) {
    ({ cards } = S.replay([clean(T0), grade("a", bad.grade || 3, T0 + 22 * H, { ok: true, attempts: 1, hints: 0, ...bad }), clean(T0 + 44 * H)]));
    assert.ok(!cards.get("a").mastered, JSON.stringify(bad));
  }
  // retired cards stay out of sessions and due counts
  ({ cards } = S.replay([clean(T0), clean(T0 + 24 * H)]));
  const P = [{ id: "a", uuid: "g", priority: 1, fen: "8/8/8/8/8/8/8/K7 w - - 0 1" }, { id: "b", uuid: "h", priority: 0, fen: "8/8/8/8/8/8/8/1K6 w - - 0 1" }];
  const s = S.buildSession({ positions: P, cards, now: T0 + 30 * D });
  assert.deepEqual(s.queue, ["b"]);
  assert.deepEqual(S.buildSession({ positions: P, cards, now: T0 + 30 * D, includeMastered: true }).queue.sort(), ["a", "b"]);
  // the button label preview knows a clean Good would complete mastery
  const one = S.replay([clean(T0)]).cards.get("a");
  assert.ok(S.previewGrade(one, 3, { ok: true, attempts: 1, hints: 0 }, T0 + D).mastered);
  assert.ok(!S.previewGrade(one, 3, { ok: true, attempts: 1, hints: 1 }, T0 + D).mastered);
});

test("grade suggestion: clean -> Good, hints or 2nd try -> Hard, missed -> Again; Easy never suggested", () => {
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
  const events = [grade("g0:0", 3, T0 - 2 * D), grade("g0:1", 3, T0 - 0.1 * D), ev("g1:0", "learnt", T0 - D), grade("g1:1", 1, T0 - H, { ok: false })];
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

test("Again re-queue: a miss in any slot comes back at most once, with >= 5 other cards between, or not at all", () => {
  for (let slot = 1; slot <= S.SESSION_SIZE; slot++) {
    const P = positions(6, 3);
    const cards = new Map();
    const sess = S.buildSession({ positions: P, cards, now: T0 });
    assert.equal(sess.queue.length, 10);
    const missed = sess.queue[slot - 1];
    const shown = play(sess, cards, (id) => (id === missed ? { grade: 1, ok: false, attempts: 2, hints: 0 } : { grade: 3, ok: true, attempts: 1, hints: 0 }));
    const at = shown.flatMap((x, i) => (x === missed ? [i] : []));
    const left = S.SESSION_SIZE - slot; // cards after the miss
    if (left >= S.AGAIN_REQUEUE_GAP) {
      assert.equal(at.length, 2, `slot ${slot}: re-shown once (${at})`);
      assert.ok(at[1] - at[0] - 1 >= S.AGAIN_REQUEUE_GAP, `slot ${slot}: gap ${at[1] - at[0] - 1}`);
    } else {
      assert.deepEqual(at, [slot - 1], `slot ${slot}: too close to the end, not re-queued`);
      assert.deepEqual(sess.requeued, []);
    }
    assert.equal(S.sessionSummary(sess).misses, 1); // either way "Retry misses" offers it
  }
  // two misses: each re-queued card keeps its gap even when another one is inserted ahead of it
  const P = positions(6, 3);
  const sess = S.buildSession({ positions: P, cards: new Map(), now: T0 });
  const miss = new Set([sess.queue[0], sess.queue[1]]);
  const shown = play(sess, new Map(), (id, n) => (miss.has(id) && n === 1 ? { grade: 1, ok: false, attempts: 2, hints: 0 } : { grade: 3, ok: true, attempts: 1, hints: 0 }));
  for (const id of miss) {
    const at = shown.flatMap((x, i) => (x === id ? [i] : []));
    assert.equal(at.length, 2);
    assert.ok(at[1] - at[0] - 1 >= S.AGAIN_REQUEUE_GAP, `${id} at ${at}`);
  }
});
