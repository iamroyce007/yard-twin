"use strict";
/* Trucks & loading: build trucks one at a time (any capacity) and add cars one at a time, then see the whole plan:
   carrier decks, per-driver pick timeline, load sequence, the cars' slots on the map and the bay in 3D.
   Uses globals from app.js: $, $$, esc, GET/POST/PATCH/DEL, table, put, toast, map, S, ll, setMode, showVehicle,
   catalog, fmtM, fmtS, fromLocal, toLocal, post3d, enuOf, planGroup, openAcc, accOpen, banner. */

const EDITABLE = new Set(["PLANNED", "DELAYED"]);
const ACTIVE_T = new Set(["PLANNED", "DELAYED", "ARRIVING", "WAITING", "AT_BAY", "LOADING", "ROUTE_BLOCKED", "BROKEN"]);
const LIFE = ["PLANNED", "ARRIVING", "WAITING", "AT_BAY", "LOADING", "DEPARTED"];
let truckRows = [], truckTimer = null, showDone = false;

function paint(model, colour) {
  if (!catalog || !colour) return "#8b96a3";
  const c = catalog.colours.find((x) => x.model === model && (x.colour === colour || x.paint === colour || colour.startsWith(x.colour)));
  return c?.hex || "#8b96a3";
}
const tail = (vin) => (vin || "").slice(-6);
const mins = (s) => (s == null ? "—" : (s / 60).toFixed(1));
// what the editor shows; it is only rebuilt when this changes, so typing is never wiped by the 4 s refresh
const sig = (t) => JSON.stringify([t.status, t.capacity, t.bay, t.eta, t.carrier, t.dealer, t.notes, t.loaded, t.cars.map((c) => [c.vin, c.status, c.load_seq])]);

function renderTrucksSoon() { clearTimeout(truckTimer); truckTimer = setTimeout(renderTrucks, 400); }
async function renderTrucks() {
  let d; try { d = await GET("/ops/trucks"); } catch { return; }
  truckRows = d.trucks.slice().reverse();
  const active = truckRows.filter((t) => ACTIVE_T.has(t.status));
  $("#bTrucks").textContent = active.length ? `${active.length} active` : "";
  $("#tbTrucks").textContent = active.length || "";
  const rows = showDone ? truckRows : active;
  const el = $("#truckList");
  if (!truckRows.length) el.innerHTML = '<div class="empty big">No trucks yet. Create one above, then add its cars one by one.</div>';
  else {
    el.innerHTML = `<div class="tlhead"><b>Trucks</b><span class="muted">${active.length} active · ${truckRows.length - active.length} done</span><span class="grow"></span>
        <label class="chk small muted"><input type="checkbox" id="showDone" ${showDone ? "checked" : ""}> show departed &amp; cancelled</label></div>`
      + (rows.length ? rows.map((t) => {
        const cells = Array.from({ length: t.capacity }, (_, i) => `<i class="${i < t.loaded ? "ld" : i < t.planned ? "on" : ""}"></i>`).join("");
        return `<div class="tcard ${t.truck_id === B.sel ? "sel" : ""}" data-id="${esc(t.truck_id)}" tabindex="0" role="button" aria-label="Open truck ${esc(t.truck_id)}">
          <div class="l1"><span class="tid">${esc(t.truck_id)}</span><span class="status ${esc(t.status)}">${esc(t.status.replace("_", " "))}</span><span class="grow"></span><b class="cnt">${t.planned}<span>/${t.capacity}</span></b></div>
          <div class="fill">${cells}</div>
          <div class="meta">${t.bay ? "bay " + esc(t.bay) : "bay chosen automatically"}${t.dealer ? " · " + esc(t.dealer) : ""}${t.predicted ? ` · TAT ${t.predicted.tat_min} min · ${t.drivers} drivers` : ""}</div></div>`;
      }).join("") : '<div class="empty">No active trucks.</div>');
    $$(".tcard", el).forEach((c) => { c.onclick = () => B.select(c.dataset.id); c.onkeydown = (e) => { if (e.key === "Enter") B.select(c.dataset.id); }; });
    $("#showDone").onchange = (e) => { showDone = e.target.checked; renderTrucks(); };
  }
  if (B.sel) { const t = truckRows.find((x) => x.truck_id === B.sel); if (t && sig(t) !== B.sig) B.show(t, false); }
}

const B = {
  sel: null, bays: [], sugModel: "", sig: null, picking: false, busy: false,
  init(bays) {
    this.bays = bays;
    const f = $("#newTruck");
    $$("[data-step]", f).forEach((b) => (b.onclick = (e) => { e.preventDefault(); const i = f.capacity; i.value = Math.max(1, Math.min(40, (parseInt(i.value, 10) || 7) + +b.dataset.step)); }));
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(f));
      const cap = parseInt(fd.capacity, 10);
      if (!(cap >= 1 && cap <= 40)) return toast("Capacity must be 1 to 40 cars", true);
      const body = { truck_id: fd.truck_id || undefined, capacity: cap, bay: fd.bay || undefined, eta: fromLocal(fd.eta) || undefined, carrier: fd.carrier || undefined, dealer: fd.dealer || undefined };
      const btn = f.querySelector("button.primary"); if (btn?.disabled) return;
      let t; try { if (btn) { btn.disabled = true; btn.dataset.txt = btn.textContent; btn.textContent = "Creating…"; } t = await POST("/ops/trucks", body); }
      catch { return; } finally { if (btn) { btn.disabled = false; btn.textContent = btn.dataset.txt; } }
      toast(`Truck ${t.truck_id} created (${t.capacity} cars). Now add its cars.`);
      f.truck_id.value = ""; await renderTrucks(); this.select(t.truck_id);
    });
    $("#boardClose").onclick = () => { $("#board").hidden = true; planGroup.clearLayers(); };
    $("#boardMin").onclick = () => { $("#board").classList.toggle("min"); $("#boardMin").textContent = $("#board").classList.contains("min") ? "▴" : "▾"; };
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && this.picking) this.stopPick(); });
  },
  async select(tid, fly = true) {
    this.stopPick();
    this.sel = tid; this.sig = null; openAcc("trucks", false);
    let t; try { t = await GET(`/ops/trucks/${tid}`); } catch { this.sel = null; put("#truckEdit", ""); return; }
    $$(".tcard").forEach((c) => c.classList.toggle("sel", c.dataset.id === tid));
    this.show(t, fly);
    $("#board").hidden = false; $("#board").classList.add("min"); $("#boardMin").textContent = "▴";   // plan header only; ▴ opens it
    setTimeout(() => $("#truckEdit").scrollIntoView({ behavior: "smooth", block: "start" }), 50);
  },
  show(t, fly) {
    this.t = t; this.sig = sig(t);
    const keep = $("#truckEdit [data-f=vin]")?.value || "", moreOpen = $("#truckEdit details.more")?.open;
    this.editor(t);
    if (moreOpen && $("#truckEdit details.more")) $("#truckEdit details.more").open = true;
    if (keep && $("#truckEdit [data-f=vin]")) $("#truckEdit [data-f=vin]").value = keep;
    this.board(t);
    this.onMap(t, fly);
    if (EDITABLE.has(t.status) && t.planned < t.capacity) this.suggest();
    if (this.picking && !(EDITABLE.has(t.status) && t.planned < t.capacity)) this.stopPick();
  },
  // ------------------------------------------------------------ pick cars on the map, one click per car, until Done
  startPick() {
    this.picking = true;
    const arm = () => setMode("pickSlotFor", async (sid) => {
      if (!this.picking) return;
      let d; try { d = await GET(`/ops/slots/${encodeURIComponent(sid)}`); } catch { return arm(); }
      if (!d.occupant) toast(`${sid} is empty: click a blue (occupied) slot`, true); else await this.addCar({ vin: d.occupant });
      if (this.picking) arm();
    });
    arm();
    banner(`Click parked cars (blue slots) to add them to <b>${esc(this.sel)}</b>. Esc or Done to stop.`, () => this.stopPick());
    $("#truckEdit [data-a=pick]")?.classList.add("on");
  },
  stopPick() {
    if (!this.picking) return;
    this.picking = false; setMode(null); banner(null);
    $("#truckEdit [data-a=pick]")?.classList.remove("on");
  },
  // ------------------------------------------------------------ sidebar editor for one truck
  editor(t) {
    const ed = EDITABLE.has(t.status), room = t.capacity - t.planned;
    const models = catalog ? catalog.models.map((m) => m.model) : [];
    const stage = LIFE.indexOf(t.status === "DELAYED" ? "PLANNED" : t.status);
    const el = document.createElement("div"); el.className = "card tedit";
    const cells = Array.from({ length: t.capacity }, (_, i) => { const c = t.cars[i];
      return c ? `<i class="${t.loaded > i ? "ld" : "on"}" style="--c:${paint(c.model, c.colour)}" data-tip="#${c.load_seq ?? i + 1} ${esc(c.model || "")} ${esc(c.colour || "")} · ${esc(c.vin)}"></i>` : `<i data-tip="empty position ${i + 1}"></i>`; }).join("");
    el.innerHTML = `<div class="th"><div><div class="tbig">${esc(t.truck_id)}</div><span class="status ${esc(t.status)}">${esc(t.status.replace("_", " "))}</span>
        <span class="muted">${t.bay ? "bay " + esc(t.bay) : ""}${t.dealer ? " · " + esc(t.dealer) : ""}</span></div><span class="grow"></span>
        <div class="tcount"><b>${t.planned}</b><span>of ${t.capacity} cars</span></div></div>
      <div class="cells">${cells}</div>
      ${stage >= 0 ? `<div class="life">${LIFE.map((s, i) => `<span class="${i < stage ? "done" : i === stage ? "now" : ""}">${s.replace("_", " ").toLowerCase()}</span>`).join("")}</div>` : ""}
      ${ed ? (room > 0 ? `<h4>Add cars <span class="muted">${room} place${room > 1 ? "s" : ""} left</span></h4>
      <div class="addgrid">
        <button data-a="addbest" class="primary big" title="Adds the car with the best affinity score">＋ Add best car</button>
        <button data-a="pick" class="big" title="Click parked cars on the map, one per click">◎ Pick on map</button>
        <button data-a="fill" class="big">Fill all ${room}</button>
      </div>
      <div class="row"><select data-f="model" aria-label="Model"><option value="">any model</option>${models.map((m) => `<option ${m === this.sugModel ? "selected" : ""}>${esc(m)}</option>`).join("")}</select>
        <input data-f="vin" placeholder="or type a VIN (any part)" maxlength="24" aria-label="VIN"><button data-a="addvin">＋ Add VIN</button></div>
      <h4>Suggested next <span class="muted">best affinity first${t.bay ? " for bay " + esc(t.bay) : ""}</span></h4><div class="sugg" data-sugg><div class="muted small">loading…</div></div>`
      : `<div class="full">✓ Truck is full. Dispatch it, or raise the capacity below.</div>`) : ""}
      <h4>On this truck <span class="muted">${t.cars.length} car${t.cars.length === 1 ? "" : "s"}, in load order</span></h4>
      <div class="carlist">${t.cars.length ? t.cars.map((c) => `<div class="carrow" data-vin="${esc(c.vin)}">
          <span class="n">${c.load_seq ?? ""}</span><span class="sw" style="background:${paint(c.model, c.colour)}"></span>
          <span class="v"><b>${esc(c.model || "")}</b> <span>${esc(c.variant || "")} · ${esc(c.colour || "")}</span><br><span>${esc(c.vin)} · ${esc(c.slot_id || "—")} · ${esc(c.deck || "")} · ${esc(c.status || "")}</span></span>
          <span class="acts"><button data-copy="${esc(c.vin)}" title="Copy the VIN">📋</button>${ed ? `<button data-a="rm" title="Take this car off the truck">✕</button>` : ""}<button data-a="defect" title="Report a defect: the car is held and a matching car replaces it">⚠</button></span></div>`).join("")
        : '<div class="empty">No cars yet. Use “Add best car” or “Pick on map”.</div>'}</div>
      <div class="actions">${ed ? `<button data-a="dispatch" class="primary big go" ${t.planned ? "" : "disabled"} title="The truck drives in and the drivers load it, live in the simulation">▶ Dispatch truck</button>` : ""}
        <button data-a="board" title="Decks, driver timeline and load sequence">▤ Show plan</button>
        ${ed ? `<button data-a="cancel">Cancel truck</button>` : ""}
        ${ACTIVE_T.has(t.status) && t.status !== "BROKEN" ? `<button data-a="delay">Delay…</button><button data-a="breakdown" class="danger">Breakdown…</button>` : ""}</div>
      ${ed ? `<details class="more"><summary>Truck settings: capacity, bay, ETA, carrier, notes</summary>
        <div class="grid2">
        <div><span class="flbl">Capacity</span><div class="stepper"><button type="button" data-a="cap-" aria-label="One less">−</button><input data-f="capacity" type="number" min="1" max="40" value="${t.capacity}"><button type="button" data-a="cap+" aria-label="One more">+</button></div></div>
        <label>Bay <select data-f="bay"><option value="">best${!t.bay_fixed && t.bay ? " (" + esc(t.bay) + ")" : ""}</option>${this.bays.map((b) => `<option ${t.bay_fixed && t.bay === b ? "selected" : ""}>${b}</option>`).join("")}</select></label>
        <label>ETA <input data-f="eta" type="datetime-local" value="${esc(toLocal(t.eta))}"></label>
        <label>Carrier <input data-f="carrier" value="${esc(t.carrier || "")}"></label>
        <label>Dealer <input data-f="dealer" value="${esc(t.dealer || "")}"></label>
        <label>Notes <input data-f="notes" value="${esc(t.notes || "")}"></label></div></details>` : ""}`;
    const id = t.truck_id;
    const act = async (fn, btn) => {
      if (this.busy) return; this.busy = true; if (btn) btn.disabled = true;
      try { const r = await fn(); if (r && r.truck_id) { this.show(r, false); renderTrucksSoon(); } } catch (_) { /* toast shown */ }
      finally { this.busy = false; if (btn && btn.isConnected) btn.disabled = false; }
    };
    const setCap = (n) => { n = Math.max(Math.max(1, this.t.planned), Math.min(40, n)); if (n === this.t.capacity) return; act(() => PATCH(`/ops/trucks/${id}`, { capacity: n })); };
    el.addEventListener("change", (e) => {
      const f = e.target.dataset.f; if (!f || f === "vin") return;
      if (f === "model") { this.sugModel = e.target.value; this.suggest(); return; }
      const v = e.target.value;
      if (f === "capacity") return setCap(parseInt(v, 10) || this.t.capacity);
      act(() => PATCH(`/ops/trucks/${id}`, { [f]: f === "eta" ? fromLocal(v) : v }));
    });
    el.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.dataset.f === "vin") { e.preventDefault(); $("[data-a=addvin]", el).click(); } });
    el.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-a]"), a = btn?.dataset.a; if (!a) return;
      const vin = e.target.closest("[data-vin]")?.dataset.vin;
      if (a === "board") { $("#board").hidden = false; $("#board").classList.remove("min"); }
      if (a === "cap-" || a === "cap+") setCap(this.t.capacity + (a === "cap+" ? 1 : -1));
      if (a === "addvin") { const v = $("[data-f=vin]", el).value.replace(/[^A-Za-z0-9]/g, "").toUpperCase(); if (!v) return toast("Type a VIN first", true); this.addCar({ vin: v }).then((ok) => { const i = $("#truckEdit [data-f=vin]"); if (ok && i) i.value = ""; }); }
      if (a === "addbest") this.addCar({ model: this.sugModel || undefined }, btn);
      if (a === "fill") act(async () => { let r; for (let i = 0; i < this.t.capacity - this.t.planned; i++) r = await POST(`/ops/trucks/${id}/cars/add`, { model: this.sugModel || undefined }); return r; }, btn);
      if (a === "pick") this.picking ? this.stopPick() : this.startPick();
      if (a === "rm") act(() => DEL(`/ops/trucks/${id}/cars/${vin}`));
      if (a === "defect") { const why = prompt(`Defect on ${vin}:`, "scratch"); if (!why) return; act(async () => { const r = await POST("/loading/defect", { vin, defect: why }); toast(`${vin} held${r.replacement ? `; ${r.replacement.vin} replaces it` : ""}`); return GET(`/ops/trucks/${id}`); }); }
      if (a === "dispatch") act(async () => { const r = await POST(`/ops/trucks/${id}/dispatch`); toast(`${id} dispatched: watch it drive in and load (speed up with 300×)`); this.stopPick(); return r; }, btn);
      if (a === "cancel") { if (confirm(`Cancel ${id} and release its cars?`)) act(() => POST(`/ops/trucks/${id}/cancel`)); }
      if (a === "delay") { const m = prompt("Delay in minutes", "30"); if (!m) return; act(() => POST(`/ops/trucks/${id}/delay`, { minutes: +m, reason: prompt("Reason", "traffic") || "" })); }
      if (a === "breakdown") { const alt = prompt("Alternative truck id (empty = best available or a standby truck)", ""); if (alt === null) return;
        act(async () => { const r = await POST(`/ops/trucks/${id}/breakdown`, { alternative: alt || undefined, unload: true });
          toast(`${id}: ${r.transferred.length} cars to ${r.alternative || "—"}, ${r.returned_to_yard.length} back to the yard`, false, 8000); return GET(`/ops/trucks/${id}`); }); }
    });
    put("#truckEdit", el);
    VinBox.attach($("[data-f=vin]", el), { scope: "yard", needLoadable: true });
  },
  async addCar(body, btn) {
    if (!this.sel) { toast("Select or create a truck first (Trucks tab)", true); openAcc("trucks"); return false; }
    if (btn) btn.disabled = true;
    try {
      const r = await POST(`/ops/trucks/${this.sel}/cars/add`, body);
      const c = body.vin ? r.cars.find((x) => x.vin === body.vin) : r.cars[r.cars.length - 1];
      toast(`＋ ${c ? `${c.model} ${c.colour} (${tail(c.vin)})` : "car"} → ${this.sel} · ${r.planned}/${r.capacity}`);
      this.show(r, false); renderTrucksSoon(); return true;
    } catch (_) { return false; }
    finally { if (btn && btn.isConnected) btn.disabled = false; }
  },
  async suggest() {
    const box = $("[data-sugg]"); if (!box || !this.sel) return;
    let d; try { d = await GET(`/ops/trucks/${this.sel}/suggest?k=10&model=${encodeURIComponent(this.sugModel)}`); } catch { box.innerHTML = ""; return; }
    this.sugRows = d.suggestions;
    box.innerHTML = d.suggestions.length ? d.suggestions.map((r) => `<div class="carrow" data-vin="${esc(r.vin)}" data-slot="${esc(r.slot_id)}" data-tip="${esc(r.vin)} · slot ${esc(r.slot_id)} · affinity ${r.affinity}${r.bay ? " at " + esc(r.bay) : ""} · click the row to see it on the map">
        <span class="sw" style="background:${paint(r.model, r.colour)}"></span><span class="v"><b>${esc(r.model)}</b> <span>${esc(r.variant || "")} · ${esc(r.colour || "")}</span><br><span>${esc(tail(r.vin))} · ${esc(r.slot_id)} · ${fmtM(r.drive_m)} to bay</span></span>
        <span class="score">${(+r.affinity).toFixed(2)}</span><span class="acts"><button data-copy="${esc(r.vin)}" title="Copy the VIN">📋</button><button data-a="sadd" class="primary" title="Add to ${esc(this.sel)}">＋ Add</button></span></div>`).join("") : '<div class="empty">No loadable car' + (this.sugModel ? " of " + esc(this.sugModel) : "") + "</div>";
    box.onclick = (e) => { const row = e.target.closest("[data-vin]"); if (!row) return; e.stopPropagation();
      if (e.target.closest("[data-a=sadd]")) this.addCar({ vin: row.dataset.vin }, e.target.closest("button"));
      else { selectCar(this.sugRows?.find((x) => x.vin === row.dataset.vin) || { vin: row.dataset.vin }); const i = S.idx.get(row.dataset.slot); if (i != null) map.fitBounds(S.layers[i].getBounds(), { maxZoom: 20 }); } };
  },
  // ------------------------------------------------------------ plan board (bottom of the stage)
  board(t) {
    const p = t.predicted;
    $("#boardTitle").innerHTML = `<b>${esc(t.truck_id)}</b><span class="status ${esc(t.status)}">${esc(t.status)}</span>
      <span class="muted">${t.planned}/${t.capacity} cars · ${t.bay ? "bay " + esc(t.bay) : "no bay yet"} · ETA ${esc((t.eta || "").replace("T", " ").slice(0, 16))}${t.carrier ? " · " + esc(t.carrier) : ""}${t.dealer ? " · " + esc(t.dealer) : ""}</span>
      ${t.driver_shortage ? `<span class="status DELAYED">⚠ driver shortage: ${p.drivers_available} free, ${p.drivers_needed} wanted</span>` : ""}`;
    $("#boardActions").innerHTML = EDITABLE.has(t.status) && t.planned ? `<button class="primary" id="bDispatch">Dispatch</button>` : "";
    $("#bDispatch")?.addEventListener("click", async () => { try { const r = await POST(`/ops/trucks/${t.truck_id}/dispatch`); await renderTrucks(); this.show(r, false); } catch { /* toast shown */ } });
    $("#deck").innerHTML = deckSvg(t);
    $("#boardFacts").innerHTML = p ? [["TAT", p.tat_min + " min"], ["Picking", p.picking_min + " min"], ["Gate → bay", p.to_bay_min + " min"], ["Loaded by", p.loading_end_min + " min"],
      ["Drivers", `${t.drivers}${t.driver_shortage ? " ⚠" : ""}`], ["Walk + drive", fmtM(p.distance_m)]].map(([k, v]) => `<div class="fact"><span>${k}</span><b>${v}</b></div>`).join("")
      : '<div class="empty" style="grid-column:1/-1">Add cars to see the plan.</div>';
    $("#gantt").innerHTML = ganttSvg(t);
    put("#seq", t.cars.length ? table([["#", "load_seq"], ["Deck", (r) => `${esc(r.deck || "")} ${r.deck_pos ?? ""}`], ["VIN", (r) => `<span data-tip="${esc(r.vin)}">${esc(tail(r.vin))}</span>`],
      ["Car", (r) => `<span class="sw" style="display:inline-block;width:9px;height:9px;border-radius:2px;background:${paint(r.model, r.colour)}"></span> ${esc(r.model || "")}`], ["Slot", "slot_id"],
      ["Driver", (r) => r.driver_id || (r.driver_slot ? "#" + r.driver_slot : "")], ["At bay", (r) => mins(r.eta_at_bay_s) + "′"], ["", (r) => esc(r.status || "")]], t.cars, (r) => showVehicle(r.vin)) : "");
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
