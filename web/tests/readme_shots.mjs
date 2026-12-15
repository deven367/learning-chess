// Regenerates the README screenshots in docs/screenshots/ (not part of `node --test`).
// Drives headless Chromium over the DevTools protocol with Node's built-in WebSocket; no dependencies.
// Start the built bundle on a scratch port with a scratch progress file (the study app records state there, and
// `--no-build` keeps web/dist untouched), then run this against it:
//   uv run chess-learning web serve --no-build --port 8795 --strict-port --progress "$(mktemp -d)/progress.json" &
//   node web/tests/readme_shots.mjs http://127.0.0.1:8795/ docs/screenshots
// Writes report.png, patterns-phone.png, study-trainer.png, study-dashboard.png and study-phone.png (default theme,
// light colour scheme, fresh temporary browser profile). The only study action is revealing hints, which grades nothing.
// The report shot is cut just below its ranked "Top 5" list (at most 900 CSS px tall). Desktop shots use DPR 1.25 (1280 CSS px -> 1600 px); phone shots use a Pixel-class 412×915 viewport at DPR 2.
// Override the browser with $CHROMIUM. Exits non-zero if a page does not finish loading.
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync, existsSync, rmSync } from "node:fs";
import { join, resolve } from "node:path";
import { tmpdir } from "node:os";

const BASE = (process.argv[2] || "http://127.0.0.1:8795/").replace(/\/?$/, "/");
const OUT = resolve(process.argv[3] || "docs/screenshots");
const CHROME = process.env.CHROMIUM || "/usr/bin/chromium";
const UA = "Mozilla/5.0 (Linux; Android 16; Pixel 11 Pro) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Mobile Safari/537.36";
const DESKTOP = (height) => ({ width: 1280, height, deviceScaleFactor: 1.25, mobile: false });
const PHONE = { width: 412, height: 915, deviceScaleFactor: 2, mobile: true };
mkdirSync(OUT, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (...a) => console.log(...a);
const browsers = new Set(); // closed on any exit, so a failed run leaves no headless Chromium behind
process.on("exit", () => { for (const b of browsers) b.close(); });

async function launch(name) {
  const dir = mkdtempSync(join(tmpdir(), `cl-readme-${name}-`));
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
  await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "light" }] });
  const b = {
    name, send,
    async eval(expr) {
      const r = await send("Runtime.evaluate", { expression: `(async () => { ${expr} })()`, awaitPromise: true, returnByValue: true });
      if (r.exceptionDetails) throw new Error(`${name}: ${r.exceptionDetails.exception?.description || r.exceptionDetails.text}`);
      return r.result.value;
    },
    async go(url) { await send("Page.navigate", { url }); await sleep(300); await b.until("document.readyState === 'complete'"); },
    async until(cond, ms = 15000) {
      const t = Date.now();
      while (Date.now() - t < ms) { if (await b.eval(`return !!(${cond});`)) return; await sleep(100); }
      throw new Error(`${name}: timed out waiting for ${cond}`);
    },
    async desktop(height) {
      await send("Emulation.setTouchEmulationEnabled", { enabled: false });
      await send("Emulation.setDeviceMetricsOverride", DESKTOP(height));
    },
    async phone() {
      await send("Emulation.setUserAgentOverride", { userAgent: UA, platform: "Linux armv8l",
        userAgentMetadata: { platform: "Android", platformVersion: "16", architecture: "", model: "Pixel 11 Pro", mobile: true } });
      await send("Emulation.setDeviceMetricsOverride", { ...PHONE, screenOrientation: { type: "portraitPrimary", angle: 0 } });
      await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 5 });
    },
    async click(sel) { await b.eval(`document.querySelector(${JSON.stringify(sel)}).click(); return true;`); await sleep(250); },
    async shot(file) {
      await sleep(500); // let fonts, SVG pieces and transitions settle
      const { data } = await send("Page.captureScreenshot", { format: "png" });
      const p = join(OUT, file); writeFileSync(p, Buffer.from(data, "base64")); log(`  wrote ${p}`); return p;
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

// the trainer is ready once its card, the full 8×8 board with pieces, and the sync badge have settled
const TRAINER_READY = `document.querySelector(".panel .prompt") && document.querySelectorAll("svg.board use[data-sq]").length >= 4
  && document.querySelector("#sync").textContent.includes("synced")`;
const NO_ERROR = `!/Loading…|Could not|Failed|error/i.test(document.querySelector("main#app")?.textContent.slice(0, 400) ?? "")`;

async function trainer(b, phone) {
  await b.go(BASE + "#/train");
  await b.until(TRAINER_READY);
  await b.until(NO_ERROR);
  await b.click('[data-a="hint"]'); await b.click('[data-a="hint"]'); // nudge + threat; hints grade nothing
  await b.until(`document.querySelectorAll(".hint-list li").length >= 2`);
  if (phone) { // keep the board and the revealed hints both above the sticky action bar
    await b.eval(`const r = document.querySelector(".hints").getBoundingClientRect();
      window.scrollTo(0, scrollY + Math.max(0, r.bottom - (innerHeight - 110))); return true;`);
  } else await b.eval(`window.scrollTo(0, 0); return true;`);
}

log("report (desktop 1280×900):");
{
  const b = await launch("report");
  await b.desktop(900);
  await b.go(BASE + "report.html");
  await b.until(`document.body.innerText.length > 500`);
  await b.until(NO_ERROR.replace('main#app', 'body'));
  // end the shot just below the ranked "Top 5" list instead of mid-paragraph (clamped to 700-900 CSS px)
  const h = await b.eval(`const l = document.querySelector("ol"); return l ? Math.ceil(l.getBoundingClientRect().bottom + scrollY) + 40 : 900;`);
  await b.desktop(Math.max(700, Math.min(900, h)));
  await b.shot("report.png");
  b.close();
}

log("patterns (phone):");
{
  const b = await launch("patterns");
  await b.phone();
  await b.go(BASE + "patterns.html");
  await b.until(`document.body.innerText.length > 300`);
  await b.shot("patterns-phone.png");
  b.close();
}

log("study app (desktop 1280×800):");
{
  const b = await launch("study");
  await b.desktop(800);
  await trainer(b, false);
  await b.shot("study-trainer.png");
  await b.go(BASE + "#/");
  await b.until(`document.querySelector(".kpi.study")`);
  await b.eval(`window.scrollTo(0, 0); return true;`);
  await b.shot("study-dashboard.png");
  b.close();
}

log("study app (phone):");
{
  const b = await launch("study-phone");
  await b.phone();
  await trainer(b, true);
  await b.shot("study-phone.png");
  b.close();
}
log("done");
