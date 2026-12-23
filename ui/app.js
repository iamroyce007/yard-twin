"use strict";
/* Yard Twin: the one page (/). Live dashboard, 2D map, embedded 3D world, truck builder, vehicles, closures, routes,
   GIS layout editor, drivers, audit and simulation control, all in one sidebar of collapsible sections.
   Talks to /ops/* (ops/api.py), /yard/*, /state, /sim/*, /whatif and the WebSocket /live. board.js: trucks + plan board. */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmtM = (m) => (m == null ? "—" : m >= 1000 ? (m / 1000).toFixed(2) + " km" : Math.round(m) + " m");
const fmtS = (s) => (s == null ? "—" : s >= 60 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.round(s)} s`);
const ll = (p) => [p[1], p[0]];

function toast(msg, err = false, ms = 3500) {
  const t = $("#toast"); t.textContent = msg; t.className = err ? "err" : ""; t.hidden = false;
  clearTimeout(t._h); t._h = setTimeout(() => (t.hidden = true), ms);
}
function headers() {
  return { "Content-Type": "application/json", "X-Role": $("#role").value, "X-User": $("#user").value || "anonymous" };
}
async function api(method, url, body, raw) {
  const opt = { method, headers: headers() };
  if (raw) { opt.body = raw; opt.headers["Content-Type"] = "application/octet-stream"; }
  else if (body !== undefined) opt.body = JSON.stringify(body);
  const r = await fetch(url, opt);
  const txt = await r.text();
  let d; try { d = txt ? JSON.parse(txt) : {}; } catch { d = { detail: txt }; }
  if (!r.ok) {
    const det = d.detail;
    const msg = typeof det === "string" ? det : det?.message ? det.message + (det.issues ? ": " + det.issues.slice(0, 3).map((i) => i.text).join("; ") : "") : JSON.stringify(det || d).slice(0, 300);
    const nice = r.status === 403 ? `Not allowed for role "${$("#role").value}": ${msg}. Change the role under More → Simulation, mode & user.`
      : r.status >= 500 ? `Server problem (${r.status}): ${msg || "see the server window"}` : msg;
    toast(nice, true, 7000);
    const err = new Error(msg); err.toasted = true; throw err;
  }
  return d;
}
// a refused request already showed its message; anything else unexpected is shown once instead of failing silently
window.addEventListener("unhandledrejection", (e) => {
  if (e.reason?.toasted) { e.preventDefault(); return; }
  if (e.reason instanceof TypeError && /fetch/i.test(e.reason.message)) { e.preventDefault(); toast("Server not reachable: is python run.py still running?", true, 6000); }
});
const GET = (u) => api("GET", u);
const POST = (u, b) => api("POST", u, b ?? {});
const PUT = (u, b) => api("PUT", u, b ?? {});
const PATCH = (u, b) => api("PATCH", u, b ?? {});
const DEL = (u) => api("DELETE", u);
function table(cols, rows, onclick) {
  const h = `<table><thead><tr>${cols.map((c) => `<th>${esc(c[0])}</th>`).join("")}</tr></thead><tbody>` +
    rows.map((r, i) => `<tr class="${onclick ? "click" : ""}" data-i="${i}">${cols.map((c) => `<td>${typeof c[1] === "function" ? c[1](r) : esc(r[c[1]])}</td>`).join("")}</tr>`).join("") +
    "</tbody></table>";
  const div = document.createElement("div"); div.className = "tbl"; div.innerHTML = h;
  if (onclick) $$("tr.click", div).forEach((tr) => tr.addEventListener("click", (e) => { if (e.target.tagName !== "BUTTON") onclick(rows[+tr.dataset.i], e); }));
  return div;
}
function put(el, content) { const e = typeof el === "string" ? $(el) : el; e.innerHTML = ""; if (typeof content === "string") e.innerHTML = content; else if (content) e.appendChild(content); }
const toLocal = (iso) => (iso ? iso.slice(0, 16) : "");
const fromLocal = (v) => (v ? (v.length === 16 ? v + ":00" : v) : null);

// ============================================================================ map + live layers
let map, canvas, clock = null, statusData = null;
const S = { ids: [], zone: [], type: [], layers: [], idx: new Map(), status: "", closed: new Set(), cut: new Set(), sel: new Set(), hi: new Set() };
const lanes = new Map();         // lane_id -> [polyline]
const zones = new Map();         // zone_id -> polygon
let opsR, liveGroup, staticGroup, overlayGroup, selGroup, routeGroup, previewGroup, issueGroup, pathGroup, moverGroup, planGroup, yardStatic;
let mode = null;                 // pickSlots | pickLane | pickSlotFor | drawZone
let pickCallback = null;
let ruleDoc = { lane_rules: {} };

const COL = { F: "#c9e7c6", R: "#f3c766", O: "#3f6fb5", B: "#555c66" };
function slotStyle(i) {
  const id = S.ids[i];
  if (S.sel.has(id)) return { stroke: true, color: "#ffffff", weight: 2, fillColor: "#ffffff", fillOpacity: 0.55 };
  if (S.hi.has(id)) return { stroke: true, color: "#ff9f1c", weight: 2, fillColor: "#ff9f1c", fillOpacity: 0.6 };
  if (S.closed.has(id)) return { stroke: true, color: "#f85149", weight: 1, fillColor: "#f85149", fillOpacity: 0.6 };
  if (S.cut.has(id)) return { stroke: true, color: "#bc8cff", weight: 1, fillColor: "#bc8cff", fillOpacity: 0.5 };
  const c = COL[S.status[i]] || "#888";
  // no outline on ordinary slots: stroking ~9,000 polygons doubled every redraw (the gaps between slots show them)
  return { stroke: false, fillColor: c, fillOpacity: S.status[i] === "O" ? 0.85 : S.status[i] === "F" ? 0.3 : 0.75 };
}
// Selected car: a pulsing ring on the map (an HTML marker, so it stays glued to the car while zooming).
// The map only moves when the car is off screen, and then only pans (no zoom jump) unless zoomed far out.
let selRing = null;
function markCar(car) {
  if (!map) return;
  let at = null;
  if (car?.slot_id && S.idx.has(car.slot_id)) at = S.layers[S.idx.get(car.slot_id)].getBounds().getCenter();
  else if (car?.lonlat) at = ll(car.lonlat);
  else if (car?.lat != null) at = L.latLng(car.lat, car.lon);
  else if (car?.vin && movers.get(car.vin)) at = movers.get(car.vin).getLatLng();
  if (!at) { if (selRing) { selRing.remove(); selRing = null; } return; }
  const icon = L.divIcon({ className: "selring", iconSize: [44, 44], html: '<i></i><b></b>' });
  if (!selRing) selRing = L.marker(at, { icon, pane: "selring", interactive: false, keyboard: false }).addTo(map);
  else selRing.setLatLng(at);
  selRing._vin = car.vin;
}
function clearCarMark() { if (selRing) { selRing.remove(); selRing = null; } }
function reveal(at) {
  if (!map || !at) return;
  if (map.getZoom() < 16.5) { map.setView(at, 18.5); return; }
  if (!map.getBounds().pad(-0.12).contains(at)) map.panTo(at, { animate: true, duration: 0.4 });
}
function restyle(i) { const L_ = S.layers[i]; if (L_) L_.setStyle(slotStyle(i)); }
function restyleIds(ids) { for (const id of ids) { const i = S.idx.get(id); if (i != null) restyle(i); } }

async function initMap() {
  const ys = await GET("/yard/slots");
  // ONE canvas for every drawn shape (slots, lanes, zones, boundary, closures): with several canvases each
  // redraws on its own after a pan / zoom and the layers visibly slide against each other. Zoom snaps to
  // quarter steps (every fractional wheel step used to trigger a full ~9,000-slot redraw), and the canvas
  // covers a third of a screen beyond the edges so a short pan does not show empty margins before the redraw.
  canvas = L.canvas({ padding: 0.35, tolerance: 2 });
  map = L.map("map", { renderer: canvas, preferCanvas: true, zoomControl: true, boxZoom: false, maxZoom: 21, zoomSnap: 0.25, zoomDelta: 0.5,
    wheelPxPerZoomLevel: 90, wheelDebounceTime: 60 }).setView(ys.center, 17);
  L.tileLayer("/tiles/{z}/{x}/{y}.jpg", { maxNativeZoom: 18, maxZoom: 21, keepBuffer: 4, attribution: "Esri, Maxar (prototype only)" }).addTo(map);
  map.createPane("ops").style.zIndex = 450;
  map.createPane("selring").style.zIndex = 640;
  opsR = canvas;                   // closures / rules draw last on the same canvas, so they stay on top
  staticGroup = L.layerGroup().addTo(map);
  liveGroup = L.layerGroup().addTo(map);
  overlayGroup = L.layerGroup().addTo(map);
  selGroup = L.layerGroup().addTo(map);
  previewGroup = L.layerGroup().addTo(map);
  routeGroup = L.layerGroup().addTo(map);
  issueGroup = L.layerGroup().addTo(map);
  pathGroup = L.layerGroup().addTo(map); moverGroup = L.layerGroup().addTo(map); planGroup = L.layerGroup().addTo(map);
  const fc = await GET("/yard/static"); yardStatic = fc;
  for (const f of fc.features) {
    const k = f.properties.kind;
    if (k === "lane") {
      const pl = L.polyline(f.geometry.coordinates.map(ll), { renderer: canvas, color: "#7fd3ff", weight: 3, opacity: 0.55 });
      pl.on("click", (e) => { L.DomEvent.stop(e); onLaneClick(f.properties.lane_id); });
      if (!lanes.has(f.properties.lane_id)) lanes.set(f.properties.lane_id, []);
      lanes.get(f.properties.lane_id).push(pl); staticGroup.addLayer(pl);
    } else if (k === "parking_zone") {
      const pg = L.geoJSON(f, { style: { color: "#ffffff", weight: 1, opacity: 0.5, fill: false }, interactive: false });
      zones.set(f.properties.zone_id, pg); staticGroup.addLayer(pg);
    } else if (k === "yard_boundary") staticGroup.addLayer(L.geoJSON(f, { style: { color: "#ffcc00", weight: 2, fill: false }, interactive: false }));
    else if (k === "obstruction") staticGroup.addLayer(L.geoJSON(f, { style: { color: "#ff6a6a", weight: 1, fillOpacity: 0.12 }, interactive: false }));
    else if (k === "truck_loading_area") staticGroup.addLayer(L.geoJSON(f, { style: { color: "#ffb340", weight: 2, fillOpacity: 0.15 }, interactive: false }));
    else if (f.geometry.type === "Point") {
      const lab = f.properties.bay_id || f.properties.gate_id || k;
      const m = L.circleMarker(ll(f.geometry.coordinates), { radius: 7, color: k === "obl_bay" ? "#ff7f0e" : k === "entry_gate" ? "#3fb950" : "#f85149", weight: 2, fillOpacity: 0.8 })
        .bindTooltip(k === "obl_bay" ? lab : `${k.replace("_", " ")} ${lab}`, { permanent: k !== "stop_1" && k !== "inspection_point", direction: k === "obl_bay" ? "bottom" : "top", className: k === "obl_bay" ? "baylbl" : "" });
      staticGroup.addLayer(m);
    }
  }
  const st = await GET("/state");
  S.status = st.slot_status;
  st.vehicles.forEach((v) => { if (v[6] !== "PARKED") upsertMover({ vin: v[0], lon: v[1], lat: v[2], st: v[6], body: v[7], kind: "car" }); });
  st.trucks.forEach((t) => onTruck(t));
  alertsData = st.alerts || []; renderAlerts();
  ys.slots.forEach((s, i) => {
    S.ids.push(s[0]); S.zone.push(s[1]); S.type.push(s[2]); S.idx.set(s[0], i);
    const p = L.polygon(s[4].map(ll), { renderer: canvas, ...slotStyle(i) });
    p.on("click", (e) => onSlotClick(i, e));
    S.layers.push(p); liveGroup.addLayer(p);
  });
  const yb = L.latLngBounds(S.layers.filter((_, i) => i % 7 === 0).map((l) => l.getBounds().getCenter()));
  if (yb.isValid()) map.fitBounds(yb.pad(0.04));
  map.on("click", () => { if (mode === null) map.closePopup(); });
  initBoxSelect();
  map.on("pm:create", onPmCreate);
  await refreshOverlay();
}

function initBoxSelect() {
  let start = null, rect = null;
  map.on("mousedown", (e) => {
    if (mode !== "pickSlots" || !e.originalEvent.shiftKey) return;
    map.dragging.disable(); start = e.latlng; rect = L.rectangle([start, start], { color: "#fff", weight: 1, dashArray: "3 3", fill: false }).addTo(map);
  });
  map.on("mousemove", (e) => { if (start && rect) rect.setBounds([start, e.latlng]); });
  map.on("mouseup", () => {
    if (!start) return;
    const b = rect.getBounds(); map.removeLayer(rect); rect = null; start = null; map.dragging.enable();
    S.layers.forEach((p, i) => { if (b.contains(p.getBounds().getCenter())) S.sel.add(S.ids[i]); });
    restyleIds(S.sel); updatePending();
  });
}

async function refreshOverlay() {
  const g = await GET("/ops/overlay/geo");
  const prev = new Set([...S.closed, ...S.cut]);
  S.closed = new Set(); S.cut = new Set();
  overlayGroup.clearLayers();
  for (const f of g.features) {
    const p = f.properties;
    if (p.layer === "closed_slot") S.closed.add(p.slot_id);
    else if (p.layer === "cut_off_slot") S.cut.add(p.slot_id);
    else if (p.layer === "closure_area") {
      overlayGroup.addLayer(L.geoJSON(f, { pane: "ops", renderer: opsR, style: { color: p.status === "active" ? "#f85149" : "#e3b341", weight: 2, dashArray: p.status === "active" ? null : "6 4", fillOpacity: 0.18 } })
        .bindTooltip(`${p.kind} ${p.id} (${p.status})${p.end ? " until " + p.end.replace("T", " ") : ""}`));
    } else if (p.layer === "closure_lane") {
      overlayGroup.addLayer(L.geoJSON(f, { pane: "ops", renderer: opsR, style: { color: "#f85149", weight: 6, opacity: 0.8, dashArray: "8 6" } }).bindTooltip(`lane ${p.lane_id} closed (${p.id})`));
    } else if (p.layer === "lane_rule") {
      const c = { car_only: "#4aa3ff", truck_only: "#ff7f0e", no_entry: "#f85149", emergency_only: "#bc8cff", restricted: "#bc8cff" }[p.access] || "#ffd166";
      const lyr = L.geoJSON(f, { pane: "ops", renderer: opsR, style: { color: c, weight: 5, opacity: 0.85 } }).bindTooltip(`lane ${p.lane_id}: ${p.direction || "as built"}${p.speed_kmh ? ", " + p.speed_kmh + " km/h" : ""}${p.access ? ", " + p.access : ""}`);
      overlayGroup.addLayer(lyr);
      if (p.direction === "forward" || p.direction === "reverse") addArrow(f.geometry.coordinates);
    } else if (p.layer === "zone_cap") {
      overlayGroup.addLayer(L.geoJSON(f, { pane: "ops", renderer: opsR, style: { color: p.used >= p.capacity ? "#f85149" : "#3fb950", weight: 2, dashArray: "2 4", fill: false } })
        .bindTooltip(`${p.zone_id}: ${p.used}/${p.capacity}`, { permanent: true, direction: "center" }));
    }
  }
  restyleIds(new Set([...prev, ...S.closed, ...S.cut]));
  const ov = await GET("/ops/overlay"); ruleDoc = ov; renderClosures(ov); renderRules(ov);
}
function addArrow(coords) {
  if (coords.length < 2) return;
  const k = Math.floor((coords.length - 1) / 2), a = coords[k], b = coords[k + 1];
  const mid = [(a[1] + b[1]) / 2, (a[0] + b[0]) / 2];
  const ang = Math.atan2((b[1] - a[1]), (b[0] - a[0]) * Math.cos(a[1] * Math.PI / 180)) * 180 / Math.PI;
  overlayGroup.addLayer(L.marker(mid, { interactive: false, icon: L.divIcon({ className: "", html: `<div class="arrow" style="transform:rotate(${-ang}deg)">➤</div>`, iconSize: [14, 14], iconAnchor: [7, 7] }) }));
}

// ============================================================================ live feed + status
function connectWS() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/live`);
  let ovTimer = null;
  ws.onmessage = (ev) => {
    const b = JSON.parse(ev.data);
    if (b.t) setClock(b.t);
    for (const m of b.msgs) {
      if (m.k === "pos") upsertMover(m);
      else if (m.k === "truck") { onTruck(m); renderTrucksSoon(); }
      else if (m.k === "loaded") removeMover(m.vin);
      else if (m.k === "assign" && m.path && $("#showPaths").checked) {
        const pl = L.polyline(m.path.map(ll), { renderer: canvas, color: "#2ec4b6", weight: 1.5, opacity: 0.7, dashArray: "4 3", interactive: false });
        const old = paths.get(m.vin); if (old) pathGroup.removeLayer(old); paths.set(m.vin, pl); pathGroup.addLayer(pl);
      }
      if (m.k === "slot" && m.i != null && m.i < S.layers.length) {
        S.status = S.status.slice(0, m.i) + m.status[0] + S.status.slice(m.i + 1); restyle(m.i);
      } else if (m.k === "overlay") { clearTimeout(ovTimer); ovTimer = setTimeout(refreshOverlay, 400); }
      else if (m.k === "layout") { toast("Layout or mode changed: reloading map data…"); setTimeout(() => location.reload(), 1200); }
      else if (m.k === "alert") { alertsData.unshift(m); if (alertsData.length > 200) alertsData.pop(); alertDirty = true;
        if (/DUPLICATE|ROUTE_BLOCKED|BREAKDOWN/.test(m.type || "")) toast(m.text || m.type, m.severity === "high", 6000); }
      else if (m.k === "ops_truck") renderTrucksSoon();
    }
    if (alertDirty) { alertDirty = false; renderAlerts(); }
  };
  ws.onclose = () => setTimeout(connectWS, 2000);
}
let alertDirty = false;
let statusSeq = 0;
function showPlay(s) {
  const run = s.running && !s.paused, pb = $("#btnPause");
  pb.textContent = run ? "❚❚  Pause" : s.running ? "▶  Resume" : "▶  Start"; pb.classList.toggle("running", run);
  pb.title = run ? "Pause the simulation" : "Run the simulation";
  $("#clockSub").textContent = run ? `simulated time · running ${s.speed}× faster than real` : s.running ? "simulated time · paused" : "simulated time · stopped";
  const o = [...$("#speed").options].find((x) => +x.value === +s.speed); if (o) $("#speed").value = o.value;
  $$("#speedSeg button").forEach((b) => b.classList.toggle("on", +b.dataset.speed === +s.speed));
}
async function pollStatus() {
  try {
    const seq = ++statusSeq;
    const s = await GET("/ops/status");
    if (seq !== statusSeq) return;            // a newer request (or a click) already updated the controls
    statusData = s; clock = s.clock;
    setClock(s.clock);
    showPlay(s);
    const mb = $("#modeBadge"); mb.textContent = s.mode === "live" ? "LIVE operations" : "Demo simulation"; mb.className = "badge " + s.mode;
    const sl = s.slots;
    $("#simInfo").innerHTML = `<span>Twin</span><span>${s.running ? (s.paused ? "paused" : `running at ${s.speed}×`) : "stopped"}</span><span>Mode</span><span>${esc(s.mode)}</span>
      <span>Usable slots</span><span>${sl.usable} of ${sl.base_usable} (closed ${sl.closed}, cut off ${sl.cut_off})</span><span>Active moves</span><span>${s.active_moves}</span>
      <span>Max moves now</span><span>${s.drivers.max_simultaneous_moves} (drivers free)</span><span>Next closure change</span><span>${esc((s.next_change || "—").replace("T", " "))}</span>`;
  } catch (e) { /* toast already shown */ }
}

// ============================================================================ map clicks
const penBusy = () => typeof PEN !== "undefined" && (PEN.mode || Date.now() - (PEN.lastUp || 0) < 500);
async function onSlotClick(i, e) {
  L.DomEvent.stop(e);
  if (penBusy()) return;
  const id = S.ids[i];
  if (mode === "pickSlots") { S.sel.has(id) ? S.sel.delete(id) : S.sel.add(id); restyle(i); updatePending(); return; }
  if (mode === "pickSlotFor" && pickCallback) { const cb = pickCallback; setMode(null); cb(id); return; }
  if (editor.on) return;
  const d = await GET(`/ops/slots/${encodeURIComponent(id)}`);
  const html = `<b>${esc(id)}</b> · ${esc(d.zone_id)} · ${esc(d.slot_type)}${d.category ? " · " + esc(d.category) : ""}<br>
    ${d.occupant ? `car <a href="#" data-vin="${esc(d.occupant)}" class="mono">${esc(d.occupant)}</a> <button data-copy="${esc(d.occupant)}" title="Copy the VIN">📋</button>` : d.reserved_for ? `reserved for ${esc(d.reserved_for)}` : "free"}
    ${d.closed ? '<br><b class="bad">closed</b> ' + d.closures.map((c) => esc(c.id)).join(", ") : ""}${d.cut_off ? '<br><b class="warn">no route under current closures</b>' : ""}
    ${!d.base_usable ? '<br><span class="muted">not usable (unreachable / overlap)</span>' : ""}
    <br>${d.dist_to_obl_m ?? "—"} m to the bays<br>
    ${d.occupant && B.sel ? `<button data-act="truck" class="primary">＋ Add to ${esc(B.sel)}</button>` : ""}
    <button data-act="close">Close slot…</button><button data-act="sel">Select</button><button data-act="zone">Zone ${esc(d.zone_id)}</button>`;
  if (d.occupant) selectCar({ vin: d.occupant, slot_id: id });
  const pop = L.popup({ autoPan: false }).setLatLng(e.latlng).setContent(html).openOn(map);   // never move the map under the user
  const el = pop.getElement();
  el.querySelector("[data-vin]")?.addEventListener("click", (ev) => { ev.preventDefault(); showTab("vehicles"); showVehicle(d.occupant); });
  el.querySelector('[data-act="truck"]')?.addEventListener("click", () => { map.closePopup(); B.addCar({ vin: d.occupant }); });
  el.querySelector('[data-act="close"]').addEventListener("click", () => { map.closePopup(); showTab("closures"); S.sel = new Set([id]); restyle(i); pending = { slot_ids: [id] }; openClosureForm(); });
  el.querySelector('[data-act="zone"]').addEventListener("click", () => { map.closePopup(); showTab("closures"); $("#zoneId").value = d.zone_id; });
  el.querySelector('[data-act="sel"]').addEventListener("click", () => { map.closePopup(); showTab("closures"); setMode("pickSlots"); S.sel.add(id); restyle(i); updatePending(); });
}
function onLaneClick(lid) {
  if (penBusy()) return;
  if (editor.on || mode === "pickSlots" || mode === "pickSlotFor" || mode === "drawZone") return;
  if (mode === "pickLane") { pending = { lane_ids: [lid] }; setMode(null); highlightLane(lid); openClosureForm(); return; }
  showTab("lanes"); selectLane(lid);
}
function highlightLane(lid) {
  previewGroup.clearLayers();
  for (const pl of lanes.get(lid) || []) previewGroup.addLayer(L.polyline(pl.getLatLngs(), { color: "#ffffff", weight: 7, opacity: 0.7 }));
}
function setMode(m, cb) {
  mode = m; pickCallback = cb || null;
  $("#pickSlots").classList.toggle("on", m === "pickSlots"); $("#pickLane").classList.toggle("on", m === "pickLane");
  map.getContainer().style.cursor = m ? "crosshair" : "";
  if (m === "pickSlotFor" && !B.picking) banner("Click a slot on the map", () => setMode(null));
  if (!m && !B.picking) banner(null);
}

// a bar across the top of the map while a pick mode is on
function banner(text, onDone) {
  const b = $("#mapBanner"); if (!text) { b.hidden = true; return; }
  $("#mapBannerText").innerHTML = text; b.hidden = false; $("#mapBannerDone").onclick = () => { b.hidden = true; onDone?.(); };
}

// ============================================================================ closures
let pending = null, drawnZone = null;
function updatePending() {
  if (mode === "pickSlots") { pending = { slot_ids: [...S.sel] }; openClosureForm(); }
}
function openClosureForm() {
  $("#closureForm").hidden = false; const dd = $("#closureForm").closest("details"); if (dd) dd.open = true;
  const p = pending || {};
  $("#closureTarget").textContent = p.geometry ? "Area (drawn polygon)" : p.lane_ids ? `Lane ${p.lane_ids.join(", ")}` : `${(p.slot_ids || []).length} slot(s): ${(p.slot_ids || []).slice(0, 6).join(", ")}${(p.slot_ids || []).length > 6 ? "…" : ""}`;
  if (!$("#cEnd").value && clock) { const d = new Date(clock + "Z"); d.setUTCHours(d.getUTCHours() + 4); $("#cEnd").value = d.toISOString().slice(0, 16); }
  put("#previewOut", "");
}
function closureSpec() {
  const spec = Object.assign({}, pending, { kind: $("#cKind").value, mode: $("#cMode").value, reason: $("#cReason").value });
  if ($("#cStart").value) spec.start = fromLocal($("#cStart").value);
  if (spec.mode === "temporary") spec.end = fromLocal($("#cEnd").value);
  const div = {};
  for (const line of $("#cDiversion").value.split("\n").map((s) => s.trim()).filter(Boolean)) {
    const [lid, dir, acc, sp] = line.split(/\s+/);
    div[lid] = Object.fromEntries(Object.entries({ direction: dir, access: acc, speed_kmh: sp ? +sp : undefined }).filter(([, v]) => v && v !== "-"));
  }
  if (Object.keys(div).length) spec.diversion = div;
  return spec;
}
function clearClosureUI() {
  $("#closureForm").hidden = true; pending = null; const old = [...S.sel, ...S.hi]; S.sel.clear(); S.hi.clear(); restyleIds(old);
  previewGroup.clearLayers(); if (drawnZone) { map.removeLayer(drawnZone); drawnZone = null; } setMode(null);
}
async function previewClosure() {
  if (!pending) return toast("Select slots, a lane or draw a zone first", true);
  const d = await POST("/ops/closures/preview", closureSpec());
  const old = [...S.hi]; S.hi = new Set([...d.affected_slots, ...d.slots_cut_off]); restyleIds([...old, ...S.hi]);
  const v = d.validation;
  const el = document.createElement("div");
  el.innerHTML = `<div class="card"><div class="kv">
    <span>Usable slots closed</span><span>${d.affected_slot_count}</span>
    <span>Cars to move</span><span>${d.affected_vehicles.length}${d.unplaceable.length ? ` <b class="bad">(${d.unplaceable.length} have no free slot)</b>` : ""}</span>
    <span>Lanes affected</span><span>${d.affected_lanes.map(esc).join(", ") || "—"}</span>
    <span>Slots cut off</span><span class="${d.slots_cut_off_count ? "warn" : ""}">${d.slots_cut_off_count}${d.stranded_by_road.length ? ` (${d.stranded_by_road.length} cars stranded)` : ""}</span>
    <span>Usable slots</span><span>${d.usable_now} → ${d.usable_after}</span>
    <span>Network</span><span class="${v.ok ? "ok" : "bad"}">${v.ok ? "connected" : v.problems.map(esc).join("<br>")}</span></div></div>`;
  el.appendChild(table([["Trip", (r) => `${r.cls} ${r.src}→${r.dst}`], ["Before", (r) => fmtM(r.before_m)], ["After", (r) => r.ok ? fmtM(r.after_m) : '<b class="bad">no route</b>'], ["Detour", (r) => r.detour_m == null ? "—" : fmtM(r.detour_m)]], d.trips));
  if (d.affected_vehicles.length) el.appendChild(table([["VIN", "vin"], ["From", "from_slot"], ["To (next best)", (r) => r.to_slot ? esc(r.to_slot) + (r.fallback ? " ⤴" : "") : '<b class="bad">none</b>']], d.affected_vehicles.slice(0, 100)));
  put("#previewOut", el);
}
async function applyClosure() {
  if (!pending) return toast("Select slots, a lane or draw a zone first", true);
  const d = await POST("/ops/closures", closureSpec());
  const a = d.applied;
  toast(`Closure ${d.closure.id} ${d.closure.status}: ${a.closed_slots} slots closed, ${a.moves.length} cars reallocated${a.stranded.length ? `, ${a.stranded.length} stranded` : ""}`);
  clearClosureUI(); await refreshOverlay(); pollStatus();
}
function renderClosures(ov) {
  const list = ov.closures.slice().reverse();
  $("#closureCount").textContent = `(${list.filter((c) => c.status === "active").length} active)`;
  const t = table([["Id", (c) => `<b>${esc(c.id)}</b>`], ["Status", (c) => `<span class="st-${c.status}">${c.status}</span>`],
    ["What", (c) => `${esc(c.kind)} · ${c.target === "area" ? "area" : c.target === "rules" ? `rules on ${Object.keys(c.diversion || {}).length} roads: ${esc([...new Set(Object.values(c.diversion || {}).flatMap((r) => [r.access, r.direction, r.speed_kmh && r.speed_kmh + " km/h"]).filter(Boolean))].join(", "))}` : c.target === "lanes" ? "lane " + esc(c.lane_ids.join(",")) : c.slot_ids.length + " slots"}${c.reason ? "<br><span class=muted>" + esc(c.reason) + "</span>" : ""}`],
    ["Window", (c) => `${c.mode === "permanent" ? "permanent" : (c.start ? esc(c.start.slice(5, 16).replace("T", " ")) : "now") + " → " + esc((c.end || "").slice(5, 16).replace("T", " "))}`],
    ["", (c) => (c.status === "active" || c.status === "scheduled" ? `<button data-op="reopen" data-id="${c.id}">Reopen</button><button data-op="extend" data-id="${c.id}">+1 h</button>` : "") + `<button data-op="del" data-id="${c.id}">✕</button>`]],
  list, (c) => zoomToClosure(c));
  $$("button[data-op]", t).forEach((b) => b.addEventListener("click", async () => {
    const id = b.dataset.id, c = list.find((x) => x.id === id);
    if (b.dataset.op === "reopen") { const r = await POST(`/ops/closures/${id}/reopen`); toast(`Reopened ${id}: ${r.applied.restored.length} cars restored to their slots`); }
    else if (b.dataset.op === "extend") { const e = new Date((c.end || clock) + "Z"); e.setUTCHours(e.getUTCHours() + 1); await PATCH(`/ops/closures/${id}`, { end: e.toISOString().slice(0, 19), mode: "temporary" }); toast(`${id} extended`); }
    else if (confirm(`Delete closure ${id} from the overlay (audit keeps a record)?`)) await DEL(`/ops/closures/${id}`);
    refreshOverlay(); pollStatus();
  }));
  put("#closureList", t);
}
function zoomToClosure(c) {
  if (c.geometry) map.fitBounds(L.geoJSON(c.geometry).getBounds(), { maxZoom: 19 });
  else if (c.slot_ids?.length) { const i = S.idx.get(c.slot_ids[0]); if (i != null) map.fitBounds(S.layers[i].getBounds(), { maxZoom: 19 }); }
  else if (c.lane_ids?.length) { const p = lanes.get(c.lane_ids[0]); if (p) map.fitBounds(p[0].getBounds(), { maxZoom: 19 }); }
}

// ============================================================================ lanes and routes
let selLane = null;
async function selectLane(lid) {
  selLane = lid; highlightLane(lid);
  const d = await GET(`/ops/lanes?ids=${encodeURIComponent(lid)}`);
  const l = d.lanes[0] || {};
  const r = l.rule || {};
  $("#laneInfo").innerHTML = `<b>${esc(lid)}</b> · as built <b>${esc(l.as_built)}</b> · ${fmtM(l.length_m)} · ${l.segments} segments`;
  $("#laneForm").hidden = false;
  $("#lDir").value = r.direction || "as_built"; $("#lSpeed").value = r.speed_kmh || ""; $("#lAccess").value = r.access || "all";
  put("#laneOut", "");
}
function showRuleResult(d) {
  const v = d.validation;
  put("#laneOut", `<div class="card">Rule: ${esc(JSON.stringify(d.rule || "cleared"))}<br><span class="${v.ok ? "ok" : "bad"}">${v.ok ? "network still connected" : v.problems.map(esc).join("<br>")}</span>${d.applied?.moves?.length ? `<br>${d.applied.moves.length} cars moved` : ""}</div>`);
  refreshOverlay();
}
function renderRules(ov) {
  const rows = Object.entries(ov.lane_rules || {}).map(([k, v]) => ({ lane: k, ...v }));
  put("#ruleList", rows.length ? table([["Lane", "lane"], ["Direction", "direction"], ["Speed", "speed_kmh"], ["Access", "access"]], rows, (r) => { selectLane(r.lane); const p = lanes.get(r.lane); if (p) map.fitBounds(p[0].getBounds(), { maxZoom: 19 }); }) : '<div class="sub">None: every lane as built.</div>');
}
async function routeTest() {
  routeGroup.clearLayers();
  const q = new URLSearchParams({ from: $("#rFrom").value, to: $("#rTo").value, via: $("#rVia").value, cls: $("#rCls").value, ignore_rules: $("#rIgnore").checked });
  const d = await GET("/ops/route?" + q);
  if (!d.ok) { put("#routeOut", `<b class="bad">${esc(d.reason)}</b>${d.leg ? ` (leg ${d.leg}: ${esc(d.leg_from)} → ${esc(d.leg_to)})` : ""}`); return; }
  const pl = L.polyline(d.path.map(ll), { color: "#2ec4b6", weight: 5, opacity: 0.9 }).addTo(routeGroup);
  map.fitBounds(pl.getBounds(), { maxZoom: 19 });
  put("#routeOut", `${fmtM(d.metres)} · ${fmtS(d.seconds)}${d.detour_m ? ` · <b class="warn">detour +${fmtM(d.detour_m)}</b> vs no rules` : ""}
    ${d.legs?.length > 1 ? "<br>" + d.legs.map((lg, i) => `leg ${i + 1}: ${esc(lg.frm)} → ${esc(lg.to)} ${fmtM(lg.metres)}`).join("<br>") : ""}<br><span class="muted">lanes: ${d.lanes.map(esc).join(" → ")}</span>`);
  post3d({ type: "fly", ...enuOf(d.path[Math.floor(d.path.length / 2)]), dist: Math.min(900, Math.max(150, d.metres * 0.6)) });
}
async function netCheck() {
  issueGroup.clearLayers();
  const v = await GET("/ops/network/validate");
  for (const p of v.one_way_traps) issueGroup.addLayer(L.circleMarker(ll(p), { radius: 8, color: "#f85149" }).bindTooltip("one-way dead end"));
  restyleIds(v.slots_cut_off);
  put("#netOut", `<div class="card"><b class="${v.ok ? "ok" : "bad"}">${v.ok ? "All connected" : "Problems"}</b><br>${v.problems.map(esc).join("<br>")}
    <div class="kv"><span>Usable slots</span><span>${v.usable_slots}</span><span>Slots cut off</span><span>${v.slots_cut_off_count}</span>
    <span>Trucks</span><span>${Object.entries(v.trucks).map(([b, t]) => `${b} ${t.in_ok && t.out_ok ? "✓" : "✗"}`).join(" · ")}</span>
    <span>Cars → bays</span><span>${Object.entries(v.car_bays).map(([b, ok]) => `${b} ${ok ? "✓" : "✗"}`).join(" · ")}</span>
    <span>Graph</span><span>${v.nodes} nodes, ${v.weak_components} pieces, largest strongly connected ${v.largest_strong_component_nodes}</span></div></div>`);
}

// ============================================================================ GIS layout editor (draft of the annotation file)
const editor = { on: false, fc: null, group: null, byUid: new Map(), sel: null, undo: [], redo: [], uid: 0, tool: null, dirty: false };
function edFeatureLayer(f) {
  const k = f.properties.kind;
  const style = { slot: { color: "#9ad1ff", weight: 0.7, fillOpacity: 0.2 }, lane: { color: "#7fd3ff", weight: 3 }, parking_zone: { color: "#fff", weight: 1, fillOpacity: 0.03 },
    obstruction: { color: "#ff6a6a", weight: 1, fillOpacity: 0.2 }, yard_boundary: { color: "#ffcc00", weight: 2, fill: false }, truck_loading_area: { color: "#ffb340", weight: 2, fillOpacity: 0.2 } }[k] || { color: "#ddd", weight: 1 };
  let lyr;
  if (f.geometry.type === "Point") lyr = L.circleMarker(ll(f.geometry.coordinates), { radius: 7, color: "#ff7f0e", fillOpacity: 0.8, pmIgnore: false });
  else lyr = L.geoJSON(f, { style, renderer: k === "slot" ? canvas : undefined, pmIgnore: false }).getLayers()[0];
  lyr._uid = f._uid; lyr.on("click", (e) => { L.DomEvent.stop(e); edSelect(f._uid); });
  return lyr;
}
function edRender() {
  if (editor.group) map.removeLayer(editor.group);
  editor.group = L.featureGroup().addTo(map); editor.byUid.clear();
  for (const f of editor.fc.features) { const l = edFeatureLayer(f); editor.byUid.set(f._uid, { f, l }); editor.group.addLayer(l); }
}
function edSetDirty(v = true) { editor.dirty = v; $("#edDirty").textContent = v ? `unsaved draft · ${editor.undo.length} change(s)` : "draft = saved layout"; }
async function edLoad(fc) {
  if (editor.dirty && !fc && !confirm("Discard the unsaved draft and reload?")) return;
  toast("Loading layout…");
  editor.fc = fc || await GET("/ops/layout");
  for (const f of editor.fc.features) f._uid = ++editor.uid;
  editor.on = true; editor.undo = []; editor.redo = []; editor.sel = null;
  map.removeLayer(liveGroup); map.removeLayer(staticGroup); map.removeLayer(overlayGroup);
  map.pm.setGlobalOptions({ snappable: true, snapDistance: 15, allowSelfIntersection: false });
  edRender(); $("#edTools").hidden = false; edSetDirty(!!fc); put("#edSel", "Click a feature to select it.");
}
function edExit() {
  if (!editor.on) return;
  if (editor.group) map.removeLayer(editor.group);
  editor.on = false; liveGroup.addTo(map); staticGroup.addTo(map); overlayGroup.addTo(map);
}
function edCommand(label, doFn, undoFn) { doFn(); editor.undo.push({ label, doFn, undoFn }); editor.redo = []; edSetDirty(); }
function edUndo() { const c = editor.undo.pop(); if (!c) return toast("Nothing to undo"); c.undoFn(); editor.redo.push(c); edSetDirty(); toast("Undone: " + c.label); }
function edRedo() { const c = editor.redo.pop(); if (!c) return toast("Nothing to redo"); c.doFn(); editor.undo.push(c); edSetDirty(); toast("Redone: " + c.label); }
function edAdd(fs) { for (const f of fs) { if (!f._uid) f._uid = ++editor.uid; editor.fc.features.push(f); const l = edFeatureLayer(f); editor.byUid.set(f._uid, { f, l }); editor.group.addLayer(l); } }
function edRemove(uids) {
  const set = new Set(uids); editor.fc.features = editor.fc.features.filter((f) => !set.has(f._uid));
  for (const u of uids) { const e = editor.byUid.get(u); if (e) { editor.group.removeLayer(e.l); editor.byUid.delete(u); } }
  if (editor.sel && set.has(editor.sel)) { editor.sel = null; put("#edSel", "Nothing selected."); }
}
function edSetGeom(uid, geom) {
  const e = editor.byUid.get(uid); if (!e) return;
  e.f.geometry = geom; editor.group.removeLayer(e.l); e.l = edFeatureLayer(e.f); editor.group.addLayer(e.l);
  if (editor.sel === uid) edSelect(uid);
}
const PROPS = { slot: ["slot_id", "zone_id", "slot_type", "category"], lane: ["lane_id", "direction", "speed_kmh", "width_m"], parking_zone: ["zone_id", "zone_name", "capacity", "slot_type"],
  obl_bay: ["bay_id"], entry_gate: ["gate_id", "gate_use"], exit_gate: ["gate_id", "gate_use"], obstruction: ["name"], yard_boundary: [], truck_loading_area: ["area_id"] };
function edSelect(uid) {
  const prev = editor.sel && editor.byUid.get(editor.sel);
  if (prev && prev.l.pm) { try { prev.l.pm.disable(); prev.l.pm.disableLayerDrag?.(); prev.l.pm.disableRotate?.(); } catch (_) { /* ignore */ } }
  editor.sel = uid; const e = editor.byUid.get(uid); if (!e) return;
  const f = e.f, k = f.properties.kind, keys = PROPS[k] || [];
  const el = document.createElement("div");
  el.innerHTML = `<div class="card"><b>${esc(k)}</b> ${esc(f.properties.slot_id || f.properties.lane_id || f.properties.zone_id || f.properties.bay_id || f.properties.gate_id || "")}
    <div class="grid2">${keys.map((p) => `<label>${p}<input data-p="${p}" value="${esc(f.properties[p] ?? "")}"></label>`).join("")}</div>
    <div class="row wrap"><button data-a="props">Save properties</button><button data-a="vert">Edit vertices</button><button data-a="drag">Move</button>
    <button data-a="rot">Rotate</button><button data-a="dup">Duplicate</button><button data-a="del" class="danger">Delete</button></div>
    <div class="sub">Finish a shape edit by clicking “Done” (or another feature).</div><button data-a="done">Done</button></div>`;
  const geomBefore = () => JSON.parse(JSON.stringify(f.geometry));
  let before = null;
  const finish = () => {
    if (!before) return;
    const after = e.l.toGeoJSON().geometry; const b = before; before = null;
    try { e.l.pm.disable(); e.l.pm.disableLayerDrag?.(); e.l.pm.disableRotate?.(); } catch (_) { /* ignore */ }
    if (JSON.stringify(after) !== JSON.stringify(b)) edCommand(`edit ${k}`, () => edSetGeom(uid, after), () => edSetGeom(uid, b));
  };
  el.addEventListener("click", (ev) => {
    const a = ev.target.dataset.a; if (!a) return;
    if (a === "props") {
      const old = { ...f.properties }, nw = { ...f.properties, edited: true, source: "user" };
      $$("input[data-p]", el).forEach((i) => { const v = i.value.trim(); nw[i.dataset.p] = v === "" ? undefined : (["speed_kmh", "width_m", "capacity"].includes(i.dataset.p) ? +v : v); });
      edCommand(`properties of ${k}`, () => { f.properties = { ...nw }; }, () => { f.properties = { ...old }; });
    } else if (a === "vert") { before = geomBefore(); e.l.pm.enable({ snappable: true, snapDistance: 15 }); }
    else if (a === "drag") { before = geomBefore(); e.l.pm.enableLayerDrag(); }
    else if (a === "rot") { before = geomBefore(); e.l.pm.enableRotate(); }
    else if (a === "done") finish();
    else if (a === "dup") {
      const g = JSON.parse(JSON.stringify(f));
      g._uid = ++editor.uid; delete g.properties.fid;
      if (g.properties.slot_id) g.properties.slot_id += "-copy"; if (g.properties.lane_id) g.properties.lane_id += "-copy";
      const shift = (c) => (typeof c[0] === "number" ? [c[0] + 0.00003, c[1]] : c.map(shift)); g.geometry.coordinates = shift(g.geometry.coordinates);
      edCommand(`duplicate ${k}`, () => edAdd([g]), () => edRemove([g._uid]));
    } else if (a === "del") { const keep = f; edCommand(`delete ${k}`, () => edRemove([uid]), () => edAdd([keep])); }
  });
  put("#edSel", el);
}
function edStartDraw(tool) {
  editor.tool = tool;
  const shape = { slot: "Rectangle", lot: "Polygon", lane: "Line", obstruction: "Polygon", boundary: "Polygon", crop: "Polygon", truck_loading_area: "Polygon",
    entry_gate: "CircleMarker", exit_gate: "CircleMarker", obl_bay: "CircleMarker" }[tool];
  map.pm.enableDraw(shape, { snappable: true, snapDistance: 15, finishOn: shape === "Line" ? "dblclick" : null });
  toast(shape === "Line" ? "Click waypoints; double-click to finish the route" : `Draw the ${tool.replace("_", " ")}`);
}
let nextLane = 1;
async function onPmCreate(e) {
  const geom = e.layer.toGeoJSON().geometry; map.removeLayer(e.layer);
  if (!editor.on) {                                  // closure zone drawn from the Closures tab
    if (mode === "drawZone") { drawnZone = L.geoJSON(geom, { style: { color: "#f85149", weight: 2, fillOpacity: 0.2 } }).addTo(map); pending = { geometry: geom }; setMode(null); openClosureForm(); }
    return;
  }
  const t = editor.tool; editor.tool = null;
  const now = new Date().toISOString().slice(0, 19);
  const mk = (kind, props) => ({ type: "Feature", geometry: geom, properties: { kind, edited: true, source: "user:editor", fid: `${kind}:${now}:${editor.uid + 1}`, ...props } });
  if (t === "slot") {
    const zone = $("#dZone").value || "ZU";
    let k = 1; const ids = new Set(editor.fc.features.map((f) => f.properties.slot_id)); while (ids.has(`${zone}-M${String(k).padStart(3, "0")}`)) k++;
    const f = mk("slot", { slot_id: `${zone}-M${String(k).padStart(3, "0")}`, zone_id: zone, slot_type: $("#dType").value, confidence_status: "manual" });
    f._uid = ++editor.uid; edCommand("add slot", () => edAdd([f]), () => edRemove([f._uid])); edSelect(f._uid);
  } else if (t === "lot") {
    const d = await POST("/ops/layout/new_lot", { zone: { type: "Feature", geometry: geom, properties: {} }, zone_id: $("#dZone").value || null, slot_type: $("#dType").value, capacity: $("#dCap").value ? +$("#dCap").value : null });
    const fs = [d.zone, ...d.slots, ...d.aisles]; fs.forEach((f) => (f._uid = ++editor.uid));
    edCommand(`add lot ${d.zone_id}`, () => edAdd(fs), () => edRemove(fs.map((f) => f._uid)));
    toast(`Lot ${d.zone_id}: ${d.slots.length} slots, ${d.aisles.length} aisles generated${d.info?.warning ? " · " + d.info.warning : ""}`, !!d.info?.warning, 8000);
  } else if (t === "lane") {
    const ids = new Set(editor.fc.features.map((f) => f.properties.lane_id)); while (ids.has(`U${String(nextLane).padStart(3, "0")}`)) nextLane++;
    const f = mk("lane", { lane_id: `U${String(nextLane).padStart(3, "0")}`, direction: $("#dDir").value, speed_kmh: +$("#dSpeed").value || 15, width_m: 6 });
    f._uid = ++editor.uid; edCommand("add route", () => edAdd([f]), () => edRemove([f._uid])); edSelect(f._uid);
  } else if (t === "crop") {
    const d = await POST("/ops/layout/crop", { fc: edPayload(), polygon: geom });
    const before = editor.fc;
    const after = d.fc; after.features.forEach((f) => (f._uid = ++editor.uid));
    edCommand("crop plant", () => { editor.fc = after; edRender(); }, () => { editor.fc = before; edRender(); });
    toast(`Cropped: dropped ${JSON.stringify(d.dropped)}`);
  } else if (t) {
    const kind = t === "boundary" ? "yard_boundary" : t;
    const props = kind === "obl_bay" ? { bay_id: `B${editor.fc.features.filter((f) => f.properties.kind === "obl_bay").length + 1}` } : kind.endsWith("_gate") ? { gate_id: kind === "entry_gate" ? "G1" : "G2" } : {};
    if (kind.endsWith("_gate") || kind === "yard_boundary") {
      const old = editor.fc.features.filter((f) => f.properties.kind === kind);
      if (old.length && confirm(`Replace the existing ${kind.replace("_", " ")}?`)) {
        const f = mk(kind, { ...old[0].properties, ...props, edited: true }); f._uid = ++editor.uid;
        edCommand(`replace ${kind}`, () => { edRemove(old.map((o) => o._uid)); edAdd([f]); }, () => { edRemove([f._uid]); edAdd(old); });
        return;
      }
    }
    const f = mk(kind, props); f._uid = ++editor.uid; edCommand(`add ${kind}`, () => edAdd([f]), () => edRemove([f._uid])); edSelect(f._uid);
  }
}
function edPayload() { return { ...editor.fc, features: editor.fc.features.map(({ _uid, ...f }) => f) }; }
async function edValidate() {
  const v = await POST("/ops/layout/validate", { fc: edPayload() });
  issueGroup.clearLayers();
  for (const i of v.issues) if (i.lonlat) issueGroup.addLayer(L.circleMarker(ll(i.lonlat), { radius: 6, color: i.severity === "error" ? "#f85149" : "#e3b341", weight: 2 }).bindTooltip(i.text));
  const el = document.createElement("div");
  el.innerHTML = `<div class="card"><b class="${v.ok ? "ok" : "bad"}">${v.ok ? "No blocking errors" : v.errors + " errors"}</b> · ${v.warnings} warnings · ${v.overlapping_slot_pairs} overlapping slot pairs · ${v.lane_islands.length} lane islands</div>`;
  el.appendChild(table([["", (i) => `<span class="${i.severity === "error" ? "bad" : "warn"}">●</span>`], ["Check", "kind"], ["Issue", "text"]],
    v.issues.slice().sort((a, b) => (a.severity === "error" ? -1 : 1) - (b.severity === "error" ? -1 : 1)).slice(0, 300), (i) => i.lonlat && map.setView(ll(i.lonlat), 20)));
  put("#edOut", el);
  return v;
}
async function edSave() {
  const v = await edValidate();
  const label = prompt(`Save the draft as the plant layout (${v.errors} errors, ${v.warnings} warnings). Describe the change:`, editor.undo.map((c) => c.label).slice(-3).join(", "));
  if (label === null) return;
  const allow = v.errors > 0 && confirm(`The draft has ${v.errors} blocking errors. Save anyway (manual override, audited)?`);
  if (v.errors > 0 && !allow) return;
  const d = await PUT("/ops/layout", { fc: edPayload(), label, allow_errors: allow });
  edSetDirty(false); editor.undo = [];
  put("#edOut", `<div class="card ok">Saved. Added ${esc(JSON.stringify(d.diff.added))}, removed ${esc(JSON.stringify(d.diff.removed))}, changed ${esc(JSON.stringify(d.diff.changed))}. Publish to rebuild the twin.</div>`);
}
async function edPublish() {
  if (editor.dirty) return toast("Save the draft first", true);
  if (!confirm("Rebuild the twin from the saved layout? Cars whose slot disappeared are moved to their next-best slot.")) return;
  toast("Publishing… (rebuilding the yard model)", false, 15000);
  const d = await POST("/ops/layout/publish");
  put("#edOut", `<div class="card"><b>Published</b> in ${d.rebuild_s} s: ${d.slots} slots (${d.usable} usable), ${d.kept_in_slot} cars kept their slot, ${d.reallocated_count} moved, ${d.unplaced.length} without a slot. 3D markings ${esc(d.markings_3d)}.</div>`);
}
async function edDiff() {
  const d = await POST("/ops/layout/diff", { fc: edPayload() });
  put("#edOut", `<div class="card">Added ${esc(JSON.stringify(d.added))}<br>Removed ${esc(JSON.stringify(d.removed))}<br>Changed ${esc(JSON.stringify(d.changed))}</div>`);
}
async function edImport(file) {
  const doc = JSON.parse(await file.text());
  if (!confirm(`Import ${file.name}? It replaces the saved layout${doc.overlay ? " and the runtime overlay" : ""} (the previous versions are kept).`)) return;
  const d = await POST("/ops/layout/import", { bundle: doc, publish: confirm("Publish to the twin right away?") });
  toast("Imported"); put("#edOut", `<pre>${esc(JSON.stringify(d, null, 1).slice(0, 1500))}</pre>`);
  editor.dirty = false; edLoad(); refreshOverlay();
}
async function edHistory() {
  const d = await GET("/ops/layout/history");
  put("#edHistOut", d.versions.length ? table([["Saved version", "name"], ["Size", (r) => (r.bytes / 1e6).toFixed(1) + " MB"], ["", () => "<button>Load into draft</button>"]], d.versions,
    async (r) => { if (!confirm(`Load version ${r.name} into the draft?`)) return; edLoad(await GET(`/ops/layout/history/${r.name}`)); }) : '<div class="sub">No earlier versions.</div>');
}

// ============================================================================ vehicles
let catalog = null;
async function loadCatalog() {
  catalog = await GET("/catalog");
  const models = catalog.models.map((m) => m.model);
  $("#vSearch [name=model]").innerHTML = '<option value="">any model</option>' + models.map((m) => `<option>${esc(m)}</option>`).join("");
  const f = $("#vAdd");
  f.model.innerHTML = models.map((m) => `<option>${esc(m)}</option>`).join("");
  const fill = () => {
    const vs = catalog.variants.filter((v) => v.model === f.model.value);
    f.variant.innerHTML = vs.map((v) => `<option>${esc(v.variant)}</option>`).join("");
    fillCol();
  };
  const fillCol = () => {
    const trim = (catalog.variants.find((v) => v.model === f.model.value && v.variant === f.variant.value) || {}).trim;
    const cs = catalog.colours.filter((c) => c.model === f.model.value && (!trim || !c.trims || String(c.trims).split(/[;,|]/).map((s) => s.trim()).includes(trim)));
    f.colour.innerHTML = cs.map((c) => `<option value="${esc(c.colour)}${c.tone === "dual" ? " dual-tone" : ""}">${esc(c.colour)}${c.tone === "dual" ? " (dual-tone)" : ""}</option>`).join("");
  };
  f.model.addEventListener("change", fill); f.variant.addEventListener("change", fillCol); fill();
}
async function searchVehicles(ev) {
  ev?.preventDefault();
  const fd = new FormData($("#vSearch")); const q = new URLSearchParams();
  for (const [k, v] of fd) if (v) q.set(k, v);
  if (fd.get("status")?.includes("LOADED")) q.set("include_gone", "true");
  q.set("limit", "200");
  const d = await GET("/ops/vehicles?" + q);
  $("#vFacets").textContent = `${d.total} vehicles · ` + Object.entries(d.facets.model || {}).map(([k, v]) => `${k} ${v}`).join(" · ");
  put("#vResults", table([["VIN", (r) => `<span class="mono">${esc(r.vin)}</span> <button data-copy="${esc(r.vin)}" title="Copy">📋</button>`], ["Model", (r) => `${esc(r.model)} <span class=muted>${esc(r.variant)}</span>`], ["Colour", "colour"], ["Status", "status"], ["Slot", "slot_id"], ["Days", "age_days"]], d.vehicles, (r) => showVehicle(r.vin)));
}
async function showVehicle(vin) {
  const v = await GET(`/ops/vehicles/${vin}`);
  if (v.lonlat) { reveal(ll(v.lonlat)); const old = [...S.hi]; S.hi = new Set(v.slot_id ? [v.slot_id] : []); restyleIds([...old, ...S.hi]); }
  post3d({ type: "select", vin }); if (curTab !== "drive") openAcc("vehicles", false);   // stay on Simulate while choosing a car there
  selectCar({ vin: v.vin, model: v.model, colour: v.colour, slot_id: v.slot_id, lonlat: v.lonlat });
  const el = document.createElement("div");
  el.className = "card";
  el.innerHTML = `<b class="mono">${esc(v.vin)}</b> <button data-copy="${esc(v.vin)}" title="Copy the VIN">📋</button> · ${esc(v.brand)} ${esc(v.model)} ${esc(v.variant)}
    <div class="kv"><span>Colour</span><span>${esc(v.colour)}</span><span>Status</span><span>${esc(v.status)} ${v.live_status && v.live_status !== v.status ? "(" + esc(v.live_status) + ")" : ""}</span>
    <span>Slot</span><span>${esc(v.slot_id || "—")} ${v.zone_id ? "· " + esc(v.zone_id) : ""}</span><span>Preferred</span><span>${esc(v.preferred_slot || "—")}</span>
    <span>Truck</span><span>${esc(v.truck_id || "—")}</span><span>In yard</span><span>${v.age_days} days (since ${esc(v.entry_ts?.replace("T", " "))})</span>
    <span>Category</span><span>${esc(v.category || "general")}</span><span>3D model</span><span>${v.asset ? `<a href="${v.asset.url}" target="_blank">${esc(v.asset.asset_id)}</a> (${esc(v.asset.scope)})` : "catalogue default"}</span>
    ${v.defect ? `<span>Defect</span><span class="bad">${esc(v.defect)}</span>` : ""}${v.notes ? `<span>Notes</span><span>${esc(v.notes)}</span>` : ""}</div>
    ${B.sel && v.status === "PARKED" && !v.truck_id ? `<div class="row"><button data-a="totruck" class="primary big">＋ Add to truck ${esc(B.sel)}</button></div>` : ""}
    <div class="row wrap"><button data-a="assign">Move to slot…</button><button data-a="pref">Preferred slot…</button><button data-a="route">Route to exit</button>
    <button data-a="out">Retrieve out</button><button data-a="edit">Edit</button><button data-a="del" class="danger">Remove</button>
    <label class="btn">Upload 3D model<input type="file" accept=".glb,.gltf" data-a="glb" hidden></label><button data-a="hist">History</button></div>
    <h2>Next-best slots</h2><div class="recs"></div><div class="more"></div>`;
  const recs = $(".recs", el);
  if (v.recommendations?.length) recs.appendChild(table([["Slot", "slot_id"], ["Zone", "zone_id"], ["Type", (r) => r.slot_type + (r.fallback ? " ⤴" : "")], ["Score", "score"], ["To bays", (r) => fmtM(r.dist_to_obl_m)], ["", () => "<button>Move here</button>"]],
    v.recommendations, async (r) => { await moveVehicle(vin, r.slot_id); }));
  else recs.innerHTML = '<div class="sub">—</div>';
  el.addEventListener("click", async (ev) => {
    const a = ev.target.dataset.a; if (!a || a === "glb") return;
    if (a === "totruck") { await B.addCar({ vin }); showVehicle(vin); }
    else if (a === "assign") setMode("pickSlotFor", (sid) => moveVehicle(vin, sid));
    else if (a === "pref") setMode("pickSlotFor", async (sid) => { const d = await POST(`/ops/vehicles/${vin}/preferred`, { slot_id: sid }); toast(d.note || `Preferred slot ${sid} set`); showVehicle(vin); });
    else if (a === "route" || a === "out") {
      const d = await POST(`/ops/vehicles/${vin}/retrieve`, { to: "exit", execute: a === "out" && confirm(`Take ${vin} out of the yard (ledger debit)?`) });
      routeGroup.clearLayers(); if (d.path) routeGroup.addLayer(L.polyline(d.path.map(ll), { color: "#2ec4b6", weight: 5 }));
      toast(`${fmtM(d.route_m)} · ${fmtS(d.route_s)}${d.blocking_cars_in.length ? ` · ${d.blocking_cars_in.length} cars to move first` : ""}${d.result ? " · taken out" : ""}`);
      if (d.result) { put("#vDetail", ""); searchVehicles(); }
    } else if (a === "edit") {
      const brand = prompt("Brand", v.brand); if (brand === null) return;
      const colour = prompt("Colour (catalogue paint name)", v.colour); if (colour === null) return;
      const category = prompt("Category (empty = general)", v.category || ""); if (category === null) return;
      const notes = prompt("Notes", v.notes || ""); if (notes === null) return;
      await PATCH(`/ops/vehicles/${vin}`, { brand, colour: colour !== v.colour ? colour : undefined, category, notes }); toast("Saved"); showVehicle(vin);
    } else if (a === "del") {
      const reason = prompt(`Remove ${vin} from the yard (ledger debit). Reason:`, "removed by operator"); if (!reason) return;
      await DEL(`/ops/vehicles/${vin}?reason=${encodeURIComponent(reason)}`); toast(`${vin} removed`); put("#vDetail", ""); searchVehicles();
    } else if (a === "hist") {
      const h = await GET(`/ops/vehicles/${vin}/history`);
      const m = $(".more", el); m.innerHTML = "<h2>Ledger</h2>";
      m.appendChild(table([["When", "ts"], ["Txn", "txn"], ["Bal", "balance_after"], ["Reason", "reason"], ["By", "user"]], h.ledger));
      m.insertAdjacentHTML("beforeend", "<h2>Moves</h2>"); m.appendChild(table([["When", "created_ts"], ["Kind", "kind"], ["From", "from_slot"], ["To", "to_slot"], ["Driver", "driver_id"], ["Status", "status"]], h.moves));
      m.insertAdjacentHTML("beforeend", "<h2>Events</h2>"); m.appendChild(table([["When", "ts"], ["Event", "event_type"], ["Source", "source"], ["Slot", "slot_id"]], h.events.slice(0, 50)));
    }
  });
  $('input[data-a="glb"]', el).addEventListener("change", async (ev) => {
    const f = ev.target.files[0]; if (!f) return;
    const scope = confirm(`Use ${f.name} for every ${v.model} ${v.variant}? (Cancel = this VIN only)`) ? "variant" : "vin";
    const target = scope === "vin" ? vin : `${v.model}|${v.variant}`;
    const d = await api("POST", `/ops/assets?scope=${scope}&target=${encodeURIComponent(target)}&filename=${encodeURIComponent(f.name)}`, undefined, await f.arrayBuffer());
    toast(`3D model ${d.asset_id} assigned to ${scope} ${d.target}`); showVehicle(vin);
  });
  put("#vDetail", el);
}
async function moveVehicle(vin, sid) {
  let force = false;
  try { await POST(`/ops/vehicles/${vin}/assign`, { slot_id: sid }); }
  catch (e) { if (/force/.test(e.message) && confirm(`${e.message}\n\nOverride?`)) { force = true; await POST(`/ops/vehicles/${vin}/assign`, { slot_id: sid, force: true }); } else return; }
  toast(`${vin} → ${sid}${force ? " (override)" : ""}`); showVehicle(vin);
}
async function addVehicle(ev) {
  ev.preventDefault();
  const f = $("#vAdd"), body = Object.fromEntries(new FormData(f));
  body.drive = f.drive.checked; if (!body.slot_id) delete body.slot_id;
  if (body.colour.endsWith(" dual-tone")) { body.colour = body.colour.replace(" dual-tone", ""); body.tone = "dual"; }
  const d = await POST("/ops/vehicles", body);
  put("#vAddOut", `Added <b>${esc(d.vin)}</b> → ${esc(d.slot_id || "no slot")} (${esc(d.status)})`);
  f.vin.value = "auto"; showVehicle(d.vin);
}

// ============================================================================ loading
let affSettings = null;
function parseLines(txt) {
  return txt.split("\n").map((s) => s.trim()).filter(Boolean).map((line) => {
    const parts = line.split(/\s+/); const qty = +parts.pop(); const model = parts.shift();
    const rest = parts.join(" ");
    const out = { model, qty };
    if (rest && catalog) {
      const vs = catalog.variants.filter((v) => v.model === model).map((v) => v.variant).sort((a, b) => b.length - a.length);
      const v = vs.find((x) => rest.startsWith(x)); if (v) { out.variant = v; const c = rest.slice(v.length).trim(); if (c) out.colour = c; } else out.colour = rest;
    }
    return out;
  });
}
async function planTruck() {
  const body = { n_cars: +$("#nCars").value, capacity: +$("#tCap").value, bay: $("#tBay").value || undefined, eta: fromLocal($("#tEta").value) || undefined,
    truck_id: $("#tId").value || undefined, carrier: $("#tCarrier").value || undefined, dispatch: $("#tDispatch").checked };
  const lines = parseLines($("#tLines").value); if (lines.length) body.lines = lines;
  const t = await POST("/ops/trucks/plan", body);
  toast(`${t.truck_id}: ${t.planned} cars planned at bay ${t.bay}`); B.select(t.truck_id);
}
function showTabVehicle(vin) { showTab("vehicles"); showVehicle(vin); }
async function loadAffinity() {
  affSettings = await GET("/ops/affinity/settings");
  $("#affWeights").innerHTML = affSettings.terms.map((k) => `<label>${k}<input type="number" step="0.05" min="0" data-w="${k}" value="${affSettings.weights[k]}"></label>`).join("");
  $("#affNew").value = affSettings.new_model_months;
}
async function saveAffinity() {
  const weights = Object.fromEntries($$("[data-w]").map((i) => [i.dataset.w, +i.value]));
  affSettings = await PUT("/ops/affinity/settings", { weights, new_model_months: +$("#affNew").value }); toast("Affinity weights saved for this session");
}
async function rankAffinity() {
  const weights = Object.fromEntries($$("[data-w]").map((i) => [i.dataset.w, +i.value]));
  const d = await POST("/ops/affinity/rank", { bay: $("#affBay").value, weights, limit: 40 });
  const el = document.createElement("div"); el.innerHTML = `<div class="sub">${d.candidates} loadable cars for bay ${esc(d.bay)}</div>`;
  el.appendChild(table([["#", "rank"], ["VIN", "vin"], ["Model", (r) => `${esc(r.model)} <span class=muted>${esc(r.variant)}</span>`], ["Slot", "slot_id"], ["Score", "affinity"],
    ["dist", (r) => r.terms.distance], ["dem", (r) => r.terms.demand], ["new", (r) => r.terms.newness], ["ord", (r) => r.terms.orders], ["age", (r) => r.terms.age], ["blk", (r) => r.terms.blocking]], d.ranked, (r) => showTabVehicle(r.vin)));
  put("#affOut", el);
}
async function addOrder() {
  const lines = parseLines($("#oLines").value); if (!lines.length) return toast("Enter order lines", true);
  const d = await POST("/ops/orders", { dealer: $("#oDealer").value, priority: +$("#oPrio").value, due_ts: fromLocal($("#oDue").value), lines });
  toast(`Order ${d.order_id} (${d.lines} lines) added: affinity now favours matching cars`); listOrders();
}
async function listOrders() {
  const d = await GET("/ops/orders");
  put("#oOut", table([["Order", (r) => `${esc(r.order_id)}/${r.line_no}`], ["Dealer", "dealer"], ["Spec", (r) => `${esc(r.model)} ${esc(r.variant || "")} ${esc(r.colour || "")}`], ["Qty", (r) => `${r.allocated}/${r.qty}`], ["Prio", "priority"], ["Due", (r) => esc((r.due_ts || "").replace("T", " "))]], d.orders));
}

// ============================================================================ drivers
async function renderDrivers() {
  const d = await GET("/ops/drivers");
  const c = d.capacity;
  $("#drvCap").innerHTML = `<div class="card"><div class="kv">
    <span>Outbound</span><span><b>${c.outbound.free}</b> free · ${c.outbound.available} available · ${c.outbound.busy} busy · ${c.outbound.off} off${c.outbound.sim_busy != null ? ` · twin busy ${c.outbound.sim_busy}, queue ${c.outbound.sim_queue}` : ""}</span>
    <span>Inbound</span><span><b>${c.inbound.free}</b> free · ${c.inbound.available} available · ${c.inbound.busy} busy · ${c.inbound.off} off${c.inbound.sim_busy != null ? ` · twin busy ${c.inbound.sim_busy}, queue ${c.inbound.sim_queue}` : ""}</span>
    <span>Max moves now</span><span><b>${c.max_simultaneous_moves}</b> (loading: ${c.max_simultaneous_loading_moves})</span></div></div>`;
  const t = table([["Driver", "driver_id"], ["Pool", "pool"], ["Status", (r) => `<select data-id="${r.driver_id}">${["available", "busy", "break", "off"].map((s) => `<option ${s === r.status ? "selected" : ""}>${s}</option>`).join("")}</select>`],
    ["Task", "task"], ["Moves", "moves"], ["Distance", (r) => fmtM(r.metres)], ["Util.", (r) => r.utilisation == null ? "—" : `<div class="bar"><i style="width:${Math.round(r.utilisation * 100)}%"></i></div>${Math.round(r.utilisation * 100)}%`]], d.drivers);
  $$("select[data-id]", t).forEach((s) => s.addEventListener("change", async () => { await PUT(`/ops/drivers/${s.dataset.id}`, { status: s.value }); renderDrivers(); }));
  put("#drvTable", t);
}

// ============================================================================ audit
async function scanConflicts() {
  const d = await GET("/ops/conflicts");
  const items = Object.entries(d.items).flatMap(([k, v]) => v.map((x) => ({ type: k, ...x })));
  put("#cfOut", d.ok ? '<div class="ok">No conflicts.</div>' : table([["Type", "type"], ["Conflict", "text"]], items, (r) => { if (r.slot_id) { const i = S.idx.get(r.slot_id); if (i != null) map.fitBounds(S.layers[i].getBounds(), { maxZoom: 20 }); } }));
}
async function activeMoves() {
  const d = await GET("/ops/moves?active=true");
  put("#mvOut", d.moves.length ? table([["VIN", "vin"], ["Kind", "kind"], ["From", "from_slot"], ["To", "to_slot"], ["Driver", "driver_id"], ["Started", "started_ts"]], d.moves) : '<div class="sub">No active moves.</div>');
}
async function auditLog() {
  const d = await GET("/ops/audit?limit=300&action=" + encodeURIComponent($("#auFilter").value));
  put("#auOut", table([["When", (r) => esc(r.ts.replace("T", " "))], ["Twin time", (r) => esc((r.twin_ts || "").slice(5, 16).replace("T", " "))], ["User", (r) => `${esc(r.user)} <span class=muted>${esc(r.role)}</span>`], ["Action", "action"], ["Target", "target"],
    ["Detail", (r) => `<span class="muted">${esc(JSON.stringify(r.detail || "").slice(0, 160))}</span>`]], d.rows));
}

// ============================================================================ accordion sidebar + wiring
const ACC = { closures: "closures", lanes: "lanes", layout: "layout", vehicles: "vehicles", loading: "trucks", trucks: "trucks", drivers: "drivers", audit: "audit", overview: "overview", sim: "sim", drive: "drive" };
// the sidebar shows ONE tab at a time; "more" holds simulation, drivers and the audit log
const TABS = { overview: ["overview"], drive: ["drive"], trucks: ["trucks"], vehicles: ["vehicles"], closures: ["closures"], lanes: ["lanes"], layout: ["layout"], more: ["sim", "drivers", "audit"] };
let curTab = "overview";
function tabOf(acc) { return Object.keys(TABS).find((t) => TABS[t].includes(acc)) || "overview"; }
function accOpen(name) { return $(`#acc-${ACC[name] || name}`)?.open; }
function selectTab(tab) {
  if (tab !== "trucks" && curTab === "trucks") minBoard();
  curTab = tab; document.body.dataset.tab = tab;
  $$("#tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
  for (const [t, accs] of Object.entries(TABS)) for (const a of accs) { const d = $(`#acc-${a}`); if (d && d.open !== (t === tab)) d.open = t === tab; }
  $("#side").scrollTop = 0;
}
function openAcc(name, scroll = true) {
  const acc = ACC[name] || name; const tab = tabOf(acc);
  if (tab !== curTab) selectTab(tab);
  const d = $(`#acc-${acc}`); if (d && scroll && tab === "more") setTimeout(() => d.scrollIntoView({ behavior: "smooth", block: "start" }), 30);
}
const showTab = (name) => openAcc(name);
function onAccToggle(name, open) {
  if (!open) { if (name === "layout") edExit(); return; }
  if (name === "trucks") { renderTrucks(); if (!affSettings) loadAffinity(); }
  if (name === "vehicles" && !$("#vResults").innerHTML) searchVehicles().catch(() => {});
  if (name === "drivers") renderDrivers();
  if (name === "audit") { scanConflicts(); activeMoves(); auditLog(); }
}
function wire() {
  $$("details.acc").forEach((d) => d.addEventListener("toggle", () => onAccToggle(d.id.slice(4), d.open)));
  $$("details.acc > summary").forEach((sm) => sm.addEventListener("click", (e) => e.preventDefault()));   // tabs drive them
  $$("#tabs button").forEach((b) => b.addEventListener("click", () => { selectTab(b.dataset.tab); history.replaceState(null, "", "#" + b.dataset.tab); }));
  $("#role").value = localStorage.getItem("yt.role") || "admin"; $("#user").value = localStorage.getItem("ops.user") || "operator1";
  $("#role").addEventListener("change", () => localStorage.setItem("yt.role", $("#role").value));
  $("#user").addEventListener("change", () => localStorage.setItem("ops.user", $("#user").value));
  $("#modeBtn").addEventListener("click", async () => {
    const to = statusData?.mode === "live" ? "demo" : "live";
    if (!confirm(to === "live" ? "Stop the demo simulation and switch to LIVE operations? Synthetic arrivals and trucks stop; the stock in the yard is kept; only API / sensor input moves cars." : "Switch back to the demo simulation?")) return;
    const d = await POST("/ops/mode", { mode: to }); toast(`Mode: ${d.mode} (${d.vehicles} vehicles kept)`); pollStatus();
  });
  $("#undoBtn").addEventListener("click", async () => { const d = await POST("/ops/overlay/undo"); toast("Undone: " + d.label); refreshOverlay(); });
  $("#redoBtn").addEventListener("click", async () => { const d = await POST("/ops/overlay/redo"); toast("Redone: " + d.label); refreshOverlay(); });
  // closures
  $("#drawZone").addEventListener("click", () => { clearClosureUI(); setMode("drawZone"); map.pm.enableDraw("Polygon", { snappable: true }); toast("Draw the zone; click the first point to close it"); });
  $("#pickSlots").addEventListener("click", () => { if (mode === "pickSlots") { setMode(null); return; } clearClosureUI(); setMode("pickSlots"); toast("Click slots (shift-drag to box-select)"); });
  $("#pickLane").addEventListener("click", () => { clearClosureUI(); setMode("pickLane"); toast("Click a lane"); });
  $("#cPreview").addEventListener("click", previewClosure);
  $("#cApply").addEventListener("click", applyClosure);
  $("#cCancel").addEventListener("click", clearClosureUI);
  $("#cMode").addEventListener("change", () => ($("#cEnd").disabled = $("#cMode").value === "permanent"));
  $("#zoneCapBtn").addEventListener("click", async () => { const d = await PUT(`/ops/zones/${$("#zoneId").value}/capacity`, { capacity: +$("#zoneCap").value }); toast(`${d.zone_id}: capacity ${d.capacity} of ${d.slots} slots`); refreshOverlay(); });
  $("#zoneCapClr").addEventListener("click", async () => { await PUT(`/ops/zones/${$("#zoneId").value}/capacity`, { capacity: null }); toast("Capacity cleared"); refreshOverlay(); });
  $("#slotCatBtn").addEventListener("click", async () => { if (!S.sel.size) return toast("Select slots first", true); const d = await PUT("/ops/slots/category", { slot_ids: [...S.sel], category: $("#slotCat").value || null }); toast(`${d.slots} slots → ${d.category || "general"}`); clearClosureUI(); });
  // lanes
  $("#lApply").addEventListener("click", async () => showRuleResult(await PUT(`/ops/lanes/${selLane}/rule`, { direction: $("#lDir").value, speed_kmh: $("#lSpeed").value || null, access: $("#lAccess").value })));
  $("#lFlip").addEventListener("click", async () => { const d = await POST(`/ops/lanes/${selLane}/flip`); $("#lDir").value = d.rule.direction; showRuleResult(d); });
  $("#lClear").addEventListener("click", async () => showRuleResult(await PUT(`/ops/lanes/${selLane}/rule`, {})));
  $("#lClose").addEventListener("click", () => { pending = { lane_ids: [selLane] }; showTab("closures"); openClosureForm(); });
  $("#rGo").addEventListener("click", routeTest);
  $("#rClear").addEventListener("click", () => { routeGroup.clearLayers(); put("#routeOut", ""); });
  $("#netCheck").addEventListener("click", netCheck);
  // editor
  $("#edLoad").addEventListener("click", () => { if (editor.fc && !editor.on && !editor.dirty) { editor.on = true; map.removeLayer(liveGroup); map.removeLayer(staticGroup); map.removeLayer(overlayGroup); editor.group.addTo(map); $("#edTools").hidden = false; } else edLoad(); });
  $("#edExitBtn").addEventListener("click", () => edExit());
  $("#edUndo").addEventListener("click", edUndo); $("#edRedo").addEventListener("click", edRedo);
  document.addEventListener("keydown", (e) => { if (!editor.on || !(e.ctrlKey || e.metaKey) || e.target.tagName === "INPUT") return; if (e.key === "z") { e.preventDefault(); edUndo(); } if (e.key === "y") { e.preventDefault(); edRedo(); } });
  $$("[data-draw]").forEach((b) => b.addEventListener("click", () => edStartDraw(b.dataset.draw)));
  $("#edValidate").addEventListener("click", edValidate); $("#edDiff").addEventListener("click", edDiff);
  $("#edSave").addEventListener("click", edSave); $("#edPublish").addEventListener("click", edPublish);
  $("#edImport").addEventListener("change", (e) => e.target.files[0] && edImport(e.target.files[0]));
  $("#edHist").addEventListener("click", edHistory);
  $("#edExport").addEventListener("click", async (e) => { e.preventDefault(); const r = await fetch("/ops/layout/export", { headers: headers() }); const b = await r.blob(); const a = document.createElement("a"); a.href = URL.createObjectURL(b); a.download = "yard_layout_bundle.json"; a.click(); });
  // vehicles
  $("#vSearch").addEventListener("submit", searchVehicles);
  $("#vAdd").addEventListener("submit", addVehicle);
  $("#vAlloc").addEventListener("click", async () => { const f = $("#vAdd"); const d = await POST("/ops/vin/allocate", { model: f.model.value, variant: f.variant.value }); f.vin.value = d.vin; });
  $("#vPickSlot").addEventListener("click", () => setMode("pickSlotFor", (sid) => ($("#vAdd").slot_id.value = sid)));
  $("#ledgerBtn").addEventListener("click", async () => { const d = await GET("/ops/ledger?limit=100"); put("#ledgerOut", `<div class="sub">${esc(JSON.stringify(d.totals))}</div>`); $("#ledgerOut").appendChild(table([["#", "txn_id"], ["When", "ts"], ["VIN", "vin"], ["Txn", "txn"], ["Bal", "balance_after"], ["Reason", "reason"], ["By", "user"]], d.rows)); });
  $("#reconBtn").addEventListener("click", async () => { const d = await GET("/ops/ledger/reconcile"); put("#ledgerOut", `<div class="card ${d.ok ? "ok" : "bad"}">${d.ok ? "Ledger matches the yard" : "Mismatch"}: ${d.in_state} cars in the twin, ${d.in_ledger} with balance 1${d.missing_in_ledger.length ? "<br>missing in ledger: " + d.missing_in_ledger.map(esc).join(", ") : ""}${d.ledger_only.length ? "<br>ledger only: " + d.ledger_only.map(esc).join(", ") : ""}</div>`); });
  // loading
  $("#tPlan").addEventListener("click", planTruck);
  $("#affSave").addEventListener("click", saveAffinity); $("#affRank").addEventListener("click", rankAffinity);
  $("#oAdd").addEventListener("click", addOrder); $("#oList").addEventListener("click", listOrders);
  $("#dAdd").addEventListener("click", async () => { await POST("/ops/drivers", { driver_id: $("#dId").value, name: $("#dName").value, pool: $("#dPool").value }); renderDrivers(); });
  $("#cfScan").addEventListener("click", scanConflicts); $("#mvBtn").addEventListener("click", activeMoves); $("#auBtn").addEventListener("click", auditLog);
}

// ============================================================================ live movers, trucks, alerts (2D)
const BODY_R = { SUV: 2.6, SEDAN: 2.3, HATCHBACK: 2.0 };
const movers = new Map(), paths = new Map(), trucksData = new Map();
let alertsData = [];
function upsertMover(m) {
  const truck = m.kind === "truck", key = truck ? "truck:" + m.truck_id : m.vin;
  if (m.st === "PARKED" || m.st === "LOADED") { removeMover(key); return; }
  if (m.lat == null) return;
  let mk = movers.get(key);
  if (!mk) {
    mk = L.circleMarker([m.lat, m.lon], { renderer: canvas, radius: truck ? 7 : (BODY_R[m.body] || 2.3) + 1.5, color: truck ? "#111" : "#fff", weight: 1,
      fillColor: truck ? "#ff7f0e" : m.st === "PICKED" ? "#e63946" : "#2ec4b6", fillOpacity: 1 });
    mk.bindTooltip(truck ? `Truck ${m.truck_id}` : m.vin);
    mk.on("click", (e) => { L.DomEvent.stop(e); truck ? B.select(m.truck_id, true) : showVehicle(m.vin); });
    movers.set(key, mk);
    if (truck || $("#showCars").checked) moverGroup.addLayer(mk);
  } else {
    mk.setLatLng([m.lat, m.lon]);
    if (selRing && selRing._vin === key) selRing.setLatLng([m.lat, m.lon]);   // the ring follows a moving car
    if (!truck) mk.setStyle({ fillColor: m.st === "PICKED" ? "#e63946" : "#2ec4b6" });
  }
}
function removeMover(key) {
  const mk = movers.get(key); if (mk) { moverGroup.removeLayer(mk); movers.delete(key); }
  const p = paths.get(key); if (p) { pathGroup.removeLayer(p); paths.delete(key); }
}
function onTruck(t) {
  trucksData.set(t.truck_id, Object.assign(trucksData.get(t.truck_id) || {}, t));
  if (t.status === "OUT") { removeMover("truck:" + t.truck_id); return; }
  if (t.lat != null) upsertMover({ kind: "truck", truck_id: t.truck_id, lat: t.lat, lon: t.lon, st: t.status });
}
const SEV = { high: "high", medium: "medium", low: "low" };
function renderAlerts() {
  const n = alertsData.filter((a) => a.severity === "high").length;
  $("#alerts").innerHTML = alertsData.slice(0, 40).map((a, k) => `<li data-k="${k}"><span class="t">${esc((a.ts || "").slice(5, 16).replace("T", " "))}</span>
    <span><span class="sev ${SEV[a.severity] || "low"}">${esc((a.severity || "info").toUpperCase())}</span><b>${esc(a.type)}</b> ${esc(a.text || "")}</span></li>`).join("") || '<li class="muted">No alerts.</li>';
  $$("#alerts li[data-k]").forEach((li) => (li.onclick = () => {
    const a = alertsData[+li.dataset.k];
    if (a.lat != null) { map.setView([a.lat, a.lon], 19); L.popup().setLatLng([a.lat, a.lon]).setContent(`<b>${esc(a.type)}</b><br>${esc(a.text || "")}`).openOn(map); }
    if (a.vin) showVehicle(a.vin);
  }));
  $("#bOverview").textContent = n ? `${n} high` : "";
}
function setClock(t) {
  if (!t) return; clock = t.slice(0, 19);
  const st = statusData; $("#clock").textContent = clock.replace("T", "  ");
}

// ============================================================================ 3D world (embedded /3d/app?embed) + view switch
let origin = null, frame3d = null, ready3d = false;
const q3d = [];
function post3d(m) { if (!frame3d) return; if (!ready3d) { q3d.push(m); return; } frame3d.contentWindow.postMessage(m, location.origin); }
function enuOf(lonlat) {
  if (!origin || !lonlat) return { x: 0, y: 0 };
  const a = 6378137, e2 = 6.69437999014e-3, p = origin.lat0 * Math.PI / 180, s = Math.sin(p);
  const N = a / Math.sqrt(1 - e2 * s * s), M = a * (1 - e2) / Math.pow(1 - e2 * s * s, 1.5);
  return { x: (lonlat[0] - origin.lon0) * Math.PI / 180 * N * Math.cos(p), y: (lonlat[1] - origin.lat0) * Math.PI / 180 * M };
}
addEventListener("message", (e) => {
  if (e.origin !== location.origin || e.data?.src !== "yard3d") return;
  const m = e.data;
  if (m.type === "ready") { ready3d = true; while (q3d.length) post3d(q3d.shift()); $$("#look3d button").forEach((b) => b.classList.toggle("on", b.dataset.look === m.look)); }
  if (m.type === "select" && m.vin && m.vin.length === 17) showVehicle(m.vin);
  if (m.type === "toast" && m.msg) toast(String(m.msg));
  if (m.type === "simstate") Drive.show(m);
  if (m.type === "look") $$("#look3d button").forEach((b) => b.classList.toggle("on", b.dataset.look === m.look));
  if (m.type === "perf") {
    localStorage.setItem("yt.3dslow", m.level >= 3 ? "1" : "");
    if (m.level >= 2 && !perfTold) { perfTold = true;
      toast("3D is in low-power mode on this computer (no fast 3D graphics), so the page stays responsive. Map view is the fastest."); }
  }
});
let perfTold = false;
function minBoard() { if (!$("#board").hidden) { $("#board").classList.add("min"); $("#boardMin").textContent = "▴"; } }
function setView(v) {
  $("#main").className = "v-" + v; minBoard();
  $$("#viewSeg button").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
  if (v !== "map" && !frame3d) { frame3d = $("#view3d"); frame3d.src = "/3d/app/index.html?embed=1" + (localStorage.getItem("yt.3dslow") ? "&lowpower=1" : ""); }
  post3d({ type: "pause", on: v === "map" });           // the 3D does not render while it is not on screen
  localStorage.setItem("yt.view", v);
  setTimeout(() => map && map.invalidateSize(), 60);
  if (v !== "map" && map) { const c = map.getCenter(); post3d({ type: "fly", ...enuOf([c.lng, c.lat]), dist: Math.max(120, 40 * Math.pow(2, 20 - map.getZoom())) }); }
}

// ============================================================================ Simulate a drive (sidebar; it plays in the 3D view)
const Drive = {
  wire() {
    const send = (m) => { if ($("#main").className === "v-map") setView("3d"); post3d({ type: "sim", ...m }); };
    VinBox.attach($("#drVin"), { scope: "yard", onPick: (vin) => { $("#drVin").value = vin; send({ act: "pick", vin }); } });
    $("#drVin").addEventListener("keydown", (e) => { if (e.key === "Enter" && $("#drVin").value.trim().length === 17) send({ act: "pick", vin: $("#drVin").value.trim() }); });
    $("#drRand").onclick = () => send({ act: "random" });
    $("#drGo").onclick = () => send({ act: "go" });
    $("#drDemo").onclick = () => send({ act: "demo" });
    $("#drStop").onclick = () => send({ act: "stop" });
    $("#drHome").onclick = () => send({ act: "home" });
    $$("#drDest button").forEach((b) => b.onclick = () => { $$("#drDest button").forEach((x) => x.classList.toggle("on", x === b)); send({ act: "dest", to: b.dataset.to }); });
    $$("#drRate button").forEach((b) => b.onclick = () => { $$("#drRate button").forEach((x) => x.classList.toggle("on", x === b)); send({ act: "rate", r: b.dataset.r }); });
    $$("#drCam button").forEach((b) => b.onclick = () => send({ act: "cam", v: b.dataset.v }));
  },
  // state of the 3D's drive panel, mirrored here
  show(m) {
    const none = !m.car || m.car === "No car chosen yet";
    $("#drCar").innerHTML = m.car || "No car chosen yet"; $("#drCar").classList.toggle("ok", !!m.ok); $("#drCar").classList.toggle("muted", none);
    $("#drGo").textContent = m.go || "▶ Simulate"; $("#drGo").disabled = !!m.goOff;
    $("#drOut").innerHTML = m.out || ""; $("#drStop").disabled = !!m.stopOff; $("#drDemo").disabled = !!m.demoOff;
    const pick = (sel, key, v) => { if (v != null) $$(sel + " button").forEach((b) => b.classList.toggle("on", b.dataset[key] === String(v))); };
    pick("#drDest", "to", m.to); pick("#drRate", "r", m.rate); pick("#drCam", "v", m.cam);
  },
};

// ============================================================================ live dashboard (KPI strip + overview section)
const fmtN = (n) => (n == null ? "—" : Number(n).toLocaleString());
let lastDash = null;
function kpi(id, val, sub) {
  const el = $("#" + id), s = String(val);
  if (el.textContent !== s) { el.textContent = s; const k = el.closest(".kpi"); if (lastDash) { k.classList.remove("flash"); void k.offsetWidth; k.classList.add("flash"); } }
  if (sub != null) $("#" + id + "Sub").innerHTML = sub;
}
async function pollDash() {
  let d; try { d = await (await fetch("/ops/dashboard", { headers: headers() })).json(); } catch { return; }
  if (!d || !d.cars) return;
  const c = d.cars, t = d.trucks, dr = d.drivers, sl = d.slots;
  kpi("kInYard", fmtN(c.in_yard), `${fmtN(c.parked)} parked · ${c.incoming_to_slot} to slot · ${c.being_picked} picked`);
  kpi("kIn", fmtN(c.incoming_today), `arrivals since 00:00`);
  kpi("kOut", fmtN(c.outgoing_today), `${fmtN(c.shipped_total)} shipped in total`);
  kpi("kTrucks", fmtN(t.in_yard), `${t.arriving} arriving · ${t.waiting} waiting · ${t.departed_today} out today`);
  kpi("kLoading", fmtN(t.at_bay + t.loading), `${t.planned} planned${t.delayed ? ` · <span class="warn">${t.delayed} delayed</span>` : ""}${t.broken ? ` · <span class="bad">${t.broken} broken</span>` : ""}`);
  kpi("kDrivers", fmtN(dr.free), `in ${dr.inbound.free}/${dr.inbound.on_shift} · out ${dr.outbound.free}/${dr.outbound.on_shift}`);
  kpi("kSlots", fmtN(sl.free), `${sl.occupancy_pct}% full · ${fmtN(sl.usable)} usable`); $("#kOcc").style.width = sl.occupancy_pct + "%";
  kpi("kTat", t.tat_mean_min == null ? "—" : t.tat_mean_min.toFixed(0) + " min", t.tat_p90_min == null ? "no trucks finished yet" : `P90 ${t.tat_p90_min.toFixed(0)} min`);
  kpi("kClos", `${d.closures.active} · ${d.alerts.last_hour}`, `${d.closures.scheduled} scheduled · ${d.alerts.high ? `<span class="bad">${d.alerts.high} high</span>` : "0 high"} last hour`);
  $("#bClosures").textContent = d.closures.active ? `${d.closures.active} active` : "";
  $("#tbClos").textContent = d.closures.active || "";
  $("#bDrivers").textContent = `${dr.free} free`;
  $("#bVehicles").textContent = fmtN(c.in_yard);
  if (accOpen("overview")) renderOverview(d);
  lastDash = d;
}
function renderOverview(d) {
  hourly($("#chHourly"), d.hourly);
  const t = d.trucks;
  const chip = (n, l, cls = "") => `<span class="chip ${n && cls ? cls : ""}"><b>${n}</b>${l}</span>`;
  $("#chTrucks").innerHTML = chip(t.arriving, "arriving") + chip(t.waiting, "waiting") + chip(t.at_bay, "at bay") + chip(t.loading, "loading") + chip(t.planned, "planned")
    + chip(t.delayed, "delayed", "alert") + chip(t.broken, "broken", "crit") + chip(t.blocked, "route blocked", "crit") + chip(t.departed_today, "out today");
  const dr = d.drivers;
  $("#chDrivers").innerHTML = `<span>Outbound (loading)</span><span><b>${dr.outbound.free}</b> free · ${dr.outbound.busy} busy · ${dr.outbound.off} off</span>
    <span>Inbound (parking)</span><span><b>${dr.inbound.free}</b> free · ${dr.inbound.busy} busy · ${dr.inbound.off} off</span>`;
  $("#chZones").innerHTML = d.zones.map((z) => { const p = z.capacity ? 100 * z.occupied / z.capacity : 0;
    return `<div class="hrow" data-tip="${esc(z.zone)}: ${z.occupied} of ${z.capacity} usable slots occupied (${p.toFixed(0)} %)"><span>${esc(z.zone)}</span><div class="bar"><i style="width:${p.toFixed(1)}%"></i></div><span class="v"><b>${z.occupied}</b>/${z.capacity}</span></div>`; }).join("");
  const tot = d.models.reduce((a, m) => a + m.n, 0) || 1;
  $("#chModels").innerHTML = d.models.map((m) => `<div class="hrow" data-tip="${esc(m.model)}: ${m.n} cars (${(100 * m.n / tot).toFixed(1)} %)"><span>${esc(m.model)}</span><div class="bar"><i style="width:${(100 * m.n / tot).toFixed(1)}%"></i></div><span class="v"><b>${fmtN(m.n)}</b></span></div>`).join("");
}
// grouped bars: incoming (series 1) vs outgoing (series 2) per hour; hover shows both values
function hourly(el, rows) {
  const W = el.clientWidth || 400, H = 120, pl = 26, pb = 18, pt = 6, n = Math.max(rows.length, 12);
  const max = Math.max(4, ...rows.map((r) => Math.max(r.incoming, r.outgoing)));
  const step = Math.pow(10, Math.floor(Math.log10(max))), top = Math.ceil(max / step) * step;
  const y = (v) => pt + (H - pt - pb) * (1 - v / top), bw = (W - pl) / n, w = Math.max(2, Math.min(9, bw * 0.34));
  let g = "";
  for (const v of [0, top / 2, top]) g += `<line class="${v ? "gl" : "base"}" x1="${pl}" x2="${W}" y1="${y(v)}" y2="${y(v)}"/><text class="ax" x="${pl - 4}" y="${y(v) + 3}" text-anchor="end">${v}</text>`;
  const bar = (x, v, c) => { const h = Math.max(0, y(0) - y(v)); if (!h) return ""; const r = Math.min(3, w / 2, h);
    return `<path d="M${x},${y(0)} v${-(h - r)} q0,${-r} ${r},${-r} h${w - 2 * r} q${r},0 ${r},${r} v${h - r} z" fill="${c}"/>`; };
  rows.forEach((r, i) => {
    const x0 = pl + i * bw + bw / 2;
    g += bar(x0 - w - 1, r.incoming, "var(--s1)") + bar(x0 + 1, r.outgoing, "var(--s2)");
    if (i % 3 === 0 || i === rows.length - 1) g += `<text class="ax" x="${x0}" y="${H - 4}" text-anchor="middle">${r.h}h</text>`;
    g += `<rect x="${pl + i * bw}" y="${pt}" width="${bw}" height="${H - pt - pb}" fill="transparent" data-tip="${r.h}:00–${r.h}:59 · incoming ${r.incoming} · outgoing ${r.outgoing}"/>`;
  });
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" height="${H}" role="img" aria-label="Cars incoming and outgoing per hour today">${g}</svg>`;
}
// one tooltip for every [data-tip] element (bars, rows, deck slots, Gantt bars)
document.addEventListener("mousemove", (e) => {
  const t = e.target.closest?.("[data-tip]"), tip = $("#tip");
  if (!t) { tip.hidden = true; return; }
  tip.innerHTML = esc(t.dataset.tip).replace(/ · /g, "<br>"); tip.hidden = false;
  const r = tip.getBoundingClientRect();
  tip.style.left = Math.min(innerWidth - r.width - 8, e.clientX + 14) + "px"; tip.style.top = Math.max(8, e.clientY - r.height - 10) + "px";
});

// ============================================================================ search, sim controls, what-if
async function search(ev) {
  ev.preventDefault();
  const q = $("#q").value.trim().toUpperCase(); if (!q) return;
  if (S.idx.has(q)) { const i = S.idx.get(q); map.fitBounds(S.layers[i].getBounds(), { maxZoom: 20 }); onSlotClick(i, { latlng: S.layers[i].getBounds().getCenter(), originalEvent: {}, stopPropagation() {} }); return; }
  if (/^T[A-Z0-9]+$/.test(q) && q.length < 12) { try { await GET(`/ops/trucks/${q}`); B.select(q, true); return; } catch { /* not a truck */ } }
  if (q.length === 17) return showVehicle(q);
  const d = await GET("/ops/vehicles?limit=50&vin=" + encodeURIComponent(q));
  if (d.vehicles.length === 1) return showVehicle(d.vehicles[0].vin);
  openAcc("vehicles"); $("#vSearch [name=vin]").value = q; searchVehicles();
}
document.addEventListener("submit", (e) => {
  e.preventDefault();
  if (e.target.id === "newTruck" && !(typeof B !== "undefined" && B.ready)) { e.stopImmediatePropagation(); toast("The yard is still loading: try again in a few seconds", true); }
}, true);
function wireTop() {
  $("#search").addEventListener("submit", search);
  document.addEventListener("keydown", (e) => { if (e.key === "/" && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) { e.preventDefault(); $("#q").focus(); } });
  $$("#viewSeg button").forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));
  $$("#look3d button").forEach((b) => b.addEventListener("click", () => { post3d({ type: "look", look: b.dataset.look }); $$("#look3d button").forEach((x) => x.classList.toggle("on", x === b)); }));
  $("#btnPause").addEventListener("click", async () => {
    statusSeq++;
    const s = await GET("/sim/status");
    const r = !s.running ? await POST("/sim/start", { speed: +$("#speed").value }) : await POST(s.paused ? "/sim/resume" : "/sim/pause");
    statusSeq++; showPlay({ running: r.running ?? true, paused: !!r.paused, speed: r.speed ?? s.speed });
  });
  $("#speed").addEventListener("change", () => POST("/sim/speed", { speed: +$("#speed").value }).then(pollStatus));
  $$("#speedSeg button").forEach((b) => b.addEventListener("click", async () => {
    $$("#speedSeg button").forEach((x) => x.classList.toggle("on", x === b)); $("#speed").value = b.dataset.speed;
    statusSeq++;
    const s = await GET("/sim/status");
    if (!s.running) await POST("/sim/start", { speed: +b.dataset.speed }); else { await POST("/sim/speed", { speed: +b.dataset.speed }); if (s.paused) await POST("/sim/resume"); }
    statusSeq++; showPlay({ running: true, paused: false, speed: +b.dataset.speed });
  }));
  $("#policy").addEventListener("change", async () => { if (!confirm("Restart the simulation with this allocation policy?")) return; await POST("/sim/start", { policy: $("#policy").value, speed: +$("#speed").value, restart: true }); location.reload(); });
  $("#showCars").addEventListener("change", () => movers.forEach((mk, k) => { if (!k.startsWith("truck:")) $("#showCars").checked ? moverGroup.addLayer(mk) : moverGroup.removeLayer(mk); }));
  $("#showPaths").addEventListener("change", () => ($("#showPaths").checked ? pathGroup.addTo(map) : map.removeLayer(pathGroup)));
  $("#showClosures").addEventListener("change", () => ($("#showClosures").checked ? overlayGroup.addTo(map) : map.removeLayer(overlayGroup)));
  $("#whatif").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target), g = (k) => (fd.get(k) === "" ? null : +fd.get(k));
    const { job } = await POST("/whatif", { drivers_outbound: g("drivers_outbound"), drivers_inbound: g("drivers_inbound"), truck_capacity: g("truck_capacity"), days: g("days"), weights: { w1: g("w1"), w2: g("w2"), w3: g("w3"), w4: g("w4") } });
    const t0 = Date.now(); put("#wiResult", "");
    const poll = async () => {
      const r = await GET(`/whatif/${job}`); $("#wiStatus").textContent = `${r.status} · ${Math.round((Date.now() - t0) / 1000)} s`;
      if (r.status === "done") put("#wiResult", table([["KPI", "metric"], ["Now", (x) => x.baseline ?? "—"], ["What-if", (x) => x.optimised ?? "—"], ["Δ %", (x) => `<span class="${x.better === "optimised" ? "ok" : x.better === "baseline" ? "bad" : ""}">${x.delta_pct ?? ""}</span>`]], r.rows));
      else if (r.status === "error") $("#wiStatus").textContent = r.error; else setTimeout(poll, 1500);
    };
    poll();
  });
  $("#defAdd").addEventListener("click", async () => { const d = await POST("/loading/defect", { vin: $("#defVin").value, defect: $("#defText").value }); toast(`${d.vin || $("#defVin").value} held${d.replacement ? `; ${d.replacement.vin} replaces it on its truck` : ""}`); listDefects(); renderTrucksSoon(); });
}
async function listDefects() {
  const d = await GET("/loading/defects");
  const rows = Array.isArray(d) ? d : d.defects || [];
  put("#defOut", rows.length ? table([["VIN", "vin"], ["Defect", "defect"], ["", () => "<button>Clear</button>"]], rows, async (r) => { await POST("/loading/defect/clear", { vin: r.vin }); toast(`${r.vin} released`); listDefects(); }) : '<div class="sub">No cars held.</div>');
}

// ============================================================================ start
(async function main() {
  wire(); wireTop();
  origin = await (await fetch("/3d/data/scene_origin.json")).json().catch(() => null);
  await initMap();
  const st = await GET("/ops/status"); statusData = st;
  const bays = yardStatic.features.filter((f) => f.properties.kind === "obl_bay").map((f) => f.properties.bay_id).sort();
  $$("select.bays").forEach((s) => { s.innerHTML = (s.id === "affBay" ? "" : s.options[0].outerHTML) + bays.map((b) => `<option>${b}</option>`).join(""); });
  B.init(bays); B.ready = true;                      // the truck form works as soon as the map is up
  loadCatalog().then(() => { B.sig = null; });         // redraw the truck editor with the model list
  PEN.init();
  VinBox.attach($("#q"), { scope: "all", onPick: (vin) => showVehicle(vin) });
  VinBox.attach($("#vSearch [name=vin]"), { scope: "all", onPick: (vin) => showVehicle(vin) });
  VinBox.attach($("#defVin"), { scope: "yard" });
  Drive.wire();
  VinBox.attach($("#rFrom"), { scope: "yard", prefix: "vin:" });
  VinBox.attach($("#rTo"), { scope: "yard", prefix: "vin:" });
  pollStatus(); setInterval(pollStatus, 2000);
  pollDash(); setInterval(pollDash, 2000);
  setInterval(() => { if (accOpen("trucks")) renderTrucks(); }, 4000);
  connectWS();
  // reopen the last view, except a 3D view that was too slow on this computer (it would freeze the page on load)
  const lastView = localStorage.getItem("yt.view") || "map";
  setView(new URLSearchParams(location.search).get("view") || (lastView !== "map" && localStorage.getItem("yt.3dslow") ? "map" : lastView));
  const h = location.hash.slice(1); selectTab(TABS[h] ? h : tabOf(ACC[h] || h || "overview"));
  if (accOpen("trucks")) { renderTrucks(); loadAffinity(); }
  listDefects().catch(() => {});
})();
