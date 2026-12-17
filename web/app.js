// Yard twin 2D live map. Leaflet + canvas renderer; slot polygons coloured by live status,
// moving cars / trucks as markers, alerts, truck queue, KPI tiles, VIN search, what-if.
"use strict";
const $ = (s) => document.querySelector(s);
const COL = { F: "#c9e7c6", R: "#f3c766", O: "#3f6fb5", B: "#777777" };
const STATUS_CH = { FREE: "F", RESERVED: "R", OCCUPIED: "O", BLOCKED: "B" };
const BODY_R = { SUV: 2.6, SEDAN: 2.3, HATCHBACK: 2.0 };

const map = L.map("map", { preferCanvas: true, zoomControl: true, maxZoom: 21,
  zoomSnap: 0, zoomDelta: 0.5, wheelPxPerZoomLevel: 120, wheelDebounceTime: 10 });   // gentle wheel zoom
const canvas = L.canvas({ padding: 0.3 });
L.tileLayer("/tiles/{z}/{x}/{y}.jpg", { maxNativeZoom: 18, maxZoom: 21, attribution: "Imagery © Esri World Imagery" }).addTo(map);

let slots = [], slotLayers = [], slotIndex = {}, slotStatus = "";
const movers = new Map();          // vin/truck -> marker
const pathLayer = L.layerGroup().addTo(map);
const paths = new Map();
let alertsData = [], trucksData = new Map();
let fmtClock = (s) => (s || "").replace("T", " ");

map.createPane("ops").style.zIndex = 450;          // above the slot canvas
const opsRenderer = L.canvas({ pane: "ops", padding: 0.3 });
const overlayLayer = L.layerGroup().addTo(map);   // runtime closures / lane rules from /ops (ops/api.py)
let closedSlots = new Set(), cutSlots = new Set();
function slotStyle(i) {
  const ch = slotStatus[i] || "F";
  const s = slots[i];
  if (closedSlots.has(s[0]) || cutSlots.has(s[0]))
    return { color: closedSlots.has(s[0]) ? "#f85149" : "#bc8cff", weight: 1.2, fillColor: COL[ch], fillOpacity: ch === "F" ? 0.15 : 0.85, renderer: canvas };
  return { color: s[3] === "unverified" ? "#556" : "#223", weight: 0.4, dashArray: s[3] === "unverified" ? "2 2" : null,
           fillColor: COL[ch], fillOpacity: ch === "F" ? 0.35 : 0.85, renderer: canvas };
}

async function j(url, opt) { const r = await fetch(url, opt); if (!r.ok) throw new Error(await r.text()); return r.json(); }
const post = (url, body) => j(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

async function refreshOverlay() {
  let g; try { g = await j("/ops/overlay/geo"); } catch (e) { return; }
  const prev = new Set([...closedSlots, ...cutSlots]);
  closedSlots = new Set(); cutSlots = new Set(); overlayLayer.clearLayers();
  for (const f of g.features) {
    const p = f.properties;
    if (p.layer === "closed_slot") closedSlots.add(p.slot_id);
    else if (p.layer === "cut_off_slot") cutSlots.add(p.slot_id);
    else if (p.layer === "closure_area")
      overlayLayer.addLayer(L.geoJSON(f, { pane: "ops", renderer: opsRenderer, style: { color: p.status === "active" ? "#f85149" : "#e3b341", weight: 2, dashArray: p.status === "active" ? null : "6 4", fillOpacity: 0.18 } })
        .bindTooltip(`${p.kind} ${p.id} · ${p.status}${p.reason ? " · " + esc(p.reason) : ""}${p.end ? "<br>until " + p.end.replace("T", " ") : ""}`));
    else if (p.layer === "closure_lane")
      overlayLayer.addLayer(L.geoJSON(f, { pane: "ops", renderer: opsRenderer, style: { color: "#f85149", weight: 6, opacity: 0.8, dashArray: "8 6" } }).bindTooltip(`Lane ${p.lane_id} closed (${p.id})`));
    else if (p.layer === "lane_rule")
      overlayLayer.addLayer(L.geoJSON(f, { pane: "ops", renderer: opsRenderer, style: { color: { car_only: "#4aa3ff", truck_only: "#ff7f0e", no_entry: "#f85149", emergency_only: "#bc8cff", restricted: "#bc8cff" }[p.access] || "#ffd166", weight: 4, opacity: 0.85 } })
        .bindTooltip(`Lane ${p.lane_id}: ${p.direction || "as built"}${p.speed_kmh ? ", " + p.speed_kmh + " km/h" : ""}${p.access ? ", " + p.access : ""}`));
    else if (p.layer === "zone_cap")
      overlayLayer.addLayer(L.geoJSON(f, { pane: "ops", renderer: opsRenderer, style: { color: p.used >= p.capacity ? "#f85149" : "#3fb950", weight: 2, dashArray: "2 4", fill: false } }).bindTooltip(`${p.zone_id}: ${p.used}/${p.capacity} cap`));
  }
  for (const id of new Set([...prev, ...closedSlots, ...cutSlots])) { const i = slotIndex[id]; if (i != null) slotLayers[i].setStyle(slotStyle(i)); }
}

async function init() {
  const [st, sl, stat] = await Promise.all([j("/yard/static"), j("/yard/slots"), j("/state")]);
  map.setView(sl.center, 17);
  const staticLayer = L.geoJSON(st, {
    renderer: canvas,
    style: (f) => {
      const k = f.properties.kind;
      if (k === "yard_boundary") return { color: "#ffcc00", weight: 2, fill: false };
      if (k === "parking_zone") return { color: "#ffffff", weight: 1, fill: false, opacity: 0.6 };
      if (k === "lane") return { color: "#7fd3ff", weight: 2, opacity: 0.7 };
      if (k === "obstruction") return { color: "#ff6a6a", weight: 1, fillOpacity: 0.15 };
      if (k === "obl_bay") return { color: "#ff7f0e", weight: 2, fillOpacity: 0.35 };
      if (k === "truck_loading_area") return { color: "#ffb340", weight: 2, fillColor: "#ffb340", fillOpacity: 0.25 };
      return { color: "#ccc", weight: 1, fillOpacity: 0.1 };
    },
    pointToLayer: (f, ll) => L.circleMarker(ll, { radius: 6, color: "#fff", fillColor: "#e4572e", fillOpacity: 1, weight: 2, renderer: canvas }),
    onEachFeature: (f, l) => { const p = f.properties; if (p.kind !== "lane") l.bindTooltip(p.kind === "truck_loading_area" ? "Truck loading area" : `${p.kind} ${p.id || p.name || ""}`); },
  }).addTo(map);
  staticLayer.eachLayer((l) => { if (l.feature.properties.kind === "yard_boundary") map.fitBounds(l.getBounds(), { padding: [10, 10] }); });
  slots = sl.slots;
  slotStatus = stat.slot_status.split("");
  slots.forEach((s, i) => {
    slotIndex[s[0]] = i;
    const ring = s[4].map((p) => [p[1], p[0]]);
    const pg = L.polygon(ring, slotStyle(i));
    pg.on("click", () => showSlot(s[0]));
    pg.addTo(map);
    slotLayers.push(pg);
  });
  stat.vehicles.forEach((v) => { if (v[6] !== "PARKED") upsertMover({ vin: v[0], lon: v[1], lat: v[2], st: v[6], body: v[7], kind: "car" }); });
  stat.trucks.forEach((t) => onTruck(t));
  alertsData = stat.alerts; renderAlerts();
  renderOcc(stat.summary);
  $("#clock").textContent = fmtClock(stat.sim_time);
  $("#speed").value = String(stat.speed);
  $("#policy").value = stat.policy;
  connect();
  refreshOverlay();
  refreshKpis(); setInterval(refreshKpis, 4000);
  setInterval(() => { renderTrucks(); }, 1000);
  j("/sim/status").then((s) => ($("#sources").textContent = s.sources.join(", ")));
}

function setSlot(i, status) {
  const ch = STATUS_CH[status] || "F";
  if (slotStatus[i] === ch) return;
  slotStatus[i] = ch;
  slotLayers[i].setStyle(slotStyle(i));
}

function upsertMover(m) {
  const key = m.kind === "truck" ? "truck:" + m.truck_id : m.vin;
  if (m.st === "PARKED" || m.st === "LOADED") { removeMover(key); return; }
  if (m.lat == null) return;
  let mk = movers.get(key);
  if (!mk) {
    const truck = m.kind === "truck";
    mk = L.circleMarker([m.lat, m.lon], { radius: truck ? 7 : (BODY_R[m.body] || 2.3) + 1.5, color: truck ? "#111" : "#fff", weight: 1,
      fillColor: truck ? "#ff7f0e" : m.st === "PICKED" ? "#e63946" : "#2ec4b6", fillOpacity: 1, renderer: canvas });
    mk.bindTooltip(truck ? m.truck_id : m.vin);
    mk.on("click", () => truck ? null : showVin(m.vin));
    if ($("#showCars").checked || truck) mk.addTo(map);
    movers.set(key, mk);
  } else {
    mk.setLatLng([m.lat, m.lon]);
    if (m.kind !== "truck") mk.setStyle({ fillColor: m.st === "PICKED" ? "#e63946" : "#2ec4b6" });
  }
}
function removeMover(key) { const mk = movers.get(key); if (mk) { map.removeLayer(mk); movers.delete(key); } const p = paths.get(key); if (p) { pathLayer.removeLayer(p); paths.delete(key); } }

function onTruck(t) {
  trucksData.set(t.truck_id, t);
  if (t.status === "OUT") { removeMover("truck:" + t.truck_id); return; }
  if (t.lat != null) upsertMover({ kind: "truck", truck_id: t.truck_id, lat: t.lat, lon: t.lon, st: t.status });
}

function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/live`);
  ws.onmessage = (ev) => {
    const b = JSON.parse(ev.data);
    if (b.t) $("#clock").textContent = fmtClock(b.t);
    for (const m of b.msgs) {
      if (m.k === "slot") setSlot(m.i, m.status);
      else if (m.k === "pos") upsertMover(m);
      else if (m.k === "truck") onTruck(m);
      else if (m.k === "alert") { alertsData.unshift(m); if (alertsData.length > 200) alertsData.pop(); alertDirty = true; }
      else if (m.k === "assign" && m.path && $("#showPaths").checked) {
        const pl = L.polyline(m.path.map((p) => [p[1], p[0]]), { color: "#2ec4b6", weight: 1.5, opacity: 0.7, dashArray: "4 3", renderer: canvas });
        const old = paths.get(m.vin); if (old) pathLayer.removeLayer(old);
        paths.set(m.vin, pl); pathLayer.addLayer(pl);
      } else if (m.k === "loaded") removeMover(m.vin);
      else if (m.k === "overlay") { clearTimeout(ovTimer); ovTimer = setTimeout(refreshOverlay, 400); }
      else if (m.k === "layout") setTimeout(() => location.reload(), 1500);
    }
    if (alertDirty) { renderAlerts(); alertDirty = false; }
  };
  ws.onclose = () => setTimeout(connect, 2000);
}
let alertDirty = false, ovTimer = null;

function renderAlerts() {
  $("#alertCount").textContent = `(${alertsData.length})`;
  $("#alerts").innerHTML = alertsData.slice(0, 60).map((a, k) =>
    `<li class="${a.severity || ""}" data-k="${k}"><span class="t">${(a.ts || "").slice(5, 16).replace("T", " ")}</span><b>${a.type}</b> ${esc(a.text || "")}</li>`).join("");
  document.querySelectorAll("#alerts li").forEach((li) => li.onclick = () => {
    const a = alertsData[+li.dataset.k];
    if (a.lat != null) { map.setView([a.lat, a.lon], 19); L.popup().setLatLng([a.lat, a.lon]).setContent(`<b>${a.type}</b><br>${esc(a.text || "")}`).openOn(map); }
    if (a.vin) showVin(a.vin);
  });
}

function renderTrucks() {
  const rows = [...trucksData.values()].filter((t) => t.status !== "OUT").sort((a, b) => (a.ts_in || "").localeCompare(b.ts_in || ""));
  $("#truckCount").textContent = `(${rows.length} in yard)`;
  $("#trucks tbody").innerHTML = rows.slice(0, 30).map((t) =>
    `<tr><td>${t.truck_id}</td><td>${t.bay || "—"}</td><td>${t.status}</td><td class="num">${t.loaded || 0}/${t.capacity || "?"}</td>
     <td class="num">${t.elapsed_s != null ? Math.round(t.elapsed_s / 60) + "′" : ""}</td><td class="num">${t.pred_tat_s ? Math.round(t.pred_tat_s / 60) + "′" : ""}</td></tr>`).join("");
}

function renderOcc(sum) {
  $("#occ").innerHTML = Object.entries(sum).map(([t, s]) => {
    const tot = s.total, w = (n) => (100 * n / tot).toFixed(2) + "%";
    const used = s.occupied + s.reserved, usable = tot - s.blocked;
    return `<div class="occrow"><b>${t}</b><span>${s.occupied} occ · ${s.reserved} res · ${s.free} free · ${(100 * used / usable).toFixed(1)}% used</span></div>
      <div class="bar"><i style="width:${w(s.occupied)};background:${COL.O}"></i><i style="width:${w(s.reserved)};background:${COL.R}"></i>
      <i style="width:${w(s.free)};background:${COL.F}"></i><i style="width:${w(s.blocked)};background:${COL.B}"></i></div>`;
  }).join("");
}

async function refreshKpis() {
  try {
    const [k, s] = await Promise.all([j("/kpis"), j("/slots?limit=0")]);
    renderOcc(s.summary);
    const f = (v, d = 1) => (v == null ? "—" : Number(v).toFixed(d));
    const tiles = [
      ["Trucks out", k.trucks, ""], ["TAT mean", f(k.tat_min.mean), "min"], ["TAT P90", f(k.tat_min.p90), "min"],
      ["Pick dist / car", f(k.pick_distance_m.mean, 0), "m"], ["FIFO violations", k.fifo_violations, ""],
      ["Alloc time", f(k.alloc_ms.mean, 1), "ms / VIN"], ["Load factor", k.load_factor != null ? (100 * k.load_factor).toFixed(0) + "%" : "—", ""],
      ["Relocations / pick", f(k.relocations_per_pick, 2), ""], ["Shortage lines", k.shortage_lines, ""],
    ];
    $("#kpis").innerHTML = tiles.map(([l, v, u]) => `<div class="kpi"><b>${v}</b><span>${l} ${u}</span></div>`).join("");
  } catch (e) { /* server restarting */ }
}

// selection shared with the 3D/2D viewer tab (same origin): BroadcastChannel "yard-twin"
const bc = "BroadcastChannel" in window ? new BroadcastChannel("yard-twin") : null;
if (bc) bc.onmessage = (e) => { if (e.data?.type === "select" && e.data.vin) showVin(e.data.vin, true); };
async function showVin(vin, fromOther) {
  if (bc && !fromOther) bc.postMessage({ type: "select", vin });
  try {
    const v = await j(`/vin/${encodeURIComponent(vin)}`);
    $("#found").innerHTML = `<div class="card"><b>${v.vin}</b> · ${v.status}<br>${v.model} ${v.variant} · ${v.colour} · ${v.body_type}<br>
      slot <b>${v.slot_id || "—"}</b>${v.planned_slot && v.planned_slot !== v.slot_id ? ` (assigned ${v.planned_slot})` : ""} · age ${v.age_days ?? "—"} d
      ${v.truck_id ? "· truck " + v.truck_id : ""}<br><span class="muted small">${(v.history || []).slice(0, 6).map((h) => `${(h.ts || "").slice(5, 16)} ${h.event_type || h.ev} (${h.source || h.src})`).join("<br>")}</span></div>`;
    if (v.lat != null) map.setView([v.lat, v.lon], Math.max(map.getZoom(), 19));
  } catch (e) { $("#found").innerHTML = `<div class="card">${esc(e.message)}</div>`; }
}
async function showSlot(id) {
  try {
    const s = await j(`/slot/${encodeURIComponent(id)}`);
    const i = slotIndex[id];
    $("#found").innerHTML = `<div class="card"><b>${s.slot_id}</b> · ${s.slot_type} · ${s.status} · <i>${s.confidence_status}</i><br>
      zone ${s.zone_id} · ${s.dist_to_obl_m} m to OBL · ${s.blocked_by.length ? "blocked by " + s.blocked_by.join(", ") : "direct access"}<br>
      ${s.vin ? `car <a href="#" onclick="showVin('${s.vin}');return false">${s.vin}</a>` : "empty"}
      <br><span class="muted small">last: ${s.last_occupants.map((o) => o.vin).join(", ") || "—"}</span></div>`;
    const ring = slots[i][4];
    map.setView([ring[0][1], ring[0][0]], Math.max(map.getZoom(), 19));
  } catch (e) { $("#found").innerHTML = `<div class="card">${esc(e.message)}</div>`; }
}
window.showVin = showVin;

$("#search").onsubmit = (e) => { e.preventDefault(); const q = $("#q").value.trim().toUpperCase(); if (!q) return; (slotIndex[q] != null ? showSlot(q) : showVin(q)); };
$("#speed").onchange = () => post("/sim/speed", { speed: +$("#speed").value });
$("#btnPause").onclick = async () => { const s = await j("/sim/status"); await post(s.paused ? "/sim/resume" : "/sim/pause"); $("#btnPause").textContent = s.paused ? "⏸" : "▶"; };
$("#policy").onchange = async () => { await post("/sim/start", { policy: $("#policy").value, speed: +$("#speed").value, restart: true }); location.reload(); };
$("#showCars").onchange = () => movers.forEach((mk, k) => { if (!k.startsWith("truck:")) $("#showCars").checked ? mk.addTo(map) : map.removeLayer(mk); });
$("#showClosures").onchange = () => $("#showClosures").checked ? overlayLayer.addTo(map) : map.removeLayer(overlayLayer);
$("#showPaths").onchange = () => $("#showPaths").checked ? pathLayer.addTo(map) : map.removeLayer(pathLayer);

$("#whatif").onsubmit = async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target), g = (k) => fd.get(k) === "" ? null : +fd.get(k);
  const body = { drivers_outbound: g("drivers_outbound"), drivers_inbound: g("drivers_inbound"), truck_capacity: g("truck_capacity"),
                 days: g("days"), weights: { w1: g("w1"), w2: g("w2"), w3: g("w3"), w4: g("w4") } };
  const { job } = await post("/whatif", body);
  $("#wiResult").innerHTML = "";
  const t0 = Date.now();
  const poll = async () => {
    const r = await j(`/whatif/${job}`);
    $("#wiStatus").textContent = `${r.status} · ${Math.round((Date.now() - t0) / 1000)} s`;
    if (r.status === "done") {
      $("#wiResult").innerHTML = `<table class="tbl"><thead><tr><th>KPI</th><th class="num">current</th><th class="num">what-if</th><th class="num">Δ%</th></tr></thead><tbody>` +
        r.rows.map((x) => `<tr><td>${x.metric}</td><td class="num">${x.baseline ?? "—"}</td><td class="num">${x.optimised ?? "—"}</td>
          <td class="num ${x.better === "optimised" ? "better" : x.better === "baseline" ? "worse" : ""}">${x.delta_pct ?? ""}</td></tr>`).join("") + "</tbody></table>";
    } else if (r.status === "error") $("#wiResult").textContent = r.error;
    else setTimeout(poll, 1500);
  };
  poll();
};

function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
init();
