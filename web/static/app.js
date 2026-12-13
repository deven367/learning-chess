/* Chess study app: dashboard, find-the-move trainer with spaced repetition, positions explorer, game viewer.
   Vanilla JS, no dependencies. Data comes from data/*.json written by `chess-learning web build`. */
"use strict";

// ------------------------------------------------------------------ utilities

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const pct = (x) => (x == null ? "–" : `${Math.round(x)}%`);
const ratio = (a, b) => (b ? `${Math.round((100 * a) / b)}%` : "–");
const clock = (s) => (s == null ? "–" : `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`);
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : "");
const TAG_LABEL = {
  hung_piece: "hung piece", allowed_tactic: "allowed tactic", missed_tactic: "missed tactic", missed_mate: "missed mate",
  allowed_mate: "allowed mate", time_trouble: "time trouble", hasty: "hasty",
};
const tagLabel = (t) => TAG_LABEL[t] || t;
const DATA = { index: null, games: null, cache: new Map() };

async function getJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
  return r.json();
}
async function getGame(uuid) {
  if (!DATA.cache.has(uuid)) DATA.cache.set(uuid, getJSON(`data/games/${encodeURIComponent(uuid)}.json`));
  return DATA.cache.get(uuid);
}
async function getGameList() {
  if (!DATA.games) DATA.games = await getJSON("data/games.json");
  return DATA.games;
}
const store = {
  get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } },
  set(k, v) { localStorage.setItem(k, JSON.stringify(v)); },
};

// ------------------------------------------------------------------ spaced repetition (SM-2 style, localStorage)

const DAY = 86400e3;
const SRS = {
  key: "cl.srs",
  all() { return (this._c ||= store.get(this.key, {})); },
  card(id) { return this.all()[id]; },
  next(card, g) {
    const c = card ? { ...card } : { ease: 2.5, ivl: 0, reps: 0, lapses: 0 };
    if (g === 1) { c.lapses++; c.reps = 0; c.ivl = 0; c.ease = Math.max(1.3, c.ease - 0.2); c.wait = 60e3; }
    else {
      if (g === 2) { c.ivl = Math.max(1, c.ivl * 1.2); c.ease = Math.max(1.3, c.ease - 0.15); }
      else if (g === 3) c.ivl = c.reps === 0 ? 1 : c.reps === 1 ? 3 : c.ivl * c.ease;
      else { c.ivl = c.reps === 0 ? 3 : c.ivl * c.ease * 1.3; c.ease += 0.15; }
      c.reps++; c.wait = c.ivl * DAY;
    }
    return c;
  },
  grade(id, g) {
    const c = this.next(this.card(id), g);
    c.due = Date.now() + c.wait; c.last = Date.now(); delete c.wait;
    this.all()[id] = c; store.set(this.key, this.all());
    const log = store.get("cl.log", {}); const day = new Date().toISOString().slice(0, 10);
    log[day] = (log[day] || 0) + 1; store.set("cl.log", log);
    return c;
  },
  label(id, g) { const w = this.next(this.card(id), g).wait; return w < DAY ? `${Math.round(w / 60e3)} min` : `${Math.round(w / DAY)} d`; },
  reviewedToday() { return store.get("cl.log", {})[new Date().toISOString().slice(0, 10)] || 0; },
};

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
      this.sel = sq; this.drag = { sq, x: e.clientX, y: e.clientY, moved: false };
      this.el.setPointerCapture(e.pointerId); this.draw();
    } else { this.sel = null; this.draw(); }
  }
  move(e) {
    const d = this.drag; if (!d) return;
    if (!d.moved && Math.hypot(e.clientX - d.x, e.clientY - d.y) < 4) return;
    const b = this.el.getBoundingClientRect();
    const x = ((e.clientX - b.left) / b.width) * 800 - 50, y = ((e.clientY - b.top) / b.height) * 800 - 50;
    if (!d.moved) {
      d.moved = true;
      const p = parseFen(this.s.fen)[d.sq];
      const orig = this.el.querySelector(`use[data-sq="${d.sq}"]`); if (orig) orig.style.opacity = ".3";
      d.ghost = document.createElementNS("http://www.w3.org/2000/svg", "use");
      d.ghost.setAttribute("href", `#pc-${p}`); d.ghost.setAttribute("width", 100); d.ghost.setAttribute("height", 100);
      d.ghost.setAttribute("class", "ghost"); this.el.appendChild(d.ghost);
    }
    d.ghost.setAttribute("x", x); d.ghost.setAttribute("y", y);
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
  show(e, html) { const t = $("#tip"); t.innerHTML = html; t.hidden = false; const w = t.offsetWidth; t.style.left = `${Math.min(e.clientX + 14, innerWidth - w - 8)}px`; t.style.top = `${e.clientY + 14}px`; },
  hide() { $("#tip").hidden = true; },
};

// ------------------------------------------------------------------ charts (inline SVG)

function ratingGeom(series, target) {
  const W = 1200, H = 300, L = 44, R = 14, T = 14, B = 26;
  const pts = series.map(([d, r]) => [Date.parse(d), r, d]);
  const x0 = pts[0][0], x1 = pts[pts.length - 1][0];
  const ys = pts.map((p) => p[1]).concat([target]);
  const y0 = Math.floor((Math.min(...ys) - 20) / 50) * 50, y1 = Math.ceil((Math.max(...ys) + 20) / 50) * 50;
  const X = (t) => L + ((t - x0) / (x1 - x0 || 1)) * (W - L - R), Y = (v) => T + (1 - (v - y0) / (y1 - y0)) * (H - T - B);
  return { W, H, L, R, T, B, pts, x0, x1, y0, y1, X, Y };
}
function ratingChart(series, target) {
  if (series.length < 2) return `<p class="muted">Not enough games for a trend.</p>`;
  const { W, H, L, R, T, B, pts, x0, x1, y0, y1, X, Y } = ratingGeom(series, target);
  let g = `<g class="grid">`;
  const step = (y1 - y0) / 50 > 8 ? 100 : 50;
  for (let v = y0; v <= y1; v += step) g += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">${v}</text>`;
  g += `</g>`;
  const years = []; for (let y = new Date(x0).getUTCFullYear() + 1; Date.UTC(y, 0, 1) <= x1; y++) years.push(y);
  const months = years.length >= 2 ? [] : [...Array(24).keys()].map((i) => { const d = new Date(x0); return Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + i + 1, 1); }).filter((t) => t <= x1).filter((_, i, a) => a.length < 9 || i % 3 === 0);
  const ticks = years.length >= 2 ? years.map((y) => [Date.UTC(y, 0, 1), String(y)]) : months.map((t) => [t, new Date(t).toISOString().slice(0, 7)]);
  for (const [t, l] of ticks) g += `<text x="${X(t)}" y="${H - 6}" text-anchor="middle">${l}</text>`;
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
  const { W, L, R, pts, x0, x1, Y } = ratingGeom(series, DATA.index.meta.target);
  const [line, dot] = [$(".cross", svg), $(".dot", svg)];
  const hover = $("[data-hover]", svg);
  hover.addEventListener("mousemove", (e) => {
    const b = svg.getBoundingClientRect(), vx = ((e.clientX - b.left) / b.width) * W;
    const t = x0 + ((vx - L) / (W - L - R)) * (x1 - x0);
    let best = pts[0]; for (const p of pts) if (Math.abs(p[0] - t) < Math.abs(best[0] - t)) best = p;
    const px = L + ((best[0] - x0) / (x1 - x0 || 1)) * (W - L - R);
    line.setAttribute("x1", px); line.setAttribute("x2", px); line.setAttribute("visibility", "visible");
    dot.setAttribute("cx", px); dot.setAttribute("cy", Y(best[1])); dot.setAttribute("visibility", "visible");
    tip.show(e, `<b>${best[1]}</b> · ${best[2]}`);
  });
  hover.addEventListener("mouseleave", () => { tip.hide(); line.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); });
}

function evalChart(g, cursor) {
  const W = 760, H = 170, L = 30, R = 8, T = 8, B = 18, n = g.wp.length - 1;
  const X = (i) => L + (i / Math.max(n, 1)) * (W - L - R), Y = (v) => T + (1 - v / 100) * (H - T - B);
  const line = g.wp.map((v, i) => `${i ? "L" : "M"}${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join("");
  const area = `${line}L${X(n)},${Y(50)}L${X(0)},${Y(50)}Z`;
  let marks = "";
  g.cls.forEach((c, i) => {
    const mine = (i % 2 === 0) === (g.color === "white");
    if (!mine || (c !== "mistake" && c !== "blunder")) return;
    const crit = g.positions[String(i)] ? " crit" : "";
    marks += `<circle class="mk ${c}${crit}" data-ply="${i}" cx="${X(i + 1)}" cy="${Y(g.wp[i + 1])}" r="${c === "blunder" ? 6.5 : 5}"><title>${moveLabel(i, g.san[i])} ${c}</title></circle>`;
  });
  let grid = `<g class="grid">`;
  for (const v of [0, 25, 50, 75, 100]) grid += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${L - 5}" y="${Y(v) + 4}" text-anchor="end">${v}</text>`;
  for (let m = 10; m * 2 <= n; m += 10) grid += `<text x="${X(m * 2)}" y="${H - 4}" text-anchor="middle">${m}</text>`;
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
const moveLabel = (i, san) => `${Math.floor(i / 2) + 1}${i % 2 ? "…" : "."}${san}`;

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
  return `<div class="explain ${ex.source}">${head}${paras}${note}${line}${prom}${evalNote}</div>`;
}

// ------------------------------------------------------------------ progressive hints

const GRADES = ["again", "hard", "good", "easy"];
const FULL_KEY = "cl.fullAnalysis"; // remembers whether the long model analysis <details> is open
const HINT_DEPTH = 18; // `chess-learning hints` default depth; hints.jsonl rows don't record it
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

async function mountStudy(slot, summary, opts = {}) {
  const g = await getGame(summary.uuid);
  const root = document.createElement("div"); // fresh element per mount so listeners never pile up
  slot.replaceChildren(root);
  const d = g.positions[String(summary.ply)];
  if (!d) { root.innerHTML = `<p class="banner bad">Position ${esc(summary.id)} is missing from its game file — rebuild the bundle.</p>`; return null; }
  root.innerHTML = `<div class="study"><div class="boardcol"><div class="bslot"></div>
      <div class="boardbar"><button data-a="prev" title="←">◀</button><button data-a="next" title="→">▶</button>
      <span class="grow muted small stepinfo"></span><button data-a="flip" title="F">⇅ Flip</button></div>
      <div class="legend"></div></div><div class="panel"></div></div>`;
  const svg = boardEl(); $(".bslot", root).appendChild(svg);
  const board = new Board(svg, d.color);
  const st = { revealed: false, you: null, step: 0, hint: false, graded: null, nh: 0 };
  const levels = hintLevels(d.hints); // progressive hints available for this position (empty without work/hints.jsonl)
  const hintsUsed = () => (levels.length ? st.nh : st.hint ? 1 : 0);
  const solved = () => !!st.you && st.you === d.best_uci;
  function nextHint() {
    if (st.revealed) return;
    if (!levels.length) st.hint = true; // legacy: highlight the piece to move
    else if (st.nh < levels.length) { st.nh++; if (levels[st.nh - 1].k === "piece") st.hint = true; }
    else return;
    drawPanel(); drawBoard();
  }
  const prevMove = d.ply > 0 && g.uci ? g.uci[d.ply - 1] : null;
  const side = cap(d.color);

  function drawBoard() {
    if (!st.revealed) {
      board.set({ fen: d.fen, last: prevMove, hint: st.hint && d.best_uci ? d.best_uci.slice(0, 2) : null, arrows: st.you ? [[st.you, "you"]] : [] });
      board.setInput(d.legal, onUserMove);
    } else {
      board.setInput(null, null);
      if (st.step === 0) {
        const arrows = [[d.played_uci, "played"], [d.best_uci, "best"]];
        if (st.you && st.you !== d.best_uci && st.you !== d.played_uci) arrows.push([st.you, "you"]);
        board.set({ fen: d.fen, last: prevMove, arrows });
      } else {
        board.set({ fen: d.pv_fens[st.step - 1], last: d.pv_uci[st.step - 1], arrows: d.pv_uci[st.step] ? [[d.pv_uci[st.step], "next"]] : [] });
      }
    }
    $(".stepinfo", root).textContent = st.revealed ? (st.step ? `Stockfish line: move ${st.step}/${d.pv_uci.length}` : "Position before your move") : "";
    $$(".pv button", root).forEach((b) => b.classList.toggle("on", +b.dataset.step === st.step));
    $(".legend", root).innerHTML = st.revealed
      ? `<span><i style="background:#15a12b"></i>Stockfish</span><span><i style="background:#d93b3b"></i>your game move</span>${st.you && st.you !== d.best_uci && st.you !== d.played_uci ? `<span><i style="background:#2f7ed8"></i>your try</span>` : ""}`
      : `<span>Drag or click a piece to answer.</span>`;
  }
  function onUserMove(uci) { st.you = uci; reveal(); }
  function reveal() { if (st.revealed) return; st.revealed = true; st.step = 0; drawPanel(); drawBoard(); }
  function stepTo(k) { if (!st.revealed) return; st.step = Math.max(0, Math.min(d.pv_uci.length, k)); drawBoard(); }

  function verdict() {
    if (!st.you) return `<div class="banner neutral">Revealed. Stockfish plays <b>${esc(d.best_san)}</b>.</div>`;
    const san = d.legal[st.you] || st.you;
    if (st.you === d.best_uci) return `<div class="banner ok">✓ Correct — ${esc(san)} is Stockfish's move.</div>`;
    if (st.you === d.played_uci) return `<div class="banner bad">✗ ${esc(san)} is the move you played in the game — it dropped your win chance by ${Math.round(d.win_prob_loss)} points. Stockfish: <b>${esc(d.best_san)}</b>.</div>`;
    return `<div class="banner bad">✗ ${esc(san)} is not Stockfish's choice (<b>${esc(d.best_san)}</b>). This bundle only has engine numbers for the best move and your game move, so other tries can't be scored.</div>`;
  }
  function drawPanel() {
    const P = $(".panel", root);
    const ctx = `<p class="muted small">${esc(d.opening)} · ${esc(d.date)} · you ${d.rating} vs ${d.opponent_rating} · move ${d.move_number} · ${esc(d.phase)} · clock ${clock(d.clock_seconds)}</p>`;
    const tags = d.tags.filter((t) => t !== d.phase).map((t) => `<span class="chip">${esc(tagLabel(t))}</span>`).join("");
    const links = `<p class="small"><a href="#/game/${encodeURIComponent(d.uuid)}?ply=${d.ply}">Open in game viewer</a> · <a href="${esc(d.game_url)}" target="_blank" rel="noopener">chess.com game ↗</a></p>`;
    if (!st.revealed) {
      P.innerHTML = `<div class="card"><p class="prompt">${side} to move — find the best move</p>${ctx}
        <div class="facts"><div class="fact"><div class="l">Stockfish eval</div><div class="v">${esc(d.eval_before)}</div></div>
        <div class="fact"><div class="l">Your win chance</div><div class="v">${pct(d.win_prob_before)}</div></div>
        <div class="fact"><div class="l">In the game</div><div class="v"><span class="chip ${d.classification}">${esc(d.classification)}</span></div></div></div>
        ${hintStrip()}</div>`;
    } else {
      const pv = d.pv_san.map((s, i) => {
        const ply = d.ply + i, num = ply % 2 === 0 ? `<span class="mn">${Math.floor(ply / 2) + 1}.</span>` : i === 0 ? `<span class="mn">${Math.floor(ply / 2) + 1}…</span>` : "";
        return `${num}<button data-step="${i + 1}">${esc(s)}</button>`;
      }).join("");
      const hasEx = d.explain && !(d.explain.source === "guided" && d.explain.match === "none");
      const pref = store.get(FULL_KEY, null), open = pref ?? !d.hints; // without hints the prose is the only explanation
      const full = hasEx
        ? `<details class="card full" ${open ? "open" : ""}><summary>Full model analysis <span class="muted">(long, may contain errors)</span></summary>${explainHtml(d)}</details>`
        : `<div class="card">${explainHtml(d)}</div>`;
      P.innerHTML = `${answerCard()}
        <div class="card"><h3>Stockfish line <span class="muted small">(◀ ▶ or ← → to play it)</span></h3>
        <div class="pv"><button data-step="0">start</button>${pv}</div>
        <div class="facts"><div class="fact"><div class="l">Win chance</div><div class="v">${pct(d.win_prob_before)} → ${pct(d.win_prob_after)} <span class="small" style="color:var(--blunder)">−${Math.round(d.win_prob_loss)}</span></div></div>
        <div class="fact"><div class="l">Review eval <span title="depth-13 review; the answer card uses depth 18">(d13)</span></div><div class="v">${esc(d.eval_before)} → ${esc(d.eval_after)}</div></div></div>
        ${ctx}<div class="small">${tags}</div>${links}</div>${full}`;
    }
  }
  function hintStrip() {
    if (!levels.length) {
      return `<p class="muted small">You went wrong here in the game. Drag or click a piece to answer, or reveal.</p>
        <div class="boardbar"><button data-a="hint">Hint <kbd>H</kbd></button><button class="primary" data-a="reveal">Reveal <kbd>Space</kbd></button></div>`;
    }
    const shown = levels.slice(0, st.nh).map((l) => `<li class="hint-${l.k}"><span class="hl">${l.label}</span><span class="hv">${l.html}</span></li>`).join("");
    const dots = levels.map((_, i) => `<i class="${i < st.nh ? "on" : ""}"></i>`).join("");
    const done = st.nh >= levels.length;
    return `<div class="hints"><div class="hints-head"><b>Hints</b><span class="dots" title="${st.nh} of ${levels.length} hints used">${dots}</span>
        <span class="muted small">${st.nh ? `${st.nh} of ${levels.length}` : "try it first, then peek one at a time"}</span></div>
      ${shown ? `<ul class="hint-list">${shown}</ul>` : ""}
      <div class="boardbar"><button data-a="hint" ${done ? "disabled" : ""}>${done ? "No more hints" : `Hint ${st.nh + 1}/${levels.length} · ${levels[st.nh].label.toLowerCase()}`} <kbd>H</kbd></button>
      <button class="primary" data-a="reveal">Show answer <kbd>Space</kbd></button></div></div>`;
  }
  function answerCard() {
    const h = d.hints, n = hintsUsed();
    const idea = h?.answer?.idea ? `<p class="ans-idea">${esc(cap(h.answer.idea))}</p>` : "";
    const nums = h?.outcome ? `${esc(h.outcome)} <span class="src" title="Hint numbers come from a depth-18 Stockfish run; the review numbers lower down are depth 13">Stockfish d${HINT_DEPTH}</span>` : `${esc(d.eval_before)} <span class="src">review d13</span>`;
    let why;
    if (h?.why_not) {
      const wn = h.why_not.trim(), tok = wn.split(/\s+/)[0], rest = wn.slice(tok.length).trim();
      why = tok.replace(/[?!+#]+$/, "") === d.played_san.replace(/[?!+#]+$/, "") ? `<b>${esc(tok)}</b> ${esc(rest)}` : `<b>${esc(d.played_san)}</b> — ${esc(wn)}`;
    } else why = `<b>${esc(d.played_san)}</b> <span class="muted">${esc(d.eval_after)}, −${Math.round(d.win_prob_loss)} win%</span>`;
    let grades = "";
    if (opts.grade !== false) {
      const sg = suggestGrade();
      const who = who0();
      const used = n === 0 ? "without hints" : `with ${n} hint${n === 1 ? "" : "s"}`;
      grades = `<div class="grade-row"><div class="gr-head"><b>${who} ${used}</b><span class="muted small">suggested: ${cap(GRADES[sg - 1])} — you choose</span></div>
        <div class="grades">${GRADES.map((nm, i) => `<button class="${nm} ${i + 1 === sg ? "suggest" : ""}" data-g="${i + 1}"><span>${i + 1} · ${cap(nm)}</span><small>${SRS.label(d.id, i + 1)}</small></button>`).join("")}</div>
        ${st.graded ? `<p class="muted small">Saved: next review in ${esc(st.graded)}.</p>` : ""}</div>`;
    } else if (n) grades = `<p class="muted small">${who0()} with ${n} hint${n === 1 ? "" : "s"}.</p>`;
    return `<div class="card answer">${st.you ? verdict() : ""}
      <div class="ans"><span class="ans-san">${esc(d.best_san)}</span><span class="ans-nums">${nums}</span></div>${idea}
      <p class="ans-why">Your move: ${why}</p>${grades}</div>`;
  }
  const who0 = () => (!st.you ? "Revealed" : solved() ? "Solved" : "Missed");
  // 0 hints → Easy, 1–2 → Good, 3+ → Hard; not solved → Again. A suggestion only: nothing is graded automatically.
  function suggestGrade() { if (!solved()) return 1; const n = hintsUsed(); return n === 0 ? 4 : n <= 2 ? 3 : 2; }
  root.addEventListener("toggle", (e) => { if (e.target.matches("details.full")) store.set(FULL_KEY, e.target.open); }, true);
  root.addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    if (b.dataset.step != null) stepTo(+b.dataset.step);
    else if (b.dataset.g) grade(+b.dataset.g);
    else ({ prev: () => stepTo(st.step - 1), next: () => stepTo(st.step + 1), flip: () => board.flip(), reveal, hint: nextHint }[b.dataset.a] || (() => {}))();
  });
  function grade(k) {
    if (!st.revealed) return;
    const c = SRS.grade(d.id, k);
    st.graded = c.ivl ? `${Math.round(c.ivl)} d` : "1 min";
    if (opts.onGraded) opts.onGraded(d.id, k); else drawPanel();
  }
  drawPanel(); drawBoard();
  if (opts.move && d.legal[opts.move]) onUserMove(opts.move); // deep link: #/pos/<id>?move=e2e4
  else if (opts.reveal) reveal();
  return {
    key(e) {
      if (e.key === " ") { e.preventDefault(); reveal(); }
      else if (e.key === "ArrowRight") stepTo(st.step + 1);
      else if (e.key === "ArrowLeft") stepTo(st.step - 1);
      else if (/^[1-4]$/.test(e.key)) grade(+e.key);
      else if (e.key === "h" || e.key === "H") nextHint();
      else if (e.key === "f" || e.key === "F") board.flip();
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
function readFilters(q) {
  const f = store.get("cl.filters", {});
  for (const [k] of FILTERS) if (q.has(k)) f[k] = q.get(k);
  return f;
}

// ------------------------------------------------------------------ views

let current = null; // { key(e) } of the active view

function viewDashboard(root) {
  const I = DATA.index, m = I.meta, t = I.time, c = I.conversion, ts = I.tactics;
  const due = I.positions.filter((p) => { const k = SRS.card(p.id); return !k || k.due <= Date.now(); }).length;
  const kpis = [
    [m.rating ?? "–", `current rapid rating (${m.rating_date || "–"})`], [m.peak ?? "–", `peak (${m.peak_date || "–"})`],
    [m.rating != null ? m.target - m.rating : "–", `points to ${m.target}`], [m.reviewed, `games reviewed of ${m.games}`],
    [m.per100.blunder, "blunders per 100 moves"], [due, "positions due to study"],
  ].map(([v, l]) => `<div class="kpi"><div class="v">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join("");
  const FIX_LINK = { "Stop hanging pieces": "tag=hung_piece", "Spot the opponent's tactics": "tag=allowed_tactic", "Punish your opponent's mistakes": "tag=missed_tactic",
    "Manage the clock": "tag=time_trouble", "Slow down in critical moments": "tag=hasty", "Endgame technique": "phase=endgame",
    "Middlegame calculation": "phase=middlegame", "Opening play": "phase=opening" };
  const top5 = I.top5.map((f, i) => `<div class="fix"><div class="n">${i + 1}</div><div><b>${esc(f.title)}</b></div>
    <div class="pts">${f.points.toFixed(1)}<small>pts / 100 games</small></div><div class="ev">${esc(f.evidence)} · ${f.games} games</div>
    <div class="adv">${esc(f.advice)} ${FIX_LINK[f.title] ? `<a href="#/train?${FIX_LINK[f.title]}">Train these →</a>` : ""}</div></div>`).join("") || `<p class="muted">No reviewed games.</p>`;
  const maxP = Math.max(1, ...I.phases.map((p) => +p.blunder || 0), ...I.phases.map((p) => +p.mistake || 0));
  const barCell = (v) => `<td class="r"><span class="bar" style="width:${(60 * (+v || 0)) / maxP}px"></span>${esc(v)}</td>`;
  const phases = `<table><tr><th>phase</th><th class="r">moves</th><th class="r">inacc./100</th><th class="r">mistakes/100</th><th class="r">blunders/100</th><th class="r">avg win% lost</th></tr>
    ${I.phases.map((p) => `<tr class="click" onclick="location.hash='#/train?phase=${p.phase}'"><td>${p.phase}</td><td class="r">${p.moves}</td><td class="r">${p.inaccuracy}</td>${barCell(p.mistake)}${barCell(p.blunder)}<td class="r">${p.avg_drop}</td></tr>`).join("")}</table>`;
  const openTable = (color) => `<div><h3>As ${cap(color)}</h3><div class="table-wrap"><table><tr><th>opening</th><th class="r">games</th><th class="r">score</th><th class="r">errors/100</th></tr>
    ${(I.openings[color] || []).map((o) => `<tr><td>${esc(o.family)} ${o.flag ? `<span class="chip weak">weak</span>` : ""}</td><td class="r">${o.n}</td><td class="r">${Math.round(o.score * 100)}%</td><td class="r">${o.err100 ?? "–"}</td></tr>`).join("")}</table></div></div>`;
  const spent = Object.entries(t.spent_by_phase).map(([k, v]) => `${k} ${v}s`).join(" · ");
  const losses = Object.entries(I.endings.losses || {}).slice(0, 6).map(([k, v]) => `<span class="chip">${esc(k)} ${v}</span>`).join("");
  root.innerHTML = `<div class="section-title"><h1>Road to ${m.target} — ${esc(m.user)}</h1><span class="muted small">built ${esc(m.generated)}</span></div>
    <div class="kpis">${kpis}</div>
    <div class="card"><div class="section-title"><h2>Rating</h2><span class="muted small">daily closing rapid rating, dashed line = target</span></div>${ratingChart(I.rating, m.target)}</div>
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
          ${c.thrown_games.length ? `<details><summary>Recent thrown-away wins (${c.thrown_games.length})</summary><ul class="small">${c.thrown_games.map((x) => `<li><a href="#/game/${x.uuid}">${x.date} · ${esc(x.opening)} · ${x.result}</a></li>`).join("")}</ul></details>` : ""}</div>
      </div></div>
    <div class="card" style="margin-top:1rem"><h2>Openings</h2><p class="muted small">Families with enough games; <span class="chip weak">weak</span> = scores ≥5 points below your average with that colour.</p>
      <div class="grid g2">${openTable("white")}${openTable("black")}</div></div>
    <p class="muted small" style="margin-top:1rem">Explanations: ${m.explanations.guided} guided (LLM explains Stockfish's move), ${m.explanations.unguided} unguided (model's own pick). Stockfish evals are authoritative; model text can be wrong.</p>`;
  bindRatingHover($("#rating-chart"), I.rating);
}

function nextCard(list, skipId) {
  const now = Date.now();
  const due = [], fresh = [], ahead = [];
  for (const p of list) {
    const c = SRS.card(p.id);
    if (!c) fresh.push(p); else if (c.due <= now) due.push([c.due, p]); else if (c.due <= now + 20 * 60e3) ahead.push([c.due, p]);
  }
  due.sort((a, b) => a[0] - b[0]); ahead.sort((a, b) => a[0] - b[0]);
  const queue = [...due.map((x) => x[1]), ...fresh, ...ahead.map((x) => x[1])];
  const pick = queue.find((p) => p.id !== skipId) || queue[0] || null;
  return { pick, due: due.length, fresh: fresh.length, ahead: ahead.length };
}

async function viewTrain(root, q) {
  const all = DATA.index.positions;
  const f = readFilters(q);
  let lastId = null;
  root.innerHTML = `<div class="section-title"><h1>Trainer</h1><div class="progress"></div></div><div class="filters"></div><div class="slot"></div>`;
  const drawFilters = () => { $(".filters", root).innerHTML = filterBar(all, f) + `<button data-clear>clear</button>`; };
  async function next(forceId) {
    const list = applyFilters(all, f);
    const { pick, due, fresh, ahead } = nextCard(list, lastId);
    const card = forceId ? all.find((p) => p.id === forceId) || pick : pick;
    $(".progress", root).innerHTML = `<span><b>${due}</b> due</span><span><b>${fresh}</b> new</span><span><b>${ahead}</b> learning</span><span><b>${SRS.reviewedToday()}</b> reviewed today</span><span class="muted">${list.length} in filter</span>`;
    const slot = $(".slot", root);
    if (!card) {
      const later = list.map((p) => SRS.card(p.id)?.due).filter(Boolean).sort((a, b) => a - b)[0];
      slot.innerHTML = `<div class="card"><h2>All caught up 🎉</h2><p class="muted">${list.length ? `Next review ${later ? new Date(later).toLocaleString() : "–"}.` : "No positions match these filters."}</p></div>`;
      current = null; return;
    }
    current = await mountStudy(slot, card, { reveal: q.get("reveal") === "1" && !lastId, onGraded: (id) => { lastId = id; next(); } });
  }
  root.addEventListener("change", (e) => {
    const k = e.target.dataset.f; if (!k) return;
    f[k] = e.target.value; store.set("cl.filters", f); lastId = null; next();
  });
  root.addEventListener("click", (e) => { if (e.target.matches("[data-clear]")) { for (const k in f) f[k] = ""; store.set("cl.filters", f); drawFilters(); next(); } });
  drawFilters();
  await next(q.get("id"));
}

async function viewPosition(root, id, q) {
  const s = DATA.index.positions.find((p) => p.id === id);
  if (!s) { root.innerHTML = `<p class="banner bad">Unknown position ${esc(id)}.</p>`; return; }
  root.innerHTML = `<p class="small"><a href="#/positions">← Positions</a></p><div class="slot"></div>`;
  current = await mountStudy($(".slot", root), s, { reveal: q.get("reveal") === "1", move: q.get("move") });
}

function viewPositions(root, q) {
  const all = DATA.index.positions, f = readFilters(q);
  let text = q.get("q") || "", sort = "priority", limit = 100;
  root.innerHTML = `<div class="section-title"><h1>Positions</h1><span class="muted small count"></span></div>
    <div class="filters"><label>Search<input type="search" placeholder="opening, move, tag…" value="${esc(text)}"></label>
    <span class="ff"></span><label>Sort<select data-sort><option value="priority">priority</option><option value="date">newest</option><option value="loss">win% lost</option></select></label></div>
    <div class="card table-wrap"><table class="list"></table></div>`;
  const draw = () => {
    $(".ff", root).innerHTML = filterBar(all, f);
    const t = text.toLowerCase();
    let list = applyFilters(all, f).filter((p) => !t || [p.opening, p.played_san, p.best_san, p.date, p.idea, ...(p.themes || []), ...p.tags.map(tagLabel)].join(" ").toLowerCase().includes(t));
    list = [...list].sort(sort === "date" ? (a, b) => b.date.localeCompare(a.date) : sort === "loss" ? (a, b) => b.win_prob_loss - a.win_prob_loss : (a, b) => b.priority - a.priority);
    $(".count", root).textContent = `${list.length} of ${all.length}`;
    const srs = (id) => { const c = SRS.card(id); return !c ? `<span class="chip">new</span>` : c.due <= Date.now() ? `<span class="chip warn">due</span>` : `<span class="muted small">${new Date(c.due).toLocaleDateString()}</span>`; };
    $(".list", root).innerHTML = `<tr><th>date</th><th>opening</th><th class="r">move</th><th>played</th><th>Stockfish</th><th class="r">win% lost</th><th>type</th><th>tags</th><th>hint</th><th>review</th></tr>` +
      list.slice(0, limit).map((p) => `<tr class="click" data-id="${esc(p.id)}"><td class="num">${p.date}</td><td>${esc(p.opening)}</td><td class="r">${p.move_number}${p.color === "black" ? "…" : "."}</td>
        <td>${esc(p.played_san)}</td><td><b>${esc(p.best_san)}</b></td><td class="r">${Math.round(p.win_prob_loss)}</td><td><span class="chip ${p.classification}">${p.classification}</span></td>
        <td>${p.tags.filter((x) => x !== p.phase).map((x) => `<span class="chip">${esc(tagLabel(x))}</span>`).join("")}<span class="chip">${p.phase}</span></td><td class="hintcell" title="${esc(p.idea || (p.themes || []).join(", "))}">${esc(p.idea || (p.themes || []).join(", ") || "–")}</td><td>${srs(p.id)}</td></tr>`).join("") +
      (list.length > limit ? `<tr><td colspan="10"><button data-more>show all ${list.length}</button></td></tr>` : "");
  };
  root.addEventListener("input", (e) => { if (e.target.type === "search") { text = e.target.value; draw(); } });
  root.addEventListener("change", (e) => {
    if (e.target.dataset.f) { f[e.target.dataset.f] = e.target.value; store.set("cl.filters", f); draw(); }
    if (e.target.matches("[data-sort]")) { sort = e.target.value; draw(); }
  });
  root.addEventListener("click", (e) => {
    if (e.target.matches("[data-more]")) { limit = 1e9; draw(); return; }
    const tr = e.target.closest("tr[data-id]"); if (tr) location.hash = `#/pos/${encodeURIComponent(tr.dataset.id)}`;
  });
  draw();
}

async function viewGames(root, q) {
  const games = await getGameList();
  let text = q.get("q") || "", res = "", onlyPos = false, limit = 100;
  root.innerHTML = `<div class="section-title"><h1>Games</h1><span class="muted small count"></span></div>
    <div class="filters"><label>Search<input type="search" placeholder="opening, opponent, date…" value="${esc(text)}"></label>
    <label>Result<select data-res><option value="">all</option><option>win</option><option>draw</option><option>loss</option></select></label>
    <label>&nbsp;<span><input type="checkbox" data-pos> with study positions</span></label></div>
    <div class="card table-wrap"><table class="list"></table></div>`;
  const draw = () => {
    const t = text.toLowerCase();
    const list = games.filter((g) => (!res || g.result === res) && (!onlyPos || g.positions) && (!t || `${g.opening} ${g.opp} ${g.date} ${g.how}`.toLowerCase().includes(t)));
    $(".count", root).textContent = `${list.length} games`;
    $(".list", root).innerHTML = `<tr><th>date</th><th>colour</th><th>opponent</th><th>result</th><th>opening</th><th class="r">mistakes</th><th class="r">blunders</th><th class="r">study</th></tr>` +
      list.slice(0, limit).map((g) => `<tr class="click" data-uuid="${g.uuid}"><td class="num">${g.date}</td><td>${g.color}</td><td>${esc(g.opp)} <span class="muted">(${g.opp_rating})</span></td>
      <td><span class="chip ${g.result === "win" ? "good" : g.result === "loss" ? "weak" : ""}">${g.result}</span> <span class="muted small">${esc(g.how)}</span></td><td>${esc(g.opening)}</td>
      <td class="r">${g.reviewed ? g.mistakes : "–"}</td><td class="r">${g.reviewed ? g.blunders : "–"}</td><td class="r">${g.positions || ""}</td></tr>`).join("") +
      (list.length > limit ? `<tr><td colspan="8"><button data-more>show ${Math.min(500, list.length - limit)} more</button></td></tr>` : "");
  };
  root.addEventListener("input", (e) => { if (e.target.type === "search") { text = e.target.value; draw(); } });
  root.addEventListener("change", (e) => { if (e.target.matches("[data-res]")) res = e.target.value; if (e.target.matches("[data-pos]")) onlyPos = e.target.checked; draw(); });
  root.addEventListener("click", (e) => {
    if (e.target.matches("[data-more]")) { limit += 500; draw(); return; }
    const tr = e.target.closest("tr[data-uuid]"); if (tr) location.hash = `#/game/${tr.dataset.uuid}`;
  });
  draw();
}

async function viewGame(root, uuid, q) {
  const g = await getGame(uuid);
  const n = g.san.length, me = (i) => (i % 2 === 0) === (g.color === "white");
  let cur = q.has("ply") ? Math.max(0, Math.min(n, +q.get("ply"))) : 0;
  const players = g.color === "white" ? [`you (${g.rating})`, `${g.opp} (${g.opp_rating})`] : [`${g.opp} (${g.opp_rating})`, `you (${g.rating})`];
  root.innerHTML = `<p class="small"><a href="#/games">← Games</a></p>
    <div class="section-title"><h1>${esc(players[0])} vs ${esc(players[1])}</h1>
    <span class="muted small">${g.date} · ${esc(g.opening)} · <span class="chip ${g.result === "win" ? "good" : g.result === "loss" ? "weak" : ""}">${g.result}</span> ${esc(g.how)} · <a href="${esc(g.url)}" target="_blank" rel="noopener">chess.com ↗</a></span></div>
    <div class="study"><div class="boardcol"><div class="bslot"></div>
      <div class="boardbar"><button data-a="first">⏮</button><button data-a="prev">◀</button><button data-a="next">▶</button><button data-a="last">⏭</button>
      <span class="grow muted small pos"></span><button data-a="flip">⇅ Flip</button></div><div class="legend"></div></div>
    <div class="panel"><div class="card">${g.reviewed ? `<div class="section-title"><h2>Your win chance</h2><span class="muted small">dots = your mistakes / blunders; ringed = study position</span></div><div class="ec"></div>` : `<p class="muted">This game has no local Stockfish review; only the moves are shown.</p>`}</div>
      <div class="card"><div class="moves"></div></div><div class="here"></div></div></div>`;
  const svg = boardEl(); $(".bslot", root).appendChild(svg);
  const board = new Board(svg, g.color);
  const q4 = { blunder: "??", mistake: "?", inaccuracy: "?!" };
  $(".moves", root).innerHTML = g.san.map((s, i) => {
    const c = g.cls ? g.cls[i] : null;
    return `${i % 2 === 0 ? `<div class="mn">${i / 2 + 1}.</div>` : ""}<div class="mv ${me(i) ? "me" : ""}" data-i="${i}">${esc(s)}${c ? `<span class="q ${c}">${q4[c]}</span>` : ""}</div>`;
  }).join("") + (n % 2 ? "<div></div>" : "");
  function draw() {
    const nextMove = cur < n ? cur : null, flagged = nextMove != null && g.cls && g.cls[nextMove] && me(nextMove) && g.cls[nextMove] !== "inaccuracy";
    const arrows = flagged ? [[g.uci[nextMove], "played"], [g.best_uci[nextMove], "best"]] : [];
    board.set({ fen: g.fens[cur], last: cur ? g.uci[cur - 1] : null, arrows });
    $(".pos", root).textContent = cur ? `after ${moveLabel(cur - 1, g.san[cur - 1])}` : "start";
    $(".legend", root).innerHTML = flagged ? `<span><i style="background:#d93b3b"></i>your move</span><span><i style="background:#15a12b"></i>Stockfish</span>` : "";
    $$(".mv", root).forEach((el) => el.classList.toggle("cur", +el.dataset.i === cur - 1));
    const curEl = $(".mv.cur", root); if (curEl) { const box = $(".moves", root); box.scrollTop = curEl.offsetTop - box.offsetTop - box.clientHeight / 2; }
    if (g.reviewed) { $(".ec", root).innerHTML = evalChart(g, cur); bindEval(); }
    let here = "";
    if (g.reviewed && nextMove != null) {
      const i = nextMove, c = g.cls[i], who = me(i) ? "You" : "Opponent";
      here += `<div class="card"><p><b>${moveLabel(i, "")}</b> ${who} to move · Stockfish ${esc(g.ev[i])} · your win chance ${pct(g.wp[i])}</p>`;
      if (c) here += `<p>${who} played <b>${esc(g.san[i])}</b> — <span class="q ${c}">${c}</span>, win chance ${pct(g.wp[i])} → ${pct(g.wp[i + 1])}. Stockfish preferred <b>${esc(g.best_san[i] || "?")}</b>${g.pv[i] ? ` <span class="muted small">(${esc(g.pv[i].join(" "))})</span>` : ""}.</p>`;
      else here += `<p class="muted small">Next: ${esc(g.san[i])}${g.best_san[i] && g.best_san[i] !== g.san[i] ? ` (Stockfish: ${esc(g.best_san[i])})` : ""}</p>`;
      here += `</div>`;
    }
    const d = g.positions[String(cur)];
    if (d) here += `<div class="card"><div class="section-title"><h2>Study position</h2><a href="#/pos/${encodeURIComponent(d.id)}">Train it →</a></div>
      <p class="small">You played <b style="color:var(--blunder)">${esc(d.played_san)}</b> (${esc(d.eval_before)} → ${esc(d.eval_after)}); Stockfish: <b>${esc(d.best_san)}</b> — ${esc(d.pv_san.join(" "))}</p>
      <div class="small">${d.tags.filter((t) => t !== d.phase).map((t) => `<span class="chip">${esc(tagLabel(t))}</span>`).join("")}</div>
      <details ${q.get("explain") === "1" ? "open" : ""}><summary>LLM explanation</summary>${explainHtml(d)}</details></div>`;
    $(".here", root).innerHTML = here;
    history.replaceState(null, "", `#/game/${uuid}?ply=${cur}`);
  }
  function bindEval() {
    const svg2 = $("#eval-chart", root); if (!svg2) return;
    const W = 760, L = 30, R = 8;
    const plyAt = (e) => { const b = svg2.getBoundingClientRect(); return Math.max(0, Math.min(n, Math.round(((((e.clientX - b.left) / b.width) * W - L) / (W - L - R)) * n))); };
    const hover = $("[data-hover]", svg2);
    hover.addEventListener("mousemove", (e) => { const p = plyAt(e); tip.show(e, p ? `${moveLabel(p - 1, esc(g.san[p - 1]))} · win ${pct(g.wp[p])} · ${esc(g.ev[p])}` : `start · ${esc(g.ev[0])}`); });
    hover.addEventListener("mouseleave", tip.hide);
    hover.addEventListener("click", (e) => { cur = plyAt(e); draw(); });
    $$(".mk", svg2).forEach((m) => m.addEventListener("click", () => { tip.hide(); cur = +m.dataset.ply; draw(); }));
  }
  const go = (k) => { cur = Math.max(0, Math.min(n, k)); draw(); };
  root.addEventListener("click", (e) => {
    const mv = e.target.closest(".mv"); if (mv) return go(+mv.dataset.i + 1);
    const b = e.target.closest("button[data-a]"); if (!b) return;
    ({ first: () => go(0), prev: () => go(cur - 1), next: () => go(cur + 1), last: () => go(n), flip: () => board.flip() })[b.dataset.a]();
  });
  current = { key(e) {
    if (e.key === "ArrowRight") go(cur + 1); else if (e.key === "ArrowLeft") go(cur - 1);
    else if (e.key === "Home") go(0); else if (e.key === "End") go(n); else if (e.key === "f" || e.key === "F") board.flip();
  } };
  draw();
}

// ------------------------------------------------------------------ router & boot

async function route() {
  const [path, qs] = (location.hash.slice(1) || "/").split("?");
  const parts = path.split("/").filter(Boolean), q = new URLSearchParams(qs || "");
  const root = $("#app"), fresh = root.cloneNode(false);
  root.replaceWith(fresh); // drop old listeners
  current = null; tip.hide();
  const name = parts[0] || "dashboard";
  $$(".topbar nav a").forEach((a) => a.classList.toggle("active", a.dataset.nav === (name === "pos" ? "positions" : name === "game" ? "games" : name)));
  try {
    if (name === "dashboard") viewDashboard(fresh);
    else if (name === "train") await viewTrain(fresh, q);
    else if (name === "positions") viewPositions(fresh, q);
    else if (name === "pos") await viewPosition(fresh, decodeURIComponent(parts.slice(1).join("/")), q);
    else if (name === "games") await viewGames(fresh, q);
    else if (name === "game") await viewGame(fresh, parts[1], q);
    else fresh.innerHTML = `<p class="pad">Not found. <a href="#/">Dashboard</a></p>`;
  } catch (err) {
    console.error(err);
    fresh.innerHTML = `<p class="banner bad">${esc(err.message)}</p>`;
  }
  window.scrollTo(0, 0);
}

document.addEventListener("keydown", (e) => {
  if (e.target.matches("input, select, textarea") || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === "?") { $("#keys").showModal(); return; }
  if (current && current.key) current.key(e);
});

async function boot() {
  $("#theme").addEventListener("click", () => {
    const dark = document.documentElement.dataset.theme ? document.documentElement.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.dataset.theme = dark ? "light" : "dark";
    localStorage.setItem("cl.theme", document.documentElement.dataset.theme);
  });
  $("#help").addEventListener("click", () => $("#keys").showModal());
  try {
    const [index, pieces] = await Promise.all([getJSON("data/index.json"), getJSON("data/pieces.json")]);
    DATA.index = index; installPieces(pieces);
    $("#who").textContent = `${index.meta.user} · ${index.meta.rating ?? ""}`;
  } catch (err) {
    console.error(err);
    $("#app").innerHTML = `<div class="card"><h2>No data bundle</h2><p>Run <code>uv run chess-learning web serve</code> (it builds <code>web/dist/data</code> first).</p><p class="muted small">${esc(err.message)}</p></div>`;
    return;
  }
  addEventListener("hashchange", route);
  route();
}
boot();
