/* Live picture of the received signal, drawn on canvas: spectrum with waterfall, impulse
 * response, phase dial. No dependencies.
 *
 * These are instrument displays that change every second, not statistics: the picture is
 * the point. What can be said in numbers (noise distance, paths with distance and level,
 * phase scatter) is written next to each display by the caller, and the same snapshot can
 * be downloaded as JSON, so nothing is reachable by hovering only.
 * Levels are relative (0 dB = level inside the DAB block, or the strongest path); the
 * receiver is not calibrated. One hue throughout; the waterfall uses its light-to-dark ramp.
 * Colours come from the style sheet (light and dark), read again on every draw.
 */
(function () {
"use strict";

const { fmtNumber, showTooltip, hideTooltip } = window.DabCharts;

function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
function theme() {
  return {
    surface: css("--surface"), text: css("--text"), text2: css("--text-2"), grid: css("--grid"),
    axis: css("--axis"), series: css("--series-1"), wash: css("--wash"),
    heat: [0, 1, 2, 3, 4, 5].map((i) => css(`--heat-${i}`)),
  };
}

// The canvas has the pixel size of its box times the pixel ratio of the screen, so lines
// and text stay sharp; everything below is drawn in CSS pixels.
// keep: draw again at the size the canvas already has (the pointer moved, nothing else did).
function fit(canvas, height, keep) {
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  let width = Math.max(220, Math.round(canvas.parentNode.clientWidth || 600));
  if (keep && canvas.style.width) width = parseFloat(canvas.style.width);
  const w = Math.round(width * dpr), hgt = Math.round(height * dpr);
  if (canvas.width !== w || canvas.height !== hgt) {
    canvas.width = w; canvas.height = hgt;
    canvas.style.width = width + "px"; canvas.style.height = height + "px";
  }
  canvas.hidden = false;
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.font = "11px system-ui, -apple-system, 'Segoe UI', sans-serif";
  ctx.lineJoin = "round";
  return { ctx, width };
}

function makeCanvas(container, label) {
  const canvas = document.createElement("canvas");
  canvas.className = "scope";
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", label);
  canvas.hidden = true; // an undrawn canvas is an empty box of 150 pixels: shown with its first picture
  container.appendChild(canvas);
  return canvas;
}

function hairline(ctx, x1, y1, x2, y2, colour, dash) {
  ctx.save();
  ctx.strokeStyle = colour; ctx.lineWidth = 1; ctx.setLineDash(dash || []);
  ctx.beginPath(); ctx.moveTo(Math.round(x1) + 0.5, Math.round(y1) + 0.5); ctx.lineTo(Math.round(x2) + 0.5, Math.round(y2) + 0.5); ctx.stroke();
  ctx.restore();
}

function text(ctx, value, x, y, colour, align, weight) {
  ctx.save();
  if (weight) ctx.font = `${weight} 11px system-ui, -apple-system, 'Segoe UI', sans-serif`;
  ctx.fillStyle = colour; ctx.textAlign = align || "left"; ctx.textBaseline = "middle";
  ctx.fillText(value, x, y);
  ctx.restore();
}

function hexToRgb(hex) {
  const m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex) || [0, "80", "80", "80"];
  return [parseInt(m[1], 16), parseInt(m[2], 16), parseInt(m[3], 16)];
}
// 256 steps along the ramp: step 0 is the surface (nothing there), the last the strongest.
function heatTable(stops) {
  const rgb = stops.map(hexToRgb), table = new Uint8ClampedArray(256 * 3);
  for (let i = 0; i < 256; i++) {
    const at = (i / 255) * (rgb.length - 1), lo = Math.min(rgb.length - 2, Math.floor(at)), part = at - lo;
    for (let c = 0; c < 3; c++) table[i * 3 + c] = rgb[lo][c] + (rgb[lo + 1][c] - rgb[lo][c]) * part;
  }
  return table;
}

const signed = (value, digits) => (value > 0 ? "+" : value < 0 ? "−" : "") + fmtNumber(Math.abs(value), digits);

/* Spectrum of the 2.048 MHz the receiver sees, and below it the same over time.
 * update(spectrum, info): spectrum as sent by /api/ui/rf/signal, info = {frequency_hz, channel}.
 * setHistory(rows, stepSeconds): the past kept by the gateway, oldest first, rows = [{at, db}].
 * setSpan(minutes): how much time the waterfall shows. */
function spectrumScope(container) {
  const canvas = makeCanvas(container, "Spektrum des empfangenen Kanals und Wasserfall über die Zeit. Kennwerte stehen darunter.");
  const PLOT_H = 170, ROWS = 120, GAP = 12, M = { l: 44, r: 12, t: 22, b: 22 };
  const DB_MIN = -40, DB_MAX = 10, KEPT = 720;
  // The waterfall spends its shades on what matters: from well below the noise next to a
  // good block up to the strongest carriers.
  const FALL_MIN = -30, FALL_MAX = 8;
  const fall = document.createElement("canvas");
  const history = []; // newest first: {db, at, n}; one entry per step
  let stepMs = 1000, spanMs = 120 * 1000, fallStale = true;
  let smooth = null, from = null, shown = null, peak = null, spec = null, info = {}, hover = null;
  let animation = 0, started = 0;
  const calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function geometry(width) {
    const x0 = M.l, x1 = width - M.r, half = spec.span_hz / 2000;
    return {
      x0, x1, y0: M.t, y1: M.t + PLOT_H, f0: M.t + PLOT_H + GAP, f1: M.t + PLOT_H + GAP + ROWS, half,
      xOf: (khz) => x0 + ((khz + half) / (2 * half)) * (x1 - x0),
      yOf: (db) => M.t + ((DB_MAX - Math.max(DB_MIN, Math.min(DB_MAX, db))) / (DB_MAX - DB_MIN)) * PLOT_H,
    };
  }
  // Which entries of the history one pixel row stands for, and what it shows of them.
  const perRow = () => Math.max(1, Math.round(spanMs / ROWS / stepMs));
  function rowValues(row, bins) {
    const group = perRow(), first = row * group;
    if (!history[first]) return null;
    if (group === 1) return history[first].db;
    const out = new Float32Array(bins);
    let n = 0;
    for (let i = first; i < first + group && history[i]; i++, n++) for (let b = 0; b < bins; b++) out[b] += history[i].db[b];
    for (let b = 0; b < bins; b++) out[b] /= n;
    return out;
  }

  function paintFall(t, bins) {
    if (fall.width !== bins || fall.height !== ROWS) { fall.width = bins; fall.height = ROWS; }
    const fctx = fall.getContext("2d"), image = fctx.createImageData(bins, ROWS), table = heatTable(t.heat);
    for (let row = 0; row < ROWS; row++) {
      const values = rowValues(row, bins);
      for (let i = 0; i < bins; i++) {
        const level = values ? Math.round(255 * Math.max(0, Math.min(1, (values[i] - FALL_MIN) / (FALL_MAX - FALL_MIN)))) : 0;
        const o = (row * bins + i) * 4;
        image.data[o] = table[level * 3]; image.data[o + 1] = table[level * 3 + 1]; image.data[o + 2] = table[level * 3 + 2]; image.data[o + 3] = 255;
      }
    }
    fctx.putImageData(image, 0, 0);
    fall.dataset.heat = t.heat.join();
    fallStale = false;
  }

  function draw(keep) {
    if (!spec) return;
    const { ctx, width } = fit(canvas, M.t + PLOT_H + GAP + ROWS + M.b, keep === true);
    const t = theme(), g = geometry(width), bins = spec.db.length, block = spec.block_hz / 2000;
    const line = shown || smooth;

    // The block itself as a quiet band behind the curve.
    ctx.fillStyle = t.wash;
    ctx.fillRect(g.xOf(-block), g.y0, g.xOf(block) - g.xOf(-block), PLOT_H);
    for (let db = DB_MIN; db <= DB_MAX; db += 10) {
      hairline(ctx, g.x0, g.yOf(db), g.x1, g.yOf(db), db === DB_MIN ? t.axis : t.grid);
      text(ctx, signed(db, 0), g.x0 - 6, g.yOf(db), t.text2, "right");
    }
    text(ctx, "dB", g.x0 - 6, g.y0 - 12, t.text2, "right");
    if (spec.floor_db > DB_MIN) {
      hairline(ctx, g.x0, g.yOf(spec.floor_db), g.x1, g.yOf(spec.floor_db), t.text2, [6, 4]);
      text(ctx, "Rauschen neben dem Block", g.xOf(-block) + 8, g.yOf(spec.floor_db) - 8, t.text2);
    }

    const xAt = (i) => g.x0 + ((i + 0.5) / bins) * (g.x1 - g.x0);
    const trace = (values) => {
      ctx.beginPath();
      for (let i = 0; i < bins; i++) { if (i) ctx.lineTo(xAt(i), g.yOf(values[i])); else ctx.moveTo(xAt(i), g.yOf(values[i])); }
    };
    // Under the curve a wash that fades towards the bottom: the eye finds the shape faster.
    const [r, gr, b] = hexToRgb(t.series), shade = ctx.createLinearGradient(0, g.y0, 0, g.y1);
    shade.addColorStop(0, `rgba(${r},${gr},${b},0.30)`);
    shade.addColorStop(1, `rgba(${r},${gr},${b},0.02)`);
    trace(line); ctx.lineTo(xAt(bins - 1), g.y1); ctx.lineTo(xAt(0), g.y1); ctx.closePath();
    ctx.fillStyle = shade; ctx.fill();
    ctx.strokeStyle = t.series;
    ctx.globalAlpha = 0.45; ctx.lineWidth = 1; ctx.setLineDash([2, 3]); trace(peak); ctx.stroke(); ctx.setLineDash([]); // highest of the last minute
    ctx.globalAlpha = 0.28; trace(spec.db); ctx.stroke();                                                               // this very moment
    ctx.globalAlpha = 1; ctx.lineWidth = 2; trace(line); ctx.stroke();                                                  // running mean

    // Waterfall: one row per stretch of time, newest on top.
    if (fallStale || fall.dataset.heat !== t.heat.join()) paintFall(t, bins);
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(fall, g.x0, g.f0, g.x1 - g.x0, ROWS);
    ctx.strokeStyle = t.grid; ctx.lineWidth = 1; ctx.strokeRect(g.x0 + 0.5, g.f0 + 0.5, g.x1 - g.x0 - 1, ROWS - 1);
    text(ctx, "jetzt", g.x0 - 6, g.f0 + 6, t.text2, "right");
    const minutes = spanMs / 60000;
    text(ctx, `−${fmtNumber(minutes / 2, 0)} min`, g.x0 - 6, g.f0 + ROWS / 2, t.text2, "right");
    text(ctx, `−${fmtNumber(minutes, 0)} min`, g.x0 - 6, g.f1 - 6, t.text2, "right");

    // One frequency axis for both: the edges of what is received, the edges of the block, the centre.
    const centre = info.frequency_hz ? `${fmtNumber(info.frequency_hz / 1e6, 3)} MHz${info.channel ? " (" + info.channel + ")" : ""}` : "Mitte";
    const narrow = g.x1 - g.x0 < 460;
    const ticks = [[-g.half, narrow ? "" : `${signed(-g.half, 0)} kHz`, "left"], [-block, signed(-block, 0), "center"], [0, centre, "center"], [block, signed(block, 0), "center"], [g.half, narrow ? "" : `${signed(g.half, 0)} kHz`, "right"]];
    for (const [khz, label, align] of ticks) {
      hairline(ctx, g.xOf(khz), g.f1, g.xOf(khz), g.f1 + 4, t.axis);
      text(ctx, label, g.xOf(khz), g.f1 + 13, t.text2, align);
    }

    if (hover) {
      hairline(ctx, hover.x, g.y0, hover.x, g.f1, t.text2);
      if (hover.row === null) {
        ctx.fillStyle = t.series; ctx.strokeStyle = t.surface; ctx.lineWidth = 2;
        ctx.beginPath(); ctx.arc(hover.x, g.yOf(line[hover.bin]), 4, 0, 2 * Math.PI); ctx.fill(); ctx.stroke();
      } else {
        hairline(ctx, g.x0, g.f0 + hover.row, g.x1, g.f0 + hover.row, t.text2);
      }
    }
  }

  // The curve glides from one picture to the next instead of jumping.
  function animate(now) {
    const part = Math.min(1, (now - started) / 450);
    shown = smooth.map((v, i) => from[i] + (v - from[i]) * part);
    draw(true);
    animation = part < 1 && canvas.isConnected ? requestAnimationFrame(animate) : 0;
  }

  canvas.addEventListener("pointermove", (event) => {
    if (!spec) return;
    const box = canvas.getBoundingClientRect(), g = geometry(box.width);
    const x = Math.max(g.x0, Math.min(g.x1 - 1, event.clientX - box.left)), y = event.clientY - box.top;
    const bins = spec.db.length, bin = Math.max(0, Math.min(bins - 1, Math.floor(((x - g.x0) / (g.x1 - g.x0)) * bins)));
    const khz = ((bin + 0.5) / bins - 0.5) * 2 * g.half;
    const over = y >= g.f0 && y < g.f1 ? Math.floor(y - g.f0) : null;
    const values = over === null ? null : rowValues(over, bins);
    const row = values ? over : null;
    hover = { x, bin, row };
    draw(true);
    showTooltip(event.clientX, event.clientY, (tip) => {
      const value = document.createElement("b");
      value.textContent = `${signed(row === null ? smooth[bin] : values[bin], 1)} dB`;
      tip.appendChild(value);
      const where = document.createElement("div");
      where.textContent = `${signed(Math.round(khz), 0)} kHz${info.frequency_hz ? " · " + fmtNumber((info.frequency_hz + khz * 1000) / 1e6, 3) + " MHz" : ""}`;
      tip.appendChild(where);
      const what = document.createElement("div");
      what.className = "t-time";
      const ago = row === null ? 0 : Math.round((Date.now() - history[row * perRow()].at) / 1000);
      what.textContent = row === null ? "gleitendes Mittel, 0 dB = Pegel im Block" : ago < 90 ? `vor ${ago} s` : `vor ${fmtNumber(ago / 60, 0)} min`;
      tip.appendChild(what);
    });
  });
  canvas.addEventListener("pointerleave", () => { hover = null; hideTooltip(); draw(true); });

  return {
    update(spectrum, about) {
      spec = spectrum; info = about || {};
      const same = smooth && smooth.length === spectrum.db.length;
      from = same ? (shown || smooth) : spectrum.db.slice();
      smooth = same ? smooth.map((v, i) => v + 0.3 * (spectrum.db[i] - v)) : spectrum.db.slice();
      // Highest level of about the last minute: it sinks slowly unless something renews it.
      peak = same && peak ? peak.map((v, i) => Math.max(v - 0.25, smooth[i])) : smooth.slice();
      const now = Date.now(), top = history[0];
      if (top && now - top.at < stepMs * 0.9) {
        // Still the same stretch of time: its row becomes the mean of what was seen in it.
        top.n += 1;
        top.db = top.db.map((v, i) => v + (spectrum.db[i] - v) / top.n);
      } else {
        history.unshift({ db: Array.from(spectrum.db), at: now, n: 1 });
        if (history.length > KEPT) history.length = KEPT;
      }
      fallStale = true;
      if (calm || !same || document.hidden) { shown = null; draw(); return; }
      draw(); // takes the size of its box; the frames in between keep it
      started = performance.now();
      if (!animation) animation = requestAnimationFrame(animate);
    },
    // rows: [{at (ms), db}] oldest first. Live rows that are already there stay on top.
    setHistory(rows, stepSeconds) {
      if (stepSeconds > 0) stepMs = stepSeconds * 1000;
      const oldest = history.length ? history[history.length - 1].at : Infinity;
      for (let i = rows.length - 1; i >= 0; i--) if (rows[i].at < oldest - stepMs / 2) history.push({ db: rows[i].db, at: rows[i].at, n: 1 });
      if (history.length > KEPT) history.length = KEPT;
      if (spanMs < ROWS * stepMs) spanMs = ROWS * stepMs;
      fallStale = true;
      draw();
    },
    setSpan(minutes) { spanMs = Math.max(ROWS * stepMs, minutes * 60000); fallStale = true; draw(); },
    spans() { return { stepSeconds: stepMs / 1000, minutes: spanMs / 60000, shortest: (ROWS * stepMs) / 60000 }; },
    redraw: () => draw(),
  };
}

/* Impulse response: at which differences in travel time the same signal arrives, and how
 * strong. In a single frequency network every transmitter in range is one such path. */
function impulseScope(container) {
  const canvas = makeCanvas(container, "Impulsantwort: Pegel der Empfangswege über dem Laufzeitunterschied. Die Wege stehen in der Tabelle darunter.");
  const H = 200, M = { l: 44, r: 12, t: 22, b: 24 }, DB_MIN = -45, DB_MAX = 5;
  let cir = null, paths = [], smooth = null, hover = null;

  function geometry(width) {
    const x0 = M.l, x1 = width - M.r, km0 = cir.start_km, km1 = cir.start_km + cir.db.length * cir.step_km;
    return {
      x0, x1, y0: M.t, y1: H - M.b, km0, km1,
      xOf: (km) => x0 + ((km - km0) / (km1 - km0)) * (x1 - x0),
      yOf: (db) => M.t + ((DB_MAX - Math.max(DB_MIN, Math.min(DB_MAX, db))) / (DB_MAX - DB_MIN)) * (H - M.t - M.b),
    };
  }

  function draw(keep) {
    if (!cir) return;
    const { ctx, width } = fit(canvas, H, keep === true);
    const t = theme(), g = geometry(width);
    // What arrives within the guard interval after the first path adds up instead of disturbing.
    if (paths.length) {
      const from = paths[0].delay_km, to = Math.min(g.km1, from + cir.guard_km);
      ctx.fillStyle = t.wash;
      ctx.fillRect(g.xOf(from), g.y0, g.xOf(to) - g.xOf(from), g.y1 - g.y0);
      text(ctx, `Schutzintervall ${fmtNumber(cir.guard_km, 0)} km`, g.xOf(to) - 6, g.y0 + 9, t.text2, "right");
    }
    for (let db = DB_MIN + 5; db <= DB_MAX; db += 10) {
      hairline(ctx, g.x0, g.yOf(db), g.x1, g.yOf(db), t.grid);
      text(ctx, signed(db, 0), g.x0 - 6, g.yOf(db), t.text2, "right");
    }
    hairline(ctx, g.x0, g.y1, g.x1, g.y1, t.axis);
    text(ctx, "dB", g.x0 - 6, g.y0 - 10, t.text2, "right");
    const stepKm = g.x1 - g.x0 < 460 ? 40 : 20;
    for (let km = Math.ceil(g.km0 / stepKm) * stepKm; km <= g.km1; km += stepKm) {
      hairline(ctx, g.xOf(km), g.y1, g.xOf(km), g.y1 + 4, t.axis);
      text(ctx, `${signed(km, 0)}${km === 0 ? " km" : ""}`, g.xOf(km), g.y1 + 14, t.text2, "center");
    }
    if (cir.floor_db > DB_MIN) hairline(ctx, g.x0, g.yOf(cir.floor_db), g.x1, g.yOf(cir.floor_db), t.text2, [6, 4]);

    ctx.strokeStyle = t.series; ctx.lineWidth = 2;
    ctx.beginPath();
    for (let i = 0; i < smooth.length; i++) {
      const x = g.xOf(g.km0 + (i + 0.5) * cir.step_km), y = g.yOf(smooth[i]);
      if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y);
    }
    ctx.stroke();

    // The paths: a dot each, and its distance where there is room for it.
    let lastLabelX = -1e9;
    for (const p of paths) {
      const x = g.xOf(p.delay_km), y = g.yOf(p.db);
      ctx.fillStyle = t.series; ctx.strokeStyle = t.surface; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(x, y, 4, 0, 2 * Math.PI); ctx.fill(); ctx.stroke();
      if (x - lastLabelX > 58) {
        text(ctx, p.delay_km === 0 ? "stärkster Weg" : `${signed(p.delay_km, 1)} km`, x, Math.max(g.y0 - 10, y - 12), t.text, "center", 600);
        lastLabelX = x;
      }
    }
    if (hover) {
      hairline(ctx, hover.x, g.y0, hover.x, g.y1, t.text2);
      ctx.fillStyle = t.series; ctx.strokeStyle = t.surface; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(hover.x, g.yOf(smooth[hover.index]), 4, 0, 2 * Math.PI); ctx.fill(); ctx.stroke();
    }
  }

  canvas.addEventListener("pointermove", (event) => {
    if (!cir) return;
    const box = canvas.getBoundingClientRect(), g = geometry(box.width);
    const x = Math.max(g.x0, Math.min(g.x1 - 1, event.clientX - box.left));
    const index = Math.max(0, Math.min(smooth.length - 1, Math.floor(((x - g.x0) / (g.x1 - g.x0)) * smooth.length)));
    const km = g.km0 + (index + 0.5) * cir.step_km;
    hover = { x, index };
    draw(true);
    showTooltip(event.clientX, event.clientY, (tip) => {
      const value = document.createElement("b");
      value.textContent = `${signed(smooth[index], 1)} dB`;
      tip.appendChild(value);
      const where = document.createElement("div");
      where.textContent = `${signed(km, 1)} km · ${signed(km / 0.299792458, 0)} µs`;
      tip.appendChild(where);
      const what = document.createElement("div");
      what.className = "t-time";
      what.textContent = "gegenüber dem stärksten Weg";
      tip.appendChild(what);
    });
  });
  canvas.addEventListener("pointerleave", () => { hover = null; hideTooltip(); draw(true); });

  return {
    // marked: the paths to mark, if the caller steadies them over several pictures.
    update(impulse, marked) {
      // The strongest path stays at 0 km, so successive pictures can be averaged value by value.
      smooth = smooth && smooth.length === impulse.db.length ? smooth.map((v, i) => v + 0.5 * (impulse.db[i] - v)) : impulse.db.slice();
      cir = impulse; paths = marked || impulse.paths;
      draw();
    },
    redraw: () => draw(),
  };
}

/* Phase dial: the phase step of each sampled carrier as an angle. Four sharp rays are a
 * clean signal; the wider they fan out, the closer the decoder is to errors. The distance
 * from the centre is the time within the frame (inside: first symbol, outside: last), so a
 * disturbance that hits only part of a frame shows as a ring of scatter. */
function phaseDial(container) {
  const canvas = makeCanvas(container, "Phasenlage der Träger: vier Strahlen bei 45, 135, 225 und 315 Grad sind ein sauberes Signal. Die Streuung steht darunter.");
  const SIZE = 300;
  let data = null;

  function geometry(width) {
    const size = Math.min(width, SIZE), cx = width / 2, cy = size / 2, radius = size / 2 - 22;
    return { size, cx, cy, radius };
  }

  function draw() {
    if (!data) return;
    const { ctx, width } = fit(canvas, Math.min(Math.max(220, Math.round(canvas.parentNode.clientWidth || SIZE)), SIZE));
    const t = theme(), g = geometry(width);
    ctx.strokeStyle = t.grid; ctx.lineWidth = 1;
    for (const part of [0.22, 0.61, 1]) { ctx.beginPath(); ctx.arc(g.cx, g.cy, g.radius * part, 0, 2 * Math.PI); ctx.stroke(); }
    for (const degrees of [45, 135, 225, 315]) {
      const a = (degrees * Math.PI) / 180, cos = Math.cos(a), sin = Math.sin(a);
      hairline(ctx, g.cx + g.radius * 0.22 * cos, g.cy - g.radius * 0.22 * sin, g.cx + g.radius * cos, g.cy - g.radius * sin, t.axis, [3, 4]);
      text(ctx, `${degrees}°`, g.cx + (g.radius + 12) * cos, g.cy - (g.radius + 12) * sin, t.text2, "center");
    }
    const symbols = Math.max(1, Math.ceil(data.deg.length / data.per_symbol) - 1);
    ctx.fillStyle = t.series; ctx.globalAlpha = 0.6;
    for (let i = 0; i < data.deg.length; i++) {
      const a = (data.deg[i] * Math.PI) / 180, r = g.radius * (0.22 + 0.78 * (Math.floor(i / data.per_symbol) / symbols));
      ctx.beginPath(); ctx.arc(g.cx + r * Math.cos(a), g.cy - r * Math.sin(a), 1.6, 0, 2 * Math.PI); ctx.fill();
    }
    ctx.globalAlpha = 1;
  }

  canvas.addEventListener("pointermove", (event) => {
    if (!data) return;
    const box = canvas.getBoundingClientRect(), g = geometry(box.width);
    const dx = event.clientX - box.left - g.cx, dy = g.cy - (event.clientY - box.top), r = Math.hypot(dx, dy) / g.radius;
    if (r < 0.22 || r > 1.02) { hideTooltip(); return; }
    const symbols = Math.ceil(data.deg.length / data.per_symbol);
    const angle = (Math.atan2(dy, dx) * 180) / Math.PI, symbol = Math.min(symbols, Math.max(1, Math.round(((r - 0.22) / 0.78) * (symbols - 1)) + 1));
    showTooltip(event.clientX, event.clientY, (tip) => {
      const value = document.createElement("b");
      value.textContent = `${fmtNumber((angle + 360) % 360, 0)}°`;
      tip.appendChild(value);
      const what = document.createElement("div");
      what.className = "t-time";
      what.textContent = `Symbol ${symbol} von ${symbols} im Rahmen`;
      tip.appendChild(what);
    });
  });
  canvas.addEventListener("pointerleave", hideTooltip);

  return { update(constellation) { data = constellation; draw(); }, redraw: () => draw() };
}

/* Identification of the transmitters (TII): 8 blocks by 24 carrier pairs of the null symbol.
 * A transmitter lights four blocks in the column of its sub identifier; which four is its
 * main identifier. Shade = how far a cell stands above the pictures without identification. */
function tiiRaster(container) {
  const canvas = makeCanvas(container, "Raster der Senderkennungen: Spalte ist die Unterkennung, vier belegte Blöcke einer Spalte sind ein Sender. Die erkannten Kennungen stehen daneben.");
  const CELL = 17, M = { l: 44, r: 8, t: 8, b: 34 }, TOP_DB = 8;
  let data = null;

  function geometry(width) {
    const cell = Math.max(9, Math.min(CELL, Math.floor((width - M.l - M.r) / 24)));
    return { cell, x0: M.l, y0: M.t };
  }
  function draw() {
    if (!data) return;
    const first = geometry(Math.max(220, Math.round(canvas.parentNode.clientWidth || 460)));
    const { ctx, width } = fit(canvas, M.t + 8 * first.cell + M.b);
    const t = theme(), g = geometry(width), table = heatTable(t.heat);
    for (let block = 0; block < 8; block++) {
      for (let comb = 0; comb < 24; comb++) {
        const value = data.cells_db[block][comb], level = Math.round(255 * Math.max(0, Math.min(1, value / TOP_DB)));
        ctx.fillStyle = `rgb(${table[level * 3]},${table[level * 3 + 1]},${table[level * 3 + 2]})`;
        ctx.fillRect(g.x0 + comb * g.cell + 1, g.y0 + block * g.cell + 1, g.cell - 2, g.cell - 2);
        if (value >= data.lit_db) {
          // Lit cells get a frame as well: the shade alone must not carry it.
          ctx.strokeStyle = t.text; ctx.lineWidth = 1.5;
          ctx.strokeRect(g.x0 + comb * g.cell + 1.25, g.y0 + block * g.cell + 1.25, g.cell - 2.5, g.cell - 2.5);
        }
      }
      if (block === 0 || block === 7) text(ctx, `Block ${block + 1}`, g.x0 - 6, g.y0 + (block + 0.5) * g.cell, t.text2, "right");
    }
    for (const comb of [0, 5, 10, 15, 20, 23]) text(ctx, String(comb), g.x0 + (comb + 0.5) * g.cell, g.y0 + 8 * g.cell + 10, t.text2, "center");
    text(ctx, "Unterkennung (Sub)", g.x0 + 12 * g.cell, g.y0 + 8 * g.cell + 25, t.text2, "center");
  }
  canvas.addEventListener("pointermove", (event) => {
    if (!data) return;
    const box = canvas.getBoundingClientRect(), g = geometry(box.width);
    const comb = Math.floor((event.clientX - box.left - g.x0) / g.cell), block = Math.floor((event.clientY - box.top - g.y0) / g.cell);
    if (comb < 0 || comb > 23 || block < 0 || block > 7) { hideTooltip(); return; }
    showTooltip(event.clientX, event.clientY, (tip) => {
      const value = document.createElement("b");
      value.textContent = `${signed(data.cells_db[block][comb], 1)} dB`;
      tip.appendChild(value);
      const where = document.createElement("div");
      where.textContent = `Unterkennung ${comb}, Block ${block + 1}`;
      tip.appendChild(where);
      const what = document.createElement("div");
      what.className = "t-time";
      what.textContent = data.cells_db[block][comb] >= data.lit_db ? "belegt" : `nicht belegt (Schwelle ${signed(data.lit_db, 1)} dB)`;
      tip.appendChild(what);
    });
  });
  canvas.addEventListener("pointerleave", hideTooltip);
  return { update(tii) { data = tii; draw(); }, redraw: () => draw() };
}

window.DabScope = { spectrumScope, impulseScope, phaseDial, tiiRaster };
})();
