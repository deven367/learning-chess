// Phone layout + touch input check for the study app (not part of `node --test`).
// Drives headless Chromium over the DevTools protocol with Node's built-in WebSocket; no dependencies.
// Emulates a Pixel-class Android phone (412×915 CSS px, DPR 2.625, touch, Android Chrome UA), then 360 px and
// landscape, and dispatches real touch events (Input.dispatchTouchEvent) to drag and tap moves on the board.
//   uv run chess-learning web serve --no-build --port 8794 --strict-port --progress web/tests/tmp_progress.json &
//   node web/tests/mobile_shots.mjs http://127.0.0.1:8794/ web/tests/shots              # phone checks + desktop "after"
//   node web/tests/mobile_shots.mjs http://127.0.0.1:8794/ web/tests/shots --desktop before   # desktop baseline only
// Desktop shots (1400×1000) are compared pixel by pixel with desktop-before-*.png when those exist.
// Nothing is graded until the desktop "after" shots are taken; the last section (Again -> retry the same puzzle, in a
// fresh phone profile) records one Again event, so point --progress at a scratch file. Exits non-zero if a check fails.
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync, existsSync, rmSync } from "node:fs";
import { join, resolve } from "node:path";
import { tmpdir } from "node:os";

const args = process.argv.slice(2);
const BASE = args[0] || "http://127.0.0.1:8794/";
const OUT = resolve(args[1] || "web/tests/shots");
const DESKTOP_ONLY = args.includes("--desktop") ? args[args.indexOf("--desktop") + 1] : null;
const CHROME = process.env.CHROMIUM || "/usr/bin/chromium";
const UA = "Mozilla/5.0 (Linux; Android 16; Pixel 11 Pro) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Mobile Safari/537.36";
const PHONE = { width: 412, height: 915, deviceScaleFactor: 2.625, mobile: true };
mkdirSync(OUT, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (...a) => console.log(...a);
const failures = [];
const check = (ok, what) => { log(`  ${ok ? "PASS" : "FAIL"} ${what}`); if (!ok) failures.push(what); };
const browsers = new Set();
process.on("exit", () => { for (const b of browsers) b.close(); });

async function launch(name) {
  const dir = mkdtempSync(join(tmpdir(), `cl-mobile-${name}-`));
  const proc = spawn(CHROME, ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--hide-scrollbars",
    "--remote-debugging-port=0", `--user-data-dir=${dir}`, "--window-size=1400,1000", "about:blank"], { stdio: "ignore" });
  const portFile = join(dir, "DevToolsActivePort");
  for (let i = 0; i < 100 && !existsSync(portFile); i++) await sleep(100);
  const port = readFileSync(portFile, "utf8").split("\n")[0];
  let page;
  for (let i = 0; i < 50 && !page; i++) {
    page = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((t) => t.type === "page");
    if (!page) await sleep(100);
  }
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
  let id = 0;
  const waiting = new Map();
  ws.onmessage = (m) => { const msg = JSON.parse(m.data); if (msg.id && waiting.has(msg.id)) { waiting.get(msg.id)(msg); waiting.delete(msg.id); } };
  const send = (method, params = {}) => new Promise((res, rej) => {
    const k = ++id;
    waiting.set(k, (msg) => (msg.error ? rej(new Error(`${method}: ${msg.error.message}`)) : res(msg.result)));
    ws.send(JSON.stringify({ id: k, method, params }));
  });
  await send("Page.enable"); await send("Runtime.enable");
  const b = {
    name, send,
    async eval(expr) {
      const r = await send("Runtime.evaluate", { expression: `(async () => { ${expr} })()`, awaitPromise: true, returnByValue: true });
      if (r.exceptionDetails) throw new Error(`${name}: ${r.exceptionDetails.exception?.description || r.exceptionDetails.text}`);
      return r.result.value;
    },
    async go(url) { await send("Page.navigate", { url }); await sleep(300); await b.until("document.readyState === 'complete'"); },
    async reload() { await send("Page.reload", {}); await sleep(300); await b.until("document.readyState === 'complete'"); },
    async until(cond, ms = 10000) {
      const t = Date.now();
      while (Date.now() - t < ms) { if (await b.eval(`return !!(${cond});`)) return; await sleep(100); }
      throw new Error(`${name}: timed out waiting for ${cond}`);
    },
    async desktop() {
      await send("Emulation.setTouchEmulationEnabled", { enabled: false });
      await send("Emulation.setDeviceMetricsOverride", { width: 1400, height: 1000, deviceScaleFactor: 1, mobile: false });
    },
    async phone(over = {}) {
      const m = { ...PHONE, ...over }, land = m.width > m.height;
      await send("Emulation.setUserAgentOverride", { userAgent: UA, platform: "Linux armv8l",
        userAgentMetadata: { platform: "Android", platformVersion: "16", architecture: "", model: "Pixel 11 Pro", mobile: true } });
      await send("Emulation.setDeviceMetricsOverride", { ...m, screenOrientation: land ? { type: "landscapePrimary", angle: 90 } : { type: "portraitPrimary", angle: 0 } });
      await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 5 });
      // a notch / gesture bar, where this Chromium supports emulating them
      try { await send("Emulation.setSafeAreaInsetsOverride", { insets: land ? { left: 32, right: 0, top: 0, bottom: 16 } : { top: 32, bottom: 24 } }); } catch { /* older Chromium */ }
    },
    async dark(on) { await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: on ? "dark" : "light" }] }); },
    async touch(points) { // [[type, x, y]] in CSS px
      for (const [type, x, y] of points) {
        await send("Input.dispatchTouchEvent", { type, touchPoints: type === "touchEnd" ? [] : [{ x, y, radiusX: 4, radiusY: 4, force: 1, id: 1 }] });
        await sleep(type === "touchMove" ? 16 : 60);
      }
    },
    async tap(x, y) { await b.touch([["touchStart", x, y], ["touchEnd", x, y]]); await sleep(150); },
    async shot(file) {
      await sleep(350);
      const { data } = await send("Page.captureScreenshot", { format: "png" });
      const p = join(OUT, file); writeFileSync(p, Buffer.from(data, "base64")); log(`  screenshot ${p}`); return p;
    },
    close() {
      if (!browsers.delete(b)) return;
      try { ws.close(); } catch {}
      try { proc.kill("SIGKILL"); } catch {}
      for (let i = 0; i < 20; i++) { try { rmSync(dir, { recursive: true, force: true }); break; } catch {} }
    },
  };
  browsers.add(b);
  return b;
}

// the trainer card on screen, from the persisted session + its game file (works for #/pos/<id> via location too)
const CUR = `let id; if (location.hash.startsWith("#/pos/")) id = decodeURIComponent(location.hash.slice(6).split("?")[0]);
  else { const s = JSON.parse(localStorage.getItem("cl.session")); id = s.queue[s.i]; }
  const [uuid, ply] = [id.slice(0, id.lastIndexOf(":")), id.slice(id.lastIndexOf(":") + 1)];
  const d = (await (await fetch("data/games/" + uuid + ".json")).json()).positions[ply];`;
async function squares(b, uci) { // viewport centres of the from / to squares of a move on the board on screen
  return b.eval(`${CUR}
    const r = document.querySelector("svg.board").getBoundingClientRect(), sz = r.width / 8, F = "abcdefgh";
    const at = (sq) => { const f = F.indexOf(sq[0]), k = +sq[1] - 1; const x = d.color === "white" ? f : 7 - f, y = d.color === "white" ? 7 - k : k;
      return [r.left + (x + .5) * sz, r.top + (y + .5) * sz]; };
    return { best: d.best_uci, from: at(${uci ? JSON.stringify(uci) : "d.best_uci"}.slice(0, 2)), to: at(${uci ? JSON.stringify(uci) : "d.best_uci"}.slice(2, 4)) };`);
}

// the board on screen (after CUR): pieces by square, last-move highlight squares, stepper label, input on/off;
// same(fen): its piece placement equals the FEN's; S: study.js (for applyUci)
const BOARD = `const sv = document.querySelector("svg.board"), F = "abcdefgh", W = d.color === "white";
  const sqOf = (x, y) => { const c = Math.round(x / 100), r = Math.round(y / 100); return W ? F[c] + (8 - r) : F[7 - c] + (r + 1); };
  const pieces = {}; for (const u of sv.querySelectorAll("use[data-sq]")) pieces[u.dataset.sq] = u.getAttribute("href").slice(4);
  const hl = [...sv.querySelectorAll("rect.hl")].map((r) => sqOf(+r.getAttribute("x"), +r.getAttribute("y")));
  const parse = (fen) => { const o = {}; fen.split(" ")[0].split("/").forEach((row, i) => { let f = 0;
    for (const ch of row) { if (/\\d/.test(ch)) f += +ch; else { o[F[f] + (8 - i)] = (ch === ch.toUpperCase() ? "w" : "b") + ch.toUpperCase(); f++; } } }); return o; };
  const same = (fen) => { const o = parse(fen); return Object.keys(o).length === Object.keys(pieces).length && Object.entries(o).every(([k, v]) => pieces[k] === v); };
  const step = document.querySelector(".stepinfo").textContent, input = sv.classList.contains("input");
  const S = await import(new URL("study.js", location.href).href);`;
async function drag(b, uci) { // a finger drags the move's piece from its square to the target square
  const sq = await squares(b, uci), steps = [["touchStart", ...sq.from]];
  for (let k = 1; k <= 12; k++) steps.push(["touchMove", sq.from[0] + ((sq.to[0] - sq.from[0]) * k) / 12, sq.from[1] + ((sq.to[1] - sq.from[1]) * k) / 12]);
  steps.push(["touchEnd", ...sq.to]);
  await b.touch(steps);
}
async function tapSel(b, sel) { // scroll an element into view and tap its centre
  const c = await b.eval(`const e = document.querySelector(${JSON.stringify(sel)}); e.scrollIntoView({ block: "center" });
    const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2];`);
  await sleep(150); await b.tap(...c);
}

// every element wider than the viewport, or a scroll box that scrolls sideways (they hide page overflow from scrollWidth)
const OVERFLOW = `const W = innerWidth, de = document.documentElement, bad = [];
  if (de.scrollWidth > W) bad.push("document " + de.scrollWidth + ">" + W);
  for (const el of document.querySelectorAll("main *, .topbar")) {
    if (el.closest("svg") || el.closest(".topbar nav")) continue;
    const r = el.getBoundingClientRect(); if (!r.width) continue;
    if (r.right > W + 0.5 || r.left < -0.5) bad.push((el.className && el.className.baseVal === undefined ? el.tagName + "." + el.className : el.tagName) + " [" + Math.round(r.left) + "," + Math.round(r.right) + "]");
    const cs = getComputedStyle(el);
    if ((cs.overflowX === "auto" || cs.overflowX === "scroll") && el.scrollWidth > el.clientWidth + 1) bad.push("scrollbox " + el.tagName + "." + el.className + " " + el.scrollWidth + ">" + el.clientWidth);
  }
  return bad.slice(0, 6);`;
const inView = (sel) => `const e = document.querySelector(${JSON.stringify(sel)}); if (!e) return "missing";
  const r = e.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth && r.height > 0 ? true : JSON.stringify([r.top, r.bottom, innerHeight]);`;

async function views(b) { // one game with study positions, one position id
  return b.eval(`const g = (await (await fetch("data/games.json")).json()).find((x) => x.positions);
    const i = await (await fetch("data/index.json")).json(); return { game: g.uuid, pos: i.positions[0].id };`);
}
const READY = {
  dashboard: [``, `document.querySelector(".kpi.study")`],
  train: [`train`, `document.querySelector(".panel .prompt")`],
  positions: [`positions`, `document.querySelector("tr[data-id]")`],
  games: [`games`, `document.querySelector("tr[data-uuid]")`],
};

async function desktopShots(tag) {
  log(`desktop 1400×1000 (${tag}):`);
  const D = await launch(`desktop-${tag}`);
  await D.desktop(); await D.dark(false);
  const shots = [];
  await D.go(BASE + "#/train");
  await D.until(`document.querySelector(".panel .prompt") && document.querySelector("#sync").textContent.includes("synced")`);
  shots.push(await D.shot(`desktop-${tag}-trainer.png`));
  await D.go(BASE + "#/");
  await D.until(`document.querySelector(".kpi.study")`);
  await D.eval(`window.scrollTo(0, 0); return true;`);
  shots.push(await D.shot(`desktop-${tag}-dashboard.png`));
  if (tag !== "before") {
    for (const v of ["trainer", "dashboard"]) {
      const a = join(OUT, `desktop-before-${v}.png`), bb = join(OUT, `desktop-${tag}-${v}.png`);
      if (!existsSync(a)) { log(`  (no ${a} to compare with)`); continue; }
      const diff = await D.eval(`const load = (b64) => new Promise((r) => { const i = new Image(); i.onload = () => r(i); i.src = "data:image/png;base64," + b64; });
        const [x, y] = await Promise.all([load(${JSON.stringify(readFileSync(a).toString("base64"))}), load(${JSON.stringify(readFileSync(bb).toString("base64"))})]);
        if (x.width !== y.width || x.height !== y.height) return { size: [x.width, x.height, y.width, y.height] };
        const px = (img) => { const c = new OffscreenCanvas(img.width, img.height), g = c.getContext("2d"); g.drawImage(img, 0, 0); return g.getImageData(0, 0, img.width, img.height).data; };
        const p = px(x), q = px(y); let n = 0; for (let k = 0; k < p.length; k += 4) if (p[k] !== q[k] || p[k + 1] !== q[k + 1] || p[k + 2] !== q[k + 2]) n++;
        return { n, total: p.length / 4 };`);
      check(diff.n === 0, `desktop ${v} identical to before (${diff.size ? `size differs ${diff.size}` : `${diff.n} of ${diff.total} pixels differ`})`);
    }
  }
  D.close();
  return shots;
}

async function overflowAll(P, px, v) {
  for (const [name, hash] of [["dashboard", "#/"], ["train", "#/train"], ["positions", "#/positions"], ["games", "#/games"],
    ["game", `#/game/${v.game}`], ["position", `#/pos/${encodeURIComponent(v.pos)}`]]) {
    await P.go(BASE + hash);
    const ready = { dashboard: READY.dashboard[1], train: READY.train[1], positions: READY.positions[1], games: READY.games[1],
      game: `document.querySelector(".moves .mv")`, position: `document.querySelector(".panel .prompt")` }[name];
    await P.until(ready);
    await sleep(250);
    const bad = await P.eval(OVERFLOW);
    check(!bad.length, `no horizontal overflow @${px}px: ${name}${bad.length ? " — " + bad.join(" | ") : ""}`);
  }
}

// Again (tap 1 · Again — retry now): the same puzzle comes back at once, at its start position, same card number, one
// event; Again again records nothing; solve it then Next puzzle moves to a different card and records nothing more.
async function retryChecks() {
  log("phone portrait 412×915: Again retries the same puzzle:");
  const R = await launch("phone-retry");
  await R.phone(); await R.dark(false);
  const shots = [];
  const EV = `return (JSON.parse(localStorage.getItem("cl.log") || '{"events":[]}').events || []).length;`;
  const cur = () => R.eval(`${CUR} const s = JSON.parse(localStorage.getItem("cl.session")); return { id, i: s.i, best: d.best_uci, n: (document.querySelector(".sess-n")?.textContent || "").match(/Card \\d+ \\/ \\d+/)?.[0] };`);
  const atStart = () => R.eval(`${CUR} ${BOARD} return same(d.fen) && input && !document.querySelector(".card.answer");`);
  await R.go(BASE + "#/train");
  await R.until(READY.train[1]);
  const c = await cur(), n0 = await R.eval(EV);
  await tapSel(R, "[data-a=reveal]");
  await R.until(`document.querySelector(".grades .again")`);
  const lbl = await R.eval(`return document.querySelector(".grades .again").textContent.replace(/\\s+/g, " ").trim();`);
  check(/1 · Again — retry now/.test(lbl), `button 1 reads "${lbl}"`);
  await tapSel(R, ".grades .again");
  await R.until(`document.querySelector(".retry-banner") && document.querySelector(".panel .prompt")`);
  await sleep(300);
  let r = await cur();
  check(r.id === c.id && r.i === c.i && r.n === c.n && (await atStart()) && (await R.eval(EV)) === n0 + 1,
    `phone: Again -> same position ${r.id === c.id}, start position + input ${await atStart()}, counter "${r.n}" (was "${c.n}"), events ${n0} -> ${await R.eval(EV)}`);
  // the panel banner sits below the board on a phone; the "↻ retry" tag next to "Card n / 10" is in view above it
  check(!!(await R.eval(`return document.querySelector(".retry-banner")?.textContent;`)) && (await R.eval(inView(".sess-n .retry-tag"))) === true,
    `phone: retry banner in the panel + "${(await R.eval(`return document.querySelector(".sess-n").textContent;`)).replace(/\s+/g, " ").trim()}" in view above the board`);
  await R.eval(`window.scrollTo(0, 0); return true;`);
  shots.push(await R.shot("m14-phone-retry-banner.png"));
  await R.eval(`document.querySelector(".retry-banner").scrollIntoView({ block: "center" }); return true;`);
  shots.push(await R.shot("m14b-phone-retry-banner-panel.png"));
  await tapSel(R, "[data-a=reveal]");
  await R.until(`document.querySelector(".grades .again")`);
  await tapSel(R, ".grades .again"); // Again again: retries again, records nothing
  await R.until(`document.querySelector(".retry-banner") && document.querySelector(".panel .prompt")`);
  await sleep(300);
  r = await cur();
  check(r.id === c.id && r.i === c.i && (await atStart()) && (await R.eval(EV)) === n0 + 1, `phone: Again again -> same position, events unchanged (${await R.eval(EV)})`);
  await drag(R, c.best);
  await sleep(400);
  await R.until(`document.querySelector("[data-a=go]")`);
  log("  retry answer:", await R.eval(`return document.querySelector(".next-row").textContent.replace(/\\s+/g, " ").trim();`));
  await tapSel(R, "[data-a=go]");
  await R.until(`document.querySelector(".panel .prompt") && !document.querySelector(".retry-banner")`);
  await sleep(300);
  r = await cur();
  check(r.id !== c.id && r.i === c.i + 1 && (await R.eval(EV)) === n0 + 1, `phone: solve then Next -> different card ${r.id !== c.id} (i ${c.i} -> ${r.i}), events unchanged (${await R.eval(EV)})`);
  R.close();
  return shots;
}

async function main() {
  if (DESKTOP_ONLY) { await desktopShots(DESKTOP_ONLY); return; }
  const shots = [];
  log("phone portrait 412×915 @2.625:");
  const P = await launch("phone");
  await P.phone(); await P.dark(false);
  await P.go(BASE + "#/");
  await P.until(READY.dashboard[1]);
  const env = await P.eval(`return { vp: document.querySelector("meta[name=viewport]").content, w: innerWidth, h: innerHeight, dpr: devicePixelRatio,
    coarse: matchMedia("(hover: none) and (pointer: coarse)").matches, ua: navigator.userAgent.includes("Android"),
    safe: getComputedStyle(document.querySelector(".topbar")).paddingTop };`);
  log("  env", JSON.stringify(env));
  check(/width=device-width/.test(env.vp) && /initial-scale=1/.test(env.vp) && /viewport-fit=cover/.test(env.vp), `viewport meta: ${env.vp}`);
  check(env.w === 412 && env.coarse, `emulated 412 px wide, coarse pointer / no hover`);
  const v = await views(P);
  await overflowAll(P, 412, v);

  // dashboard
  await P.go(BASE + "#/");
  await P.until(READY.dashboard[1]);
  const kcols = await P.eval(`return getComputedStyle(document.querySelector(".kpis")).gridTemplateColumns.split(" ").length;`);
  check(kcols === 2, `dashboard KPI tiles in 2 columns (${kcols})`);
  const chart = await P.eval(`const s = document.querySelector("#rating-chart"), r = s.getBoundingClientRect(), t = s.querySelector("text").getBoundingClientRect();
    return { w: Math.round(r.width), card: Math.round(s.parentElement.clientWidth), font: +t.height.toFixed(1) };`);
  check(chart.w <= chart.card && chart.font >= 9, `rating chart fits its card (${chart.w}/${chart.card} px) with readable labels (${chart.font} px)`);
  shots.push(await P.shot("m01-dashboard.png"));
  const tipOk = await P.eval(`const s = document.querySelector("#rating-chart [data-hover]"), r = s.getBoundingClientRect(); window.scrollTo(0, scrollY + r.top - 200); return true;`);
  const hp = await P.eval(`const r = document.querySelector("#rating-chart [data-hover]").getBoundingClientRect(); return [r.left + r.width * .6, r.top + r.height / 2];`);
  await P.tap(...hp);
  const tipShown = await P.eval(`const t = document.querySelector("#tip"); return !t.hidden && t.textContent;`);
  check(!!tipShown && tipOk, `rating chart tooltip on tap: ${tipShown}`);
  shots.push(await P.shot("m02-dashboard-chart-tooltip.png"));

  // trainer before the answer
  await P.go(BASE + "#/train");
  await P.until(READY.train[1]);
  await sleep(300);
  const tr = await P.eval(`const b = document.querySelector("svg.board").getBoundingClientRect(), m = document.querySelector("main"), cs = getComputedStyle(m);
    const inner = m.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
    const kb = [...document.querySelectorAll("kbd")].filter((k) => k.offsetParent !== null && !k.closest("dialog")).length;
    const kh = [...document.querySelectorAll(".keyhint")].filter((k) => k.offsetParent !== null).length;
    const sess = document.querySelector(".sessbar .segs"), sb = sess && sess.getBoundingClientRect();
    const btn = (s) => { const e = document.querySelector(s); return e ? Math.round(e.getBoundingClientRect().height) : 0; };
    return { bw: b.width, bh: b.height, inner, top: b.top, bottom: b.bottom, kb, kh, segs: sb && sb.width > 0 && sb.bottom <= b.top,
      sessn: document.querySelector(".sess-n") && document.querySelector(".sess-n").textContent,
      hint: btn("[data-a=hint]"), reveal: btn("[data-a=reveal]"), skip: btn("[data-a=skip]"), ftog: btn(".ftoggle"),
      nav: [...document.querySelectorAll(".topbar nav a")].every((a) => { const r = a.getBoundingClientRect(); return r.right <= innerWidth && r.height >= 40; }),
      sync: (() => { const r = document.querySelector("#sync").getBoundingClientRect(); return r.width > 0 && r.right <= innerWidth; })() };`);
  log("  trainer", JSON.stringify(tr));
  check(Math.abs(tr.bw - tr.inner) < 1.5 && Math.abs(tr.bw - tr.bh) < 0.5, `board is square and full content width (${tr.bw.toFixed(1)} of ${tr.inner} px)`);
  check(tr.segs && /Card/.test(tr.sessn), `session progress (${tr.sessn} + bar) above the board`);
  check(tr.kb === 0 && tr.kh === 0, `keyboard hints hidden on touch (visible kbd: ${tr.kb}, key-hint lines: ${tr.kh})`);
  check(tr.hint >= 44 && tr.reveal >= 44 && tr.skip >= 44 && tr.ftog >= 44, `touch targets ≥44 px (hint ${tr.hint}, show answer ${tr.reveal}, skip ${tr.skip}, filters ${tr.ftog})`);
  check(tr.nav && tr.sync, `top nav tabs fit and the sync badge is visible`);
  check((await P.eval(inView("[data-a=reveal]"))) === true, `sticky action: Show answer in the viewport before answering`);
  await P.eval(`window.scrollTo(0, document.body.scrollHeight); return true;`); await sleep(200);
  check((await P.eval(inView("[data-a=reveal]"))) === true, `sticky action: Show answer still in the viewport scrolled to the bottom`);
  await P.eval(`window.scrollTo(0, 0); return true;`); await sleep(150);
  shots.push(await P.shot("m03-trainer-before-answer.png"));

  // filters toggle
  await P.tap(...(await P.eval(`const r = document.querySelector(".ftoggle").getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2];`)));
  const fl = await P.eval(`const f = document.querySelector(".filters"), s = [...f.querySelectorAll("select")];
    return { open: f.classList.contains("open") && f.offsetHeight > 0, label: document.querySelector(".ftoggle").textContent.trim(),
      full: s.every((x) => Math.abs(x.getBoundingClientRect().width - f.clientWidth) < 2), tall: Math.min(...s.map((x) => x.getBoundingClientRect().height)),
      font: Math.min(...s.map((x) => parseFloat(getComputedStyle(x).fontSize))) };`);
  check(fl.open && fl.full && fl.tall >= 44 && fl.font >= 16, `filters open from "${fl.label}": selects full width, ${fl.tall} px tall, ${fl.font} px font`);
  shots.push(await P.shot("m04-trainer-filters-open.png"));
  const before = await P.eval(`const s = document.querySelector("[data-f=phase]"); return s.options[1] && s.options[1].value;`);
  if (before) {
    await P.eval(`const s = document.querySelector("[data-f=phase]"); s.value = s.options[1].value; s.dispatchEvent(new Event("change", { bubbles: true })); return true;`);
    await P.until(READY.train[1]);
    const lab = await P.eval(`return document.querySelector(".ftoggle").textContent.trim();`);
    check(/1 active/.test(lab), `filter toggle counts active filters: "${lab}"`);
    await P.eval(`document.querySelector("[data-clear]").click(); return true;`);
    await P.until(READY.train[1]);
  }
  await P.reload(); // fresh render, filters folded
  await P.until(READY.train[1]);
  await sleep(300);

  // drag the best move with a finger
  const y0 = await P.eval(`return scrollY;`);
  let sq = await squares(P);
  const steps = [["touchStart", ...sq.from]];
  for (let k = 1; k <= 12; k++) steps.push(["touchMove", sq.from[0] + ((sq.to[0] - sq.from[0]) * k) / 12, sq.from[1] + ((sq.to[1] - sq.from[1]) * k) / 12]);
  steps.push(["touchEnd", ...sq.to]);
  await P.touch(steps.slice(0, 7));
  const mid = await P.eval(`return { ghost: !!document.querySelector("svg.board .ghost"), y: scrollY, scale: visualViewport.scale };`);
  await P.touch(steps.slice(7));
  await sleep(400);
  const dragRes = await P.eval(`const b = document.querySelector(".card.answer .banner"); return b ? b.textContent : null;`);
  check(mid.ghost && mid.y === y0 && mid.scale === 1, `drag: piece follows the finger, page does not scroll or zoom (scrollY ${y0}→${mid.y}, scale ${mid.scale})`);
  check(!!dragRes && /Correct/.test(dragRes), `drag move ${sq.best} entered: ${dragRes}`);
  const bc = await P.eval(`${CUR} ${BOARD} const to = d.best_uci.slice(2, 4), from = d.best_uci.slice(0, 2);
    return { pv: same(d.pv_fens[0]), pre: same(d.fen), to: pieces[to], mover: parse(d.fen)[from], hl: hl.includes(from) && hl.includes(to), step,
      reply: !d.pv_uci[1] || !!sv.querySelector("polygon.arrow.next") };`);
  check(bc.pv && !bc.pre && bc.to === bc.mover && bc.hl && bc.reply && bc.step.startsWith("Your move: "),
    `correct move shown on the board: placement = pv_fens[0] ${bc.pv}, ${bc.mover} on the target square (${bc.to}), last-move highlight ${bc.hl}, reply arrow ${bc.reply}, label "${bc.step}"`);
  const ac = await P.eval(`const g = [...document.querySelectorAll(".grades button")].map((b) => b.getBoundingClientRect());
    const rows = new Set(g.map((r) => Math.round(r.top))).size, card = document.querySelector(".grades").getBoundingClientRect();
    return { rows, fit: g.every((r) => r.right <= card.right + .5 && r.left >= card.left - .5), h: Math.min(...g.map((r) => r.height)) };`);
  check(ac.rows <= 2 && ac.fit && ac.h >= 44, `grade buttons: ${ac.rows} rows, fit=${ac.fit}, ${Math.round(ac.h)} px tall`);
  check((await P.eval(inView("[data-a=go]"))) === true, `sticky action: Next puzzle in the viewport after answering`);
  await P.eval(`window.scrollTo(0, document.body.scrollHeight / 2); return true;`); await sleep(200);
  check((await P.eval(inView("[data-a=go]"))) === true, `sticky action: Next puzzle still in the viewport mid-scroll`);
  await P.eval(`window.scrollTo(0, 0); return true;`);
  shots.push(await P.shot("m05-trainer-after-answer.png"));
  await P.eval(`const c = document.querySelector(".card.answer"); window.scrollTo(0, c.getBoundingClientRect().top + scrollY - 70); return true;`);
  shots.push(await P.shot("m06-trainer-answer-card.png"));
  await tapSel(P, "[data-a=prev]");
  const bp = await P.eval(`${CUR} ${BOARD} return { step, pre: same(d.fen), best: !!sv.querySelector("polygon.arrow.best"), played: !!sv.querySelector("polygon.arrow.played") };`);
  check(bp.step === "Before your move" && bp.pre && bp.best && bp.played, `◀ after a correct move: "${bp.step}", start position ${bp.pre}, green/red arrows ${bp.best}/${bp.played}`);
  await tapSel(P, "[data-a=next]"); await tapSel(P, "[data-a=next]");
  const bn = await P.eval(`${CUR} ${BOARD} return { step, n: d.pv_uci.length, ok: d.pv_fens.length < 2 || same(d.pv_fens[1]), hl: d.pv_fens.length < 2 || hl.includes(d.pv_uci[1].slice(2, 4)) };`);
  check((bn.n < 2 || bn.step === `Stockfish line 2/${bn.n}`) && bn.ok && bn.hl, `▶ ▶ steps the Stockfish line: "${bn.step}", placement = pv_fens[1] ${bn.ok}, highlight ${bn.hl}`);

  // tap-tap on the same card (the session keeps it: nothing was graded)
  await P.reload();
  await P.until(READY.train[1]);
  await sleep(300);
  sq = await squares(P);
  await P.tap(...sq.from);
  const sel = await P.eval(`return !!document.querySelector("svg.board .sel");`);
  await P.tap(...sq.to);
  await sleep(400);
  const tapRes = await P.eval(`const b = document.querySelector(".card.answer .banner"); return b ? b.textContent : null;`);
  check(sel && !!tapRes && /Correct/.test(tapRes), `tap-tap move ${sq.best} entered (selected after first tap: ${sel}): ${tapRes}`);
  // after the answer the board no longer captures touches: a swipe that starts on it can scroll the page
  check((await P.eval(`return getComputedStyle(document.querySelector("svg.board")).touchAction;`)) !== "none", `board releases touch-action after the answer`);

  // a wrong first try: shown played for a moment, then the board resets; the second wrong move is shown after the reveal
  await P.reload();
  await P.until(READY.train[1]);
  await sleep(300);
  const [w1, w2] = await P.eval(`${CUR} const ok = Object.keys(d.legal).filter((u) => u !== d.best_uci && u !== d.played_uci);
    const a = ok[0], b = ok.find((u) => u.slice(0, 2) !== a.slice(0, 2)) || ok[1]; return [a, b];`);
  await drag(P, w1);
  const f1 = await P.eval(`${CUR} ${BOARD} return { applied: same(S.applyUci(d.fen, ${JSON.stringify(w1)})), hl: hl.includes(${JSON.stringify(w1.slice(2, 4))}), input,
    banner: document.querySelector(".panel .banner")?.textContent || "" };`);
  check(f1.applied && f1.hl && !f1.input && /Not quite/.test(f1.banner), `wrong first try ${w1} shown applied (${f1.applied}, highlight ${f1.hl}, input off ${!f1.input}): "${f1.banner.slice(0, 30)}"`);
  await sleep(750);
  const f2 = await P.eval(`${CUR} ${BOARD} return { pre: same(d.fen), input, faint: !!sv.querySelector("polygon.arrow.wrong") };`);
  check(f2.pre && f2.input && f2.faint, `…then resets to the start position (${f2.pre}), input back on (${f2.input}), faint marker of the try (${f2.faint})`);
  await drag(P, w2);
  await sleep(400);
  const f3 = await P.eval(`${CUR} ${BOARD} return { applied: same(S.applyUci(d.fen, ${JSON.stringify(w2)})), from: hl.includes(${JSON.stringify(w2.slice(0, 2))}), to: hl.includes(${JSON.stringify(w2.slice(2, 4))}), step,
    san: d.legal[${JSON.stringify(w2)}], banner: document.querySelector(".card.answer .banner")?.textContent || "" };`);
  check(f3.applied && f3.from && f3.to && f3.step === `Your move: ${f3.san}` && /✗/.test(f3.banner),
    `second wrong move ${w2} shown on the board after the reveal (placement ${f3.applied}, highlight ${f3.from && f3.to}, label "${f3.step}"): "${f3.banner.slice(0, 40)}"`);
  await P.eval(`window.scrollTo(0, 0); return true;`);
  shots.push(await P.shot("m06b-trainer-after-wrong-move.png"));
  await tapSel(P, "[data-a=prev]");
  const g1 = await P.eval(`${CUR} ${BOARD} return { step, pre: same(d.fen), you: !!sv.querySelector("polygon.arrow.you") || ${JSON.stringify(w2)} === d.played_uci };`);
  check(g1.step === "Before your move" && g1.pre && g1.you, `◀ from your move: "${g1.step}", start position ${g1.pre}, blue "your try" arrow ${g1.you}`);
  await tapSel(P, "[data-a=next]");
  const g2 = await P.eval(`${CUR} ${BOARD} return { step, n: d.pv_uci.length, pv: same(d.pv_fens[0]) };`);
  check(g2.step === `Stockfish line 1/${g2.n}` && g2.pv, `▶ from before: "${g2.step}", placement = pv_fens[0] ${g2.pv}`);
  await tapSel(P, "[data-a=prev]"); await tapSel(P, "[data-a=prev]");
  const g3 = await P.eval(`${CUR} ${BOARD} return { step, applied: same(S.applyUci(d.fen, ${JSON.stringify(w2)})) };`);
  check(g3.step.startsWith("Your move: ") && g3.applied, `◀ ◀ back to your move: "${g3.step}" (${g3.applied})`);

  // positions, games, game viewer, position
  await P.go(BASE + "#/positions");
  await P.until(READY.positions[1]);
  const prow = await P.eval(`const r = document.querySelector("tr[data-id]"), b = r.getBoundingClientRect(); return { disp: getComputedStyle(r).display, h: b.height, w: b.width, x: b.left + 30, y: b.top + b.height / 2 };`);
  check(prow.disp !== "table-row" && prow.h >= 44, `positions rows render as cards (${prow.disp}, ${Math.round(prow.h)} px tall)`);
  shots.push(await P.shot("m07-positions.png"));
  await P.tap(prow.x, prow.y);
  await P.until(`location.hash.startsWith("#/pos/") && document.querySelector(".panel .prompt")`);
  check(true, `positions row opens on tap (${await P.eval(`return location.hash;`)})`);
  shots.push(await P.shot("m08-position.png"));
  await P.go(BASE + "#/games");
  await P.until(READY.games[1]);
  shots.push(await P.shot("m09-games.png"));
  const grow = await P.eval(`const r = document.querySelector("tr[data-uuid]").getBoundingClientRect(); return [r.left + 30, r.top + r.height / 2];`);
  await P.tap(...grow);
  await P.until(`location.hash.startsWith("#/game/") && document.querySelector(".moves .mv")`);
  check(true, `games row opens on tap`);
  await P.go(BASE + `#/game/${v.game}`);
  await P.until(`document.querySelector(".moves .mv")`);
  await sleep(300);
  const gv = await P.eval(`const b = document.querySelector("svg.board").getBoundingClientRect(), m = document.querySelector("main"), cs = getComputedStyle(m);
    const inner = m.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight), mv = document.querySelector(".moves");
    const ec = document.querySelector("#eval-chart"), e = ec && ec.getBoundingClientRect();
    const ctl = [...document.querySelectorAll(".boardbar [data-a]")].map((x) => x.getBoundingClientRect().height);
    return { full: Math.abs(b.width - inner) < 1.5, ownScroll: mv.scrollHeight > mv.clientHeight && getComputedStyle(mv).overflowY === "auto", mvh: mv.clientHeight,
      eval: !ec || e.width <= ec.parentElement.clientWidth + .5, ctl: Math.min(...ctl), pos: document.querySelector(".pos").textContent };`);
  check(gv.full && gv.ownScroll && gv.eval && gv.ctl >= 44, `game viewer: board full width ${gv.full}, moves scroll in own box (${gv.mvh} px) ${gv.ownScroll}, eval graph fits ${gv.eval}, controls ${gv.ctl} px`);
  const nb = await P.eval(`const r = document.querySelector("[data-a=next]").getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2];`);
  await P.tap(...nb); await P.tap(...nb);
  const bb = await P.eval(`const r = document.querySelector("svg.board").getBoundingClientRect(); return [r.left + r.width * .75, r.top + r.height / 2, r.left + r.width * .2];`);
  await P.touch([["touchStart", bb[0], bb[1]], ["touchMove", (bb[0] + bb[2]) / 2, bb[1] + 4], ["touchMove", bb[2], bb[1] + 6], ["touchEnd", bb[2], bb[1] + 6]]);
  await sleep(200);
  const after = await P.eval(`return document.querySelector(".pos").textContent;`);
  check(/2\.|1\.\.\./.test(after) || after !== gv.pos, `game viewer: ▶ taps and a left swipe step forward (${gv.pos} → ${after})`);
  shots.push(await P.shot("m10-game-viewer.png"));

  // dark mode trainer
  await P.dark(true);
  await P.go(BASE + "#/train");
  await P.until(READY.train[1]);
  const dk = await P.eval(`return getComputedStyle(document.body).backgroundColor;`);
  check(dk === "rgb(15, 15, 16)", `dark mode applies (${dk})`);
  shots.push(await P.shot("m11-trainer-dark.png"));
  await P.dark(false);

  log("phone portrait 360×800:");
  await P.phone({ width: 360, height: 800 });
  await overflowAll(P, 360, v);
  await P.go(BASE + "#/train"); await P.until(READY.train[1]);
  shots.push(await P.shot("m12-trainer-360.png"));

  log("phone landscape 915×412:");
  await P.eval(`window.scrollTo(0, 0); return true;`);
  await P.phone({ width: 915, height: 412 }); // turned sideways mid-card (no reload)
  await sleep(500);
  const rot = await P.eval(`const b = document.querySelector("svg.board").getBoundingClientRect(); return [b.top, b.bottom, innerHeight];`);
  check(rot[0] >= 0 && rot[1] <= rot[2], `landscape after rotating mid-card: board in view (${rot.map(Math.round).join(", ")})`);
  await P.reload();
  await P.until(READY.train[1]);
  await sleep(400);
  const ls = await P.eval(`const b = document.querySelector("svg.board").getBoundingClientRect(), p = document.querySelector(".panel").getBoundingClientRect();
    return { top: b.top, bottom: b.bottom, h: b.height, w: b.width, ih: innerHeight, side: p.left >= b.right - 1 && p.top < b.bottom,
      overflow: document.documentElement.scrollWidth > innerWidth };`);
  check(ls.h <= ls.ih && ls.top >= 0 && ls.bottom <= ls.ih && ls.side && !ls.overflow, `landscape: board ${Math.round(ls.w)}×${Math.round(ls.h)} fits ${ls.ih} px tall viewport (top ${Math.round(ls.top)}), panel beside it`);
  check((await P.eval(inView("[data-a=reveal]"))) === true, `landscape: Show answer in the viewport`);
  const lbad = await P.eval(OVERFLOW);
  check(!lbad.length, `no horizontal overflow @915 landscape: train${lbad.length ? " — " + lbad.join(" | ") : ""}`);
  shots.push(await P.shot("m13-trainer-landscape.png"));
  P.close();

  shots.push(...(await desktopShots("after")));
  shots.push(...(await retryChecks()));
  await sleep(500);
  log("screenshots:\n" + shots.map((s) => "  " + s).join("\n"));
  if (failures.length) throw new Error(`${failures.length} check(s) failed: ${failures.join("; ")}`);
  log("ok");
}
main().catch((e) => { console.error(e); process.exitCode = 1; }).finally(() => { for (const b of browsers) b.close(); });
