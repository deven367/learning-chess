/* Pure study logic for the chess study app: event replay -> spaced-repetition state, the mastery rule, sessions
   (build, interleave, dedupe, record / advance), grade suggestion and the conflict-free merge used by sync.
   No DOM, no storage, no network: app.js and progress.js call into it, and web/tests/*.test.mjs test it under Node. */

// ------------------------------------------------------------------ study presentation and export

const TIME_CLASSES = new Set(["rapid", "blitz", "bullet", "classical", "daily"]);

export function ratingLabel(timeClass, prefix = "current") {
  return [prefix, TIME_CLASSES.has(timeClass) ? timeClass : "", "rating"].filter(Boolean).join(" ");
}

export function parseGameUrl(url) {
  if (typeof url !== "string" || !url.trim()) return null;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed : null;
  } catch { return null; }
}

export function siteLabel(url) {
  const host = parseGameUrl(url)?.hostname.replace(/\.$/, "") ?? "";
  if (host === "lichess.org" || host.endsWith(".lichess.org")) return "Lichess";
  if (host === "chess.com" || host.endsWith(".chess.com")) return "Chess.com";
  return "Original game";
}

export function lichessAnalysisUrl(fen, color) {
  const side = color === "white" || color === "black" ? color : fen.split(" ")[1] === "b" ? "black" : "white";
  return `https://lichess.org/analysis/${fen.replace(/ /g, "_")}?color=${side}`;
}

export const chesscomAnalysisUrl = (fen) => `https://www.chess.com/analysis?fen=${encodeURIComponent(fen)}`;

const movePrefix = (number, black) => `${number}${black ? "..." : "."}`;
export function fenMoveLabel(fen, san = "") {
  const [, turn, , , , number] = fen.split(" ");
  return [movePrefix(number, turn === "b"), san].filter(Boolean).join(" ");
}

const pgnComment = (text) => `{${text.replaceAll("{", "(").replaceAll("}", ")").replace(/\s+/g, " ").trim()}}`;

export function buildStudyPgn({ fen, color, pv_san, best_san, played_san, hints, eval_before, win_prob_loss, classification }) {
  const [, turn, , , , number] = fen.split(" ");
  const engineLine = pv_san?.length ? pv_san : best_san ? [best_san] : [];
  const line = engineLine.length ? engineLine : played_san ? [played_san] : [];
  const idea = hints?.answer?.idea?.trim();
  const pov = color === "black" ? " for Black" : color === "white" ? " for White" : "";
  const note = idea ? `Study this line: ${idea}`
    : eval_before != null ? `Stockfish evaluation${pov}: ${eval_before}` : "Study this position.";
  const moves = [pgnComment(note)];
  const loss = Number.isFinite(win_prob_loss) ? Math.round(win_prob_loss) : 0;
  const playedNote = pgnComment(loss > 0 ? `played in game, -${loss} points of win chance` : "played in game");
  const annotation = { blunder: "??", mistake: "?", inaccuracy: "?!" };
  const sideLine = played_san && played_san !== line[0];
  for (const [i, san] of line.entries()) {
    const ply = i + (turn === "b" ? 1 : 0);
    const black = ply % 2 === 1;
    // Repeat Black's move number when a variation/comment intervenes after White's move.
    if (!black || i === 0 || (i === 1 && played_san)) moves.push(movePrefix(Number(number) + Math.floor(ply / 2), black));
    moves.push(san);
    if (i === 0 && played_san) {
      moves.push(sideLine
        ? `(${fenMoveLabel(fen, played_san)}${Object.hasOwn(annotation, classification) ? annotation[classification] : ""} ${playedNote})`
        : playedNote);
    }
  }
  return [
    '[Event "Unblunder study"]', '[Site "?"]', '[Date "????.??.??"]', '[Round "?"]',
    '[White "?"]', '[Black "?"]', '[Result "*"]', '[SetUp "1"]', `[FEN "${fen}"]`, "",
    [...moves, "*"].join(" "), "",
  ].join("\n");
}

// ------------------------------------------------------------------ tunables (change the rules here)

export const DAY = 86400e3;
export const HOUR = 3600e3;
/** A clean solve MASTERS a card (retired, never scheduled again) unless the card was missed less than this long before
    (solving what you were shown a moment ago proves little): then it is scheduled, and a later clean solve retires it. */
export const MASTERY_MIN_GAP_MS = 20 * HOUR;
/** Cards per trainer session. */
export const SESSION_SIZE = 10;
/** A missed card is due again after this long: the next day's session, not the same sitting. */
export const AGAIN_WAIT_MS = 20 * HOUR;
/** After a clean first-try solve the trainer moves on by itself after this long. */
export const AUTO_ADVANCE_MS = 1800;
/** Shape of the stored session; a session of another version is discarded on load (the event log is separate). */
export const SESSION_VERSION = 2;
/** An unfinished session is resumed only within this long of its last action (and only on the same local day). */
export const SESSION_IDLE_TTL_MS = 1 * HOUR;
/** A skipped card stays out of new sessions for this long. */
export const SKIP_TTL_MS = 24 * HOUR;
/** A finished session's summary is shown on return for this long; after that the trainer starts a new session. */
export const SUMMARY_TTL_MS = 1 * HOUR;
export const EVENT_KINDS = ["grade", "learnt", "unretire", "import"];

// ------------------------------------------------------------------ small helpers

/** Board identity: piece placement, side to move, castling, en passant (move counters ignored). */
export const fenKey = (fen) => String(fen).split(" ").slice(0, 4).join(" ");

/** Local calendar day (YYYY-MM-DD) of a millisecond timestamp, in the runtime's time zone. */
export function localDay(ts) {
  const d = new Date(ts);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/** Random hex id; works in insecure contexts too (crypto.randomUUID needs https or localhost). */
export function randomId(bytes = 16, rng = globalThis.crypto) {
  const a = new Uint8Array(bytes);
  rng.getRandomValues(a);
  return [...a].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** Human interval: "10 min", "3 h", "4 d". */
export function fmtWait(ms) {
  // pick the unit after rounding, so a moment under a day reads "1 d", not "24 h"
  if (Math.round(ms / 60e3) < 60) return `${Math.max(1, Math.round(ms / 60e3))} min`;
  if (Math.round(ms / HOUR) < 24) return `${Math.round(ms / HOUR)} h`;
  return `${Math.round(ms / DAY)} d`;
}

// ------------------------------------------------------------------ duplicates: one card per board

/**
 * Positions whose boards are identical (same first four FEN fields) are one card. The canonical one is the first in
 * priority order (ties: smaller id); every other id in the group maps to it. Returns Map(id -> canonical id).
 */
export function canonicalMap(positions) {
  const order = [...positions].sort((a, b) => (b.priority ?? 0) - (a.priority ?? 0) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  const byKey = new Map(), map = new Map();
  for (const p of order) {
    const k = fenKey(p.fen);
    if (!byKey.has(k)) byKey.set(k, p.id);
    map.set(p.id, byKey.get(k));
  }
  return map;
}

// ------------------------------------------------------------------ events

/** Build a well-formed event. Only the fields the server accepts are kept. */
export function makeEvent({ id, kind, grade = null, attempts = 0, hints = 0, ok = false, ts, dev, eid, state }) {
  const ev = { eid, id, kind, grade: kind === "grade" ? grade : null, attempts, hints, ok: !!ok, ts, dev };
  if (kind === "import") ev.state = state;
  return ev;
}

const evOrder = (a, b) => a.ts - b.ts || (a.eid < b.eid ? -1 : a.eid > b.eid ? 1 : 0);

/** Set union by eid (first copy wins), sorted by (ts, eid). Order-independent and idempotent. */
export function mergeEvents(...lists) {
  const by = new Map();
  for (const list of lists) for (const ev of list || []) if (ev && ev.eid && !by.has(ev.eid)) by.set(ev.eid, ev);
  return [...by.values()].sort(evOrder);
}

// ------------------------------------------------------------------ replay: events -> card state

export function newCard() {
  return { ease: 2.5, ivl: 0, reps: 0, lapses: 0, due: null, last: null, n: 0, lastMiss: null,
           mastered: false, masteredAt: null, masteredBy: null };
}

/** Correct on the first attempt, no hints, and graded Good or Easy. */
export const isClean = (ev) => ev.kind === "grade" && !!ev.ok && ev.attempts === 1 && ev.hints === 0 && ev.grade >= 3;

/** SM-2 style schedule step for grades 1-3 (4 retires the card). Returns the new card and the wait in ms. */
function schedule(c, g) {
  if (g === 1) {
    c.lapses++; c.reps = 0; c.ivl = 0; c.ease = Math.max(1.3, c.ease - 0.2);
    return AGAIN_WAIT_MS;
  }
  if (g === 2) { c.ivl = Math.max(1, c.ivl * 1.2); c.ease = Math.max(1.3, c.ease - 0.15); }
  else if (g === 3) c.ivl = c.reps === 0 ? 1 : c.reps === 1 ? 3 : c.ivl * c.ease;
  else { c.ivl = c.reps === 0 ? 3 : c.ivl * c.ease * 1.3; c.ease += 0.15; }
  c.reps++;
  return c.ivl * DAY;
}

/** Apply one event to a card (pure: returns a new object). */
export function applyEvent(card, ev) {
  const c = card ? { ...card } : newCard();
  const master = (by) => { if (!c.mastered) { c.mastered = true; c.masteredAt = ev.ts; c.masteredBy = by; } };
  switch (ev.kind) {
    case "import": { // legacy localStorage card, carried over as-is
      const s = ev.state || {};
      for (const k of ["ease", "ivl", "reps", "lapses"]) if (typeof s[k] === "number") c[k] = s[k];
      c.due = typeof s.due === "number" ? s.due : ev.ts;
      c.last = ev.ts; c.n++;
      break;
    }
    case "grade": {
      const g = ev.grade;
      c.due = ev.ts + schedule(c, g);
      c.last = ev.ts; c.n++;
      if (g === 4) { master("learnt"); break; }
      if (g === 1) {
        c.lastMiss = ev.ts;
        c.mastered = false; c.masteredAt = null; c.masteredBy = null; // a missed card is no longer retired
      } else if (isClean(ev) && !(c.lastMiss != null && ev.ts - c.lastMiss < MASTERY_MIN_GAP_MS)) master("clean");
      break;
    }
    case "learnt":
      master("learnt");
      break;
    case "unretire":
      c.mastered = false; c.masteredAt = null; c.masteredBy = null;
      c.due = ev.ts;
      break;
    default:
      return card; // unknown kinds are ignored
  }
  return c;
}

/**
 * Replay a log. Events are de-duplicated by eid and applied in (ts, eid) order; ids go through `canon`, so events
 * recorded on either copy of a duplicated board drive the same card.
 * Returns { cards: Map(canonical id -> card), days: Map(local day -> reviews) }.
 */
export function replay(events, canon = (id) => id) {
  const cards = new Map(), days = new Map();
  for (const ev of mergeEvents(events)) {
    const id = canon(ev.id) ?? ev.id;
    const next = applyEvent(cards.get(id), ev);
    if (next) cards.set(id, next);
    if (ev.kind === "grade") { const d = localDay(ev.ts); days.set(d, (days.get(d) || 0) + 1); }
  }
  return { cards, days };
}

// ------------------------------------------------------------------ grading

/** Clean first-try solve -> Good (3); solved with hints or on the 2nd attempt -> Hard (2); revealed/failed -> Again (1).
    Retiring a card by hand is a separate `learnt` event. (Old logs also hold grade 4, "easy": it retires too.) */
export function suggestGrade({ ok, attempts, hints }) {
  if (!ok) return 1;
  return attempts === 1 && hints === 0 ? 3 : 2;
}

/** Session outcome of one attempt. */
export const outcomeOf = ({ ok, attempts, hints }) => (!ok ? "missed" : attempts === 1 && hints === 0 ? "clean" : "hints");

/**
 * What a reveal does. record: log a grade - only when the user revealed the card; a deep link that opens on the answer
 * (?reveal=1, ?move=) logs nothing. autoAdvance: move on by itself - only in the trainer, after a clean first-try solve
 * that was logged, never on an immediate retry.
 */
export function revealPlan({ user, train, retry, ok, attempts, hints }) {
  return { record: !!user, autoAdvance: !!user && !!train && !retry && outcomeOf({ ok, attempts, hints }) === "clean" };
}

/** "Solved (1st try) · retired", "Solved on 2nd try · due in 1 d", "Missed · due in 20 h": the result just logged and
    where the card stands now. */
export function logLine({ ok, attempts, hints }, card, now) {
  const what = !ok ? (attempts ? "Missed" : "Revealed") : attempts > 1 ? "Solved on 2nd try" : hints ? "Solved" : "Solved (1st try)";
  const used = hints ? ` with ${hints} hint${hints === 1 ? "" : "s"}` : "";
  const state = card?.mastered ? "retired" : card?.due == null ? "" : card.due <= now ? "due now" : `due in ${fmtWait(card.due - now)}`;
  return [what + used, state].filter(Boolean).join(" · ");
}

// ------------------------------------------------------------------ counts (dashboard and trainer use the same function)

/**
 * Classify positions: due (scheduled and due now), fresh (never reviewed), mastered (retired), later (scheduled, not
 * due yet). Duplicate boards are counted once (pass the canonical positions).
 */
export function counts(positions, cards, now) {
  const out = { due: 0, fresh: 0, mastered: 0, later: 0, total: positions.length, nextDue: null };
  for (const p of positions) {
    const c = cards.get(p.id);
    if (c && c.mastered) out.mastered++;
    else if (!c || c.due == null) out.fresh++;
    else if (c.due <= now) out.due++;
    else { out.later++; if (out.nextDue == null || c.due < out.nextDue) out.nextDue = c.due; }
  }
  return out;
}

// ------------------------------------------------------------------ sessions

/** Reorder so no two neighbours share a game when that is avoidable; otherwise keep the given order. */
export function interleave(items, gameOf = (p) => p.uuid) {
  const rest = [...items], out = [];
  let prev = null;
  while (rest.length) {
    const n = rest.length, cnt = new Map();
    for (const p of rest) cnt.set(gameOf(p), (cnt.get(gameOf(p)) || 0) + 1);
    // a game holding more than half of what is left must take this slot, or it will be forced next to itself later
    let i = rest.findIndex((p) => gameOf(p) !== prev && 2 * cnt.get(gameOf(p)) > n);
    if (i < 0) i = rest.findIndex((p) => gameOf(p) !== prev);
    if (i < 0) i = 0;
    const [p] = rest.splice(i, 1);
    out.push(p); prev = gameOf(p);
  }
  return out;
}

/** The positions a session may draw from, as {due, fresh, mast}; `exclude` drops ids (skipped cards). */
function eligible({ positions, cards, now, includeMastered = false, exclude = [] }) {
  const ex = new Set(exclude), due = [], fresh = [], mast = [];
  for (const p of positions) {
    if (ex.has(p.id)) continue;
    const c = cards.get(p.id);
    if (c && c.mastered) { if (includeMastered) mast.push(p); }
    else if (!c || c.due == null) fresh.push(p);
    else if (c.due <= now) due.push(p);
  }
  return { due, fresh, mast };
}

/** How many cards a new session could draw from (same arguments as buildSession). */
export function available(opts) {
  const { due, fresh, mast } = eligible(opts);
  return due.length + fresh.length + mast.length;
}

const newSession = (fields, now) => ({ v: SESSION_VERSION, created: now, updated: now, i: 0, results: {}, skipped: [], elsewhere: [],
  done: fields.queue.length === 0, finishedAt: fields.queue.length ? null : now, retry: false, pinned: null, retrying: null, answered: null, ...fields });

/**
 * A new session from the (filtered, canonical) positions: due reviews first (oldest due first), then never-seen cards
 * by priority, then - only with includeMastered - retired cards (least recently seen first). Cards not yet due are
 * never pulled forward. Identical boards appear once. `exclude` drops ids (skipped cards), even when that leaves
 * nothing: the session is then empty and the trainer says why. `first` puts one id (a deep link) at the front.
 */
export function buildSession({ positions, cards, now, size = SESSION_SIZE, includeMastered = false, exclude = [], sig = "", first = null }) {
  const { due, fresh, mast } = eligible({ positions, cards, now, includeMastered, exclude });
  due.sort((a, b) => cards.get(a.id).due - cards.get(b.id).due || (b.priority ?? 0) - (a.priority ?? 0));
  fresh.sort((a, b) => (b.priority ?? 0) - (a.priority ?? 0) || (a.id < b.id ? -1 : 1));
  mast.sort((a, b) => (cards.get(a.id).last ?? 0) - (cards.get(b.id).last ?? 0));
  const seen = new Set(), chosen = [];
  const firstPos = first ? positions.find((p) => p.id === first) : null;
  if (firstPos) seen.add(fenKey(firstPos.fen));
  for (const p of [...due, ...fresh, ...mast]) {
    if (chosen.length >= size - (first ? 1 : 0)) break;
    const k = fenKey(p.fen);
    if (p.id === first || seen.has(k)) continue;
    seen.add(k); chosen.push(p);
  }
  const queue = interleave(chosen).map((p) => p.id);
  if (first) queue.unshift(first);
  return newSession({ sig, queue, pinned: first }, now);
}

/** Cards whose final outcome in the session was a miss: not those solved on a retry, marked learnt, or retired since. */
export const sessionMisses = (sess, cards = new Map()) =>
  Object.keys(sess.results).filter((id) => sess.results[id].last === "missed" && !sess.results[id].mastered && !cards.get(id)?.mastered);

/** A session over the cards missed in `prev` (explicit user request, so due dates are ignored). */
export function retrySession(prev, now, cards) {
  const missed = new Set(sessionMisses(prev, cards));
  return newSession({ sig: prev.sig, queue: [...new Set(prev.queue)].filter((id) => missed.has(id)), retry: true }, now);
}

/** Is `x` a stored session this version can resume? Anything else (an older version, damage) is replaced by a new one. */
export const isSession = (x) => !!x && x.v === SESSION_VERSION && typeof x.sig === "string" && Array.isArray(x.queue) &&
  x.queue.every((id) => typeof id === "string") && Number.isInteger(x.i) && x.i >= 0 && Number.isFinite(x.created) &&
  !!x.results && typeof x.results === "object" && ["skipped", "elsewhere"].every((k) => Array.isArray(x[k]));

/** Too old to resume? A finished one after its summary's time; an unfinished one after an idle hour or on a new local
    day; an empty one always (there is nothing to resume, and something may be due by now). */
export function sessionExpired(sess, now) {
  if (!sess.queue.length) return true;
  if (sess.done) return now - (sess.finishedAt || 0) > SUMMARY_TTL_MS;
  const last = sess.updated || sess.created;
  return now - last > SESSION_IDLE_TTL_MS || localDay(last) !== localDay(now);
}

const isCurrent = (sess, id) => !sess.done && sess.i < sess.queue.length && sess.queue[sess.i] === id;

/** The logged answer of the card on screen (set by commitReveal, cleared when the session moves on), or null. */
export function answered(sess, id = sess.queue[sess.i]) {
  const a = sess.answered;
  return a && a.i === sess.i && a.id === id && isCurrent(sess, id) ? a : null;
}

/** The retry in progress for the card on screen (set by commitRetry, cleared when the session moves on), or null. */
export function retrying(sess, id = sess.queue[sess.i]) {
  const r = sess.retrying;
  return r && r.i === sess.i && r.id === id && isCurrent(sess, id) ? r : null;
}

function leave(sess) {
  if (sess.pinned === sess.queue[sess.i]) sess.pinned = null;
  sess.i++; sess.answered = null; sess.retrying = null;
}

/** A session picked up again (reload, back from another view): a card answered before leaving is done, move past it. */
export function resumeSession(sess) {
  if (answered(sess)) leave(sess);
  return sess;
}

/**
 * The card to show now, or null when the session is over. Moves past a card that was already answered here, and past
 * cards that no longer need a review: retired (unless includeMastered), or scheduled for later. That is judged by the
 * card's state, not by when it was reviewed, so progress synced in late or from a device with a wrong clock counts too.
 * Shown whatever its schedule: a deep-linked card, the card being retried, and every card of a "Retry misses" session
 * (unless retired). Cards passed over this way are listed in sess.elsewhere.
 */
export function sessionCurrent(sess, cards, { includeMastered = false, now = Date.now() } = {}) {
  resumeSession(sess);
  while (sess.i < sess.queue.length) {
    const id = sess.queue[sess.i], c = cards.get(id);
    if (retrying(sess, id) || id === sess.pinned) return id;
    const unwanted = c && (c.mastered ? !includeMastered : !sess.retry && c.due != null && c.due > now);
    if (!unwanted) return id;
    if (!sess.results[id] && !sess.elsewhere.includes(id)) sess.elsewhere.push(id);
    leave(sess);
  }
  if (!sess.done) { sess.done = true; sess.finishedAt = now; }
  return null;
}

/** sessionCurrent without moving the session: which card would be shown now? */
export const peekCurrent = (sess, cards, opts) => sessionCurrent(structuredClone(sess), cards, opts);

/**
 * The answer of the card on screen was revealed: one grade event (suggestGrade), recorded now. The card stays current,
 * so its answer stays on screen; commitAdvance moves on. During an immediate retry nothing is logged (the miss already
 * is): only the session's own result changes. Returns { event, card, mastered } (the caller stores the event first,
 * then the session), or null if `id` is not the current card or is answered already, so a stale screen or a second tab
 * logs nothing.
 */
export function commitReveal(sess, id, r, { now, dev, eid, card }) {
  if (!isCurrent(sess, id) || answered(sess, id)) return null;
  const rt = retrying(sess, id), grade = rt ? 1 : suggestGrade(r), outcome = outcomeOf(r), prev = sess.results[id];
  const event = rt ? null : makeEvent({ id, kind: "grade", grade, attempts: r.attempts, hints: r.hints, ok: r.ok, ts: now, dev, eid });
  const after = event ? applyEvent(card, event) : card;
  const mastered = !!event && after.mastered && !(card && card.mastered);
  sess.results[id] = prev ? { ...prev, last: outcome, mastered: prev.mastered || mastered } : { first: outcome, last: outcome, mastered };
  sess.answered = { id, i: sess.i, eid: event ? eid : null, grade, ok: r.ok, attempts: r.attempts, hints: r.hints };
  if (sess.pinned === id) sess.pinned = null;
  sess.updated = now;
  return { event, card: after, mastered };
}

/** Move on from the card on screen. Never an event: its answer was logged at the reveal. False if `id` is not current. */
export function commitAdvance(sess, id, { now }) {
  if (!isCurrent(sess, id)) return false;
  leave(sess); sess.updated = now;
  return true;
}

/** May a pending auto-advance still fire? Only if the session is the same one, still on the same logged answer. */
export const canAutoAdvance = (sess, { created, i, id, eid }) =>
  sess.created === created && sess.i === i && answered(sess, id)?.eid === eid;

/**
 * Retry now: put the SAME card back for another try; the session does not advance. A miss is already logged, so
 * nothing is added; after a solve this says "I did not really know it" and logs one Again. Retrying again, or retrying
 * an answer that was only opened from a link, logs nothing. Returns { event, card }, or null if `id` is not current.
 */
export function commitRetry(sess, id, { now, dev, eid, card }) {
  if (!isCurrent(sess, id)) return null;
  const rt = retrying(sess, id), a = answered(sess, id);
  let event = null;
  if (rt) rt.n++;
  else {
    if (a) {
      if (a.grade !== 1) event = makeEvent({ id, kind: "grade", grade: 1, attempts: a.attempts, hints: a.hints, ok: a.ok, ts: now, dev, eid });
      sess.results[id] = { ...sess.results[id], first: "missed", last: "missed", mastered: false, retried: true };
    }
    sess.retrying = { id, i: sess.i, n: 1, logged: !!a };
  }
  sess.answered = null; sess.updated = now;
  return { event, card: event ? applyEvent(card, event) : card };
}

/** Mark learnt: one `learnt` event retires the card, and the session moves on. Not a miss any more, unless it was also
    retried. Null if `id` is not current or the card is retired already. */
export function commitLearnt(sess, id, { now, dev, eid, card }) {
  if (!isCurrent(sess, id) || (card && card.mastered)) return null;
  const a = answered(sess, id), prev = sess.results[id];
  const event = makeEvent({ id, kind: "learnt", attempts: a?.attempts, hints: a?.hints, ok: a?.ok, ts: now, dev, eid });
  const soften = (x) => (x === "missed" ? "learnt" : x);
  sess.results[id] = prev ? { ...prev, first: prev.retried ? prev.first : soften(prev.first), last: soften(prev.last), mastered: true }
                          : { first: "learnt", last: "learnt", mastered: true };
  leave(sess); sess.updated = now;
  return { event, card: applyEvent(card, event), mastered: true };
}

/** Skip the current card: no event, and it is gone for the rest of the session. False if `id` is not current or is
    answered already. The caller also remembers the skip for later sessions (activeSkips). */
export function commitSkip(sess, id, { now }) {
  if (!isCurrent(sess, id) || answered(sess, id)) return false;
  sess.results[id] = { first: "skipped", ...sess.results[id], last: "skipped" };
  if (!sess.skipped.includes(id)) sess.skipped.push(id);
  leave(sess); sess.updated = now;
  return true;
}

/** The skips still in force, from the stored { id: time skipped } (anything malformed or expired is dropped). */
export function activeSkips(stored, now) {
  if (!stored || typeof stored !== "object" || Array.isArray(stored)) return {};
  return Object.fromEntries(Object.entries(stored).filter(([, ts]) => Number.isFinite(ts) && ts <= now && now - ts < SKIP_TTL_MS));
}

/** End-of-session numbers, one per card (its first showing counts). `cards`: current state, for the misses left. */
export function sessionSummary(sess, cards) {
  const s = { clean: 0, hints: 0, missed: 0, skipped: 0, learnt: 0, mastered: 0, elsewhere: sess.elsewhere.length, retriedNow: 0 };
  for (const r of Object.values(sess.results)) {
    if (["clean", "hints", "missed", "skipped", "learnt"].includes(r.first)) s[r.first]++; // learnt: missed, then marked learnt
    if (r.mastered) s.mastered++;
    if (r.retried) s.retriedNow++; // retried on the spot (still counted as missed)
  }
  s.misses = sessionMisses(sess, cards).length;
  return s;
}

/** "3 / 10": the card on screen and the session length. */
export const sessionProgress = (sess) => ({ at: Math.min(sess.i + 1, sess.queue.length), of: sess.queue.length });

// ------------------------------------------------------------------ legacy migration (pre-sync localStorage)

/**
 * The old app kept SM-2 cards in localStorage `cl.srs` ({id: {ease, ivl, reps, lapses, due, last}}) and a UTC
 * daily count in `cl.log`. Each card becomes one `import` event at its last review time carrying its state, with a
 * deterministic eid so a repeated migration on the same browser cannot duplicate it. (Per-day counts beyond one
 * review per card are not recoverable from the old format and are dropped.)
 */
export function migrateLegacy(srs, dev) {
  const out = [];
  for (const [id, c] of Object.entries(srs || {})) {
    if (!c || typeof c !== "object") continue;
    const ts = Number.isFinite(c.last) ? c.last : Number.isFinite(c.due) ? c.due : null;
    if (ts == null) continue;
    const state = {};
    for (const k of ["ease", "ivl", "reps", "lapses", "due"]) if (Number.isFinite(c[k])) state[k] = c[k];
    out.push(makeEvent({ id, kind: "import", ts: Math.round(ts), dev, eid: `legacy:${dev}:${id}`, state }));
  }
  return out;
}

// ------------------------------------------------------------------ server-side schema (mirrored in unblunder/web.py)

const EID_RE = /^[A-Za-z0-9:._-]{1,128}$/;
export const EVENT_KEYS = ["eid", "id", "kind", "grade", "attempts", "hints", "ok", "ts", "dev", "state"];
export const STATE_KEYS = ["ease", "ivl", "reps", "lapses", "due"];
/** Oldest accepted event time (the app did not exist before), and how far past "now" a timestamp may be. */
export const TS_MIN = Date.UTC(2020, 0, 1);
export const TS_MAX_AHEAD_MS = DAY;

/**
 * Why `ev` is not a well-formed event, or null if it is: the same checks the server makes (check_event in
 * unblunder/web.py), so the client can avoid pushing events the server would refuse. `now` bounds the timestamp
 * (`{ now: Infinity }` checks the shape only, e.g. for events already stored). An options object, so that
 * `list.filter(validEvent)` cannot pass an array index as the time.
 */
export function eventError(ev, { now = Date.now() } = {}) {
  if (!ev || typeof ev !== "object" || Array.isArray(ev)) return "event is not an object";
  const extra = Object.keys(ev).filter((k) => !EVENT_KEYS.includes(k));
  if (extra.length) return `unknown fields ${extra.slice(0, 5).join(", ").slice(0, 120)}`;
  if (typeof ev.eid !== "string" || !EID_RE.test(ev.eid)) return "bad eid";
  if (typeof ev.id !== "string" || !ev.id || ev.id.length > 128) return "bad id";
  if (!EVENT_KINDS.includes(ev.kind)) return "bad kind";
  if (ev.kind === "grade" ? !(Number.isInteger(ev.grade) && ev.grade >= 1 && ev.grade <= 4) : ev.grade != null) return "bad grade";
  for (const k of ["attempts", "hints"]) if (!Number.isInteger(ev[k]) || ev[k] < 0 || ev[k] > 20) return `bad ${k}`;
  if (typeof ev.ok !== "boolean") return "bad ok";
  if (!Number.isInteger(ev.ts) || ev.ts < TS_MIN) return "bad ts";
  if (ev.ts > now + TS_MAX_AHEAD_MS) return "ts in the future";
  if (typeof ev.dev !== "string" || !EID_RE.test(ev.dev)) return "bad dev";
  if ("state" in ev) {
    const st = ev.state;
    if (ev.kind !== "import" || !st || typeof st !== "object" || Array.isArray(st) || Object.keys(st).some((k) => !STATE_KEYS.includes(k))) return "bad state";
    if (!Object.values(st).every((v) => typeof v === "number" && Number.isFinite(v))) return "bad state value";
  }
  return null;
}
export const validEvent = (ev, opts) => eventError(ev, opts) === null;

// ------------------------------------------------------------------ board: play one move on a FEN (for display)

const FILES = "abcdefgh";
/** FEN piece placement -> { "e4": "P", ... } (upper case white, lower case black). */
function placement(fen) {
  const pos = {};
  String(fen).split(" ")[0].split("/").forEach((row, i) => {
    let f = 0;
    for (const ch of row) {
      if (ch >= "1" && ch <= "8") f += +ch;
      else { pos[FILES[f] + (8 - i)] = ch; f++; }
    }
  });
  return pos;
}
function placementFen(pos) {
  const rows = [];
  for (let r = 8; r >= 1; r--) {
    let row = "", gap = 0;
    for (const f of FILES) {
      const p = pos[f + r];
      if (!p) { gap++; continue; }
      if (gap) { row += gap; gap = 0; }
      row += p;
    }
    rows.push(gap ? row + gap : row);
  }
  return rows.join("/");
}
/**
 * The FEN after playing `uci` (e.g. "e2e4", "e1g1", "e7e8n") on `fen`. Trusts the move to be legal (the bundle's
 * `legal` map): handles captures, castling (rook move + rights), en passant, promotion (incl. under-promotion),
 * side to move, the move counters and the en passant square, written like python-chess's `board.fen()`: only when an
 * enemy pawn stands beside the pushed pawn (a pin that makes that capture illegal is not checked; display only).
 */
export function applyUci(fen, uci) {
  const [, turn = "w", castling = "-", , half = "0", full = "1"] = String(fen).split(" ");
  const pos = placement(fen), from = uci.slice(0, 2), to = uci.slice(2, 4), p = pos[from];
  if (!p) throw new Error(`applyUci: no piece on ${from} in ${fen}`);
  const white = p === p.toUpperCase(), kind = p.toUpperCase();
  const capture = !!pos[to] || (kind === "P" && from[0] !== to[0]);
  let ep = "-";
  delete pos[from];
  if (kind === "P" && from[0] !== to[0] && !pos[to]) delete pos[to[0] + from[1]]; // en passant: the pawn beside us
  if (kind === "K" && Math.abs(FILES.indexOf(to[0]) - FILES.indexOf(from[0])) === 2) { // castling: move the rook too
    const r = from[1], kingSide = to[0] === "g";
    const rf = (kingSide ? "h" : "a") + r, rt = (kingSide ? "f" : "d") + r;
    pos[rt] = pos[rf]; delete pos[rf];
  }
  if (kind === "P" && Math.abs(+to[1] - +from[1]) === 2) { // like python-chess's fen(): only if an enemy pawn can take
    const enemy = white ? "p" : "P", f = FILES.indexOf(to[0]);
    if ([f - 1, f + 1].some((x) => x >= 0 && x < 8 && pos[FILES[x] + to[1]] === enemy)) ep = from[0] + (+from[1] + +to[1]) / 2;
  }
  pos[to] = kind === "P" && uci.length > 4 ? (white ? uci[4].toUpperCase() : uci[4].toLowerCase()) : p;
  // castling rights: lost when the king moves, or a rook leaves / is captured on its home square
  let rights = castling === "-" ? "" : castling;
  const drop = (chars) => { for (const c of chars) rights = rights.replace(c, ""); };
  if (kind === "K") drop(white ? "KQ" : "kq");
  for (const sq of [from, to]) drop({ h1: "K", a1: "Q", h8: "k", a8: "q" }[sq] || "");
  return [placementFen(pos), turn === "w" ? "b" : "w", rights || "-", ep,
    kind === "P" || capture ? 0 : +half + 1, turn === "b" ? +full + 1 : +full].join(" ");
}
