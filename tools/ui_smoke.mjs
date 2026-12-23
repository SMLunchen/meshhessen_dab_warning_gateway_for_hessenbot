#!/usr/bin/env node
// Smoke test of the web interface in a real browser (Chrome or Edge, headless).
//
//   node tools/ui_smoke.mjs <base-url> <output-dir> <admin-password> [browser-executable]
//   node tools/ui_smoke.mjs http://127.0.0.1:8080 ./ui-smoke dev-admin
//
// Loads the page, logs in, clicks every tab like a user, starts a replay, opens a warning,
// checks a narrow and a dark rendering, and writes screenshots plus report.json.
// To look at the interface with real reception data, see tools/ui_preview.mjs.
// Exit code 1 when a script error occurred, a page shows an error, a tab did not switch,
// content of two pages got mixed, or the page scrolls sideways.
//
// Needs Node 22+ (built-in WebSocket) and a Chromium based browser. No npm packages.
// Run it against the dev stack (compose.dev.yml); it starts a replay in the test namespace.
import { spawn } from "node:child_process";
import fs from "node:fs";

const [, , base, outDir, password, browserArg] = process.argv;
if (!base || !outDir || !password) {
  console.error("usage: node tools/ui_smoke.mjs <base-url> <output-dir> <admin-password> [browser-executable]");
  process.exit(2);
}
const candidates = [
  browserArg, process.env.BROWSER_PATH,
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome",
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
].filter(Boolean);
const browserPath = candidates.find((p) => fs.existsSync(p));
if (!browserPath) { console.error("no Chromium based browser found; pass its path as fourth argument"); process.exit(2); }
const port = 9333;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(outDir, { recursive: true });
const proc = spawn(browserPath, [
  `--remote-debugging-port=${port}`, "--headless=new", "--disable-gpu", `--user-data-dir=${outDir}/profile`,
  "--window-size=1400,1000", "--no-first-run", "--no-default-browser-check", "about:blank",
], { stdio: "ignore" });

async function targets() {
  for (let i = 0; i < 60; i++) {
    try { return await (await fetch(`http://127.0.0.1:${port}/json`)).json(); } catch { await sleep(250); }
  }
  throw new Error("browser did not open its debugging port");
}

const problems = [];
let nextId = 1;
const pending = new Map();
const page = (await targets()).find((t) => t.type === "page");
const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
ws.onmessage = (message) => {
  const data = JSON.parse(message.data);
  if (data.id && pending.has(data.id)) { pending.get(data.id)(data); pending.delete(data.id); return; }
  if (data.method === "Runtime.exceptionThrown") {
    const d = data.params.exceptionDetails;
    problems.push(`EXCEPTION ${d.text} ${d.exception?.description || ""} @ ${d.url || ""}:${d.lineNumber}`);
  }
  if (data.method === "Runtime.consoleAPICalled" && data.params.type === "error") {
    problems.push("CONSOLE " + data.params.args.map((a) => a.value || a.description).join(" "));
  }
  if (data.method === "Log.entryAdded" && data.params.entry.level === "error") {
    problems.push(`LOG ${data.params.entry.text} ${data.params.entry.url || ""}`);
  }
};
const send = (method, params = {}) => new Promise((resolve) => {
  const id = nextId++;
  pending.set(id, resolve);
  ws.send(JSON.stringify({ id, method, params }));
});
const evaluate = async (expression) => {
  const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  if (r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.exception?.description || "evaluate failed");
  return r.result.result.value;
};
const shot = async (name) => {
  const r = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true });
  fs.writeFileSync(`${outDir}/${name}.png`, Buffer.from(r.result.data, "base64"));
};
// A real mouse click at a relative position inside an element, as a user would do it.
const clickAt = async (selector, fx, fy) => {
  const at = await evaluate(`(() => { const e = document.querySelector(${JSON.stringify(selector)}); if (!e) return null;
    e.scrollIntoView({ block: "center" }); const r = e.getBoundingClientRect(); return { x: r.left + r.width * ${fx}, y: r.top + r.height * ${fy} }; })()`);
  if (!at) return false;
  for (const type of ["mouseMoved", "mousePressed", "mouseReleased"]) {
    await send("Input.dispatchMouseEvent", { type, x: at.x, y: at.y, button: type === "mouseMoved" ? "none" : "left", clickCount: type === "mouseMoved" ? 0 : 1 });
  }
  return true;
};
// The pointer moved to a relative position inside an element, without a click.
const moveAt = async (selector, fx, fy) => {
  const at = await evaluate(`(() => { const e = document.querySelector(${JSON.stringify(selector)}); if (!e) return null;
    e.scrollIntoView({ block: "center" }); const r = e.getBoundingClientRect(); return { x: r.left + r.width * ${fx}, y: r.top + r.height * ${fy} }; })()`);
  if (at) await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: at.x, y: at.y, button: "none" });
  return !!at;
};
const describe = () => evaluate(`JSON.stringify({
  hash: location.hash,
  navHidden: document.getElementById('nav').hidden,
  active: [...document.querySelectorAll('#nav a.on')].map(a => a.textContent),
  h1: [...document.querySelectorAll('#view h1')].map(e => e.textContent),
  errors: [...document.querySelectorAll('#view .note.bad')].map(e => e.textContent),
  cards: document.querySelectorAll('#view .card, #view .tile').length,
  svgs: document.querySelectorAll('#view svg').length,
  maps: document.querySelectorAll('#view .leaflet-container').length,
  areaTitle: document.querySelector('#view .area-title')?.textContent || null,
  rows: document.querySelectorAll('#view tbody tr').length,
  overflowX: document.documentElement.scrollWidth > document.documentElement.clientWidth,
})`).then(JSON.parse);

await send("Page.enable"); await send("Runtime.enable"); await send("Log.enable");
await send("Emulation.setDeviceMetricsOverride", { width: 1400, height: 1000, deviceScaleFactor: 1, mobile: false });
await send("Page.navigate", { url: base + "/" });
await sleep(1500);
const report = { login: await describe() };
await shot("00-login");
report.loginStatus = await evaluate(`fetch('/api/ui/login', {method:'POST', headers:{'Content-Type':'application/json','X-Requested-With':'dabgw'},
  body: JSON.stringify({role:'admin', password:${JSON.stringify(password)}})}).then(r => r.status)`);
await send("Page.navigate", { url: base + "/" });
await sleep(2000);

// The state of the receiver next to the page title, on every page.
report.health = await evaluate(`(() => { const e = document.getElementById('health'); return { hidden: e.hidden, text: e.textContent }; })()`);

const tabs = ["dashboard", "rf", "alerts", "events", "delivery", "aux", "test", "tools", "settings"];
for (const [index, tab] of tabs.entries()) {
  // A real click on the tab link, like a user.
  await evaluate(`document.querySelector('#nav a[href="#/${tab}"]').click()`);
  await sleep(tab === "rf" ? 2500 : 1800);
  report[tab] = await describe();
  await shot(`${String(index + 1).padStart(2, "0")}-${tab}`);
}
// Live picture of the signal on the RF page. The dev stack has no decoder, so the answer of
// the gateway to these two requests is replaced by a synthetic one (a block 20 dB above noise,
// three paths, four phase clusters, one identified transmitter, two listed ones, half a
// minute of waterfall). Drawing, hovering, switching and pausing are the page's own.
// Every fourth picture carries one more, weak path, as a real receiver has them near the
// threshold: the page must not grow and shrink with it.
await evaluate(`(() => { const real = window.fetch; let pictures = 0; window.fetch = async (url, opts) => {
  const json = (body) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
  if (String(url).includes('/api/ui/rf/waterfall')) {
    const row = () => btoa(String.fromCharCode(...Array.from({ length: 512 }, (_, i) => (i > 64 && i < 448 ? 190 : 90) + Math.floor(Math.random() * 30))));
    return json({ bins: 512, db_min: -40, db_max: 10, step_s: 5, rows: Array.from({ length: 30 }, (_, i) => [Date.now() / 1000 - 5 * (30 - i), row()]) });
  }
  if (!String(url).includes('/api/ui/rf/signal')) return real(url, opts);
  window.__signalUrl = String(url);
  const noise = () => -Math.log(1 - Math.random());
  const db = Array.from({ length: 512 }, (_, i) => { const khz = (i + 0.5) / 512 * 2048 - 1024;
    return Math.round(100 * Math.log10((Math.abs(khz) <= 768 ? 1 : 0.01) * (noise() + noise() + noise() + noise()) / 4)) / 10; });
  const cir = Array.from({ length: 512 }, () => -40 + 5 * Math.random()); cir[76] = -9; cir[96] = 0; cir[146] = -6;
  const deg = Array.from({ length: 1200 }, () => [45, 135, -135, -45][Math.floor(Math.random() * 4)] + (Math.random() + Math.random() + Math.random() - 1.5) * 16);
  const passing = ++pictures % 4 === 2 ? [{ delay_km: 30.2, delay_us: 100.7, db: -21 }] : [];
  return json({ available: true, at: new Date().toISOString(), sample_rate_hz: 2048000, channel: '5C', frequency_hz: 178352000,
    spectrum: { span_hz: 2048000, block_hz: 1536000, db, floor_db: -20.1, quiet_khz: [800, 920] },
    impulse: { start_km: -28.11, step_km: 0.2928, db: cir, floor_db: -38, guard_km: 73.8,
      paths: [{ delay_km: -5.9, delay_us: -19.5, db: -9 }, { delay_km: 0, delay_us: 0, db: 0 }, { delay_km: 14.6, delay_us: 48.8, db: -6 }, ...passing] },
    constellation: { deg, per_symbol: 16, rms_deg: 8.2, noise_rms_deg: 26 },
    tii: { cells_db: Array.from({ length: 8 }, (_, block) => Array.from({ length: 24 }, (_, sub) => (sub === 3 && [2, 3, 4, 7].includes(block) ? 6.5 : 0))),
      lit_db: 2, codes: [{ main: 12, sub: 3, db: 6.5 }], shared: [], pictures: 60, wanted: 60 },
    site: { location: { lat: 50, lon: 9 }, listed: 2, problems: [], unlisted: [], basis: 'tii',
      // Without a named strongest transmitter the page asks for one; with one it draws the rings.
      // window.__measured: the gateway has recognised the transmitter by its identifier, and
      // then answers with that one whatever the viewer names - as the real one does.
      ...(window.__measured || String(url).includes('anchor=')
        ? { anchor: window.__measured ? { name: 'Testsender West', lat: 50.03, lon: 8.72, kind: 'liste', distance_km: 20, by: 'tii' }
              : { name: 'Sendemast Beispielberg', lat: 50.1, lon: 8.8, kind: 'sender', distance_km: 18.1, by: 'viewer' },
            rings: [{ delay_km: -5.9, radius_km: 12.2, candidates: [] }, { delay_km: 0, radius_km: 18.1, candidates: [{ name: 'Sendemast Beispielberg', lat: 50.1, lon: 8.8, kind: 'sender', miss_km: 0 }] },
              { delay_km: 14.6, radius_km: 32.7, candidates: [{ name: 'Fernmeldeturm Musterhöhe', lat: 49.75, lon: 9.2, kind: 'sender', miss_km: 0.2 }] }] }
        : { explanations: 12, nearby: [{ name: 'Sendemast Beispielberg', lat: 50.1, lon: 8.8, distance_km: 18.1, kind: 'sender' }] }),
      list: 'mitgelieferte',
      paths: { 1: { name: 'Testsender West', code: '12/03', miss_km: 0, sure: true }, 2: { name: 'Testsender Ost', code: null, miss_km: 1.4, sure: false } },
      transmitters: [
        { name: 'Testsender West', code: '12/03', lat: 50.03, lon: 8.72, received: 'identified', tii_db: 6.5, distance_km: 20, bearing_deg: 280, direction: 'westlich', erp_kw: 10, delay_us: 0 },
        { name: 'Testsender Ost', code: '40/07', lat: 49.98, lon: 9.4, received: 'no', tii_db: null, distance_km: 28.8, bearing_deg: 95, direction: 'östlich', erp_kw: null, delay_us: 0 }] } }); }; })()`);
await evaluate(`location.hash = "#/dashboard"`);
await sleep(800);
await evaluate(`document.querySelector('#nav a[href="#/rf"]').click()`);
await sleep(5000);
report.signal = await evaluate(`(() => { const canvases = [...document.querySelectorAll('#view canvas.scope')];
  const painted = canvases.map((c) => { const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0;
    for (let i = 3; i < d.length; i += 4 * 53) if (d[i]) n++; return n; });
  return { canvases: canvases.length, painted, facts: document.querySelector('#view .signal .facts')?.textContent || '',
    paths: document.querySelectorAll('#view .paths tbody tr').length, state: document.getElementById('signal-state')?.textContent || '',
    pathNames: document.querySelector('#view .paths')?.textContent.includes('Testsender West') || false,
    siteMaps: document.querySelectorAll('#view .sites .leaflet-container').length,
    siteRows: [...document.querySelectorAll('#view .signal > .span:last-child > div:last-child tbody tr')].map((tr) => tr.textContent.slice(0, 40)),
    codes: document.querySelector('#view .sites .facts')?.textContent || '',
    spans: [...document.querySelectorAll('#view .signal .segmented .seg')].map((b) => b.textContent),
    fall: document.querySelector('#view .ramp span')?.textContent || '' }; })()`);
// The page holds still while the pictures come in: same height of the card, same rows, for
// six seconds with a path that comes and goes.
report.steady = [];
for (let i = 0; i < 12; i++) {
  report.steady.push(await evaluate(`(() => { const card = document.querySelector('#view .signal'); return Math.round(card.getBoundingClientRect().height) + '/' +
    document.querySelectorAll('#view .paths tbody tr').length + '/' + Math.round(document.documentElement.scrollHeight); })()`));
  await sleep(500);
}
// Naming the strongest transmitter: choose it from the list, see the rings and the towers on
// them, and take the choice back again.
const anchorState = () => evaluate(`({ ask: !!document.getElementById('anchor-pick'), named: document.querySelector('#view .sites .anchor')?.textContent || '',
  rings: document.querySelectorAll('#view .sites .map-ring-label').length, candidates: document.querySelector('#view .paths')?.textContent.includes('Fernmeldeturm Musterhöhe') || false })`);
await evaluate(`window.localStorage.removeItem('dabgw.anchor')`);
report.anchor = { before: await anchorState() };
await evaluate(`(() => { const pick = document.getElementById('anchor-pick'); pick.value = pick.options[1].value; pick.dispatchEvent(new Event('change', { bubbles: true })); })()`);
await sleep(2500);
report.anchor.chosen = await anchorState();
await clickAt("#anchor-clear", 0.5, 0.5);
await sleep(2000);
report.anchor.cleared = await anchorState();
// A click into the map answers the question where the strongest transmitter stands - once.
// With the choice made, a stray click moves nothing any more.
const stored = () => evaluate(`window.localStorage.getItem('dabgw.anchor')`);
await clickAt("#view .sites .leaflet-container", 0.12, 0.5);
await sleep(2500);
report.anchor.byClick = { ...(await anchorState()), picked: await stored() };
await clickAt("#view .sites .leaflet-container", 0.3, 0.88);
await sleep(1500);
report.anchor.byClick.after = await stored();
// Recognised by its identifier: that is measured. The choice the browser remembers is
// dropped and no longer sent, there is nothing to take back, and a click moves nothing.
await evaluate(`window.__measured = true`);
await sleep(3000);
await clickAt("#view .sites .leaflet-container", 0.12, 0.5);
await sleep(2500);
report.anchor.measured = { ...(await anchorState()), stored: await stored(), url: await evaluate(`window.__signalUrl`),
  clear: await evaluate(`!!document.getElementById('anchor-clear')`), cursor: await evaluate(`getComputedStyle(document.querySelector('#view .sites .map')).cursor`) };
await evaluate(`window.__measured = false`);
// The waterfall has a past and two spans of time: switch to the longer one with a real click.
await clickAt("#view .signal .segmented .seg:last-child", 0.5, 0.5);
await sleep(600);
report.signal.fallLong = await evaluate(`document.querySelector('#view .ramp span')?.textContent || ''`);
await moveAt("#view canvas.scope", 0.5, 0.25);
await sleep(400);
report.signal.tooltip = await evaluate(`(() => { const t = document.getElementById('tooltip'); return t.hidden ? '' : t.textContent; })()`);
await shot("02b-rf-live");
await moveAt("#view h1", 0.5, 0.5);
await clickAt("#signal-toggle", 0.5, 0.5);
await sleep(500);
report.signal.paused = await evaluate(`document.getElementById('signal-state').textContent + '|' + document.getElementById('signal-toggle').textContent`);
await clickAt("#signal-toggle", 0.5, 0.5);
// The charts below share the position of the pointer: hovering one marks the same moment in
// the others. Without a receiver only one of them has values, so only that one is checked here.
await moveAt("#view .chart svg:has(.c-line)", 0.5, 0.5);
await sleep(300);
report.sharedCrosshair = await evaluate(`[...document.querySelectorAll('#view .chart svg .c-cross')].filter((e) => e.getAttribute('visibility') === 'visible').length`);
await moveAt("#view h1", 0.5, 0.5);

// Map and place search: type a place like a user, expect its name and a map.
await evaluate(`document.querySelector('#nav a[href="#/tools"]').click()`);
await sleep(2500);
await evaluate(`(() => { const i = document.querySelector('#view form input'); i.value = 'Kassel'; document.querySelector('#view form button').click(); })()`);
await sleep(3500);
report.placeSearch = await describe();
await shot("09b-place-search");
// Click into the overview map (twice, at different places): each click must show the cell
// there. The first version failed exactly here, while every scripted lookup worked.
await evaluate(`location.hash = "#/dashboard"`);
await sleep(800);
await evaluate(`document.querySelector('#nav a[href="#/tools"]').click()`);
await sleep(3000);
report.mapClicks = [];
for (const [fx, fy] of [[0.55, 0.45], [0.35, 0.6]]) {
  await clickAt("#view .map", fx, fy);
  await sleep(3000);
  report.mapClicks.push(await describe());
}
await shot("09c-map-click");
// Impatient user: click through all tabs without waiting. Exactly the last page must remain.
for (const tab of tabs) await evaluate(`document.querySelector('#nav a[href="#/${tab}"]').click()`);
await evaluate(`document.querySelector('#nav a[href="#/alerts"]').click()`);
await sleep(3500);
report.rapidClicks = await describe();

// Test namespace with data: start a replay, look at the list and one alert in detail.
await evaluate(`fetch('/api/ui/replay/start', {method:'POST', headers:{'Content-Type':'application/json','X-Requested-With':'dabgw'},
  body: JSON.stringify({fixture:'03-text-arrives-later-multi-label.jsonl', speed:0})}).then(r => r.status)`);
await sleep(4000);
await evaluate(`document.getElementById('ns-test').click()`);
await evaluate(`document.querySelector('#nav a[href="#/alerts"]').click()`);
await sleep(2000);
report.testAlerts = await describe();
report.testBanner = await evaluate(`!document.getElementById('test-banner').hidden`);
await shot("10-test-alerts");
await evaluate(`document.querySelector('#view tbody tr.clickable')?.click()`);
await sleep(2500);
report.alertDetail = await describe();
await shot("11-alert-detail");
await evaluate(`document.querySelector('#nav a[href="#/test"]').click()`);
await sleep(2500);
report.testPage = await describe();
await shot("12-test-page");
// The nationwide ASA function test: hidden by default, listed under "Test", never under "Live".
await evaluate(`fetch('/api/ui/simulate', {method:'POST', headers:{'Content-Type':'application/json','X-Requested-With':'dabgw'},
  body: JSON.stringify({text:'', stage:0, iid:15, codes:['Z1:894090','Z1:894091','Z1:894094','Z1:894095']})}).then(r => r.status)`);
await sleep(5000);
await evaluate(`document.querySelector('#nav a[href="#/alerts"]').click()`);
await sleep(2500);
const functionTestRows = () => evaluate(`[...document.querySelectorAll('#view tbody tr')].filter(tr => tr.textContent.includes('ASA-Funktionstest')).length`);
report.functionTest = { default: await functionTestRows(), hiddenNote: await evaluate(`document.querySelector('#view').textContent.includes('ausgeblendet')`) };
for (const category of ["test", "live", "function_test", "all"]) {
  await evaluate(`document.getElementById('filter-category').value = ${JSON.stringify(category)}`);
  await clickAt("#view form button[type=submit]", 0.5, 0.5);
  await sleep(1800);
  report.functionTest[category] = await functionTestRows();
}
await shot("12b-function-test-filter");
// Settings explain themselves: a word on every value, and the channel as a list to choose from.
await evaluate(`document.getElementById('ns-live').click()`);
await evaluate(`document.querySelector('#nav a[href="#/settings"]').click()`);
await sleep(2000);
report.settingsHelp = await evaluate(`({ fields: document.querySelectorAll('#view form .kv.form dd input, #view form .kv.form dd select').length,
  help: document.querySelectorAll('#view form .kv.form dt .help').length, channels: document.querySelectorAll('#view select[id="s-decoder.channel"] option').length })`);
await shot("12c-settings");
await evaluate(`document.getElementById('ns-test').click()`);
// Narrow viewport: does anything overflow horizontally?
await send("Emulation.setDeviceMetricsOverride", { width: 420, height: 900, deviceScaleFactor: 1, mobile: true });
await evaluate(`document.querySelector('#nav a[href="#/dashboard"]').click()`);
await sleep(2000);
report.mobileDashboard = await describe();
await shot("13-mobile-dashboard");
// Narrow list of warnings (test data from above): the tabs stay on one line and the table
// turns into a list of entries instead of pushing the page sideways.
await evaluate(`document.querySelector('#nav a[href="#/alerts"]').click()`);
await sleep(2000);
await evaluate(`document.getElementById('filter-category').value = 'all'`);
await clickAt("#view form button[type=submit]", 0.5, 0.5);
await sleep(1800);
report.mobileAlerts = await describe();
report.mobileLayout = await evaluate(`(() => { const cell = document.querySelector('#view tbody td[data-label]');
  return { navHeight: document.getElementById('nav').offsetHeight, cell: cell ? getComputedStyle(cell).display : null,
    label: cell ? getComputedStyle(cell, '::before').content : null }; })()`);
await shot("13b-mobile-alerts");
// Dark mode.
await send("Emulation.setDeviceMetricsOverride", { width: 1400, height: 1000, deviceScaleFactor: 1, mobile: false });
await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "dark" }] });
await evaluate(`document.getElementById('ns-live').click()`);
await evaluate(`document.querySelector('#nav a[href="#/rf"]').click()`);
await sleep(2500);
await shot("14-dark-rf");

const failures = [...problems];
if (report.loginStatus !== 200) failures.push(`login answered ${report.loginStatus}`);
for (const tab of tabs) {
  const r = report[tab];
  if (r.hash !== `#/${tab}`) failures.push(`${tab}: hash is ${r.hash}`);
  if (r.active.length !== 1) failures.push(`${tab}: ${r.active.length} active tabs`);
  if (r.h1.length !== 1) failures.push(`${tab}: ${r.h1.length} headings (${r.h1.join(" | ")})`);
  if (r.errors.length) failures.push(`${tab}: ${r.errors.join("; ")}`);
  if (r.overflowX) failures.push(`${tab}: page scrolls sideways`);
}
if (report.tools.maps !== 1) failures.push(`map page shows ${report.tools.maps} maps`);
if (report.placeSearch.maps !== 1 || !(report.placeSearch.areaTitle || "").includes("Kassel")) {
  failures.push(`place search: ${report.placeSearch.maps} maps, title ${report.placeSearch.areaTitle}`);
}
if (report.alertDetail.maps !== 1 || !report.alertDetail.areaTitle) {
  failures.push(`warning detail: ${report.alertDetail.maps} maps, area ${report.alertDetail.areaTitle}`);
}
for (const [index, r] of report.mapClicks.entries()) {
  if (r.errors.length || r.maps !== 1 || !r.areaTitle) {
    failures.push(`click ${index + 1} into the map: ${r.errors.join("; ") || "no result"} (maps ${r.maps}, title ${r.areaTitle})`);
  }
}
if (report.mapClicks.length === 2 && report.mapClicks[0].areaTitle === report.mapClicks[1].areaTitle) {
  failures.push(`two clicks at different places gave the same place: ${report.mapClicks[0].areaTitle}`);
}
for (const name of ["placeSearch", "rapidClicks", "testAlerts", "alertDetail", "testPage", "mobileDashboard", "mobileAlerts"]) {
  const r = report[name];
  if (r.h1.length !== 1) failures.push(`${name}: ${r.h1.length} headings (${r.h1.join(" | ")})`);
  if (r.errors.length) failures.push(`${name}: ${r.errors.join("; ")}`);
  if (r.overflowX) failures.push(`${name}: page scrolls sideways`);
}
const ft = report.functionTest;
if (ft.default !== 0 || !ft.hiddenNote) failures.push(`function test is not hidden by default (${ft.default} rows, note ${ft.hiddenNote})`);
if (ft.test !== 1 || ft.function_test !== 1 || ft.all !== 1) failures.push(`function test missing under test/function_test/all: ${JSON.stringify(ft)}`);
if (ft.live !== 0) failures.push(`function test is listed under "Live-Signalisierung" (${ft.live} rows)`);
if (report.health.hidden || !report.health.text) failures.push(`no receiver state in the page header (${JSON.stringify(report.health)})`);
const ml = report.mobileLayout;
if (ml.navHeight > 60) failures.push(`narrow screen: the tabs take ${ml.navHeight}px (wrapped onto several lines)`);
if (ml.cell !== "grid" || !ml.label || ml.label === "none") failures.push(`narrow screen: table rows are not shown as labelled entries (${JSON.stringify(ml)})`);
const sh = report.settingsHelp;
if (sh.fields < 25 || sh.help !== sh.fields || sh.channels !== 38) failures.push(`settings: ${sh.fields} fields, ${sh.help} explanations, ${sh.channels} channels`);
if (!report.testBanner) failures.push("test namespace banner is not shown");
if (!report.alertDetail.hash.startsWith("#/alerts/")) failures.push("clicking a warning did not open its detail page");
if (report.rf.svgs < 4) failures.push(`RF page shows ${report.rf.svgs} charts`);
const sig = report.signal;
if (sig.canvases !== 4 || sig.painted.some((n) => n < 50)) failures.push(`live signal: ${sig.canvases} displays, painted ${JSON.stringify(sig.painted)}`);
if (sig.siteMaps !== 1 || sig.siteRows.length !== 2 || !sig.pathNames || !sig.codes.includes("12/03 Testsender West")) {
  failures.push(`live signal: transmitters not shown (${sig.siteMaps} maps, rows ${JSON.stringify(sig.siteRows)}, names in paths ${sig.pathNames}, "${sig.codes.slice(0, 60)}")`);
}
if (new Set(report.steady).size !== 1) failures.push(`live signal: the page changes height while it updates (${JSON.stringify([...new Set(report.steady)])})`);
const an = report.anchor;
if (!an.before.ask || an.before.rings !== 0) failures.push(`strongest transmitter: not asked for (${JSON.stringify(an.before)})`);
if (an.chosen.ask || !an.chosen.named.includes("Sendemast Beispielberg") || an.chosen.rings !== 2 || !an.chosen.candidates) failures.push(`strongest transmitter: choice not shown (${JSON.stringify(an.chosen)})`);
if (!an.cleared.ask || an.cleared.rings !== 0) failures.push(`strongest transmitter: choice not taken back (${JSON.stringify(an.cleared)})`);
if (!an.byClick.picked || an.byClick.ask || an.byClick.rings !== 2) failures.push(`strongest transmitter: a click into the map does not choose (${JSON.stringify(an.byClick)})`);
if (an.byClick.after !== an.byClick.picked) failures.push(`strongest transmitter: a second click into the map moved the choice (${an.byClick.picked} -> ${an.byClick.after})`);
const me = an.measured;
if (me.stored !== null || me.url.includes("anchor=") || me.clear || !me.named.includes("Testsender West") || !me.named.includes("an seiner Kennung erkannt") || me.cursor === "crosshair")
  failures.push(`recognised transmitter: the viewer's point still counts (${JSON.stringify(me)})`);
if (sig.spans.length !== 2 || !sig.fall.includes("5 s") || !sig.fallLong.includes("30 s")) failures.push(`waterfall: spans ${JSON.stringify(sig.spans)}, "${sig.fall}" -> "${sig.fallLong}"`);
if (sig.paths !== 3 || !sig.facts.includes("dB") || !sig.state.includes("Stand")) failures.push(`live signal: figures missing (${sig.paths} paths, "${sig.facts.slice(0, 40)}", "${sig.state}")`);
if (!sig.tooltip.includes("dB") || !sig.tooltip.includes("kHz")) failures.push(`live signal: no value under the pointer ("${sig.tooltip}")`);
if (!sig.paused.startsWith("angehalten|fortsetzen")) failures.push(`live signal: "anhalten" did not pause (${sig.paused})`);
if (report.sharedCrosshair < 1) failures.push("hovering a chart marks nothing");
report.problems = problems;
report.failures = failures;
fs.writeFileSync(`${outDir}/report.json`, JSON.stringify(report, null, 2));
console.log(failures.length ? `FAILED\n - ${failures.join("\n - ")}` : `OK - ${tabs.length} tabs, screenshots in ${outDir}`);
ws.close();
proc.kill();
process.exit(failures.length ? 1 : 0);
