/* Diagnostic interface of the DAB+ Warning Gateway.
 * Plain DOM, no framework, no external requests. Every piece of received data
 * is inserted with textContent - warning texts and labels are untrusted. */
(function () {
"use strict";

const { lineChart, lockStrip, fmtNumber, hideTooltip, sparkline } = window.DabCharts;
const { areaMap } = window.DabMap;
const { spectrumScope, impulseScope, phaseDial, tiiRaster } = window.DabScope;
const root = document.getElementById("view");
const state = { ns: "live", session: null, tz: "Europe/Berlin", cleanup: [] };

// ---------------------------------------------------------------- helpers

function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const key in props || {}) {
    const value = props[key];
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "value") node.value = value;
    else if (key === "checked" || key === "disabled" || key === "hidden" || key === "selected") node[key] = !!value;
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(typeof child === "object" ? child : document.createTextNode(String(child)));
  }
  return node;
}

const present = (children) => children.flat().filter((c) => c !== null && c !== undefined && c !== false);
function setChildren(node, ...children) { node.replaceChildren(...present(children)); }
function add(node, ...children) { node.append(...present(children)); }

async function api(path, options) {
  const opts = Object.assign({ credentials: "same-origin", headers: {} }, options || {});
  if (opts.body !== undefined && typeof opts.body !== "string") {
    opts.body = JSON.stringify(opts.body);
    opts.headers["Content-Type"] = "application/json";
  }
  if (opts.method && opts.method !== "GET") opts.headers["X-Requested-With"] = "dabgw";
  const response = await fetch(path, opts);
  let data = null;
  try { data = await response.json(); } catch (_e) { /* no body */ }
  if (response.status === 401 && !path.endsWith("/login")) { showLogin(); throw new Error("Anmeldung erforderlich"); }
  if (!response.ok) {
    const detail = data && (data.detail || (data.errors && JSON.stringify(data.errors)));
    const error = new Error(detail || `HTTP ${response.status}`);
    error.data = data;
    error.status = response.status;
    throw error;
  }
  return data;
}

function fmtTime(iso, withDate) {
  if (!iso) return "nicht verfügbar";
  const date = typeof iso === "number" ? new Date(iso * 1000) : new Date(iso);
  if (Number.isNaN(date.getTime())) return String(iso);
  const options = { timeZone: state.tz, hour: "2-digit", minute: "2-digit", second: "2-digit" };
  if (withDate !== false) Object.assign(options, { day: "2-digit", month: "2-digit", year: "numeric" });
  try { return date.toLocaleString("de-DE", options); } catch (_e) { return date.toISOString(); }
}

function chartTime(ts, span) {
  const date = new Date(ts * 1000);
  const options = { timeZone: state.tz, hour: "2-digit", minute: "2-digit" };
  if (span === 0 || span <= 3600) options.second = "2-digit";
  if (span === 0 || span > 86400) Object.assign(options, { day: "2-digit", month: "2-digit" });
  try { return date.toLocaleString("de-DE", options); } catch (_e) { return date.toISOString(); }
}

function age(iso) {
  if (!iso) return null;
  const ms = Date.now() - (typeof iso === "number" ? iso * 1000 : new Date(iso).getTime());
  return Number.isNaN(ms) ? null : Math.max(0, Math.round(ms / 1000));
}

function ageText(iso) {
  const seconds = age(iso);
  if (seconds === null) return "nicht verfügbar";
  if (seconds < 90) return `vor ${seconds} s`;
  if (seconds < 5400) return `vor ${Math.round(seconds / 60)} min`;
  if (seconds < 172800) return `vor ${Math.round(seconds / 3600)} h`;
  return `vor ${Math.round(seconds / 86400)} Tagen`;
}

function duration(seconds) {
  if (seconds === null || seconds === undefined) return "nicht verfügbar";
  const d = Math.floor(seconds / 86400), hrs = Math.floor((seconds % 86400) / 3600), m = Math.floor((seconds % 3600) / 60);
  return d ? `${d} d ${hrs} h` : hrs ? `${hrs} h ${m} min` : m ? `${m} min ${seconds % 60} s` : `${seconds} s`;
}

const NA = "nicht verfügbar";
const na = (value, unit, digits) =>
  value === null || value === undefined ? NA : `${fmtNumber(value, digits === undefined ? 1 : digits)}${unit ? " " + unit : ""}`;
// Two values of one measure in one figure ("13,5 / 16 dB"); both missing is said once.
const signed = (value, digits) => (value > 0 ? "+" : value < 0 ? "−" : "") + fmtNumber(Math.abs(value), digits);
const naPair = (a, b, unit, digits) => (a === null || a === undefined) && (b === null || b === undefined) ? NA : `${na(a, "", digits)} / ${na(b, unit, digits)}`;

// State: a shape and a word, colour comes third. "chip" is the same inside a table cell.
function stateBadge(kind, text) { return h("span", { class: `state ${kind}`, text }); }
function chip(kind, text, title) { return h("span", { class: `state chip ${kind}`, text, title }); }

function tile(label, value, sub, small) {
  return h("div", { class: "tile" },
    h("div", { class: "label", text: label }),
    h("div", { class: "value" + (small ? " small" : "") + (value === NA ? " na" : "") }, value),
    sub ? h("div", { class: "sub" }, sub) : null);
}

// A figure that stays on the page and is updated in place, with room for its trend line.
function metricTile(label) {
  const value = h("div", { class: "value" }), sub = h("div", { class: "sub" }), spark = h("div", { class: "spark" });
  return {
    node: h("div", { class: "tile metric" }, h("div", { class: "label", text: label }), value, sub, spark), spark,
    set(text, subText) { value.textContent = text; value.classList.toggle("na", text === NA); sub.textContent = subText || ""; },
  };
}

// A group of states: the heading stays, the rows are replaced on every refresh.
function panel(title, link) {
  const body = h("div");
  return { node: h("section", { class: "card panel" }, h("header", {}, h("h2", { text: title }), link), body), body };
}
function statusRow(label, value, sub) {
  return h("div", { class: "srow" }, h("div", { class: "label", text: label }), h("div", { class: "value" }, value),
    sub ? h("div", { class: "sub" }, sub) : null);
}

function kv(pairs) {
  const dl = h("dl", { class: "kv" });
  for (const [key, value] of pairs) add(dl, h("dt", { text: key }), h("dd", {}, value === null || value === undefined || value === "" ? NA : value));
  return dl;
}

function table(allColumns, rows, onRow, plain) {
  // A column marked optional is left out while no row has anything to show in it.
  const cell = (c, row) => (c.render ? c.render(row) : row[c.key]);
  const blank = (content) => content === null || content === undefined || content === "";
  const columns = allColumns.filter((c) => !c.optional || rows.some((row) => !blank(cell(c, row))));
  const thead = h("tr", {}, columns.map((c) => h("th", { class: c.num ? "num" : null, text: c.title })));
  const body = h("tbody");
  for (const row of rows) {
    const tr = h("tr", onRow ? { class: "clickable", tabindex: "0", onclick: () => onRow(row), onkeydown: (e) => { if (e.key === "Enter") onRow(row); } } : {});
    for (const c of columns) {
      const content = cell(c, row);
      // The column title travels with the cell: on a narrow screen every row is shown as a
      // list of "title: value" and cells without content are left out.
      // clip: the cell keeps to one line and shows the rest on hovering - for tables that are
      // redrawn every second and must not change their height with the length of a name.
      tr.appendChild(h("td", { class: c.num ? "num" : c.clip ? "clip" : null, "data-label": c.title || null,
        title: c.clip && typeof content === "string" ? content : null }, blank(content) ? null : content));
    }
    body.appendChild(tr);
  }
  if (!rows.length) body.appendChild(h("tr", {}, h("td", { colspan: String(columns.length), class: "empty", text: "Keine Einträge" })));
  // plain: a small table of figures that stays a table on a narrow screen as well.
  return h("div", { class: "table-wrap" }, h("table", { class: plain ? "plain" : "stack" }, h("thead", {}, thead), body));
}

function jsonBlock(obj) { return h("pre", { text: JSON.stringify(obj, null, 2) }); }
function errorNote(error) { return h("p", { class: "note bad", text: `Fehler: ${error.message}` }); }
const isAdmin = () => state.session && state.session.role === "admin";
const nsQuery = () => `ns=${state.ns}`;

// ---------------------------------------------------------------- areas in plain language

const fmtKm = (value) => fmtNumber(value, value < 10 ? 1 : 0);
function areaSize(area) {
  if (!area) return null;
  return `ca. ${fmtKm(area.width_km)} × ${fmtKm(area.height_km)} km${area.cells > 1 ? ` · ${area.cells} Zellen` : ""}`;
}
function relevanceText(relevance, regionName, area) {
  if (relevance === "intersects") return `berührt ${regionName}`;
  if (relevance === "outside") {
    const far = area && area.region_distance_km ? ` (ca. ${fmtNumber(area.region_distance_km, 0)} km entfernt)` : "";
    return `außerhalb von ${regionName}${far}`;
  }
  if (relevance === "ensemble") return "gesamtes Sendegebiet, kein bestimmter Ort";
  return "unbekannt";
}
// What an operator reads first: where is it? The location codes stay available as detail.
function areaLabel(area, scope) {
  if (area && area.label) return area.label;
  if (area) return `${area.center.lat.toFixed(3)}° N, ${area.center.lon.toFixed(3)}° O`;
  if (scope === "ensemble") return "gesamtes Sendegebiet";
  return "Gebiet nicht empfangen";
}
// Maps are Leaflet instances and have to be torn down when the page goes away.
async function showMap(container, options) {
  const handle = await areaMap(container, options);
  if (handle) state.cleanup.push(() => handle.remove());
  return handle;
}

// Each page renders into its own container. A page that is still loading when the user
// clicks another tab keeps writing into its (now detached) container and can neither mix
// its content into the new page nor leave a timer behind.
function every(view, ms, fn) {
  if (!view.isConnected) return;
  const id = setInterval(() => { if (view.isConnected) fn(); else clearInterval(id); }, ms);
  state.cleanup.push(() => clearInterval(id));
}

const TEST_LABEL = { test: "Test", actual: "Live-Signalisierung", unknown: "unbekannt" };
const PHASE_LABEL = { pre_trigger: "Pre-trigger", trigger: "Trigger", sustain: "Sustain", end: "End", unknown: "unbekannt" };
const CONTENT_LABEL = { absent: "kein Text", partial: "Text unvollständig", complete: "Text vollständig", unknown: "Text, Vollständigkeit unbekannt" };
const RELEVANCE_LABEL = { intersects: "berührt Region", outside: "außerhalb", ensemble: "gesamtes Ensemble", unknown: "unbekannt" };
const FLAG_LABEL = { function_test: "ASA-Funktionstest", end_not_observed: "Ende nicht beobachtet", association_uncertain: "Zuordnung unsicher" };
const FUNCTION_TEST_TEXT = "Bundesweiter ASA-Funktionstest auf „DR Deutschland“ (5C): alle fünf Minuten ein Testalarm von 30 Sekunden für den veröffentlichten Test-Standort 1253-3513-3668 (Eiffelturm, Paris), nur mit Ansage. Keine Warnung für ein Gebiet in Deutschland.";
const AREA_STATUS_LABEL = { known: "vollständig empfangen", partial: "unvollständig empfangen", unknown: "nicht empfangen" };
const STATE_LABEL = { active: "aktiv", pre_trigger: "Pre-trigger", ended: "Aussendung beendet", lapsed: "Ende nicht beobachtet", discarded: "verworfen" };
const STATE_KIND = { active: "serious", pre_trigger: "warn", ended: "idle", lapsed: "unknown", discarded: "idle" };
const OUTBOX_STATE = { pending: ["unknown", "ausstehend"], delivered: ["good", "übergeben"], dead_letter: ["bad", "abgelehnt"], conflict: ["warn", "Konflikt"], set_aside: ["idle", "abgelegt"] };
const WORKER_STATE = { ok: "in Ordnung", idle: "bereit, noch keine Übergabe", disabled: "deaktiviert", misconfigured: "nicht konfiguriert", unreachable: "Bot nicht erreichbar", auth_error: "Zugang abgelehnt", rejecting: "Bot lehnt Ereignisse ab" };
const RECEIVER_STATE = { receiving: "empfängt", degraded: "empfängt mit Fehlern", starting: "startet", no_signal: "kein Signal", error: "Decoder-Fehler", maintenance: "Wartung (Umstimmen oder Neustart)" };
const WATCHDOG_STATE = { ok: "in Ordnung", backend_unreachable: "Decoder nicht erreichbar", decoder_stalled: "Decoder liefert nichts mehr", no_signal: "kein Signal", gave_up_restarting: "Neustarts aufgegeben" };
const JOB_STATE = { pending: "wartet", running: "läuft", done: "fertig", failed: "fehlgeschlagen", skipped: "übersprungen", superseded: "überholt" };
const TIME_QUALITY = { synced: "synchronisiert", broadcast_validated: "durch DAB-Zeit bestätigt", uncertain: "unsicher" };
const AUX_MODE = { disabled: "aus", enabled_shadow: "Schattenbetrieb", enabled: "aktiv" };
// What the processor made of a warning text, and where that result went.
const RESULT_LABEL = { candidate: ["good", "vollständig"], over_budget: ["warn", "unvollständig"], no_summary: ["idle", "kein Kurztext"], unsupported: ["idle", "nicht bearbeitbar"], error: ["bad", "Fehler im Processor"] };
const DISPOSITION_LABEL = { forwarded: "an den Empfänger übergeben", shadow: "Schattenbetrieb: bleibt hier", local_only: "bleibt hier: diese Ergebnisart wird nicht übergeben", rejected: "abgelehnt: Prüfung nicht bestanden", archived_stale: "verworfen: von neuerer Revision überholt", transport_error: "Processor nicht erreichbar" };
const ORIGIN_LABEL = { dls: "dynamische Labels (DLS)", journaline: "Journaline", other: "andere Quelle", none: "kein Text" };
const outboxState = (value) => { const [kind, text] = OUTBOX_STATE[value] || ["idle", value]; return chip(kind, text); };
// State of one alert message. The phase is added while it says more than the state does.
function alertState(a) {
  const phase = !["ended", "pre_trigger"].includes(a.state) && a.phase && a.phase !== "unknown" ? ` · ${PHASE_LABEL[a.phase] || a.phase}` : "";
  return chip(STATE_KIND[a.state] || "idle", (STATE_LABEL[a.state] || a.state) + phase);
}
// What the receiver is doing right now, in one sentence: for the overview and for the
// indicator in the page header.
function healthOf(s) {
  const r = s.receiver, open = r.open_alerts || [];
  const critical = s.alarms.find((a) => a.level === "critical");
  if (r.asa_state === "active" && open.length && open.every((a) => a.function_test)) {
    return { kind: "info", title: "ASA-Funktionstest läuft – Testalarm, kein echter Alarm", short: "Funktionstest läuft" };
  }
  if (r.asa_state === "active") return { kind: "serious", title: "ASA-Signalisierung aktiv", short: "Alarm signalisiert" };
  if (critical) return { kind: "bad", title: critical.text, short: r.rf_locked ? "Störung" : "kein Empfang", alarm: critical };
  if (r.receiver_state === "starting") return { kind: "unknown", title: "Empfänger startet", short: "startet" };
  if (r.rf_locked && r.asa_state === "not_detected") return { kind: "warn", title: "Empfang vorhanden, aber kein FIG 0/15 im Ensemble", short: "kein ASA im Ensemble" };
  if (r.rf_locked) return { kind: "good", title: "Empfang in Ordnung – kein Alarm signalisiert", short: "Empfang in Ordnung" };
  return { kind: "bad", title: "Kein gültiger DAB-Empfang", short: "kein Empfang" };
}
function setHealth(health) {
  const pill = document.getElementById("health");
  pill.hidden = !health;
  if (!health) return;
  pill.className = `health state ${health.kind}`;
  pill.textContent = health.short;
  pill.title = health.title;
}
let healthTimer = null;
async function pollHealth() {
  try { setHealth(healthOf(await api("/api/ui/status"))); }
  catch (_e) { if (healthTimer) setHealth({ kind: "bad", short: "Gateway antwortet nicht", title: "Die Statusabfrage ist fehlgeschlagen." }); }
}
function watchHealth(on) {
  if (healthTimer) clearInterval(healthTimer);
  healthTimer = on ? setInterval(pollHealth, 15000) : null;
  if (!on) setHealth(null);
}
// Error ratio and block rate per point, derived from the counted blocks.
function deriveRf(data) {
  const points = data.points;
  const step = points.length > 1 ? Math.max(1, (points[points.length - 1].ts - points[0].ts) / (points.length - 1)) : 1;
  for (const p of points) {
    const total = (p.fib_ok || 0) + (p.fib_crc_failed || 0);
    p.crc_pct = p.fib_ok === null || p.fib_ok === undefined || total === 0 ? null : (100 * (p.fib_crc_failed || 0)) / total;
    const seconds = p.samples ? p.samples : data.source === "rf_rollup" ? 60 : step;
    p.fib_rate = p.fib_ok === null || p.fib_ok === undefined ? null : p.fib_ok / seconds;
  }
  return data;
}
const STAGES = ["Level 1 Start", "Level 1 Update", "Level 1 Repeat", "Level 1 Critical", "Level 2 Start", "Level 2 Update", "Level 2 Repeat", "Test"];

// ---------------------------------------------------------------- login

function showLogin() {
  const view = clearView();
  document.getElementById("nav").hidden = true;
  watchHealth(false);
  const roles = (state.session && state.session.roles_available) || {};
  const password = h("input", { type: "password", autocomplete: "current-password", "aria-label": "Passwort" });
  const role = h("select", { "aria-label": "Rolle" },
    h("option", { value: "admin", text: "Administrator" }), h("option", { value: "viewer", text: "Nur lesen" }));
  const message = h("p", { class: "note", role: "alert" });
  if (!roles.admin && !roles.viewer) {
    message.textContent = "Es ist kein Passwort eingerichtet. Admin-Passwort als Secret-Datei (DABGW_ADMIN_PASSWORD_FILE) bereitstellen und den Dienst neu starten.";
  } else if (!roles.admin) {
    message.textContent = "Kein Admin-Passwort eingerichtet: Einstellungen sind gesperrt.";
  }
  const form = h("form", { class: "card login", onsubmit: async (event) => {
    event.preventDefault();
    try {
      await api("/api/ui/login", { method: "POST", body: { role: role.value, password: password.value } });
      await boot();
    } catch (error) { message.textContent = error.message; message.className = "note bad"; }
  } }, h("h1", { text: "Anmeldung" }), h("label", {}, "Rolle", role), h("label", {}, "Passwort", password),
    h("button", { class: "primary", type: "submit", text: "Anmelden" }), message);
  view.appendChild(form);
  password.focus();
}

// ---------------------------------------------------------------- dashboard

async function pageDashboard(view) {
  const hero = h("div", { class: "hero" });
  const alarms = h("ul", { class: "alarms" });
  const reception = panel("Empfang", h("a", { href: "#/rf", text: "RF-Analyse" }));
  const alerting = panel("Alarme", h("a", { href: "#/alerts", text: "Warnungen" }));
  const handover = panel("Weitergabe", h("a", { href: "#/delivery", text: "Übergabe" }));
  // Figures with a trend line first, the two without one last.
  const metricDefs = [
    { id: "snr", label: "SNR", key: "snr_db", unit: "dB", digits: 1 },
    { id: "crc", label: "FIB-CRC-Fehlerquote", key: "crc_pct", unit: "%", digits: 2, zeroBased: true },
    { id: "fib", label: "Gültige FIB pro Sekunde", key: "fib_rate", unit: "", digits: 0, zeroBased: true },
    { id: "freq", label: "Frequenzkorrektur", key: "freq_offset_hz", unit: "Hz", digits: 0 },
    { id: "level", label: "Signalpegel (relativ)" },
    { id: "gain", label: "Gain" },
  ];
  const metrics = {};
  for (const def of metricDefs) metrics[def.id] = metricTile(def.label);
  const trendHint = h("span", { class: "hint" });
  const details = h("div", { class: "grid wide" });
  add(view, h("h1", { text: "Übersicht" }), hero, alarms,
    h("div", { class: "panels" }, reception.node, alerting.node, handover.node),
    h("h2", { class: "section" }, "Messwerte", trendHint),
    h("div", { class: "metrics" }, metricDefs.map((def) => metrics[def.id].node)), details);

  async function refresh() {
    let s;
    try { s = await api("/api/ui/status"); } catch (error) {
      hero.className = "hero bad";
      setChildren(hero, h("div", { class: "hero-title state bad", text: "Status nicht abrufbar" }), h("div", { class: "hero-sub", text: error.message }));
      return;
    }
    const r = s.receiver, b = s.bot, o = b.outbox;
    const health = healthOf(s);
    setHealth(health);
    hero.className = `hero ${health.kind}`;
    setChildren(hero, h("div", { class: `hero-title state ${health.kind}`, text: health.title }),
      h("div", { class: "hero-sub", text: [
        r.channel ? `Kanal ${r.channel}` : "", r.ensemble_label || "",
        r.last_heartbeat_at ? `Heartbeat ${ageText(r.last_heartbeat_at)}` : "",
        `Laufzeit ${duration(s.uptime_s)}`,
      ].filter(Boolean).join(" · ") }));
    // The alarm that is already the headline is not repeated below it.
    setChildren(alarms, ...s.alarms.filter((a) => a !== health.alarm).map((a) => h("li", { class: a.level },
      stateBadge(a.level === "critical" ? "bad" : a.level === "warning" ? "warn" : "info",
        a.level === "critical" ? "Kritisch" : a.level === "warning" ? "Warnung" : "Hinweis"), h("span", { text: a.text }))));

    const decoderOk = !r.backend_error && r.backend_at && age(r.backend_at) < 20;
    const decoderState = s.decoder.backend === "none"
      ? stateBadge("unknown", "kein Decoder konfiguriert")
      : decoderOk ? stateBadge("good", "Decoder erreichbar") : stateBadge("bad", "Decoder nicht erreichbar");
    const syncState = r.rf_locked ? stateBadge("good", "gültiger FIC")
      : r.receiver_state === "starting" ? stateBadge("unknown", "startet") : stateBadge("bad", "kein gültiger FIC");
    const asaState = {
      monitoring: stateBadge("good", "Kein Alarm signalisiert"),
      active: stateBadge("serious", "ASA-Signalisierung aktiv"),
      not_detected: stateBadge("bad", "Kein FIG 0/15 im Ensemble"),
      unknown: stateBadge("unknown", "Empfang unbekannt"),
    }[r.asa_state];
    const botState = !b.enabled ? stateBadge("unknown", "deaktiviert")
      : b.problem ? stateBadge("warn", "nicht konfiguriert")
      : o.state === "ok" || o.state === "idle" ? stateBadge(o.last_success_at ? "good" : "unknown", o.last_success_at ? "erreichbar" : "noch keine Übergabe")
      : o.state === "auth_error" ? stateBadge("bad", "Zugang abgelehnt") : stateBadge("warn", "nicht erreichbar");
    const ft = s.function_test;
    setChildren(reception.body,
      statusRow("SDR / Decoder", decoderState, r.backend.hardware || r.backend_error || s.decoder.url || ""),
      statusRow("DAB-Synchronisation", syncState, r.last_valid_fib_at ? `letzter gültiger FIB ${ageText(r.last_valid_fib_at)}` : "noch kein FIB empfangen"),
      statusRow("ASA / EWS", asaState, r.last_heartbeat_at ? `Heartbeat ${ageText(r.last_heartbeat_at)}` : r.last_asa_signal_at ? `FIG 0/15 ${ageText(r.last_asa_signal_at)}` : "noch kein FIG 0/15 beobachtet"));
    setChildren(alerting.body,
      statusRow("Letzter Alarm", r.last_alert_event_at ? fmtTime(r.last_alert_event_at) : "keiner seit Start", r.open_alerts.length ? `${r.open_alerts.length} offene Warninstanz(en)` : ""),
      statusRow("Letzter Warntext", r.last_text_at ? fmtTime(r.last_text_at) : "keiner seit Start", ""),
      statusRow("ASA-Funktionstest", ft && ft.last_at ? `zuletzt ${ageText(ft.last_at)}` : "noch nicht gesehen",
        ft && ft.last_at ? `${ft.last_24h} in 24 h · Testalarm alle 5 min, kein echter Alarm` : "bundesweiter Testalarm alle 5 min auf 5C"));
    setChildren(handover.body,
      statusRow("Hessenbot-API", botState, b.problem && b.enabled ? b.problem : o.detail || [
        { tls: "TLS", http_loopback: "HTTP, gleiches Gerät (Loopback)", http_local_host: "HTTP, gleiches Gerät", http_allowed: "HTTP unverschlüsselt (ausdrücklich erlaubt)" }[b.connection],
        o.last_success_at ? `letzte Übergabe ${ageText(o.last_success_at)}` : "",
      ].filter(Boolean).join(" · ")),
      statusRow("Outbox", `${o.pending} ausstehend`, `${o.delivered} übergeben, ${o.dead_letter} abgelehnt, ${o.conflict} Konflikt`),
      statusRow("AUX-Processor", AUX_MODE[s.aux.mode] || s.aux.mode, s.aux.last_error ? `Fehler: ${s.aux.last_error}` : s.aux.last_result_at ? `letztes Ergebnis ${ageText(s.aux.last_result_at)}` : ""));

    const stale = r.backend_at && age(r.backend_at) > 15;
    const staleNote = stale ? ` (veraltet, ${ageText(r.backend_at)})` : "";
    const ratio = r.fib_crc_error_ratio;
    const badGain = (r.backend.implausible || []).find((x) => x.startsWith("gain_db"));
    metrics.snr.set(na(r.backend.snr_db, "dB"), `Messung ${r.backend_at ? fmtTime(r.backend_at, false) : NA}${staleNote}`);
    metrics.crc.set(ratio === null ? NA : `${fmtNumber(ratio * 100, 2)} %`, `${r.fib_crc_failed} fehlerhaft von ${r.fib_ok + r.fib_crc_failed} FIB in ${r.fib_window_s} s`);
    metrics.fib.set(r.fib_window_s ? fmtNumber(r.fib_ok / r.fib_window_s, 0) : NA, "Sollwert im Mode I: 125");
    metrics.freq.set(na(r.backend.frequency_offset_hz, "Hz", 0), staleNote.trim());
    metrics.level.set(na(r.backend.signal_dbfs, "dBFS"), "nicht kalibriert; kein absoluter Pegel in dBm");
    metrics.gain.set(na(r.backend.gain_db, "dB"), badGain
      ? `Decoder meldet unplausiblen Wert (${badGain.split("=")[1]}); nicht übernommen`
      : `Einstellung: ${s.settings.gain === "auto" ? "automatisch" : "Stufe " + s.settings.gain}`);

    const sys = s.system.values || {};
    setChildren(details,
      h("div", { class: "card" }, h("h2", { text: "Empfänger" }), kv([
        ["Kanal / Frequenz", `${r.channel || NA} / ${r.frequency_hz ? fmtNumber(r.frequency_hz / 1e6, 3) + " MHz" : NA}`],
        ["Ensemble", r.ensemble_id ? `${r.ensemble_label || "(ohne Label)"} · EId ${r.ensemble_id}${r.ecc ? " · ECC " + r.ecc : ""}` : null],
        ["Überwachter Dienst (SId)", r.monitored_service],
        ["Offene Instanzen", r.open_alerts.length ? r.open_alerts.map((a) => `${PHASE_LABEL[a.phase] || a.phase} (${a.scope === "oe" ? "anderes Ensemble" : "dieses Ensemble"})`).join(", ") : "keine"],
        ["Empfängerzustand", RECEIVER_STATE[r.receiver_state] || r.receiver_state],
        ["Decoder-Watchdog", s.decoder.watchdog_state ? `${WATCHDOG_STATE[s.decoder.watchdog_state] || s.decoder.watchdog_state}${s.decoder.last_watchdog_action ? " · " + s.decoder.last_watchdog_action : ""}` : null],
        ["Journaline-Schnittstelle", s.decoder.journaline_endpoint === true ? "vorhanden" : s.decoder.journaline_endpoint === false ? "vom Backend nicht angeboten" : "noch nicht geprüft"],
      ])),
      h("div", { class: "card" }, h("h2", { text: "Zeit und Versionen" }), kv([
        ["Systemzeit", fmtTime(s.now)],
        ["Zeitqualität", TIME_QUALITY[r.time_quality] || r.time_quality],
        ["DAB-Ensemblezeit", r.broadcast_time ? `${fmtTime(r.broadcast_time)} (Abweichung ${na(r.broadcast_delta_s, "s", 1)})` : null],
        ["Gateway", `${s.software_version} · ID ${s.gateway_id}`],
        ["Decoder", `${r.backend_name} ${r.backend_version}`],
        ["Laufzeit", duration(s.uptime_s)],
        ["Letzte Starts", s.last_restarts.length ? h("ul", {}, s.last_restarts.map((x) => h("li", { text: fmtTime(x.started_at) }))) : null],
      ])),
      h("div", { class: "card" }, h("h2", { text: "System" }), kv([
        ["CPU", na(sys.cpu_pct, "%")], ["Last (1 min)", na(sys.load1, "", 2)],
        ["RAM", sys.mem_used_mb == null ? null : `${fmtNumber(sys.mem_used_mb, 0)} von ${fmtNumber(sys.mem_total_mb, 0)} MB`],
        ["Prozess (RSS / Threads)", sys.rss_mb == null ? `${NA} / ${sys.threads || "?"}` : `${fmtNumber(sys.rss_mb, 0)} MB / ${sys.threads}`],
        ["Temperatur", na(sys.temp_c, "°C")],
        ["Speicher frei", s.storage.free_mb == null ? null : `${fmtNumber(s.storage.free_mb, 0)} von ${fmtNumber(s.storage.total_mb, 0)} MB (Minimum ${fmtNumber(s.storage.min_free_mb, 0)} MB)`],
        ["Datenbank / Artefakte", `${na(s.database.size_mb, "MB", 1)} / ${na(sys.artifacts_mb, "MB", 1)}`],
        ["USB-Aussetzer", `${NA} (vom Decoder nicht gemeldet)`],
        ["Datenalter Systemwerte", s.system.at ? ageText(s.system.at) : null],
      ])),
    );
  }

  // The course of the last minutes inside the figures. Loaded far less often than the state.
  let trend = [];
  function drawTrend() {
    if (!view.isConnected) return;
    let any = false;
    for (const def of metricDefs) {
      if (!def.key) continue;
      const box = metrics[def.id].spark;
      sparkline(box, trend, Object.assign({ title: def.label, formatTime: chartTime }, def));
      any = any || box.childNodes.length > 0;
    }
    trendHint.textContent = any ? "Linie: Verlauf der letzten 15 Minuten" : "";
  }
  async function refreshTrend() {
    try { trend = deriveRf(await api("/api/ui/rf/series?range=15m")).points; } catch (_e) { trend = []; }
    drawTrend();
  }
  let resizeTimer = null;
  const onResize = () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(drawTrend, 250); };
  window.addEventListener("resize", onResize);
  state.cleanup.push(() => { clearTimeout(resizeTimer); window.removeEventListener("resize", onResize); });

  await refresh();
  every(view, 3000, refresh);
  refreshTrend();
  every(view, 20000, refreshTrend);
}

// ---------------------------------------------------------------- RF analysis

// Live picture of the signal: spectrum with waterfall, phase dial, impulse response, and the
// transmitters of the network. One request per second while the page is in front; it stops
// by itself after a while, so a forgotten tab does not keep asking the decoder for ever.
function liveSignal(view) {
  const INTERVAL_MS = 1000, LIMIT_MS = 5 * 60 * 1000;
  const state_ = h("span", { class: "muted", id: "signal-state", role: "status" });
  const toggle = h("button", { type: "button", id: "signal-toggle", text: "anhalten" });
  const note = h("p", { class: "note" });
  const specBox = h("div"), specFacts = h("p", { class: "facts" }), fallNote = h("span");
  const spanSeg = h("div", { class: "segmented", role: "group", "aria-label": "Zeitraum des Wasserfalls", hidden: true });
  const dialBox = h("div", { class: "dial" }), dialFacts = h("p", { class: "facts" });
  const cirBox = h("div"), cirFacts = h("div", { class: "paths" });
  const tiiBox = h("div"), tiiFacts = h("div"), siteMapBox = h("div"), siteNote = h("div"), siteTable = h("div");
  const body = h("div", { class: "signal", hidden: true },
    h("div", {}, h("div", { class: "row" }, h("h3", { text: "Spektrum und Wasserfall" }), h("span", { class: "spacer" }), spanSeg), specBox,
      h("div", { class: "ramp" }, "schwach", h("i", {}), "stark", fallNote), specFacts),
    h("div", {}, h("h3", { text: "Phasenlage der Träger" }), dialBox, dialFacts),
    h("div", { class: "span" }, h("h3", { text: "Impulsantwort: auf welchen Wegen das Signal eintrifft" }), cirBox, cirFacts),
    h("div", { class: "span" }, h("h3", { text: "Sender des Gleichwellennetzes" }),
      h("div", { class: "sites" }, h("div", {}, tiiBox, tiiFacts), h("div", {}, siteMapBox, siteNote)), siteTable));
  const card = h("div", { class: "card" },
    h("div", { class: "row" }, h("h2", { text: "Live-Signal" }), state_, h("span", { class: "spacer" }),
      h("a", { href: "/api/ui/rf/signal", download: "signal.json", text: "Momentaufnahme (JSON)" }), toggle),
    note, body);

  let scopes = null, running = true, busy = false, since = Date.now(), timer = null, idle = 0;
  let siteMap = null, siteMapPending = false, siteKey = "", siteKind = "", wantHistory = true;
  // Where the viewer takes the strongest transmitter to stand ("lat,lon"). Kept in this
  // browser only: it is an assumption of the person looking, not a property of the gateway.
  let anchor = "";
  try { anchor = window.localStorage.getItem("dabgw.anchor") || ""; } catch (_e) { /* storage switched off */ }
  // What a click into the map does just now. "any": the page asks where the strongest
  // transmitter stands, every point is an answer. "towers": the viewer has named it; only a
  // tower on a ring replaces the choice, a stray click moves nothing. "none": the gateway has
  // recognised the transmitter by its identifier, and a measurement is not clicked away.
  let picking = "any";
  function setAnchor(value) {
    anchor = value;
    lastAnchor = null;  // the viewer has decided: nothing of the previous picture is held on to
    try { if (value) window.localStorage.setItem("dabgw.anchor", value); else window.localStorage.removeItem("dabgw.anchor"); } catch (_e) { /* not kept, still used */ }
    idle = 0;
    tick();
  }

  // The list of paths must not flicker: a path joins it once it shows in half of the last
  // eight pictures and leaves it only when it has all but vanished from them. (The gateway
  // already averages the impulse response; this takes care of what is left at the threshold.)
  const recent = [];
  let steady = [];
  function steadyPaths(paths) {
    recent.unshift(paths);
    if (recent.length > 8) recent.length = 8;
    const groups = [];
    for (const list of recent) {
      for (const p of list) {
        let group = groups.find((g) => Math.abs(g.delay_km - p.delay_km) <= 0.3);
        if (!group) groups.push(group = { delay_km: p.delay_km, delay_us: p.delay_us, sum: 0, n: 0 });
        group.sum += p.db; group.n += 1;
      }
    }
    const kept = (g) => steady.some((old) => Math.abs(old.delay_km - g.delay_km) <= 0.3);
    steady = groups.filter((g) => (kept(g) ? g.n >= Math.min(2, recent.length) : g.n >= Math.min(4, recent.length)))
      // A path keeps the distance it was first shown with: 48,7 and 48,9 km are the same path.
      .map((g) => { const old = steady.find((o) => Math.abs(o.delay_km - g.delay_km) <= 0.3); return { delay_km: old ? old.delay_km : g.delay_km, delay_us: old ? old.delay_us : g.delay_us, db: g.sum / g.n }; })
      // Never more than the table has room for: the strongest eight.
      .sort((x, y) => y.db - x.db).slice(0, 8)
      .sort((x, y) => x.delay_km - y.delay_km);
    return steady;
  }
  // What the gateway said about a path last time is kept until it says something else, so
  // that rings and names do not blink when a path is missing from a single picture.
  const ringOf = new Map(), senderOf = new Map();
  // A name the gateway gives a path only now and then is not shown now and then: a weak
  // path moves by a sample from one picture to the next, and with it over the line between
  // "this transmitter" and "possibly this one". A change has to hold for four pictures.
  const senderWait = new Map();
  let anchorSeen = "";
  const keyOf = (p) => { const s0 = steady.find((o) => Math.abs(o.delay_km - p.delay_km) <= 0.3); return s0 ? String(s0.delay_km) : null; };
  let lastAnchor = null, lastAnchorAt = 0;
  function remember(site, rawPaths) {
    // A transmitter named by its identifier can miss the threshold in one evaluation and be
    // back in the next. The picture built on it stays for a quarter of a minute.
    if (site.anchor) { lastAnchor = site.anchor; lastAnchorAt = Date.now(); }
    // Recognised by its identifier: what the viewer once guessed is over, also in the memory
    // of this browser - it must not come back when the identifier is missing for a moment.
    if (site.anchor && site.anchor.by === "tii" && anchor) {
      anchor = "";
      try { window.localStorage.removeItem("dabgw.anchor"); } catch (_e) { /* nothing was kept */ }
    }
    else if (lastAnchor && lastAnchor.by === "tii" && site.location && Date.now() - lastAnchorAt < 15000) { site.anchor = lastAnchor; site.rings = site.rings || []; site.kept = true; }
    (site.rings || []).forEach((ring) => { const key = keyOf(ring); if (key !== null) ringOf.set(key, ring); });
    // While the starting point is merely kept, the gateway has said nothing new about names.
    // Another starting point makes every name another one: nothing of the old ones is held.
    const anchorNow = site.anchor ? `${site.anchor.lat},${site.anchor.lon}` : "";
    if (anchorNow !== anchorSeen) { anchorSeen = anchorNow; senderOf.clear(); senderWait.clear(); }
    const told = (match) => (match ? `${match.name}|${match.sure}` : "");
    if (!site.kept) rawPaths.forEach((p, index) => {
      const key = keyOf(p);
      if (key === null) return;
      const said = (site.paths && site.paths[index]) || null, shown = senderOf.get(key) || null;
      if (told(said) === told(shown)) { senderWait.delete(key); if (said) senderOf.set(key, said); return; } // the same name, a fresh distance
      const wait = senderWait.get(key);
      const times = wait && wait.told === told(said) ? wait.times + 1 : 1;
      if (!shown || times >= 4) { senderWait.delete(key); if (said) senderOf.set(key, said); else senderOf.delete(key); }
      else senderWait.set(key, { told: told(said), times });
    });
    for (const map of [ringOf, senderOf, senderWait]) for (const key of [...map.keys()]) if (!steady.some((o) => String(o.delay_km) === key)) map.delete(key);
    if (!site.rings) ringOf.clear();
  }

  // The past of the waterfall, kept by the gateway while nobody was looking.
  async function loadHistory() {
    wantHistory = false;
    let past;
    try { past = await api("/api/ui/rf/waterfall"); } catch (_e) { return; } // an older gateway has none: the waterfall then starts now
    if (!scopes || !past.rows) return;
    const range = past.db_max - past.db_min;
    const rows = past.rows.map(([at, text]) => {
      const raw = atob(text), db = new Float32Array(raw.length);
      for (let i = 0; i < raw.length; i++) db[i] = past.db_min + (raw.charCodeAt(i) / 255) * range;
      return { at: at * 1000, db };
    });
    scopes.spectrum.setHistory(rows, past.step_s);
    const spans = scopes.spectrum.spans();
    const choices = [spans.shortest, spans.shortest * 6].filter((m, i) => i === 0 || past.step_s > 0);
    spanSeg.hidden = choices.length < 2;
    setChildren(spanSeg, choices.map((minutes) => h("button", {
      type: "button", class: "seg" + (minutes === spans.minutes ? " on" : ""), text: minutes >= 60 ? `${fmtNumber(minutes / 60, 0)} h` : `${fmtNumber(minutes, 0)} min`,
      onclick: (event) => {
        scopes.spectrum.setSpan(minutes);
        for (const button of spanSeg.children) button.classList.toggle("on", button === event.currentTarget);
        describeFall();
      },
    })));
    describeFall();
  }
  function describeFall() {
    const spans = scopes.spectrum.spans(), perRow = (spans.minutes * 60) / 120;
    fallNote.textContent = `· Wasserfall: jede Zeile ${fmtNumber(perRow, 0)} s, oben die neueste`;
  }

  function showSites(s) {
    const site = s.site || { transmitters: [], paths: {}, unlisted: [], problems: [], listed: 0 };
    const tii = s.tii;
    const nameOf = (code) => { const t = site.transmitters.find((x) => x.code === code); return t ? `${code} ${t.name}` : code; };
    const two = (n) => String(n).padStart(2, "0");
    if (tii) {
      scopes.tii.update(tii);
      const codes = tii.codes.map((c) => `${two(c.main)}/${two(c.sub)}`);
      setChildren(tiiFacts,
        h("p", { class: "facts" }, "Erkannte Kennungen (Haupt/Unter): ",
          codes.length ? h("b", { text: codes.map(nameOf).join(" · ") }) : "keine", ".",
          tii.pictures < tii.wanted ? ` Die Auswertung sammelt noch (${tii.pictures} von ${tii.wanted} Nullsymbolen).` : ""),
        tii.shared.map((x) => h("p", { class: "facts", text: `Unterkennung ${x.sub}: ${x.blocks.length} Blöcke belegt – mehrere Sender teilen sie sich. `
          + (site.transmitters.some((t) => t.received === "possible") ? `Aus der Senderliste passen: ${site.transmitters.filter((t) => t.received === "possible" && t.code.endsWith("/" + two(x.sub))).map((t) => `${t.code} ${t.name}`).join(", ") || "keiner"}.`
            : `Es passen ${x.candidates.length} Hauptkennungen; welche es sind, sagt erst eine Senderliste.`) })),
        h("p", { class: "facts", text: "Jeder Sender belegt im Nullsymbol vier von acht Blöcken in der Spalte seiner Unterkennung; welche vier, ist seine Hauptkennung. "
          + "Sichtbar sind auf diesem Weg nur die stärksten Sender – wer mehr als etwa 8 dB unter dem stärksten liegt, geht im Rest unter." }));
    } else {
      setChildren(tiiFacts, h("p", { class: "facts", text: "Senderkennungen: Die Auswertung braucht einige Nullsymbole und beginnt gleich." }));
    }

    // Names, distances, map: as far as the position of the antenna and a list of transmitters are known.
    const located = !!site.location, listed = site.listed > 0;
    const problems = (site.problems || []).map((text) => h("p", { class: "note warn", text }));
    // Per listed transmitter: is one of the paths its own (sure), or possibly its own?
    const pathOf = {}, maybeOf = {};
    for (const match of senderOf.values()) {
      if (match.sure) pathOf[match.name] = match;
      else for (const name of match.name.split(" oder ")) maybeOf[name] = match;
    }
    const rings = steady.map((p) => ringOf.get(String(p.delay_km))).filter(Boolean);
    if (!located) {
      if (siteMap) { siteMap.remove(); siteMap = null; siteKey = ""; }
      setChildren(siteMapBox, problems, h("p", { class: "note" },
        "Mit dem Standort der Antenne (Einstellungen → Standort) zeigt eine Karte, woher die Empfangswege kommen können. ",
        listed ? "" : "Namen zu den Kennungen gibt es mit einer eigenen Senderliste: config/transmitters.csv (Vorlage: config/transmitters.example.csv)."));
      setChildren(siteNote);
    } else {
      // Towers standing on a ring, once each, for the map.
      const candidates = [], seen = new Set();
      for (const ring of rings) for (const c of ring.candidates) if (!seen.has(c.name) && c.kind !== "liste") { seen.add(c.name); candidates.push(c); }
      const sites = {
        receiver: site.location,
        transmitters: site.transmitters.map((t) => ({ name: t.name, lat: t.lat, lon: t.lon, heard: t.received !== "no" || !!pathOf[t.name] })),
        // The ring of the strongest path runs through the chosen transmitter and needs no name.
        rings: rings.map((ring) => ({ radius_km: ring.radius_km, label: ring.delay_km === 0 ? "" : `${signed(ring.delay_km, 1)} km` })),
        candidates, anchor: site.anchor || null,
      };
      const key = JSON.stringify(sites);
      if (key !== siteKey) {
        const kind = `${!!site.anchor}:${sites.transmitters.length}`; // rings appearing or going: look at all of it again
        const refit = siteKind !== kind;
        siteKey = key; siteKind = kind;
        if (siteMap) siteMap.setSites(sites, refit);
        else if (!siteMapPending) {
          siteMapPending = true;
          setChildren(siteMapBox, problems);
          areaMap(siteMapBox, { sites, onPick: (lat, lon, onTower) => { if (picking === "any" || (picking === "towers" && onTower)) setAnchor(`${lat.toFixed(5)},${lon.toFixed(5)}`); } }).then((handle) => {
            siteMap = handle; siteMapPending = false; siteKey = "";
            if (handle) handle.setPicking(picking === "any");
            if (handle) state.cleanup.push(() => handle.remove());
          });
        }
      }
      // Which transmitter is the strongest one? Recognised by its identifier, or failing that
      // named by the viewer; everything else follows from it.
      const measured = !!site.anchor && site.anchor.by === "tii";
      picking = !site.anchor ? "any" : measured ? "none" : "towers";
      if (siteMap) siteMap.setPicking(picking === "any");
      if (site.anchor) {
        setChildren(siteNote, h("div", { class: "anchor" },
          h("span", {}, "Stärkster Sender: ", h("b", { text: site.anchor.name || "gewählter Punkt" }), ` in ${fmtNumber(site.anchor.distance_km, 1)} km.`),
          measured ? h("span", { class: "muted", text: "(an seiner Kennung erkannt)" }) : h("button", { type: "button", class: "link", id: "anchor-clear", text: "aufheben", onclick: () => setAnchor("") })),
          Object.keys(maybeOf).length >= 2 ? h("p", { class: "facts", text: "Mehrere Wege liegen ein bis zwei Kilometer neben einem Sender der Liste. Das spricht für einen Standort der Antenne, der nicht genau stimmt: Ein Kilometer daneben verschiebt die Ringe um bis zu einen Kilometer. Unter Einstellungen auf fünf Nachkommastellen eintragen." }) : null,
          h("p", { class: "facts", text: "Die Ringe zeigen, wo die übrigen Wege herkommen können: Jeder Weg liegt um seinen Laufzeitunterschied weiter oder näher als der stärkste. "
            + "Offene Punkte sind Türme, die auf einem Ring stehen (Liste: GeoNames) – Kandidaten, keine Feststellung. "
            + (measured ? "Die Ringe hängen am erkannten Sender: Das ist gemessen, ein Klick in die Karte ändert daran nichts."
              : "Der Bezug ist gewählt, nicht gemessen: Ein Klick auf einen offenen Punkt nimmt diesen Turm stattdessen, „aufheben“ nimmt die Wahl zurück. Sobald das Gateway einen Sender an seiner Kennung erkennt, gilt der.") }));
      } else {
        const nearby = site.nearby || [];
        setChildren(siteNote, h("div", { class: "anchor" },
          h("label", { for: "anchor-pick", text: "Wo steht der stärkste Sender?" }),
          h("select", { id: "anchor-pick", onchange: (event) => { if (event.target.value) setAnchor(event.target.value); } },
            h("option", { value: "", text: nearby.length ? "aus den Türmen der Umgebung wählen …" : "keine Türme in der Liste" }),
            nearby.map((n) => h("option", { value: `${n.lat},${n.lon}`, text: `${n.name} · ${fmtNumber(n.distance_km, 0)} km` }))),
          h("span", { class: "muted", text: "oder in die Karte klicken" })),
          h("p", { class: "facts", text: "Die Impulsantwort kennt nur Unterschiede in der Entfernung. Erst wenn ein Sender feststeht, lässt sich sagen, wo die anderen stehen können. "
            + (site.explanations > 1 ? `Aus den Laufzeiten allein geht es nicht: ${site.explanations} Senderstandorte würden alle Wege gleich gut erklären.` : "") }));
      }
    }
    if (listed) {
      setChildren(siteTable, table([
        { title: "Sender", render: (t) => h("span", { class: t.received !== "no" || pathOf[t.name] ? "strong" : null, text: t.name }) },
        { title: "Kennung", render: (t) => t.code || "" },
        { title: "Entfernung", num: true, optional: true, render: (t) => (t.distance_km === undefined ? "" : `${fmtNumber(t.distance_km, 1)} km`) },
        { title: "Richtung", optional: true, render: (t) => (t.bearing_deg === undefined ? "" : `${t.direction} (${t.bearing_deg}°)`) },
        { title: "Leistung", num: true, optional: true, render: (t) => (t.erp_kw ? `${fmtNumber(t.erp_kw, 1)} kW` : "") },
        { title: "Empfang", render: (t) => (t.received === "identified" ? chip("good", `Kennung empfangen (${signed(t.tii_db, 1)} dB)`)
          : pathOf[t.name] ? chip("info", "Weg nach Laufzeit zugeordnet")
          : t.received === "possible" ? chip("unknown", "Kennung möglich")
          : maybeOf[t.name] ? chip("unknown", `Weg möglich (${fmtNumber(Math.abs(maybeOf[t.name].miss_km), 1)} km neben dem Ring)`)
          : h("span", { class: "state chip none", text: "nicht erkannt" })) }, // the same box as the others: rows keep their height
      ], site.transmitters, null, true),
      h("p", { class: "facts", text: (site.list === "mitgelieferte"
        ? `Senderliste: die mitgelieferte für Kanal ${s.channel || ""} (${site.listed} Sender, Kennungen und Leistung nach den Tabellen des UKW/TV-Arbeitskreis, Koordinaten GeoNames; ohne Gewähr). Eine eigene Liste in config/transmitters.csv ersetzt sie. `
        : `Senderliste: eigene Liste config/transmitters.csv (${site.listed} Sender). `)
        // One wording for every case: this line is redrawn every second and must not change its length.
        + "Zugeordnet wird über die Laufzeit, und zwar vom stärksten Sender aus, sobald er feststeht (an seiner Kennung erkannt oder gewählt): "
        + "Ein Sender der Liste, der auf dem Ring eines Weges steht, gilt als dessen Sender. Ohne diesen Ausgangspunkt ist eine Zuordnung nur ein Hinweis. "
        + "Verzögert der Netzbetreiber einen Sender, verschiebt sich dessen Ring." }));
    } else setChildren(siteTable);
    return site;
  }

  function show(s) {
    if (!s.available) {
      idle = 4; // nothing to draw: ask again in five seconds, not in one
      note.textContent = s.reason || "Kein Signalbild verfügbar.";
      body.classList.toggle("held", !body.hidden);
      state_.textContent = "";
      return;
    }
    note.textContent = "";
    body.hidden = false;
    body.classList.remove("held");
    // Created with the first picture: only now the boxes have their width.
    if (!scopes) scopes = { spectrum: spectrumScope(specBox), dial: phaseDial(dialBox), impulse: impulseScope(cirBox), tii: tiiRaster(tiiBox) };
    state_.textContent = `Stand ${fmtTime(s.at, false)} · jede Sekunde neu`;
    if (s.spectrum) {
      scopes.spectrum.update(s.spectrum, s);
      if (wantHistory) loadHistory();
      setChildren(specFacts, "Der Block steht ", h("b", { text: `${fmtNumber(-s.spectrum.floor_db, 1)} dB` }),
        ` über dem Rauschen daneben. Mitte ${s.frequency_hz ? fmtNumber(s.frequency_hz / 1e6, 3) + " MHz" : NA}${s.channel ? " (Kanal " + s.channel + ")" : ""}, `
        + `Blockbreite ${fmtNumber(s.spectrum.block_hz / 1e6, 3)} MHz. Kräftige Linie: gleitendes Mittel; gepunktet: Höchstwert der letzten Minute; blass: dieser Augenblick. `
        + "Pegel relativ: 0 dB ist der mittlere Pegel im Block, der Empfänger ist nicht kalibriert.");
    } else specFacts.textContent = "Spektrum: vom Decoder gerade nicht geliefert.";
    if (s.constellation) {
      scopes.dial.update(s.constellation);
      setChildren(dialFacts, "Streuung um die vier Soll-Phasen: ", h("b", { text: `${fmtNumber(s.constellation.rms_deg, 1)}°` }),
        ` (reines Rauschen: ${fmtNumber(s.constellation.noise_rms_deg, 0)}°). Vier scharfe Strahlen sind ein sauberes Signal. `
        + "Winkel: Phasensprung eines Trägers; Abstand von der Mitte: Zeitpunkt im Rahmen.");
    } else dialFacts.textContent = "Phasenlage: nicht verfügbar – der Decoder ist nicht synchronisiert.";
    const paths = s.impulse ? steadyPaths(s.impulse.paths) : [];
    remember(s.site || {}, s.impulse ? s.impulse.paths : []);
    showSites(s);
    if (s.impulse) {
      scopes.impulse.update(s.impulse, paths);
      const sender = (p) => senderOf.get(String(p.delay_km));
      const ring = (p) => ringOf.get(String(p.delay_km));
      setChildren(cirFacts,
        h("div", {}, table([
          { title: "Weg", render: (p) => (p.delay_km === 0 ? "stärkster" : p.delay_km < 0 ? "früher" : "später") },
          { title: "Laufzeitunterschied", num: true, render: (p) => `${signed(p.delay_km, 1)} km` },
          { title: "Laufzeit", num: true, render: (p) => `${signed(p.delay_us, 0)} µs` },
          { title: "Pegel", num: true, render: (p) => `${signed(p.db, 0)} dB` },
          { title: "Sender", optional: true, clip: true, render: (p) => { const m = sender(p); return !m ? "" : m.sure ? m.name : `möglich: ${m.name} (${fmtNumber(Math.abs(m.miss_km), 1)} km neben dem Ring)`; } },
          { title: "Türme auf dem Ring", optional: true, clip: true, render: (p) => {
            const names = ((ring(p) || {}).candidates || []).filter((c) => c.kind !== "liste").map((c) => c.name);
            return names.join(" · ");
          } },
        ], paths, null, true)),
        h("div", {},
          h("p", { class: "facts", text: `Jeder Punkt ist ein Weg, auf dem dasselbe Signal ankommt: ein Sender des Gleichwellennetzes oder eine Reflexion. `
            + `Was bis ${fmtNumber(s.impulse.guard_km, 0)} km (246 µs) nach dem ersten Weg eintrifft, liegt im Schutzintervall und verstärkt den Empfang, statt ihn zu stören. `
            + `Gemittelt über die letzten Sekunden; Rauschen der Messung: ${fmtNumber(s.impulse.floor_db, 0)} dB.` })));
    } else setChildren(cirFacts, h("p", { class: "facts", text: "Impulsantwort: vom Decoder gerade nicht geliefert." }));
  }

  async function tick() {
    if (!view.isConnected || !running || busy || document.hidden) return;
    if (idle > 0) { idle -= 1; return; }
    if (Date.now() - since > LIMIT_MS) {
      pause("Nach fünf Minuten angehalten, damit eine vergessene Seite den Decoder nicht dauerhaft abfragt.");
      return;
    }
    busy = true;
    try { show(await api("/api/ui/rf/signal" + (anchor ? `?anchor=${encodeURIComponent(anchor)}` : ""))); }
    catch (error) {
      if (error.status === 404) pause("Dieses Gateway bietet das Live-Signal noch nicht an (ältere Softwareversion).", true);
      else { note.textContent = `Live-Signal nicht abrufbar: ${error.message}`; state_.textContent = ""; }
    }
    busy = false;
  }
  function pause(reason, final) {
    running = false;
    toggle.textContent = "fortsetzen";
    toggle.hidden = !!final;
    state_.textContent = final ? "" : "angehalten";
    note.textContent = reason || "";
  }
  toggle.addEventListener("click", () => {
    if (running) { pause(""); return; }
    running = true; idle = 0; since = Date.now(); toggle.textContent = "anhalten"; note.textContent = ""; tick();
  });
  let resizeTimer = null;
  const onResize = () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => { if (scopes && view.isConnected) for (const key in scopes) scopes[key].redraw(); }, 200); };
  window.addEventListener("resize", onResize);
  timer = setInterval(tick, INTERVAL_MS);
  state.cleanup.push(() => { clearInterval(timer); clearTimeout(resizeTimer); window.removeEventListener("resize", onResize); });
  tick();
  return card;
}

async function pageRf(view) {
  const ranges = [["live", "Live"], ["15m", "15 min"], ["1h", "1 h"], ["24h", "24 h"], ["7d", "7 d"]];
  let range = "15m", showTable = false, timer = null;
  const seg = h("div", { class: "segmented", role: "group", "aria-label": "Zeitraum" });
  const charts = h("div");
  const summary = h("div", { class: "grid" });
  const tableBox = h("div");
  const extras = h("div");
  const exportCsv = h("a", { href: "#", text: "CSV" });
  const exportJson = h("a", { href: "#", text: "JSON" });
  const tableToggle = h("button", { type: "button", text: "Tabellenansicht", "aria-pressed": "false", onclick: () => {
    showTable = !showTable; tableToggle.setAttribute("aria-pressed", String(showTable)); load();
  } });
  for (const [key, label] of ranges) {
    seg.appendChild(h("button", { type: "button", class: "seg" + (key === range ? " on" : ""), text: label, "data-range": key, onclick: () => {
      range = key;
      for (const button of seg.children) button.classList.toggle("on", button.getAttribute("data-range") === key);
      load();
    } }));
  }
  add(view, h("h1", { text: "RF-Analyse" }), liveSignal(view),
    h("h2", { class: "section", text: "Verlauf" }),
    h("div", { class: "filters toolbar" }, seg, tableToggle, h("span", { class: "spacer" }),
      h("span", { class: "row" }, h("span", { class: "muted", text: "Export:" }), exportCsv, exportJson)),
    summary, charts, tableBox,
    h("div", { class: "card" }, h("h2", { text: "Ensemble und Dienste" }),
      h("p", { class: "muted", text: "Wird nur auf Anforderung geladen, damit der Decoder nicht belastet wird." }),
      h("button", { type: "button", text: "Details laden", onclick: loadExtras }), extras));

  const defs = [
    { key: "snr_db", title: "SNR", unit: "dB", digits: 1, bandMin: "snr_min", bandMax: "snr_max" },
    { key: "freq_offset_hz", title: "Frequenzkorrektur", unit: "Hz", digits: 0 },
    { key: "crc_pct", title: "FIB-CRC-Fehlerquote", unit: "%", digits: 2, zeroBased: true },
    { key: "fib_rate", title: "Gültige FIB pro Sekunde", unit: "", digits: 0, zeroBased: true, reference: { value: 125, label: "Sollwert" } },
  ];

  async function load() {
    charts.classList.add("held");
    let data;
    try { data = await api(`/api/ui/rf/series?range=${range}`); } catch (error) { setChildren(charts, errorNote(error)); return; }
    charts.classList.remove("held");
    exportCsv.href = `/api/ui/rf/series?range=${range}&format=csv`;
    exportJson.href = `/api/ui/rf/series?range=${range}`;
    exportJson.setAttribute("download", `rf-${range}.json`);
    const points = deriveRf(data).points;
    const s = data.summary;
    // Share of the time with a valid FIC: a point is 0 or 1, a minute value the share within it.
    const lock = { sum: 0, n: 0, missing: 0 };
    for (const p of points) {
      if (p.rf_locked === null || p.rf_locked === undefined) lock.missing += 1;
      else { lock.sum += Number(p.rf_locked); lock.n += 1; }
    }
    setChildren(summary, 
      tile("SNR min / max", naPair(s.snr_min, s.snr_max, "dB", 1), "im gewählten Zeitraum"),
      tile("SNR Mittel / Median", naPair(s.snr_avg, s.snr_median, "dB", 1), "im gewählten Zeitraum"),
      tile("FIB-CRC-Fehlerquote", s.fib_crc_error_ratio === null ? NA : `${fmtNumber(s.fib_crc_error_ratio * 100, 3)} %`,
        `${fmtNumber(s.fib_crc_failed, 0)} fehlerhaft von ${fmtNumber(s.fib_ok + s.fib_crc_failed, 0)} FIB`),
      tile("Empfang (FIC gültig)", lock.n ? `${fmtNumber((100 * lock.sum) / lock.n, lock.sum === lock.n ? 0 : 2)} %` : NA,
        lock.n ? `der Zeit mit Messung${lock.missing ? `; ${fmtNumber(lock.missing, 0)} Punkte ohne Messung` : ""}` : "keine Messung im Zeitraum"),
      tile("Datenquelle", { memory: "Arbeitsspeicher (1 s)", rf_samples: "Detailwerte (1 s)", rf_rollup: "Minutenwerte" }[data.source], `${fmtNumber(points.length, 0)} Punkte`, true),
    );
    charts.replaceChildren();
    const sync = { members: [] }; // the four charts share the position of the pointer
    for (const def of defs) {
      const box = h("div");
      const sub = def.bandMin && data.source === "rf_rollup" ? "Linie: Minutenmittel, Fläche: Minimum bis Maximum" : "Lücken: kein Messwert (nicht interpoliert)";
      charts.appendChild(h("div", { class: "card chart" }, h("h2", { text: `${def.title}${def.unit ? " in " + def.unit : ""}` }),
        h("div", { class: "sub", text: sub }), box));
      lineChart(box, points, Object.assign({ formatTime: chartTime, sync }, def, data.source === "rf_rollup" ? {} : { bandMin: null, bandMax: null }));
    }
    const strip = h("div");
    charts.appendChild(h("div", { class: "card chart" }, h("h2", { text: "Empfangszustand (gültiger FIC)" }), strip,
      h("div", { class: "legend" }, h("span", {}, h("i", { class: "ok" }), "FIC gültig"), h("span", {}, h("i", { class: "bad" }), "kein gültiger FIC"), h("span", {}, h("i", { class: "none" }), "keine Messung"))));
    lockStrip(strip, points, chartTime);
    tableBox.replaceChildren();
    if (showTable) {
      tableBox.appendChild(h("div", { class: "card" }, h("h2", { text: "Messwerte" }), table([
        { title: "Zeit", render: (p) => chartTime(p.ts, 0) },
        { title: "SNR dB", num: true, render: (p) => na(p.snr_db, "", 1) },
        { title: "Frequenzkorrektur Hz", num: true, render: (p) => na(p.freq_offset_hz, "", 0) },
        { title: "FIB gültig", num: true, render: (p) => na(p.fib_ok, "", 0) },
        { title: "FIB fehlerhaft", num: true, render: (p) => na(p.fib_crc_failed, "", 0) },
        { title: "Fehlerquote %", num: true, render: (p) => na(p.crc_pct, "", 2) },
        { title: "FIC gültig", render: (p) => (p.rf_locked === null || p.rf_locked === undefined ? "keine Messung" : p.rf_locked >= 0.5 ? "ja" : "nein") },
      ], points.slice().reverse())));
    }
    if (timer) clearInterval(timer);
    if (view.isConnected) timer = setInterval(load, range === "live" ? 2000 : range === "15m" ? 10000 : 60000);
  }
  state.cleanup.push(() => timer && clearInterval(timer));
  let resizeTimer = null;
  const onResize = () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => { if (view.isConnected) load(); }, 250); };
  window.addEventListener("resize", onResize);
  state.cleanup.push(() => window.removeEventListener("resize", onResize));

  async function loadExtras() {
    try {
      const e = await api("/api/ui/ensemble");
      setChildren(extras, 
        h("h3", { text: "Aus dem FIC dekodiert" }),
        kv([["EId", e.fic.eid], ["ECC", e.fic.ecc], ["Label", e.fic.label], ["Ensemblezeit (UTC)", e.fic.time_utc], ["Sub-Channels", e.fic.subchannels.join(", ")], ["Journaline signalisiert (FIG 0/13)", e.journaline_services.join(", ") || "nein"]]),
        table([
          { title: "SId", key: "sid" }, { title: "Label", key: "label" },
          { title: "Komponenten", render: (s) => s.components.map((c) => (c.tmid === 0 ? `Audio SubCh ${c.subchid}` : c.tmid === 3 ? `Paket SCId ${c.scid}` : `Daten SubCh ${c.subchid}`)).join(", ") },
          { title: "Journaline", render: (s) => (s.journaline ? "ja" : "") },
        ], e.fic.services),
        h("h3", { text: "TII (Hinweis auf empfangene Sender)" }),
        e.tii && e.tii.length ? table([{ title: "Comb", key: "comb", num: true }, { title: "Pattern", key: "pattern", num: true }, { title: "Laufzeit km", num: true, render: (t) => na(t.delay_km, "", 1) }], e.tii) : h("p", { class: "muted", text: "nicht verfügbar" }),
        h("p", { class: "note", text: e.note }),
      );
    } catch (error) { setChildren(extras, errorNote(error)); }
  }
  await load();
}

// ---------------------------------------------------------------- warnings

function alertBadges(a) {
  const out = [];
  if ((a.flags || []).includes("function_test")) {
    // Signalled like a real alert, but it is the public function test: say that first.
    out.push(h("span", { class: "badge test", text: FLAG_LABEL.function_test, title: FUNCTION_TEST_TEXT }));
    if (a.test_status === "actual") out.push(h("span", { class: "badge", text: "als echt signalisiert", title: "Gesendet mit einer echten Alarmstufe, nicht mit der Test-Stufe 7" }));
    else out.push(h("span", { class: "badge", text: TEST_LABEL[a.test_status] || a.test_status }));
  } else {
    out.push(h("span", { class: "badge" + (a.test_status !== "actual" ? " test" : " strong"), text: TEST_LABEL[a.test_status] || a.test_status }));
  }
  if (a.mode && a.mode !== "live") out.push(h("span", { class: "badge test", text: a.mode }));
  for (const flag of a.flags || []) if (flag !== "function_test") out.push(h("span", { class: "badge", text: FLAG_LABEL[flag] || flag.replace(/_/g, " ") }));
  return h("span", { class: "row" }, out);
}

// Hand-over of one alert message: what is still open comes first.
function deliveryCell(a) {
  const out = [];
  if (a.failed) out.push(chip("bad", `${a.failed} Fehler`));
  if (a.pending) out.push(chip("unknown", `${a.pending} offen`));
  if (a.delivered) out.push(chip("good", `${a.delivered} übergeben`));
  if (a.set_aside) out.push(chip("idle", `${a.set_aside} abgelegt`));
  return out.length ? h("span", { class: "row" }, out) : h("span", { class: "muted", text: "nichts zu übergeben" });
}

// The short text for the radio that belongs to a warning: how many messages, complete or not.
function shortTextCell(a) {
  const r = a.processor_result;
  if (r && r.status === "candidate") return `${r.parts} ${r.parts === 1 ? "Nachricht" : "Nachrichten"}`;
  if (r && r.status === "over_budget") {
    return h("div", {}, chip("warn", "unvollständig"),
      r.parts_needed ? h("div", { class: "sub", text: `${r.parts} von ${r.parts_needed} Nachrichten` }) : null);
  }
  if (r && RESULT_LABEL[r.status]) return h("span", { class: "muted", text: RESULT_LABEL[r.status][1] });
  return h("span", { class: "muted", text: JOB_STATE[a.processor_state] || a.processor_state || "" });
}

async function pageAlerts(view) {
  const f = {
    q: h("input", { type: "search", placeholder: "Volltext, ID, Dienst" }),
    phase: h("select", {}, h("option", { value: "", text: "alle" }), Object.keys(PHASE_LABEL).map((k) => h("option", { value: k, text: PHASE_LABEL[k] }))),
    // The function test is signalled as real but is a test: it is filtered as one.
    test: h("select", { id: "filter-category", title: FUNCTION_TEST_TEXT }, [
      ["default", "ohne ASA-Funktionstest"], ["all", "alle"], ["live", "Live-Signalisierung"],
      ["test", "Test (auch ASA-Funktionstest)"], ["function_test", "nur ASA-Funktionstest"], ["unknown", "unbekannt"],
    ].map(([value, text]) => h("option", { value, text }))),
    content: h("select", {}, h("option", { value: "", text: "alle" }), Object.keys(CONTENT_LABEL).map((k) => h("option", { value: k, text: CONTENT_LABEL[k] }))),
    relevance: h("select", {}, h("option", { value: "", text: "alle" }), Object.keys(RELEVANCE_LABEL).map((k) => h("option", { value: k, text: RELEVANCE_LABEL[k] }))),
    since: h("input", { type: "date" }), until: h("input", { type: "date" }),
  };
  const result = h("div");
  const label = (text, control) => h("label", {}, text, control);
  // The list starts with the newest hundred; more are fetched on request.
  const PAGE = 100, MOST = 500;
  let shown = PAGE;
  add(view, h("h1", { text: state.ns === "test" ? "Warnungen (Testdaten)" : "Warnungen" }),
    h("form", { class: "filters bar", onsubmit: (e) => { e.preventDefault(); shown = PAGE; load(); } },
      label("Suche", f.q), label("Phase", f.phase), label("Test / Live", f.test), label("Inhalt", f.content),
      label("Gebiet", f.relevance), label("von", f.since), label("bis", f.until),
      h("button", { type: "submit", class: "primary", text: "Filtern" })), result);

  async function load() {
    const params = new URLSearchParams({ ns: state.ns, limit: String(shown) });
    for (const key of ["q", "phase", "content", "relevance"]) if (f[key].value) params.set(key, f[key].value);
    params.set("category", f.test.value);
    if (f.since.value) params.set("since", f.since.value);
    if (f.until.value) params.set("until", f.until.value + "T23:59:59Z");
    result.classList.add("held");
    try {
      const data = await api(`/api/ui/alerts?${params}`);
      result.classList.remove("held");
      setChildren(result,
        h("p", { class: "muted" }, `${data.total} Warninstanz(en)`,
          data.function_tests_hidden ? ` · ${data.function_tests_hidden} ${data.function_tests_hidden === 1 ? "Meldung" : "Meldungen"} des ASA-Funktionstests ausgeblendet ` : "",
          data.function_tests_hidden ? h("button", { type: "button", class: "link", text: "einblenden", onclick: () => { f.test.value = "all"; shown = PAGE; load(); } }) : null),
        data.function_tests_hidden && !data.total ? h("p", { class: "note", text: FUNCTION_TEST_TEXT }) : null,
        h("div", { class: "card" }, table([
          { title: "Zeit", render: (a) => h("span", { class: "nowrap", text: fmtTime(a.first_seen_at) }) },
          { title: "Gebiet", render: (a) => h("div", {}, h("div", { class: "strong", text: areaLabel(a.area, a.area_scope) }),
            h("div", { class: "sub", text: relevanceText(a.relevance, data.region_name || "Region", a.area) })) },
          { title: "Test / Live", render: alertBadges },
          { title: "Verlauf", render: (a) => h("div", {}, alertState(a),
            h("div", { class: "sub", text: a.stage_raw === null ? "Stufe nicht empfangen" : `${STAGES[a.stage_raw]} · IId ${a.incident_id}` })) },
          { title: "Inhalt", render: (a) => (a.original_text
            ? h("div", {}, h("div", { text: a.original_text.slice(0, 90) + (a.original_text.length > 90 ? " …" : "") }),
              h("div", { class: "sub", text: CONTENT_LABEL[a.content_status] || a.content_status }))
            : h("span", { class: "muted", text: CONTENT_LABEL[a.content_status] || a.content_status })) },
          { title: "Quelle", render: (a) => (a.scope === "oe" ? `anderes Ensemble ${a.other_ensemble_id}` : `${a.service_label || "Dienst unbekannt"} · SubCh ${a.subchannel_id ?? "?"}`) },
          { title: "Übergabe", render: deliveryCell },
          { title: "Kurztext", optional: true, render: shortTextCell },
        ], data.items, (a) => { location.hash = `#/alerts/${a.alert_id}`; }),
        data.total > data.items.length ? h("div", { class: "pager" }, `${data.items.length} von ${data.total} angezeigt`,
          shown < MOST
            ? h("button", { type: "button", text: "weitere anzeigen", onclick: () => { shown = Math.min(MOST, shown + PAGE); load(); } })
            : "Mehr zeigt die Liste nicht auf einmal – bitte Zeitraum oder Filter eingrenzen.") : null));
    } catch (error) { setChildren(result, errorNote(error)); }
  }
  await load();
  every(view, 10000, load);
}

function highlightSpans(text, spans) {
  const box = h("div", { class: "original" });
  if (!text) { box.textContent = "Kein Warntext empfangen."; box.classList.add("none"); return box; }
  const chars = Array.from(text); // code points, as in the contract
  const sorted = (spans || []).slice().sort((a, b) => a.start - b.start);
  let position = 0;
  for (const span of sorted) {
    if (span.start < position || span.end > chars.length) continue;
    box.appendChild(document.createTextNode(chars.slice(position, span.start).join("")));
    box.appendChild(h("mark", { title: span.label, text: chars.slice(span.start, span.end).join("") }));
    position = span.end;
  }
  box.appendChild(document.createTextNode(chars.slice(position).join("")));
  return box;
}

// The phases of one alert message in the order they are sent, with what was received of each.
function phaseSteps(frames) {
  const seen = {};
  for (const x of frames) {
    const form = x.decoded && x.decoded.form;
    if (!form) continue;
    const entry = seen[form] || (seen[form] = { first: x.first_seen_at, count: 0 });
    if (x.first_seen_at < entry.first) entry.first = x.first_seen_at;
    entry.count += x.seen_count || 0;
  }
  const order = ["pre_trigger", "trigger", "sustain", "end"];
  if (!order.some((key) => seen[key])) return null;
  return h("ol", { class: "steps" }, order.map((key) => h("li", { class: seen[key] ? "seen" : null },
    h("div", { class: "name", text: PHASE_LABEL[key] }),
    h("div", { class: "when", text: seen[key] ? `ab ${fmtTime(seen[key].first, false)} · ${seen[key].count}× empfangen` : "nicht beobachtet" }))));
}

async function pageAlert(view, alertId) {
  let d, region;
  try {
    [d, region] = await Promise.all([api(`/api/ui/alerts/${encodeURIComponent(alertId)}?${nsQuery()}`), api("/api/ui/region")]);
  } catch (error) { add(view, h("a", { class: "back", href: "#/alerts", text: "← alle Warnungen" }), errorNote(error)); return; }
  const i = d.instance;
  const last = d.revisions[d.revisions.length - 1];
  const env = last ? last.envelope : null;
  const lastResult = d.processor_results.filter((r) => r.response).slice(-1)[0];
  const spans = lastResult && lastResult.response && lastResult.valid ? lastResult.response.evidence_spans : [];

  const source = i.scope === "oe" ? `Verweis auf anderes Ensemble ${i.other_ensemble_id}` : `${i.runtime.service_label || "Dienst unbekannt"} · ${i.runtime.ensemble_label || "Ensemble " + (i.ensemble_id || "?")}`;
  add(view,
    h("a", { class: "back", href: "#/alerts", text: "← alle Warnungen" }),
    h("div", { class: "page-head" },
      h("h1", { text: `Warnung vom ${fmtTime(i.first_seen_at)}` }),
      h("p", { class: "muted", text: `${source} · Warninstanz ${i.alert_id.slice(0, 8)}` }),
      h("div", { class: "row" }, alertState(i), alertBadges(i), h("span", { class: "spacer" }),
        h("a", { href: `/api/ui/export/alert/${encodeURIComponent(i.alert_id)}?${nsQuery()}`, text: "Debug-Bundle exportieren (anonymisiert)" }))),
  );
  if (i.state === "ended" || i.phase === "end") {
    add(view, h("p", { class: "note warn", text: "Die Aussendung dieser Alarmmeldung ist beendet. Das ist keine amtliche Entwarnung." }));
  }
  if ((i.flags || []).includes("function_test")) add(view, h("p", { class: "note", text: FUNCTION_TEST_TEXT }));
  if (i.scope === "oe") {
    add(view, h("p", { class: "note", text: "Verweis auf einen Alarm in einem anderen Ensemble. Der zugehörige Warntext wurde nicht empfangen; das Ende ist hier nicht beobachtbar." }));
  }
  const area = env ? env.warning.area : null;
  const hasCells = !!(area && area.geometry);
  const mapBox = h("div");
  const steps = phaseSteps(d.raw_frames);
  const sent = i.trigger_at && i.ended_at ? Math.round((new Date(i.ended_at) - new Date(i.trigger_at)) / 1000) : null;
  if (steps) {
    add(view, h("div", { class: "card" }, h("h2", { text: "Ablauf der Aussendung" }), steps,
      h("p", { class: "muted", text: (sent !== null && sent >= 0 ? `Vom Trigger bis zum Ende: ${duration(sent)}. ` : "")
        + "Pre-trigger kündigt den Alarm an, Trigger löst ihn aus, Sustain hält ihn, End beendet die Aussendung." })));
  }
  add(view, h("div", { class: "detail" },
    h("div", { class: "stack" },
      h("div", { class: "card" }, h("h2", { text: "Originaltext" }),
        highlightSpans(env && env.warning.original_text, spans),
        h("p", { class: "muted", text: env ? `${CONTENT_LABEL[env.warning.content_status]} · Herkunft: ${ORIGIN_LABEL[env.warning.text_origin] || env.warning.text_origin} · Sprache: ${env.warning.language || "unbekannt"}` : "" }),
        env && env.warning.text_origin === "dls" && env.warning.original_text ? h("p", { class: "muted", text: "Der Text kam in Stücken von höchstens 128 Bytes. Ein Zeilenumbruch steht deshalb auch mitten im Satz; er gehört zur Übertragung, nicht zum Text." }) : null,
        spans.length ? h("p", { class: "muted", text: "Markiert ist, was in den Kurztext eingegangen ist – im Wortlaut oder als Kurzform. Nicht Markiertes hat der Processor weggelassen. Die Art des Stücks steht beim Überfahren mit der Maus." }) : null),
      h("div", { class: "card" }, h("h2", { text: "Quelle und Zustand" }), kv([
        ["Erste Beobachtung", fmtTime(i.first_seen_at)], ["Zuletzt gesehen", fmtTime(i.last_seen_at)],
        ["Empfangsphase", `${PHASE_LABEL[i.phase]} · ${STATE_LABEL[i.state] || i.state}${i.end_reason ? " (" + i.end_reason + ")" : ""}`],
        ["Stage (roh)", i.stage_raw === null ? "nicht empfangen" : `${i.stage_raw} = ${STAGES[i.stage_raw]}`],
        ["Incident Identifier", i.incident_id], ["Ensemble / ECC", `${i.ensemble_id || "?"} / ${i.ecc || "?"}`],
        ["Dienst / Sub-Channel", i.scope === "oe" ? `anderes Ensemble ${i.other_ensemble_id}` : `${i.service_id || "?"} ${i.runtime.service_label || ""} / ${i.subchannel_id ?? "?"}`],
        ["Zeitqualität", env ? TIME_QUALITY[env.time_quality] || env.time_quality : null], ["Decoder", env ? `${env.source.decoder_name} ${env.source.decoder_version}` : null],
        ["Revisionen", String(i.current_revision)],
      ]))),
    h("div", { class: "card chart" }, h("h2", { text: "Warngebiet" }),
      h("p", { class: "area-title", text: areaLabel(i.area, area ? area.scope : null) }),
      kv([
        ["Lage", i.area ? i.area.detail : (area && area.scope === "ensemble" ? "Ohne Standortcodes signalisiert: gilt für das gesamte Versorgungsgebiet des Ensembles." : null)],
        ["Größe", areaSize(i.area)],
        [`Bezug zu ${region.name}`, relevanceText(i.relevance, region.name, i.area)],
        ["Empfang der Gebietsangabe", area ? AREA_STATUS_LABEL[area.status] || area.status : null],
      ]),
      mapBox,
      hasCells ? h("div", { class: "legend" }, h("span", {}, h("i", { class: "cell" }), "signalisiertes Gebiet"), h("span", {}, h("i", { class: "ref" }), ` ${region.name} (Umriss)`)) : null,
      area && area.location_codes.length ? h("details", {}, h("summary", { text: `Technische Angaben (${area.location_codes.length} Standortcodes)` }),
        h("pre", { text: area.location_codes.join("  ") }), i.area ? h("p", { class: "muted", text: i.area.basis }) : null) : null),
  ));
  if (hasCells) showMap(mapBox, { geometry: area.geometry, label: i.area ? i.area.label : null });
  else add(mapBox, h("p", { class: "note", text: "Keine Gebietsgeometrie vorhanden - es wird keine Fläche dargestellt." }));

  if (d.reception.length) {
    const box = h("div");
    add(view, h("div", { class: "card chart" }, h("h2", { text: "SNR in dB rund um das Ereignis" }), box));
    lineChart(box, d.reception, { key: "snr_db", title: "SNR", unit: "dB", digits: 1, formatTime: chartTime });
  }

  add(view, h("div", { class: "card" }, h("h2", { text: "Revisionen (unveränderlich)" }), table([
    { title: "Rev", key: "revision", num: true }, { title: "Zeit", render: (r) => fmtTime(r.created_at) },
    { title: "Ereignis", key: "event_type" }, { title: "Phase", render: (r) => PHASE_LABEL[r.phase] || r.phase },
    { title: "Inhalt", render: (r) => `${CONTENT_LABEL[r.content_status]} (${r.text_origin})` },
    { title: "Hinweise", render: (r) => ((r.envelope.evidence || {}).notes || []).join(" · ") },
    { title: "Details", render: (r) => h("details", {}, h("summary", { text: "Envelope und Rohstruktur" }), jsonBlock(r.envelope), h("h3", { text: "Dekodierte Rohstruktur (Alert Set, DLS/Journaline)" }), jsonBlock(r.raw)) },
  ], d.revisions)));

  add(view, h("div", { class: "card" }, h("h2", { text: "Roh-FIGs (FIG 0/15)" }), table([
    { title: "Zuerst", render: (x) => fmtTime(x.first_seen_at) }, { title: "Zuletzt", render: (x) => fmtTime(x.last_seen_at, false) },
    { title: "Anzahl", key: "seen_count", num: true }, { title: "Form", render: (x) => x.decoded.form },
    { title: "Hex", render: (x) => h("code", { text: x.frame_hex }) },
    { title: "Dekodiert", render: (x) => h("details", {}, h("summary", { text: "anzeigen" }), jsonBlock(x.decoded)) },
  ], d.raw_frames)));

  add(view, h("div", { class: "card" }, h("h2", { text: "Kurztext für den Funk" }),
    h("p", { class: "muted", text: shortTextExplanation(d.aux) }),
    table([
      { title: "Rev", render: (r) => (d.processor_jobs.find((j) => j.job_id === r.job_id) || {}).revision, num: true },
      { title: "Ergebnis", render: (r) => resultChip(r.status) }, { title: "Verbleib", render: (r) => DISPOSITION_LABEL[r.disposition] || r.disposition || "" },
      { title: "Kurztext", render: (r) => messageParts(r.response && r.response.parts, r.summary) },
      { title: "Nachrichten", render: (r) => partCount(r.response && r.response.parts, r.response && r.response.parts_needed, r.summary) },
      { title: "UTF-8-Bytes", render: (r) => partBytes(r.response && r.response.parts, r.summary_utf8_bytes) },
      { title: "Methode", render: (r) => (r.response ? `${r.response.method} ${r.response.processor_version}` : "") },
      { title: "Prüfung", render: (r) => (r.valid ? "technisch zulässig" : (r.errors || []).join("; ")) },
      { title: "Laufzeit ms", key: "runtime_ms", num: true },
    ], d.processor_results),
    resultNotes(lastResult && lastResult.response),
    d.processor_jobs.filter((j) => j.state === "skipped").map((j) => h("p", { class: "note", text: `Revision ${j.revision}: nicht bearbeitet – ${jobHint(j.last_error)}` }))));

  add(view, h("div", { class: "card" }, h("h2", { text: "Übergabe an den Bot" }), table([
    { title: "Rev", key: "revision", num: true }, { title: "Ereignis", key: "event_type" }, { title: "Zustand", render: (o) => outboxState(o.state) },
    { title: "Versuche", key: "attempts", num: true }, { title: "Erzeugt", render: (o) => fmtTime(o.created_at) },
    { title: "Bestätigt (ACK)", render: (o) => (o.delivered_at ? fmtTime(o.delivered_at) : "") },
    { title: "HTTP", key: "last_http_status", num: true }, { title: "Fehler", key: "last_error" },
    { title: "event_id", render: (o) => h("code", { text: o.event_id }) },
  ], d.outbox), h("p", { class: "muted", text: "Ein ACK bestätigt die gespeicherte Übernahme im Bot, keine LoRa-Zustellung." })));

  const artifacts = d.artifacts.filter((a) => !a.deleted_at);
  add(view, h("div", { class: "card" }, h("h2", { text: "Aufzeichnungen" }), artifacts.length ? table([
    { title: "Art", render: (a) => (a.kind === "fic" ? "FIC-Mitschnitt" : "Audio") }, { title: "Größe", num: true, render: (a) => `${fmtNumber(a.size_bytes / 1024, 0)} kB` },
    { title: "SHA-256", render: (a) => h("code", { text: a.sha256 || "läuft noch" }) }, { title: "Hinweis", key: "note" },
    { title: "", render: (a) => (a.kind === "audio" && a.finished_at
      ? h("audio", { controls: "", preload: "none", src: `/api/ui/artifacts/${a.id}?${nsQuery()}` })
      : h("a", { href: `/api/ui/artifacts/${a.id}?${nsQuery()}`, text: "herunterladen" })) },
  ], artifacts) : h("p", { class: "muted", text: "Keine Aufzeichnung vorhanden." })));

  add(view, h("div", { class: "card" }, h("h2", { text: "Ereignisprotokoll" }), table([
    { title: "Zeit", render: (e) => fmtTime(e.at) }, { title: "Ereignis", key: "kind" }, { title: "Details", render: (e) => h("code", { text: e.detail }) },
  ], d.decoder_events)));
}

// ---------------------------------------------------------------- raw events

async function pageEvents(view) {
  const kind = h("input", { type: "search", placeholder: "z. B. signalling_anomaly" });
  const only = h("input", { type: "checkbox" });
  const result = h("div");
  add(view, h("h1", { text: "Rohereignisse" }),
    h("form", { class: "filters bar", onsubmit: (e) => { e.preventDefault(); load(); } },
      h("label", {}, "Ereignisart beginnt mit", kind), h("label", { class: "check" }, only, "nur nicht zugeordnete"), h("button", { type: "submit", class: "primary", text: "Filtern" })), result);
  async function load() {
    try {
      const data = await api(`/api/ui/events?${nsQuery()}&kind=${encodeURIComponent(kind.value)}&unassigned=${only.checked ? 1 : 0}`);
      setChildren(result, 
        h("div", { class: "card" }, h("h2", { text: "Decoder-Ereignisse" }), table([
          { title: "Zeit", render: (e) => fmtTime(e.at) }, { title: "Ereignis", key: "kind" },
          { title: "Warninstanz", render: (e) => (e.alert_id ? h("a", { href: `#/alerts/${e.alert_id}`, text: e.alert_id.slice(0, 8) }) : "") },
          { title: "Details", render: (e) => h("code", { text: JSON.stringify(e.detail) }) },
        ], data.items)),
        h("div", { class: "card" }, h("h2", { text: "Nicht zugeordnete Rohframes" }), table([
          { title: "Zuletzt", render: (x) => fmtTime(x.last_seen_at) }, { title: "Anzahl", key: "seen_count", num: true }, { title: "Hex", render: (x) => h("code", { text: x.frame_hex }) },
        ], data.unassigned_frames)));
    } catch (error) { setChildren(result, errorNote(error)); }
  }
  await load();
}

// ---------------------------------------------------------------- delivery

async function pageDelivery(view) {
  const box = h("div");
  add(view, h("h1", { text: "Übergabe an den Hessenbot" }), box);
  async function load() {
    try {
      const data = await api(`/api/ui/outbox?${nsQuery()}`);
      const w = data.worker || {};
      const open = (w.dead_letter ?? 0) + (w.conflict ?? 0);
      setChildren(box, 
        h("div", { class: "grid" },
          tile("Zustand", WORKER_STATE[w.state] || w.state || "nicht aktiv", w.detail || "", true), tile("Ausstehend", String(w.pending ?? 0), w.oldest_pending_at ? `älteste seit ${fmtTime(w.oldest_pending_at)}` : ""),
          tile("Übergeben", String(w.delivered ?? 0), w.last_success_at ? `zuletzt ${ageText(w.last_success_at)}` : ""), tile("Abgelehnt / Konflikt", `${w.dead_letter ?? 0} / ${w.conflict ?? 0}`, w.set_aside ? `${w.set_aside} als erledigt abgelegt` : "bleiben zur Klärung erhalten")),
        open && isAdmin() && state.ns === "live" ? h("div", { class: "row actions" },
          h("button", { type: "button", text: `Alle ${open} abgelehnten als erledigt ablegen`, onclick: async () => {
            if (!confirm(`${open} abgelehnte Ereignisse als erledigt ablegen? Sie bleiben gespeichert, werden aber nicht mehr übergeben.`)) return;
            try { await api("/api/ui/outbox/set-aside", { method: "POST", body: {} }); load(); } catch (error) { alert(error.message); }
          } }),
          h("span", { class: "muted", text: "Abgelegte Ereignisse bleiben gespeichert und werden nicht mehr an den Bot übergeben." })) : null,
        h("p", { class: "note", text: "Reihenfolge je Warninstanz bleibt erhalten. Eine nachgelieferte alte Warnung erhält dadurch keine neue Gültigkeit; Alter und Modus bewertet der Bot." }),
        h("div", { class: "card" }, table([
          { title: "Nr", key: "seq", num: true }, { title: "Erzeugt", render: (o) => fmtTime(o.created_at) },
          { title: "Warninstanz", render: (o) => h("a", { href: `#/alerts/${o.alert_id}`, text: `${o.alert_id.slice(0, 8)} r${o.revision}` }) },
          { title: "Ereignis", key: "event_type" }, { title: "Zustand", render: (o) => outboxState(o.state) }, { title: "Versuche", key: "attempts", num: true },
          { title: "HTTP", key: "last_http_status", num: true }, { title: "Bytes", key: "bytes", num: true }, { title: "Fehler", key: "last_error" },
          { title: "", render: (o) => ((o.state === "dead_letter" || o.state === "conflict") && isAdmin() && state.ns === "live"
            ? h("span", { class: "row" },
              h("button", { type: "button", text: "erneut einreihen", onclick: async () => { try { await api(`/api/ui/outbox/${o.event_id}/requeue`, { method: "POST", body: {} }); load(); } catch (error) { alert(error.message); } } }),
              h("button", { type: "button", text: "ablegen", title: "Als erledigt ablegen: bleibt gespeichert, wird nicht übergeben", onclick: async () => { try { await api("/api/ui/outbox/set-aside", { method: "POST", body: { event_id: o.event_id } }); load(); } catch (error) { alert(error.message); } } })) : "") },
        ], data.items)));
    } catch (error) { setChildren(box, errorNote(error)); }
  }
  await load();
  every(view, 5000, load);
}

// ---------------------------------------------------------------- AUX

// A result of the processor is one radio message or several, in the order they are sent.
const utf8Bytes = (text) => new TextEncoder().encode(text).length;
function messageParts(parts, summary) {
  if (!parts || parts.length < 2) return summary === null || summary === undefined ? "" : summary;
  return h("ol", { class: "parts" }, parts.map((part) => h("li", { text: part })));
}
function partCount(parts, needed, summary) {
  const have = parts && parts.length ? parts.length : summary ? 1 : 0;
  return needed && needed > have ? `${have} von ${needed}` : have ? String(have) : "";
}
const resultChip = (status) => (RESULT_LABEL[status] ? h("span", { title: status }, chip(RESULT_LABEL[status][0], RESULT_LABEL[status][1])) : status || "kein Ergebnis");
// Why a job has no result, in the words of the operator (the gateway stores it tersely).
function jobHint(text) {
  if (!text) return "";
  if (text.startsWith("superseded")) return "von einer neueren Revision überholt";
  if (text.startsWith("text not proven complete")) return "Text noch nicht vollständig empfangen";
  if (text.startsWith("signal_only")) return "Signal ohne Text";
  if (text.startsWith("revision or text not found")) return "Revision oder Text nicht gefunden";
  if (text.startsWith("timeout")) return "Processor hat nicht rechtzeitig geantwortet";
  return text;
}
// What a short text is and what its limits are just now - said wherever results are shown.
function shortTextExplanation(limits) {
  if (!limits) return "";
  return `Der Processor macht aus dem Originaltext einen Vorschlag für den Funk: eine Nachricht oder mehrere, in Sendereihenfolge. `
    + `Jede darf ${limits.part_utf8_bytes} Bytes lang sein (${limits.max_utf8_bytes} abzüglich ${limits.reserved_utf8_bytes} Reserve für Kennung und Zähler des Empfängers), `
    + `höchstens ${limits.max_parts} je Warnung, Ziel ${limits.target_parts}. „Unvollständig“ heißt: Die Warnung bräuchte mehr Nachrichten als erlaubt; `
    + `übergeben werden dann die ersten, als unvollständig gekennzeichnet. Das Original geht in jedem Fall unverändert an den Empfänger. `
    + `Ob und wie ein Kurztext gesendet wird, entscheidet allein dessen Freigabe-Policy.`;
}
// What the processor says about its own result: what is missing, which rules it used.
function resultNotes(response) {
  if (!response) return null;
  const missing = response.incomplete && response.parts_needed && response.parts
    ? `Es fehlen ${response.parts_needed - response.parts.length} von ${response.parts_needed} Nachrichten. ` : "";
  const notes = ((response.diagnostics || {}).notes || []).filter(Boolean);
  const rules = response.applied_rules || [];
  if (!missing && !notes.length && !rules.length) return null;
  return h("div", {},
    missing ? h("p", { class: "note warn", text: missing + "Dieses Ergebnis darf nicht als vollständig gesendet werden." }) : null,
    notes.length || rules.length ? h("details", {}, h("summary", { text: "Angaben des Processors zum letzten Ergebnis" }),
      rules.length ? h("p", { class: "muted", text: `Angewandte Regeln und Tabelleneinträge: ${rules.join(", ")}` }) : null,
      notes.length ? h("ul", { class: "plain" }, notes.map((note) => h("li", { text: note }))) : null) : null);
}
function partBytes(parts, summaryBytes) {
  return parts && parts.length > 1 ? parts.map(utf8Bytes).join(" + ") : (summaryBytes === null || summaryBytes === undefined ? "" : String(summaryBytes));
}

async function pageAux(view) {
  const box = h("div");
  const text = h("textarea", { placeholder: "Synthetischer Testtext. Wird nur an den Processor geschickt, nicht gespeichert und nicht weitergegeben." });
  const out = h("div");
  add(view, h("h1", { text: "AUX-Processor" }), box);
  if (isAdmin()) {
    add(view, h("div", { class: "card" }, h("h2", { text: "Processor-Test mit synthetischem Text" }), text,
      h("div", { class: "row" }, h("button", { type: "button", class: "primary", text: "Testen", onclick: async () => {
        setChildren(out, h("p", { class: "muted", text: "läuft …" }));
        try {
          const r = await api("/api/ui/processor/test", { method: "POST", body: { text: text.value } });
          setChildren(out, 
            h("p", { class: r.ok ? "note" : "note bad", text: r.ok ? `Technisch zulässig (${r.budget_utf8_bytes} Bytes je Nachricht, ${r.runtime_ms} ms)` : `Nicht zulässig: ${r.detail || (r.validation_errors || []).join("; ")}` }),
            r.response ? h("div", {}, h("h3", { text: "Kandidat" }), h("div", { class: "original" }, r.response.summary === null ? "(kein Kurztext)" : messageParts(r.response.parts, r.response.summary)),
              h("p", { class: "row" }, resultChip(r.response.status), h("span", { class: "muted", text: `${partCount(r.response.parts, r.response.parts_needed, r.response.summary) || 0} Nachricht(en) – erlaubt ${r.max_parts}, Ziel ${r.target_parts} · ${partBytes(r.response.parts, r.response.summary_utf8_bytes)} UTF-8-Bytes` })),
              resultNotes(r.response),
              h("h3", { text: "Was aus dem Testtext wurde" }), highlightSpans(text.value, r.response.evidence_spans),
              h("p", { class: "muted", text: "Markiert ist, was in den Kurztext eingegangen ist – im Wortlaut oder als Kurzform. Nicht Markiertes hat der Processor weggelassen." }),
              h("details", {}, h("summary", { text: "Antwort" }), jsonBlock(r.response))) : null);
        } catch (error) { setChildren(out, errorNote(error)); }
      } })), out));
  }
  async function load() {
    try {
      const data = await api(`/api/ui/processor?${nsQuery()}`);
      const w = data.worker;
      setChildren(box, 
        h("div", { class: "grid" }, tile("Modus", AUX_MODE[w.mode] || w.mode, w.url, true),
          tile("Nachrichten je Warnung", `höchstens ${data.limits.max_parts}, Ziel ${data.limits.target_parts}`, `je ${data.limits.part_utf8_bytes} Bytes`, true),
          tile("Jobs", Object.keys(w.jobs).map((k) => `${JOB_STATE[k] || k}: ${w.jobs[k]}`).join(" · ") || "keine", "", true), tile("Letzter Fehler", w.last_error || "keiner", "", true)),
        h("p", { class: "note", text: shortTextExplanation(data.limits) + (w.mode === "enabled_shadow" ? " Im Schattenbetrieb bleiben die Ergebnisse hier und werden nicht übergeben." : "") }),
        h("div", { class: "card" }, table([
          { title: "Erzeugt", render: (j) => fmtTime(j.created_at) },
          { title: "Warninstanz", render: (j) => h("a", { href: `#/alerts/${j.alert_id}`, text: `${j.alert_id.slice(0, 8)} r${j.revision}` }) },
          { title: "Job", render: (j) => JOB_STATE[j.state] || j.state }, { title: "Ergebnis", render: (j) => (j.result_status ? resultChip(j.result_status) : "") },
          { title: "Verbleib", render: (j) => DISPOSITION_LABEL[j.disposition] || j.disposition || "" },
          { title: "Kurztext", render: (j) => messageParts(j.parts, j.summary) }, { title: "Nachrichten", render: (j) => partCount(j.parts, j.parts_needed, j.summary) },
          { title: "Bytes", render: (j) => partBytes(j.parts, j.summary_utf8_bytes) }, { title: "Versuche", key: "attempts", num: true }, { title: "Hinweis", render: (j) => jobHint(j.last_error) },
        ], data.jobs)));
    } catch (error) { setChildren(box, errorNote(error)); }
  }
  await load();
  every(view, 5000, load);
}

// ---------------------------------------------------------------- test & replay

async function pageTest(view) {
  const status = h("div");
  const list = h("div");
  const bot = h("div");
  const text = h("textarea", { placeholder: "Warntext einfügen (optional). Leer = Signalisierung ohne Text." });
  const stage = h("select", {}, STAGES.map((s, i) => h("option", { value: String(i), text: `${i} - ${s}`, selected: i === 7 })));
  const codes = h("input", { type: "text", placeholder: "z. B. Z1:92C Z1:92D (leer = gesamtes Ensemble)" });
  const message = h("p", { class: "note", role: "status" });
  add(view, h("h1", { text: "Test und Replay" }),
    h("p", { class: "note warn", text: "Alles auf dieser Seite läuft im getrennten Test-Datenbestand mit mode = replay bzw. simulation und geht an einen im Gateway simulierten Bot. Es gibt hier keine Möglichkeit, etwas an den Live-Bot oder auf Funk zu senden. Jeder Lauf ersetzt den bisherigen Test-Datenbestand." }),
    status, h("div", { class: "card" }, h("h2", { text: "Replay-Fixtures" }), list));
  if (isAdmin()) {
    add(view, h("div", { class: "card" }, h("h2", { text: "Simulierter Alarm aus eingefügtem Text" }), text,
      h("div", { class: "filters" }, h("label", {}, "Stage", stage), h("label", {}, "Location Codes", codes),
        h("button", { type: "button", class: "primary", text: "Simulation starten", onclick: async () => {
          try {
            await api("/api/ui/simulate", { method: "POST", body: { text: text.value, stage: Number(stage.value), codes: codes.value.split(/[\s,;]+/).filter(Boolean) } });
            message.textContent = "Simulation gestartet."; setNamespace("test"); load();
          } catch (error) { message.textContent = error.message; }
        } })), message));
  }
  add(view, h("div", { class: "card" }, h("h2", { text: "Vom simulierten Bot angenommene Ereignisse" }), bot));

  async function load() {
    try {
      const data = await api("/api/ui/replay/fixtures");
      const s = data.status;
      setChildren(status, h("div", { class: "grid" },
        tile("Testlauf", { idle: "kein Lauf", running: "läuft", finished: "abgeschlossen", stopped: "abgebrochen", error: "Fehler" }[s.state] || s.state, s.fixture ? `${s.mode}: ${s.fixture}` : "", true),
        tile("Position", s.duration_s ? `${fmtNumber(s.position_s, 0)} von ${fmtNumber(s.duration_s, 0)} s` : "nicht verfügbar", s.error || "", true),
        tile("Warninstanzen (Test)", String(s.alerts ?? 0), s.outbox ? `Outbox: ${s.outbox.pending} offen, ${s.outbox.delivered} übergeben` : "", true),
        tile("Ziel", s.target || "simulierter Bot (intern)", s.synthetic === false ? "Aufzeichnung" : s.synthetic ? "synthetische Testdaten" : "", true)),
        isAdmin() ? h("div", { class: "row actions" },
          h("button", { type: "button", text: "Lauf abbrechen", disabled: s.state !== "running", onclick: async () => { await api("/api/ui/replay/stop", { method: "POST", body: {} }); load(); } }),
          h("button", { type: "button", class: "danger", text: "Test-Datenbestand leeren", onclick: async () => { await api("/api/ui/replay/reset", { method: "POST", body: {} }); load(); } })) : null);
      setChildren(list, table([
        { title: "Fixture", key: "name" }, { title: "Beschreibung", render: (x) => x.description || x.error || "" },
        { title: "Art", render: (x) => (x.synthetic ? "synthetisch" : x.synthetic === false ? "Aufzeichnung" : "") },
        { title: "Dauer s", key: "duration_s", num: true }, { title: "Ereignisse", key: "events", num: true },
        { title: "", render: (x) => (isAdmin() && !x.error ? h("button", { type: "button", text: "abspielen", disabled: s.state === "running", onclick: async () => {
          try { await api("/api/ui/replay/start", { method: "POST", body: { fixture: x.name } }); setNamespace("test"); load(); } catch (error) { alert(error.message); }
        } }) : "") },
      ], data.items));
      const received = await api("/api/ui/replay/bot");
      setChildren(bot, table([
        { title: "Empfangen", render: (e) => fmtTime(e.received_at) }, { title: "Ereignis", key: "event_type" }, { title: "Modus", key: "mode" },
        { title: "Warninstanz", render: (e) => h("a", { href: `#/alerts/${e.alert_id}`, text: `${e.alert_id.slice(0, 8)} r${e.revision}` }) },
        { title: "event_id", render: (e) => h("code", { text: e.event_id }) },
      ], received.items), received.conflicts.length ? h("p", { class: "note bad", text: `Konflikte: ${received.conflicts.join("; ")}` }) : null);
    } catch (error) { setChildren(status, errorNote(error)); }
  }
  await load();
  every(view, 2000, load);
}

// ---------------------------------------------------------------- place, coordinates or code on the map

async function pageTools(view) {
  const region = await api("/api/ui/region");
  const query = h("input", { type: "search", class: "wide", placeholder: "Ort, Koordinaten oder Standortcode", "aria-label": "Ort, Koordinaten oder Standortcode" });
  const out = h("div");
  const mapBox = h("div");
  let current = null;

  async function draw(result, keepView) {
    const view0 = keepView && current ? { center: current.map.getCenter(), zoom: current.map.getZoom() } : null;
    if (current) current.remove();
    current = await showMap(mapBox, { geometry: result && result.geometry, point: result && result.point, tall: true, view: view0, onPick: (lat, lon) => lookup({ lat: lat.toFixed(5), lon: lon.toFixed(5) }, true) });
  }

  async function lookup(params, keepView) {
    try {
      const r = await api(`/api/ui/location?${new URLSearchParams(params)}`);
      const cell = r.cells[0];
      const typed = r.kind === "place" && r.place ? `${r.place.name}${r.place.state ? ", " + r.place.state : ""}` : null;
      setChildren(out, h("div", { class: "card" },
        h("p", { class: "area-title", text: typed || areaLabel(r.area, "coded") }),
        kv([
          typed ? ["Ortsmitte laut Ortsliste", `${fmtNumber(r.place.lat, 4)}° N, ${fmtNumber(r.place.lon, 4)}° O`] : ["Lage", r.area ? r.area.detail : null],
          [`Bezug zu ${region.name}`, relevanceText(r.relevance, region.name, r.area)],
          [r.kind === "code" ? "Größe des Gebiets" : "Zelle an dieser Stelle", areaSize(r.area)],
        ]),
        r.alternatives.length ? h("p", { class: "row" }, h("span", { class: "muted", text: "Anderer Ort gemeint?" }),
          r.alternatives.map((p) => h("button", { type: "button", class: "link", text: `${p.name}${p.state ? " (" + p.state + ")" : p.country !== "DE" ? " (" + p.country + ")" : ""}`,
            onclick: () => lookup({ lat: p.lat, lon: p.lon }) }))) : null,
        h("details", {}, h("summary", { text: "Technische Angaben" }), kv([
          ["Standortcode", r.code],
          ["Eingabeformat für Empfänger (Anhang A)", r.presentation || "nur für sechsstellige Codes"],
          ["Zellgrenzen", `${cell.lat_s.toFixed(5)}° bis ${cell.lat_n.toFixed(5)}° N, ${cell.lon_w.toFixed(5)}° bis ${cell.lon_e.toFixed(5)}° O`],
          ["Grundlage", r.area ? r.area.basis : null],
        ]))));
      await draw(r, keepView);
    } catch (error) { setChildren(out, errorNote(error)); }
  }

  add(view, h("h1", { text: "Karte und Standort" }),
    h("form", { class: "filters", onsubmit: (e) => { e.preventDefault(); if (query.value.trim()) lookup({ q: query.value.trim() }); } },
      query, h("button", { type: "submit", class: "primary", text: "Anzeigen" })),
    h("p", { class: "muted", text: "Zum Beispiel: Kassel · 50.11, 8.68 · Z1:87BDAB · 1252-8477-6411. Ein Klick in die Karte zeigt die Zelle an dieser Stelle. Standortcodes werden dabei automatisch übersetzt." }),
    out,
    h("div", { class: "card chart" }, mapBox,
      h("div", { class: "legend" }, h("span", {}, h("i", { class: "cell" }), "Zelle bzw. Gebiet"), h("span", {}, h("i", { class: "ref" }), ` ${region.name} (Umriss)`))));
  await draw(null, false);
}

// ---------------------------------------------------------------- settings

const SETTING_LABELS = {
  "gateway.gateway_id": "Gateway-ID",
  "decoder.channel": "DAB-Kanal", "decoder.gain": "Verstärkung (Gain)", "decoder.ppm": "Frequenzkorrektur in ppm",
  "decoder.device": "Welcher SDR-Stick", "decoder.service_sid": "Warndienst: Service-ID (SId)",
  "decoder.service_label": "Warndienst: Name",
  "receiver.location": "Standort der Antenne",
  "bot.enabled": "Übergabe aktiv", "bot.url": "Adresse des Empfängers (Hessenbot)",
  "bot.ca_file": "Eigene Zertifizierungsstelle (CA-Datei)", "bot.status_interval_s": "Zustandsmeldung alle … Sekunden",
  "aux.mode": "Betriebsart", "aux.url": "Adresse des Processors", "aux.timeout_s": "Wartezeit in Sekunden",
  "aux.max_utf8_bytes": "Länge einer Funknachricht in Bytes", "aux.reserved_utf8_bytes": "davon Reserve für den Empfänger",
  "aux.max_parts": "höchstens so viele Funknachrichten je Warnung", "aux.target_parts": "Ziel: so viele Funknachrichten",
  "recording.audio_enabled": "Ansage mitschneiden", "recording.fic_enabled": "Steuerdaten (FIC) mitschneiden",
  "recording.artifact_quota_mb": "Platz für Mitschnitte in MB",
  "retention.alerts_days": "Warnungen", "retention.function_test_days": "ASA-Funktionstest",
  "retention.decoder_events_days": "Rohereignisse", "retention.rf_detail_days": "RF-Messwerte im Sekundentakt",
  "retention.rf_rollup_days": "RF-Messwerte im Minutentakt", "retention.delivery_log_days": "Zustellprotokoll",
  "retention.min_free_mb": "Mindestens frei in MB",
  "ui.timezone": "Zeitzone der Anzeige", "ui.map_tile_url": "Kartenhintergrund hell", "ui.map_tile_url_dark": "Kartenhintergrund dunkel",
};

const SETTING_GROUPS = {
  gateway: ["Gateway", ""],
  decoder: ["Empfang", "Was der Stick empfängt. Eine Änderung an den mit * markierten Werten startet den Decoder neu; der Empfang setzt dabei einige Sekunden aus."],
  receiver: ["Standort", "Freiwillig. Nur für die Senderanzeige der RF-Analyse."],
  bot: ["Übergabe an den Empfänger", "Wohin die Warnungen gemeldet werden. Der Empfang läuft unabhängig davon weiter."],
  aux: ["AUX-Processor", "Kürzt Warntexte auf Funknachrichten – eine oder mehrere je Warnung. Das Original geht immer unverändert an den Empfänger; ohne den Processor fehlt nichts."],
  recording: ["Aufzeichnung", "Was zu einer Alarmmeldung zusätzlich aufgehoben wird."],
  retention: ["Aufbewahrung in Tagen", "Älteres wird einmal täglich gelöscht."],
  ui: ["Anzeige", ""],
};
const AUX_MODE_CHOICE = { disabled: "aus", enabled_shadow: "Schattenbetrieb – Ergebnis bleibt hier", enabled: "aktiv – Ergebnis wird übergeben" };

const secretState = (set) => (set ? chip("good", "gesetzt") : chip("unknown", "nicht gesetzt"));
// Values that only the configuration file can change, under the names they have in that file.
function fixedSettings(fixed, help) {
  const dl = h("dl", { class: "kv form" });
  for (const key of Object.keys(fixed)) {
    add(dl, h("dt", {}, h("code", { text: key }), help[key] ? h("div", { class: "help", text: help[key] }) : null),
      h("dd", { text: String(fixed[key]) }));
  }
  return dl;
}

async function pageSettings(view) {
  let data;
  try { data = await api("/api/ui/settings"); } catch (error) { add(view, errorNote(error)); return; }
  const inputs = {};
  const help = data.help || {}; // explanations come with the values: they belong to the configuration
  const message = h("p", { class: "note", role: "status" });
  const form = h("form", { onsubmit: save });
  const shown = (value) => (value === "" ? "leer" : typeof value === "boolean" ? (value ? "ein" : "aus") : String(value));
  for (const prefix in SETTING_GROUPS) {
    const keys = Object.keys(data.values).filter((k) => k.startsWith(prefix + "."));
    if (!keys.length) continue;
    const [title, intro] = SETTING_GROUPS[prefix];
    const card = h("div", { class: "card" }, h("h2", { text: title }), intro ? h("p", { class: "muted", text: intro }) : null);
    const grid = h("div", { class: "kv form" });
    for (const key of keys) {
      const value = data.values[key];
      let input;
      if (typeof value === "boolean") input = h("input", { type: "checkbox", checked: value, disabled: !data.editable });
      else if (key === "aux.mode") input = h("select", { disabled: !data.editable }, Object.keys(AUX_MODE_CHOICE).map((m) => h("option", { value: m, text: AUX_MODE_CHOICE[m], selected: m === value })));
      else if (key === "decoder.channel" && data.channels) {
        input = h("select", { disabled: !data.editable }, data.channels.map((c) =>
          h("option", { value: c.id, text: `${c.id} · ${fmtNumber(c.hz / 1e6, 3)} MHz`, selected: c.id === value })));
      } else input = h("input", { type: "text", value: String(value), disabled: !data.editable, spellcheck: "false", autocomplete: "off" });
      inputs[key] = { input, original: value };
      input.id = `s-${key}`;
      const preset = data.defaults ? data.defaults[key] : undefined;
      add(grid,
        h("dt", {}, h("label", { for: `s-${key}`, text: (SETTING_LABELS[key] || key) + (data.reception_affecting.includes(key) ? " *" : "") }),
          help[key] ? h("div", { class: "help", text: help[key] }) : null),
        h("dd", {}, input,
          preset !== undefined && preset !== value ? h("div", { class: "help", text: `geändert – Voreinstellung: ${shown(preset)}` }) : null));
    }
    card.appendChild(grid);
    form.appendChild(card);
  }
  // Stays in reach at the lower edge while the long form is on screen.
  add(form, h("div", { class: "savebar" },
    data.editable ? h("button", { type: "submit", class: "primary", text: "Speichern" }) : null,
    h("span", { class: "muted", text: data.editable
      ? "* Änderung startet den Decoder neu bzw. stimmt ihn um: der Empfang ist für einige Sekunden unterbrochen."
      : "Nur Administratoren können Einstellungen ändern." }),
    message));

  async function save(event) {
    event.preventDefault();
    const values = {};
    for (const key in inputs) {
      const { input, original } = inputs[key];
      let value = input.type === "checkbox" ? input.checked : input.value.trim();
      if (typeof original === "number") value = value === "" ? value : Number(value);
      if (key === "decoder.gain" && value !== "auto" && value !== "") value = Number(value);
      if (value !== original) values[key] = value;
    }
    if (!Object.keys(values).length) { message.textContent = "Keine Änderung."; return; }
    if (data.reception_affecting.some((k) => k in values) && !confirm("Diese Änderung unterbricht den Empfang kurz. Fortfahren?")) return;
    try {
      const result = await api("/api/ui/settings", { method: "PUT", body: { values } });
      message.className = "note";
      message.textContent = `Gespeichert: ${result.changed.map((k) => SETTING_LABELS[k] || k).join(", ") || "nichts geändert"}${result.reception_interrupted ? " - Empfang wird kurz unterbrochen" : ""}${result.warning ? " - " + result.warning : ""}`;
      for (const key in values) inputs[key].original = values[key];
      if ("ui.timezone" in values) state.tz = values["ui.timezone"];
    } catch (error) {
      message.className = "note bad";
      const errors = error.data && error.data.errors;
      message.textContent = errors ? Object.keys(errors).map((k) => `${SETTING_LABELS[k] || k}: ${errors[k]}`).join(" · ") : error.message;
    }
  }

  const action = h("p", { class: "note", role: "status" });
  add(view, h("h1", { text: "Einstellungen" }), form,
    h("div", { class: "card" }, h("h2", { text: "Zugangsdaten (nur Status, nie der Wert)" }), kv([
      ["Bot-Token", secretState(data.secrets.bot_token)], ["Admin-Passwort", secretState(data.secrets.admin_password)],
      ["Lese-Passwort", secretState(data.secrets.viewer_password)]]),
      h("p", { class: "muted", text: "Secrets werden als Dateien bereitgestellt (siehe Betriebshandbuch) und erscheinen weder hier noch in Logs oder Exporten." })),
    h("div", { class: "card" }, h("h2", { text: "Nur per Konfigurationsdatei" }),
      h("p", { class: "muted", text: "Diese Werte stehen in config/gateway.toml und gelten nach einem Neustart des Gateways. Sie sind hier nicht änderbar, weil ein Versehen den Empfang oder die Absicherung der Übergabe treffen würde." }),
      fixedSettings(data.fixed, data.help || {})),
    h("div", { class: "card" }, h("h2", { text: "Aktionen" }), h("div", { class: "row" },
      isAdmin() ? h("button", { type: "button", text: "Bot-Verbindung testen", onclick: async () => { try { const r = await api("/api/ui/bot/test", { method: "POST", body: {} }); action.textContent = `${r.ok ? "OK" : "Fehlgeschlagen"}: ${r.detail}`; } catch (error) { action.textContent = error.message; } } }) : null,
      isAdmin() ? h("button", { type: "button", class: "danger", text: "Decoder neu starten", onclick: async () => { if (!confirm("Der Empfang wird kurz unterbrochen. Decoder neu starten?")) return; try { const r = await api("/api/ui/decoder/restart", { method: "POST", body: {} }); action.textContent = r.detail; } catch (error) { action.textContent = error.message; } } }) : null,
      h("a", { href: "/api/ui/export/diagnostics", text: "Diagnosedateien exportieren (ZIP)" })), action));
  if (isAdmin()) {
    try {
      const audit = await api("/api/ui/audit");
      add(view, h("div", { class: "card" }, h("h2", { text: "Audit-Protokoll" }), table([
        { title: "Zeit", render: (a) => fmtTime(a.at) }, { title: "Rolle", key: "role" }, { title: "Aktion", key: "action" },
        { title: "Details", render: (a) => h("code", { text: JSON.stringify(a.detail) }) }, { title: "von", key: "remote" },
      ], audit.items)));
    } catch (error) { add(view, errorNote(error)); }
  }
}

// ---------------------------------------------------------------- routing

const routes = { dashboard: pageDashboard, rf: pageRf, alerts: pageAlerts, events: pageEvents, delivery: pageDelivery, aux: pageAux, test: pageTest, tools: pageTools, settings: pageSettings };

let lastPage = null;

function clearView() {
  for (const fn of state.cleanup.splice(0)) { try { fn(); } catch (_e) { /* ignore */ } }
  hideTooltip();
  const container = document.createElement("div");
  setChildren(root, container);
  return container;
}

function setNamespace(ns) {
  state.ns = ns;
  document.body.classList.toggle("ns-test", ns === "test");
  document.getElementById("test-banner").hidden = ns !== "test";
  for (const [id, key] of [["ns-live", "live"], ["ns-test", "test"]]) {
    const button = document.getElementById(id);
    button.classList.toggle("on", key === ns);
    button.setAttribute("aria-pressed", String(key === ns));
  }
}

async function route() {
  if (!state.session || !state.session.role) { showLogin(); return; }
  const view = clearView();
  const parts = (location.hash || "#/dashboard").slice(2).split("/");
  const name = routes[parts[0]] ? parts[0] : "dashboard";
  for (const link of document.querySelectorAll("#nav a")) {
    const on = link.getAttribute("href") === `#/${name}`;
    link.classList.toggle("on", on);
    // On a narrow screen the tabs scroll sideways: keep the current one in sight.
    if (on && link.scrollIntoView) link.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  // A new page starts at its top; a refresh of the same page keeps the position.
  const page = parts.join("/");
  if (page !== lastPage) { lastPage = page; window.scrollTo(0, 0); }
  // The data set switch only concerns stored warnings. These pages always show the live receiver.
  const liveOnly = ["dashboard", "rf", "tools", "settings"].includes(name);
  document.getElementById("test-banner").hidden = state.ns !== "test" || liveOnly;
  document.body.classList.toggle("ns-test", state.ns === "test" && !liveOnly);
  if (state.ns === "test" && liveOnly && name !== "tools") {
    add(view, h("p", { class: "note", text: "Diese Seite zeigt immer den Live-Empfänger. Der Test-Datenbestand betrifft Warnungen, Rohereignisse, Übergabe und AUX-Processor." }));
  }
  try {
    if (name === "alerts" && parts[1]) await pageAlert(view, decodeURIComponent(parts[1]));
    else await routes[name](view);
  } catch (error) { view.appendChild(errorNote(error)); }
  if (view.isConnected) root.focus({ preventScroll: true });
}

async function boot() {
  state.session = await api("/api/ui/session");
  state.tz = state.session.timezone || state.tz;
  document.getElementById("gateway-id").textContent = state.session.gateway_id;
  document.getElementById("version").textContent = ` · Version ${state.session.version}`;
  const role = document.getElementById("role");
  role.textContent = state.session.role ? (state.session.role === "admin" ? "Administrator" : "Nur lesen") : "";
  document.getElementById("logout").hidden = !state.session.logged_in;
  document.getElementById("nav").hidden = !state.session.role;
  watchHealth(!!state.session.role);
  if (state.session.role) pollHealth();
  await route();
}

document.getElementById("ns-live").addEventListener("click", () => { setNamespace("live"); route(); });
document.getElementById("ns-test").addEventListener("click", () => { setNamespace("test"); route(); });
document.getElementById("logout").addEventListener("click", async () => { await api("/api/ui/logout", { method: "POST", body: {} }); await boot(); });
window.addEventListener("hashchange", route);
boot().catch((error) => { root.appendChild(errorNote(error)); });
})();
