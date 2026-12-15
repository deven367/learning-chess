/* Chess study app: dashboard, find-the-move trainer with spaced repetition, positions explorer, game viewer.
   Vanilla JS ES modules, no dependencies. Data comes from data/*.json written by `unblunder web build`.
   Study rules (scheduling, mastery, sessions) live in study.js; the synced progress log in progress.js. */

import * as S from "./study.js";
import { Progress, KEYS } from "./progress.js";

// ------------------------------------------------------------------ utilities

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const pct = (x) => (x == null ? "–" : `${Math.round(x)}%`);
const ratio = (a, b) => (b ? `${Math.round((100 * a) / b)}%` : "–");
const clock = (s) => (s == null ? "–" : `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`);
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : "");
const gameHash = (uuid) => `#/game/${encodeURIComponent(uuid)}`;
function originalGameLink(url) {
  if (!S.parseGameUrl(url)) return "";
  return `<a href="${esc(url)}" target="_blank" rel="noopener">${S.siteLabel(url)} ↗</a>`;
}
const COPY_PGN = "Copy PGN (with line)";
function analysisHandoff(fen, color) {
  return `<div class="boardbar small">
    <a href="${esc(S.lichessAnalysisUrl(fen, color))}" target="_blank" rel="noopener">Analyze on Lichess ↗</a>
    <a href="${esc(S.chesscomAnalysisUrl(fen))}" target="_blank" rel="noopener">Analyze on Chess.com ↗</a>
    <button class="mini" data-a="copy-pgn">${COPY_PGN}</button>
  </div><textarea class="pgn-copy" aria-label="Study PGN" rows="4" readonly hidden></textarea>`;
}
async function copyStudyPgn(button, position) {
  const pgn = S.buildStudyPgn(position);
  let copied = false;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(pgn);
      copied = true;
    }
  } catch { /* try copying the selected text below */ }
  if (!button.isConnected) return;
  const field = button.parentElement.nextElementSibling;
  if (!copied) {
    field.value = pgn;
    field.hidden = false;
    field.focus();
    field.select();
    field.setSelectionRange(0, field.value.length);
    try { copied = document.execCommand("copy"); } catch { /* leave the selected PGN available for manual copying */ }
  }
  if (copied) {
    field.hidden = true;
    if (document.activeElement === field || document.activeElement === button) document.activeElement.blur();
    if (button.textContent === "Copied!") return;
    button.textContent = "Copied!";
    setTimeout(() => { button.textContent = COPY_PGN; }, 1400);
  }
}
const TAG_LABEL = {
  hung_piece: "hung piece", allowed_tactic: "allowed tactic", missed_tactic: "missed tactic", missed_mate: "missed mate",
  allowed_mate: "allowed mate", time_trouble: "time trouble", hasty: "hasty",
};
const tagLabel = (t) => TAG_LABEL[t] || t;
// index: data/index.json; canon: id -> canonical id (identical boards are one card); uniq: canonical positions only
const DATA = { index: null, games: null, cache: new Map(), canon: new Map(), byId: new Map(), uniq: [] };

async function getJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
  return r.json();
}
async function getGame(uuid) {
  if (!DATA.cache.has(uuid)) {
    const p = getJSON(`data/games/${encodeURIComponent(uuid)}.json`);
    DATA.cache.set(uuid, p);
    p.catch(() => DATA.cache.delete(uuid)); // a failed load is retried next time
  }
  return DATA.cache.get(uuid);
}
async function getGameList() {
  if (!DATA.games) DATA.games = await getJSON("data/games.json");
  return DATA.games;
}
const store = {
  get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (err) { console.warn("localStorage:", err); } },
};

// ------------------------------------------------------------------ study progress (event log, synced via the server)

const PROG = new Progress({
  storage: {
    getItem: (key) => localStorage.getItem(key),
    setItem: (key, value) => localStorage.setItem(key, value),
    removeItem: (key) => localStorage.removeItem(key),
  },
  fetch: (...a) => fetch(...a),
  canon: (id) => DATA.canon.get(id) ?? id, known: (id) => DATA.canon.has(id),
});
const canon = (id) => DATA.canon.get(id) ?? id;
const MASTERY_HELP = `A position is mastered (retired: never scheduled again) when you solve it cleanly (right on the first try, ` +
  `no hints), or press 4 · Mark learnt. A clean solve within ${S.MASTERY_MIN_GAP_MS / S.HOUR} h of a miss is only scheduled; ` +
  `the next clean one retires it. Missing a retired position puts it back. Un-retire it from Positions.`;

// ------------------------------------------------------------------ board (own SVG; piece art from python-chess)

const FILES = "abcdefgh";
function parseFen(fen) {
  const pos = {}; const rows = fen.split(" ")[0].split("/");
  rows.forEach((row, i) => {
    let f = 0;
    for (const ch of row) {
      if (/\d/.test(ch)) f += +ch;
      else { pos[FILES[f] + (8 - i)] = (ch === ch.toUpperCase() ? "w" : "b") + ch.toUpperCase(); f++; }
    }
  });
  return pos;
}
const sideToMove = (fen) => (fen.split(" ")[1] === "b" ? "black" : "white");

function installPieces(pieces) {
  const defs = Object.entries(pieces).map(([k, svg]) => {
    const inner = svg.slice(svg.indexOf(">") + 1, svg.lastIndexOf("</svg>")).replace(/\sid="[^"]*"/g, "");
    return `<symbol id="pc-${k}" viewBox="0 0 45 45">${inner}</symbol>`;
  }).join("");
  const holder = document.createElement("div");
  holder.style.cssText = "position:absolute;width:0;height:0;overflow:hidden";
  holder.innerHTML = `<svg xmlns="http://www.w3.org/2000/svg" width="0" height="0"><defs>${defs}</defs></svg>`;
  document.body.prepend(holder);
}

class Board {
  constructor(el, orientation = "white") {
    this.el = el; this.orientation = orientation; this.s = { fen: "8/8/8/8/8/8/8/8 w - - 0 1", arrows: [] };
    this.legal = null; this.onMove = null; this.sel = null; this.drag = null;
    el.addEventListener("pointerdown", (e) => this.down(e));
    el.addEventListener("pointermove", (e) => this.move(e));
    el.addEventListener("pointerup", (e) => this.up(e));
    el.addEventListener("pointercancel", () => { this.drag = null; this.draw(); });
    el.addEventListener("contextmenu", (e) => { if (this.legal) e.preventDefault(); }); // long-press on a phone
  }
  xy(sq) {
    const f = FILES.indexOf(sq[0]), r = +sq[1] - 1;
    return this.orientation === "white" ? [f * 100, (7 - r) * 100] : [(7 - f) * 100, r * 100];
  }
  sqAt(e) {
    const b = this.el.getBoundingClientRect();
    let c = Math.floor(((e.clientX - b.left) / b.width) * 8), r = Math.floor(((e.clientY - b.top) / b.height) * 8);
    if (c < 0 || c > 7 || r < 0 || r > 7) return null;
    return this.orientation === "white" ? FILES[c] + (8 - r) : FILES[7 - c] + (r + 1);
  }
  set(s) { this.s = { arrows: [], ...s }; this.sel = null; this.draw(); }
  setInput(legal, onMove) { this.legal = legal; this.onMove = onMove; this.sel = null; this.el.classList.toggle("input", !!legal); this.draw(); }
  flip() { this.orientation = this.orientation === "white" ? "black" : "white"; this.draw(); }
  targets(from) { return this.legal ? Object.keys(this.legal).filter((u) => u.startsWith(from)).map((u) => u.slice(2, 4)) : []; }
  tryMove(from, to) {
    const cands = Object.keys(this.legal || {}).filter((u) => u.slice(0, 4) === from + to);
    if (!cands.length) return false;
    const uci = cands.find((u) => u.length === 4 || u[4] === "q") || cands[0];
    this.sel = null; this.onMove && this.onMove(uci);
    return true;
  }
  down(e) {
    if (!this.legal) return;
    const sq = this.sqAt(e); if (!sq) return;
    if (this.sel && this.sel !== sq && this.tryMove(this.sel, sq)) return;
    if (this.targets(sq).length) {
      this.sel = sq; this.drag = { sq, x: e.clientX, y: e.clientY, moved: false, touch: e.pointerType === "touch" };
      this.el.setPointerCapture(e.pointerId); this.draw();
    } else { this.sel = null; this.draw(); }
  }
  move(e) {
    const d = this.drag; if (!d) return;
    if (!d.moved && Math.hypot(e.clientX - d.x, e.clientY - d.y) < (d.touch ? 8 : 4)) return; // a finger jitters
    const b = this.el.getBoundingClientRect();
    // a finger hides the piece under it: draw it larger and lifted above the touch point, and outline the drop square
    const size = d.touch ? 130 : 100, lift = d.touch ? 60 : 0;
    const x = ((e.clientX - b.left) / b.width) * 800 - size / 2, y = ((e.clientY - b.top) / b.height) * 800 - size / 2 - lift;
    if (!d.moved) {
      d.moved = true;
      const p = parseFen(this.s.fen)[d.sq];
      const orig = this.el.querySelector(`use[data-sq="${d.sq}"]`); if (orig) orig.style.opacity = ".3";
      d.ghost = document.createElementNS("http://www.w3.org/2000/svg", "use");
      d.ghost.setAttribute("href", `#pc-${p}`); d.ghost.setAttribute("width", size); d.ghost.setAttribute("height", size);
      d.ghost.setAttribute("class", "ghost");
      if (d.touch) {
        d.over = document.createElementNS("http://www.w3.org/2000/svg", "rect");
        d.over.setAttribute("width", 100); d.over.setAttribute("height", 100); d.over.setAttribute("class", "over");
        this.el.appendChild(d.over);
      }
      this.el.appendChild(d.ghost);
    }
    d.ghost.setAttribute("x", x); d.ghost.setAttribute("y", y);
    if (d.over) {
      const sq = this.sqAt(e);
      if (sq) { const [ox, oy] = this.xy(sq); d.over.setAttribute("x", ox); d.over.setAttribute("y", oy); }
      d.over.setAttribute("visibility", sq ? "visible" : "hidden");
    }
  }
  up(e) {
    const d = this.drag; if (!d) return;
    this.drag = null;
    const sq = this.sqAt(e);
    if (d.moved) { if (!(sq && sq !== d.sq && this.tryMove(d.sq, sq))) this.draw(); }
  }
  arrow(uci, cls) {
    if (!uci) return "";
    const [x1, y1] = this.xy(uci.slice(0, 2)).map((v) => v + 50), [x2, y2] = this.xy(uci.slice(2, 4)).map((v) => v + 50);
    const len = Math.hypot(x2 - x1, y2 - y1); if (!len) return "";
    const ux = (x2 - x1) / len, uy = (y2 - y1) / len, px = -uy, py = ux;
    const w = 7, hw = 20, hl = 34, ex = x2 - ux * 12, ey = y2 - uy * 12, bx = ex - ux * hl, by = ey - uy * hl;
    const sx = x1 + ux * 18, sy = y1 + uy * 18;
    const pts = [[sx + px * w, sy + py * w], [bx + px * w, by + py * w], [bx + px * hw, by + py * hw], [ex, ey],
      [bx - px * hw, by - py * hw], [bx - px * w, by - py * w], [sx - px * w, sy - py * w]];
    return `<polygon class="arrow ${cls}" points="${pts.map((p) => p.map((v) => v.toFixed(1)).join(",")).join(" ")}"/>`;
  }
  draw() {
    const s = this.s, pos = parseFen(s.fen); let out = "";
    for (let r = 1; r <= 8; r++) for (let f = 0; f < 8; f++) {
      const sq = FILES[f] + r, [x, y] = this.xy(sq);
      out += `<rect x="${x}" y="${y}" width="100" height="100" class="${(f + r) % 2 ? "d" : "l"}"/>`;
    }
    const mark = (sq, cls) => { const [x, y] = this.xy(sq); out += `<rect x="${x}" y="${y}" width="100" height="100" class="${cls}"/>`; };
    if (s.last) { mark(s.last.slice(0, 2), "hl"); mark(s.last.slice(2, 4), "hl"); }
    if (s.hint) mark(s.hint, "hint");
    if (this.sel) {
      mark(this.sel, "sel");
      for (const t of this.targets(this.sel)) { const [x, y] = this.xy(t); out += `<circle cx="${x + 50}" cy="${y + 50}" r="${pos[t] ? 46 : 15}" class="tgt" ${pos[t] ? 'fill-opacity=".35"' : ""}/>`; }
    }
    // coordinates on the left and bottom edges
    const light = (sq) => (FILES.indexOf(sq[0]) + +sq[1]) % 2 === 0;
    const w = this.orientation === "white", leftFile = w ? "a" : "h", bottomRank = w ? 1 : 8;
    for (let i = 0; i < 8; i++) {
      const rank = w ? 8 - i : i + 1, file = w ? FILES[i] : FILES[7 - i];
      out += `<text x="4" y="${i * 100 + 16}" class="coord ${light(leftFile + rank) ? "on-l" : "on-d"}">${rank}</text>`;
      out += `<text x="${i * 100 + 86}" y="795" class="coord ${light(file + bottomRank) ? "on-l" : "on-d"}">${file}</text>`;
    }
    for (const [sq, p] of Object.entries(pos)) { const [x, y] = this.xy(sq); out += `<use href="#pc-${p}" data-sq="${sq}" x="${x}" y="${y}" width="100" height="100"/>`; }
    for (const [uci, cls] of s.arrows) out += this.arrow(uci, cls);
    this.el.innerHTML = out;
  }
}
function boardEl() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 800 800"); svg.setAttribute("class", "board");
  return svg;
}

// ------------------------------------------------------------------ hover tooltip

const tip = {
  show(e, html) {
    const t = $("#tip"); t.innerHTML = html; t.hidden = false; const w = t.offsetWidth;
    t.style.left = `${Math.max(8, Math.min(e.clientX + 14, innerWidth - w - 8))}px`;
    t.style.top = `${e.pointerType === "touch" ? Math.max(8, e.clientY - t.offsetHeight - 28) : e.clientY + 14}px`; // above the finger
  },
  hide() { $("#tip").hidden = true; },
};
// Chart width in SVG units: the desktop sizes, or about the on-screen width on a phone so labels stay readable.
const chartW = (desktop) => (innerWidth >= 1000 ? desktop : Math.max(300, Math.min(desktop, Math.round(innerWidth - 40))));
/** Hover a chart with a mouse; on a touch screen tap (or slide sideways) to show the tooltip, which then stays a moment. */
function chartHover(el, show, hide) {
  let timer = 0;
  const on = (e) => { clearTimeout(timer); show(e); };
  el.addEventListener("pointermove", on);
  el.addEventListener("pointerdown", on);
  el.addEventListener("pointerleave", (e) => {
    clearTimeout(timer);
    if (e.pointerType === "touch") timer = setTimeout(hide, 2500); else hide();
  });
}

// ------------------------------------------------------------------ charts (inline SVG)

function ratingGeom(series, target, W = 1200) {
  const H = W >= 1200 ? 300 : Math.round(Math.min(300, Math.max(200, W * 0.55))), L = 44, R = 14, T = 14, B = 26;
  const pts = series.map(([d, r]) => [Date.parse(d), r, d]);
  const x0 = pts[0][0], x1 = pts[pts.length - 1][0];
  const ys = pts.map((p) => p[1]).concat([target]);
  const y0 = Math.floor((Math.min(...ys) - 20) / 50) * 50, y1 = Math.ceil((Math.max(...ys) + 20) / 50) * 50;
  const X = (t) => L + ((t - x0) / (x1 - x0 || 1)) * (W - L - R), Y = (v) => T + (1 - (v - y0) / (y1 - y0)) * (H - T - B);
  return { W, H, L, R, T, B, pts, x0, x1, y0, y1, X, Y };
}
function ratingChart(series, target) {
  if (series.length < 2) return `<p class="muted">Not enough games for a trend.</p>`;
  const { W, H, L, R, T, B, pts, x0, x1, y0, y1, X, Y } = ratingGeom(series, target, chartW(1200));
  let g = `<g class="grid">`;
  const step = (y1 - y0) / 50 > 8 ? 100 : 50;
  for (let v = y0; v <= y1; v += step) g += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">${v}</text>`;
  g += `</g>`;
  const years = []; for (let y = new Date(x0).getUTCFullYear() + 1; Date.UTC(y, 0, 1) <= x1; y++) years.push(y);
  const every = Math.max(1, Math.ceil((years.length * 44) / (W - L - R))); // narrow chart: label every 2nd/3rd year
  const months = years.length >= 2 ? [] : [...Array(24).keys()].map((i) => { const d = new Date(x0); return Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + i + 1, 1); }).filter((t) => t <= x1).filter((_, i, a) => a.length < 9 || i % 3 === 0);
  const ticks = years.length >= 2 ? years.map((y) => [Date.UTC(y, 0, 1), String(y)]) : months.map((t) => [t, new Date(t).toISOString().slice(0, 7)]);
  ticks.forEach(([t, l], i) => { if (years.length < 2 || i % every === 0) g += `<text x="${X(t)}" y="${H - 6}" text-anchor="middle">${l}</text>`; });
  const d = pts.map((p, i) => `${i ? "L" : "M"}${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join("");
  return `<svg class="chart" id="rating-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Rating over time">
    ${g}<line class="axis" x1="${L}" x2="${W - R}" y1="${H - B}" y2="${H - B}"/>
    <line class="target" x1="${L}" x2="${W - R}" y1="${Y(target)}" y2="${Y(target)}"/>
    <text class="target-l" x="${W - R}" y="${Y(target) - 5}" text-anchor="end">target ${target}</text>
    <path class="line" d="${d}"/>
    <line class="cross" y1="${T}" y2="${H - B}" x1="-10" x2="-10" visibility="hidden"/>
    <circle class="dot" r="4.5" cx="-10" cy="-10" visibility="hidden"/>
    <rect x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent" data-hover="1"/>
  </svg>`;
}
function bindRatingHover(svg, series) {
  if (!svg) return;
  const { W, L, R, pts, x0, x1, Y } = ratingGeom(series, DATA.index.meta.target, svg.viewBox.baseVal.width);
  const [line, dot] = [$(".cross", svg), $(".dot", svg)];
  const hover = $("[data-hover]", svg);
  chartHover(hover, (e) => {
    const b = svg.getBoundingClientRect(), vx = ((e.clientX - b.left) / b.width) * W;
    const t = x0 + ((vx - L) / (W - L - R)) * (x1 - x0);
    let best = pts[0]; for (const p of pts) if (Math.abs(p[0] - t) < Math.abs(best[0] - t)) best = p;
    const px = L + ((best[0] - x0) / (x1 - x0 || 1)) * (W - L - R);
    line.setAttribute("x1", px); line.setAttribute("x2", px); line.setAttribute("visibility", "visible");
    dot.setAttribute("cx", px); dot.setAttribute("cy", Y(best[1])); dot.setAttribute("visibility", "visible");
    tip.show(e, `<b>${esc(best[1])}</b> · ${esc(best[2])}`);
  }, () => { tip.hide(); line.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); });
}

function evalChart(g, cursor) {
  const W = innerWidth > 600 ? 760 : chartW(760), H = W >= 760 ? 170 : 150, L = 30, R = 8, T = 8, B = 18, n = g.wp.length - 1;
  const X = (i) => L + (i / Math.max(n, 1)) * (W - L - R), Y = (v) => T + (1 - v / 100) * (H - T - B);
  const line = g.wp.map((v, i) => `${i ? "L" : "M"}${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join("");
  const area = `${line}L${X(n)},${Y(50)}L${X(0)},${Y(50)}Z`;
  let marks = "";
  g.cls.forEach((c, i) => {
    const mine = sideToMove(g.fens[i]) === g.color;
    if (!mine || (c !== "mistake" && c !== "blunder")) return;
    const crit = g.positions?.[String(i)] ? " crit" : "";
    marks += `<circle class="mk ${c}${crit}" data-ply="${i}" cx="${X(i + 1)}" cy="${Y(g.wp[i + 1])}" r="${c === "blunder" ? 6.5 : 5}"><title>${esc(S.fenMoveLabel(g.fens[i], g.san[i]))} ${c}</title></circle>`;
  });
  let grid = `<g class="grid">`;
  for (const v of [0, 25, 50, 75, 100]) grid += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${L - 5}" y="${Y(v) + 4}" text-anchor="end">${v}</text>`;
  for (let i = 0; i < n; i++) {
    const [, turn, , , , number] = g.fens[i].split(" ");
    if (turn === "b" && Number(number) % 10 === 0) grid += `<text x="${X(i + 1)}" y="${H - 4}" text-anchor="middle">${esc(number)}</text>`;
  }
  grid += `</g>`;
  return `<svg class="chart" id="eval-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Your win chance through the game">
    <defs><clipPath id="up"><rect x="0" y="0" width="${W}" height="${Y(50)}"/></clipPath>
    <clipPath id="dn"><rect x="0" y="${Y(50)}" width="${W}" height="${H}"/></clipPath></defs>
    ${grid}<path class="area-up" d="${area}" clip-path="url(#up)"/><path class="area-dn" d="${area}" clip-path="url(#dn)"/>
    <path class="line" d="${line}"/>
    <line class="cursor" x1="${X(cursor)}" x2="${X(cursor)}" y1="${T}" y2="${H - B}"/>
    <rect x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent" data-hover="1"/>
    ${marks}</svg>`;
}

// ------------------------------------------------------------------ explanation panel (shared by trainer and game viewer)

function explainHtml(d) {
  const ex = d.explain;
  if (!ex) return `<p class="muted small">No LLM explanation for this position — Stockfish's line above is the answer.</p>`;
  if (ex.source === "guided" && ex.match === "none")
    return `<p class="muted small">The model could not produce an explanation of Stockfish's move here (tried ${esc(ex.samples_tried ?? "?")} samples), so only Stockfish's answer is shown.</p>`;
  let head;
  if (ex.source === "guided") {
    head = `<h3>${esc(ex.label)}</h3>`;
  } else {
    const verdict = ex.agrees ? `<span class="chip good">✓ agrees with Stockfish</span>`
      : ex.picks_played ? `<span class="chip weak">⚠ picks the move you played — Stockfish disagrees</span>`
      : `<span class="chip warn">⚠ disagrees with Stockfish (${esc(d.best_san)})</span>`;
    head = `<h3>Model's explanation <span class="chip info">model's own pick, may disagree</span></h3>
      <p class="small">Model's move: <b>${esc(ex.explained_san || "none parsed")}</b> ${verdict}</p>`;
  }
  const paras = ex.analysis.map((p) => `<p class="${p.played ? "played" : ""}">${esc(p.text)}</p>`).join("");
  const line = ex.model_line && ex.model_line.length ? `<p class="small"><span class="muted">Model's line:</span> ${esc(ex.model_line.join(" "))}</p>` : "";
  const prom = ex.promising_moves ? `<p class="small"><span class="muted">Candidates it considered:</span> ${esc(ex.promising_moves)}</p>` : "";
  const evalNote = ex.evaluation ? `<div class="model-eval"><b>Model's evaluation — often wrong, trust Stockfish (${esc(d.eval_before)}):</b> ${esc(ex.evaluation)}</div>` : "";
  const note = ex.mentions_played ? "" : `<p class="muted small">The explanation does not discuss the move you played (${esc(d.played_san)}).</p>`;
  return `<div class="explain ${esc(ex.source)}">${head}${paras}${note}${line}${prom}${evalNote}</div>`;
}

// ------------------------------------------------------------------ progressive hints

const FULL_KEY = "cl.fullAnalysis"; // remembers whether the long model analysis <details> is open
const HINT_DEPTH = 18; // fallback depth label when a legacy hint row omits `depth`
const MAX_ATTEMPTS = 2; // first wrong move: "try again"; second wrong move reveals
const WRONG_FLASH_MS = 600; // a wrong first try stays on the board this long before it resets to the start
// Levels in reveal order: nudge → threat (skipped when null) → themes → piece. Each reveals one at a time.
function hintLevels(h) {
  if (!h) return [];
  const L = [];
  if (h.nudge) L.push({ k: "nudge", label: "Nudge", html: esc(h.nudge) });
  if (h.threat && h.threat.text) L.push({ k: "threat", label: "Threat", html: esc(h.threat.text) });
  if (h.themes && h.themes.length) L.push({ k: "themes", label: "Theme", html: h.themes.map((t) => `<span class="chip theme">${esc(t)}</span>`).join("") });
  if (h.piece) L.push({ k: "piece", label: "Piece", html: esc(h.piece) });
  return L;
}

// ------------------------------------------------------------------ position study (trainer + single position)

/**
 * Mount one study card into `slot`.
 * opts.mode: "train" (Next puzzle / Skip / auto-advance) or "single" (the #/pos view: the answer is logged, then "Saved").
 * opts.onReveal(result): the user revealed the answer; the caller logs it and returns true, or false when there was
 *   nothing to log (answered in another tab already). Not called for a reveal that came from a deep link.
 * opts.onRetry(), opts.onLearnt(): the buttons after the answer. The caller logs what is needed and re-mounts or moves
 *   on; onLearnt returns true to stay here with the answer redrawn.
 * opts.onNext(), opts.onSkip(), opts.onAuto() (train): move on. None of them logs anything.
 * opts.retry: this mount is an immediate retry of the same puzzle: { logged } (is a miss logged for it?).
 * opts.reveal / opts.move: deep links that open on the answer / with a move played.
 * opts.live(): false once a newer view/card has been requested; the stale mount is dropped and returns null.
 */
async function mountStudy(slot, summary, opts = {}) {
  const g = await getGame(summary.uuid);
  if (opts.live && !opts.live()) return null;
  const root = document.createElement("div"); // fresh element per mount so listeners never pile up
  slot.replaceChildren(root);
  const d = g.positions?.[String(summary.ply)];
  if (!d) { root.innerHTML = `<p class="banner bad">Position ${esc(summary.id)} is missing from its game file — rebuild the bundle.</p>`; return null; }
  const train = opts.mode === "train";
  const retry = opts.retry || null; // this mount is an immediate retry of the same puzzle
  root.innerHTML = `<div class="study"><div class="boardcol"><div class="bslot"></div>
      <div class="boardbar"><span class="linectl" hidden><span class="muted small">Stockfish line</span>
        <button data-a="prev" title="Previous move of Stockfish's line (←)">◀</button><button data-a="next" title="Next move of Stockfish's line (→)">▶</button></span>
      <span class="grow muted small stepinfo"></span><button data-a="flip" title="Flip the board (F)">⇅ Flip</button></div>
      <div class="legend"></div></div><div class="panel"></div></div>`;
  const svg = boardEl(); $(".bslot", root).appendChild(svg);
  const board = new Board(svg, d.color);
  // you: the final move tried; wrong: the first wrong try; committed: moved on / retried / skipped (the per-card lock)
  // logged: after the reveal, true (logged), false (nothing to log: another tab did) or null (opened from a link)
  // step (after the reveal): -1 your move (when it is not Stockfish's), 0 before your move, k Stockfish line move k
  // flash: a wrong first try shown applied for a moment before the board resets
  const st = { revealed: false, you: null, wrong: null, attempts: 0, ok: false, step: 0, hint: false, nh: 0, committed: false, logged: null, auto: false, flash: null };
  const levels = hintLevels(d.hints); // progressive hints available for this position (empty without work/hints.jsonl)
  const hintsUsed = () => (levels.length ? st.nh : st.hint ? 1 : 0);
  const result = () => ({ ok: st.ok, attempts: st.attempts, hints: hintsUsed() });
  function nextHint() {
    if (st.revealed) return;
    if (!levels.length) { if (st.hint) return; st.hint = true; } // legacy: highlight the piece to move
    else if (st.nh < levels.length) { st.nh++; if (levels[st.nh - 1].k === "piece") st.hint = true; }
    else return;
    drawPanel(); drawBoard();
  }
  const prevMove = d.ply > 0 && g.uci ? g.uci[d.ply - 1] : null;
  const side = cap(d.color);
  const san = (u) => d.legal[u] || u;
  const nLine = d.pv_uci.length;
  // the board after one of your moves: the bundle's own boards for Stockfish's and the game move, else play it here
  function after(uci) {
    if (uci === d.best_uci && d.pv_fens[0]) return d.pv_fens[0];
    if (uci === d.played_uci && d.played_fen) return d.played_fen;
    try { return S.applyUci(d.fen, uci); } catch { return d.fen; }
  }
  const onLine = () => st.you === d.best_uci && nLine > 0; // your move is Stockfish line move 1
  const ownStep = () => !!st.you && !onLine(); // your move gets its own board (step -1)
  const isYours = (k) => (k === -1 && ownStep()) || (k === 1 && onLine());

  function drawBoard() {
    if (!st.revealed && st.flash) {
      board.set({ fen: after(st.flash), last: st.flash });
      board.setInput(null, null);
    } else if (!st.revealed) {
      board.set({ fen: d.fen, last: prevMove, hint: st.hint && d.best_uci ? d.best_uci.slice(0, 2) : null, arrows: st.wrong ? [[st.wrong, "wrong"]] : [] });
      board.setInput(d.legal, playMove);
    } else {
      board.setInput(null, null);
      if (st.step === -1) {
        board.set({ fen: after(st.you), last: st.you });
      } else if (st.step === 0) {
        const arrows = [[d.played_uci, "played"], [d.best_uci, "best"]];
        if (st.wrong && st.wrong !== d.best_uci && st.wrong !== d.played_uci && st.wrong !== st.you) arrows.unshift([st.wrong, "wrong"]);
        if (st.you && st.you !== d.best_uci && st.you !== d.played_uci) arrows.push([st.you, "you"]);
        board.set({ fen: d.fen, last: prevMove, arrows });
      } else {
        board.set({ fen: d.pv_fens[st.step - 1], last: d.pv_uci[st.step - 1], arrows: d.pv_uci[st.step] ? [[d.pv_uci[st.step], "next"]] : [] });
      }
    }
    $(".linectl", root).hidden = !st.revealed;
    $(".stepinfo", root).textContent = !st.revealed ? ""
      : isYours(st.step) ? `Your move: ${san(st.you)}` : st.step === 0 ? "Before your move" : `Stockfish line ${st.step}/${nLine}`;
    $$(".pv button", root).forEach((b) => b.classList.toggle("on", +b.dataset.step === st.step));
    const tried = st.you && st.you !== d.best_uci && st.you !== d.played_uci;
    const nextArrow = st.step > 0 && d.pv_uci[st.step];
    $(".legend", root).innerHTML = st.revealed && st.step === 0
      ? `<span><i style="background:#15a12b"></i>Stockfish</span><span><i style="background:#d93b3b"></i>your game move</span>${tried ? `<span><i style="background:#2f7ed8"></i>your try</span>` : ""}`
      : st.revealed ? `${nextArrow ? `<span><i style="background:#15a12b;opacity:.6"></i>Stockfish's next move</span>` : ""}${isYours(st.step) ? `<span>◀ compare with Stockfish's move</span>` : ""}`
      : st.flash ? `<span>Not quite — resetting the board…</span>`
      : st.wrong ? `<span><i style="background:#2f7ed8;opacity:.45"></i>your first try</span><span>Drag or click a piece for your second try.</span>`
      : `<span>Drag or click a piece to answer.</span>`;
  }
  const fromLink = Boolean(opts.reveal || (opts.move && Object.hasOwn(d.legal, opts.move)));
  const playMove = (uci) => onMove(uci, true);
  function onMove(uci, user) { // user: false for the move of a deep link
    if (st.revealed || st.committed) return;
    if (user) st.attempts++;
    if (uci === d.best_uci) { st.you = uci; st.ok = true; reveal(user); return; }
    if (st.attempts >= MAX_ATTEMPTS) { st.you = uci; reveal(user); return; }
    // first miss: say so, show the try on the board for a moment, then reset it (the try stays visible faintly)
    st.wrong = uci; st.flash = uci;
    drawPanel(); drawBoard();
    setTimeout(() => { if (st.flash !== uci) return; st.flash = null; if (!st.revealed) drawBoard(); }, WRONG_FLASH_MS);
  }
  // after a move the board shows it played (your move); Show answer without one opens on the position before it
  // user: the answer is logged right here, before it is drawn; a deep link that opens on the answer logs nothing
  function reveal(user = true) {
    if (st.revealed) return;
    st.revealed = true; st.flash = null; st.step = !st.you ? 0 : onLine() ? 1 : -1;
    const plan = S.revealPlan({ user: user && !fromLink, train, retry: !!retry, ...result() });
    if (plan.record) st.logged = opts.onReveal(result());
    st.auto = plan.autoAdvance && !!st.logged;
    drawPanel(); drawBoard();
    if (st.auto) startAuto();
  }

  // Auto-advance after a clean solve. Anything the user does while it is pending (a key, a click or tap, scrolling,
  // leaving the window) cancels it; so does the next card or view (dispose, called by claim()).
  let stopAuto = null;
  function stay() {
    if (!stopAuto) return;
    stopAuto(); stopAuto = null; st.auto = false;
    $(".auto", root)?.classList.add("off"); // hidden in place: a click that is still under way must not lose its button
  }
  function startAuto() {
    const off = new AbortController(), on = { signal: off.signal, capture: true, passive: true };
    const timer = setTimeout(() => { stay(); opts.onAuto(); }, S.AUTO_ADVANCE_MS);
    stopAuto = () => { clearTimeout(timer); off.abort(); };
    for (const type of ["keydown", "pointerdown", "wheel", "visibilitychange"]) document.addEventListener(type, stay, on);
    // a click with no pointerdown (assistive tech). Not on the board: the move that solved it ends in a click there
    document.addEventListener("click", (e) => { if (e.target.closest?.("button, a, summary, label, input, select")) stay(); }, on);
    addEventListener("blur", (e) => { if (e.target === window) stay(); }, on);
  }
  function stepTo(k) { if (!st.revealed) return; st.step = Math.max(ownStep() ? -1 : 0, Math.min(nLine, k)); drawBoard(); }
  // ◀ from your move goes to the position before it (and from there back to your move); ▶ plays Stockfish's line
  const stepPrev = () => stepTo(st.step === -1 ? 0 : st.step === 0 && ownStep() ? -1 : st.step - 1);
  const stepNext = () => stepTo(st.step === -1 ? 1 : st.step + 1);

  function verdict() {
    const best = `<b>${esc(d.best_san)}</b>`;
    if (st.ok) return st.attempts > 1 ? `<div class="banner ok">✓ Correct on the second try (first: ${esc(san(st.wrong))}) — ${esc(san(st.you))} is Stockfish's move.</div>`
      : `<div class="banner ok">✓ Correct — ${esc(san(st.you))} is Stockfish's move.</div>`;
    if (!st.you) return `<div class="banner neutral">Revealed${st.wrong ? ` after one try (${esc(san(st.wrong))})` : ""}. Stockfish plays ${best}.</div>`;
    const m = esc(san(st.you));
    if (st.you === d.played_uci) return `<div class="banner bad">✗ ${m} is the move you played in the game — it dropped your win chance by ${Math.round(d.win_prob_loss)} points. Stockfish: ${best}.</div>`;
    return `<div class="banner bad">✗ ${m} is not Stockfish's choice (${best}). This bundle only has engine numbers for the best move and your game move, so other tries can't be scored.</div>`;
  }
  const masteredNote = () => {
    const c = PROG.card(d.id);
    if (!c || !c.mastered) return "";
    return `<p class="small mastered-note"><span class="chip good" title="${esc(MASTERY_HELP)}">mastered</span> retired from the trainer${opts.mode === "single" ? ` · <button class="mini" data-a="unretire" title="Put it back in the trainer as due now">un-retire</button>` : ""}</p>`;
  };
  function drawPanel() {
    const P = $(".panel", root);
    const ctx = `<p class="muted small">${esc(d.opening)} · ${esc(d.date)} · you ${d.rating} vs ${d.opponent_rating} · move ${d.move_number} · ${esc(d.phase)} · clock ${clock(d.clock_seconds)}</p>`;
    const tags = d.tags.filter((t) => t !== d.phase).map((t) => `<span class="chip">${esc(tagLabel(t))}</span>`).join("");
    if (!st.revealed) {
      // no eval / win chance / classification before the answer: they give it away
      const wrongNote = st.wrong ? `<div class="banner neutral">Not quite — try again.${st.wrong === d.played_uci ? ` ${esc(san(st.wrong))} is what you played in the game.` : ""} <span class="small">One more try, or show the answer.</span></div>` : "";
      const again = retry ? `<div class="banner neutral retry-banner">↻ <b>Retry</b> — try it again from the start. <span class="small">${retry.logged ? "The miss is logged; this try is practice." : "This try is practice; nothing is logged."}</span></div>` : "";
      P.innerHTML = `<div class="card"><p class="prompt">${side} to move — find the best move</p>${ctx}${masteredNote()}${again}${wrongNote}
        ${hintStrip()}</div>`;
    } else {
      const pv = (d.pv_san ?? []).slice(0, nLine).map((s, i) => {
        const fen = i === 0 ? d.fen : d.pv_fens[i - 1];
        const num = i === 0 || sideToMove(fen) === "white" ? `<span class="mn">${esc(S.fenMoveLabel(fen))}</span>` : "";
        return `${num}<button data-step="${i + 1}">${esc(s)}</button>`;
      }).join("");
      const original = originalGameLink(d.game_url);
      const links = `<p class="small"><a href="${gameHash(d.uuid)}?ply=${d.ply}">Open in game viewer</a>${original ? ` · ${original}` : ""}</p>`;
      const idea = d.hints?.answer?.idea?.trim(), best = d.pv_san?.[0] || d.best_san;
      const studyMove = (san) => `<b>${esc(S.fenMoveLabel(d.fen, san))}</b>`;
      const prompt = best && d.played_san && best !== d.played_san
        ? `Compare ${studyMove(best)} with your ${studyMove(d.played_san)}.`
        : best ? `Explore the line after ${studyMove(best)}.` : "Explore the position and try your own line.";
      const mine = ownStep() ? `<button data-step="-1" title="The board after your move">yours: ${esc(san(st.you))}</button>` : "";
      const hasEx = d.explain && !(d.explain.source === "guided" && d.explain.match === "none");
      const pref = store.get(FULL_KEY, null), open = pref ?? !d.hints; // without hints the prose is the only explanation
      const full = hasEx
        ? `<details class="card full" ${open ? "open" : ""}><summary>Full model analysis <span class="muted">(long, may contain errors)</span></summary>${explainHtml(d)}</details>`
        : `<div class="card">${explainHtml(d)}</div>`;
      P.innerHTML = `${answerCard()}
        <div class="card"><h3>Stockfish line${d.pv_depth ? ` <span class="src" title="Depth of the Stockfish run this line comes from">d${esc(d.pv_depth)}</span>` : ""} <span class="muted small">(◀ ▶ under the board<span class="keyhint">, or ← →,</span> to play it)</span></h3>
        <div class="pv">${mine}<button data-step="0">start</button>${pv}</div>
        <div class="facts"><div class="fact"><div class="l">Win chance</div><div class="v">${pct(d.win_prob_before)} → ${pct(d.win_prob_after)} <span class="small" style="color:var(--blunder)">−${Math.round(d.win_prob_loss)}</span></div></div>
        <div class="fact"><div class="l">Review eval <span title="depth-13 review; the answer card uses depth 18">(d13)</span></div><div class="v">${esc(d.eval_before)} → ${esc(d.eval_after)}</div></div>
        <div class="fact"><div class="l">In the game</div><div class="v"><span class="chip ${esc(d.classification)}">${esc(d.classification)}</span></div></div></div>
        ${ctx}<div class="small">${tags}</div>${links}
        <p class="small muted">${prompt}${idea ? ` <span>${esc(cap(idea))}</span>` : ""}</p>
        ${analysisHandoff(d.fen, d.color)}</div>${full}`;
    }
  }
  function hintStrip() {
    // no Skip once a try was wrong: the card is a miss now, so the way on is Show answer (S does that too)
    const skip = train && !st.wrong ? (retry ? `<button class="ghost skip" data-a="skip" title="Next card; nothing more is logged">Move on <kbd>S</kbd></button>`
      : `<button class="ghost skip" data-a="skip" title="Next card, nothing logged; it stays away for ${S.SKIP_TTL_MS / S.HOUR} h">Skip <kbd>S</kbd></button>`) : "";
    if (!levels.length) {
      return `<p class="muted small">You went wrong here in the game. Drag or click a piece to answer, or show the answer.</p>
        <div class="boardbar actbar"><button data-a="hint" ${st.hint ? "disabled" : ""}>Hint <kbd>H</kbd></button><button class="primary" data-a="reveal">Show answer <kbd>Space</kbd></button><span class="grow"></span>${skip}</div>`;
    }
    const shown = levels.slice(0, st.nh).map((l) => `<li class="hint-${l.k}"><span class="hl">${l.label}</span><span class="hv">${l.html}</span></li>`).join("");
    const dots = levels.map((_, i) => `<i class="${i < st.nh ? "on" : ""}"></i>`).join("");
    const done = st.nh >= levels.length;
    return `<div class="hints"><div class="hints-head"><b>Hints</b><span class="dots" title="${st.nh} of ${levels.length} hints used">${dots}</span>
        <span class="muted small">${st.nh ? `${st.nh} of ${levels.length}` : "try it first, then peek one at a time"}</span></div>
      ${shown ? `<ul class="hint-list">${shown}</ul>` : ""}
      <div class="boardbar actbar"><button data-a="hint" ${done ? "disabled" : ""}>${done ? "No more hints" : `Hint ${st.nh + 1}/${levels.length} · ${levels[st.nh].label.toLowerCase()}`} <kbd>H</kbd></button>
      <button class="primary" data-a="reveal">Show answer <kbd>Space</kbd></button><span class="grow"></span>${skip}</div></div>`;
  }
  function answerCard() {
    const h = d.hints, n = hintsUsed();
    const idea = h?.answer?.idea ? `<p class="ans-idea">${esc(cap(h.answer.idea))}</p>` : "";
    const nums = h?.outcome ? `${esc(h.outcome)} <span class="src" title="Hint numbers come from a depth-${d.pv_depth || HINT_DEPTH} Stockfish run; the review numbers lower down are depth 13">Stockfish d${esc(d.pv_depth || HINT_DEPTH)}</span>` : `${esc(d.eval_before)} <span class="src">review d13</span>`;
    let why;
    if (h?.why_not) {
      const wn = h.why_not.trim(), tok = wn.split(/\s+/)[0], rest = wn.slice(tok.length).trim();
      why = tok.replace(/[?!+#]+$/, "") === d.played_san.replace(/[?!+#]+$/, "") ? `<b>${esc(tok)}</b> ${esc(rest)}` : `<b>${esc(d.played_san)}</b> — ${esc(wn)}`;
    } else why = `<b>${esc(d.played_san)}</b> <span class="muted">${esc(d.eval_after)}, −${Math.round(d.win_prob_loss)} win%</span>`;
    const card = PROG.card(d.id), line = S.logLine(result(), card, Date.now());
    const status = retry ? `<b>Retry</b> — ${esc(line)} <span class="muted small">(${retry.logged ? "practice; the miss is logged already" : "practice; not logged"})</span>`
      : st.logged == null ? `<b>Not logged</b> — the answer was opened from a link`
      : st.logged === "mastered" ? `<b>Mastered</b> — retired (not logged)`
      : st.logged === false ? `<b>Logged already</b> — answered in another tab`
      : train ? `<b>Logged:</b> ${esc(line)}` : `<b>Saved</b> — ${esc(line)}`;
    const unretireBtn = !train && card?.mastered ? ` <button class="mini" data-a="unretire" title="Put it back in the trainer as due now">un-retire</button>` : "";
    const logs = !retry && st.logged && st.ok; // retrying a solved card says it was not really known: that logs a miss
    const actions = `${train ? `<div class="next-row actbar"><button class="primary big" data-a="go">Next puzzle → <kbd>Enter</kbd></button>
        ${st.auto ? `<span class="auto small" role="status"><span>Auto-advancing… <span class="keyhint">(press any key or click line to stay)</span></span> <button class="mini" data-a="stay">Stay</button></span>` : ""}</div>` : ""}
      <div class="saved">${status} <span class="info small" title="${esc(MASTERY_HELP)}">ⓘ</span>${unretireBtn}
        ${train ? "" : `<span class="small"> · <a href="#/positions">← Positions</a> · <a href="#/train">Trainer →</a></span>`}</div>
      <div class="grades"><button class="again" data-a="retry" title="Put the same puzzle back on the board and try it again from the start"><span>1 · Retry now</span><small>${logs ? "counts it as missed" : "practice · nothing more logged"}</small></button>
        ${card?.mastered ? "" : `<button class="easy" data-a="learnt" title="You know this one: retire it now, it is never scheduled again (un-retire from Positions)"><span>4 · Mark learnt</span><small>retire ✓</small></button>`}</div>`;
    return `<div class="card answer">${verdict()}
      <div class="ans"><span class="ans-san">${esc(d.best_san)}</span><span class="ans-nums">${nums}</span></div>${idea}
      <p class="ans-why">Your move: ${why}</p>${actions}</div>`;
  }
  // each of these leaves the card (the synchronous per-card lock): a second key press or a double click does nothing
  function once(fn) {
    if (!fn || st.committed) return;
    st.committed = true;
    if (fn() === true) { st.committed = false; drawPanel(); drawBoard(); }
  }
  const next = () => { if (train && st.revealed) once(opts.onNext); };
  const retryNow = () => { if (st.revealed) once(opts.onRetry); };
  const learnt = () => { if (st.revealed && !PROG.card(d.id)?.mastered) once(opts.onLearnt); };
  function skip() {
    if (!train || st.revealed) return;
    if (st.wrong) reveal(); // a wrong try cannot be skipped away: show the answer (a logged miss)
    else once(retry ? opts.onNext : opts.onSkip); // a retry just moves on
  }
  function unretire() {
    PROG.record({ id: canon(d.id), kind: "unretire" });
    drawPanel(); drawBoard();
  }
  root.addEventListener("toggle", (e) => { if (e.target.matches("details.full")) store.set(FULL_KEY, e.target.open); }, true);
  root.addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.a === "copy-pgn") { if (st.revealed) copyStudyPgn(b, d); return; }
    b.blur(); // so Enter / Space go to the shortcuts, not back to this button
    if (b.dataset.step != null) stepTo(+b.dataset.step);
    else ({ prev: stepPrev, next: stepNext, flip: () => board.flip(), reveal: () => reveal(), hint: nextHint,
            go: next, stay, retry: retryNow, learnt, skip, unretire }[b.dataset.a] || (() => {}))();
  });
  drawPanel(); drawBoard();
  if (opts.move && Object.hasOwn(d.legal, opts.move)) onMove(opts.move, false); // deep link: #/pos/<id>?move=e2e4
  else if (opts.reveal) reveal(false); // deep link: ?reveal=1
  return {
    id: d.id,
    dispose: stay, // a newer card or view took over
    pristine: () => !st.revealed && !st.attempts && !hintsUsed() && !st.committed,
    key(e) {
      const k = e.key;
      if (k === " ") { e.preventDefault(); reveal(); }
      else if (k === "Enter" || k === "n" || k === "N") { if (train && st.revealed) { e.preventDefault(); next(); } }
      else if (k === "1") retryNow();
      else if (k === "4") learnt();
      else if (k === "s" || k === "S") skip();
      else if (k === "ArrowRight") stepNext();
      else if (k === "ArrowLeft") stepPrev();
      else if (k === "h" || k === "H") nextHint();
      else if (k === "f" || k === "F") board.flip();
    },
  };
}

// ------------------------------------------------------------------ filters (trainer + explorer)

const FILTERS = [
  ["phase", "Phase", (p) => [p.phase]],
  ["tag", "Tag", (p) => p.tags.filter((t) => t !== p.phase)],
  ["family", "Opening", (p) => [p.family]],
  ["classification", "Type", (p) => [p.classification]],
  ["color", "Colour", (p) => [p.color]],
  ["theme", "Theme", (p) => p.themes || []],
  ["explain", "Explanation", (p) => [p.explain ? (p.explain.startsWith("guided:exact") || p.explain.startsWith("guided:near") ? "guided" : p.explain.startsWith("unguided") ? "model's own pick" : "stockfish only") : "stockfish only"]],
];
function filterBar(positions, f) {
  return FILTERS.map(([k, label, get]) => {
    const counts = {}; positions.forEach((p) => get(p).forEach((v) => (counts[v] = (counts[v] || 0) + 1)));
    if (k === "theme" && !Object.keys(counts).length) return ""; // bundle built without hints
    const opts = Object.entries(counts).sort((a, b) => b[1] - a[1]).map(([v, n]) => `<option value="${esc(v)}" ${f[k] === v ? "selected" : ""}>${esc(k === "tag" ? tagLabel(v) : v)} (${n})</option>`).join("");
    return `<label>${label}<select data-f="${k}"><option value="">all</option>${opts}</select></label>`;
  }).join("");
}
const applyFilters = (positions, f) => positions.filter((p) => FILTERS.every(([k, , get]) => !f[k] || get(p).includes(f[k])));
/**
 * Saved filters are per view (cl.filters = {train: {...}, positions: {...}}). Filter params in the URL (Dashboard
 * "Train these →" links) replace the view's saved filters instead of being combined with them.
 */
function readFilters(view, q) {
  let saved = store.get("cl.filters", {});
  if (FILTERS.some(([k]) => k in saved)) saved = { train: { ...saved }, positions: { ...saved } }; // old shared format
  const explicit = FILTERS.some(([k]) => q.has(k));
  const f = explicit ? Object.fromEntries(FILTERS.filter(([k]) => q.get(k)).map(([k]) => [k, q.get(k)])) : { ...(saved[view] || {}) };
  if (explicit && saved[view] && saved[view].mastered) f.mastered = saved[view].mastered; // a view option, not a filter
  saveFilters(view, f, saved);
  return f;
}
function saveFilters(view, f, saved = null) {
  saved = saved || store.get("cl.filters", {});
  if (FILTERS.some(([k]) => k in saved)) saved = { train: { ...saved }, positions: { ...saved } };
  const clean = Object.fromEntries(Object.entries(f).filter(([, v]) => v));
  store.set("cl.filters", { ...saved, [view]: clean });
}

/**
 * On a phone the filter bar folds behind a "Filters (n active)" button (CSS shows the button and hides the bar
 * below 600 px; on wider screens the button is hidden and nothing changes). Returns a function that relabels it.
 */
function foldFilters(root, active) {
  const box = $(".filters", root), btn = document.createElement("button");
  btn.type = "button"; btn.className = "ftoggle"; btn.setAttribute("aria-expanded", "false");
  box.before(btn);
  btn.addEventListener("click", () => { const open = box.classList.toggle("open"); btn.setAttribute("aria-expanded", String(open)); });
  const label = () => { const n = active(); btn.innerHTML = `<span>Filters${n ? ` <b>(${n} active)</b>` : ""}</span><span class="caret" aria-hidden="true">▾</span>`; };
  label();
  return label;
}
const nActive = (f) => FILTERS.filter(([k]) => f[k]).length;
// a phone held sideways: the board fills the height, so a new card scrolls the board (not the page top) into view
const LANDSCAPE_PHONE = "(orientation: landscape) and (max-height: 500px)";
function scrollToCard(root) {
  const st = matchMedia(LANDSCAPE_PHONE).matches && $(".study", root);
  if (st) window.scrollTo(0, Math.max(0, st.getBoundingClientRect().top + scrollY - 8));
  else window.scrollTo(0, 0);
}

// ------------------------------------------------------------------ views

// current: { key(e) } of the active view. gen: bumped by every route and every trainer card; an async load that
// finishes after a newer one started is dropped instead of overwriting `current` or the page. onResume: the tab is
// visible again.
let current = null, gen = 0, onProgress = null, onResume = null;
const claim = () => { current?.dispose?.(); current = null; return ++gen; };
const isLive = (t) => t === gen;
const studyCounts = (positions) => S.counts(positions, PROG.cards, Date.now());
const when = (ts) => new Date(ts).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });

function studyKpi() {
  const c = studyCounts(DATA.uniq), w = c.total ? (100 * c.mastered) / c.total : 0;
  return `<div class="kpi study"><div class="v"><span>${c.due}</span> due · <span>${c.fresh}</span> new · <span>${c.mastered}</span> mastered</div>
    <div class="mbar" title="${esc(MASTERY_HELP)}"><i style="width:${w.toFixed(1)}%"></i></div>
    <div class="l">mastered ${c.mastered} / ${c.total} positions · ${PROG.reviewedOn()} reviewed today · <a href="#/train">Train →</a></div></div>`;
}

function viewDashboard(root) {
  const I = DATA.index, m = I.meta, t = I.time, c = I.conversion, ts = I.tactics;
  const kpis = [
    [m.rating ?? "–", `${S.ratingLabel(m.time_class)} (${m.rating_date || "–"})`], [m.peak ?? "–", `peak (${m.peak_date || "–"})`],
    [m.rating != null ? m.target - m.rating : "–", `points to ${m.target}`], [m.reviewed, `games reviewed of ${m.games}`],
    [m.per100.blunder, "blunders per 100 moves"],
  ].map(([v, l]) => `<div class="kpi"><div class="v">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join("") + `<span class="studykpi">${studyKpi()}</span>`;
  const FIX_LINK = { "Stop hanging pieces": "tag=hung_piece", "Spot the opponent's tactics": "tag=allowed_tactic", "Punish your opponent's mistakes": "tag=missed_tactic",
    "Manage the clock": "tag=time_trouble", "Slow down in critical moments": "tag=hasty", "Endgame technique": "phase=endgame",
    "Middlegame calculation": "phase=middlegame", "Opening play": "phase=opening" };
  const top5 = I.top5.map((f, i) => `<div class="fix"><div class="n">${i + 1}</div><div><b>${esc(f.title)}</b></div>
    <div class="pts">${f.points.toFixed(1)}<small>pts / 100 games</small></div><div class="ev">${esc(f.evidence)} · ${f.games} games</div>
    <div class="adv">${esc(f.advice)} ${FIX_LINK[f.title] ? `<a href="#/train?${FIX_LINK[f.title]}">Train these →</a>` : ""}</div></div>`).join("") || `<p class="muted">No reviewed games.</p>`;
  const maxP = Math.max(1, ...I.phases.map((p) => +p.blunder || 0), ...I.phases.map((p) => +p.mistake || 0));
  const barCell = (v) => `<td class="r"><span class="bar" style="width:${(60 * (+v || 0)) / maxP}px"></span>${esc(v)}</td>`;
  const phases = `<table class="phases"><tr><th>phase</th><th class="r">moves</th><th class="r">inacc./100</th><th class="r">mistakes/100</th><th class="r">blunders/100</th><th class="r">avg win% lost</th></tr>
    ${I.phases.map((p) => `<tr class="click" data-phase="${esc(p.phase)}"><td><a href="#/train?phase=${encodeURIComponent(p.phase)}">${esc(p.phase)}</a></td><td class="r">${p.moves}</td><td class="r">${p.inaccuracy}</td>${barCell(p.mistake)}${barCell(p.blunder)}<td class="r">${p.avg_drop}</td></tr>`).join("")}</table>`;
  const openTable = (color) => `<div><h3>As ${cap(color)}</h3><div class="table-wrap"><table><tr><th>opening</th><th class="r">games</th><th class="r">score</th><th class="r">errors/100</th></tr>
    ${(I.openings[color] || []).map((o) => `<tr><td>${esc(o.family)} ${o.flag ? `<span class="chip weak">weak</span>` : ""}</td><td class="r">${o.n}</td><td class="r">${Math.round(o.score * 100)}%</td><td class="r">${o.err100 ?? "–"}</td></tr>`).join("")}</table></div></div>`;
  const spent = Object.entries(t.spent_by_phase).map(([k, v]) => `${k} ${v}s`).join(" · ");
  const losses = Object.entries(I.endings.losses || {}).slice(0, 6).map(([k, v]) => `<span class="chip">${esc(k)} ${v}</span>`).join("");
  root.innerHTML = `<div class="section-title"><h1>Road to ${m.target} — ${esc(m.user)}</h1><span class="muted small">built ${esc(m.generated)}</span></div>
    <div class="kpis">${kpis}</div>
    <div class="card"><div class="section-title"><h2>Rating</h2><span class="muted small">${S.ratingLabel(m.time_class, "daily closing")}, dashed line = target</span></div>${ratingChart(I.rating, m.target)}</div>
    <div class="grid g2" style="margin-top:1rem">
      <div class="card"><div class="section-title"><h2>Top 5 things to fix</h2><span class="muted small">points lost per 100 games; categories overlap</span></div>${top5}</div>
      <div><div class="card"><h2>Errors by phase</h2>${phases}</div>
        <div class="card"><h2>Time management</h2>
          <dl class="kv"><dt>Games reaching &lt;10% clock</dt><dd>${ratio(t.games_tt, t.games)} (${t.games_tt}/${t.games})</dd>
          <dt>Blunders / 100 moves</dt><dd>${t.tt_moves ? ((100 * t.blunder_tt) / t.tt_moves).toFixed(1) : "–"} in time trouble vs ${t.calm ? ((100 * t.blunder_calm) / t.calm).toFixed(1) : "–"} otherwise</dd>
          <dt>Hasty blunders</dt><dd>${t.hasty_blunders}/${t.blunders} played in &lt;5 s with &gt;30% clock left</dd>
          <dt>Avg time per move</dt><dd>${esc(spent)}</dd></dl></div>
        <div class="card"><h2>Conversion &amp; tactics</h2>
          <dl class="kv"><dt>Won from winning (≥80%)</dt><dd>${c.converted}/${c.winning} (${ratio(c.converted, c.winning)}) · ${c.winning_drawn} drawn, ${c.winning_lost} lost</dd>
          <dt>Saved from lost (≤20%)</dt><dd>${c.saved}/${c.lost} (${c.comeback_wins} comeback wins)</dd>
          <dt>Opponent errors punished</dt><dd>${ts.punished}/${ts.chances} (${ratio(ts.punished, ts.chances)})</dd>
          <dt>Hung pieces</dt><dd>${ts.hung} (${ts.games ? (ts.hung / ts.games).toFixed(2) : "–"} per game)</dd>
          <dt>Losses by</dt><dd>${losses}</dd></dl>
          ${c.thrown_games.length ? `<details><summary>Recent thrown-away wins (${c.thrown_games.length})</summary><ul class="small">${c.thrown_games.map((x) => `<li><a href="${gameHash(x.uuid)}">${esc(x.date)} · ${esc(x.opening)} · ${esc(x.result)}</a></li>`).join("")}</ul></details>` : ""}</div>
      </div></div>
    <div class="card" style="margin-top:1rem"><h2>Openings</h2><p class="muted small">Families with enough games; <span class="chip weak">weak</span> = scores ≥5 points below your average with that colour.</p>
      <div class="grid g2">${openTable("white")}${openTable("black")}</div></div>
    <p class="muted small" style="margin-top:1rem">Explanations: ${m.explanations.guided} guided (LLM explains Stockfish's move), ${m.explanations.unguided} unguided (model's own pick). Stockfish evals are authoritative; model text can be wrong.</p>`;
  bindRatingHover($("#rating-chart"), I.rating);
  root.addEventListener("click", (e) => {
    const row = e.target.closest("tr[data-phase]");
    if (row && !e.target.closest("a")) location.hash = `#/train?phase=${encodeURIComponent(row.dataset.phase)}`;
  });
  onProgress = () => { const k = $(".studykpi", root); if (k) k.innerHTML = studyKpi(); };
}

// ------------------------------------------------------------------ trainer: sessions of 10

const SESSION_KEY = "cl.session";
const SKIPS_KEY = "cl.skips"; // {canonical id: when it was skipped}: kept out of new sessions for a day
const skips = () => S.activeSkips(store.get(SKIPS_KEY, {}), Date.now());

async function viewTrain(root, q) {
  const all = DATA.uniq; // duplicate boards are one card
  const f = readFilters("train", q);
  const deep = q.get("id") && DATA.byId.has(q.get("id")) ? canon(q.get("id")) : null;
  let revealFirst = q.get("reveal") === "1";
  if ([...q.keys()].length) history.replaceState(null, "", "#/train"); // a deep link or filter link is used once
  root.innerHTML = `<div class="section-title"><h1>Trainer</h1><div class="progress"></div></div>
    <div class="filters"></div><div class="sessbar"></div><div class="slot"></div>`;
  const incl = () => f.mastered === "1";
  const relabel = foldFilters(root, () => nActive(f) + (incl() ? 1 : 0));
  const sig = () => JSON.stringify([...FILTERS.map(([k]) => f[k] || ""), incl()]);
  const list = () => applyFilters(all, f);
  const pool = (exclude) => ({ positions: list(), cards: PROG.cards, now: Date.now(), includeMastered: incl(), exclude });
  const skipped = () => Object.keys(skips()).map(canon);
  const build = () => S.buildSession({ ...pool(skipped()), sig: sig() });
  let ctl = null, savedRaw = null;
  const save = () => {
    const raw = JSON.stringify(sess);
    try { localStorage.setItem(SESSION_KEY, raw); savedRaw = raw; } catch (err) { console.warn("localStorage:", err); }
  };
  // Another trainer tab shares cl.session. If it wrote since our last save, its copy is newer: adopt it before acting,
  // so a card graded or skipped there is not graded again here.
  const fresh = () => {
    let raw;
    try { raw = localStorage.getItem(SESSION_KEY); } catch { return; }
    if (raw == null || raw === savedRaw) return;
    let disk;
    try { disk = JSON.parse(raw); } catch { return; }
    if (S.isSession(disk) && disk.sig === sess.sig) { sess = disk; savedRaw = raw; }
  };

  let sess = store.get(SESSION_KEY, null);
  if (!S.isSession(sess) || sess.sig !== sig() || S.sessionExpired(sess, Date.now())) sess = build();
  S.resumeSession(sess); // answered before a reload or a look at another view: go on with the next card
  if (deep) { // show the linked card now, once, as this session's next card
    sess.queue = sess.queue.filter((x, j) => j < sess.i || x !== deep);
    sess.queue.splice(sess.i, 0, deep);
    Object.assign(sess, { pinned: deep, done: false, finishedAt: null, updated: Date.now() });
  }
  save();

  const drawFilters = () => {
    $(".filters", root).innerHTML = filterBar(all, f) +
      `<label class="chk" title="${esc(MASTERY_HELP)}"><span>&nbsp;</span><span><input type="checkbox" data-incl ${incl() ? "checked" : ""}> include mastered</span></label>` +
      `<button data-clear>clear</button>`;
    relabel();
  };
  const drawHeader = () => {
    const c = studyCounts(list());
    $(".progress", root).innerHTML = `<span><b>${c.due}</b> due</span><span><b>${c.fresh}</b> new</span><span title="${esc(MASTERY_HELP)}"><b>${c.mastered}</b> mastered</span>` +
      `<span><b>${PROG.reviewedOn()}</b> reviewed today</span><span class="muted">${c.total} in filter</span>`;
    const bar = $(".sessbar", root);
    if (sess.done || !sess.queue.length) { bar.innerHTML = ""; return; }
    const { at, of } = S.sessionProgress(sess);
    const seg = sess.queue.map((id, j) => {
      const r = sess.results[id];
      const cls = j === sess.i ? "cur" : j < sess.i ? (r ? r.last : sess.elsewhere.includes(id) ? "else" : "") : "";
      return `<i class="${cls}"></i>`;
    }).join("");
    const again = S.retrying(sess) ? ` <span class="retry-tag" title="The same puzzle, from the start">· ↻ retry</span>` : "";
    bar.innerHTML = `<span class="sess-n">${sess.retry ? "Retry · " : ""}Card <b>${at}</b> / ${of}${again}</span><span class="segs">${seg}</span>` +
      `<span class="muted small keyhint">Enter / N: next puzzle after answering · 1: retry now · S: skip · ? keys</span>`;
  };

  async function show() {
    const t = claim(); ctl = null;
    const id = S.sessionCurrent(sess, PROG.cards, { includeMastered: incl() });
    save(); drawHeader();
    if (!id) { summary(); return; }
    const pos = DATA.byId.get(id);
    if (!pos) { sess.i++; save(); return show(); } // a card from an older bundle
    let mounted, stale = false;
    // run when the game file is there, right before the card is drawn: progress synced in meanwhile may have settled it
    const live = () => {
      if (!isLive(t)) return false;
      fresh();
      stale = S.peekCurrent(sess, PROG.cards, { includeMastered: incl() }) !== id;
      return !stale;
    };
    const ctx = () => ({ now: Date.now(), dev: PROG.dev, eid: S.randomId(16), card: PROG.card(id) });
    // every action: take over a newer session from another tab, act (the step returns a falsy value when this card is
    // not current any more, and nothing is logged then), and show whatever is current now
    const step = (act) => () => { fresh(); const out = act(); if (out?.event) PROG.record(out.event); save(); show(); };
    const advance = () => S.commitAdvance(sess, id, { now: Date.now() });
    let token = null; // the logged answer a pending auto-advance belongs to
    try {
      const rt = S.retrying(sess, id); // "Retry now" was pressed on this card (also after a reload): resume the retry
      mounted = await mountStudy($(".slot", root), pos, {
        mode: "train", live, reveal: revealFirst && !rt, retry: rt ? { logged: rt.logged } : null,
        onReveal: (r) => {
          fresh();
          const out = S.commitReveal(sess, id, r, ctx());
          if (!out) return false; // answered already (another tab)
          if (out.event) PROG.record(out.event); // the event first, then the session that says it is answered
          save();
          token = { created: sess.created, i: sess.i, id, eid: sess.answered.eid };
          return true;
        },
        onNext: step(advance),
        onAuto: () => {
          fresh();
          if (!isLive(t) || !token || !S.canAutoAdvance(sess, token)) return; // stale: never skip another card
          advance(); save(); show();
        },
        onRetry: step(() => S.commitRetry(sess, id, ctx())),
        onLearnt: () => {
          fresh();
          const out = S.commitLearnt(sess, id, ctx());
          if (out?.event) PROG.record(out.event);
          else if (!PROG.card(id)?.mastered) PROG.record({ id, kind: "learnt" });
          save(); show();
        },
        onSkip: step(() => skipCard(id)),
      });
      if (stale && isLive(t)) { show(); return; }
    } catch (err) { // e.g. its game file failed to load: say so, with a way on, instead of a stuck screen
      console.error(err);
      if (isLive(t)) loadFailed(id, err);
      return;
    }
    revealFirst = false;
    if (isLive(t) && mounted) { current = ctl = mounted; scrollToCard(root); }
  }

  function loadFailed(id, err) {
    $(".slot", root).innerHTML = `<div class="card"><h2>Couldn't load this position</h2>
      <p class="muted small">${esc(id)}: ${esc(err && err.message ? err.message : err)}</p>
      <div class="boardbar"><button class="primary" data-a="load-retry">Retry <kbd>R</kbd></button><button data-a="load-next">Next card <kbd>N</kbd></button></div></div>`;
    current = { key(e) {
      if (e.key === "r" || e.key === "R" || e.key === "Enter") { e.preventDefault(); show(); }
      else if (e.key === "n" || e.key === "N") passFailed(id);
    } };
  }
  function skipCard(id) {
    const now = Date.now(), ok = S.commitSkip(sess, id, { now });
    if (ok) store.set(SKIPS_KEY, { ...skips(), [id]: now });
    return ok;
  }
  const passFailed = (id) => { fresh(); S.commitSkip(sess, id, { now: Date.now() }); save(); show(); }; // move on, no 24 h skip saved

  function summary() {
    const slot = $(".slot", root), n = list().length, c = studyCounts(list());
    const left = S.available(pool(skipped())), held = S.available(pool([])) - left; // held: only a skip keeps them out
    const clearSkips = `<button data-a="clear-skips">Clear skips (${held})</button>`;
    const next = c.nextDue ? `Next review due ${esc(when(c.nextDue))}.` : "";
    const sm = S.sessionSummary(sess, PROG.cards);
    let html;
    if (!n) {
      html = `<div class="card"><h2>No positions match these filters</h2><p class="muted">Change or <button class="mini" data-clear>clear</button> the filters above.</p></div>`;
    } else if (!sess.queue.length && held) {
      html = `<div class="card"><h2>All matching puzzles skipped — clear skips to review them</h2>
        <p class="muted">A skipped puzzle stays away for ${S.SKIP_TTL_MS / S.HOUR} h. ${next}</p><div class="boardbar">${clearSkips}</div></div>`;
    } else if (!sess.queue.length) {
      html = `<div class="card"><h2>All caught up 🎉</h2><p class="muted">Nothing due and nothing new in this filter (${c.mastered} of ${n} mastered). ${next}</p>
        ${c.mastered && !incl() ? `<p class="small muted">Tick “include mastered” above to practise retired positions anyway.</p>` : ""}</div>`;
    } else {
      const stat = (v, l, cls) => `<div class="stat st-${cls}"><div class="v">${v}</div><div class="l">${l}</div></div>`;
      html = `<div class="card summary"><h2>${sess.retry ? "Retry" : "Session"} complete</h2>
        <div class="stats">${stat(sm.clean, "first-try solves", "clean")}${stat(sm.hints, "solved with hints / 2nd try", "hints")}${stat(sm.missed, "missed", "missed")}
          ${stat(sm.skipped, "skipped", "skipped")}${stat(sm.mastered, "newly mastered", "mastered")}</div>
        ${sm.retriedNow ? `<p class="small muted retried-note">${sm.retriedNow} missed card${sm.retriedNow === 1 ? " was" : "s were"} retried on the spot.</p>` : ""}
        ${sm.elsewhere ? `<p class="small muted">${sm.elsewhere} card${sm.elsewhere === 1 ? " was" : "s were"} reviewed or retired elsewhere and dropped from this session.</p>` : ""}
        <div class="boardbar">${left ? `<button class="primary big" data-a="next10">Next ${Math.min(S.SESSION_SIZE, left)} → <kbd>Enter</kbd></button>` : ""}
          ${sm.misses ? `<button data-a="retry-misses">Retry misses (${sm.misses}) <kbd>R</kbd></button>` : ""}${held ? clearSkips : ""}</div>
        <p class="muted small">${left ? `Left in this filter: ${c.due} due · ${c.fresh} new${held ? ` (${held} skipped)` : ""}.` : held ? `Only skipped puzzles are left in this filter. ${next}` : `All caught up 🎉 — nothing due or new in this filter. ${next}`} ${c.mastered} mastered.</p></div>`;
    }
    slot.innerHTML = html;
    current = { key(e) {
      if ((e.key === "Enter" || e.key === "n" || e.key === "N") && left && sess.queue.length) { e.preventDefault(); nextSession(); }
      else if ((e.key === "r" || e.key === "R") && sm.misses) retry();
    } };
  }
  const nextSession = () => { sess = build(); save(); show(); };
  const retry = () => { sess = S.retrySession(sess, Date.now(), PROG.cards); save(); show(); };
  const restart = () => { sess = build(); save(); drawFilters(); show(); };

  root.addEventListener("change", (e) => {
    if (e.target.matches("[data-incl]")) { f.mastered = e.target.checked ? "1" : ""; }
    else { const k = e.target.dataset.f; if (!k) return; f[k] = e.target.value; }
    e.target.blur();
    saveFilters("train", f); restart(); // new filters: new session
  });
  root.addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.matches("[data-clear]")) { for (const k of FILTERS.map(([k]) => k)) f[k] = ""; saveFilters("train", f); restart(); }
    else if (b.dataset.a === "next10") nextSession();
    else if (b.dataset.a === "retry-misses") retry();
    else if (b.dataset.a === "clear-skips") { store.set(SKIPS_KEY, {}); nextSession(); }
    else if (b.dataset.a === "load-retry") show();
    else if (b.dataset.a === "load-next") passFailed(sess.queue[sess.i]);
  });
  onProgress = (why) => {
    drawHeader();
    if (why !== "remote") return;
    if (!ctl) { if (!sess.queue.length) nextSession(); else if (sess.done) summary(); return; }
    if (!ctl.pristine()) return;
    fresh(); // the card on screen is untouched here: was it retired / reviewed elsewhere? then move on
    if (S.answered(sess, ctl.id)) return; // another tab in this browser still owns this card's answer screen
    if (S.peekCurrent(sess, PROG.cards, { includeMastered: incl() }) !== ctl.id) show();
  };
  onResume = () => { // the tab was left open on an untouched card (or a summary) for long: start afresh
    fresh();
    if ((!ctl || ctl.pristine()) && S.sessionExpired(sess, Date.now())) nextSession();
  };
  drawFilters();
  await show();
}

async function viewPosition(root, id, q, t) {
  const s = DATA.byId.get(id);
  if (!s) { root.innerHTML = `<p class="banner bad">Unknown position ${esc(id)}.</p>`; return; }
  const dup = canon(id) !== id ? ` · <span class="muted">same board as <a href="#/pos/${encodeURIComponent(canon(id))}">another position</a>; they share one card</span>` : "";
  root.innerHTML = `<p class="small"><a href="#/positions">← Positions</a> · <a href="#/train">Trainer →</a>${dup}</p><div class="slot"></div>`;
  const key = canon(id);
  let logged = null; // {ok, attempts, hints, grade} logged for this visit: once, at the first reveal
  const log = (r, grade) => { PROG.record({ id: key, kind: "grade", ...r, grade }); logged = { ...r, grade }; };
  const mount = async (retry) => {
    const ctl = await mountStudy($(".slot", root), s, {
      mode: "single", live: () => isLive(t), reveal: !retry && q.get("reveal") === "1", move: retry ? null : q.get("move"), retry,
      onReveal: (r) => {
        if (retry) return false;
        if (r.attempts === 0 && PROG.card(key)?.mastered) return "mastered"; // looking up a mastered card keeps it retired
        log(r, S.suggestGrade(r));
        return true;
      },
      onRetry: () => { // a miss is logged already; retrying a solved card logs one Again
        if (logged && logged.grade !== 1) log(logged, 1);
        mount({ logged: !!logged });
      },
      onLearnt: () => { PROG.record({ id: key, kind: "learnt" }); return true; },
    });
    if (isLive(t) && ctl) current = ctl;
  };
  await mount(null);
}

function viewPositions(root, q) {
  const all = DATA.index.positions, f = readFilters("positions", q);
  let text = q.get("q") || "", sort = "priority", limit = 100, status = "";
  root.innerHTML = `<div class="section-title"><h1>Positions</h1><span class="muted small count"></span></div>
    <div class="filters"><label class="always">Search<input type="search" placeholder="opening, move, tag…" value="${esc(text)}"></label>
    <span class="ff"></span><label>Study<select data-status><option value="">all</option><option value="due">due</option><option value="fresh">new</option><option value="later">scheduled</option><option value="mastered">mastered</option></select></label>
    <label>Sort<select data-sort><option value="priority">priority</option><option value="date">newest</option><option value="loss">win% lost</option></select></label></div>
    <div class="card table-wrap"><table class="list"></table></div>`;
  const relabel = foldFilters(root, () => nActive(f) + (status ? 1 : 0) + (sort !== "priority" ? 1 : 0));
  const stateOf = (id) => { const c = PROG.card(id), now = Date.now(); return !c ? "fresh" : c.mastered ? "mastered" : c.due == null ? "fresh" : c.due <= now ? "due" : "later"; };
  const draw = () => {
    $(".ff", root).innerHTML = filterBar(all, f); relabel();
    const t = text.toLowerCase();
    let list = applyFilters(all, f).filter((p) => !t || [p.opening, p.played_san, p.best_san, p.date, p.idea, ...(p.themes || []), ...p.tags.map(tagLabel)].join(" ").toLowerCase().includes(t));
    if (status) list = list.filter((p) => stateOf(p.id) === status);
    list = [...list].sort(sort === "date" ? (a, b) => b.date.localeCompare(a.date) : sort === "loss" ? (a, b) => b.win_prob_loss - a.win_prob_loss : (a, b) => b.priority - a.priority);
    const sc = studyCounts(DATA.uniq);
    $(".count", root).textContent = `${list.length} of ${all.length} · ${sc.mastered} mastered`;
    const srs = (id) => {
      const st = stateOf(id), c = PROG.card(id);
      const dup = canon(id) !== id ? ` <span class="chip" title="Same board as another position; they share one study card">same board</span>` : "";
      if (st === "mastered") return `<span class="chip good" title="${esc(MASTERY_HELP)}">mastered</span> <button class="mini" data-unretire="${esc(id)}" title="Put it back in the trainer as due now">un-retire</button>${dup}`;
      if (st === "fresh") return `<span class="chip">new</span>${dup}`;
      if (st === "due") return `<span class="chip warn">due</span>${dup}`;
      return `<span class="muted small" title="next review">${new Date(c.due).toLocaleDateString()}</span>${dup}`;
    };
    $(".list", root).innerHTML = `<tr><th>date</th><th>opening</th><th class="r">move</th><th>played</th><th>Stockfish</th><th class="r">win% lost</th><th>type</th><th>tags</th><th>hint</th><th>study</th></tr>` +
      list.slice(0, limit).map((p) => `<tr class="click" data-id="${esc(p.id)}"><td class="num c-date">${p.date}</td><td class="c-open">${esc(p.opening)}</td><td class="r c-mv">${p.move_number}${p.color === "black" ? "…" : "."}</td>
        <td class="c-played">${esc(p.played_san)}</td><td class="c-best"><b>${esc(p.best_san)}</b></td><td class="r c-loss">${Math.round(p.win_prob_loss)}</td><td class="c-type"><span class="chip ${esc(p.classification)}">${esc(p.classification)}</span></td>
        <td class="c-tags">${p.tags.filter((x) => x !== p.phase).map((x) => `<span class="chip">${esc(tagLabel(x))}</span>`).join("")}<span class="chip">${esc(p.phase)}</span></td><td class="hintcell" title="${esc(p.idea || (p.themes || []).join(", "))}">${esc(p.idea || (p.themes || []).join(", ") || "–")}</td><td class="studycell">${srs(p.id)}</td></tr>`).join("") +
      (list.length > limit ? `<tr class="more"><td colspan="10"><button data-more>show all ${list.length}</button></td></tr>` : "");
  };
  root.addEventListener("input", (e) => { if (e.target.type === "search") { text = e.target.value; draw(); } });
  root.addEventListener("change", (e) => {
    if (e.target.dataset.f) { f[e.target.dataset.f] = e.target.value; saveFilters("positions", f); draw(); }
    if (e.target.matches("[data-sort]")) { sort = e.target.value; draw(); }
    if (e.target.matches("[data-status]")) { status = e.target.value; draw(); }
  });
  root.addEventListener("click", (e) => {
    if (e.target.matches("[data-more]")) { limit = 1e9; draw(); return; }
    const un = e.target.closest("[data-unretire]");
    if (un) { PROG.record({ id: canon(un.dataset.unretire), kind: "unretire" }); draw(); return; }
    const tr = e.target.closest("tr[data-id]"); if (tr) location.hash = `#/pos/${encodeURIComponent(tr.dataset.id)}`;
  });
  onProgress = draw;
  draw();
}

async function viewGames(root, q, t) {
  const games = await getGameList();
  if (!isLive(t)) return;
  let text = q.get("q") || "", res = "", onlyPos = false, limit = 100;
  root.innerHTML = `<div class="section-title"><h1>Games</h1><span class="muted small count"></span></div>
    <div class="filters"><label class="always">Search<input type="search" placeholder="opening, opponent, date…" value="${esc(text)}"></label>
    <label>Result<select data-res><option value="">all</option><option>win</option><option>draw</option><option>loss</option></select></label>
    <label>&nbsp;<span><input type="checkbox" data-pos> with study positions</span></label></div>
    <div class="card table-wrap"><table class="list games"></table></div>`;
  const relabel = foldFilters(root, () => (res ? 1 : 0) + (onlyPos ? 1 : 0));
  const draw = () => {
    relabel();
    const t = text.toLowerCase();
    const list = games.filter((g) => (!res || g.result === res) && (!onlyPos || g.positions) && (!t || `${g.opening} ${g.opp} ${g.date} ${g.how}`.toLowerCase().includes(t)));
    $(".count", root).textContent = `${list.length} games`;
    $(".list", root).innerHTML = `<tr><th>date</th><th>colour</th><th>opponent</th><th>result</th><th>opening</th><th class="r">mistakes</th><th class="r">blunders</th><th class="r">study</th></tr>` +
      list.slice(0, limit).map((g) => `<tr class="click" data-uuid="${esc(g.uuid)}"><td class="num c-date">${g.date}</td><td class="c-color">${g.color}</td><td class="c-opp">${esc(g.opp)} <span class="muted">(${g.opp_rating})</span></td>
      <td class="c-res"><span class="chip ${g.result === "win" ? "good" : g.result === "loss" ? "weak" : ""}">${g.result}</span> <span class="muted small">${esc(g.how)}</span></td><td class="c-open">${esc(g.opening)}</td>
      <td class="r c-mist">${g.reviewed ? g.mistakes : "–"}</td><td class="r c-bl">${g.reviewed ? g.blunders : "–"}</td><td class="r c-study">${g.positions || ""}</td></tr>`).join("") +
      (list.length > limit ? `<tr class="more"><td colspan="8"><button data-more>show ${Math.min(500, list.length - limit)} more</button></td></tr>` : "");
  };
  root.addEventListener("input", (e) => { if (e.target.type === "search") { text = e.target.value; draw(); } });
  root.addEventListener("change", (e) => { if (e.target.matches("[data-res]")) res = e.target.value; if (e.target.matches("[data-pos]")) onlyPos = e.target.checked; draw(); });
  root.addEventListener("click", (e) => {
    if (e.target.matches("[data-more]")) { limit += 500; draw(); return; }
    const tr = e.target.closest("tr[data-uuid]"); if (tr) location.hash = gameHash(tr.dataset.uuid);
  });
  draw();
}

async function viewGame(root, uuid, q, t) {
  const g = await getGame(uuid);
  if (!isLive(t)) return;
  const n = g.san.length, me = (i) => sideToMove(g.fens[i]) === g.color;
  const clampPly = (ply) => Number.isInteger(ply) ? Math.max(0, Math.min(n, ply)) : 0;
  let cur = clampPly(Number(q.get("ply")));
  const original = originalGameLink(g.url);
  const players = g.color === "white" ? [`you (${g.rating})`, `${g.opp} (${g.opp_rating})`] : [`${g.opp} (${g.opp_rating})`, `you (${g.rating})`];
  root.innerHTML = `<p class="small"><a href="#/games">← Games</a></p>
    <div class="section-title"><h1>${esc(players[0])} vs ${esc(players[1])}</h1>
    <span class="muted small">${esc(g.date)} · ${esc(g.opening)} · <span class="chip ${g.result === "win" ? "good" : g.result === "loss" ? "weak" : ""}">${esc(g.result)}</span> ${esc(g.how)}${original ? ` · ${original}` : ""}</span></div>
    <div class="study"><div class="boardcol"><div class="bslot"></div>
      <div class="boardbar gamectl"><button data-a="first">⏮</button><button data-a="prev">◀</button><button data-a="next">▶</button><button data-a="last">⏭</button>
      <span class="grow muted small pos"></span><button data-a="flip">⇅ Flip</button></div><div class="legend"></div></div>
    <div class="panel"><div class="card">${g.reviewed ? `<div class="section-title"><h2>Your win chance</h2><span class="muted small">dots = your mistakes / blunders; ringed = study position</span></div><div class="ec"></div>` : `<p class="muted">This game has no local Stockfish review; only the moves are shown.</p>`}</div>
      <div class="card"><div class="handoff"></div><div class="moves"></div></div><div class="here"></div></div></div>`;
  const svg = boardEl(); $(".bslot", root).appendChild(svg);
  const board = new Board(svg, g.color);
  const q4 = { blunder: "??", mistake: "?", inaccuracy: "?!" };
  $(".moves", root).innerHTML = g.san.map((s, i) => {
    const c = g.cls?.[i], black = sideToMove(g.fens[i]) === "black";
    const number = !black || i === 0 ? `<div class="mn">${esc(S.fenMoveLabel(g.fens[i]))}</div>` : "";
    return `${number}${black && i === 0 ? "<div></div>" : ""}<div class="mv ${me(i) ? "me" : ""}" data-i="${i}">${esc(s)}${Object.hasOwn(q4, c) ? `<span class="q ${esc(c)}">${q4[c]}</span>` : ""}</div>`;
  }).join("") + (n && sideToMove(g.fens[n - 1]) === "white" ? "<div></div>" : "");
  function draw() {
    const nextMove = cur < n ? cur : null, flagged = nextMove != null && g.cls && g.cls[nextMove] && me(nextMove) && g.cls[nextMove] !== "inaccuracy";
    const arrows = flagged ? [[g.uci[nextMove], "played"], [g.best_uci[nextMove], "best"]] : [];
    const fen = g.fens[cur];
    board.set({ fen, last: cur ? g.uci[cur - 1] : null, arrows });
    $(".pos", root).textContent = cur ? `after ${S.fenMoveLabel(g.fens[cur - 1], g.san[cur - 1])}` : "start";
    $(".legend", root).innerHTML = flagged ? `<span><i style="background:#d93b3b"></i>your move</span><span><i style="background:#15a12b"></i>Stockfish</span>` : "";
    $$(".mv", root).forEach((el) => el.classList.toggle("cur", +el.dataset.i === cur - 1));
    const curEl = $(".mv.cur", root); if (curEl) { const box = $(".moves", root); box.scrollTop = curEl.offsetTop - box.offsetTop - box.clientHeight / 2; }
    if (g.reviewed) { tip.hide(); $(".ec", root).innerHTML = evalChart(g, cur); bindEval(); }
    let here = "";
    if (g.reviewed && nextMove != null) {
      const i = nextMove, c = g.cls[i], who = me(i) ? "You" : "Opponent";
      here += `<div class="card"><p><b>${esc(S.fenMoveLabel(fen))}</b> ${who} to move · Stockfish ${esc(g.ev[i])} · your win chance ${pct(g.wp[i])}</p>`;
      if (c) here += `<p>${who} played <b>${esc(g.san[i])}</b> — <span class="q ${esc(c)}">${esc(c)}</span>, win chance ${pct(g.wp[i])} → ${pct(g.wp[i + 1])}. Stockfish preferred <b>${esc(g.best_san[i] || "?")}</b>${g.pv?.[i]?.length ? ` <span class="muted small">(${esc(g.pv[i].join(" "))})</span>` : ""}.</p>`;
      else here += `<p class="muted small">Next: ${esc(g.san[i])}${g.best_san[i] && g.best_san[i] !== g.san[i] ? ` (Stockfish: ${esc(g.best_san[i])})` : ""}</p>`;
      here += `</div>`;
    }
    const d = g.positions?.[String(cur)];
    if (d) here += `<div class="card"><div class="section-title"><h2>Study position</h2><a href="#/pos/${encodeURIComponent(d.id)}">Train it →</a></div>
      <p class="small">You played <b style="color:var(--blunder)">${esc(d.played_san)}</b> (${esc(d.eval_before)} → ${esc(d.eval_after)}); Stockfish: <b>${esc(d.best_san)}</b>${d.pv_san?.length ? ` — ${esc(d.pv_san.join(" "))}` : ""}</p>
      <div class="small">${d.tags.filter((t) => t !== d.phase).map((t) => `<span class="chip">${esc(tagLabel(t))}</span>`).join("")}</div>
      <details ${q.get("explain") === "1" ? "open" : ""}><summary>LLM explanation</summary>${explainHtml(d)}</details></div>`;
    $(".handoff", root).innerHTML = analysisHandoff(fen, g.color);
    $(".here", root).innerHTML = here;
    q.set("ply", String(cur));
    history.replaceState(null, "", `${gameHash(uuid)}?${q}`);
  }
  function bindEval() {
    const svg2 = $("#eval-chart", root); if (!svg2) return;
    const W = svg2.viewBox.baseVal.width, L = 30, R = 8;
    const plyAt = (e) => { const b = svg2.getBoundingClientRect(); return Math.round(((((e.clientX - b.left) / b.width) * W - L) / (W - L - R)) * n); };
    const hover = $("[data-hover]", svg2);
    // a tap jumps to that move (the panel then says what happened), so the tooltip is for the mouse only
    hover.addEventListener("pointermove", (e) => { if (e.pointerType !== "mouse") return; const p = clampPly(plyAt(e)); tip.show(e, p ? `${esc(S.fenMoveLabel(g.fens[p - 1], g.san[p - 1]))} · win ${pct(g.wp[p])} · ${esc(g.ev[p])}` : `start · ${esc(g.ev[0])}`); });
    hover.addEventListener("pointerleave", tip.hide);
    hover.addEventListener("click", (e) => go(plyAt(e)));
    $$(".mk", svg2).forEach((m) => m.addEventListener("click", () => go(Number(m.dataset.ply))));
  }
  const go = (k) => { cur = clampPly(k); draw(); };
  // touch: swipe the board sideways to step (left = next move); vertical swipes still scroll the page
  let swipe = null;
  svg.addEventListener("pointerdown", (e) => { if (e.pointerType === "touch") swipe = { x: e.clientX, y: e.clientY }; });
  svg.addEventListener("pointercancel", () => { swipe = null; });
  svg.addEventListener("pointerup", (e) => {
    if (!swipe) return;
    const dx = e.clientX - swipe.x, dy = e.clientY - swipe.y; swipe = null;
    if (Math.abs(dx) > 40 && Math.abs(dx) > 1.5 * Math.abs(dy)) go(cur + (dx < 0 ? 1 : -1));
  });
  const actions = {
    __proto__: null,
    first: () => go(0), prev: () => go(cur - 1), next: () => go(cur + 1), last: () => go(n), flip: () => board.flip(),
    "copy-pgn": (button) => {
      const d = g.positions?.[String(cur)];
      copyStudyPgn(button, {
        fen: g.fens[cur], color: d?.color ?? g.color, hints: d?.hints, pv_san: d?.pv_san?.length ? d.pv_san : g.pv?.[cur],
        best_san: d?.best_san ?? g.best_san?.[cur], played_san: d?.played_san ?? g.san[cur],
        eval_before: d?.eval_before ?? g.ev?.[cur], win_prob_loss: d?.win_prob_loss ?? g.drop?.[cur],
        classification: d?.classification ?? g.cls?.[cur],
      });
    },
  };
  root.addEventListener("click", (e) => {
    const mv = e.target.closest(".mv"); if (mv) return go(+mv.dataset.i + 1);
    const b = e.target.closest("button[data-a]"); if (!b) return;
    actions[b.dataset.a]?.(b);
  });
  current = { key(e) {
    if (e.key === "ArrowRight") { e.preventDefault(); go(cur + 1); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); go(cur - 1); }
    else if (e.key === "Home") { e.preventDefault(); go(0); }
    else if (e.key === "End") { e.preventDefault(); go(n); }
    else if (e.key === "f" || e.key === "F") board.flip();
  } };
  draw();
}

// ------------------------------------------------------------------ router & boot

async function route() {
  const [path, qs] = (location.hash.slice(1) || "/").split("?");
  const parts = path.split("/").filter(Boolean), q = new URLSearchParams(qs || "");
  const root = $("#app"), fresh = root.cloneNode(false);
  root.replaceWith(fresh); // drop old listeners
  const t = claim(); onProgress = onResume = null; tip.hide();
  const name = parts[0] || "dashboard";
  $$(".topbar nav a").forEach((a) => a.classList.toggle("active", a.dataset.nav === (name === "pos" ? "positions" : name === "game" ? "games" : name)));
  try {
    if (name === "dashboard") viewDashboard(fresh);
    else if (name === "train") await viewTrain(fresh, q);
    else if (name === "positions") viewPositions(fresh, q);
    else if (name === "pos") await viewPosition(fresh, decodeURIComponent(parts.slice(1).join("/")), q, t);
    else if (name === "games") await viewGames(fresh, q, t);
    else if (name === "game" && parts.length === 2) await viewGame(fresh, decodeURIComponent(parts[1]), q, t);
    else fresh.innerHTML = `<p class="pad">Not found. <a href="#/">Dashboard</a></p>`;
  } catch (err) {
    console.error(err);
    if (fresh.isConnected) fresh.innerHTML = `<p class="banner bad">${esc(err.message)}</p>`;
  }
  if (fresh.isConnected && name !== "game") scrollToCard(fresh);
}

document.addEventListener("keydown", (e) => {
  if (e.repeat || e.metaKey || e.ctrlKey || e.altKey) return; // held keys never grade twice
  if ($("dialog[open]")) return;
  const el = e.target instanceof Element ? e.target : document.body;
  if (el.closest("input, select, textarea, [contenteditable]")) return;
  if ((e.key === "Enter" || e.key === " ") && el.closest("button, a, summary")) return; // native activation
  if (e.key === "?") { $("#keys").showModal(); return; }
  if (current && current.key) current.key(e);
});

// ------------------------------------------------------------------ sync indicator

function drawSync() {
  const el = $("#sync"); if (!el) return;
  const s = PROG.status, n = s.pending;
  const last = s.lastSync ? new Date(s.lastSync).toLocaleTimeString() : "never";
  let [txt, cls, title] = {
    init: ["sync…", "", "Connecting to the progress server"],
    syncing: ["syncing…", "", "Syncing study progress"],
    synced: ["synced ✓", "ok", `Progress is shared with your other devices through this server. Last sync ${last}. ${PROG.events.length} events · this browser: ${PROG.dev}`],
    local: ["sync: local only", "warn", "This server has no /api/progress (e.g. a plain static server), so progress stays in this browser. Serve with `unblunder web serve` to sync between devices."],
    offline: [`sync: offline${n ? ` · ${n} pending` : ""}`, "warn", `Can't reach the server (${s.error || "network"}); progress is kept here and pushed when it is back. Last sync ${last}.`],
    error: ["sync error", "bad", `${s.error || "error"} · last sync ${last}`],
  }[s.mode] || ["sync", "", ""];
  if (s.rejected) { // refused by the server (or known to be refused): kept and applied here, never pushed again
    const why = Object.entries(s.reasons).sort((a, b) => b[1] - a[1]);
    txt += ` · ${s.rejected} not synced`;
    if (cls === "ok") cls = "warn";
    title += `\n\n${s.rejected} event${s.rejected === 1 ? " stays" : "s stay"} in this browser only (they still count here):\n` +
      why.slice(0, 6).map(([w, k]) => `• ${w}${k > 1 ? ` (${k})` : ""}`).join("\n") + (why.length > 6 ? `\n• … ${why.length - 6} more reasons` : "");
  }
  if (s.storage) { // never hidden by a successful sync: the copy in this browser is behind
    txt = "sync: local storage error"; cls = "bad";
    title = `This browser could not save study progress (${s.storage}). It is kept in memory${s.mode === "local" ? "" : " and still pushed to the server"}, ` +
      `but the saved copy here is behind: free some browser storage, then reload.\n\n${title}`;
  }
  el.textContent = txt; el.className = `sync ${cls}`; el.title = title;
}

async function boot() {
  $("#theme").addEventListener("click", () => {
    const dark = document.documentElement.dataset.theme ? document.documentElement.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.dataset.theme = dark ? "light" : "dark";
    try { localStorage.setItem("cl.theme", document.documentElement.dataset.theme); } catch { /* still apply the theme */ }
  });
  $("#help").addEventListener("click", () => $("#keys").showModal());
  $("#mastery-rule").textContent = MASTERY_HELP;
  try {
    const [index, pieces] = await Promise.all([getJSON("data/index.json"), getJSON("data/pieces.json")]);
    DATA.index = index; installPieces(pieces);
    DATA.canon = S.canonicalMap(index.positions);
    DATA.byId = new Map(index.positions.map((p) => [p.id, p]));
    DATA.uniq = index.positions.filter((p) => DATA.canon.get(p.id) === p.id);
    $("#who").textContent = index.meta.rating == null ? index.meta.user : `${index.meta.user} · ${index.meta.rating}`;
  } catch (err) {
    console.error(err);
    $("#app").innerHTML = `<div class="card"><h2>No data bundle</h2><p>Run <code>uv run unblunder web serve</code> (it builds <code>web/dist/data</code> first).</p><p class="muted small">${esc(err.message)}</p></div>`;
    return;
  }
  PROG.load();
  PROG.onChange((why) => { drawSync(); if (why !== "status" && onProgress) onProgress(why); });
  addEventListener("storage", (e) => { if (e.key === KEYS.log || e.key === null) PROG.refresh(); }); // another tab wrote
  drawSync();
  // wait briefly for the first sync so cards retired on another device are not shown first
  await Promise.race([PROG.sync(), new Promise((r) => setTimeout(r, 1500))]);
  const resync = () => { if (!document.hidden) PROG.sync(); };
  addEventListener("focus", resync);
  addEventListener("online", resync);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { if (PROG.status.pending) PROG.sync(); } else { onResume?.(); resync(); }
  });
  setInterval(resync, 60e3);
  addEventListener("hashchange", route);
  // turning a phone sideways mid-card: bring the board (sized to the height) into view
  matchMedia(LANDSCAPE_PHONE).addEventListener("change", (e) => { if (e.matches) scrollToCard($("#app")); });
  route();
}
boot();
