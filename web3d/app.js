// Yard Twin viewer: 3D stage + 2D map + rail, one shared vehicle store and selection.
// Frames: local ENU metres (x east, y north). three.js is y-up: ENU (x, y, z) -> three (x, z, -y).
// Car shapes: data/3d/cars.json (recon/cars.py), original parametric meshes sized from data/models.csv.
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { mergeGeometries } from "three/addons/utils/BufferGeometryUtils.js";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { buildWorld, daylight } from "./world.js";
import { buildCar } from "./carbuild.js";
import { loadCarModels, surfaceMaterial } from "./carmodels.js";
import { carrierGeometry, rampGeometry, deckSlot, loadPath } from "./carrier.js";

const D = "/3d/data/";
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const V = (x, y, z = 0) => new THREE.Vector3(x, z, -y);
const NC = '<span class="nc">not confirmed</span>';
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const j = async (u) => { const r = await fetch(u, { cache: "no-store" }); if (!r.ok) throw new Error((await r.text()).slice(0, 300)); return r.json(); };
const CAP = 7000;                       // instances per model
const GENERIC = "Generic";              // unidentified cars (imagery detections, unknown model)
const QS = new URLSearchParams(location.search);
const EMBED = QS.has("embed");          // inside the one-page app: no chrome, driven by postMessage
let look = QS.get("look") === "photo" ? "photo" : "clean";   // clean = reconstructed world (default), photo = imagery drape
if (EMBED) document.body.classList.add("embed");
const BOXES = QS.has("boxes");            // opt-in: box stand-ins for the far cars, for very weak computers

// ------------------------------------------------------------------ renderer, scene
const canvas = $("#c");
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: "high-performance" });
// adaptive resolution (Phase 7): start at up to 1.5x, drop towards 0.75x while the frame rate is under 50 fps
let PR_MAX = Math.min(devicePixelRatio, 1.5), pr = PR_MAX;
renderer.setPixelRatio(pr);
const scene = new THREE.Scene();
const SKY = new THREE.Color(0x0b0f14);
scene.background = SKY.clone();
scene.fog = new THREE.Fog(0x0b0f14, 1200, 3200);
const camera = new THREE.PerspectiveCamera(50, 1, 0.5, 6000);
const controls = new OrbitControls(camera, canvas);
Object.assign(controls, { maxPolarAngle: Math.PI / 2.05, enableDamping: true, dampingFactor: 0.08, enableZoom: false,
  minDistance: 2, maxDistance: 3000, rotateSpeed: 0.6, panSpeed: 0.8 });
// Zoom: our own wheel handler. OrbitControls moves a fixed step per wheel event, so trackpads (dozens of tiny
// events per gesture) jump and mouse wheels crawl. Here the step is proportional to the scroll/pinch amount,
// towards the point under the cursor, with no snapping. Pinch-zoom arrives as wheel + ctrlKey with small deltas.
function wheelFactor(e) {
  const dy = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 400 : 1);
  return Math.exp(Math.max(-250, Math.min(250, dy)) * (e.ctrlKey ? 0.012 : 0.0015));
}
const _zp = new THREE.Vector3(), _zr = new THREE.Raycaster(), _zpl = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
canvas.addEventListener("wheel", (e) => {
  e.preventDefault();
  const f = wheelFactor(e);
  if (view === "model" && modelView.ctl) {
    const c = modelView.cam, t = modelView.ctl.target, d = c.position.distanceTo(t), nd = Math.max(2.5, Math.min(25, d * f));
    c.position.sub(t).multiplyScalar(nd / d).add(t); return;
  }
  if (!(view === "orbit" || view === "top")) return;
  const b = canvas.getBoundingClientRect();
  _zr.setFromCamera(new THREE.Vector2(((e.clientX - b.left) / b.width) * 2 - 1, -((e.clientY - b.top) / b.height) * 2 + 1), camera);
  const hit = _zr.ray.intersectPlane(_zpl, _zp) ? _zp : controls.target;
  const d = camera.position.distanceTo(controls.target);
  const g = Math.max(controls.minDistance / d, Math.min(controls.maxDistance / d, f));
  camera.position.sub(hit).multiplyScalar(g).add(hit);
  controls.target.sub(hit).multiplyScalar(g).add(hit);
  if (view === "top") controls.target.y = 0;
}, { passive: false });
scene.environment = new THREE.PMREMGenerator(renderer).fromScene(new RoomEnvironment(), 0.04).texture;   // reflections for paint
const hemiPhoto = new THREE.HemisphereLight(0xffffff, 0x445060, 1.2); scene.add(hemiPhoto);
const sun = new THREE.DirectionalLight(0xffffff, 1.7); sun.position.set(-300, 600, 200); scene.add(sun);
const day = daylight(scene, renderer);
const SKY_DAY = 0xb8cfe2;

const G = { ground: new THREE.Group(), slots: new THREE.Group(), lanes: new THREE.Group(), bld: new THREE.Group(), alt: new THREE.Group(),
  graph: new THREE.Group(), oneway: new THREE.Group(), cars: new THREE.Group(), route: new THREE.Group(), ops: new THREE.Group(),
  world: new THREE.Group(), trees: new THREE.Group(), photo: new THREE.Group() };
Object.values(G).forEach((g) => scene.add(g));
G.alt.visible = G.graph.visible = G.oneway.visible = false;
let manifest, assets, markings, extent, cars, catalog, structures, groundImg;

// ------------------------------------------------------------------ car kit (geometry from cars.json)
function geom(part) {
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.Float32BufferAttribute(part.position, 3));
  g.setIndex(part.index); g.computeVertexNormals(); return g;
}
function wheelGeom(r, w, detail = true) {
  const tyre = new THREE.CylinderGeometry(r, r, w, detail ? 18 : 8, 1, !detail); tyre.rotateZ(Math.PI / 2);
  const rim = new THREE.CylinderGeometry(r * 0.62, r * 0.62, w + 0.012, detail ? 12 : 6); rim.rotateZ(Math.PI / 2);
  const parts = [tyre, rim];
  for (let k = 0; k < (detail ? 5 : 1); k++) { const s = new THREE.BoxGeometry(w + 0.02, r * 1.05, 0.05); s.rotateX(k * Math.PI / 5); parts.push(s); }
  const cols = [[0.05, 0.05, 0.055], [0.20, 0.21, 0.23]];
  parts.forEach((p, i) => { const c = cols[i === 0 ? 0 : 1], n = p.attributes.position.count; p.setAttribute("color", new THREE.Float32BufferAttribute(Array.from({ length: n * 3 }, (_, q) => c[q % 3]), 3)); });
  const ng = parts.map((p) => p.index ? p.toNonIndexed() : p);
  return mergeGeometries(ng);
}
const KIT = {};
// Cars are built procedurally (carbuild.js) from each model's real size, traced plan and measured side profile:
// crisp lofted bodies, glass, lamps, grille, cladding and alloy wheels. ?oldcars keeps the earlier traced meshes.
let MODELS = {};                         // measured models (carmodels.js); a car without one uses the parametric shape
function modelKit(name, m, src) {
  const q = MODELS[src], f = q.lod.fleet, T = MAT.surf;
  return { name, dims: m.dims_m, wheels: q.wheels, r: q.r, body: f.body, roof: f.roof, glass: f.glass, glassMat: T, wheelMat: T, wheel: f.wheel, neat: q,
    hero: q.lod.hero, mid: q.lod.mid, far: q.lod.far };
}
function carKit(name, m) {
  const src = name === GENERIC ? "Kiger" : name; if (MODELS[src]) return modelKit(name, m, src);
  const f = buildCar(name, m, "fleet"), h = buildCar(name, m, "hero"), d = buildCar(name, m, "mid"), fa = buildCar(name, m, "far");
  return { name, dims: m.dims_m, wheels: f.wheels, r: f.r, body: f.body, roof: f.roof, glass: f.glass, glassMat: MAT.trim, wheel: f.wheel,
    hero: { body: h.body, roof: h.roof, glass: h.glass, wheel: h.wheel },
    mid: { body: d.body, roof: d.roof, glass: d.glass, wheel: d.wheel },
    far: { body: fa.body, roof: fa.roof, glass: fa.glass, wheel: fa.wheel } };
}
function buildKit() {
  if (!QS.has("oldcars")) {
    for (const [name, m] of Object.entries(cars.models)) KIT[name] = carKit(name, m);
    KIT[GENERIC] = carKit(GENERIC, cars.models.Kiger); return;
  }
  for (const [name, m] of Object.entries(cars.models)) KIT[name] = kitFor(name, m.lods.lod2, m.lods.lod0, m.dims_m);
  // unidentified car: neutral shape of the Kiger proportions, drawn grey
  const k = cars.models.Kiger; KIT[GENERIC] = kitFor(GENERIC, k.lods.lod2, k.lods.lod1, k.dims_m);
}
// Real models (data/3d/cars/manifest.json, tools/car_assets/import_glb.py): merged into paint / roof / trim
// geometry so the fleet stays instanced. Scaled uniformly to the CSV length, set on the ground, front to -Z.
async function loadGlbKits() {
  let man; try { man = await j(D + "cars/manifest.json"); } catch { return; }
  for (const [name, m] of Object.entries(man)) {
    if (!cars.models[name]) continue;
    try {
      const g = await new GLTFLoader().loadAsync(D + m.file);
      let vc = false; g.scene.traverse((o) => { if (o.isMesh && o.geometry.attributes.color) vc = true; });
      const dims = cars.models[name].dims_m;
      const named = (sc) => { const o = {}; sc.traverse((x) => { if (x.isMesh) o[x.name.replace(/_\d+$/, "")] = x; }); return o; };
      if (named(g.scene).paint) {          // pre-split parts from tools/triposr/postprocess.py
        const full = kitFromParts(name, named(g.scene), dims, m);
        if (m.file_lod) { const gl = await new GLTFLoader().loadAsync(D + m.file_lod); const lod = kitFromParts(name, named(gl.scene), dims, m); lod.hero = full.hero; KIT[name] = lod; }
        else KIT[name] = full;
      } else if (m.vertex_colours || vc) {
        const full = kitFromVertexColours(name, g.scene, dims, m);
        if (m.file_lod) {                 // fleet instances use the decimated mesh, the hero / model view the full one
          const gl = await new GLTFLoader().loadAsync(D + m.file_lod);
          const lod = kitFromVertexColours(name, gl.scene, dims, m);
          lod.hero = full.hero; KIT[name] = lod;
        } else KIT[name] = full;
      } else KIT[name] = kitFromGlb(name, g.scene, dims, m);
    }
    catch (e) { console.warn("car model", name, e); }
  }
}
// Photo-fitted cars (tools/car_assets/shape_fit.py + bake.py, packaged by package_photo_cars.py): one textured mesh
// per model and paint, at real size, y-up, front to -Z (as fitted). The fleet draws the coarse _lod file (512 px texture); the
// selected car and the 3D-model view the full one. Paints with no fitted model keep the traced shape.
let PHOTO = { models: {} };
async function loadPhotoKits() {
  try { PHOTO = await j(D + "cars/photo/manifest.json"); } catch { return; }
  const one = async (f) => { const g = await new GLTFLoader().loadAsync(D + "cars/" + f); let mesh; g.scene.traverse((o) => { if (o.isMesh && !mesh) mesh = o; }); return mesh; };
  const jobs = [];
  for (const [model, pm] of Object.entries(PHOTO.models)) {
    if (!KIT[model]) continue;
    for (const [code, p] of Object.entries(pm.paints)) jobs.push((async () => {
      const lod = await one(p.file_lod); const geo = photoGeom(lod);
      const mat = (m) => { const t = m.material.map; t.anisotropy = 4; return new THREE.MeshBasicMaterial({ map: t, toneMapped: false }); };   // unlit: the photos already carry the studio light
      const empty = new THREE.BufferGeometry(); empty.setAttribute("position", new THREE.Float32BufferAttribute([0, 0, 0, 0, 0, 0, 0, 0, 0], 3));
      const base = KIT[model];
      const k = { name: model, dims: base.dims, wheels: [], r: base.r, body: geo, roof: empty, glass: empty, wheel: base.wheel, photo: { code, name: p.name, file: p.file },
        bodyMat: mat(lod), noWheels: true, hero: null };
      k.hero = { body: geo, roof: empty, glass: empty, wheel: base.hero.wheel, mat: k.bodyMat };
      KIT[model + "|" + code] = k;
      // full-detail mesh + 2048 px texture (~2 MB each): fetched only when a car of this paint is selected or shown
      // in the 3D-model view, not at start-up (all paints together are ~75 MB)
      k.loadFull = () => k.fullP ||= one(p.file).then((full) => { k.hero = { ...k.hero, body: photoGeom(full), mat: mat(full) }; k.full = true; })
        .catch((e) => { k.full = true; console.warn("photo car", p.file, e); });   // on failure keep the fleet mesh, no retry loop
    })().catch((e) => console.warn("photo car", p.file_lod, e)));
  }
  await Promise.all(jobs);
}
function photoGeom(mesh) {
  mesh.updateWorldMatrix(true, false);
  const g = mesh.geometry.clone().applyMatrix4(mesh.matrixWorld); g.computeBoundingBox();
  g.translate(0, -g.boundingBox.min.y, 0); g.computeVertexNormals(); return g;
}
// Image-to-3D meshes (tools/triposr): one mesh, colour per vertex, already oriented y-up / front -Z / real size
// by tools/triposr/postprocess.py. Triangles whose colour matches the dominant paint hue become the instanced
// paint part (stored as a grey shading factor, so instanceColor re-tints it to any paint); the top 8 % of the
// paint becomes the roof part (dual-tone); everything else keeps its own colour (glass, tyres, grille, lamps).
function kitFromParts(name, parts, dims, m) {
  const geo = (o) => {
    if (!o) { const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute([0, 0, 0, 0, 0, 0, 0, 0, 0], 3)); g.setAttribute("color", new THREE.Float32BufferAttribute(new Array(9).fill(1), 3)); return g; }
    o.updateWorldMatrix(true, false); let g = o.geometry.clone().applyMatrix4(o.matrixWorld);
    if (g.attributes.color && g.attributes.color.itemSize === 4) {     // RGBA -> RGB
      const c = g.attributes.color, a = new Float32Array(c.count * 3);
      for (let i = 0; i < c.count; i++) { a[i * 3] = c.getX(i); a[i * 3 + 1] = c.getY(i); a[i * 3 + 2] = c.getZ(i); }
      g.setAttribute("color", new THREE.BufferAttribute(a, 3));
    }
    g.computeVertexNormals(); return g;
  };
  const body = geo(parts.paint), roof = geo(parts.roof), trim = geo(parts.trim);
  { const c = trim.attributes.color; for (let i = 0; i < c.array.length; i++) { const v = c.array[i]; c.array[i] = v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); } }   // render colours are sRGB
  const box = new THREE.Box3(); [body, roof, trim].forEach((g) => { g.computeBoundingBox(); box.union(g.boundingBox); });
  const sz = box.getSize(new THREE.Vector3());
  const out = { name, dims, wheels: [], r: 0.31, body, roof, glass: trim, glassMat: MAT.trim, wheel: KIT[name].wheel, paintMat: MAT.paintVC,
    real: { source: m.source_file, license: m.license, w_err_mm: Math.round((sz.x - dims.width) * 1000), h_err_mm: Math.round((sz.y - dims.height) * 1000) } };
  out.hero = { body, roof, glass: trim, wheel: out.wheel };
  return out;
}
function kitFromVertexColours(name, root, dims, m) {
  root.updateMatrixWorld(true);
  const P = [], C = [];
  root.traverse((o) => {
    if (!o.isMesh) return;
    let g = o.geometry.clone().applyMatrix4(o.matrixWorld); g = g.index ? g.toNonIndexed() : g;
    P.push(g.attributes.position.array); C.push(g.attributes.color ? g.attributes.color.array : new Float32Array(g.attributes.position.count * 3).fill(0.5));
  });
  const pos = Float32Array.from(P.flatMap((a) => Array.from(a))), colRaw = C.flatMap((a) => Array.from(a));
  const cs = C[0] && C[0].BYTES_PER_ELEMENT === 1 ? 1 / 255 : (C[0] instanceof Uint16Array ? 1 / 65535 : 1);
  const col = Float32Array.from(colRaw, (v) => v * cs);
  const hsl = { h: 0, s: 0, l: 0 }, _cc = new THREE.Color();
  const n = pos.length / 9, triH = new Float32Array(n), triS = new Float32Array(n), triL = new Float32Array(n);
  for (let t = 0; t < n; t++) {
    let r = 0, gg = 0, b = 0; for (let k = 0; k < 3; k++) { r += col[t * 9 + k * 3]; gg += col[t * 9 + k * 3 + 1]; b += col[t * 9 + k * 3 + 2]; }
    _cc.setRGB(r / 3, gg / 3, b / 3, THREE.SRGBColorSpace).getHSL(hsl); triH[t] = hsl.h; triS[t] = hsl.s; triL[t] = hsl.l;
  }
  // dominant paint hue: circular mean of strongly saturated triangles
  let sx = 0, sy = 0, cnt = 0, lsum = 0;
  for (let t = 0; t < n; t++) if (triS[t] > 0.4 && triL[t] > 0.12 && triL[t] < 0.8) { sx += Math.cos(triH[t] * 2 * Math.PI); sy += Math.sin(triH[t] * 2 * Math.PI); cnt++; lsum += triL[t]; }
  const hue = (Math.atan2(sy, sx) / (2 * Math.PI) + 1) % 1, lMean = cnt ? lsum / cnt : 0.4;
  let H = 0; for (let i = 1; i < pos.length; i += 3) H = Math.max(H, pos[i]);
  const body = [], bodyC = [], roof = [], roofC = [], trim = [], trimC = [];
  for (let t = 0; t < n; t++) {
    const dh = Math.min(Math.abs(triH[t] - hue), 1 - Math.abs(triH[t] - hue));
    const isPaint = cnt > 0 && dh < 0.07 && triS[t] > 0.22 && triL[t] > 0.06;
    const tri = pos.subarray(t * 9, t * 9 + 9), c9 = col.subarray(t * 9, t * 9 + 9);
    if (isPaint) {
      const top = Math.min(tri[1], tri[4], tri[7]) > 0.92 * H;
      const shade = Math.min(1.6, triL[t] / lMean);           // light/shadow of the render, applied to any paint
      const dst = top ? roof : body, dc = top ? roofC : bodyC;
      dst.push(...tri); for (let k = 0; k < 3; k++) dc.push(shade, shade, shade);
    } else { trim.push(...tri); trimC.push(...c9); }
  }
  const mk = (p, c) => { const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(p, 3));
    g.setAttribute("color", new THREE.Float32BufferAttribute(c, 3)); g.computeVertexNormals(); return g; };
  const bg = mk(body, bodyC), rg = mk(roof, roofC), tg = mk(trim, trimC);
  const box = new THREE.Box3().setFromArray(pos), sz = box.getSize(new THREE.Vector3());
  const out = { name, dims, wheels: [], r: 0.31, body: bg, roof: rg, glass: tg, glassMat: MAT.trim, wheel: KIT[name].wheel,
    paintMat: MAT.paintVC, noWheels: true,
    real: { source: m.source_file, license: m.license, w_err_mm: Math.round((sz.x - dims.width) * 1000), h_err_mm: Math.round((sz.y - dims.height) * 1000),
            paint_share: Math.round(100 * body.length / Math.max(1, pos.length)) } };
  out.hero = { body: bg, roof: rg, glass: tg, wheel: out.wheel };
  return out;
}
function kitFromGlb(name, root, dims, m) {
  root.rotation.y = (m.rotate_y_deg || 0) * Math.PI / 180; root.updateMatrixWorld(true);
  const parts = [];                                   // {geom (non-indexed, position only), mat}
  root.traverse((o) => {
    if (!o.isMesh) return;
    const mats = Array.isArray(o.material) ? o.material : [o.material];
    let g = o.geometry.clone().applyMatrix4(o.matrixWorld);
    const groups = Array.isArray(o.material) && g.groups.length ? g.groups : [{ start: 0, count: g.index ? g.index.count : g.attributes.position.count, materialIndex: 0 }];
    g = g.index ? g.toNonIndexed() : g;
    for (const gr of groups) {
      const pos = g.attributes.position.array.slice(gr.start * 3, (gr.start + gr.count) * 3);
      const ng = new THREE.BufferGeometry(); ng.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
      parts.push({ geom: ng, mat: mats[gr.materialIndex] || mats[0] });
    }
  });
  // orient: longest horizontal axis -> Z
  let box = new THREE.Box3(); parts.forEach((p) => box.union(new THREE.Box3().setFromBufferAttribute(p.geom.attributes.position)));
  let sz = box.getSize(new THREE.Vector3());
  if (sz.x > sz.z) { parts.forEach((p) => p.geom.rotateY(Math.PI / 2)); box = new THREE.Box3(); parts.forEach((p) => box.union(new THREE.Box3().setFromBufferAttribute(p.geom.attributes.position))); sz = box.getSize(new THREE.Vector3()); }
  const s = dims.length / sz.z, c = box.getCenter(new THREE.Vector3());
  parts.forEach((p) => { p.geom.translate(-c.x, -box.min.y, -c.z); p.geom.scale(s, s, s); });
  const H = sz.y * s;
  // paint material: named paint/body, else the largest-area coloured material
  const area = new Map();
  for (const p of parts) { const a = p.geom.attributes.position.array; let t = 0;
    for (let i = 0; i < a.length; i += 9) { const ax = a[i + 3] - a[i], ay = a[i + 4] - a[i + 1], az = a[i + 5] - a[i + 2], bx = a[i + 6] - a[i], by = a[i + 7] - a[i + 1], bz = a[i + 8] - a[i + 2];
      t += Math.hypot(ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx) / 2; }
    area.set(p.mat, (area.get(p.mat) || 0) + t); }
  const named = [...area.keys()].find((mm) => /paint|body|carpaint|exterior/i.test(mm.name || ""));
  const paint = named || [...area.entries()].filter(([mm]) => !mm.transparent && (mm.opacity ?? 1) > 0.9).sort((a, b) => b[1] - a[1])[0]?.[0];
  const body = [], roof = [], trim = [];
  for (const p of parts) {
    const a = p.geom.attributes.position.array;
    if (p.mat === paint) {
      const lo = [], hi = [];
      for (let i = 0; i < a.length; i += 9) ((Math.min(a[i + 1], a[i + 4], a[i + 7]) > 0.9 * H) ? hi : lo).push(...a.slice(i, i + 9));
      body.push(lo); roof.push(hi);
    } else {
      const col = (p.mat.color || new THREE.Color(0x222222)).clone(), cols = new Float32Array(a.length);
      if (p.mat.transparent || (p.mat.opacity ?? 1) < 0.9) col.set(0x141c26);
      for (let i = 0; i < a.length; i += 3) { cols[i] = col.r; cols[i + 1] = col.g; cols[i + 2] = col.b; }
      const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(a, 3)); g.setAttribute("color", new THREE.Float32BufferAttribute(cols, 3)); trim.push(g);
    }
  }
  const mk = (arrs) => { const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(arrs.flat(), 3)); g.computeVertexNormals(); return g; };
  const tg = trim.length ? mergeGeometries(trim) : new THREE.BufferGeometry(); if (trim.length) tg.computeVertexNormals();
  const out = { name, dims, wheels: [], r: 0.31, body: mk(body), roof: mk(roof), glass: tg, glassMat: MAT.trim, wheel: KIT[name].wheel,
    real: { source: m.source_file, license: m.license, w_err_mm: Math.round((sz.x * s - dims.width) * 1000), h_err_mm: Math.round((H - dims.height) * 1000) } };
  out.hero = { body: out.body, roof: out.roof, glass: tg, wheel: out.wheel };
  return out;
}
function kitFor(name, lod, hero, dims) {
  return { name, dims, wheels: lod.wheels, r: lod.wheel_r, body: geom(lod.body), roof: geom(lod.roof), glass: geom(lod.glass),
    wheel: wheelGeom(lod.wheel_r, lod.wheel_w, false),
    hero: { body: geom(hero.body), roof: geom(hero.roof), glass: geom(hero.glass), wheel: wheelGeom(hero.wheel_r, hero.wheel_w, true) } };
}
const MAT = {
  paint: new THREE.MeshPhysicalMaterial({ roughness: 0.38, metalness: 0.15, clearcoat: 1, clearcoatRoughness: 0.08, envMapIntensity: 0.6 }),
  lod: new THREE.MeshStandardMaterial({ roughness: 0.5, metalness: 0.1, envMapIntensity: 0.35 }),
  paintVC: new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.4, metalness: 0.1, envMapIntensity: 0.35 }),
  glass: new THREE.MeshStandardMaterial({ color: 0x141c26, roughness: 0.1, metalness: 0.2, envMapIntensity: 0.8 }),
  wheel: new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.7, envMapIntensity: 0.3 }),
  fsd: new THREE.MeshStandardMaterial({ color: 0x7c8794, roughness: 0.6, transparent: true, opacity: 0.85 }),
  surf: surfaceMaterial(new THREE.MeshStandardMaterial({ vertexColors: true, envMapIntensity: 0.8, shadowSide: THREE.DoubleSide })),
  trim: new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.25, metalness: 0.3, envMapIntensity: 0.9, side: THREE.DoubleSide }),
};

// ------------------------------------------------------------------ fleet: dense instancing per model
const _pm = new THREE.Matrix4(), _frus = new THREE.Frustum(), _sph = new THREE.Sphere(new THREE.Vector3(), 3.5);
const icOf = (im) => im.instanceColor || im.userData.ic;    // paint colours (kept aside while the FSD view greys the cars)
const _m4 = new THREE.Matrix4(), _q = new THREE.Quaternion(), _e = new THREE.Euler(0, 0, 0, "YXZ"), _p = new THREE.Vector3(), _s = new THREE.Vector3(1, 1, 1), _c = new THREE.Color();
function paintHex(name, model) { if (!name) return assets.default_colour; if (name.startsWith("#")) return name; return assets.colours_by_model?.[model]?.[name] || assets.colours[name] || assets.default_colour; }
function roofHex(paint, model) { if (!paint || !paint.endsWith("dual-tone")) return paintHex(paint, model); return assets.roof_by_model?.[model]?.[paint] || assets.roof_colours[paint] || assets.roof_fallback; }

// low-detail car: lower body + cabin boxes fitted to the kit's size
const _lodCache = new Map();
function lodGeom(k) {
  const key = k.body.uuid; if (_lodCache.has(key)) return _lodCache.get(key);
  k.body.computeBoundingBox(); (k.roof.computeBoundingBox(), 0);
  const b = k.body.boundingBox.clone().union(k.roof.boundingBox), s = b.getSize(new THREE.Vector3()), c = b.getCenter(new THREE.Vector3());
  const lower = new THREE.BoxGeometry(s.x, s.y * 0.55, s.z); lower.translate(c.x, b.min.y + s.y * 0.275, c.z);
  const cabin = new THREE.BoxGeometry(s.x * 0.86, s.y * 0.45, s.z * 0.5); cabin.translate(c.x, b.min.y + s.y * 0.775, c.z - s.z * 0.03);
  for (const g of [lower, cabin]) { g.deleteAttribute("uv"); }
  const g = mergeGeometries([lower, cabin]); _lodCache.set(key, g); return g;
}
function lodPhotoMat(k) { return new THREE.MeshStandardMaterial({ color: k.bodyMat?.color?.clone?.() || new THREE.Color(0xd9dde2), roughness: 0.5, metalness: 0.3 }); }

class Fleet {
  constructor(group) {
    this.R = [80, 300]; this.regroupAll = true; this.lastPm = new Float32Array(16); this.lastRegroup = 0;
    this.part = {}; this.rec = new Map(); this.moving = new Set(); this.dirty = new Set(); this._hidden = null; this.group = group;
    for (const name of Object.keys(KIT)) if (!KIT[name].photo) this.partFor(name);
  }
  // one instanced set per kit; photo-textured kits (one per model + paint) are made when first needed and grow
  partFor(pk) {
    let P = this.part[pk]; if (P) return P;
    const k = KIT[pk]; P = this.part[pk] = { k, n: 0, keys: [], cap: 0 };
    this.build(P, k.photo ? 128 : CAP); return P;
  }
  // Per-car detail by distance (each car on its own, every frame the camera moves): within R[0] of the camera the
  // full car, within R[1] the "mid" build, beyond that the "far" build: all three are the same rendered car (paint,
  // glass, lamps, wheels), the further ones with fewer sections and the parts too small to see at that distance left
  // out. Cars outside the view are not drawn at all; only the near cars cast shadows. The record of every car (its
  // matrices and paint) lives in plain arrays (P.M, P.WM, P.CB, P.CR); the three bands are compact copies of the
  // cars in view, rebuilt in regroup().
  build(P, cap) {
    const k = P.k, WN = k.wheels.length, grow = (a, n) => { const b = new Float32Array(n); if (a) b.set(a.subarray(0, Math.min(a.length, n))); return b; };
    P.M = grow(P.M, cap * 16); P.WM = grow(P.WM, cap * WN * 16); P.CB = grow(P.CB, cap * 3); P.CR = grow(P.CR, cap * 3);
    if (!P.bi || P.bi.length < cap) { P.bi = new Int8Array(cap).fill(-1); P.bj = new Int32Array(cap); }
    const pm = k.photo ? k.bodyMat : k.paintMat || MAT.paint, gm = k.glassMat || MAT.glass;
    const mk = (g, mat, n, colour, im0) => { const im = new THREE.InstancedMesh(g, mat, n); im.count = 0; im.frustumCulled = false;
      if (im0) im.instanceMatrix = im0.instanceMatrix; else im.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
      if (colour) { im.setColorAt(0, _c.set(0xffffff)); im.instanceColor.setUsage(THREE.DynamicDrawUsage); }
      im.userData.mat0 = mat; this.group.add(im); return im; };
    if (P.band) for (const B of P.band) for (const im of [B.body, B.roof, B.glass, B.wheel]) { this.group.remove(im); im.dispose(); }
    const full = k, mid = k.mid || full, far = k.far || mid;
    P.band = [full, mid, far].map((G, b) => {
      const box = BOXES && b === 2, body = mk(box ? lodGeom(k) : G.body, box ? (k.photo ? lodPhotoMat(k) : MAT.lod) : pm, cap, !k.photo);
      const B = { body, roof: mk(G.roof, pm, cap, !k.photo, body), glass: mk(G.glass, gm, cap, false, body), wheel: mk(G.wheel, k.wheelMat || MAT.wheel, cap * WN, false), n: 0, box };
      for (const im of [B.body, B.roof, B.glass, B.wheel]) { im.castShadow = b === 0; im.userData.band = b; }
      return B;
    });
    P.cap = cap; this.regroupAll = true; if (this.fsd) this.setFsd(true);
  }
  // the car drawn as the hero (selected) is left out of the fleet
  get hidden() { return this._hidden; }
  set hidden(v) { if (v !== this._hidden) { this._hidden = v; this.regroupAll = true; } }
  model(m) { return KIT[m] ? m : GENERIC; }
  // kit for a car: the photo-fitted model in that exact paint if there is one, else the traced shape tinted to the paint
  kitKey(model, colour) { const c = PHOTO.models[model]?.colours?.[colour]; return c && KIT[model + "|" + c] ? model + "|" + c : model; }
  set(key, d) {           // d: {model, x, y, h, colour, info, v, gear, steer}
    let r = this.rec.get(key), keep = null;
    const model = this.model(d.model ?? r?.model);
    const pk = this.kitKey(model, d.colour !== undefined ? d.colour : r?.colour);
    if (r && (r.model !== model || r.pk !== pk)) { keep = r; this.remove(key); r = null; }
    if (!r) {
      const P = this.partFor(pk);
      if (P.n >= P.cap) { if (P.k.photo) this.build(P, P.cap * 2); else return null; }
      r = keep ? Object.assign(keep, { model, pk, i: P.n++ }) :
          { key, model, pk, i: P.n++, x: d.x, y: d.y, h: d.h || 0, roll: 0, pitch: 0, steer: 0, spin: 0, v: 0, gear: "P", info: {},
            fx: d.x, fy: d.y, fh: d.h || 0, tx: d.x, ty: d.y, th: d.h || 0, t0: 0, dur: 0, last: 0 };
      P.keys[r.i] = key; this.rec.set(key, r); if (keep && keep.dur) this.moving.add(key);
      this.colour(r, d.colour ?? null, d.roof);
      this.write(r); this.regroupAll = true;
    } else if (d.colour !== undefined && d.colour !== r.colour) this.colour(r, d.colour, d.roof);
    if (d.info) Object.assign(r.info, d.info);
    return r;
  }
  colour(r, paint, roofName) {
    const P = this.part[r.pk]; r.colour = paint;
    const hex = r.model === GENERIC && !paint ? "#8a929b" : paintHex(paint, r.model);
    r.hex = hex; r.roofHex = roofHex(paint, r.model);
    if (P.k.photo) return;                 // the texture is the paint
    _c.set(hex).toArray(P.CB, r.i * 3); _c.set(r.roofHex).toArray(P.CR, r.i * 3);
    const b = P.bi[r.i];
    if (b >= 0) { const B = P.band[b], j = P.bj[r.i], cb = icOf(B.body), cr = icOf(B.roof);
      cb.array.set(P.CB.subarray(r.i * 3, r.i * 3 + 3), j * 3); cr.array.set(P.CR.subarray(r.i * 3, r.i * 3 + 3), j * 3);
      cb.needsUpdate = cr.needsUpdate = true; }
  }
  // target position from the live feed: interpolate from where the car is drawn now
  target(r, x, y, h, dur) {
    const now = performance.now();
    if (!r.last || Math.hypot(x - r.x, y - r.y) > 60) { Object.assign(r, { x, y, h, fx: x, fy: y, fh: h, tx: x, ty: y, th: h, dur: 0 }); this.write(r); }
    else { Object.assign(r, { fx: r.x, fy: r.y, fh: r.h, tx: x, ty: y, th: h, t0: now, dur }); this.moving.add(r.key); }
    r.last = now;
  }
  write(r) {
    const P = this.part[r.pk], i = r.i, a = -r.h * Math.PI / 180, A = P.M, o = i * 16;
    const hide = this.hidden === r.key;
    if (r.roll || r.pitch) {
      _e.set(-r.pitch * Math.PI / 180, a, r.roll * Math.PI / 180); _q.setFromEuler(_e);
      _m4.compose(_p.set(r.x, r.z || 0, -r.y), _q, hide ? _s.set(0, 0, 0) : _s.set(1, 1, 1));
      _m4.toArray(A, o);
    } else {
      const ca = Math.cos(a), sa = Math.sin(a), k = hide ? 0 : 1;
      A[o] = ca * k; A[o + 1] = 0; A[o + 2] = -sa * k; A[o + 3] = 0; A[o + 4] = 0; A[o + 5] = k; A[o + 6] = 0; A[o + 7] = 0;
      A[o + 8] = sa * k; A[o + 9] = 0; A[o + 10] = ca * k; A[o + 11] = 0; A[o + 12] = r.x; A[o + 13] = r.z || 0; A[o + 14] = -r.y; A[o + 15] = 1;
    }
    // wheels: car yaw (+ steer on the front pair) then spin about the axle
    const WN = P.k.wheels.length, W = P.WM, ca = Math.cos(a), sa = Math.sin(a), sb = Math.sin(-r.spin), cb = Math.cos(-r.spin), k = hide ? 0 : 1;
    P.k.wheels.forEach((w, q) => {
      const A2 = a + (w[2] < 0 ? r.steer * Math.PI / 180 : 0), cA = Math.cos(A2), sA = Math.sin(A2), o = (i * WN + q) * 16;
      W[o] = cA * k; W[o + 1] = 0; W[o + 2] = -sA * k; W[o + 3] = 0;
      W[o + 4] = sA * sb * k; W[o + 5] = cb * k; W[o + 6] = cA * sb * k; W[o + 7] = 0;
      W[o + 8] = sA * cb * k; W[o + 9] = -sb * k; W[o + 10] = cA * cb * k; W[o + 11] = 0;
      W[o + 12] = r.x + ca * w[0] + sa * w[2]; W[o + 13] = w[1] + (r.z || 0) + (r.pitch ? w[2] * Math.sin(r.pitch * Math.PI / 180) : 0); W[o + 14] = -r.y - (-sa * w[0] + ca * w[2]); W[o + 15] = 1;
    });
    // a car already drawn: update its copy in its band at once (a car that has moved into view or to another
    // distance band is picked up by the next regroup)
    const b = P.bi[i];
    if (b >= 0) { const B = P.band[b], j = P.bj[i];
      B.body.instanceMatrix.array.set(A.subarray(o, o + 16), j * 16);
      B.wheel.instanceMatrix.array.set(W.subarray(i * WN * 16, (i + 1) * WN * 16), j * WN * 16);
      B.dirty = true; }
  }
  remove(key) {
    const r = this.rec.get(key); if (!r) return;
    const P = this.part[r.pk], last = P.n - 1, WN = P.k.wheels.length;
    if (r.i !== last) {        // move the last car into the hole
      const lk = P.keys[last], lr = this.rec.get(lk);
      P.M.copyWithin(r.i * 16, last * 16, last * 16 + 16);
      P.WM.copyWithin(r.i * WN * 16, last * WN * 16, (last + 1) * WN * 16);
      P.CB.copyWithin(r.i * 3, last * 3, last * 3 + 3); P.CR.copyWithin(r.i * 3, last * 3, last * 3 + 3);
      lr.i = r.i; P.keys[r.i] = lk;
    }
    P.n--; P.keys.length = P.n; this.rec.delete(key); this.moving.delete(key); this.regroupAll = true;
  }
  clear() { for (const P of Object.values(this.part)) P.n = 0, P.keys = []; this.rec.clear(); this.moving.clear(); this.regroupAll = true; }
  // detail radii (m) for the near (full) and mid bands; set by the frame loop from the view and the speed of the computer
  setRadii(r0, r1) { if (r0 !== this.R[0] || r1 !== this.R[1]) { this.R = [r0, r1]; this.regroupAll = true; } }
  // compact the cars in view into the three bands; only when the camera, the radii or the set of cars changed
  // (moving cars update their own copies in write()), and at least every second so moving cars change band
  flush(cam) {
    const now = performance.now();
    cam.updateMatrixWorld(); _pm.multiplyMatrices(cam.projectionMatrix, cam.matrixWorldInverse);
    let moved = false; const e = _pm.elements, l = this.lastPm;
    for (let q = 0; q < 16; q++) if (Math.abs(e[q] - l[q]) > 1e-5) { moved = true; break; }
    if (moved || this.regroupAll || this.dirty.size || now - this.lastRegroup > 1000) { l.set(e); this.regroup(cam); this.lastRegroup = now; }
    else for (const P of Object.values(this.part)) for (const B of P.band) if (B.dirty) {
      B.body.instanceMatrix.needsUpdate = B.wheel.instanceMatrix.needsUpdate = true; B.dirty = false; }
    this.regroupAll = false; this.dirty.clear();
  }
  regroup(cam) {
    _frus.setFromProjectionMatrix(_pm);
    const cx = cam.position.x, cy = cam.position.y, cz = cam.position.z, R0 = this.R[0] * this.R[0], R1 = this.R[1] * this.R[1];
    const hidden = this.hidden && this.rec.get(this.hidden);
    for (const P of Object.values(this.part)) {
      const WN = P.k.wheels.length, M = P.M, W = P.WM, bands = P.band, col = !P.k.photo;
      for (const B of bands) B.n = 0;
      for (let i = 0; i < P.n; i++) {
        const o = i * 16, x = M[o + 12], y = M[o + 13], z = M[o + 14];
        if (hidden && this.part[hidden.pk] === P && hidden.i === i) { P.bi[i] = -1; continue; }
        _sph.center.set(x, y + 0.8, z);
        const d2 = (x - cx) ** 2 + (y - cy) ** 2 + (z - cz) ** 2;
        if (d2 > 900 && !_frus.intersectsSphere(_sph)) { P.bi[i] = -1; continue; }    // out of view (cars within 30 m kept for their shadows)
        const b = d2 < R0 ? 0 : d2 < R1 ? 1 : 2, B = bands[b], j = B.n++;
        P.bi[i] = b; P.bj[i] = j;
        B.body.instanceMatrix.array.set(M.subarray(o, o + 16), j * 16);
        B.wheel.instanceMatrix.array.set(W.subarray(i * WN * 16, (i + 1) * WN * 16), j * WN * 16);
        if (col) { icOf(B.body).array.set(P.CB.subarray(i * 3, i * 3 + 3), j * 3); icOf(B.roof).array.set(P.CR.subarray(i * 3, i * 3 + 3), j * 3); }
      }
      for (const B of bands) {
        B.body.count = B.roof.count = B.glass.count = B.n; B.wheel.count = B.box ? 0 : B.n * WN;
        if (B.box) B.roof.count = B.glass.count = 0;
        B.body.instanceMatrix.needsUpdate = B.wheel.instanceMatrix.needsUpdate = true;
        if (col) icOf(B.body).needsUpdate = icOf(B.roof).needsUpdate = true;
        B.dirty = false;
      }
    }
  }
  get count() { return this.rec.size; }
  setFsd(on) {
    this.fsd = on;
    for (const P of Object.values(this.part)) for (const B of P.band) for (const im of [B.body, B.roof]) {
      if (on && im.material !== MAT.fsd) { im.userData.ic = im.instanceColor; im.instanceColor = null; im.material = MAT.fsd; }
      else if (!on && im.material === MAT.fsd) { im.instanceColor = im.userData.ic; im.userData.ic = null; im.material = im.userData.mat0; if (im.instanceColor) im.instanceColor.needsUpdate = true; }
    }
  }
}

// trucks (car carriers): simple instanced proxy
// Car carriers (carrier.js): tractor + two-deck trailer, ramps lowered at the bay. Loaded cars stay on the truck
// (r.cargo) and move with it; they go when the truck leaves.
class Trucks {
  constructor(group) {
    const d = assets.types.TRUCK || { w: 2.6, l: 18, h: 4 }; this.d = d;
    const mat = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.55, metalness: 0.25, envMapIntensity: 0.5 });
    const mk = (g) => { const im = new THREE.InstancedMesh(g, mat, 300); im.count = 0; im.frustumCulled = false; group.add(im); return im; };
    this.im = mk(carrierGeometry(d)); this.down = mk(rampGeometry(d, true)); this.up = mk(rampGeometry(d, false));
    this.idx = new Map(); this.keys = []; this.pose = new Map(); this.cargo = new Map();
  }
  set(id, x, y, h, info = {}) {
    let i = this.idx.get(id); if (i === undefined) { i = this.keys.length; this.keys.push(id); this.idx.set(id, i); }
    const old = this.pose.get(id) || {};
    const P = { ...old, x, y, h, ...Object.fromEntries(Object.entries(info).filter(([, v]) => v != null)), v: (old.v || 0) + 1 };
    this.pose.set(id, P); this.draw(i, P);
    this.im.count = this.down.count = this.up.count = this.keys.length;
    this.fill(id);
  }
  draw(i, P) {
    _m4.compose(_p.set(P.x, 0, -P.y), _q.setFromAxisAngle(new THREE.Vector3(0, 1, 0), -P.h * Math.PI / 180), _s.set(1, 1, 1));
    this.im.setMatrixAt(i, _m4);
    const atBay = P.status === "AT_BAY" || P.status === "LOADING";
    this.down.setMatrixAt(i, atBay ? _m4 : _m4.clone().scale(_s.set(0, 0, 0)));
    _m4.compose(_p.set(P.x, 0, -P.y), _q, _s.set(1, 1, 1));
    this.up.setMatrixAt(i, atBay ? _m4.clone().scale(_s.set(0, 0, 0)) : _m4);
    for (const m of [this.im, this.down, this.up]) m.instanceMatrix.needsUpdate = true;
  }
  // truck frame -> ENU
  toWorld(P, lx, lz) { const a = -P.h * Math.PI / 180, c = Math.cos(a), s = Math.sin(a); return [P.x + lx * c + lz * s, P.y + lx * s - lz * c]; }
  toLocal(P, x, y) { const a = -P.h * Math.PI / 180, c = Math.cos(a), s = Math.sin(a), dx = x - P.x, dy = y - P.y; return [dx * c + dy * s, dx * s - dy * c]; }
  // a car told to stand where a truck is waits behind it instead (cars never drive into the truck)
  keepOut(x, y) {
    for (const P of this.pose.values()) {
      const [lx, lz] = this.toLocal(P, x, y), L = this.d.l / 2;
      if (Math.abs(lx) < this.d.w / 2 + 0.8 && lz > -L - 0.5 && lz < L + 3.5) return this.toWorld(P, lx < 0 ? -1.6 : 1.6, L + 7);
    }
    return null;
  }
  // stand-ins for cars that were loaded before this page opened (count from the truck message)
  fill(id) {
    const P = this.pose.get(id), have = this.cargo.get(id) || new Map(); this.cargo.set(id, have);
    const n = Math.min(P.loaded || 0, 7);
    for (let k = 1; k <= n; k++) if (!have.has(k)) {
      const key = `cargo:${id}:${k}`, r = fleet.set(key, { model: GENERIC, x: P.x, y: P.y, h: P.h, colour: null, info: { status: "LOADED", truck: id } });
      if (r) { r.cargo = { tid: id, k }; have.set(k, key); placeCargo(r, P); }
    }
  }
  load(vin, id, k) {
    const P = this.pose.get(id); if (!P) { fleet.remove(vin); return; }
    const have = this.cargo.get(id) || new Map(); this.cargo.set(id, have);
    k = k || have.size + 1;
    const prev = have.get(k); if (prev && prev !== vin) fleet.remove(prev);
    let r = fleet.rec.get(vin);
    if (!r) { const [x, y] = this.toWorld(P, 1.6, this.d.l / 2 + 9); r = fleet.set(vin, { model: undefined, x, y, h: P.h, info: { status: "LOADED" } }); if (!r) return; }
    fleet.moving.delete(vin); r.trip = null; r.info.status = "LOADED"; r.info.truck = id;
    const [lx, lz] = this.toLocal(P, r.x, r.y);
    const slot = deckSlot(k, this.d), pts = loadPath([lx, 0, lz], slot, this.d);
    const segs = []; let tot = 0; for (let i = 1; i < pts.length; i++) { const l = Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1], pts[i][2] - pts[i - 1][2]); segs.push(l); tot += l; }
    r.cargo = { tid: id, k, pts, segs, tot, s: 0, t0: performance.now() }; have.set(k, vin);
  }
  remove(id) {
    for (const key of (this.cargo.get(id) || new Map()).values()) { fleet.remove(key); if (selKey === key) select(null); }
    this.cargo.delete(id); this.pose.delete(id);
    const i = this.idx.get(id); if (i === undefined) return; const last = this.keys.length - 1;
    if (i !== last) { for (const m of [this.im, this.down, this.up]) { m.getMatrixAt(last, _m4); m.setMatrixAt(i, _m4); } this.keys[i] = this.keys[last]; this.idx.set(this.keys[i], i); }
    this.keys.pop(); this.idx.delete(id); this.im.count = this.down.count = this.up.count = this.keys.length;
    for (const m of [this.im, this.down, this.up]) m.instanceMatrix.needsUpdate = true;
  }
  clear() { for (const id of [...this.pose.keys()]) this.remove(id); this.keys = []; this.idx.clear(); this.im.count = this.down.count = this.up.count = 0; }
  // per frame: cars driving up the ramps, and loaded cars following their truck
  step(dt) {
    for (const [id, have] of this.cargo) {
      const P = this.pose.get(id); if (!P) continue;
      for (const key of have.values()) {
        const r = fleet.rec.get(key); if (!r || !r.cargo) continue;
        const c = r.cargo;
        if (c.pts && c.s < c.tot) { c.s = Math.min(c.tot, 3.2 * (performance.now() - c.t0) / 1000); r.v = 3; r.spin += dt * 3 / 0.3; placeCargo(r, P); }   // wall-clock pace: ~3 m/s
        else if (c.pv !== P.v) placeCargo(r, P);
      }
    }
  }
}
// where a cargo car is drawn: along its loading path, or parked in its deck position
function placeCargo(r, P) {
  const c = r.cargo, d = trucks.d;
  let pos, ahead;
  if (c.pts && c.s < c.tot) {
    const at = (s) => { let i = 0; while (i < c.segs.length - 1 && s > c.segs[i]) s -= c.segs[i++]; const t = c.segs[i] ? Math.min(1, s / c.segs[i]) : 1, a = c.pts[i], b = c.pts[i + 1];
      return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]; };
    pos = at(c.s); ahead = at(Math.min(c.tot, c.s + 1.6));
    if (Math.hypot(ahead[0] - pos[0], ahead[2] - pos[2]) < 0.05) ahead = [pos[0], pos[1], pos[2] - 1];
  } else { pos = deckSlot(c.k, d); ahead = [pos[0], pos[1], pos[2] - 1]; r.v = 0; c.pts = null; }
  const [x, y] = trucks.toWorld(P, pos[0], pos[2]), [ax, ay] = trucks.toWorld(P, ahead[0], ahead[2]);
  const run = Math.hypot(ax - x, ay - y);
  r.x = r.tx = x; r.y = r.ty = y; r.z = pos[1];
  r.h = r.th = (Math.atan2(ax - x, ay - y) * 180 / Math.PI + 360) % 360;
  r.pitch = run > 0.05 ? -Math.atan2(ahead[1] - pos[1], run) * 180 / Math.PI : 0;
  r.roll = 0; r.steer = 0; c.pv = P.v; fleet.write(r);
}
let fleet, trucks;

// ------------------------------------------------------------------ hero car (selected, full detail, roll/pitch/steer/spin)
const hero = { group: new THREE.Group(), key: null, model: null, parts: null };
scene.add(hero.group);
// showroom paint: base coat + clear coat (sharp reflections over the colour)
function heroPaint(hex, k) {
  return new THREE.MeshPhysicalMaterial({ color: hex, vertexColors: !!k.paintMat, roughness: 0.32, metalness: 0.2, clearcoat: 1, clearcoatRoughness: 0.05, envMapIntensity: 0.8 });
}
function buildHero(r) {
  hero.group.clear(); hero.key = r?.key || null; hero.model = r?.model || null;
  if (!r) { fleet && (fleet.hidden = null); return; }
  const k = KIT[r.pk] || KIT[r.model];
  if (k?.photo && !k.full) k.loadFull().then(() => { if (hero.key === r.key) buildHero(fleet.rec.get(r.key) || r); });
  const body = new THREE.Mesh(k.hero.body, k.photo ? k.hero.mat : heroPaint(r.hex, k));
  const roof = new THREE.Mesh(k.hero.roof, heroPaint(r.roofHex, k));
  const glass = new THREE.Mesh(k.hero.glass, k.glassMat || MAT.glass);
  const chassis = new THREE.Group(); chassis.add(body, roof, glass);
  const wheels = k.wheels.map((w) => { const pivot = new THREE.Group(); pivot.position.set(w[0], w[1], w[2]); const m = new THREE.Mesh(k.hero.wheel, k.wheelMat || MAT.wheel); pivot.add(m); hero.group.add(pivot); return { pivot, m, front: w[2] < 0 }; });
  // selection marker: a pulsing ring drawn over everything around the car, and a pin bobbing above the roof
  const sel = new THREE.MeshBasicMaterial({ color: 0x3ea6ff, transparent: true, opacity: 0.9, depthWrite: false, depthTest: false });
  const ring = new THREE.Mesh(new THREE.RingGeometry(k.dims.length * 0.6, k.dims.length * 0.68, 64), sel);
  ring.rotation.x = -Math.PI / 2; ring.position.y = 0.08; ring.renderOrder = 20;
  const pin = new THREE.Mesh(new THREE.ConeGeometry(0.35, 0.8, 16).rotateX(Math.PI), sel); pin.renderOrder = 21;
  pin.position.y = k.dims.height + 1.4;
  hero.group.add(chassis, ring, pin); hero.parts = { chassis, wheels, ring, pin };
  fleet.hidden = r.key; fleet.write(r);
  if (r.key.length === 17) uploadedModel(r.key, k.dims).then((g) => {
    if (!g || hero.key !== r.key) return;
    chassis.clear(); chassis.add(g); for (const w of wheels) w.pivot.visible = false;      // the upload has its own wheels
  });
}
// a .glb uploaded for this VIN, its variant or its model (/ops/assets): drawn for the selected car, scaled to the
// catalogue length, longest horizontal axis along the car, wheels on the ground
const uploadCache = new Map();
async function uploadedModel(vin, dims) {
  let info; try { info = await j(`/ops/vehicles/${vin}`); } catch { return null; }
  const url = info?.asset?.url; if (!url) return null;
  if (!uploadCache.has(url)) uploadCache.set(url, new GLTFLoader().loadAsync(url).then((gl) => gl.scene).catch(() => null));
  const src = await uploadCache.get(url); if (!src) return null;
  const g = src.clone(true), box = new THREE.Box3().setFromObject(g), sz = box.getSize(new THREE.Vector3());
  const pivot = new THREE.Group(); pivot.add(g);
  if (sz.x > sz.z) g.rotation.y = Math.PI / 2;
  const b2 = new THREE.Box3().setFromObject(pivot), s2 = b2.getSize(new THREE.Vector3()), c = b2.getCenter(new THREE.Vector3());
  const k = dims.length / Math.max(s2.z, 1e-3);
  g.position.sub(c); g.position.y += s2.y / 2;
  pivot.scale.setScalar(k);
  pivot.traverse((o) => { if (o.isMesh) o.castShadow = true; });
  toast(`Uploaded 3D model ${info.asset.asset_id} (${info.asset.scope}) shown for ${vin}`);
  return pivot;
}
function updateHero() {
  const r = hero.key && fleet.rec.get(hero.key); if (!r || !hero.parts) return;
  hero.group.position.set(r.x, r.z || 0, -r.y); hero.group.rotation.set(0, -r.h * Math.PI / 180, 0);
  hero.parts.chassis.rotation.set(-r.pitch * Math.PI / 180, 0, r.roll * Math.PI / 180, "YXZ");
  for (const w of hero.parts.wheels) { w.pivot.rotation.y = w.front ? r.steer * Math.PI / 180 : 0; w.m.rotation.x = -r.spin; }
  const t = performance.now() / 1000, d = camera.position.distanceTo(hero.group.position), big = Math.max(1, d / 60);
  hero.parts.ring.scale.setScalar(big * (1 + 0.06 * Math.sin(t * 4))); hero.parts.ring.material.opacity = 0.65 + 0.3 * Math.sin(t * 4);
  hero.parts.pin.position.y = hero.parts.pin.userData.y0 ??= hero.parts.pin.position.y; hero.parts.pin.position.y += 0.25 * Math.sin(t * 3) + (big - 1) * 2;
  hero.parts.pin.scale.setScalar(big);
}

// ------------------------------------------------------------------ static scene
async function loadScene() {
  [manifest, assets, markings, cars, catalog] = await Promise.all([D + "manifest.json", D + "assets.json", D + "markings.json", D + "cars.json", "/catalog"].map(j));
  extent = manifest.extent;
  const [x0, y0, x1, y1] = extent;
  const tex = await new THREE.TextureLoader().loadAsync(D + manifest.files.ground.path);
  tex.colorSpace = THREE.SRGBColorSpace; tex.anisotropy = renderer.capabilities.getMaxAnisotropy(); groundImg = tex.image;
  const plane = new THREE.Mesh(new THREE.PlaneGeometry(x1 - x0, y1 - y0), new THREE.MeshLambertMaterial({ map: tex, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 }));
  plane.rotation.x = -Math.PI / 2; plane.position.copy(V((x0 + x1) / 2, (y0 + y1) / 2, 0)); plane.receiveShadow = true; G.photo.add(plane);
  const outer = new THREE.Mesh(new THREE.PlaneGeometry(9000, 9000), new THREE.MeshLambertMaterial({ color: 0x2a3138 }));
  outer.rotation.x = -Math.PI / 2; outer.position.y = -4; scene.add(outer); G.outer = outer;
  const conf = { confirmed: 0x3fcf8e, probable: 0xf2cc60, unverified: 0xa371f7, manual: 0x3ea6ff };
  G.slotsConf = lineRings(markings.slots.map((s) => s[4]), markings.slots.map((s) => s[3] ? conf[s[2]] || 0xffffff : 0x555555), 0.06);
  G.slotsPaint = paintRings(markings.slots.filter((s) => s[3]).map((s) => s[4]), 0.12, 0.09);   // clean look: white painted bay lines
  G.slots.add(G.slotsConf, G.slotsPaint);
  G.alt.add(lineRings(markings.alt_layout.slots.map((s) => s[1]), markings.alt_layout.slots.map(() => 0x3ea6ff), 0.07));
  const lp = [];
  for (const l of markings.lanes) for (let i = 1; i < l.length; i++) lp.push(V(l[i - 1][0], l[i - 1][1], 0.08), V(l[i][0], l[i][1], 0.08));
  G.laneLines = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(lp), new THREE.LineBasicMaterial({ color: 0x7fd3ff, transparent: true, opacity: 0.7 }));
  G.lanes.add(G.laneLines);
  if (markings.boundary) G.lanes.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(markings.boundary.map((p) => V(p[0], p[1], 0.1))), new THREE.LineBasicMaterial({ color: 0xffb340 })));
  for (const a of markings.loading_areas || []) {
    const m = new THREE.Mesh(shapeGeom(a.ring), new THREE.MeshBasicMaterial({ color: 0xffb340, transparent: true, opacity: 0.3, depthWrite: false }));
    m.rotation.x = -Math.PI / 2; m.position.y = 0.06; G.lanes.add(m);
    G.lanes.add(new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints(a.ring.map((p) => V(p[0], p[1], 0.12))), new THREE.LineBasicMaterial({ color: 0xffb340 })));
  }
  for (const b of markings.bays) if (b.ring) {
    const m = new THREE.Mesh(shapeGeom(b.ring), new THREE.MeshBasicMaterial({ color: 0xff7f0e, transparent: true, opacity: 0.45, depthWrite: false }));
    m.rotation.x = -Math.PI / 2; m.position.y = 0.05; G.lanes.add(m);
  }
  structures = await j(D + "structures.json");
  G.bldPhoto = new THREE.Group(); G.bld.add(G.bldPhoto);
  const bm = new THREE.MeshStandardMaterial({ color: 0xc9cfd6, roughness: 0.9 });
  for (const s of structures) {
    const m = new THREE.Mesh(new THREE.ExtrudeGeometry(shapeFrom(s.outer, s.holes), { depth: s.h, bevelEnabled: false }), bm);
    m.rotation.x = -Math.PI / 2; m.castShadow = m.receiveShadow = true; G.bldPhoto.add(m);
  }
  try {
    const w = await j(D + "world/world.json");
    W = buildWorld(w, { base: D, anisotropy: renderer.capabilities.getMaxAnisotropy() });
    G.world.add(W.ground, W.roads, W.marks); G.bld.add(W.bld); G.trees.add(W.trees); worldInfo = w;
  } catch (e) { console.warn("world.json missing (python -m recon.world); photo look only", e); look = "photo"; }
  setLook(look);
  const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
  camera.position.copy(V(cx - 250, cy - 420, 380)); controls.target.copy(V(cx, cy, 0)); controls.update();
  if (!QS.has("oldcars")) MODELS = await loadCarModels(D + "cars/models/");
  buildKit();
  if (QS.has("oldcars")) await loadGlbKits();
  // the hull models (data/3d/cars/manifest.json) draw every car, tinted per car from its catalogue paint;
  // ?photo=1 switches back to the photo-textured cars (one model per paint)
  if (new URLSearchParams(location.search).has("photo")) await loadPhotoKits();
  fleet = new Fleet(G.cars); trucks = new Trucks(G.cars);
}
function shapeFrom(outer, holes) {
  const s = new THREE.Shape(outer.map((p) => new THREE.Vector2(p[0], p[1])));
  for (const h of holes || []) s.holes.push(new THREE.Path(h.map((p) => new THREE.Vector2(p[0], p[1]))));
  return s;
}
function paintRings(rings, width, y) {
  // closed rings as thin white quads (painted bay lines that stay visible up close)
  const pos = [], idx = [], hw = width / 2;
  for (const r of rings) { const l = [...r, r[0]]; for (let i = 1; i < l.length; i++) {
    const [ax, ay] = l[i - 1], [bx, by] = l[i], L = Math.hypot(bx - ax, by - ay); if (L < 1e-3) continue;
    const nx = (-(by - ay) / L) * hw, ny = ((bx - ax) / L) * hw, k = pos.length / 3;
    pos.push(ax + nx, y, -(ay + ny), ax - nx, y, -(ay - ny), bx - nx, y, -(by - ny), bx + nx, y, -(by + ny)); idx.push(k, k + 1, k + 2, k, k + 2, k + 3);
  } }
  const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3)); g.setIndex(idx); g.computeVertexNormals();
  return new THREE.Mesh(g, new THREE.MeshStandardMaterial({ color: 0xeeeeea, roughness: 0.6, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -4 }));
}
let W = null, worldInfo = null;
function setLook(l) {
  look = l === "photo" || !W ? "photo" : "clean";
  const clean = look === "clean", fsd = view === "fsd", ground = layerOn("ground") !== false;
  G.world.visible = clean && ground && !fsd; G.photo.visible = !clean && ground && !fsd;
  if (W) W.bld.visible = clean; if (G.bldPhoto) G.bldPhoto.visible = !clean;
  G.trees.visible = clean && !fsd && layerOn("trees") !== false;
  if (G.slotsConf) { G.slotsConf.visible = !clean; G.slotsPaint.visible = clean; }
  if (G.laneLines) G.laneLines.visible = !clean || fsd;
  if (G.outer) G.outer.visible = !clean || fsd;
  day.set(clean && !fsd); hemiPhoto.visible = sun.visible = !clean || fsd;
  renderer.toneMapping = clean && !fsd ? THREE.ACESFilmicToneMapping : THREE.NoToneMapping;
  const bg = fsd ? 0x05070a : clean ? SKY_DAY : 0x0b0f14;
  scene.background.set(bg); scene.fog.color.set(bg);
  scene.fog.near = fsd ? 60 : clean ? 900 : 1200; scene.fog.far = fsd ? 260 : clean ? 4200 : 3200;
  $$("#lookSeg button").forEach((b) => b.classList.toggle("on", b.dataset.look === look));
}
function shapeGeom(outer) { return new THREE.ShapeGeometry(shapeFrom(outer, [])); }
function lineRings(rings, colours, z) {
  const pos = [], col = [];
  rings.forEach((r, k) => { const c = new THREE.Color(colours[k]);
    for (let i = 0; i < r.length; i++) { const a = r[i], b = r[(i + 1) % r.length]; pos.push(a[0], z, -a[1], b[0], z, -b[1]); col.push(c.r, c.g, c.b, c.r, c.g, c.b); } });
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3)); g.setAttribute("color", new THREE.Float32BufferAttribute(col, 3));
  return new THREE.LineSegments(g, new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, opacity: 0.75 }));
}

// ------------------------------------------------------------------ data sources
let src = "live", ws = null, simTime = "", wsSpeed = 0;
async function startLive() {
  fleet.clear(); trucks.clear(); stopTrips();
  const s = await j("/3d/snapshot");
  const F = s.fields, ix = Object.fromEntries(F.map((f, i) => [f, i]));
  for (const v of s.vehicles) {
    const r = fleet.set(v[0], { model: v[ix.model], x: v[1], y: v[2], h: v[3], colour: v[ix.colour], info: { status: v[ix.status], slot: v[ix.slot], age: v[ix.age_days], variant: v[ix.variant], roof: v[ix.roof] } });
    if (r) r.last = 0;
  }
  for (const t of s.trucks || []) if (t.x != null && t.status !== "OUT") trucks.set(t.truck_id, t.x, t.y, t.heading || 0, { status: t.status, loaded: t.loaded });
  simTime = s.sim_time || ""; connectWS(); refreshSide();
}
function connectWS() {
  if (ws) { ws.onclose = null; ws.close(); }
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/live`);
  ws.onmessage = (ev) => {
    if (src !== "live") return;
    const b = JSON.parse(ev.data); if (b.t) simTime = b.t; wsSpeed = b.speed || 0;
    for (const m of b.msgs) applyLive(m);
  };
  ws.onclose = () => { if (src === "live") setTimeout(connectWS, 2000); };
}
function applyLive(m) {
  if (m.k === "pos" && m.x != null) {
    if (fleet.rec.get(m.vin)?.cargo) return;                  // on a truck: it moves with the truck
    if (m.st !== "PARKED") { const o = trucks.keepOut(m.x, m.y); if (o) [m.x, m.y] = o; }
    const r = fleet.set(m.vin, { model: m.model, x: m.x, y: m.y, h: m.h || 0, colour: m.colour, info: { status: m.st, slot: m.slot ?? undefined, roof: m.roof } });
    if (!r) return;
    if (m.st === "PARKED") { Object.assign(r, { v: 0, gear: "P", steer: 0 }); fleet.target(r, m.x, m.y, m.h || 0, 0.6); }
    else { if (m.v != null) r.v = m.v; if (m.gear) r.gear = m.gear === "F" ? "D" : m.gear; if (m.steer != null) r.steerT = m.steer; fleet.target(r, m.x, m.y, m.h || 0, 0.32); }
  } else if (m.k === "loaded") trucks.load(m.vin, m.truck_id, m.deck_pos);       // drives up the ramp onto its deck position
  else if (m.k === "truck") {
    if (m.status === "OUT") trucks.remove(m.truck_id);
    else if (m.x != null) trucks.set(m.truck_id, m.x, m.y, m.heading || 0, { status: m.status, loaded: m.loaded });
    else if (trucks.pose.has(m.truck_id)) { const P = trucks.pose.get(m.truck_id); trucks.set(m.truck_id, P.x, P.y, P.h, { status: m.status, loaded: m.loaded }); }
  }
  else if (m.k === "overlay") { clearTimeout(opsTimer); opsTimer = setTimeout(refreshOps, 400); }
  else if (m.k === "layout") setTimeout(() => location.reload(), 1500);
}
async function loadDetections() {
  fleet.clear(); trucks.clear(); stopTrips();
  const s = await j(D + "snapshot_detections.json");
  for (const v of s.vehicles) fleet.set("det:" + v[0], { model: GENERIC, x: v[1], y: v[2], h: v[3], colour: null, info: { source: "imagery detection", slot: v[7], body: v[5] } });
  simTime = "imagery reference date"; refreshSide();
}
// replay of the event log, positions interpolated like live
const R = { ev: [], t0: 0, t1: 0, t: 0, i: 0, playing: false, meta: {} };
async function loadReplay() {
  const q = new URLSearchParams({ from: $("#rpFrom").value, to: $("#rpTo").value, types: "VDS_ENTRY,PARKED,MOVE,PICKED,LOADED,TRUCK_IN,TRUCK_OUT" });
  $("#rpInfo").textContent = "loading…";
  const r = await j("/events?" + q);
  R.ev = r.events.map((e) => ({ ...e, ms: Date.parse(e.ts + "Z") }));
  R.t0 = R.ev.length ? R.ev[0].ms : 0; R.t1 = R.ev.length ? R.ev[R.ev.length - 1].ms : 0; R.meta = {};
  $("#rpInfo").textContent = `${R.ev.length.toLocaleString()} events`; seek(R.t0);
}
function seek(t) { fleet.clear(); trucks.clear(); R.i = 0; R.t = t; advance(t, true); }
function advance(t, jump) {
  while (R.i < R.ev.length && R.ev[R.i].ms <= t) {
    const e = R.ev[R.i++], p = e.payload_json ? JSON.parse(e.payload_json) : {};
    if (e.event_type === "VDS_ENTRY" && e.vin) R.meta[e.vin] = p;
    const meta = R.meta[e.vin] || {};
    if (e.event_type === "LOADED") { trucks.load(e.vin || "", p.truck_id, p.deck_pos); const r = fleet.rec.get(e.vin || ""); if (jump && r?.cargo?.pts) r.cargo.s = r.cargo.tot; continue; }
    if (e.event_type === "TRUCK_OUT") { if (p.truck_id) trucks.remove(p.truck_id); continue; }
    if (e.x == null) continue;
    if (p.truck_id && e.event_type === "TRUCK_IN") { trucks.set(p.truck_id, e.x, e.y, p.heading || 0, { status: p.stage === "at_bay" ? "AT_BAY" : "WAITING" }); continue; }
    if (e.vin && e.vin.length === 17) {
      const r = fleet.set(e.vin, { model: meta.model, x: e.x, y: e.y, h: p.heading || 0, colour: meta.colour, info: { status: e.event_type, variant: meta.variant } });
      if (r) { if (p.v != null) r.v = p.v; if (p.steer != null) r.steerT = p.steer; fleet.target(r, e.x, e.y, p.heading ?? r.h, jump ? 0 : 0.25); }
    }
  }
  simTime = new Date(t).toISOString().slice(0, 19);
  $("#rpSlider").value = R.t1 > R.t0 ? Math.round(1000 * (t - R.t0) / (R.t1 - R.t0)) : 0;
}

// ------------------------------------------------------------------ per-frame motion (interpolation + driving model visuals)
function stepMoving(now, dt) {
  for (const key of fleet.moving) {
    const r = fleet.rec.get(key); if (!r) { fleet.moving.delete(key); continue; }
    if (r.trip) continue;
    const u = r.dur > 0 ? Math.min(1, (now - r.t0) / (r.dur * 1000)) : 1;
    const px = r.x, py = r.y, ph = r.h;
    r.x = r.fx + (r.tx - r.fx) * u; r.y = r.fy + (r.ty - r.fy) * u;
    let dh = ((r.th - r.fh + 540) % 360) - 180; r.h = (r.fh + dh * u + 360) % 360;
    const ds = Math.hypot(r.x - px, r.y - py), sign = r.gear === "R" ? -1 : 1;
    r.spin += sign * ds / KIT[r.model].r;
    const steerT = r.steerT ?? 0; r.steer += (steerT - r.steer) * Math.min(1, dt * 6);
    // body roll / pitch from the motion actually drawn: a_lat = v * yaw rate, a_long = dv/dt (sim time scaled out)
    const vNow = dt > 0 ? ds / dt : 0, yaw = dt > 0 ? (((r.h - ph + 540) % 360) - 180) * Math.PI / 180 / dt : 0;
    const aLat = Math.max(-4, Math.min(4, vNow * yaw)), aLong = Math.max(-4, Math.min(4, dt > 0 ? (vNow - (r.vDraw || 0)) / dt : 0));
    r.vDraw = vNow;
    r.roll += (-0.9 * aLat * 0.25 - r.roll) * Math.min(1, dt * 4); r.pitch += (0.6 * aLong * 0.15 - r.pitch) * Math.min(1, dt * 4);
    if (u >= 1 && now - r.last > 1500) { r.roll = r.pitch = 0; r.steer = 0; if (r.info.status === "PARKED") r.v = 0; fleet.moving.delete(key); }
    fleet.write(r);
  }
}

// trajectory playback (route planner / demo): exact driving-model samples from /route
const trips = []; let tripClock = 0, tripRate = 1;
function stopTrips() { for (const t of trips) fleet.remove(t.key); trips.length = 0; G.route.clear(); }
function startTrips(list, rate = 1) {
  for (const t of trips) fleet.remove(t.key); trips.length = 0;
  const paints = catalog.colours.map((c) => c.paint);
  list.forEach((tr, n) => {
    const F = Object.fromEntries(tr.fields.map((f, i) => [f, i])), s0 = tr.samples[0];
    const paint = tr.paint || paints[(n * 7 + 3) % paints.length];
    const key = `route:${n}`;
    const r = fleet.set(key, { model: tr.model || GENERIC, x: s0[F.e], y: s0[F.n], h: s0[F.h], colour: paint, info: { status: "route", from: tr.frm || tr.slot, to: tr.to } });
    if (!r) return;
    r.trip = true; fleet.moving.add(key);
    const cum = [0]; for (let k = 1; k < tr.samples.length; k++) cum.push(cum[k - 1] + Math.hypot(tr.samples[k][F.e] - tr.samples[k - 1][F.e], tr.samples[k][F.n] - tr.samples[k - 1][F.n]));
    trips.push({ key, tr, F, i: 0, cum });
  });
  tripClock = 0; tripRate = rate;
}
function stepTrips(dt) {
  if (!trips.length) return;
  tripClock += dt * tripRate;
  let done = true;
  for (const T of trips) {
    const r = fleet.rec.get(T.key); if (!r) continue;
    const S = T.tr.samples, F = T.F;
    while (T.i < S.length - 2 && S[T.i + 1][F.t] <= tripClock) T.i++;
    const a = S[T.i], b = S[Math.min(T.i + 1, S.length - 1)];
    const u = b[F.t] > a[F.t] ? Math.max(0, Math.min(1, (tripClock - a[F.t]) / (b[F.t] - a[F.t]))) : 1;
    const L = (k) => a[F[k]] + (b[F[k]] - a[F[k]]) * u;
    let dh = ((b[F.h] - a[F.h] + 540) % 360) - 180;
    Object.assign(r, { x: L("e"), y: L("n"), h: (a[F.h] + dh * u + 360) % 360, steer: L("steer"), roll: L("roll"), pitch: L("pitch"), spin: L("spin"), v: L("v"),
      gear: Math.abs(L("v")) < 0.01 ? (tripClock < S[0][F.t] + 0.01 || tripClock < (T.tr.wait_s || 0) ? "P" : "N") : (a[F.gear] === "R" ? "R" : "D") });
    if (tripClock < S[S.length - 1][F.t]) done = false;
    fleet.write(r);
  }
  if (done && tripClock > 1e9) stopTrips();
}

// ------------------------------------------------------------------ selection (shared by 3D, 2D, hover card, other tabs)
let selKey = null;
const bc = "BroadcastChannel" in window ? new BroadcastChannel("yard-twin") : null;
bc && (bc.onmessage = (e) => { if (e.data?.type === "select" && e.data.vin !== selKey && fleet.rec.get(e.data.vin)) select(e.data.vin, { fly: true, quiet: true }); });
function select(key, opt = {}) {
  selKey = key;
  const r = key && fleet.rec.get(key);
  if (hero.key && hero.key !== key) { const old = fleet.rec.get(hero.key); fleet.hidden = null; if (old) fleet.write(old); }
  buildHero(r || null);
  if (r && opt.fly) flyTo(r);
  if (r && !opt.quiet && bc && key.length === 17) bc.postMessage({ type: "select", vin: key });
  if (!opt.quiet) post({ type: "select", vin: r ? key : null, model: r?.model, x: r?.x, y: r?.y });
  renderSel(); SP.sync?.();
  if (!r && (view === "chase" || view === "fsd")) setView("orbit");
}
function flyTo(r) {
  if (view === "2d") { map2d.cx = r.x; map2d.cy = r.y; map2d.scale = Math.max(map2d.scale, 6); return; }
  controls.target.copy(V(r.x, r.y, 0)); camera.position.copy(V(r.x - 18, r.y - 26, 20));
}
const vinCache = new Map();
async function vinInfo(key) {
  if (key.length !== 17) return null;
  if (vinCache.has(key)) return vinCache.get(key);
  const p = j(`/vin/${key}`).catch(() => null); vinCache.set(key, p);
  setTimeout(() => vinCache.delete(key), 15000); return p;
}
function priceOf(model, variant) {
  const v = catalog.variants.find((x) => x.model === model && x.variant === variant);
  return v ? (v.price_lakh != null ? `₹${v.price_lakh} lakh ${v.price_basis || ""}` : NC) : NC;
}
function cardHtml(r, v) {
  const info = r.info || {};
  const model = v?.model || (r.model !== GENERIC ? r.model : null);
  const variant = v?.variant || info.variant;
  const paint = v?.colour || r.colour;
  const roof = v?.roof_colour ?? info.roof;
  const moving = fleet.moving.has(r.key) || r.trip;
  const rows = [
    ["Model", model ? esc(model) : (r.model === GENERIC ? "unidentified (imagery)" : NC)],
    ["Variant", variant ? esc(variant) : NC],
    ["Colour", paint ? `<i class="sw" style="background:${r.hex}"></i>${esc(paint)}` : NC],
  ];
  if (paint && paint.endsWith("dual-tone")) rows.push(["Roof", `<i class="sw" style="background:${r.roofHex}"></i>${roof ? esc(roof) : "black (name " + NC + ")"}`]);
  rows.push(["Status", esc(v?.status || info.status || "—")], ["Slot", esc(v?.slot_id || info.slot || "—")]);
  if (v?.age_days != null || info.age != null) rows.push(["Age", `${v?.age_days ?? info.age} d`]);
  if (model && variant) rows.push(["Price", priceOf(model, variant)]);
  if (moving) rows.push(["Speed", `${(Math.abs(r.v || r.vDraw || 0) * 3.6).toFixed(1)} km/h · ${r.gear}`], ["Steer", `${(r.steer || 0).toFixed(0)}°`]);
  const title = r.key.length === 17 ? `<span class="vin">${esc(r.key)}</span>` : esc(r.key);
  return `<div><b>${title}</b></div><div class="kv">${rows.map(([k, x]) => `<span>${k}</span><span>${x}</span>`).join("")}</div>`;
}
async function renderSel() {
  const r = selKey && fleet.rec.get(selKey);
  if (!r) { $("#sel").innerHTML = "Hover a car to see it; click to select. Or search a VIN."; $("#sel").className = "muted"; return; }
  $("#sel").className = ""; $("#sel").innerHTML = cardHtml(r, null);
  const v = await vinInfo(selKey); if (selKey === r.key) $("#sel").innerHTML = cardHtml(r, v) + `<div class="row"><button id="selChase">Chase</button><button id="selFsd">FSD view</button><button id="selClear">Clear</button></div>`;
  $("#selChase") && ($("#selChase").onclick = () => setView("chase"));
  $("#selFsd") && ($("#selFsd").onclick = () => setView("fsd"));
  $("#selClear") && ($("#selClear").onclick = () => select(null));
}

// spatial lookup for hover / click (no per-triangle raycasts over thousands of instances)
let grid = null, gridT = 0;
function nearest(x, y, maxD = 3.2) {
  const now = performance.now();
  if (!grid || now - gridT > 400) { grid = new Map(); gridT = now; for (const r of fleet.rec.values()) { const k = `${Math.floor(r.x / 8)},${Math.floor(r.y / 8)}`; (grid.get(k) || grid.set(k, []).get(k)).push(r); } }
  let best = null, bd = maxD;
  const cx = Math.floor(x / 8), cy = Math.floor(y / 8);
  for (let a = -1; a <= 1; a++) for (let b = -1; b <= 1; b++) for (const r of grid.get(`${cx + a},${cy + b}`) || []) {
    const d = Math.hypot(r.x - x, r.y - y); if (d < bd) { bd = d; best = r; }
  }
  return best;
}
const ray = new THREE.Raycaster(), plane07 = new THREE.Plane(new THREE.Vector3(0, 1, 0), -0.7), _hit = new THREE.Vector3();
function groundAt(ev, el) {
  const b = el.getBoundingClientRect();
  if (el === map2d.canvas) return map2d.toWorld(ev.clientX - b.left, ev.clientY - b.top);
  ray.setFromCamera(new THREE.Vector2(((ev.clientX - b.left) / b.width) * 2 - 1, -((ev.clientY - b.top) / b.height) * 2 + 1), camera);
  return ray.ray.intersectPlane(plane07, _hit) ? [_hit.x, -_hit.z] : null;
}
let hoverKey = null, hoverT = 0, pinned = false;
function onHover(ev) {
  if (pinned) return;
  const now = performance.now(); if (now - hoverT < 40) return; hoverT = now;
  const el = ev.currentTarget, p = groundAt(ev, el);
  const r = p && nearest(p[0], p[1]);
  const box = $("#hover");
  if (!r) { box.hidden = true; hoverKey = null; el.style.cursor = ""; return; }
  el.style.cursor = "pointer";
  const st = $("#stage").getBoundingClientRect();
  box.style.left = Math.min(ev.clientX - st.left + 16, st.width - 290) + "px"; box.style.top = Math.min(ev.clientY - st.top + 14, st.height - 200) + "px";
  if (hoverKey !== r.key) {
    hoverKey = r.key; box.innerHTML = cardHtml(r, null); box.hidden = false;
    setTimeout(async () => { if (hoverKey !== r.key) return; const v = await vinInfo(r.key); if (hoverKey === r.key && v) box.innerHTML = cardHtml(r, v); }, 180);
  }
}
let downAt = null;
for (const el of [canvas, $("#map2d")]) {
  el.addEventListener("pointermove", onHover);
  el.addEventListener("pointerleave", () => { if (!pinned) { $("#hover").hidden = true; hoverKey = null; } });
  el.addEventListener("pointerdown", (e) => (downAt = [e.clientX, e.clientY]));
  el.addEventListener("pointerup", (ev) => {
    if (!downAt || Math.hypot(ev.clientX - downAt[0], ev.clientY - downAt[1]) > 4) return;      // a drag, not a click
    const p = groundAt(ev, el), r = p && nearest(p[0], p[1]);
    if (r) { select(r.key); pinned = false; $("#hover").classList.remove("pinned"); }
    else if (pinned) { pinned = false; $("#hover").classList.remove("pinned"); $("#hover").hidden = true; }
  });
}
$("#find").onsubmit = (e) => { e.preventDefault(); const k = $("#vin").value.trim().toUpperCase(); if (fleet.rec.get(k)) select(k, { fly: true }); else toast(`${k || "VIN"} is not in this view`); };

// ------------------------------------------------------------------ 2D map (same store, same selection)
// Top view (plan) sprites: drawn once per model + paint from cars.json "plan" (traced profile zones and the
// real width), cached, then blitted rotated. Front of the sprite points up.
const SPR = new Map(), SPR_PX = 24;          // px per metre in the sprite
function topSprite(model, hex, roof) {
  const key = model + hex + roof; let c = SPR.get(key); if (c) return c;
  const m = cars.models[model]; if (!m || !m.plan) return null;
  const { length: L, width: W } = m.dims_m, pl = m.plan, Wp = W * SPR_PX, Lp = L * SPR_PX;
  c = document.createElement("canvas"); c.width = Math.ceil(Wp) + 4; c.height = Math.ceil(Lp) + 4;
  const g = c.getContext("2d"); g.translate(c.width / 2, 2);
  const hw = (u) => { const i = Math.min(pl.u.length - 1, Math.round(u * (pl.u.length - 1))); return pl.half[i] * Wp / 2; };
  const outline = (s0, s1, f = 1) => { g.beginPath(); const n = 24;
    for (let k = 0; k <= n; k++) { const u = s0 + (s1 - s0) * k / n; g.lineTo(hw(u) * f, u * Lp); }
    for (let k = n; k >= 0; k--) { const u = s0 + (s1 - s0) * k / n; g.lineTo(-hw(u) * f, u * Lp); } g.closePath(); };
  // tyres peeking out at the sides
  g.fillStyle = "#111"; for (const u of pl.wheels) { g.fillRect(-Wp / 2 - 1, u * Lp - 0.33 * SPR_PX, 3, 0.66 * SPR_PX); g.fillRect(Wp / 2 - 2, u * Lp - 0.33 * SPR_PX, 3, 0.66 * SPR_PX); }
  // body paint with a soft centre highlight
  outline(0, 1); const gr = g.createLinearGradient(-Wp / 2, 0, Wp / 2, 0);
  const sh = new THREE.Color(hex); const dk = "#" + sh.clone().multiplyScalar(0.62).getHexString(), lt = "#" + sh.clone().lerp(new THREE.Color("#ffffff"), 0.18).getHexString();
  gr.addColorStop(0, dk); gr.addColorStop(0.5, lt); gr.addColorStop(1, dk); g.fillStyle = gr; g.fill();
  g.strokeStyle = "rgba(0,0,0,.55)"; g.lineWidth = 1; g.stroke();
  // hood crease lines
  g.strokeStyle = "rgba(0,0,0,.18)"; g.beginPath(); g.moveTo(-Wp * 0.22, Lp * 0.04); g.lineTo(-Wp * 0.18, pl.glass[0] * Lp); g.moveTo(Wp * 0.22, Lp * 0.04); g.lineTo(Wp * 0.18, pl.glass[0] * Lp); g.stroke();
  // glass (windscreen .. rear glass), then the roof panel on top in the roof colour
  outline(pl.glass[0], pl.glass[1], 0.84); g.fillStyle = "#18212b"; g.fill();
  outline(pl.roof[0], pl.roof[1], 0.80); g.fillStyle = roof; g.fill(); g.strokeStyle = "rgba(0,0,0,.35)"; g.stroke();
  // mirrors at the windscreen base
  g.fillStyle = dk; const um = pl.glass[0] + 0.04; for (const sx of [-1, 1]) g.fillRect(sx > 0 ? hw(um) - 1 : -hw(um) - 0.18 * SPR_PX + 1, um * Lp, 0.18 * SPR_PX, 0.1 * SPR_PX);
  // lamps
  g.fillStyle = "#e9eef5"; g.fillRect(-Wp * 0.42, 1, Wp * 0.22, 2); g.fillRect(Wp * 0.20, 1, Wp * 0.22, 2);
  g.fillStyle = "#c0262d"; g.fillRect(-Wp * 0.44, Lp - 3, Wp * 0.18, 2); g.fillRect(Wp * 0.26, Lp - 3, Wp * 0.18, 2);
  SPR.set(key, c); return c;
}

const map2d = {
  canvas: $("#map2d"), cx: 0, cy: 0, scale: 0.8, paths: null, drag: null,
  init() {
    const [x0, y0, x1, y1] = extent; this.cx = (x0 + x1) / 2; this.cy = (y0 + y1) / 2;
    const P = (pts, close) => { const p = new Path2D(); pts.forEach((q, i) => (i ? p.lineTo(q[0], q[1]) : p.moveTo(q[0], q[1]))); if (close) p.closePath(); return p; };
    const slots = new Path2D(), slotsBad = new Path2D();
    for (const s of markings.slots) (s[3] ? slots : slotsBad).addPath(P(s[4], true));
    const lanes = new Path2D(); for (const l of markings.lanes) lanes.addPath(P(l));
    const bld = new Path2D(); for (const s of structures) bld.addPath(P(s.outer, true));
    this.paths = { slots, slotsBad, lanes, bld, boundary: markings.boundary ? P(markings.boundary, true) : null,
      loading: (markings.loading_areas || []).map((a) => P(a.ring, true)), bays: markings.bays.filter((b) => b.ring).map((b) => P(b.ring, true)) };
    const c = this.canvas;
    c.addEventListener("pointerdown", (e) => { this.drag = [e.clientX, e.clientY, this.cx, this.cy]; c.setPointerCapture(e.pointerId); });
    c.addEventListener("pointermove", (e) => { if (!this.drag || !(e.buttons & 1)) return; const [sx, sy, cx, cy] = this.drag; this.cx = cx - (e.clientX - sx) / this.scale; this.cy = cy + (e.clientY - sy) / this.scale; });
    c.addEventListener("pointerup", () => (this.drag = null));
    c.addEventListener("wheel", (e) => {          // zoom about the cursor, proportional to scroll / pinch (same as 3D)
      e.preventDefault();
      const b = c.getBoundingClientRect(), [wx, wy] = this.toWorld(e.clientX - b.left, e.clientY - b.top);
      this.scale = Math.max(0.1, Math.min(80, this.scale / wheelFactor(e)));
      const [nx, ny] = this.toWorld(e.clientX - b.left, e.clientY - b.top); this.cx += wx - nx; this.cy += wy - ny;
    }, { passive: false });
  },
  toWorld(px, py) { const c = this.canvas; return [this.cx + (px - c.clientWidth / 2) / this.scale, this.cy - (py - c.clientHeight / 2) / this.scale]; },
  draw() {
    const c = this.canvas, w = c.clientWidth, h = c.clientHeight, pr = Math.min(devicePixelRatio, 2);
    if (c.width !== Math.round(w * pr) || c.height !== Math.round(h * pr)) { c.width = Math.round(w * pr); c.height = Math.round(h * pr); }
    const g = c.getContext("2d"), s = this.scale;
    g.setTransform(pr, 0, 0, pr, 0, 0); g.fillStyle = "#0b0f14"; g.fillRect(0, 0, w, h);
    const [x0, y0, x1, y1] = extent;
    if (groundImg && layerOn("ground")) { g.globalAlpha = 0.45; g.drawImage(groundImg, w / 2 + (x0 - this.cx) * s, h / 2 - (y1 - this.cy) * s, (x1 - x0) * s, (y1 - y0) * s); g.globalAlpha = 1; }
    g.setTransform(pr * s, 0, 0, -pr * s, pr * (w / 2 - this.cx * s), pr * (h / 2 + this.cy * s));
    const lw = (px) => px / s, P = this.paths;
    if (layerOn("bld")) { g.fillStyle = "#1c232c"; g.fill(P.bld); g.strokeStyle = "#2c3744"; g.lineWidth = lw(1); g.stroke(P.bld); }
    g.fillStyle = "rgba(255,179,64,.18)"; g.strokeStyle = "#ffb340"; g.lineWidth = lw(1.5);
    for (const p of P.loading) { g.fill(p); g.stroke(p); }
    g.fillStyle = "rgba(255,127,14,.35)"; for (const p of P.bays) g.fill(p);
    if (layerOn("slots") && s > 0.6) { g.strokeStyle = "rgba(139,150,163,.45)"; g.lineWidth = lw(0.7); g.stroke(P.slots); g.strokeStyle = "rgba(90,90,90,.5)"; g.stroke(P.slotsBad); }
    if (layerOn("lanes")) { g.strokeStyle = "rgba(62,166,255,.55)"; g.lineWidth = lw(1.2); g.stroke(P.lanes); if (P.boundary) { g.strokeStyle = "#ffb340"; g.stroke(P.boundary); } }
    if (layerOn("graph") && graphData) drawSegs2d(g, graphData, lw);
    if (layerOn("oneway") && oneWayData) drawOneWay2d(g, oneWayData, lw);
    if (routeData) { g.strokeStyle = "#ffffff"; g.lineWidth = lw(3); g.beginPath(); routeData.pts.forEach((q, i) => (i ? g.lineTo(q[0], q[1]) : g.moveTo(q[0], q[1]))); g.stroke(); }
    // cars
    const [wx0, wy1] = this.toWorld(0, 0), [wx1, wy0] = this.toWorld(w, h);
    for (const r of fleet.rec.values()) {
      if (r.x < wx0 - 5 || r.x > wx1 + 5 || r.y < wy0 - 5 || r.y > wy1 + 5) continue;
      const d = KIT[r.model].dims, a = -r.h * Math.PI / 180, ca = Math.cos(a), sa = Math.sin(a);
      const hl = Math.max(d.length / 2, 1.2 / s), hw = Math.max(d.width / 2, 0.6 / s);
      // body axis: forward = (sin h, cos h) in ENU
      const fx = -sa, fy = ca, rx = ca, ry = sa;
      const spr = s > 3 && r.model !== GENERIC ? topSprite(r.model, r.hex, r.roofHex || r.hex) : null;
      if (spr) {                                   // top-view sprite (front = sprite top); world y is up, so flip
        g.save(); g.translate(r.x, r.y); g.rotate(a); g.scale(1, -1);
        g.drawImage(spr, -spr.width / 2 / SPR_PX, -(d.length / 2 + 2 / SPR_PX), spr.width / SPR_PX, spr.height / SPR_PX); g.restore();
        if (fleet.moving.has(r.key) || r.trip) { g.strokeStyle = "#ffffff"; g.lineWidth = lw(1.2); g.beginPath(); g.arc(r.x, r.y, d.length * 0.6, 0, 7); g.stroke(); }
        if (r.key === selKey) { g.strokeStyle = "#3ea6ff"; g.lineWidth = lw(3); g.beginPath(); g.arc(r.x, r.y, d.length * 0.75 + 2 / s, 0, 7); g.stroke(); }
        continue;
      }
      g.beginPath();
      g.moveTo(r.x + fx * hl + rx * hw, r.y + fy * hl + ry * hw); g.lineTo(r.x + fx * hl - rx * hw, r.y + fy * hl - ry * hw);
      g.lineTo(r.x - fx * hl - rx * hw, r.y - fy * hl - ry * hw); g.lineTo(r.x - fx * hl + rx * hw, r.y - fy * hl + ry * hw); g.closePath();
      g.fillStyle = r.hex; g.fill();
      if (fleet.moving.has(r.key) || r.trip) { g.strokeStyle = "#ffffff"; g.lineWidth = lw(1.2); g.stroke(); }
      if (r.key === selKey) { g.strokeStyle = "#3ea6ff"; g.lineWidth = lw(3); g.beginPath(); g.arc(r.x, r.y, d.length * 0.75 + 2 / s, 0, 7); g.stroke(); }
    }
    g.fillStyle = "#d8dee6";
    for (const k of trucks.keys) { trucks.im.getMatrixAt(trucks.idx.get(k), _m4); _p.setFromMatrixPosition(_m4); g.fillRect(_p.x - 2, -_p.z - 2, 4, 4); }
    g.setTransform(pr, 0, 0, pr, 0, 0); g.fillStyle = "#8b96a3"; g.font = "11px Inter, sans-serif";
    const bar = niceBar(120 / s); g.fillRect(14, h - 22, bar * s, 2); g.fillText(`${bar} m`, 14, h - 28);
  },
};
function niceBar(m) { const p = Math.pow(10, Math.floor(Math.log10(m))); return [1, 2, 5, 10].map((k) => k * p).filter((v) => v <= m).pop() || p; }
function drawSegs2d(g, d, lw) {
  const col = { lane: "rgba(126,231,135,.7)", snap: "#8b96a3", bridge: "#ff4fd8" };
  for (const kind of ["lane", "snap", "bridge"]) { g.strokeStyle = col[kind]; g.lineWidth = lw(kind === "bridge" ? 2.5 : 1.2); g.beginPath();
    for (const s of d.segments) if (s[4] === kind) { g.moveTo(s[0], s[1]); g.lineTo(s[2], s[3]); } g.stroke(); }
}
function drawOneWay2d(g, d, lw) {
  g.lineWidth = lw(1.6);
  for (const l of d.lines) {
    g.strokeStyle = l.d === "o" ? "#3ea6ff" : "rgba(255,179,64,.8)"; g.beginPath(); l.p.forEach((q, i) => (i ? g.lineTo(q[0], q[1]) : g.moveTo(q[0], q[1]))); g.stroke();
    if (l.d === "o" && l.p.length > 1) { const a = l.p[0], b = l.p[l.p.length - 1], L = Math.hypot(b[0] - a[0], b[1] - a[1]); if (L < 6) continue;
      const mx = (a[0] + b[0]) / 2, my = (a[1] + b[1]) / 2, ux = (b[0] - a[0]) / L, uy = (b[1] - a[1]) / L, k = lw(7);
      g.beginPath(); g.moveTo(mx + ux * k, my + uy * k); g.lineTo(mx - ux * k - uy * k * 0.6, my - uy * k + ux * k * 0.6); g.lineTo(mx - ux * k + uy * k * 0.6, my - uy * k - ux * k * 0.6); g.closePath(); g.fillStyle = "#3ea6ff"; g.fill(); }
  }
}

// ------------------------------------------------------------------ layers
const layerOn = (n) => $(`[data-layer="${n}"]`)?.checked;
let graphData = null, oneWayData = null;
$$("[data-layer]").forEach((cb) => cb.onchange = async () => {
  const n = cb.dataset.layer;
  if (n === "graph" && cb.checked && !graphData) { toast("Loading routing graph…"); graphData = await j("/routing/graph"); G.graph.add(segLines(graphData)); toast(`Graph: ${graphData.report.nodes} nodes, ${graphData.report.edges} edges, ${graphData.report.bridges_inferred} inferred links (pink)`); }
  if (n === "oneway" && cb.checked && !oneWayData) { toast("Loading one-way proposal…"); oneWayData = await j("/routing/one_way_proposal?enu=1"); G.oneway.add(oneWayLines(oneWayData)); const p = oneWayData.properties;
    toast(`Proposal (not applied): ${p.one_way_lane_km} km one-way, ${p.two_way_lane_km} km stays two-way; mean detour +${p.mean_detour_pct}%`, 6000); }
  if (n === "ground" || n === "trees") { setLook(look); return; }
  if (G[n]) G[n].visible = cb.checked;
  if (n === "slots" && G.slotsConf) setLook(look);
});
$$("#lookSeg button").forEach((b) => (b.onclick = () => { setLook(b.dataset.look); post({ type: "look", look }); }));
function segLines(d) {
  const pos = [], col = [], C = { lane: [0.49, 0.9, 0.53], snap: [0.55, 0.59, 0.64], bridge: [1, 0.31, 0.85] };
  for (const s of d.segments) { const c = C[s[4]] || [1, 1, 1]; pos.push(s[0], 0.2, -s[1], s[2], 0.2, -s[3]); col.push(...c, ...c); }
  const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3)); g.setAttribute("color", new THREE.Float32BufferAttribute(col, 3));
  return new THREE.LineSegments(g, new THREE.LineBasicMaterial({ vertexColors: true }));
}
function oneWayLines(d) {
  const grp = new THREE.Group(), pos = [], col = [], tri = [];
  for (const l of d.lines) {
    const c = l.d === "o" ? [0.24, 0.65, 1] : [1, 0.7, 0.25];
    for (let i = 1; i < l.p.length; i++) { pos.push(l.p[i - 1][0], 0.25, -l.p[i - 1][1], l.p[i][0], 0.25, -l.p[i][1]); col.push(...c, ...c); }
    if (l.d === "o" && l.p.length > 1) { const a = l.p[0], b = l.p[l.p.length - 1], L = Math.hypot(b[0] - a[0], b[1] - a[1]); if (L < 6) continue;
      const mx = (a[0] + b[0]) / 2, my = (a[1] + b[1]) / 2, ux = (b[0] - a[0]) / L, uy = (b[1] - a[1]) / L, k = 1.6;
      tri.push(mx + ux * k, 0.3, -(my + uy * k), mx - ux * k - uy * k, 0.3, -(my - uy * k + ux * k), mx - ux * k + uy * k, 0.3, -(my - uy * k - ux * k)); }
  }
  const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3)); g.setAttribute("color", new THREE.Float32BufferAttribute(col, 3));
  grp.add(new THREE.LineSegments(g, new THREE.LineBasicMaterial({ vertexColors: true })));
  const tg = new THREE.BufferGeometry(); tg.setAttribute("position", new THREE.Float32BufferAttribute(tri, 3));
  grp.add(new THREE.Mesh(tg, new THREE.MeshBasicMaterial({ color: 0x3ea6ff, side: THREE.DoubleSide })));
  return grp;
}

// ------------------------------------------------------------------ runtime closures / lane rules (/ops overlay, ENU metres)
let opsTimer = null;
async function refreshOps() {
  let d; try { d = await j("/ops/overlay/geo?enu=1"); } catch (e) { return; }
  G.ops.traverse((o) => { if (o.geometry) o.geometry.dispose(); if (o.material) o.material.dispose(); });
  G.ops.clear();
  const rings = { closed: [], cut: [], cap: [] }, fence = [], lanes = { closed: [] }, rule = new Map(), arrows = [];
  const polys = (g) => (g.type === "Polygon" ? [g.coordinates] : g.type === "MultiPolygon" ? g.coordinates : []);
  const lines = (g) => (g.type === "LineString" ? [g.coordinates] : g.type === "MultiLineString" ? g.coordinates : []);
  const ACC = { car_only: 0x4aa3ff, truck_only: 0xff7f0e, no_entry: 0xf85149, emergency_only: 0xbc8cff, restricted: 0xbc8cff };
  for (const f of d.features) {
    const p = f.properties, g = f.geometry;
    if (p.layer === "closed_slot") polys(g).forEach((pg) => rings.closed.push(pg[0]));
    else if (p.layer === "cut_off_slot") polys(g).forEach((pg) => rings.cut.push(pg[0]));
    else if (p.layer === "zone_cap") polys(g).forEach((pg) => rings.cap.push(pg[0]));
    else if (p.layer === "closure_area") {
      for (const pg of polys(g)) {
        const m = new THREE.Mesh(shapeGeom(pg[0]), new THREE.MeshBasicMaterial({ color: p.status === "active" ? 0xf85149 : 0xe3b341, transparent: true, opacity: 0.22, side: THREE.DoubleSide, depthWrite: false }));
        m.rotation.x = -Math.PI / 2; m.position.y = 0.15; G.ops.add(m);
        const r = pg[0];                     // construction fence: rails at 0.4 m and 1.1 m, posts every ~3 m
        for (let i = 0; i + 1 < r.length; i++) {
          const a = r[i], b = r[i + 1], L = Math.hypot(b[0] - a[0], b[1] - a[1]);
          for (const h of [0.4, 1.1]) fence.push(a[0], h, -a[1], b[0], h, -b[1]);
          for (let t = 0; t < L; t += 3) { const x = a[0] + (b[0] - a[0]) * t / L, y = a[1] + (b[1] - a[1]) * t / L; fence.push(x, 0, -y, x, 1.2, -y); }
        }
      }
    } else if (p.layer === "closure_lane") lines(g).forEach((l) => lanes.closed.push(l));
    else if (p.layer === "lane_rule") {
      const c = ACC[p.access] || 0xffd166;
      if (!rule.has(c)) rule.set(c, []);
      lines(g).forEach((l) => {
        rule.get(c).push(l);
        if ((p.direction === "forward" || p.direction === "reverse") && l.length > 1) {
          const k = Math.floor((l.length - 1) / 2), a = l[k], b = l[k + 1], L = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
          const ux = (b[0] - a[0]) / L, uy = (b[1] - a[1]) / L, mx = (a[0] + b[0]) / 2, my = (a[1] + b[1]) / 2, s = 2.2;
          arrows.push(mx + ux * s, 0.35, -(my + uy * s), mx - ux * s - uy * s, 0.35, -(my + uy * -s + ux * s), mx - ux * s + uy * s, 0.35, -(my - uy * s - ux * s));
        }
      });
    }
  }
  if (rings.closed.length) G.ops.add(lineRings(rings.closed, rings.closed.map(() => 0xf85149), 0.18));
  if (rings.cut.length) G.ops.add(lineRings(rings.cut, rings.cut.map(() => 0xbc8cff), 0.18));
  if (rings.cap.length) G.ops.add(lineRings(rings.cap, rings.cap.map(() => 0x3fb950), 0.2));
  const segs = (ls, colour, y) => {
    const pos = []; for (const l of ls) for (let i = 1; i < l.length; i++) pos.push(l[i - 1][0], y, -l[i - 1][1], l[i][0], y, -l[i][1]);
    const geo = new THREE.BufferGeometry(); geo.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
    return new THREE.LineSegments(geo, new THREE.LineBasicMaterial({ color: colour }));
  };
  if (fence.length) { const geo = new THREE.BufferGeometry(); geo.setAttribute("position", new THREE.Float32BufferAttribute(fence, 3)); G.ops.add(new THREE.LineSegments(geo, new THREE.LineBasicMaterial({ color: 0xff8c42 }))); }
  if (lanes.closed.length) G.ops.add(segs(lanes.closed, 0xf85149, 0.3));
  for (const [c, ls] of rule) G.ops.add(segs(ls, c, 0.28));
  if (arrows.length) { const tg = new THREE.BufferGeometry(); tg.setAttribute("position", new THREE.Float32BufferAttribute(arrows, 3)); G.ops.add(new THREE.Mesh(tg, new THREE.MeshBasicMaterial({ color: 0xffd166, side: THREE.DoubleSide }))); }
}

// ------------------------------------------------------------------ route planner (Phase 5 API)
let routeData = null, lastRoute = null;
function placeKey(v) {
  if (v !== "sel") return v;
  const r = selKey && fleet.rec.get(selKey), slot = r?.info?.slot;
  if (!slot) throw new Error("Select a parked car first (it needs a slot).");
  return `slot:${slot}`;
}
$("#rPlan").onclick = async () => {
  let f, t; try { f = placeKey($("#rFrom").value); t = placeKey($("#rTo").value); } catch (e) { toast(e.message); return; }
  $("#rOut").textContent = "planning…";
  try {
    const q = new URLSearchParams({ from: f, to: t, model: $("#rModel").value, one_way: $("#rOneWay").checked ? "1" : "0" });
    const d = await j("/route?" + q); lastRoute = d; showRoute(d);
    const F = Object.fromEntries(d.fields.map((k, i) => [k, i]));
    const vmax = Math.max(...d.samples.map((s) => Math.abs(s[F.v]))), smax = Math.max(...d.samples.map((s) => Math.abs(s[F.steer]))), lat = Math.max(...d.samples.map((s) => Math.abs(s[F.a_lat])));
    $("#rOut").innerHTML = estHTML(d) + `<table class="t"><tr><th>Length</th><td class="num">${d.length_m.toFixed(0)} m</td><th>Drive time</th><td class="num">${fmtS(d.duration_s)}</td></tr>
      <tr><th>Top speed</th><td class="num">${(vmax * 3.6).toFixed(1)} km/h</td><th>Gear changes</th><td class="num">${d.cusps}</td></tr>
      <tr><th>Max steer</th><td class="num">${smax.toFixed(0)}°</td><th>Max a_lat</th><td class="num">${lat.toFixed(2)} m/s²</td></tr></table>
      ${d.flags.map((x) => `<div class="flag">⚠ ${esc(x)}</div>`).join("")}`;
    $("#rDrive").disabled = false;
  } catch (e) { $("#rOut").innerHTML = `<span class="flag">${esc(e.message)}</span>`; }
};
$("#rDrive").onclick = () => {
  if (!lastRoute) return;
  const r0 = selKey && fleet.rec.get(selKey);
  startTrips([{ ...lastRoute, paint: r0?.colour }], 1);
  select("route:0"); setView("chase");
};
$("#rDemo").onclick = async () => {
  $("#rOut").textContent = "planning 6 trips with reservations…";
  const d = await j("/route/demo?n=6&seed=" + Math.floor(Math.random() * 1000) + ($("#rOneWay").checked ? "&one_way=1" : ""));
  G.route.clear(); routeData = null;
  d.trips.forEach((t) => G.route.add(ribbon(t, 0x3ea6ff)));
  startTrips(d.trips, 4);
  $("#rOut").innerHTML = `${d.trips.length} cars, slot → OBL bay, played at 4×. Waits from reservations: ${d.trips.map((t) => t.wait_s.toFixed(0) + " s").join(", ")}`;
  const r = fleet.rec.get("route:0"); if (r) { select("route:0"); flyTo(r); }
};

// ------------------------------------------------------------------ simple "choose and simulate" panel
const SP = {
  to: "bay:B1", rate: 3, sugg: [], hi: -1, timer: 0,
  init() {
    const $p = (s) => $("#simPanel " + s);
    $("#spMin").onclick = () => { $("#simPanel").classList.toggle("min"); $("#spMin").textContent = $("#simPanel").classList.contains("min") ? "▸" : "▾"; };
    $$("#spDest button").forEach((b) => b.onclick = () => { this.to = b.dataset.to; $$("#spDest button").forEach((x) => x.classList.toggle("on", x === b)); });
    $$("#spSpeed button").forEach((b) => b.onclick = () => { this.rate = +b.dataset.r; tripRate = this.rate; $$("#spSpeed button").forEach((x) => x.classList.toggle("on", x === b)); });
    $$("#spCam button").forEach((b) => b.onclick = () => {
      if ((b.dataset.v === "chase" || b.dataset.v === "fsd") && !selKey) { toast("Choose a car first"); return; }
      setView(b.dataset.v); });
    $("#spRand").onclick = () => this.random();
    $("#spGo").onclick = () => this.go();
    $("#spDemo").onclick = () => this.demo();
    $("#spStop").onclick = () => { stopTrips(); this.out(""); $("#spStop").disabled = true;
      if (this.car && fleet.rec.get(this.car.vin)) select(this.car.vin, { fly: true }); else select(null); };
    $("#spHome").onclick = () => { const [x0, y0, x1, y1] = extent; const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2; setView("orbit");
      camera.position.copy(V(cx - 250, cy - 420, 380)); controls.target.copy(V(cx, cy, 0)); };
    const vin = $("#spVin");
    vin.addEventListener("input", () => { clearTimeout(this.timer); this.timer = setTimeout(() => this.suggest(vin.value), 120); });
    vin.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); if (!this.sugg.length) return;
        this.hi = (this.hi + (e.key === "ArrowDown" ? 1 : -1) + this.sugg.length) % this.sugg.length; this.drawSugg(); }
      else if (e.key === "Enter") { e.preventDefault(); const m = this.sugg[this.hi >= 0 ? this.hi : 0]; if (m) this.pick(m.vin); else this.pick(vin.value.trim().toUpperCase()); }
      else if (e.key === "Escape") $("#spSugg").hidden = true;
    });
    vin.addEventListener("blur", () => setTimeout(() => ($("#spSugg").hidden = true), 200));
    $("#spSugg").addEventListener("mousedown", (e) => { const d = e.target.closest("[data-vin]"); if (d) { e.preventDefault(); this.pick(d.dataset.vin); } });
    // keep clicks on the panel away from the 3D (no camera drag, no car pick through the panel)
    for (const ev of ["pointerdown", "pointerup", "wheel", "click", "dblclick"]) $("#simPanel").addEventListener(ev, (e) => e.stopPropagation());
    this.sync();
    // inside the one-page app the panel lives in the page's right sidebar: mirror its state there, take its clicks
    if (EMBED) {
      let t = 0; const pub = () => { clearTimeout(t); t = setTimeout(() => this.publish(), 30); };
      new MutationObserver(pub).observe($("#simPanel"), { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ["class", "disabled"] }); pub();
    }
  },
  publish() {
    const on = (s) => $(s + " .on")?.dataset;
    post({ type: "simstate", car: $("#spCar").innerHTML, ok: $("#spCar").classList.contains("ok"), go: $("#spGo").textContent, goOff: $("#spGo").disabled,
      out: $("#spOut").innerHTML, stopOff: $("#spStop").disabled, demoOff: $("#spDemo").disabled, to: on("#spDest")?.to, rate: on("#spSpeed")?.r, cam: on("#spCam")?.v });
  },
  command(m) {
    const click = (s) => { const b = $(s); if (b && !b.disabled) b.click(); };
    const ids = { random: "#spRand", go: "#spGo", demo: "#spDemo", stop: "#spStop", home: "#spHome" };
    if (ids[m.act]) click(ids[m.act]);
    else if (m.act === "dest") click(`#spDest [data-to="${CSS.escape(String(m.to))}"]`);
    else if (m.act === "rate") click(`#spSpeed [data-r="${CSS.escape(String(m.r))}"]`);
    else if (m.act === "cam") click(`#spCam [data-v="${CSS.escape(String(m.v))}"]`);
    else if (m.act === "pick" && m.vin) this.pick(String(m.vin).toUpperCase());
    else if (m.act === "state") this.publish();
  },
  async suggest(q) {
    const t = q.replace(/[^A-Za-z0-9]/g, "");
    if (t.length < 2) { this.sugg = []; $("#spSugg").hidden = true; return; }
    let d; try { d = await j(`/ops/vin/suggest?q=${encodeURIComponent(t)}&limit=8&scope=yard`); } catch { return; }
    this.sugg = d.matches.filter((m) => fleet.rec.get(m.vin)); this.hi = this.sugg.length ? 0 : -1; this.norm = d.norm; this.drawSugg();
  },
  drawSugg() {
    const box = $("#spSugg");
    if (!this.sugg.length) { box.innerHTML = `<div class="muted">No parked car matches. Try other digits, or click a car in 3D.</div>`; box.hidden = false; return; }
    box.innerHTML = this.sugg.map((m, i) => {
      const a = m.at ?? -1, b = a + (m.len || 0);
      const v = a >= 0 ? `${esc(m.vin.slice(0, a))}<mark>${esc(m.vin.slice(a, b))}</mark>${esc(m.vin.slice(b))}` : esc(m.vin);
      return `<div data-vin="${esc(m.vin)}" class="${i === this.hi ? "hi" : ""}"><span style="font-family:ui-monospace,monospace">${v}</span>${m.match === "close" ? ' <span class="muted">(close match)</span>' : ""}<br><span class="muted">${esc(m.model || "")} · ${esc(m.colour || "")} · ${esc(m.slot_id || "")}</span></div>`;
    }).join("");
    box.hidden = false;
  },
  pick(vin) {
    $("#spSugg").hidden = true;
    if (!fleet.rec.get(vin)) { toast(`${vin || "That VIN"} is not parked in the yard view`); return; }
    $("#spVin").value = vin; select(vin, { fly: true });
  },
  random() {
    const parked = [...fleet.rec.values()].filter((r) => r.key.length === 17 && r.info?.slot && !fleet.moving.has(r.key));
    if (!parked.length) { toast("No parked cars loaded yet: wait a moment"); return; }
    const r = parked[Math.floor(Math.random() * parked.length)]; $("#spVin").value = r.key; select(r.key, { fly: true });
  },
  // called whenever the selection changes (3D click, VIN, page)
  car: null,
  sync() {
    const el = $("#spCar"); if (!el) return;
    const r = selKey && fleet.rec.get(selKey);
    if (r && selKey.length === 17) this.car = { vin: selKey, model: r.model, colour: r.colour, hex: r.hex, slot: r.info?.slot, status: r.info?.status };
    else if (!selKey) this.car = this.car && trips.length ? this.car : null;
    const c = this.car, ok = !!c?.slot, driving = selKey?.startsWith("route:") && trips.length;
    if (c) el.innerHTML = `<span class="sw" style="background:${esc(c.hex || "#8b96a3")}"></span><b style="font-family:ui-monospace,monospace">${esc(c.vin)}</b>${driving ? ' <span class="small" style="color:var(--accent)">● driving</span>' : ""}<br>${esc(c.model || "")} · ${esc(c.colour || "")} · ${c.slot ? "slot " + esc(c.slot) : esc(c.status || "")}`;
    else el.textContent = "No car chosen yet";
    el.classList.toggle("ok", ok);
    $("#spGo").disabled = !ok;
    $("#spGo").textContent = driving ? "▶ Simulate again" : "▶ Simulate";
    if (c && !ok) el.innerHTML += `<br><span class="small" style="color:var(--warn)">This car is moving: choose a parked car</span>`;
    $$("#spCam button").forEach((b) => b.classList.toggle("on", b.dataset.v === (view === "chase" ? "chase" : view)));
  },
  out(html) { $("#spOut").innerHTML = html; },
  async go() {
    const r = this.car; if (!r?.slot) { toast("Choose a parked car first"); return; }
    const vin = r.vin, btn = $("#spGo"); btn.disabled = true; btn.textContent = "Planning the route…"; this.out("");
    try {
      const q = new URLSearchParams({ from: `slot:${r.slot}`, to: this.to, model: r.model || "", one_way: "0" });
      const d = await j("/route?" + q); lastRoute = d; showRoute(d);
      const F = Object.fromEntries(d.fields.map((k, i) => [k, i])), vmax = Math.max(...d.samples.map((s) => Math.abs(s[F.v])));
      startTrips([{ ...d, model: r.model, paint: r.colour }], this.rate);
      select("route:0"); setView("chase"); $("#spStop").disabled = false;
      const dest = $(`#spDest [data-to="${this.to}"]`).textContent;
      this.out(`<b>${esc(vin.slice(-6))}</b> → ${esc(dest)}: <b>${d.length_m.toFixed(0)} m</b>, ${fmtS(d.duration_s)} driving, top ${(vmax * 3.6).toFixed(0)} km/h, ${d.cusps} reversing${d.cusps === 1 ? "" : "s"}` + estHTML(d)
        + (d.flags.length ? `<details><summary class="flag">⚠ ${d.flags.length} note${d.flags.length > 1 ? "s" : ""} on this route</summary>${d.flags.map((x) => `<div class="small">${esc(x)}</div>`).join("")}</details>` : ""));
    } catch (e) { this.out(`<span class="flag">Could not plan this drive: ${esc(e.message)}</span>`); }
    finally { btn.disabled = false; this.sync(); }
  },
  async demo() {
    const btn = $("#spDemo"); btn.disabled = true; this.out("Planning 6 drives that give way to each other…");
    try {
      const d = await j("/route/demo?n=6&seed=" + Math.floor(Math.random() * 1000));
      G.route.clear(); routeData = null; d.trips.forEach((t) => G.route.add(ribbon(t, 0x3ea6ff)));
      this.car = null; startTrips(d.trips, Math.max(this.rate, 4)); $("#spStop").disabled = false;
      this.out(`6 cars drive from their slots to the bays. Waiting to give way: ${d.trips.map((t) => t.wait_s.toFixed(0) + " s").join(", ")}`);
      const r = fleet.rec.get("route:0"); if (r) { select("route:0"); flyTo(r); }
    } catch (e) { this.out(`<span class="flag">${esc(e.message)}</span>`); }
    finally { btn.disabled = false; }
  },
};
function fmtS(s) { return s >= 60 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${s.toFixed(0)} s`; }
const fmtM = (m) => m >= 1000 ? `${(m / 1000).toFixed(2)} km` : `${m.toFixed(0)} m`;
const clock = (iso) => iso ? iso.slice(11, 19) : "";
// route estimate (twin/eta.py): validated distance, time to reach with its likely range, arrival time, checks
function estHTML(d) {
  const e = d.estimate; if (!e) return "";
  const D = e.distance, T = e.time, X = e.traffic, bad = e.checks.filter((c) => c.level === "fail"), warn = e.checks.filter((c) => c.level === "warn");
  const endName = T.end === "handover" ? "hand over at the bay" : T.end === "park" ? "park in the slot" : "";
  const traffic = Math.max(0, T.p50_s - T.no_traffic_s);
  return `<div class="est">
    <div class="est-eta">Arrives <b>${e.eta ? clock(e.eta.p50) : fmtS(T.p50_s)}</b> <span class="muted">in about <b>${fmtS(T.p50_s)}</b></span></div>
    <div class="small muted">likely between ${fmtS(T.p10_s)} and ${fmtS(T.p90_s)}${e.eta ? ` (${clock(e.eta.p10)}–${clock(e.eta.p90)}, yard clock)` : ""}</div>
    <table class="t">
      <tr><th>Distance</th><td class="num"><b>${fmtM(D.route_m)}</b> ${bad.some((c) => /distance|straight|shortest/.test(c.name)) ? "⚠" : "✓"}</td>
          <th>Straight line</th><td class="num">${fmtM(D.straight_m)}</td></tr>
      <tr><th>Shortest on lanes</th><td class="num">${D.shortest_on_lanes_m != null ? fmtM(D.shortest_on_lanes_m) : "–"}</td><th>Avg speed</th><td class="num">${T.avg_speed_kmh} km/h</td></tr>
      <tr><th>Driving</th><td class="num">${fmtS(T.drive_s)}</td><th>Getting going</th><td class="num">${fmtS(T.start_s)}</td></tr>
      <tr><th>${endName ? endName[0].toUpperCase() + endName.slice(1) : "Finish"}</th><td class="num">${fmtS(T.end_s)}</td>
          <th>Traffic, junctions</th><td class="num">+${fmtS(traffic)}</td></tr>
    </table>
    <div class="small muted">${X.moving_now} car${X.moving_now === 1 ? "" : "s"} moving now, ${X.on_route} on this route; ${X.junctions} junctions</div>
    <details><summary class="${bad.length ? "flag" : warn.length ? "warnc" : "okc"}">${bad.length ? `✗ ${bad.length} check${bad.length > 1 ? "s" : ""} failed` : "✓ distance and drive validated"}${warn.length ? ` · ${warn.length} note${warn.length > 1 ? "s" : ""}` : ""} (${e.checks.length} checks)</summary>
      ${e.checks.map((c) => `<div class="small"><span class="${c.level === "ok" ? "okc" : c.level === "warn" ? "warnc" : "flag"}">${c.level === "ok" ? "✓" : c.level === "warn" ? "⚠" : "✗"}</span> <b>${esc(c.name)}</b>: ${esc(c.detail)}</div>`).join("")}
      <div class="small muted">Range from ${e.samples} simulated drives: driver pace, giving way at junctions, cars on the route, gear changes, getting in / handing over.</div>
    </details></div>`;
}
function ribbon(d, colour) {
  const F = Object.fromEntries(d.fields.map((k, i) => [k, i])), S = d.samples, pos = [], idx = [], w = 0.6;
  for (let i = 0; i < S.length; i++) {
    const a = S[Math.max(0, i - 1)], b = S[Math.min(S.length - 1, i + 1)];
    let dx = b[F.e] - a[F.e], dy = b[F.n] - a[F.n]; const L = Math.hypot(dx, dy) || 1; dx /= L; dy /= L;
    pos.push(S[i][F.e] - dy * w, 0.15, -(S[i][F.n] + dx * w), S[i][F.e] + dy * w, 0.15, -(S[i][F.n] - dx * w));
    if (i) idx.push(2 * i - 2, 2 * i - 1, 2 * i, 2 * i - 1, 2 * i + 1, 2 * i);
  }
  const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3)); g.setIndex(idx);
  const grp = new THREE.Group();
  grp.add(new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color: colour, transparent: true, opacity: 0.6, depthWrite: false, side: THREE.DoubleSide })));
  grp.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(S.map((q) => V(q[F.e], q[F.n], 0.4))), new THREE.LineBasicMaterial({ color: 0xffffff, depthTest: false })));
  return grp;
}
function showRoute(d) {
  G.route.clear(); G.route.add(ribbon(d, 0x3ea6ff));
  const F = Object.fromEntries(d.fields.map((k, i) => [k, i]));
  routeData = { pts: d.samples.map((s) => [s[F.e], s[F.n]]) };
  const xs = routeData.pts.map((p) => p[0]), ys = routeData.pts.map((p) => p[1]);
  const cx = (Math.min(...xs) + Math.max(...xs)) / 2, cy = (Math.min(...ys) + Math.max(...ys)) / 2, span = Math.max(Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys), 60);
  if (view === "2d") { map2d.cx = cx; map2d.cy = cy; map2d.scale = Math.min(20, map2d.canvas.clientHeight / span * 0.8); }
  else if (view === "orbit" || view === "top") { controls.target.copy(V(cx, cy, 0)); camera.position.copy(V(cx - span * 0.3, cy - span * 0.7, span * 0.8)); }
}

// ------------------------------------------------------------------ views
let view = "orbit";
const modelView = { scene: new THREE.Scene(), cam: new THREE.PerspectiveCamera(35, 1, 0.1, 100), ctl: null, name: null };
modelView.scene.background = new THREE.Color(0x0b0f14); modelView.scene.environment = scene.environment;
modelView.scene.add(new THREE.HemisphereLight(0xffffff, 0x334050, 1.4));
{ const l = new THREE.DirectionalLight(0xffffff, 2); l.position.set(4, 6, 3); modelView.scene.add(l);
  const gg = new THREE.GridHelper(12, 24, 0x1e252e, 0x161c23); modelView.scene.add(gg); }
function setView(v) {
  if ((v === "chase" || v === "fsd") && !(selKey && fleet.rec.get(selKey))) { toast("Choose a car first: click one in 3D, or use ▶ Simulate a drive"); return; }
  view = v;
  $$("#views button").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
  $("#map2d").hidden = v !== "2d"; canvas.style.visibility = v === "2d" ? "hidden" : "visible";
  $("#hud").hidden = !(v === "chase" || v === "fsd"); $("#modelInfo").hidden = v !== "model";
  controls.enabled = v === "orbit" || v === "top";
  if (modelView.ctl) modelView.ctl.enabled = v === "model";
  controls.minPolarAngle = 0; controls.maxPolarAngle = v === "top" ? 0.001 : Math.PI / 2.05;
  if (v === "orbit" && camera.position.y < 15) { const t = controls.target; camera.position.set(t.x - 30, 45, t.z + 45); }
  if (v === "top") { const t = controls.target; camera.position.set(t.x, Math.max(120, camera.position.distanceTo(t)), t.z + 0.01); }
  setFsd(v === "fsd");
  if (v === "model") showModel();
  if (v === "2d") { const r = selKey && fleet.rec.get(selKey); if (r) { map2d.cx = r.x; map2d.cy = r.y; } else { const t = controls.target; map2d.cx = t.x; map2d.cy = -t.z; } }
  SP.sync?.();
}
$$("#views button").forEach((b) => (b.onclick = () => setView(b.dataset.view)));
function setFsd(on) {
  fleet.setFsd(on);
  G.outer.material.color.set(on ? 0x0d1116 : 0x2a3138);
  setLook(look); G.bld.visible = layerOn("bld");
  G.laneLines.material.color.set(on ? 0x5ab8ff : 0x7fd3ff); G.laneLines.material.opacity = on ? 1 : 0.7;
  G.slots.visible = on ? true : layerOn("slots");
}
function photoNote(name, k) {
  const pm = PHOTO.models[name] || {}, f = pm.score_iou || {}, pc = (x) => x == null ? NC : (x * 100).toFixed(1) + " %";
  const e = pm.iou_err == null ? "" : ` ±${(pm.iou_err * 100).toFixed(1)} %`;
  const pp = pm.paints?.[k.photo.code] || {};
  return `Paint shown: <b>${esc(k.photo.name)}</b> (${esc(k.photo.code)}). Shape and cameras fitted to the Renault India configurator renders,
    texture projected from them. Outline overlap with the renders: side ${pc(f.side)}, front 3/4 ${pc(f.front34)}, rear 3/4 ${pc(f.rear34)}${e}
    (error = gap between two independent renderers). Outline × colour match ${pc(pm.photo_match)}${e} on the reference paint;
    this paint ${pp.derived ? "not scored: " + esc(pp.derived) : pc(pp.score?.overall) + e + " against its own renders"}.
    Faces no render sees (underside, far side) are mirrored or door paint.
    ${pm.missing?.length ? "No fitted model yet for " + pm.missing.map(esc).join(", ") + ": those cars use the traced shape in the catalogue paint." : ""}`;
}
function neatNote(q) {
  const pc = (x) => (x * 100).toFixed(1) + " %";
  return `Built for this twin from Renault India's configurator pictures and scaled to the catalogue size above.` +
    (q.iou ? ` Outline overlap with the pictures: side ${pc(q.iou.side)}, front 3/4 ${pc(q.iou["34"])}, rear 3/4 ${pc(q.iou.rear34)}.` : "") + " One trim per model; paint and roof colour follow the car.";
}
function showModel() {
  const r = selKey && fleet.rec.get(selKey);
  const name = r && r.model !== GENERIC ? r.model : $("#rModel").value;
  // the selected car's own kit; otherwise the model's first photo-fitted paint
  const firstPhoto = Object.keys(KIT).find((q) => q.startsWith(name + "|"));
  const k = r && r.model === name ? KIT[r.pk] : KIT[firstPhoto] || KIT[name], m = catalog.models.find((x) => x.model === name);
  if (k?.photo && !k.full) k.loadFull().then(() => showModel());
  modelView.scene.children.filter((c) => c.userData.car).forEach((c) => modelView.scene.remove(c));
  const grp = new THREE.Group(); grp.userData.car = true;
  const paint = r?.hex || "#b8bcc1", roof = r?.roofHex || paint;
  grp.add(new THREE.Mesh(k.hero.body, k.photo ? k.hero.mat : heroPaint(paint, k)),
          new THREE.Mesh(k.hero.roof, heroPaint(roof, k)), new THREE.Mesh(k.hero.glass, k.glassMat || MAT.glass));
  for (const w of k.wheels) { const mm = new THREE.Mesh(k.hero.wheel, k.wheelMat || MAT.wheel); mm.position.set(...w); grp.add(mm); }
  modelView.scene.add(grp); modelView.name = name; modelView.grp = grp;
  if (!modelView.ctl) { modelView.ctl = new OrbitControls(modelView.cam, canvas); Object.assign(modelView.ctl, { enableDamping: true, enableZoom: false }); }
  modelView.ctl.enabled = true;
  modelView.cam.position.set(5.5, 2.4, -6); modelView.ctl.target.set(0, 0.7, 0); modelView.ctl.update();
  const nv = catalog.variants.filter((x) => x.model === name).length, nc = catalog.colours.filter((x) => x.model === name).length;
  $("#modelInfo").innerHTML = `<b>${esc(name)}</b> <span class="muted">${esc(m?.body || "")}</span>
    <div class="kv"><span>Length</span><span>${m.length_mm} mm</span><span>Width</span><span>${m.width_mm} mm</span><span>Height</span><span>${m.height_mm} mm</span>
    <span>Wheelbase</span><span>${m.wheelbase_mm} mm</span><span>Turning circle</span><span>${name === "Duster" ? "10.86 m" : NC}</span>
    <span>Variants</span><span>${nv}</span><span>Colours</span><span>${nc}</span><span>Slot class</span><span>${catalog.slot_class[name]}</span></div>
    <div class="muted small" style="margin-top:6px">${k.photo ? photoNote(name, k) : k.neat ? neatNote(k.neat) : k.real ? `Model file ${esc(k.real.source)}, scaled to the length above; width ${k.real.w_err_mm >= 0 ? "+" : ""}${k.real.w_err_mm} mm, height ${k.real.h_err_mm >= 0 ? "+" : ""}${k.real.h_err_mm} mm vs data. Licence: ${esc(k.real.license)}` : (cars.models[name]?.plan?.traced ? "Side profile (roof, hood, glass line, axle positions) traced from the Renault India configurator render; sized to these dimensions (±20 mm). " : "Simplified parametric shape built from these dimensions (±20 mm). ") + "Paint colours sampled from the configurator. A real .glb in assets/cars/source/" + esc(name) + "/ replaces the shape."}</div>`;
}
const _fw = new THREE.Vector3(), _cp = new THREE.Vector3(), _lk = new THREE.Vector3();
function updateCamera(dt) {
  const r = selKey && fleet.rec.get(selKey);
  if ((view === "chase" || view === "fsd") && r) {
    const a = r.h * Math.PI / 180; _fw.set(Math.sin(a), 0, -Math.cos(a));
    const back = view === "fsd" ? 7.5 : 11, up = view === "fsd" ? 2.6 : 4.2;
    _cp.set(r.x, up, -r.y).addScaledVector(_fw, r.gear === "R" ? back : -back);
    camera.position.lerp(_cp, Math.min(1, dt * 3.5));
    _lk.set(r.x, view === "fsd" ? 1.0 : 0.8, -r.y).addScaledVector(_fw, view === "fsd" ? 14 : 4);
    camera.lookAt(_lk); controls.target.copy(_lk);
    $("#hV").textContent = (Math.abs(r.trip ? r.v : (r.v || r.vDraw || 0)) * 3.6).toFixed(0);
    const gear = r.trip ? r.gear : (fleet.moving.has(r.key) ? (r.gear === "R" ? "R" : "D") : "P");
    $("#hGear").textContent = gear; $("#hGear").className = "gear " + gear;
    $("#hSteer").textContent = `steer ${r.steer >= 0 ? "L" : "R"} ${Math.abs(r.steer).toFixed(0)}°`;
    const T = r.trip && trips.find((q) => q.key === r.key);
    if (T) {                        // planned drive: distance to go and time to reach (drive left + the finish)
      const S = T.tr.samples, F = T.F, a = S[T.i], b = S[Math.min(T.i + 1, S.length - 1)];
      const u = b[F.t] > a[F.t] ? Math.max(0, Math.min(1, (tripClock - a[F.t]) / (b[F.t] - a[F.t]))) : 1;
      const left = Math.max(0, T.cum[T.cum.length - 1] - (T.cum[T.i] + (T.cum[Math.min(T.i + 1, S.length - 1)] - T.cum[T.i]) * u));
      const tLeft = Math.max(0, S[S.length - 1][F.t] - tripClock) + (T.tr.estimate?.time.end_s || 0);
      const to = String(T.tr.to || "").replace("bay:", "bay ").replace("slot:", "slot ");
      $("#hNext").textContent = left > 0.5 ? `→ ${to} · ${fmtM(left)} to go · ${fmtS(tLeft)} left with no hold-ups` : `at ${to}${tLeft > 0.5 ? ` · finishing, ${fmtS(tLeft)}` : " · arrived"}`;
    } else
    $("#hNext").textContent = `${r.model === GENERIC ? "unidentified" : r.model} · ${r.key.length === 17 ? r.key.slice(-6) : r.key}`;
  }
}

// ------------------------------------------------------------------ stress test (Phase 7): N cars moving every frame
let stress = null;
$("#stress").onchange = async (e) => {
  if (!e.target.checked) { if (stress) for (const k of stress.keys) fleet.remove(k); stress = null; return; }
  const gdat = graphData || (graphData = await j("/routing/graph"));
  const lanes = gdat.segments.filter((s) => s[4] === "lane" && Math.hypot(s[2] - s[0], s[3] - s[1]) > 3);
  const models = catalog.models.map((m) => m.model), paints = catalog.colours.map((c) => c.paint);
  const N = 5000, keys = [], st = [];
  for (let i = 0; i < N; i++) {
    const s = lanes[(i * 7919) % lanes.length], key = `stress:${i}`, mdl = models[i % models.length];
    const r = fleet.set(key, { model: mdl, x: s[0], y: s[1], h: 0, colour: paints[(i * 31) % paints.length], info: { status: "stress test" } });
    if (!r) break; r.trip = true; keys.push(key); st.push({ r, s, u: (i * 0.618) % 1, dir: 1, L: Math.hypot(s[2] - s[0], s[3] - s[1]) });
  }
  stress = { keys, st }; toast(`${keys.length.toLocaleString()} extra cars moving every frame`);
};
function stepStress(dt) {
  if (!stress) return;
  for (const q of stress.st) {
    q.u += q.dir * dt * 4 / q.L; if (q.u > 1) { q.u = 1; q.dir = -1; } if (q.u < 0) { q.u = 0; q.dir = 1; }
    const s = q.s, r = q.r;
    r.x = s[0] + (s[2] - s[0]) * q.u; r.y = s[1] + (s[3] - s[1]) * q.u;
    r.h = (Math.atan2((s[2] - s[0]) * q.dir, (s[3] - s[1]) * q.dir) * 180 / Math.PI + 360) % 360;
    r.spin += dt * 4 / 0.31; fleet.write(r);
  }
}

// ------------------------------------------------------------------ rail: fleet, catalogue, band
function refreshSide() {
  const cnt = {}; for (const r of fleet.rec.values()) if (!r.trip) cnt[r.model] = (cnt[r.model] || 0) + 1;
  const tot = Object.values(cnt).reduce((a, b) => a + b, 0) || 1;
  $("#fleet").innerHTML = Object.entries(cnt).sort((a, b) => b[1] - a[1]).map(([m, n]) =>
    `<div class="fleetrow"><span>${m === GENERIC ? "Unidentified" : esc(m)}</span><div class="bar"><i style="width:${(100 * n / tot).toFixed(1)}%"></i></div><span class="num">${n.toLocaleString()}</span></div>`).join("") || '<span class="muted">no cars</span>';
}
function renderCatalog() {
  $("#catalog").innerHTML = `<table class="t"><tr><th>Model</th><th class="num">L×W×H mm</th><th class="num">Var.</th><th class="num">Col.</th></tr>` +
    catalog.models.map((m) => `<tr><td>${esc(m.model)}</td><td class="num">${m.length_mm}×${m.width_mm}×${m.height_mm}</td><td class="num">${catalog.variants.filter((v) => v.model === m.model).length}</td><td class="num">${catalog.colours.filter((c) => c.model === m.model).length}</td></tr>`).join("") +
    `</table><div class="muted" style="margin-top:6px">Prices not given in the data show as ${NC}.</div>`;
  $("#rModel").innerHTML = catalog.models.map((m) => `<option>${esc(m.model)}</option>`).join("");
  $("#rModel").value = "Duster";
}
function bandData() {
  const r = selKey && fleet.rec.get(selKey);
  return { sim_time: simTime, source: src, view, cars: fleet.count - (stress ? stress.keys.length : 0), moving: fleet.moving.size, trucks: trucks.keys.length,
    fps: Math.round(fps), draw_calls: renderer.info.render.calls, triangles: renderer.info.render.triangles,
    selected: r ? { key: r.key, model: r.model, colour: r.colour, x: +r.x.toFixed(2), y: +r.y.toFixed(2), heading: +r.h.toFixed(1), ...r.info } : null,
    route: lastRoute ? { from: lastRoute.frm, to: lastRoute.to, model: lastRoute.model, length_m: lastRoute.length_m, duration_s: lastRoute.duration_s, cusps: lastRoute.cusps, flags: lastRoute.flags } : null,
    stress_cars: stress ? stress.keys.length : 0, frame: "local ENU m (x east, y north)" };
}
function renderBand() {
  const d = bandData();
  $("#bandData").innerHTML = `<span>sim <b>${esc((d.sim_time || "—").replace("T", " "))}</b></span><span>source <b>${d.source}</b></span><span>view <b>${d.view}</b></span>
    <span>draw calls <b>${d.draw_calls}</b></span><span>triangles <b>${(d.triangles / 1e6).toFixed(2)} M</b></span>
    ${d.selected ? `<span>selected <b>${esc(d.selected.key)}</b></span>` : ""}${d.route ? `<span>route <b>${d.route.length_m.toFixed(0)} m · ${fmtS(d.route.duration_s)}</b></span>` : ""}`;
  $("#clock").textContent = (simTime || "—").replace("T", " ");
  $("#simSpeed").textContent = src === "live" && wsSpeed ? `${wsSpeed}×` : "";
  $("#pCars").textContent = d.cars.toLocaleString(); $("#pMoving").textContent = (fleet.moving.size - (stress ? stress.keys.length : 0) + (stress ? stress.keys.length : 0)).toLocaleString();
  $("#pTrucks").textContent = d.trucks; $("#pFps").textContent = Math.round(fps);
}
$("#copyJson").onclick = async () => { const t = JSON.stringify(bandData(), null, 1); try { await navigator.clipboard.writeText(t); toast("Copied data as JSON"); } catch { toast("Clipboard blocked; data logged to console"); console.log(t); } };
function toast(msg, ms = 3200) { if (EMBED && parent !== window) { post({ type: "toast", msg }); return; } const t = $("#toast"); t.textContent = msg; t.hidden = false; clearTimeout(t._h); t._h = setTimeout(() => (t.hidden = true), ms); }

// sources
$$("#srcSeg button").forEach((b) => b.onclick = async () => {
  $$("#srcSeg button").forEach((x) => x.classList.toggle("on", x === b));
  src = b.dataset.src; $("#replay").hidden = src !== "replay"; select(null); R.playing = false;
  if (src === "live") await startLive();
  if (src === "detections") await loadDetections();
  if (src === "replay") {
    stopTrips(); const st = await j("/sim/status");
    const to = Date.parse(st.sim_time + "Z"), from = Math.max(to - 2 * 3600e3, Date.parse("2026-11-02T00:00:00Z"));
    $("#rpFrom").value = new Date(from).toISOString().slice(0, 19); $("#rpTo").value = new Date(to).toISOString().slice(0, 19);
    await loadReplay();
  }
  refreshSide();
});
$("#rpLoad").onclick = loadReplay;
$("#rpPlay").onclick = () => { R.playing = !R.playing; $("#rpPlay").textContent = R.playing ? "⏸" : "▶"; };
$("#rpSlider").oninput = () => seek(R.t0 + ($("#rpSlider").value / 1000) * (R.t1 - R.t0));

// ------------------------------------------------------------------ performance governor
// Embedded in the one-page app the 3D shares the page's main thread: on a computer without fast 3D graphics a
// single frame can take seconds and freeze every button. So: time each frame, step quality down while frames are
// slow (resolution, then shadows, then frame rate), always leave the page at least half of the time, and stop
// rendering while the 3D is not on screen.
const PERF = {
  level: 0, costs: [], fastSince: 0, paused: false, pending: false,
  // the picture stays sharp (never below the screen's own resolution, 1x): a slow computer gets the full-detail
  // cars over a shorter distance, a smaller shadow map and more rest for the page instead
  LEVELS: [ { pr: PR_MAX, shadow: 4096, r: [80, 300], rest: 0 }, { pr: Math.min(PR_MAX, 1.25), shadow: 2048, r: [65, 240], rest: 0.5 },
            { pr: 1, shadow: 2048, r: [50, 190], rest: 1 }, { pr: 1, shadow: 1024, r: [40, 150], rest: 2 }, { pr: 1, shadow: 0, r: [30, 120], rest: 3 } ],
  apply() {
    const L = this.LEVELS[this.level];
    pr = Math.min(pr, L.pr); PR_MAX = L.pr; renderer.setPixelRatio(pr = L.pr);
    day.sun.castShadow = !!L.shadow;         // light-state change makes three.js rebuild the shaders without shadows
    if (L.shadow && day.sun.shadow.mapSize.x !== L.shadow) { day.sun.shadow.mapSize.set(L.shadow, L.shadow); if (day.sun.shadow.map) { day.sun.shadow.map.dispose(); day.sun.shadow.map = null; } }
    post({ type: "perf", level: this.level, max: this.LEVELS.length - 1 });
  },
  // real cost of the previous frame: time since it started, minus the rest we gave the page
  gap(now) { const g = this.prevStart ? now - this.prevStart - (this.waited || 0) : 0; this.prevStart = now; return g; },
  note(cost, now) {
    this.n = (this.n || 0) + 1;
    // one very slow frame (after the first few, which compile shaders) is enough to step down at once
    if (cost > 250 && this.n > 4 && this.level < 2) { this.level = 2; this.costs = []; this.fastSince = 0; this.apply(); return; }
    this.costs.push(cost); if (this.costs.length > 8) this.costs.shift();
    if (this.costs.length < 4) return;
    const avg = this.costs.reduce((s, x) => s + x, 0) / this.costs.length;
    if (avg > 70 && this.level < this.LEVELS.length - 1) { this.level++; this.costs = []; this.fastSince = 0; this.apply(); }
    else if (avg < 24 && this.level > 0) { if (!this.fastSince) this.fastSince = now; else if (now - this.fastSince > 8000) { this.level--; this.costs = []; this.fastSince = 0; this.apply(); } }
    else this.fastSince = 0;
  },
  // next frame: after a slow frame wait (cost x rest) so the page always gets its share of the main thread
  next(cost) {
    if (this.paused || this.pending) return; this.pending = true;
    const wait = cost > 40 ? Math.min(4000, cost * Math.max(1, this.LEVELS[this.level].rest)) : 0;
    this.waited = wait;
    const go = () => requestAnimationFrame((t) => { this.pending = false; frame(t); });
    wait ? setTimeout(go, wait) : go();
  },
  pause(on) { this.paused = !!on; this.prevStart = 0; if (!on) { last = performance.now(); this.next(0); } },
};
document.addEventListener("visibilitychange", () => PERF.pause(document.hidden || (EMBED && PERF.hiddenByPage)));

// ------------------------------------------------------------------ render loop
let shadowT = 0, last = performance.now(), fps = 60, fpsAcc = 0, fpsN = 0, sideT = 0;
function frame(now) {
  if (PERF.paused) return;
  const cost = PERF.gap(performance.now());
  const dt = Math.min(0.1, (now - last) / 1000); last = now;
  fpsAcc += dt; fpsN++; if (fpsAcc > 0.5) { fps = fpsN / fpsAcc; fpsAcc = fpsN = 0;
    const want = fps < 50 ? Math.max(Math.min(PR_MAX, 1), pr - 0.25) : (fps > 58 ? Math.min(PR_MAX, pr + 0.25) : pr);
    if (want !== pr) { pr = want; renderer.setPixelRatio(pr); } }
  if (src === "replay" && R.playing && R.ev.length) { R.t += dt * 1000 * +$("#rpSpeed").value; if (R.t > R.t1) { R.t = R.t1; R.playing = false; } advance(R.t); }
  stepMoving(now, dt); stepTrips(dt); stepStress(dt); trucks.step(dt);
  const dist = camera.position.distanceTo(controls.target);
  // rendered cars (body, glass, lamps, wheels) at every distance: full detail up close, the lighter distance build of
  // the same car further out; box stand-ins only on request (?boxes)
  const RL = PERF.LEVELS[PERF.level].r;
  fleet.setRadii(RL[0], RL[1]);
  updateHero(); updateCamera(dt);
  if (look === "clean") { day.follow(controls.target, dist); if (now - shadowT > 700) { shadowT = now; const cs = dist < 450; G.cars.traverse((o) => { if (o.isMesh && o.userData.band === undefined) o.castShadow = cs; }); } }
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (view === "2d") map2d.draw();
  else {
    if (canvas.width !== Math.floor(w * renderer.getPixelRatio()) || canvas.height !== Math.floor(h * renderer.getPixelRatio())) renderer.setSize(w, h, false);
    if (view === "model") {
      modelView.cam.aspect = w / h; modelView.cam.updateProjectionMatrix(); modelView.ctl.update();
      if (modelView.grp) modelView.grp.rotation.y += dt * 0.25;
      renderer.render(modelView.scene, modelView.cam);
    } else {
      camera.aspect = w / h; camera.updateProjectionMatrix();
      if (controls.enabled) controls.update();
      fleet.flush(camera);
      renderer.render(scene, camera);
    }
  }
  if (now - sideT > 500) { sideT = now; renderBand(); if (Math.random() < 0.2) refreshSide(); if (selKey && fleet.moving.has(selKey)) renderSel(); }
  PERF.note(cost, now); PERF.next(cost);
}

await loadScene();
SP.init();
refreshOps();
renderCatalog();
map2d.init();
await startLive();
setView(QS.get("view") || "orbit");
if (QS.has("lowpower")) { PERF.level = PERF.LEVELS.length - 2; PERF.apply(); }
PERF.next(0);
// ------------------------------------------------------------------ embed API (one-page app at /): window.postMessage both ways
function post(m) { if (EMBED && parent !== window) parent.postMessage({ src: "yard3d", ...m }, location.origin); }
addEventListener("message", (e) => {
  if (e.origin !== location.origin || !e.data || e.data.src === "yard3d") return;
  const m = e.data;
  if (m.type === "select") { if (m.vin && fleet.rec.get(m.vin)) select(m.vin, { fly: m.fly !== false, quiet: true }); else if (!m.vin) select(null, { quiet: true }); }
  if (m.type === "fly" && Number.isFinite(m.x)) { const d = m.dist || 160; if (view !== "orbit" && view !== "top") setView("orbit");
    controls.target.copy(V(m.x, m.y, 0)); camera.position.copy(V(m.x - d * 0.35, m.y - d * 0.75, d * 0.7)); }
  if (m.type === "view" && m.view) setView(m.view);
  if (m.type === "look") setLook(m.look);
  if (m.type === "layer") { const cb = $(`[data-layer="${m.name}"]`); if (cb) { cb.checked = !!m.on; cb.onchange(); } }
  if (m.type === "ops") refreshOps();
  if (m.type === "pause") { PERF.hiddenByPage = !!m.on; PERF.pause(m.on || document.hidden); }
  if (m.type === "quality" && Number.isInteger(m.level)) { PERF.level = Math.max(0, Math.min(PERF.LEVELS.length - 1, m.level)); PERF.costs = []; PERF.apply(); }
  if (m.type === "route" && m.data) showRoute(m.data);
  if (m.type === "sim") SP.command(m);
  if (m.type === "home") { const [x0, y0, x1, y1] = extent; const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2; setView("orbit");
    camera.position.copy(V(cx - 250, cy - 420, 380)); controls.target.copy(V(cx, cy, 0)); }
});
post({ type: "ready", look, world: !!W });
if (QS.has("debug")) window.__yt = { THREE, scene, renderer, camera, controls, day, G, W };
if (new URLSearchParams(location.search).get("stress")) { $("#stress").checked = true; $("#stress").onchange({ target: $("#stress") }); }
// Phase 7 benchmark: time n full frames synchronously (motion + upload + draw + GPU finish), independent of rAF throttling
function bench(n = 30) {
  const gl = renderer.getContext(), ts = [];
  for (let k = 0; k < n; k++) {
    const t0 = performance.now();
    stepMoving(t0, 1 / 60); stepTrips(1 / 60); stepStress(1 / 60);
    updateHero(); camera.updateProjectionMatrix(); fleet.regroupAll = true; fleet.flush(camera); renderer.render(scene, camera); gl.finish();
    ts.push(performance.now() - t0);
  }
  ts.sort((a, b) => a - b);
  return { frames: n, median_ms: +ts[n >> 1].toFixed(2), p90_ms: +ts[Math.floor(n * 0.9)].toFixed(2), fps_equiv: +(1000 / ts[n >> 1]).toFixed(0),
    cars: fleet.count, moving_per_frame: fleet.moving.size + (stress ? stress.keys.length : 0), triangles: renderer.info.render.triangles,
    draw_calls: renderer.info.render.calls, canvas_px: [canvas.width, canvas.height] };
}
window.twin = { PERF, bench, renderer, modelView, hero, scene, fleet, trucks, applyLive, select, setView, camera, controls, map2d, V, get selKey() { return selKey; } };   // console / screenshots
