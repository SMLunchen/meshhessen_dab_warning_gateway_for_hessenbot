/* Map of a signalled area (Leaflet).
 *
 * The browser loads nothing from another host: background tiles come from the gateway
 * (/map/tiles/...), which fetches them from the configured tile server and keeps a copy.
 * Underneath lie bundled outlines of countries and German states; they stay visible
 * wherever no tile is available, so the map also works without any network. */
(function () {
"use strict";

const L = window.L;
let configPromise = null;
let basemapPromise = null;

function getJSON(path) {
  return fetch(path, { credentials: "same-origin" }).then((r) => (r.ok ? r.json() : null)).catch(() => null);
}
function mapConfig() { configPromise = configPromise || getJSON("/api/ui/map"); return configPromise; }
function basemap() { basemapPromise = basemapPromise || getJSON("/map/basemap.json"); return basemapPromise; }
function cssVar(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
const toLatLng = (ring) => ring.map(([x, y]) => [y, x]);

function ringsOf(geometry) {
  const out = [];
  const collect = (g) => {
    if (!g) return;
    if (g.type === "FeatureCollection") g.features.forEach(collect);
    else if (g.type === "Feature") collect(g.geometry);
    else if (g.type === "Polygon") out.push(g.coordinates[0]);
    else if (g.type === "MultiPolygon") g.coordinates.forEach((p) => out.push(p[0]));
  };
  collect(geometry);
  return out;
}

function boundsOf(rings) {
  let s = Infinity, w = Infinity, n = -Infinity, e = -Infinity;
  for (const ring of rings) for (const [x, y] of ring) { s = Math.min(s, y); n = Math.max(n, y); w = Math.min(w, x); e = Math.max(e, x); }
  return Number.isFinite(s) ? L.latLngBounds([s, w], [n, e]) : null;
}

/* options: geometry (GeoJSON of the cells), label (plain-language name of that area, shown
 * next to the dot that marks a small area), point ({lat, lon}), tall (bool), onPick(lat, lon,
 * onTower: true for a click on one of the towers of sites.candidates),
 * view ({center, zoom}: keep this view instead of zooming to the cells),
 * sites ({receiver: {lat, lon}, transmitters: [{name, lat, lon, heard}], rings: [{radius_km,
 * label}], candidates: [{name, lat, lon}], anchor: {lat, lon, name}}: the antenna, the
 * transmitters around it, the rings the paths lie on and the towers standing on them; can be
 * replaced later with setSites of the returned handle. A click on a candidate picks it. */
async function areaMap(container, options) {
  const opts = options || {};
  container.textContent = "";
  if (!L) {
    const note = document.createElement("p");
    note.className = "note bad";
    note.textContent = "Die Kartenbibliothek wurde nicht geladen.";
    container.appendChild(note);
    return null;
  }
  const box = document.createElement("div");
  box.className = "map" + (opts.tall ? " tall" : "") + (opts.onPick ? " pick" : "");
  const status = document.createElement("p");
  status.className = "note";
  container.append(box, status);

  const [config, base] = await Promise.all([mapConfig(), basemap()]);
  if (!container.isConnected) return null;

  const dark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  const colour = { land: cssVar("--map-land"), line: cssVar("--map-line"), text: cssVar("--text-2"), cell: cssVar("--series-1"), page: cssVar("--surface") };
  const maxZoom = (config && config.max_zoom) || 18;
  // Whole zoom steps only: the check "is there a tile for what is on screen" and the tiles
  // themselves (seams, blur) both rely on it.
  const map = L.map(box, { zoomControl: true, attributionControl: true, scrollWheelZoom: false, minZoom: 2, maxZoom, worldCopyJump: true });
  map.attributionControl.setPrefix(false);
  // Wheel zoom only after a click into the map, so that scrolling the page is not hijacked.
  map.on("click", () => map.scrollWheelZoom.enable());
  map.on("mouseout", () => map.scrollWheelZoom.disable());

  // Bundled outlines below the tile pane: covered by tiles where there are some.
  map.createPane("outline").style.zIndex = 150;
  const outlineRenderer = L.canvas({ pane: "outline" });
  // The tile server may know the land but not the borders outside its coverage. In an
  // overview the country borders are therefore drawn on top of the tiles as well.
  const borderPane = map.createPane("borders");
  borderPane.style.zIndex = 250;
  borderPane.style.pointerEvents = "none";
  const borderRenderer = L.canvas({ pane: "borders" });
  if (base) {
    for (const country of base.countries || []) {
      const rings = country.rings.map(toLatLng);
      L.polygon(rings, { renderer: outlineRenderer, interactive: false, color: colour.line, weight: 1, fillColor: colour.land, fillOpacity: 1 }).addTo(map);
      L.polygon(rings, { renderer: borderRenderer, interactive: false, color: colour.line, weight: 1, fill: false }).addTo(map);
    }
    for (const land of base.states || []) {
      L.polygon(land.rings.map(toLatLng), { renderer: outlineRenderer, interactive: false, color: colour.line, weight: 1, fill: false }).addTo(map);
    }
    const overview = () => { borderPane.style.display = map.getZoom() <= 7 ? "" : "none"; };
    map.on("zoomend", overview);
    map.whenReady(overview);
  }

  // Where the section shows no tile at all (tile server away, or outside its coverage) the
  // outlines get place names from the bundled list, so that the map still tells where it is.
  const shown = new Set();
  const labels = L.layerGroup().addTo(map);
  let labelRun = 0;
  let removed = false;
  let adjusted = false;
  async function refreshLabels() {
    if (removed) return;
    const run = ++labelRun;
    const zoom = map.getZoom();
    const withTiles = [...shown].some((key) => key.endsWith(`:${zoom}`));
    status.textContent = withTiles ? "" : (config && config.tiles
      ? "Für diesen Ausschnitt liegt kein Kartenhintergrund vor. Gezeigt werden mitgelieferte Umrisse und Ortsnamen."
      : "Kein Kartenhintergrund eingerichtet. Gezeigt werden mitgelieferte Umrisse und Ortsnamen.");
    if (withTiles) { labels.clearLayers(); return; }
    if (run <= 2 && !adjusted && cellBounds && !opts.view && !siteBounds && zoom > 10) {
      // Outlines carry far less detail than tiles: start further out, where towns give context.
      adjusted = true;
      map.fitBounds(cellBounds, { padding: [48, 48], maxZoom: 10 });
      return;
    }
    const b = map.getBounds();
    const query = new URLSearchParams({ s: Math.max(-90, b.getSouth()).toFixed(4), w: Math.max(-180, b.getWest()).toFixed(4),
      n: Math.min(90, b.getNorth()).toFixed(4), e: Math.min(180, b.getEast()).toFixed(4), limit: "24" });
    const found = await getJSON(`/api/ui/places?${query}`);
    if (removed || run !== labelRun || !container.isConnected) return;
    labels.clearLayers();
    const taken = [];
    for (const place of (found && found.items) || []) {
      const at = map.latLngToContainerPoint([place.lat, place.lon]);
      const width = 14 + place.name.length * 6.5;
      if (taken.some((t) => Math.abs(t.y - at.y) < 18 && at.x < t.x + t.width && t.x < at.x + width)) continue;
      taken.push({ x: at.x, y: at.y, width });
      const text = document.createElement("span");
      text.textContent = place.name;
      L.circleMarker([place.lat, place.lon], { radius: 2.5, color: colour.text, weight: 1, fillColor: colour.text, fillOpacity: 1, interactive: false })
        .bindTooltip(text, { permanent: true, direction: "right", offset: [4, 0], className: "map-place" }).addTo(labels);
      if (taken.length >= 12) break;
    }
  }
  let labelTimer = null;
  const scheduleLabels = () => { clearTimeout(labelTimer); labelTimer = setTimeout(() => { if (!removed && container.isConnected) refreshLabels(); }, 250); };

  if (config && config.tiles) {
    const tiles = L.tileLayer(`/map/tiles/${dark ? "dark" : "light"}/{z}/{x}/{y}`, { maxZoom, attribution: escapeHtml(config.attribution || "") });
    const key = (c) => `${c.x}:${c.y}:${c.z}`;
    // An answer without an image ("no map data here") is no tile to look at.
    tiles.on("tileload", (event) => { if (event.tile && event.tile.naturalWidth > 0) shown.add(key(event.coords)); });
    tiles.on("tileunload", (event) => shown.delete(key(event.coords)));
    tiles.on("load", scheduleLabels);
    tiles.addTo(map);
  }
  map.on("moveend", scheduleLabels);

  const regionRings = ringsOf(config && config.region && config.region.geojson);
  const regionBounds = boundsOf(regionRings);
  if (regionRings.length) {
    L.polygon(regionRings.map(toLatLng), { interactive: false, color: colour.text, weight: 2, dashArray: "6 5", fill: false }).addTo(map);
  }

  const cellRings = ringsOf(opts.geometry);
  const cellBounds = boundsOf(cellRings);
  let centre = null;
  for (const ring of cellRings) {
    const lons = ring.map((c) => c[0]), lats = ring.map((c) => c[1]);
    const cell = L.polygon(toLatLng(ring), { color: colour.cell, weight: 2, fillColor: colour.cell, fillOpacity: 0.35 }).addTo(map);
    const tip = document.createElement("div");
    const title = document.createElement("b");
    title.textContent = "Signalisierte Zelle";
    const line = document.createElement("div");
    line.textContent = `${Math.min(...lats).toFixed(4)}° bis ${Math.max(...lats).toFixed(4)}° N, ${Math.min(...lons).toFixed(4)}° bis ${Math.max(...lons).toFixed(4)}° O`;
    tip.append(title, line);
    cell.bindTooltip(tip, { sticky: true });
  }
  if (cellBounds) {
    // A small area disappears when zoomed out: a dot keeps its position visible.
    centre = L.circleMarker(cellBounds.getCenter(), { radius: 7, color: colour.page, weight: 2, fillColor: colour.cell, fillOpacity: 1, interactive: false });
    if (opts.label) {
      const text = document.createElement("span");
      text.textContent = opts.label;
      centre.bindTooltip(text, { permanent: true, direction: "auto", offset: [10, 0], className: "map-area-label" });
    }
    const toggle = () => {
      const size = map.latLngToLayerPoint(cellBounds.getNorthEast()).distanceTo(map.latLngToLayerPoint(cellBounds.getSouthWest()));
      if (size < 18) centre.addTo(map); else centre.remove();
    };
    // Not before the map is ready: the very first "zoomend" fires while Leaflet is still
    // setting up its drawing layer, and adding the dot at that moment fails.
    map.whenReady(() => { toggle(); map.on("zoomend", toggle); });
  }
  if (opts.point) {
    L.circleMarker([opts.point.lat, opts.point.lon], { radius: 4, color: colour.page, weight: 2, fillColor: cssVar("--text"), fillOpacity: 1, interactive: false }).addTo(map);
  }

  // The antenna and the transmitters of the network. A transmitter that is received is told
  // from the others by more than colour: larger dot, solid thick line, bold name.
  const siteLayer = L.layerGroup().addTo(map);
  let siteBounds = null;
  function drawSites(sites) {
    siteLayer.clearLayers();
    siteBounds = null;
    if (!sites) return;
    const here = sites.receiver ? [sites.receiver.lat, sites.receiver.lon] : null;
    const points = here ? [here] : [];
    // Names go to the side that points away from the antenna, so they do not pile up on it.
    const named = (name, className, at) => {
      const span = document.createElement("span");
      span.textContent = name;
      const left = here && at && at[1] < here[1];
      return [span, { permanent: true, direction: left ? "left" : "right", offset: [left ? -8 : 8, 0], className }];
    };
    for (const t of sites.transmitters || []) {
      const at = [t.lat, t.lon];
      points.push(at);
      if (here) {
        L.polyline([here, at], { color: t.heard ? colour.cell : colour.line, weight: t.heard ? 2.5 : 1, dashArray: t.heard ? null : "4 6", interactive: false }).addTo(siteLayer);
      }
      L.circleMarker(at, { radius: t.heard ? 7 : 4.5, color: colour.page, weight: 2, fillColor: t.heard ? colour.cell : colour.text, fillOpacity: 1, interactive: false })
        .bindTooltip(...named(t.name, t.heard ? "map-area-label" : "map-place", at)).addTo(siteLayer);
    }
    // Rings: every path lies somewhere on its ring around the antenna.
    (sites.rings || []).forEach((ring, index) => {
      if (!here || !(ring.radius_km > 0)) return;
      L.circle(here, { radius: ring.radius_km * 1000, color: colour.cell, weight: 1.5, opacity: 0.7, dashArray: "2 5", fill: false, interactive: false }).addTo(siteLayer);
      // Its name sits on the ring, each one at another bearing so that they do not collide.
      const bearing = ((25 + index * 47) % 360) * Math.PI / 180, d = ring.radius_km / 6371;
      const lat1 = here[0] * Math.PI / 180, lon1 = here[1] * Math.PI / 180;
      const lat2 = Math.asin(Math.sin(lat1) * Math.cos(d) + Math.cos(lat1) * Math.sin(d) * Math.cos(bearing));
      const lon2 = lon1 + Math.atan2(Math.sin(bearing) * Math.sin(d) * Math.cos(lat1), Math.cos(d) - Math.sin(lat1) * Math.sin(lat2));
      if (ring.label) {
        const span = document.createElement("span");
        span.textContent = ring.label;
        L.circleMarker([lat2 * 180 / Math.PI, lon2 * 180 / Math.PI], { radius: 0.1, opacity: 0, fillOpacity: 0, interactive: false })
          .bindTooltip(span, { permanent: true, direction: "center", className: "map-ring-label" }).addTo(siteLayer);
      }
      points.push([here[0] + ring.radius_km / 111.2, here[1]], [here[0] - ring.radius_km / 111.2, here[1]]);
    });
    // Towers that stand on a ring: small open dots, the name on hovering, a click picks one.
    for (const c of sites.candidates || []) {
      const span = document.createElement("span");
      span.textContent = c.name;
      const dot = L.circleMarker([c.lat, c.lon], { radius: 5, color: colour.cell, weight: 2, fillColor: colour.page, fillOpacity: 1 })
        .bindTooltip(span, { direction: "top", offset: [0, -6] }).addTo(siteLayer);
      if (opts.onPick) dot.on("click", (event) => { L.DomEvent.stop(event); opts.onPick(c.lat, c.lon, true); });
    }
    if (sites.anchor) {
      L.circleMarker([sites.anchor.lat, sites.anchor.lon], { radius: 9, color: colour.cell, weight: 3, fillColor: colour.page, fillOpacity: 1, interactive: false })
        .bindTooltip(...named(sites.anchor.name || "gewählter Punkt", "map-area-label", [sites.anchor.lat, sites.anchor.lon])).addTo(siteLayer);
      points.push([sites.anchor.lat, sites.anchor.lon]);
    }
    if (here) {
      L.circleMarker(here, { radius: 6, color: colour.page, weight: 2, fillColor: cssVar("--text"), fillOpacity: 1, interactive: false })
        .bindTooltip(...named("Antenne", "map-area-label", null)).addTo(siteLayer);
    }
    siteBounds = points.length ? L.latLngBounds(points) : null;
  }
  drawSites(opts.sites);
  const showSites = () => { if (siteBounds) map.fitBounds(siteBounds, { padding: [30, 24], maxZoom: 9 }); };

  const showArea = () => { if (cellBounds) map.fitBounds(cellBounds, { padding: [48, 48], maxZoom: 13 }); };
  const showBoth = () => {
    const both = cellBounds && regionBounds ? L.latLngBounds(cellBounds.getSouthWest(), cellBounds.getNorthEast()).extend(regionBounds) : (regionBounds || cellBounds);
    if (both) map.fitBounds(both, { padding: [48, 32] });
  };
  if (opts.view) map.setView(opts.view.center, opts.view.zoom);
  else if (siteBounds) showSites();
  else if (cellBounds) showArea();
  else if (regionBounds) map.fitBounds(regionBounds, { padding: [24, 24] });
  else map.setView([51, 10], 5);

  const regionName = (config && config.region && config.region.name) || "Region";
  const Buttons = L.Control.extend({
    options: { position: "topright" },
    onAdd() {
      const bar = L.DomUtil.create("div", "leaflet-bar map-buttons");
      const button = (label, title, action) => {
        const b = L.DomUtil.create("button", "", bar);
        b.type = "button"; b.textContent = label; b.title = title;
        L.DomEvent.on(b, "click", (event) => { L.DomEvent.stop(event); action(); });
      };
      if (opts.sites) button("Sender", "Auf Antenne und Sender zoomen", showSites);
      if (cellBounds) button("Gebiet", "Auf das signalisierte Gebiet zoomen", showArea);
      if (regionBounds) button(cellBounds ? `mit ${regionName}` : regionName, `Ausschnitt mit ${regionName}`, showBoth);
      L.DomEvent.disableClickPropagation(bar);
      return bar;
    },
  });
  map.addControl(new Buttons());

  if (opts.onPick) map.on("click", (event) => opts.onPick(event.latlng.lat, event.latlng.lng));
  // The container may have got its final width only after the first layout pass.
  setTimeout(() => { if (!removed && container.isConnected) map.invalidateSize(); }, 150);
  return {
    map,
    // fit: also move the view so that everything is in sight (after the picture changed in kind)
    setSites(sites, fit) { if (!removed) { drawSites(sites); if (fit) showSites(); } },
    // Whether a click into the map chooses a point just now: the pointer says so.
    setPicking(on) { box.classList.toggle("pick", !!on); },
    remove() { removed = true; clearTimeout(labelTimer); try { map.remove(); } catch (_e) { /* already gone */ } },
  };
}

window.DabMap = { areaMap };
})();
