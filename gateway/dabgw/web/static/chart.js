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

function niceTicks(min, max, count) {
  if (!(max > min)) { max = min + 1; }
  const raw = (max - min) / Math.max(1, count);
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const norm = raw / mag;
  const step = (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10) * mag;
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
 * opts: {key, title, unit, digits, bandMin, bandMax, zeroBased, formatTime, reference:{value,label}} */
// Charts are drawn at the pixel width of their container (never scaled), so text keeps
// the size of the surrounding interface. The caller re-renders after a resize.
function widthOf(container) {
  return Math.max(300, Math.round(container.clientWidth || 720));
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
  const ticks = niceTicks(lo, hi, 4);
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

  // A gap in time or a missing value breaks the line instead of being bridged.
  const stepGuess = points.length > 1 ? (t1 - t0) / (points.length - 1) : 1;
  const segments = [];
  let current = [];
  let prevTs = null;
  for (const p of points) {
    const v = p[opts.key];
    const broken = v === null || v === undefined || (prevTs !== null && p.ts - prevTs > stepGuess * 3 + 2);
    if (broken && current.length) { segments.push(current); current = []; }
    if (v !== null && v !== undefined) { current.push(p); prevTs = p.ts; }
  }
  if (current.length) segments.push(current);

  if (opts.bandMin && opts.bandMax) {
    for (const seg of segments) {
      const usable = seg.filter((p) => p[opts.bandMin] != null && p[opts.bandMax] != null);
      if (usable.length < 2) continue;
      const upper = usable.map((p) => `${xOf(p.ts).toFixed(1)},${yOf(p[opts.bandMax]).toFixed(1)}`);
      const lower = usable.slice().reverse().map((p) => `${xOf(p.ts).toFixed(1)},${yOf(p[opts.bandMin]).toFixed(1)}`);
      svgEl("polygon", { points: upper.concat(lower).join(" "), class: "c-band" }, svg);
    }
  }
  if (opts.reference) {
    const y = yOf(opts.reference.value);
    svgEl("line", { x1: M.l, x2: W - M.r, y1: y, y2: y, class: "c-ref" }, svg);
    const label = svgEl("text", { x: W - M.r + 4, y: y - 4, class: "c-reflabel" }, svg);
    label.textContent = `${opts.reference.label} ${fmtNumber(opts.reference.value, opts.digits)}`;
  }
  for (const seg of segments) {
    if (seg.length === 1) {
      svgEl("circle", { cx: xOf(seg[0].ts), cy: yOf(seg[0][opts.key]), r: 4, class: "c-dot" }, svg);
      continue;
    }
    const d = seg.map((p, i) => `${i ? "L" : "M"}${xOf(p.ts).toFixed(1)},${yOf(p[opts.key]).toFixed(1)}`).join(" ");
    svgEl("path", { d, class: "c-line" }, svg);
  }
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
  function reveal(index, clientX, clientY) {
    focusIndex = index;
    const p = measured[index];
    const x = xOf(p.ts), y = yOf(p[opts.key]);
    cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("visibility", "visible");
    dot.setAttribute("cx", x); dot.setAttribute("cy", y); dot.setAttribute("visibility", "visible");
    showTooltip(clientX, clientY, (tip) => {
      const value = document.createElement("b");
      value.textContent = `${fmtNumber(p[opts.key], opts.digits)}${opts.unit ? " " + opts.unit : ""}`;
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
    cross.setAttribute("visibility", "hidden");
    dot.setAttribute("visibility", "hidden");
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

/* Offline map: alert cells and the outline of the region of interest in a plain
 * equirectangular projection. There is no background map and no area is drawn
 * that was not signalled. */
function areaMap(container, geometry, region) {
  container.textContent = "";
  const polygons = [];
  if (geometry && geometry.type === "MultiPolygon") for (const poly of geometry.coordinates) polygons.push(poly[0]);
  if (geometry && geometry.type === "Polygon") polygons.push(geometry.coordinates[0]);
  const regionRings = [];
  const collect = (g) => {
    if (!g) return;
    if (g.type === "FeatureCollection") g.features.forEach(collect);
    else if (g.type === "Feature") collect(g.geometry);
    else if (g.type === "Polygon") regionRings.push(g.coordinates[0]);
    else if (g.type === "MultiPolygon") g.coordinates.forEach((p) => regionRings.push(p[0]));
  };
  collect(region && region.geojson);
  if (!polygons.length) {
    const note = document.createElement("p");
    note.className = "note";
    note.textContent = "Keine Gebietsgeometrie vorhanden - es wird keine Fläche dargestellt.";
    container.appendChild(note);
    return;
  }
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  for (const ring of polygons.concat(regionRings)) for (const [x, y] of ring) {
    minX = Math.min(minX, x); maxX = Math.max(maxX, x); minY = Math.min(minY, y); maxY = Math.max(maxY, y);
  }
  const padX = (maxX - minX) * 0.06 + 0.02, padY = (maxY - minY) * 0.06 + 0.02;
  minX -= padX; maxX += padX; minY -= padY; maxY += padY;
  const k = Math.cos(((minY + maxY) / 2) * Math.PI / 180);
  const W = widthOf(container), H = Math.round(Math.max(160, Math.min(520, (W * (maxY - minY)) / ((maxX - minX) * k))));
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", "aria-label": "Signalisiertes Warngebiet" }, container);
  const px = (x) => ((x - minX) / (maxX - minX)) * W;
  const py = (y) => (1 - (y - minY) / (maxY - minY)) * H;
  svgEl("rect", { x: 0, y: 0, width: W, height: H, class: "map-frame" }, svg);
  for (const ring of polygons) {
    const pointsAttr = ring.map(([x, y]) => `${px(x).toFixed(1)},${py(y).toFixed(1)}`).join(" ");
    const cell = svgEl("polygon", { points: pointsAttr, class: "map-cell" }, svg);
    const lons = ring.map((c) => c[0]), lats = ring.map((c) => c[1]);
    cell.addEventListener("pointermove", (event) => showTooltip(event.clientX, event.clientY, (tip) => {
      const b = document.createElement("b");
      b.textContent = "Signalisierte Zelle";
      tip.appendChild(b);
      const span = document.createElement("div");
      span.textContent = `${Math.min(...lats).toFixed(4)}° bis ${Math.max(...lats).toFixed(4)}° N, ` +
        `${Math.min(...lons).toFixed(4)}° bis ${Math.max(...lons).toFixed(4)}° O`;
      tip.appendChild(span);
    }));
    cell.addEventListener("pointerleave", hideTooltip);
  }
  for (const ring of regionRings) {
    svgEl("polygon", { points: ring.map(([x, y]) => `${px(x).toFixed(1)},${py(y).toFixed(1)}`).join(" "), class: "c-ref" }, svg);
  }
  for (const [x, y, anchor, text] of [
    [4, H - 6, "start", `${minY.toFixed(2)}° N, ${minX.toFixed(2)}° O`],
    [W - 4, 14, "end", `${maxY.toFixed(2)}° N, ${maxX.toFixed(2)}° O`],
  ]) {
    const label = svgEl("text", { x, y, "text-anchor": anchor, class: "c-tick" }, svg);
    label.textContent = text;
  }
}

window.DabCharts = { lineChart, lockStrip, areaMap, fmtNumber, hideTooltip };
})();
