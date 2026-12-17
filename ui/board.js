"use strict";
/* Trucks & loading: build trucks one at a time (any capacity) and add cars one at a time, then see the whole plan:
   carrier decks, per-driver pick timeline, load sequence, the cars' slots on the map and the bay in 3D.
   Uses globals from app.js: $, $$, esc, GET/POST/PATCH/DEL, table, put, toast, map, S, ll, setMode, showVehicle,
   catalog, fmtM, fmtS, fromLocal, toLocal, post3d, enuOf, planGroup, openAcc, accOpen. */

const EDITABLE = new Set(["PLANNED", "DELAYED"]);
const ACTIVE_T = new Set(["PLANNED", "DELAYED", "ARRIVING", "WAITING", "AT_BAY", "LOADING", "ROUTE_BLOCKED", "BROKEN"]);
let truckRows = [], truckTimer = null, showDone = false;

function paint(model, colour) {
  if (!catalog || !colour) return "#8b96a3";
  const c = catalog.colours.find((x) => x.model === model && (x.colour === colour || x.paint === colour || colour.startsWith(x.colour)));
  return c?.hex || "#8b96a3";
}
const tail = (vin) => (vin || "").slice(-6);
const mins = (s) => (s == null ? "—" : (s / 60).toFixed(1));

function renderTrucksSoon() { clearTimeout(truckTimer); truckTimer = setTimeout(renderTrucks, 400); }
async function renderTrucks() {
  let d; try { d = await GET("/ops/trucks"); } catch { return; }
  truckRows = d.trucks.slice().reverse();
  const active = truckRows.filter((t) => ACTIVE_T.has(t.status));
  $("#bTrucks").textContent = active.length ? `${active.length} active` : "";
  const rows = showDone ? truckRows : active;
  const el = $("#truckList");
  if (!truckRows.length) { el.innerHTML = '<div class="empty">No trucks yet. Add one above, then add its cars one by one.</div>'; }
  else {
    el.innerHTML = rows.map((t) => {
      const cells = Array.from({ length: t.capacity }, (_, i) => `<i class="${i < t.loaded ? "ld" : i < t.planned ? "on" : ""}"></i>`).join("");
      return `<div class="tcard ${t.truck_id === B.sel ? "sel" : ""}" data-id="${esc(t.truck_id)}" tabindex="0">
        <div><span class="tid">${esc(t.truck_id)}</span> <span class="status ${esc(t.status)}">${esc(t.status.replace("_", " "))}</span></div>
        <div class="meta">${t.planned}/${t.capacity} cars${t.loaded ? ` · ${t.loaded} loaded` : ""}</div>
        <div class="meta">${t.bay ? "bay " + esc(t.bay) : "bay: best"} · ETA ${esc((t.eta || "").slice(11, 16))}${t.dealer ? " · " + esc(t.dealer) : ""}</div>
        <div class="meta">${t.predicted ? `TAT ${t.predicted.tat_min} min · ${t.drivers} drivers` : ""}</div>
        <div class="fill">${cells}</div></div>`;
    }).join("") + `<label class="chk small muted"><input type="checkbox" id="showDone" ${showDone ? "checked" : ""}> show departed and cancelled (${truckRows.length - active.length})</label>`;
    $$(".tcard", el).forEach((c) => { c.onclick = () => B.select(c.dataset.id); c.onkeydown = (e) => { if (e.key === "Enter") B.select(c.dataset.id); }; });
    $("#showDone").onchange = (e) => { showDone = e.target.checked; renderTrucks(); };
  }
  if (B.sel) { const t = truckRows.find((x) => x.truck_id === B.sel); if (t) B.show(t, false); }
}

const B = {
  sel: null, bays: [], sugModel: "",
  init(bays) {
    this.bays = bays;
    const f = $("#newTruck");
    $$("[data-step]", f).forEach((b) => (b.onclick = () => { const i = f.capacity; i.value = Math.max(1, Math.min(40, (+i.value || 7) + +b.dataset.step)); }));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(f));
      const body = { truck_id: fd.truck_id || undefined, capacity: +fd.capacity || 7, bay: fd.bay || undefined, eta: fromLocal(fd.eta) || undefined, carrier: fd.carrier || undefined, dealer: fd.dealer || undefined };
      const t = await POST("/ops/trucks", body);
      toast(`${t.truck_id} added (${t.capacity}-car). Now add its cars one by one.`);
      f.truck_id.value = ""; await renderTrucks(); this.select(t.truck_id);
    });
    $("#boardClose").onclick = () => { $("#board").hidden = true; planGroup.clearLayers(); };
    $("#boardMin").onclick = () => { $("#board").classList.toggle("min"); $("#boardMin").textContent = $("#board").classList.contains("min") ? "▴" : "▾"; };
  },
  async select(tid, fly = true) {
    this.sel = tid; openAcc("trucks", false);
    const t = await GET(`/ops/trucks/${tid}`);
    $$(".tcard").forEach((c) => c.classList.toggle("sel", c.dataset.id === tid));
    this.show(t, fly);
  },
  async show(t, fly) {
    this.t = t;
    this.editor(t);
    this.board(t);
    this.onMap(t, fly);
    if (EDITABLE.has(t.status) && t.planned < t.capacity) this.suggest();
  },
  // ------------------------------------------------------------ sidebar editor for one truck
  editor(t) {
    const ed = EDITABLE.has(t.status), room = t.capacity - t.planned;
    const models = catalog ? catalog.models.map((m) => m.model) : [];
    const el = document.createElement("div"); el.className = "card";
    el.innerHTML = `<div class="row" style="margin:0"><b style="font-size:14px">${esc(t.truck_id)}</b><span class="status ${esc(t.status)}">${esc(t.status)}</span>
        <span class="muted">${t.planned}/${t.capacity} cars${room > 0 && ed ? ` · room for ${room}` : ""}</span><span class="grow"></span><button data-a="board" title="Show the full plan">Plan ▸</button></div>
      ${ed ? `<div class="grid3">
        <label>Capacity <span class="stepper"><button type="button" data-a="cap-">−</button><input data-f="capacity" type="number" min="1" max="40" value="${t.capacity}"><button type="button" data-a="cap+">+</button></span></label>
        <label>Bay <select data-f="bay"><option value="">best${!t.bay_fixed && t.bay ? " (" + esc(t.bay) + ")" : ""}</option>${this.bays.map((b) => `<option ${t.bay_fixed && t.bay === b ? "selected" : ""}>${b}</option>`).join("")}</select></label>
        <label>ETA <input data-f="eta" type="datetime-local" value="${esc(toLocal(t.eta))}"></label>
        <label>Carrier <input data-f="carrier" value="${esc(t.carrier || "")}"></label>
        <label>Dealer <input data-f="dealer" value="${esc(t.dealer || "")}"></label>
        <label>Notes <input data-f="notes" value="${esc(t.notes || "")}"></label></div>
      <h4>Add a car</h4>
      <div class="addcar"><label>By VIN <input data-f="vin" placeholder="17-character VIN" maxlength="17"></label><button data-a="addvin" class="primary">＋ Add</button></div>
      <div class="addcar"><label>Best car of a model <select data-f="model"><option value="">any model (top affinity)</option>${models.map((m) => `<option ${m === this.sugModel ? "selected" : ""}>${esc(m)}</option>`).join("")}</select></label><button data-a="addbest">＋ Add best</button></div>
      <div class="row"><button data-a="pick" title="Click a parked car's slot on the map">◎ Pick on map</button><button data-a="fill" ${room ? "" : "disabled"}>Fill remaining ${room} by affinity</button></div>
      <h4>Suggested next <span class="muted">(affinity${t.bay ? " at " + esc(t.bay) : ", every bay"})</span></h4><div class="sugg" data-sugg><div class="muted small">…</div></div>` : ""}
      <h4>On this truck</h4>
      <div class="carlist">${t.cars.length ? t.cars.map((c) => `<div class="carrow" data-vin="${esc(c.vin)}">
          <span class="n">${c.load_seq ?? ""}</span><span class="sw" style="background:${paint(c.model, c.colour)}"></span>
          <span class="v"><b>${esc(c.model || "")}</b> <span>${esc(c.variant || "")} · ${esc(c.colour || "")}</span><br><span>${esc(c.vin)} · ${esc(c.slot_id || "—")} · ${esc(c.deck || "")}${c.how === "manual" ? " · by VIN" : ""}</span></span>
          <span>${ed ? `<button data-a="rm" title="Take off this truck">✕</button>` : ""}<button data-a="defect" title="Report a defect: the car is held and a matching car replaces it">⚠</button></span></div>`).join("")
        : '<div class="empty">No cars yet: add them one by one above.</div>'}</div>
      <div class="row wrap">${ed ? `<button data-a="dispatch" class="primary" ${t.planned ? "" : "disabled"}>Dispatch</button><button data-a="cancel">Cancel truck</button>` : ""}
        ${ACTIVE_T.has(t.status) && t.status !== "BROKEN" ? `<button data-a="delay">Delay…</button><button data-a="breakdown" class="danger">Breakdown…</button>` : ""}</div>`;
    const id = t.truck_id, act = async (fn) => { try { const r = await fn(); if (r && r.truck_id) { await renderTrucks(); this.show(r, false); } } catch (_) { /* toast shown */ } };
    el.addEventListener("change", (e) => {
      const f = e.target.dataset.f; if (!f || f === "vin" || f === "model") { if (f === "model") { this.sugModel = e.target.value; this.suggest(); } return; }
      const v = e.target.value; act(() => PATCH(`/ops/trucks/${id}`, { [f]: f === "capacity" ? +v : f === "eta" ? fromLocal(v) : v }));
    });
    el.addEventListener("click", (e) => {
      const a = e.target.closest("[data-a]")?.dataset.a; if (!a) return;
      const vin = e.target.closest("[data-vin]")?.dataset.vin;
      if (a === "board") { $("#board").hidden = false; $("#board").classList.remove("min"); }
      if (a === "cap-" || a === "cap+") act(() => PATCH(`/ops/trucks/${id}`, { capacity: t.capacity + (a === "cap+" ? 1 : -1) }));
      if (a === "addvin") { const v = $("[data-f=vin]", el).value.trim(); if (!v) return toast("Type a VIN", true); act(() => POST(`/ops/trucks/${id}/cars/add`, { vin: v })); }
      if (a === "addbest") act(() => POST(`/ops/trucks/${id}/cars/add`, { model: $("[data-f=model]", el).value || undefined }));
      if (a === "fill") act(async () => { let r; for (let i = 0; i < room; i++) r = await POST(`/ops/trucks/${id}/cars/add`, { model: this.sugModel || undefined }); return r; });
      if (a === "pick") setMode("pickSlotFor", async (sid) => { const d = await GET(`/ops/slots/${encodeURIComponent(sid)}`); if (!d.occupant) return toast(`${sid} is empty`, true); this.addCar({ vin: d.occupant }); });
      if (a === "rm") act(() => DEL(`/ops/trucks/${id}/cars/${vin}`));
      if (a === "defect") { const why = prompt(`Defect on ${vin}:`, "scratch"); if (!why) return; act(async () => { const r = await POST("/loading/defect", { vin, defect: why }); toast(`${vin} held${r.replacement ? `; ${r.replacement.vin} replaces it` : ""}`); return GET(`/ops/trucks/${id}`); }); }
      if (a === "dispatch") act(() => POST(`/ops/trucks/${id}/dispatch`));
      if (a === "cancel") { if (confirm(`Cancel ${id} and release its cars?`)) act(() => POST(`/ops/trucks/${id}/cancel`)); }
      if (a === "delay") { const m = prompt("Delay in minutes", "30"); if (!m) return; act(() => POST(`/ops/trucks/${id}/delay`, { minutes: +m, reason: prompt("Reason", "traffic") || "" })); }
      if (a === "breakdown") { const alt = prompt("Alternative truck id (empty = best available or a standby truck)", ""); if (alt === null) return;
        act(async () => { const r = await POST(`/ops/trucks/${id}/breakdown`, { alternative: alt || undefined, unload: true });
          toast(`${id}: ${r.transferred.length} cars to ${r.alternative || "—"}, ${r.returned_to_yard.length} back to the yard`, false, 8000); return GET(`/ops/trucks/${id}`); }); }
    });
    put("#truckEdit", el);
  },
  async addCar(body) {
    if (!this.sel) return toast("Select a truck first", true);
    try { const r = await POST(`/ops/trucks/${this.sel}/cars/add`, body); toast(`${body.vin || "best car"} → ${this.sel} (${r.planned}/${r.capacity})`); await renderTrucks(); this.show(r, false); } catch (_) { /* toast shown */ }
  },
  async suggest() {
    const box = $("[data-sugg]"); if (!box || !this.sel) return;
    const d = await GET(`/ops/trucks/${this.sel}/suggest?k=12&model=${encodeURIComponent(this.sugModel)}`);
    box.innerHTML = d.suggestions.length ? d.suggestions.map((r) => `<div class="carrow" data-vin="${esc(r.vin)}" data-tip="${esc(r.vin)} · slot ${esc(r.slot_id)} · affinity ${r.affinity}${r.bay ? " at " + esc(r.bay) : ""}">
        <span class="sw" style="background:${paint(r.model, r.colour)}"></span><span class="v"><b>${esc(r.model)}</b> <span>${esc(r.variant || "")} · ${esc(r.colour || "")}</span><br><span>${esc(tail(r.vin))} · ${esc(r.slot_id)}${r.terms?.age != null ? "" : ""}</span></span>
        <span class="score">${(+r.affinity).toFixed(2)}</span><button data-a="sadd" title="Add to ${esc(this.sel)}">＋</button></div>`).join("") : '<div class="empty">No loadable car' + (this.sugModel ? " of " + esc(this.sugModel) : "") + "</div>";
    box.onclick = (e) => { const row = e.target.closest("[data-vin]"); if (!row) return; if (e.target.dataset.a === "sadd") this.addCar({ vin: row.dataset.vin }); else { const i = S.idx.get(row.querySelector(".v span:last-child")?.textContent.split(" · ")[1]); if (i != null) map.fitBounds(S.layers[i].getBounds(), { maxZoom: 20 }); } };
  },
  // ------------------------------------------------------------ plan board (bottom of the stage)
  board(t) {
    const p = t.predicted;
    $("#boardTitle").innerHTML = `<b>${esc(t.truck_id)}</b><span class="status ${esc(t.status)}">${esc(t.status)}</span>
      <span class="muted">${t.planned}/${t.capacity} cars · ${t.bay ? "bay " + esc(t.bay) : "no bay yet"} · ETA ${esc((t.eta || "").replace("T", " ").slice(0, 16))}${t.carrier ? " · " + esc(t.carrier) : ""}${t.dealer ? " · " + esc(t.dealer) : ""}</span>
      ${t.driver_shortage ? `<span class="status DELAYED">⚠ driver shortage: ${p.drivers_available} free, ${p.drivers_needed} wanted</span>` : ""}`;
    $("#boardActions").innerHTML = EDITABLE.has(t.status) && t.planned ? `<button class="primary" id="bDispatch">Dispatch</button>` : "";
    $("#bDispatch")?.addEventListener("click", async () => { const r = await POST(`/ops/trucks/${t.truck_id}/dispatch`); await renderTrucks(); this.show(r, false); });
    $("#deck").innerHTML = deckSvg(t);
    $("#boardFacts").innerHTML = p ? [["TAT", p.tat_min + " min"], ["Picking", p.picking_min + " min"], ["Gate → bay", p.to_bay_min + " min"], ["Loaded by", p.loading_end_min + " min"],
      ["Drivers", `${t.drivers}${t.driver_shortage ? " ⚠" : ""}`], ["Walk + drive", fmtM(p.distance_m)]].map(([k, v]) => `<div class="fact"><span>${k}</span><b>${v}</b></div>`).join("")
      : '<div class="empty" style="grid-column:1/-1">Add cars to see the plan.</div>';
    $("#gantt").innerHTML = ganttSvg(t);
    put("#seq", t.cars.length ? table([["#", "load_seq"], ["Deck", (r) => `${esc(r.deck || "")} ${r.deck_pos ?? ""}`], ["VIN", (r) => `<span data-tip="${esc(r.vin)}">${esc(tail(r.vin))}</span>`],
      ["Car", (r) => `<span class="sw" style="display:inline-block;width:9px;height:9px;border-radius:2px;background:${paint(r.model, r.colour)}"></span> ${esc(r.model || "")}`], ["Slot", "slot_id"],
      ["Driver", (r) => r.driver_id || (r.driver_slot ? "#" + r.driver_slot : "")], ["At bay", (r) => mins(r.eta_at_bay_s) + "′"], ["", (r) => esc(r.status || "")]], t.cars, (r) => showVehicle(r.vin)) : "");
    if ($("#board").hidden) { $("#board").hidden = false; $("#board").classList.remove("min"); }
  },
  onMap(t, fly) {
    planGroup.clearLayers();
    const bayF = yardStatic.features.find((f) => f.properties.kind === "obl_bay" && f.properties.bay_id === t.bay);
    const bayLL = bayF ? ll(bayF.geometry.coordinates) : null;
    const pts = [];
    for (const c of t.cars) {
      const i = S.idx.get(c.slot_id); if (i == null) continue;
      const ctr = S.layers[i].getBounds().getCenter(); pts.push(ctr);
      if (bayLL) planGroup.addLayer(L.polyline([ctr, bayLL], { color: "#3ea6ff", weight: 1.5, opacity: 0.6, dashArray: "3 5", interactive: false }));
      planGroup.addLayer(L.polygon(S.layers[i].getLatLngs(), { color: "#3ea6ff", weight: 2, fillColor: paint(c.model, c.colour), fillOpacity: 0.95 }).bindTooltip(`#${c.load_seq} ${c.vin} · ${c.model} ${c.colour}`));
      planGroup.addLayer(L.marker(ctr, { interactive: false, icon: L.divIcon({ className: "", html: `<div class="seqlbl">${c.load_seq}</div>`, iconSize: [18, 18], iconAnchor: [9, 22] }) }));
    }
    if (bayLL) planGroup.addLayer(L.circleMarker(bayLL, { radius: 10, color: "#fff", weight: 2, fillColor: "#ff7f0e", fillOpacity: 1 }).bindTooltip(`Bay ${t.bay}: ${t.truck_id}`, { permanent: true, direction: "top" }));
    if (fly && (pts.length || bayLL)) map.fitBounds(L.latLngBounds([...pts, ...(bayLL ? [bayLL] : [])]).pad(0.25), { maxZoom: 19 });
    if (fly && bayF) post3d({ type: "fly", ...enuOf(bayF.geometry.coordinates), dist: 140 });
  },
};

// carrier side view: cab on the left, upper deck above, lower deck below; each position a car in its paint
function deckSvg(t) {
  const cap = t.capacity, byPos = new Map(t.cars.map((c) => [c.deck_pos, c]));
  const single = cap <= 3, up = single ? cap : cap - Math.floor(cap / 2), low = single ? 0 : cap - up;
  const cw = 44, ch = 18, gap = 4, cab = 40, W = cab + 10 + Math.max(up, low) * (cw + gap) + 6, H = single ? 64 : 96;
  const car = (pos, x, y) => {
    const c = byPos.get(pos);
    if (!c) return `<rect x="${x}" y="${y}" width="${cw}" height="${ch}" rx="5" fill="none" stroke="#3d4652" stroke-dasharray="3 3" data-tip="position ${pos} · empty"/><text x="${x + cw / 2}" y="${y + ch / 2 + 3}" text-anchor="middle" font-size="9" fill="#5f6a77">${pos}</text>`;
    const fill = paint(c.model, c.colour);
    const lum = parseInt(fill.slice(1, 3), 16) * 0.3 + parseInt(fill.slice(3, 5), 16) * 0.59 + parseInt(fill.slice(5, 7), 16) * 0.11;
    return `<g data-tip="position ${pos} (${esc(c.deck || "")}) · load #${c.load_seq} · ${esc(c.vin)} · ${esc(c.model)} ${esc(c.variant || "")} · ${esc(c.colour || "")} · slot ${esc(c.slot_id || "—")}">
      <path d="M${x + 2},${y + ch - 3} q0,-6 6,-7 l7,-6 h16 l8,6 q6,1 5,7 z" fill="${fill}" stroke="#0008"/>
      <circle cx="${x + 11}" cy="${y + ch - 2}" r="3.2" fill="#15191e"/><circle cx="${x + cw - 11}" cy="${y + ch - 2}" r="3.2" fill="#15191e"/>
      <text x="${x + cw / 2}" y="${y + ch - 6}" text-anchor="middle" font-size="9" font-weight="700" fill="${lum > 150 ? "#0b0b0b" : "#fff"}">${c.load_seq}</text></g>`;
  };
  let g = `<rect x="2" y="${H - 44}" width="${cab}" height="30" rx="6" fill="#2a323c"/><rect x="8" y="${H - 40}" width="18" height="12" rx="2" fill="#5d7a92"/>
    <line x1="${cab + 4}" x2="${W - 2}" y1="${H - 12}" y2="${H - 12}" stroke="#3d4652" stroke-width="3"/>`;
  for (const x of [16, cab + 30, W - 30]) g += `<circle cx="${x}" cy="${H - 8}" r="6" fill="#15191e" stroke="#3d4652"/>`;
  const x0 = cab + 10;
  if (single) for (let k = 0; k < up; k++) g += car(k + 1, x0 + k * (cw + gap), H - 14 - ch);
  else {
    g += `<line x1="${x0 - 4}" x2="${W - 2}" y1="${H - 14 - ch - 6}" y2="${H - 14 - ch - 6}" stroke="#3d4652" stroke-width="2"/>`;
    for (let k = 0; k < up; k++) g += car(k + 1, x0 + k * (cw + gap), H - 14 - 2 * ch - 10);
    for (let k = 0; k < low; k++) g += car(up + k + 1, x0 + k * (cw + gap), H - 14 - ch);
    g += `<text x="${W}" y="${H - 14 - 2 * ch - 14}" text-anchor="end" font-size="9" fill="#8d98a5">upper</text><text x="${W}" y="${H - 14 - ch - 10}" text-anchor="end" font-size="9" fill="#8d98a5">lower</text>`;
  }
  return `<svg viewBox="0 0 ${W + 2} ${H}" style="max-height:${H * 1.6}px" role="img" aria-label="Carrier deck plan">${g}</svg>`;
}

// one row per driver; a bar from leaving the bay (walk) to handing the car over at the bay
function ganttSvg(t) {
  if (!t.cars.length) return '<div class="empty">No cars yet.</div>';
  const rows = [...new Set(t.cars.map((c) => c.driver_slot || 1))].sort((a, b) => a - b);
  const end = Math.max(...t.cars.map((c) => c.eta_at_bay_s || 0), 60) / 60;
  const tick = end > 40 ? 10 : end > 16 ? 5 : end > 6 ? 2 : 1, top = Math.ceil(end / tick) * tick;
  const W = 560, rh = 22, pl = 64, pt = 4, H = pt + rows.length * rh + 22, x = (m) => pl + (W - pl - 8) * (m / top);
  let g = "";
  for (let m = 0; m <= top; m += tick) g += `<line class="gl" x1="${x(m)}" x2="${x(m)}" y1="${pt}" y2="${H - 20}" stroke="#262d36"/><text x="${x(m)}" y="${H - 6}" font-size="10" fill="#8d98a5" text-anchor="middle">${m}′</text>`;
  rows.forEach((r, k) => {
    const y = pt + k * rh;
    const name = t.cars.find((c) => (c.driver_slot || 1) === r)?.driver_id || `driver ${r}`;
    g += `<text x="0" y="${y + rh / 2 + 4}" font-size="11" fill="#8d98a5">${esc(name)}</text>`;
    for (const c of t.cars.filter((c) => (c.driver_slot || 1) === r)) {
      const a = Math.max(0, (c.start_s ?? (c.eta_at_bay_s - 60)) / 60), b = (c.eta_at_bay_s || 0) / 60, w = Math.max(3, x(b) - x(a));
      g += `<g data-tip="#${c.load_seq} ${esc(c.vin)} · ${esc(c.model || "")} from ${esc(c.slot_id || "—")} · start ${a.toFixed(1)} min, at bay ${b.toFixed(1)} min · walk ${fmtM(c.walk_m)}, drive ${fmtM(c.drive_m)}${c.relocations ? ` · ${c.relocations} cars moved first` : ""}">
        <rect x="${x(a)}" y="${y + 3}" width="${w}" height="${rh - 6}" rx="4" fill="#338ced"/>
        <rect x="${x(b) - 3}" y="${y + 3}" width="3" height="${rh - 6}" fill="${paint(c.model, c.colour)}"/>
        ${w > 34 ? `<text x="${x(a) + 5}" y="${y + rh / 2 + 4}" font-size="10" fill="#fff">#${c.load_seq} ${esc(tail(c.vin))}</text>` : ""}</g>`;
    }
  });
  if (t.predicted) { const m = t.predicted.loading_end_min; if (m <= top * 1.2) g += `<line x1="${x(Math.min(m, top))}" x2="${x(Math.min(m, top))}" y1="${pt}" y2="${H - 20}" stroke="#e76624" stroke-width="2" stroke-dasharray="4 3"/><text x="${x(Math.min(m, top)) + 4}" y="${pt + 10}" font-size="10" fill="#e76624">loaded</text>`; }
  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Driver pick timeline">${g}</svg>`;
}
