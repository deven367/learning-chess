// Real-browser smoke test of the trainer + cross-device sync (not part of `node --test`).
// Drives headless Chromium over the DevTools protocol with Node's built-in WebSocket; no dependencies.
//   uv run chess-learning web serve --no-build --port 8791 --strict-port --progress web/tests/tmp_progress.json &
//   node web/tests/smoke_shots.mjs http://127.0.0.1:8791/ web/tests/shots
// Exits non-zero if a checked behaviour is wrong (see check()).
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync, existsSync, rmSync } from "node:fs";
import { join, resolve } from "node:path";
import { tmpdir } from "node:os";

const BASE = process.argv[2] || "http://127.0.0.1:8791/";
const OUT = resolve(process.argv[3] || "web/tests/shots");
const CHROME = process.env.CHROMIUM || "/usr/bin/chromium";
mkdirSync(OUT, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (...a) => console.log(...a);
const failures = [];
const check = (ok, what) => { log(`  ${ok ? "PASS" : "FAIL"} ${what}`); if (!ok) failures.push(what); };
const EVENTS = `JSON.parse(localStorage.getItem("cl.log")).events.length`;
const browsers = new Set(); // closed on any exit, so a failed run leaves no headless Chromium behind
process.on("exit", () => { for (const b of browsers) b.close(); });

async function launch(name) {
  const dir = mkdtempSync(join(tmpdir(), `cl-smoke-${name}-`));
  const proc = spawn(CHROME, ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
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
  await send("Emulation.setDeviceMetricsOverride", { width: 1400, height: 1000, deviceScaleFactor: 1, mobile: false });
  const b = {
    name,
    async eval(expr) {
      const r = await send("Runtime.evaluate", { expression: `(async () => { ${expr} })()`, awaitPromise: true, returnByValue: true });
      if (r.exceptionDetails) throw new Error(`${name}: ${r.exceptionDetails.exception?.description || r.exceptionDetails.text}`);
      return r.result.value;
    },
    async go(url) { await send("Page.navigate", { url }); await sleep(300); await b.until("document.readyState === 'complete'"); },
    async until(cond, ms = 8000) {
      const t = Date.now();
      while (Date.now() - t < ms) { if (await b.eval(`return !!(${cond});`)) return; await sleep(100); }
      throw new Error(`${name}: timed out waiting for ${cond}`);
    },
    async key(key) {
      const vk = { Enter: 13, " ": 32 }[key] ?? key.toUpperCase().charCodeAt(0);
      const text = key === "Enter" ? "\r" : key;
      await send("Input.dispatchKeyEvent", { type: "keyDown", key, code: key === " " ? "Space" : key === "Enter" ? "Enter" : `Key${key.toUpperCase()}`, windowsVirtualKeyCode: vk, text });
      await send("Input.dispatchKeyEvent", { type: "keyUp", key, windowsVirtualKeyCode: vk });
      await sleep(250);
    },
    async click(x, y) {
      for (const type of ["mousePressed", "mouseReleased"]) await send("Input.dispatchMouseEvent", { type, x, y, button: "left", clickCount: 1 });
      await sleep(120);
    },
    async shot(file) {
      await sleep(300);
      const { data } = await send("Page.captureScreenshot", { format: "png" });
      const p = join(OUT, file); writeFileSync(p, Buffer.from(data, "base64")); log(`  screenshot ${p}`); return p;
    },
    close() {
      if (!browsers.delete(b)) return;
      try { ws.close(); } catch {}
      try { proc.kill("SIGKILL"); } catch {} // /usr/bin/chromium execs, so this is the browser itself
      for (let i = 0; i < 20; i++) { try { rmSync(dir, { recursive: true, force: true }); break; } catch {} }
    },
  };
  browsers.add(b);
  return b;
}

// the card on screen, from the persisted session + its game file
const CUR = `const s = JSON.parse(localStorage.getItem("cl.session")); const id = s.queue[s.i];
  const [uuid, ply] = [id.slice(0, id.lastIndexOf(":")), id.slice(id.lastIndexOf(":") + 1)];
  const d = (await (await fetch("data/games/" + uuid + ".json")).json()).positions[ply];`;

async function play(b, uci) { // click-to-move on the SVG board
  await b.until(`document.querySelector("svg.board.input")`); // a wrong first try is shown for a moment before input returns
  const pts = await b.eval(`${CUR}
    const r = document.querySelector("svg.board").getBoundingClientRect(), sz = r.width / 8, F = "abcdefgh";
    const at = (sq) => { const f = F.indexOf(sq[0]), k = +sq[1] - 1; const x = d.color === "white" ? f : 7 - f, y = d.color === "white" ? 7 - k : k;
      return [r.left + (x + .5) * sz, r.top + (y + .5) * sz]; };
    return [at("${uci}".slice(0, 2)), at("${uci}".slice(2, 4))];`);
  await b.click(...pts[0]); await b.click(...pts[1]); await sleep(250);
}
const current = (b) => b.eval(`${CUR} return { id, best: d.best_uci, played: d.played_uci, i: s.i, n: s.queue.length };`);
// the board on screen shows the card's start position (piece placement = d.fen) and takes input
const atStart = (b) => b.eval(`${CUR} const sv = document.querySelector("svg.board"), F = "abcdefgh";
  const pieces = {}; for (const u of sv.querySelectorAll("use[data-sq]")) pieces[u.dataset.sq] = u.getAttribute("href").slice(4);
  const want = {}; d.fen.split(" ")[0].split("/").forEach((row, i) => { let f = 0;
    for (const ch of row) { if (/\\d/.test(ch)) f += +ch; else { want[F[f] + (8 - i)] = (ch === ch.toUpperCase() ? "w" : "b") + ch.toUpperCase(); f++; } } });
  return Object.keys(want).length === Object.keys(pieces).length && Object.entries(want).every(([k, v]) => pieces[k] === v) && sv.classList.contains("input");`);
const text = (b, sel) => b.eval(`const e = document.querySelector(${JSON.stringify(sel)}); return e ? e.textContent.replace(/\\s+/g, " ").trim() : null;`);

async function main() {
  const shots = [];
  log("device A (e.g. the Mac):");
  const A = await launch("A");
  await A.go(BASE + "#/train");
  await A.until(`document.querySelector(".panel .prompt") && document.querySelector("#sync").textContent.includes("synced")`);
  const c1 = await current(A);
  log("  first card", c1.id, "sync:", await text(A, "#sync"), "| session:", await text(A, ".sess-n"));
  const leak = await A.eval(`return { facts: !!document.querySelector(".panel .facts"), chip: !!document.querySelector(".panel .chip.blunder, .panel .chip.mistake"), skip: !!document.querySelector("[data-a=skip]"), linectlHidden: document.querySelector(".linectl").hidden };`);
  log("  before answer:", JSON.stringify(leak));
  shots.push(await A.shot("01-trainer-before-answer.png"));

  await play(A, c1.played); // the game move: "Not quite — try again … what you played in the game"
  log("  wrong try:", await text(A, ".panel .banner"));
  check(!(await A.eval(`return !!document.querySelector("[data-a=skip]");`)), "no Skip button after a wrong first try");
  shots.push(await A.shot("02-not-quite-try-again.png"));
  await play(A, c1.best);
  log("  after correct 2nd try:", await text(A, ".card.answer .banner"), "| next:", await text(A, "[data-a=go]"), "|", await text(A, ".next-row .small"));
  const bd = await A.eval(`${CUR} const sv = document.querySelector("svg.board"), F = "abcdefgh", W = d.color === "white";
    const pieces = {}; for (const u of sv.querySelectorAll("use[data-sq]")) pieces[u.dataset.sq] = u.getAttribute("href").slice(4);
    const want = {}; d.pv_fens[0].split(" ")[0].split("/").forEach((row, i) => { let f = 0;
      for (const ch of row) { if (/\\d/.test(ch)) f += +ch; else { want[F[f] + (8 - i)] = (ch === ch.toUpperCase() ? "w" : "b") + ch.toUpperCase(); f++; } } });
    const hl = [...sv.querySelectorAll("rect.hl")].map((r) => { const c = Math.round(r.getAttribute("x") / 100), k = Math.round(r.getAttribute("y") / 100); return W ? F[c] + (8 - k) : F[7 - c] + (k + 1); });
    return { same: Object.keys(want).length === Object.keys(pieces).length && Object.entries(want).every(([k, v]) => pieces[k] === v),
      hl: hl.includes(d.best_uci.slice(0, 2)) && hl.includes(d.best_uci.slice(2, 4)), step: document.querySelector(".stepinfo").textContent };`);
  check(bd.same && bd.hl && bd.step.startsWith("Your move: "), `desktop: correct move shown on the board (placement = pv_fens[0] ${bd.same}, last-move highlight ${bd.hl}, "${bd.step}")`);
  shots.push(await A.shot("03-after-reveal-next-puzzle.png"));
  await A.key("Enter"); await A.key("Enter"); // a double Enter must not grade the next card
  await A.until(`document.querySelector(".panel .prompt")`);
  const after = await current(A);
  log("  after Enter x2: card index", after.i, "(expected 1), events:", await A.eval(`return ${EVENTS};`));
  check(after.i === 1 && (await A.eval(`return ${EVENTS};`)) === 1, "double Enter grades once");

  // card 2: reveal and mark learnt -> mastered; card 3: skip; card 4: miss (Again, re-queued); rest: solve cleanly
  const learnt = after.id;
  await A.key(" "); await A.key("4");
  await A.until(`document.querySelector(".panel .prompt")`);
  const skipped = (await current(A)).id; await A.key("s");
  await A.until(`document.querySelector(".panel .prompt")`);
  // a second trainer tab (same profile, shared cl.session) grades the card on screen first: this tab must not grade it
  // again. Simulated by writing what that tab would write: the session moved one card on.
  {
    const cur = await current(A), n0 = await A.eval(`return ${EVENTS};`);
    await A.eval(`const s = JSON.parse(localStorage.getItem("cl.session")); s.results[s.queue[s.i]] = { first: "clean", last: "clean", grade: 3, mastered: false };
      s.i++; localStorage.setItem("cl.session", JSON.stringify(s)); return true;`);
    await A.key(" "); await A.key("3");
    await A.until(`document.querySelector(".panel .prompt")`);
    const now = await current(A);
    check(now.i === cur.i + 1 && now.id !== cur.id && (await A.eval(`return ${EVENTS};`)) === n0,
      `card graded in another tab is not graded again here (i ${cur.i} -> ${now.i}, events ${n0} -> ${await A.eval(`return ${EVENTS};`)})`);
  }
  // Again retries the same puzzle at once: one Again event, same card / counter, board back at the start
  let retried;
  {
    const counter = async () => ((await text(A, ".sess-n")) || "").match(/Card \d+ \/ \d+/)?.[0];
    const c = await current(A), n0 = await A.eval(`return ${EVENTS};`), at0 = await counter();
    retried = c.id;
    await A.key(" "); await A.key("1");
    await A.until(`document.querySelector(".retry-banner") && document.querySelector(".panel .prompt")`);
    let r = await current(A);
    check(r.id === c.id && r.i === c.i && (await counter()) === at0 && /↻ retry/.test(await text(A, ".sess-n")) && (await A.eval(`return ${EVENTS};`)) === n0 + 1 && (await atStart(A)),
      `desktop: Again -> same position ${r.id === c.id}, at start ${await atStart(A)}, counter "${await text(A, ".sess-n")}" (was "${at0}"), events ${n0} -> ${await A.eval(`return ${EVENTS};`)}`);
    log("  retry banner:", await text(A, ".retry-banner"));
    shots.push(await A.shot("13-desktop-retry-banner.png"));
    await A.key(" ");
    log("  retry answer card:", await text(A, ".next-row"), "|", await text(A, ".grades .again"));
    await A.key("1"); // Again again: retries again, records nothing
    await A.until(`document.querySelector(".retry-banner") && document.querySelector(".panel .prompt")`);
    r = await current(A);
    check(r.id === c.id && r.i === c.i && (await A.eval(`return ${EVENTS};`)) === n0 + 1 && (await atStart(A)), `desktop: Again again -> same position, events unchanged (${await A.eval(`return ${EVENTS};`)})`);
    await A.eval(`location.reload(); return true;`); await sleep(500); // reload mid-retry resumes the retry, no new event
    await A.until(`document.querySelector(".retry-banner") && document.querySelector(".panel .prompt")`);
    r = await current(A);
    check(r.id === c.id && r.i === c.i && (await A.eval(`return ${EVENTS};`)) === n0 + 1, `desktop: reload mid-retry -> same card ${r.id === c.id}, index ${r.i}, events ${await A.eval(`return ${EVENTS};`)}`);
    await play(A, c.best);
    log("  retry solved:", await text(A, ".card.answer .banner"), "|", await text(A, ".next-row .small"));
    await A.key("Enter"); await A.key("Enter");
    await A.until(`document.querySelector(".panel .prompt")`);
    r = await current(A);
    check(r.id !== c.id && r.i === c.i + 1 && (await A.eval(`return ${EVENTS};`)) === n0 + 1 && !(await A.eval(`return !!document.querySelector(".retry-banner");`)),
      `desktop: solve then Next -> different card ${r.id !== c.id} (i ${c.i} -> ${r.i}), events unchanged ${await A.eval(`return ${EVENTS};`)}`);
    const q = await A.eval(`return JSON.parse(localStorage.getItem("cl.session")).queue;`);
    check(q.filter((x) => x === c.id).length === 1, "desktop: a retried card is not re-queued in the session");
  }
  const missed = (await current(A)).id; await A.key(" "); await A.key("Enter");
  for (let k = 0; k < 20; k++) {
    if (await A.eval(`return !!document.querySelector(".summary, .slot h2");`)) break;
    await A.until(`document.querySelector(".panel .prompt")`);
    const c = await current(A);
    if (c.id === missed) log("  re-queued miss shown again at", c.i, "of", c.n);
    if (c.id === retried) check(false, "retried card came back in the same session");
    await play(A, c.best); await A.key("Enter");
    await sleep(200);
  }
  await A.until(`document.querySelector(".summary")`);
  log("  summary:", await text(A, ".summary .stats"), "|", await text(A, ".retried-note"), "|", await text(A, ".summary .boardbar"));
  check(/retried on the spot/.test((await text(A, ".retried-note")) || "") && /Retry misses \(2\)/.test(await text(A, ".summary .boardbar")),
    "summary: the retried card is a miss (retried note) and in Retry misses");
  shots.push(await A.shot("04-session-summary.png"));
  await A.go(BASE + "#/");
  await A.until(`document.querySelector(".kpi.study")`);
  log("  dashboard A:", await text(A, ".kpi.study"));
  shots.push(await A.shot("05-dashboard-A.png"));
  { // standalone /pos: Again saves once, then puts the position back for another try; Again again records nothing
    await A.go(BASE + `#/pos/${encodeURIComponent(skipped)}`);
    await A.until(`document.querySelector(".panel .prompt")`);
    const n0 = await A.eval(`return ${EVENTS};`);
    await A.key(" "); await A.key("1");
    await A.until(`document.querySelector(".retry-banner")`);
    const n1 = await A.eval(`return ${EVENTS};`);
    await A.key(" ");
    await A.until(`document.querySelector(".saved")`);
    await A.key("1");
    await A.until(`document.querySelector(".retry-banner")`);
    check(n1 === n0 + 1 && (await A.eval(`return ${EVENTS};`)) === n1, `/pos: Again saves once and resets (events ${n0} -> ${n1} -> ${await A.eval(`return ${EVENTS};`)})`);
  }

  log("device B (e.g. the desktop, separate browser profile):");
  const B = await launch("B");
  await B.go(BASE + "#/");
  await B.until(`document.querySelector(".kpi.study") && document.querySelector("#sync").textContent.includes("synced")`);
  log("  dashboard B:", await text(B, ".kpi.study"), "| sync:", await text(B, "#sync"));
  shots.push(await B.shot("06-dashboard-B-synced.png"));
  await B.go(BASE + "#/train");
  await B.until(`document.querySelector(".panel .prompt")`);
  const qB = await B.eval(`return JSON.parse(localStorage.getItem("cl.session")).queue;`);
  log("  B session excludes the card learnt on A:", !qB.includes(learnt), "| and A's clean solves:", qB.filter((x) => x === c1.id).length === 0);

  // live: B shows a card; A retires that very card; B regains focus and the card disappears
  const onB = (await current(B)).id;
  shots.push(await B.shot("07-B-card-before-remote-learnt.png"));
  await A.go(BASE + `#/pos/${encodeURIComponent(onB)}`);
  await A.until(`document.querySelector(".panel .prompt")`);
  await A.key(" "); await A.key("4"); // single-position view: grade once, "Saved"
  await A.until(`document.querySelector(".saved")`);
  log("  A /pos view after grading:", await text(A, ".saved"));
  shots.push(await A.shot("08-A-pos-saved.png"));
  await sleep(900); // debounced push
  await B.eval(`window.dispatchEvent(new Event("focus")); return true;`);
  await B.until(`(() => { const s = JSON.parse(localStorage.getItem("cl.session")); return s.queue[s.i] !== ${JSON.stringify(onB)}; })()`);
  const nowB = (await current(B)).id;
  log(`  B was on ${onB}; after focus re-sync it shows ${nowB}; elsewhere =`, await B.eval(`return JSON.parse(localStorage.getItem("cl.session")).elsewhere;`));
  shots.push(await B.shot("09-B-after-focus-resync.png"));
  await B.go(BASE + "#/positions");
  await B.eval(`const s = document.querySelector("[data-status]"); s.value = "mastered"; s.dispatchEvent(new Event("change", { bubbles: true })); return true;`);
  await sleep(300);
  log("  B positions (mastered):", await text(B, ".count"));
  shots.push(await B.shot("10-B-positions-mastered.png"));
  await A.go(BASE + "#/");
  await A.until(`document.querySelector(".kpi.study")`);
  log("  dashboard A:", await text(A, ".kpi.study"));

  log("links, deep links, dialogs (device B):");
  await B.go(BASE + "#/train");
  await B.until(`document.querySelector(".panel .prompt")`);
  await B.eval(`const s = document.querySelector("[data-f=phase]"); s.value = "endgame"; s.dispatchEvent(new Event("change", { bubbles: true })); return true;`);
  await B.until(`document.querySelector(".panel .prompt")`);
  log("  saved train filters after picking phase=endgame:", await B.eval(`return localStorage.getItem("cl.filters");`));
  await B.go(BASE + "#/train?tag=hung_piece"); // a Dashboard "Train these →" link
  await B.until(`document.querySelector(".panel .prompt")`);
  log("  after #/train?tag=hung_piece -> url", await B.eval(`return location.hash;`), "| filters", await B.eval(`return localStorage.getItem("cl.filters");`),
    "|", await text(B, ".progress"));
  const deepId = await B.eval(`const s = JSON.parse(localStorage.getItem("cl.session")); return JSON.parse(localStorage.getItem("cl.filters")) && s.queue[s.queue.length - 1];`);
  const other = "d6ce2fa3-e505-11f1-86f3-b0464e01000f:92";
  await B.go(BASE + `#/train?id=${encodeURIComponent(other)}`);
  await B.until(`document.querySelector(".panel .prompt")`);
  log("  deep link ?id=", other, "-> shown", (await current(B)).id === other, "| url", await B.eval(`return location.hash;`), "| last card still queued", (await B.eval(`return JSON.parse(localStorage.getItem("cl.session")).queue;`)).includes(deepId));
  const before = (await current(B)).i;
  await B.key("?");
  await B.until(`document.querySelector("dialog[open]")`);
  shots.push(await B.shot("11-help-dialog.png"));
  await B.key("s"); // ignored while the dialog is open
  log("  'S' with help open changed the card:", (await current(B)).i !== before);
  await B.eval(`document.querySelector("dialog[open]").close(); return true;`);
  await B.key("s");
  log("  'S' after closing skipped:", (await current(B)).i === before + 1, "| events unchanged by skip:", await B.eval(`return ${EVENTS};`));
  check((await current(B)).i === before + 1, "S skips once the help dialog is closed");
  check((await text(B, "#sync")).startsWith("synced"), `B indicator: ${await text(B, "#sync")}`);

  log("another tab's write, with an event the server would refuse (device B):");
  await B.eval(`const L = JSON.parse(localStorage.getItem("cl.log")), dev = JSON.parse(localStorage.getItem("cl.dev"));
    L.events.push({ eid: "smoke-gone-1", id: "no-such-game:1", kind: "learnt", grade: null, attempts: 0, hints: 0, ok: false, ts: Date.now(), dev });
    L.pending.push("smoke-gone-1"); localStorage.setItem("cl.log", JSON.stringify(L));
    window.dispatchEvent(new StorageEvent("storage", { key: "cl.log" })); window.dispatchEvent(new Event("focus")); return true;`);
  await B.until(`document.querySelector("#sync").textContent.includes("not synced")`);
  const tip = await B.eval(`return document.querySelector("#sync").title;`);
  check((await text(B, "#sync")) === "synced ✓ · 1 not synced" && tip.includes("unknown position id no-such-game:1"),
    `indicator counts the refused event: "${await text(B, "#sync")}" / tooltip lists the reason`);
  shots.push(await B.shot("12-B-not-synced-indicator.png"));
  A.close(); B.close();
  await sleep(700);
  if (failures.length) throw new Error(`${failures.length} check(s) failed: ${failures.join("; ")}`);
  log("ok");
}
main().catch((e) => { console.error(e); process.exitCode = 1; }).finally(() => { for (const b of browsers) b.close(); });
