// The four catalogue cars as crisp 3D models: data/3d/cars/models/<model>.bin, made by tools/car_assets/neat/ (docs/CAR_MODELS.md).
// Real metres, y up, front to -z, origin = footprint centre on the ground. Each file holds four detail levels (hero, fleet, mid,
// far) of four parts: body and roof (painted by the viewer), glass (everything unpainted, coloured per vertex) and one wheel.
import * as THREE from "three";

const NAMES = ["Kwid", "Kiger", "Triber", "Duster"];

function part(buf, base, h, classes, wheel) {
  const g = new THREE.BufferGeometry();
  const p = new Int16Array(buf, base + h.p, h.n * 3), q = new Int8Array(buf, base + h.q, h.n * 4), c = new Uint8Array(buf, base + h.c, h.n);
  const pos = new Float32Array(h.n * 3), nor = new Float32Array(h.n * 3);
  for (let i = 0; i < h.n * 3; i++) pos[i] = p[i] / 10000;
  for (let i = 0; i < h.n; i++) for (let a = 0; a < 3; a++) nor[i * 3 + a] = q[i * 4 + a] / 127;
  g.setAttribute("position", new THREE.BufferAttribute(pos, 3)); g.setAttribute("normal", new THREE.BufferAttribute(nor, 3));
  if (wheel !== undefined) {
    const col = new Float32Array(h.n * 3), sur = new Float32Array(h.n * 2), k = new THREE.Color();
    const pal = classes.map((e) => e && [...k.setHex(e[0], THREE.SRGBColorSpace).toArray(), e[1], e[2]]);
    for (let i = 0; i < h.n; i++) { const e = pal[c[i]]; col[i * 3] = e[0]; col[i * 3 + 1] = e[1]; col[i * 3 + 2] = e[2]; sur[i * 2] = e[3]; sur[i * 2 + 1] = e[4]; }
    g.setAttribute("color", new THREE.BufferAttribute(col, 3)); g.setAttribute("surf", new THREE.BufferAttribute(sur, 2));
  }
  g.setIndex(new THREE.BufferAttribute(h.big ? new Uint32Array(buf, base + h.i, h.t * 3) : new Uint16Array(buf, base + h.i, h.t * 3), 1));
  g.computeBoundingSphere(); return g;
}

// roughness and metalness per vertex, so glass, chrome, lamps and plastic can share one draw call
export function surfaceMaterial(m) {
  m.onBeforeCompile = (s) => {
    s.vertexShader = s.vertexShader.replace("#include <common>", "#include <common>\nattribute vec2 surf; varying vec2 vSurf;").replace("#include <begin_vertex>", "#include <begin_vertex>\nvSurf = surf;");
    s.fragmentShader = s.fragmentShader.replace("#include <common>", "#include <common>\nvarying vec2 vSurf;")
      .replace("#include <roughnessmap_fragment>", "float roughnessFactor = vSurf.x;").replace("#include <metalnessmap_fragment>", "float metalnessFactor = vSurf.y;");
  };
  m.customProgramCacheKey = () => "surf"; return m;
}

export async function loadCarModels(dir) {
  const out = {};
  await Promise.all(NAMES.map(async (name) => {
    try {
      const r = await fetch(`${dir}${name.toLowerCase()}.bin`); if (!r.ok) throw new Error(r.status);
      const buf = await r.arrayBuffer(), n = new DataView(buf).getUint32(0, true);
      const head = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 4, n))), base = 4 + n, lod = {};
      for (const [k, l] of Object.entries(head.lod)) lod[k] = { body: part(buf, base, l.body, head.classes), roof: part(buf, base, l.roof, head.classes),
        glass: part(buf, base, l.glass, head.classes, false), wheel: part(buf, base, l.wheel, head.classes, true) };
      out[name] = { r: head.r, wheels: head.wheels, iou: head.iou, lod };
    } catch (e) { console.warn("car model", name, e); }          // that car falls back to carbuild.js
  }));
  return out;
}
