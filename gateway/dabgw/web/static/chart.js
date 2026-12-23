/* Small SVG charts for the diagnostic interface. No dependencies.
 *
 * Rules followed here: one y axis per chart (several measures = several charts
 * below each other), one series per chart so the title names it and no legend
 * is needed, 2px line, hairline solid grid, gaps where no value was measured
 * (never interpolated), crosshair tooltip on hover and keyboard focus, and a
 * table view next to every chart so no value is reachable by hover only.
 * All text is set with textContent - labels can contain received data.
 */
(function () {
"use strict";

// Everything lives inside this function: two classic scripts share one global scope, and
// a name declared in both (function here, const there) stops the second script entirely.
const SVG_NS = "http://www.w3.org/2000/svg";

function svgEl(name, attrs, parent) {
  const node = document.createElementNS(SVG_NS, name);
  for (const key in attrs || {}) node.setAttribute(key, attrs[key]);
  if (parent) parent.appendChild(node);
  return node;
}

function niceTicks(min, max, count, minStep) {
  if (!(max > min)) { max = min + 1; }
  const raw = (max - min) / Math.max(1, count);
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const norm = raw / mag;
  // A measure shown without decimals must not get ticks between whole numbers:
  // two of them would carry the same label.
  const step = Math.max(minStep || 0, (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10) * mag);
  const start = Math.floor(min / step) * step;
  const ticks = [];
  for (let v = start; v <= max + step * 0.5; v += step) ticks.push(Math.round(v / step) * step);
  return ticks;
}

function fmtNumber(value, digits) {
  if (value === null || value === undefined || Number.isNaN(value)) return "nicht verfügbar";
  return value.toLocaleString("de-DE", { maximumFractionDigits: digits, minimumFractionDigits: 0 });
}

const tooltipEl = () => document.getElementById("tooltip");

function showTooltip(x, y, build) {
  const tip = tooltipEl();
  tip.textContent = "";
  build(tip);
  tip.hidden = false;
  const rect = tip.getBoundingClientRect();
  let left = x + 14;
  if (left + rect.width > window.innerWidth - 8) left = x - rect.width - 14;
  let top = y + 14;
  if (top + rect.height > window.innerHeight - 8) top = y - rect.height - 14;
  tip.style.left = Math.max(4, left) + "px";
  tip.style.top = Math.max(4, top) + "px";
}

function hideTooltip() {
  tooltipEl().hidden = true;
}

/* points: [{ts, <key>: number|null, ...}], ts in unix seconds.
 * opts: {key, title, unit, digits, bandMin, bandMax, zeroBased, formatTime, reference:{value,label}, sync}
 * sync: an object {members: []} shared by charts over the same time span. The chart under
 * the pointer shows its tooltip; the others mark the same moment and write their value. */
// Charts are drawn at the pixel width of their container (never scaled), so text keeps
// the size of the surrounding interface. The caller re-renders after a resize.
function widthOf(container) {
  return Math.max(300, Math.round(container.clientWidth || 720));
}

// A gap in time or a missing value breaks the line instead of being bridged.
function segmentsOf(points, key) {
  if (!points.length) return [];
  const span = points[points.length - 1].ts - points[0].ts;
  const stepGuess = points.length > 1 ? span / (points.length - 1) : 1;
  const segments = [];
  let current = [];
  let prevTs = null;
  for (const p of points) {
    const v = p[key];
    const broken = v === null || v === undefined || (prevTs !== null && p.ts - prevTs > stepGuess * 3 + 2);
    if (broken && current.length) { segments.push(current); current = []; }
    if (v !== null && v !== undefined) { current.push(p); prevTs = p.ts; }
  }
  if (current.length) segments.push(current);
  return segments;
}

function lineChart(container, points, opts) {
  container.textContent = "";
  const values = points.map((p) => p[opts.key]).filter((v) => v !== null && v !== undefined);
  const empty = !points.length || !values.length;
  const W = widthOf(container), H = empty ? 64 : 190, M = { l: 46, r: 64, t: 10, b: 24 };
  const svg = svgEl("svg", {
    viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", tabindex: "0",
    "aria-label": `${opts.title}. Werte auch in der Tabellenansicht.`,
  }, container);
  const plotW = W - M.l - M.r, plotH = H - M.t - M.b;
  if (empty) {
    svgEl("line", { x1: M.l, x2: W - M.r, y1: H - M.b, y2: H - M.b, class: "c-axis" }, svg);
    const text = svgEl("text", { x: M.l + 8, y: M.t + plotH / 2, class: "c-nodata" }, svg);
    text.textContent = "Keine Messwerte im gewählten Zeitraum (nicht verfügbar)";
    return;
  }
  let lo = Math.min(...values), hi = Math.max(...values);
  for (const p of points) {
    if (opts.bandMin && p[opts.bandMin] != null) lo = Math.min(lo, p[opts.bandMin]);
    if (opts.bandMax && p[opts.bandMax] != null) hi = Math.max(hi, p[opts.bandMax]);
  }
  if (opts.reference) { lo = Math.min(lo, opts.reference.value); hi = Math.max(hi, opts.reference.value); }
  if (opts.zeroBased) lo = Math.min(0, lo);
  if (hi === lo) { hi += 1; lo -= opts.zeroBased ? 0 : 1; }
  const ticks = niceTicks(lo, hi, 4, Math.pow(10, -(opts.digits || 0)));
  lo = ticks[0]; hi = ticks[ticks.length - 1];
  const t0 = points[0].ts, t1 = Math.max(points[points.length - 1].ts, t0 + 1);
  const xOf = (ts) => M.l + ((ts - t0) / (t1 - t0)) * plotW;
  const yOf = (v) => M.t + (1 - (v - lo) / (hi - lo)) * plotH;

  for (const tick of ticks) {
    const y = yOf(tick);
    svgEl("line", { x1: M.l, x2: W - M.r, y1: y, y2: y, class: tick === lo ? "c-axis" : "c-grid" }, svg);
    const label = svgEl("text", { x: M.l - 6, y: y + 4, "text-anchor": "end", class: "c-tick" }, svg);
    label.textContent = fmtNumber(tick, opts.digits);
  }
  const span = t1 - t0;
  const xTicks = W < 520 ? 2 : W < 900 ? 4 : 6;
  for (let i = 0; i <= xTicks; i++) {
    const ts = t0 + (span * i) / xTicks;
    const label = svgEl("text", {
      x: xOf(ts), y: H - 6, class: "c-tick", "text-anchor": i === 0 ? "start" : i === xTicks ? "end" : "middle",
    }, svg);
    label.textContent = opts.formatTime(ts, span);
  }

  const segments = segmentsOf(points, opts.key);

  if (opts.bandMin && opts.bandMax) {
    for (const seg of segments) {
      const usable = seg.filter((p) => p[opts.bandMin] != null && p[opts.bandMax] != null);
      if (usable.length < 2) continue;
      const upper = usable.map((p) => `${xOf(p.ts).toFixed(1)},${yOf(p[opts.bandMax]).toFixed(1)}`);
      const lower = usable.slice().reverse().map((p) => `${xOf(p.ts).toFixed(1)},${yOf(p[opts.bandMin]).toFixed(1)}`);
      svgEl("polygon", { points: upper.concat(lower).join(" "), class: "c-band" }, svg);
    }
  }
  // Named at the left inside the plot: the right margin belongs to the label of the last
  // value, and a measure that sits on its reference would print both on top of each other.
  let refLabel = null;
  if (opts.reference) {
    const y = yOf(opts.reference.value);
    svgEl("line", { x1: M.l, x2: W - M.r, y1: y, y2: y, class: "c-ref" }, svg);
    refLabel = svgEl("text", { x: M.l + 6, y: y - 5, class: "c-reflabel" });
    refLabel.textContent = `${opts.reference.label} ${fmtNumber(opts.reference.value, opts.digits)}`;
  }
  for (const seg of segments) {
    if (seg.length === 1) {
      svgEl("circle", { cx: xOf(seg[0].ts), cy: yOf(seg[0][opts.key]), r: 4, class: "c-dot" }, svg);
      continue;
    }
    const d = seg.map((p, i) => `${i ? "L" : "M"}${xOf(p.ts).toFixed(1)},${yOf(p[opts.key]).toFixed(1)}`).join(" ");
    svgEl("path", { d, class: "c-line" }, svg);
  }
  if (refLabel) svg.appendChild(refLabel); // above the line of the series
  // Direct label: only the last value.
  const lastSeg = segments[segments.length - 1];
  const last = lastSeg[lastSeg.length - 1];
  svgEl("circle", { cx: xOf(last.ts), cy: yOf(last[opts.key]), r: 4, class: "c-dot" }, svg);
  const endLabel = svgEl("text", { x: xOf(last.ts) + 8, y: yOf(last[opts.key]) + 4, class: "c-endlabel" }, svg);
  endLabel.textContent = `${fmtNumber(last[opts.key], opts.digits)}${opts.unit ? " " + opts.unit : ""}`;

  const cross = svgEl("line", { y1: M.t, y2: H - M.b, class: "c-cross", visibility: "hidden" }, svg);
  const dot = svgEl("circle", { r: 4, class: "c-dot", visibility: "hidden" }, svg);
  const hit = svgEl("rect", { x: M.l, y: M.t, width: plotW, height: plotH, fill: "transparent" }, svg);
  const measured = points.filter((p) => p[opts.key] !== null && p[opts.key] !== undefined);
  let focusIndex = measured.length - 1;

  function nearest(ts) {
    let best = 0, bestDistance = Infinity;
    for (let i = 0; i < measured.length; i++) {
      const distance = Math.abs(measured[i].ts - ts);
      if (distance < bestDistance) { best = i; bestDistance = distance; }
    }
    return best;
  }
  const valueText = (p) => `${fmtNumber(p[opts.key], opts.digits)}${opts.unit ? " " + opts.unit : ""}`;
  const syncLabel = svgEl("text", { class: "c-endlabel c-sync", visibility: "hidden" }, svg);
  function place(index) {
    const p = measured[index];
    const x = xOf(p.ts), y = yOf(p[opts.key]);
    cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("visibility", "visible");
    dot.setAttribute("cx", x); dot.setAttribute("cy", y); dot.setAttribute("visibility", "visible");
    return { p, x, y };
  }
  const self = {
    // Another chart of the group is under the pointer: mark the same moment here.
    follow(ts) {
      const { p, x, y } = place(nearest(ts));
      const left = x > W - M.r - 80;
      syncLabel.setAttribute("x", left ? x - 8 : x + 8);
      syncLabel.setAttribute("y", Math.max(M.t + 10, y - 8));
      syncLabel.setAttribute("text-anchor", left ? "end" : "start");
      syncLabel.textContent = valueText(p);
      syncLabel.setAttribute("visibility", "visible");
    },
    hide() {
      cross.setAttribute("visibility", "hidden");
      dot.setAttribute("visibility", "hidden");
      syncLabel.setAttribute("visibility", "hidden");
    },
  };
  const others = () => (opts.sync ? opts.sync.members.filter((m) => m !== self) : []);
  if (opts.sync) opts.sync.members.push(self);
  function reveal(index, clientX, clientY) {
    focusIndex = index;
    const { p } = place(index);
    syncLabel.setAttribute("visibility", "hidden");
    for (const member of others()) member.follow(p.ts);
    showTooltip(clientX, clientY, (tip) => {
      const value = document.createElement("b");
      value.textContent = valueText(p);
      tip.appendChild(value);
      const name = document.createElement("div");
      name.textContent = opts.title;
      tip.appendChild(name);
      if (opts.bandMin && p[opts.bandMin] != null && p[opts.bandMax] != null) {
        const range = document.createElement("div");
        range.textContent = `min ${fmtNumber(p[opts.bandMin], opts.digits)} / max ${fmtNumber(p[opts.bandMax], opts.digits)}`;
        tip.appendChild(range);
      }
      const when = document.createElement("div");
      when.className = "t-time";
      when.textContent = opts.formatTime(p.ts, 0);
      tip.appendChild(when);
    });
  }
  function clear() {
    self.hide();
    for (const member of others()) member.hide();
    hideTooltip();
  }
  hit.addEventListener("pointermove", (event) => {
    const box = svg.getBoundingClientRect();
    const ts = t0 + (((event.clientX - box.left) / box.width) * W - M.l) / plotW * (t1 - t0);
    reveal(nearest(ts), event.clientX, event.clientY);
  });
  hit.addEventListener("pointerleave", clear);
  svg.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const next = Math.max(0, Math.min(measured.length - 1, focusIndex + (event.key === "ArrowLeft" ? -1 : 1)));
    const box = svg.getBoundingClientRect();
    const p = measured[next];
    reveal(next, box.left + (xOf(p.ts) / W) * box.width, box.top + (yOf(p[opts.key]) / H) * box.height);
  });
  svg.addEventListener("blur", clear);
}

/* Trend inside a figure tile: the course of the last minutes without axes. The tile states
 * the current value in text; the line is quiet, only the last value carries the accent.
 * Hovering gives value and time. opts: {key, title, unit, digits, zeroBased, formatTime} */
function sparkline(container, raw, opts) {
  container.textContent = "";
  const W = Math.max(80, Math.round(container.clientWidth || 180)), H = 34, P = 4;
  // One value every few pixels: second-by-second noise would only blacken the tile.
  // Each drawn value is the mean of its stretch of time; a stretch without a value stays a gap.
  const points = [];
  if (raw.length) {
    const count = Math.max(1, Math.floor(W / 4));
    const start = raw[0].ts, width = Math.max(1, (raw[raw.length - 1].ts - start) / count);
    let bucket = null;
    for (const p of raw) {
      const index = Math.min(count - 1, Math.floor((p.ts - start) / width)); // the last value joins the last stretch
      if (!bucket || bucket.index !== index) { bucket = { index, ts: start + (index + 0.5) * width, sum: 0, n: 0 }; points.push(bucket); }
      if (p[opts.key] !== null && p[opts.key] !== undefined) { bucket.sum += p[opts.key]; bucket.n += 1; }
    }
    for (const b of points) b[opts.key] = b.n ? b.sum / b.n : null;
  }
  const measured = points.filter((p) => p[opts.key] !== null);
  if (measured.length < 2) return;
  const values = measured.map((p) => p[opts.key]);
  let lo = Math.min(...values), hi = Math.max(...values);
  if (opts.zeroBased) lo = Math.min(0, lo);
  if (hi === lo) { hi += 1; lo -= opts.zeroBased ? 0 : 1; }
  const t0 = points[0].ts, t1 = Math.max(points[points.length - 1].ts, t0 + 1);
  const xOf = (ts) => P + ((ts - t0) / (t1 - t0)) * (W - 2 * P);
  const yOf = (v) => P + (1 - (v - lo) / (hi - lo)) * (H - 2 * P);
  const svg = svgEl("svg", {
    viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img",
    "aria-label": `${opts.title}: Verlauf der letzten Minuten, zwischen ${fmtNumber(Math.min(...values), opts.digits)} und ${fmtNumber(Math.max(...values), opts.digits)}${opts.unit ? " " + opts.unit : ""}. Werte unter RF-Analyse.`,
  }, container);
  for (const seg of segmentsOf(points, opts.key)) {
    if (seg.length < 2) continue;
    const d = seg.map((p, i) => `${i ? "L" : "M"}${xOf(p.ts).toFixed(1)},${yOf(p[opts.key]).toFixed(1)}`).join(" ");
    svgEl("path", { d, class: "s-line" }, svg);
  }
  const last = measured[measured.length - 1];
  const dot = svgEl("circle", { cx: xOf(last.ts), cy: yOf(last[opts.key]), r: 3.5, class: "s-dot" }, svg);
  const hit = svgEl("rect", { x: 0, y: 0, width: W, height: H, fill: "transparent" }, svg);
  hit.addEventListener("pointermove", (event) => {
    const box = svg.getBoundingClientRect();
    const ts = t0 + (((event.clientX - box.left) / box.width) * W - P) / (W - 2 * P) * (t1 - t0);
    let p = measured[0];
    for (const candidate of measured) if (Math.abs(candidate.ts - ts) < Math.abs(p.ts - ts)) p = candidate;
    dot.setAttribute("cx", xOf(p.ts)); dot.setAttribute("cy", yOf(p[opts.key]));
    showTooltip(event.clientX, event.clientY, (tip) => {
      const value = document.createElement("b");
      value.textContent = `${fmtNumber(p[opts.key], opts.digits)}${opts.unit ? " " + opts.unit : ""}`;
      tip.appendChild(value);
      const name = document.createElement("div");
      name.textContent = opts.title;
      tip.appendChild(name);
      const when = document.createElement("div");
      when.className = "t-time";
      when.textContent = opts.formatTime(p.ts, 0);
      tip.appendChild(when);
    });
  });
  hit.addEventListener("pointerleave", () => {
    dot.setAttribute("cx", xOf(last.ts)); dot.setAttribute("cy", yOf(last[opts.key]));
    hideTooltip();
  });
}

/* Lock state over time: a thin segmented strip. State is given by position and
 * by the legend text, colour is the additional cue. */
function lockStrip(container, points, formatTime) {
  container.textContent = "";
  const W = widthOf(container), H = 34, M = { l: 46, r: 64 };
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", "aria-label": "Empfangszustand über die Zeit" }, container);
  if (!points.length) return;
  const t0 = points[0].ts, t1 = Math.max(points[points.length - 1].ts, t0 + 1);
  const plotW = W - M.l - M.r;
  const xOf = (ts) => M.l + ((ts - t0) / (t1 - t0)) * plotW;
  const step = points.length > 1 ? (t1 - t0) / (points.length - 1) : 1;
  let run = null;
  const runs = [];
  for (const p of points) {
    const state = p.rf_locked === null || p.rf_locked === undefined ? "none" : p.rf_locked >= 0.5 ? "ok" : "bad";
    if (run && run.state === state && p.ts - run.end <= step * 3 + 2) { run.end = p.ts; continue; }
    run = { state, start: p.ts, end: p.ts };
    runs.push(run);
  }
  for (const r of runs) {
    const x = xOf(r.start), w = Math.max(2, xOf(r.end + step) - x - 1);
    const rect = svgEl("rect", { x, y: 6, width: Math.min(w, W - M.r - x), height: 8, rx: 2, class: `strip-${r.state}` }, svg);
    rect.addEventListener("pointermove", (event) => showTooltip(event.clientX, event.clientY, (tip) => {
      const b = document.createElement("b");
      b.textContent = r.state === "ok" ? "FIC gültig" : r.state === "bad" ? "kein gültiger FIC" : "keine Messung";
      tip.appendChild(b);
      const when = document.createElement("div");
      when.className = "t-time";
      when.textContent = `${formatTime(r.start, 0)} bis ${formatTime(r.end, 0)}`;
      tip.appendChild(when);
    }));
    rect.addEventListener("pointerleave", hideTooltip);
  }
  const xTicks = W < 520 ? 2 : W < 900 ? 4 : 6;
  for (let i = 0; i <= xTicks; i++) {
    const ts = t0 + ((t1 - t0) * i) / xTicks;
    const label = svgEl("text", { x: xOf(ts), y: H - 4, class: "c-tick", "text-anchor": i === 0 ? "start" : i === xTicks ? "end" : "middle" }, svg);
    label.textContent = formatTime(ts, t1 - t0);
  }
}

window.DabCharts = { lineChart, lockStrip, fmtNumber, hideTooltip, sparkline, showTooltip };
})();
