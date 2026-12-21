"use strict";
/* VIN boxes: every field where a VIN is typed suggests matching cars while you type (exact, starts with, ends with:
   the last digits are enough, contains, and close matches with 1-2 wrong characters). Pick one with the mouse or
   ↑ ↓ Enter. With the field empty it offers the car you last selected (map, list, truck) and your recent VINs.
   Every row has a 📋 copy button; copyVin() also backs the 📋 buttons elsewhere on the page.
   Uses globals from app.js: $, $$, esc, GET, toast, setMode, B (board.js). Server: GET /ops/vin/suggest. */

let lastCar = null;                                   // { vin, model, colour, slot_id } of the car last selected anywhere
const RECENT_KEY = "yt.recentVins";

function recentVins() { try { return JSON.parse(localStorage.getItem(RECENT_KEY) || "[]"); } catch { return []; } }
function rememberVin(car) {
  if (!car?.vin) return;
  const r = recentVins().filter((x) => x.vin !== car.vin);
  r.unshift({ vin: car.vin, model: car.model || "", colour: car.colour || "", slot_id: car.slot_id || "" });
  localStorage.setItem(RECENT_KEY, JSON.stringify(r.slice(0, 6)));
}
// called whenever a car is selected somewhere on the page
function selectCar(car) {
  if (!car?.vin) return;
  lastCar = car; rememberVin(car);
  if (typeof markCar === "function") markCar(car);     // ring on the map (app.js)
  const c = $("#carChip");
  if (c) { c.hidden = false; c.innerHTML = `<span class="muted">Selected car</span> <b class="mono">${esc(car.vin)}</b> <span class="muted">${esc(car.model || "")} ${esc(car.colour || "")}</span>
    <span class="grow"></span>${typeof B !== "undefined" && B.sel ? `<button data-chipadd class="primary" title="Load this car on ${esc(B.sel)}">＋ ${esc(B.sel)}</button>` : ""}<button data-copy="${esc(car.vin)}" title="Copy the VIN">📋</button><button data-chipx title="Clear">✕</button>`; }
}
async function copyVin(vin) {
  try { await navigator.clipboard.writeText(vin); }
  catch {
    const t = document.createElement("textarea"); t.value = vin; t.style.position = "fixed"; t.style.opacity = "0";
    document.body.appendChild(t); t.select(); try { document.execCommand("copy"); } catch { /* ignore */ } t.remove();
  }
  toast(`📋 ${vin} copied`);
}
// any element with data-copy="VIN" copies it (popups, tables, truck rows, the selected-car chip)
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-copy]");
  if (b) { e.preventDefault(); e.stopPropagation(); copyVin(b.dataset.copy); return; }
  if (e.target.closest("[data-chipadd]") && lastCar && typeof B !== "undefined" && B.sel) B.addCar({ vin: lastCar.vin }, e.target.closest("button"));
  if (e.target.closest("[data-chipx]")) { lastCar = null; $("#carChip").hidden = true; if (typeof clearCarMark === "function") clearCarMark(); }
}, true);

const VinBox = {
  box: null, input: null, opts: null, rows: [], hi: -1, timer: null, seq: 0,
  /* attach(input, { scope: all|yard|loadable, prefix: "vin:" (only suggest after it), onPick(vin, car) }) */
  attach(input, opts = {}) {
    if (!input || input._vinbox) return; input._vinbox = true;
    input.setAttribute("autocomplete", "off"); input.setAttribute("spellcheck", "false");
    input.addEventListener("focus", () => this.open(input, opts));
    input.addEventListener("input", () => this.open(input, opts));
    input.addEventListener("keydown", (e) => this.key(e, input, opts));
    input.addEventListener("blur", () => setTimeout(() => { if (this.input === input && !this.box.matches(":hover")) this.close(); }, 150));
  },
  ensure() {
    if (this.box) return;
    this.box = document.createElement("div"); this.box.id = "vinbox"; this.box.hidden = true; this.box.setAttribute("role", "listbox");
    document.body.appendChild(this.box);
    this.box.addEventListener("mousedown", (e) => e.preventDefault());       // keep the focus in the field
    this.box.addEventListener("click", (e) => {
      if (e.target.closest("[data-copy]")) return;
      if (e.target.closest("[data-vpick-map]")) { this.pickOnMap(); return; }
      const r = e.target.closest("[data-i]"); if (r) this.choose(+r.dataset.i);
    });
  },
  term(input, opts) {
    const v = input.value;
    if (!opts.prefix) return v.trim();
    const i = v.toLowerCase().lastIndexOf(opts.prefix);
    return i >= 0 ? v.slice(i + opts.prefix.length).trim() : null;
  },
  open(input, opts) {
    this.ensure(); this.input = input; this.opts = opts;
    const t = this.term(input, opts);
    if (t === null) { this.close(); return; }
    clearTimeout(this.timer);
    if (!t) { this.show(this.starters(), "", true); return; }
    this.timer = setTimeout(() => this.fetch(t), 110);
  },
  starters() {
    const out = [];
    if (lastCar) out.push({ ...lastCar, _tag: "selected" });
    for (const r of recentVins()) if (!out.some((x) => x.vin === r.vin)) out.push({ ...r, _tag: "recent" });
    return out.slice(0, 6);
  },
  async fetch(t) {
    const seq = ++this.seq;
    let d; try { d = await GET(`/ops/vin/suggest?q=${encodeURIComponent(t)}&limit=10&scope=${this.opts.scope || "all"}`); } catch { return; }
    if (seq !== this.seq || !this.input) return;
    this.show(d.matches, d.norm, false);
  },
  show(rows, norm, starters) {
    this.rows = rows; this.hi = rows.length ? 0 : -1;
    const r = this.input.getBoundingClientRect();
    Object.assign(this.box.style, { left: Math.min(r.left, innerWidth - 470) + "px", top: r.bottom + 4 + "px", width: Math.max(r.width, 440) + "px" });
    const mark = (m) => {
      if (!norm || m.at == null || m.at < 0) return esc(m.vin);
      const a = m.at, b = m.at + (m.len || norm.length);
      return `${esc(m.vin.slice(0, a))}<mark class="${m.wrong ? "close" : ""}">${esc(m.vin.slice(a, b))}</mark>${esc(m.vin.slice(b))}`;
    };
    const tag = (m) => m._tag === "selected" ? '<span class="vtag sel">selected</span>' : m._tag === "recent" ? '<span class="vtag">recent</span>'
      : m.match === "close" ? `<span class="vtag close">${m.wrong} different</span>` : m.match === "exact" ? '<span class="vtag ok">exact</span>' : "";
    const state = (m) => m.status ? `${esc(m.status.toLowerCase())}${m.slot_id ? " · " + esc(m.slot_id) : ""}${m.truck ? " · on " + esc(m.truck) : ""}` : esc(m.slot_id || "");
    const warn = (m) => this.opts.scope === "loadable" || !this.opts.needLoadable || m.loadable !== false ? "" : `<span class="vtag close">not loadable</span>`;
    this.box.innerHTML = (starters && !rows.length ? `<div class="vhint">Type any part of the VIN: the last 4–6 digits are enough.</div>` : "")
      + (!starters && !rows.length ? `<div class="vhint">No VIN matches. Check the characters, or pick the car on the map.</div>` : "")
      + rows.map((m, i) => `<div class="vrow ${i === this.hi ? "hi" : ""}" data-i="${i}" role="option">
          <span class="sw" style="background:${typeof paint === "function" ? paint(m.model, m.colour) : "#8b96a3"}"></span>
          <span class="vmain"><span class="mono vvin">${mark(m)}</span> ${tag(m)}${warn(m)}<br><span class="muted">${esc(m.model || "")} ${esc(m.variant || "")} · ${esc(m.colour || "")} · ${state(m)}</span></span>
          <button data-copy="${esc(m.vin)}" title="Copy the VIN" tabindex="-1">📋</button></div>`).join("")
      + `<div class="vfoot"><button data-vpick-map>◎ Pick the car on the map</button><span class="muted">↑ ↓ Enter to choose · Esc</span></div>`;
    this.box.hidden = false;
  },
  key(e, input, opts) {
    if (this.box?.hidden !== false || this.input !== input) { if (e.key === "ArrowDown") this.open(input, opts); return; }
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault(); if (!this.rows.length) return;
      this.hi = (this.hi + (e.key === "ArrowDown" ? 1 : -1) + this.rows.length) % this.rows.length;
      $$(".vrow", this.box).forEach((r, i) => r.classList.toggle("hi", i === this.hi));
      $$(".vrow", this.box)[this.hi]?.scrollIntoView({ block: "nearest" });
    } else if (e.key === "Enter" && this.hi >= 0 && this.rows[this.hi] && this.rows[this.hi].vin !== this.currentVin()) {
      e.preventDefault(); e.stopImmediatePropagation(); this.choose(this.hi);
    } else if (e.key === "Escape") { this.close(); }
  },
  currentVin() { const t = this.input ? this.term(this.input, this.opts) : ""; return (t || "").toUpperCase(); },
  choose(i) {
    const m = this.rows[i]; if (!m) return;
    this.fill(m.vin, m);
  },
  fill(vin, car) {
    const input = this.input, opts = this.opts || {};
    if (!input) return;
    if (opts.prefix) { const v = input.value, k = v.toLowerCase().lastIndexOf(opts.prefix); input.value = (k >= 0 ? v.slice(0, k) : v) + opts.prefix + vin; }
    else input.value = vin;
    input.dispatchEvent(new Event("change", { bubbles: true }));
    this.close();
    rememberVin(car || { vin });
    opts.onPick?.(vin, car || { vin });
  },
  pickOnMap() {
    const input = this.input, opts = this.opts; this.close();
    setMode("pickSlotFor", async (sid) => {
      let d; try { d = await GET(`/ops/slots/${encodeURIComponent(sid)}`); } catch { return; }
      if (!d.occupant) return toast(`${sid} is empty: click a blue (occupied) slot`, true);
      this.input = input; this.opts = opts; this.fill(d.occupant, { vin: d.occupant, slot_id: sid }); input.focus();
    });
    toast("Click the car's slot on the map");
  },
  close() { if (this.box) this.box.hidden = true; this.input = null; this.rows = []; clearTimeout(this.timer); },
};
window.addEventListener("resize", () => VinBox.close());
document.addEventListener("scroll", (e) => { if (VinBox.input && !VinBox.box.contains(e.target)) VinBox.close(); }, true);
