"use strict";
/* Pen: draw on the map by hand (mouse, finger or stylus), then decide what the drawing means.
     ✎ Circle an area      -> construction zone, close the parking inside, close the roads inside, cars / trucks only, slow
     〰 Draw along roads   -> close those roads, one-way in the direction you drew, two-way, cars / trucks / emergency only, slow
   Then pick how long (1 h … permanent), see the impact at once (slots closed, cars moved, roads, detours) and Apply.
   Uses globals from app.js: $, $$, esc, GET, POST, toast, map, S, restyleIds, refreshOverlay, pollStatus, openAcc, clock,
   fmtM, table, put, banner. Server: POST /ops/pen/resolve, /ops/closures/preview, /ops/closures. */

const PEN = {
  mode: null,                       // "area" | "line" while drawing
  stroke: null, pts: [], layer: null, res: null, choice: null, dur: "4h", busy: false, seq: 0,

  AREA: [
    ["construction", "🚧", "Construction zone", "parking and roads inside are closed; the cars are moved out"],
    ["parking", "🅿", "Close the parking only", "slots inside are closed, the roads stay open"],
    ["roads", "⛔", "Close the roads only", "roads inside are closed, the parked cars stay"],
    ["car_only", "🚗", "Cars only", "trucks may not use the roads inside"],
    ["truck_only", "🚚", "Trucks only", "cars may not use the roads inside"],
    ["slow", "🐢", "Slow zone 10 km/h", "roads inside are limited to 10 km/h"],
  ],
  LINE: [
    ["close", "⛔", "Close these roads", "no vehicle may use them"],
    ["oneway", "➡", "One-way, as drawn", "traffic may only go the way your pen went"],
    ["twoway", "⇄", "Two-way", "open these roads in both directions"],
    ["car_only", "🚗", "Cars only", ""],
    ["truck_only", "🚚", "Trucks only", ""],
    ["emergency_only", "🚑", "Emergency only", ""],
    ["slow", "🐢", "Slow 10 km/h", ""],
  ],
  DUR: [["1h", "1 hour"], ["4h", "4 hours"], ["8h", "8 hours"], ["1d", "1 day"], ["7d", "1 week"], ["perm", "Permanent"]],

  init() {
    $$("[data-pen]").forEach((b) => b.addEventListener("click", () => (this.mode === b.dataset.pen ? this.stop() : this.start(b.dataset.pen))));
    const c = map.getContainer();
    const down = (e) => {
      if (!this.mode || (e.button != null && e.button !== 0)) return;
      e.preventDefault(); e.stopPropagation();
      c.setPointerCapture?.(e.pointerId);
      this.clearDrawing(); this.pts = [map.mouseEventToLatLng(e)];
      this.stroke = L.polyline(this.pts, { color: this.mode === "area" ? "#ff5d5d" : "#ffd166", weight: 4, opacity: 0.95, interactive: false }).addTo(map);
    };
    const move = (e) => {
      if (!this.mode || !this.stroke) return;
      e.preventDefault();
      const p = map.mouseEventToLatLng(e), last = this.pts[this.pts.length - 1];
      if (map.latLngToContainerPoint(p).distanceTo(map.latLngToContainerPoint(last)) < 3) return;
      this.pts.push(p); this.stroke.setLatLngs(this.pts);
    };
    const up = (e) => { if (!this.mode || !this.stroke) return; e.preventDefault(); this.lastUp = Date.now(); this.finish(); };
    c.addEventListener("pointerdown", down, true);
    c.addEventListener("pointermove", move, true);
    c.addEventListener("pointerup", up, true);
    c.addEventListener("pointercancel", up, true);
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && (this.mode || this.res)) { this.stop(); this.cancel(); } });
    $("#penCard").addEventListener("click", (e) => this.onCard(e));
    $("#penCard").addEventListener("input", (e) => { if (e.target.id === "penReason") this.reason = e.target.value; });
  },
  start(kind) {
    this.cancel(); this.mode = kind;
    map.dragging.disable(); map.getContainer().classList.add("pen-on");
    $$("[data-pen]").forEach((b) => b.classList.toggle("on", b.dataset.pen === kind));
    banner(kind === "area" ? "✎ Circle the area on the map: press, draw around it, release." : "〰 Draw along the road(s): press, follow the road in the direction you mean, release.", () => this.stop());
    openAcc("closures", false);
  },
  stop() {
    this.mode = null; map.dragging.enable(); map.getContainer().classList.remove("pen-on");
    $$("[data-pen]").forEach((b) => b.classList.remove("on")); banner(null);
  },
  clearDrawing() {
    if (this.stroke) map.removeLayer(this.stroke); this.stroke = null;
    if (this.layer) map.removeLayer(this.layer); this.layer = null;
    const old = [...S.hi]; S.hi.clear(); restyleIds(old);
  },
  async finish() {
    const kind = this.mode; this.stop();
    let pts = this.pts.map((p) => map.latLngToLayerPoint(p));
    pts = L.LineUtil.simplify(pts, 2).map((p) => map.layerPointToLatLng(p));
    if (pts.length < 2 || (kind === "area" && pts.length < 3)) { this.clearDrawing(); toast("Too short: press, draw, then release", true); return; }
    map.removeLayer(this.stroke); this.stroke = null;
    let geometry;
    if (kind === "area") {
      const ring = pts.map((p) => [p.lng, p.lat]); ring.push(ring[0]);
      geometry = { type: "Polygon", coordinates: [ring] };
      this.layer = L.polygon(pts, { color: "#ff5d5d", weight: 3, fillOpacity: 0.18, interactive: false }).addTo(map);
    } else {
      geometry = { type: "LineString", coordinates: pts.map((p) => [p.lng, p.lat]) };
      this.layer = L.layerGroup([L.polyline(pts, { color: "#ffd166", weight: 6, opacity: 0.9, interactive: false })]).addTo(map);
      const a = pts[pts.length - 2], b = pts[pts.length - 1];
      const ang = Math.atan2(map.latLngToContainerPoint(b).y - map.latLngToContainerPoint(a).y, map.latLngToContainerPoint(b).x - map.latLngToContainerPoint(a).x) * 180 / Math.PI;
      this.layer.addLayer(L.marker(b, { interactive: false, icon: L.divIcon({ className: "", html: `<div class="penarrow" style="transform:rotate(${ang}deg)">➤</div>`, iconSize: [22, 22], iconAnchor: [11, 11] }) }));
    }
    this.geometry = geometry; this.kind = kind;
    try { this.res = await POST("/ops/pen/resolve", { geometry }); } catch { this.cancel(); return; }
    if (!this.res.n_slots && !this.res.n_lanes) { toast(kind === "area" ? "No slots or roads inside: circle part of the yard" : "No road under the line: draw on a road", true); this.cancel(); return; }
    this.choice = kind === "area" ? (this.res.n_slots ? "construction" : "roads") : "close";
    this.reason = "";
    openAcc("closures", false);
    this.render(); this.preview();
  },
  cancel() {
    this.clearDrawing(); this.res = null; this.prev = null;
    put("#penCard", ""); $("#penCard").hidden = true;
  },
  // ---------------------------------------------------------------- decision card
  render() {
    const r = this.res, opts = this.kind === "area" ? this.AREA : this.LINE;
    const what = this.kind === "area" ? `You circled <b>${r.n_slots}</b> slots (${r.n_cars} with a car) and <b>${r.n_lanes}</b> road segments.`
      : `You drew along <b>${r.n_lanes}</b> road segment${r.n_lanes === 1 ? "" : "s"} (${fmtM(r.size_m)}).`;
    const pv = this.prev;
    $("#penCard").hidden = false;
    $("#penCard").innerHTML = `<div class="penhead"><b>${this.kind === "area" ? "✎ Area" : "〰 Roads"}</b><span class="muted">${what}</span></div>
      <h4>1 · What should it do?</h4>
      <div class="choices">${opts.map(([k, ic, t, d]) => {
        const off = (this.kind === "area" && ((k === "construction" || k === "parking") ? !r.n_slots : !r.n_lanes)) || (k === "oneway" && !Object.keys(r.lane_dirs).length);
        return `<button class="choice ${this.choice === k ? "on" : ""}" data-choice="${k}" ${off ? "disabled" : ""}><span class="ic">${ic}</span><span><b>${t}</b>${d ? `<small>${d}</small>` : ""}</span></button>`; }).join("")}</div>
      <h4>2 · For how long?</h4>
      <div class="durs">${this.DUR.map(([k, t]) => `<button class="${this.dur === k ? "on" : ""}" data-dur="${k}">${t}</button>`).join("")}</div>
      <input id="penReason" placeholder="reason (optional), e.g. resurfacing" value="${esc(this.reason || "")}">
      <h4>3 · Impact <span class="muted">${pv === "loading" ? "calculating…" : "before you apply"}</span></h4>
      <div class="impact">${pv && pv !== "loading" ? this.impactHtml(pv) : '<div class="muted small">…</div>'}</div>
      <div class="actions">${(() => { const risky = pv && pv !== "loading" && !pv.error && (pv.validation?.ok === false || pv.stranded_by_road?.length || pv.unplaceable?.length);
        return `<button class="${risky ? "danger" : "primary"} big go" data-pa="apply" ${pv && pv !== "loading" && !pv.error ? "" : "disabled"}>${risky ? "⚠ Apply anyway" : "✓ Apply"}</button>`; })()}<button class="big" data-pa="redraw">✎ Draw again</button><button class="big" data-pa="cancel">Cancel</button></div>`;
  },
  impactHtml(p) {
    if (p.error) return `<div class="bad">${esc(p.error)}</div>`;
    const big = (n, l, cls = "") => `<div class="imp ${cls}"><b>${n}</b><span>${l}</span></div>`;
    const v = p.validation || {};
    const worst = (p.trips || []).filter((t) => t.detour_m != null).sort((a, b) => b.detour_m - a.detour_m)[0];
    const blocked = (p.trips || []).filter((t) => !t.ok).length;
    const roads = (p.affected_lanes?.length ?? 0) + Object.keys(p.closure?.diversion || {}).length;
    const stuck = p.stranded_by_road?.length ?? 0;
    const warn = v.ok === false || stuck || p.unplaceable?.length;
    return `${warn ? `<div class="penwarn">⚠ ${stuck ? `${stuck} parked cars would be stuck (no way out to a bay). ` : ""}${p.unplaceable?.length ? `${p.unplaceable.length} cars have no free slot. ` : ""}${v.ok === false && !stuck ? "The road network would have a problem. " : ""}Check before applying.</div>` : ""}
      <div class="imps">${big(p.affected_slot_count ?? 0, "slots closed")}${big(p.affected_vehicles?.length ?? 0, "cars to move", p.unplaceable?.length ? "bad" : "")}
        ${big(roads, "roads affected")}${big(p.slots_cut_off_count ?? 0, "slots cut off", p.slots_cut_off_count ? "warn" : "")}</div>
      <div class="kv">${p.unplaceable?.length ? `<span>No free slot</span><span class="bad">${p.unplaceable.length} cars</span>` : ""}
        <span>Network</span><span class="${v.ok === false ? "bad" : "ok"}">${v.ok === false ? (v.problems || []).map(esc).join("<br>") : "every bay still reachable"}</span>
        <span>Routes</span><span>${blocked ? `<b class="bad">${blocked} trips have no route</b>` : worst && worst.detour_m > 1 ? `longest detour +${fmtM(worst.detour_m)} (${esc(worst.cls)} ${esc(worst.src)}→${esc(worst.dst)})` : "no detours"}</span>
        <span>Usable slots</span><span>${p.usable_now ?? "—"} → ${p.usable_after ?? "—"}</span></div>`;
  },
  spec() {
    const r = this.res, c = this.choice, rules = {};
    const lanes = (rule) => { for (const l of r.lane_ids) rules[l] = { ...(r.lane_rules[l] || {}), ...rule }; return rules; };
    let s = { kind: "maintenance", reason: this.reason || "" };
    if (this.kind === "area") {
      if (c === "construction") s = { ...s, kind: "construction", geometry: this.geometry };
      else if (c === "parking") s.slot_ids = r.slot_ids;
      else if (c === "roads") s.lane_ids = r.lane_ids;
      else s = { ...s, kind: "restricted", diversion: lanes(c === "slow" ? { speed_kmh: 10 } : { access: c }) };
    } else {
      if (c === "close") s.lane_ids = r.lane_ids;
      else if (c === "oneway") { for (const [l, d] of Object.entries(r.lane_dirs)) rules[l] = { ...(r.lane_rules[l] || {}), direction: d }; s = { ...s, kind: "restricted", diversion: rules }; }
      else if (c === "twoway") s = { ...s, kind: "restricted", diversion: lanes({ direction: "two_way" }) };
      else s = { ...s, kind: "restricted", diversion: lanes(c === "slow" ? { speed_kmh: 10 } : { access: c }) };
    }
    if (!s.reason) s.reason = `pen: ${(this.kind === "area" ? this.AREA : this.LINE).find((o) => o[0] === c)[2].toLowerCase()}`;
    if (this.dur === "perm") s.mode = "permanent";
    else {
      const h = { "1h": 1, "4h": 4, "8h": 8, "1d": 24, "7d": 168 }[this.dur];
      const t = new Date((clock || new Date().toISOString().slice(0, 19)) + "Z"); t.setUTCHours(t.getUTCHours() + h);
      s.mode = "temporary"; s.end = t.toISOString().slice(0, 19);
    }
    return s;
  },
  async preview() {
    const seq = ++this.seq; this.prev = "loading"; this.render();
    let p; try { p = await POST("/ops/closures/preview", this.spec()); } catch (e) { p = { error: e.message }; }
    if (seq !== this.seq) return;
    this.prev = p; this.render();
    if (!p.error) { const old = [...S.hi]; S.hi = new Set([...(p.affected_slots || []), ...(p.slots_cut_off || [])]); restyleIds([...old, ...S.hi]); }
  },
  async onCard(e) {
    const b = e.target.closest("button"); if (!b || b.disabled) return;
    if (b.dataset.choice) { this.choice = b.dataset.choice; this.preview(); }
    if (b.dataset.dur) { this.dur = b.dataset.dur; this.preview(); }
    const a = b.dataset.pa;
    if (a === "cancel") this.cancel();
    if (a === "redraw") { const k = this.kind; this.cancel(); this.start(k); }
    if (a === "apply") {
      if (this.busy) return; this.busy = true; b.disabled = true;
      try {
        const pv = this.prev && this.prev !== "loading" ? this.prev : {};
        const d = await POST("/ops/closures", this.spec()), x = d.applied || {};
        const roads = (pv.affected_lanes?.length ?? 0) + Object.keys(d.closure.diversion || {}).length;
        toast(`✓ ${d.closure.id} applied: ${pv.affected_slot_count ?? 0} slots closed, ${(x.moves || []).length} cars moved, ${roads} roads changed. Routes, parking and trucks follow it now.`, false, 6000);
        this.cancel(); await refreshOverlay(); pollStatus();
      } catch { /* toast shown */ } finally { this.busy = false; }
    }
  },
};
