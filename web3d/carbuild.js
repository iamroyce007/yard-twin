// Procedural cars: clean, crisp models of each catalogue model, built from its real size (data/models.csv via
// cars.json dims_m), its plan outline (plan.half: width along the car, traced) and its side profile measured on
// the configurator side views (cars.json side: roofline, beltline, wheel centres; tools/car_assets/side_profile.py).
// Original geometry made here, not a copy of any maker's model.
//
// Frame: x right, y up, front at -z, origin = footprint centre on the ground (same as the fleet instancing).
// Output kit: body (paint), roof (paint, the second colour of dual-tone cars), glass (everything else, coloured per
// vertex: glass, black plastics, chrome, lamps, plates), wheel (one wheel, axle along x, coloured per vertex),
// wheels (the 4 wheel centres), r (tyre radius). Two detail levels: "fleet" (~1,500 triangles: thousands of cars
// at once) and "hero" (the selected car and the 3D-model view).
import * as THREE from "three";
import { mergeGeometries } from "three/addons/utils/BufferGeometryUtils.js";

const C = {
  glass: [0.035, 0.05, 0.065], black: [0.035, 0.037, 0.04], trim: [0.075, 0.078, 0.085], chrome: [0.72, 0.74, 0.77],
  lamp: [0.93, 0.95, 0.97], lampIn: [0.55, 0.6, 0.66], tail: [0.62, 0.035, 0.04], amber: [0.95, 0.5, 0.08], plate: [0.92, 0.92, 0.9],
  tyre: [0.03, 0.03, 0.032], rim: [0.68, 0.7, 0.73], rimDark: [0.11, 0.115, 0.12], disc: [0.32, 0.32, 0.33], well: [0.02, 0.02, 0.022],
};
const SUV = /suv|mpv/i;

function sampler(xs, ys) {
  return (u) => {
    if (u <= xs[0]) return ys[0];
    if (u >= xs[xs.length - 1]) return ys[ys.length - 1];
    let lo = 0, hi = xs.length - 1;
    while (hi - lo > 1) { const m = (lo + hi) >> 1; if (xs[m] <= u) lo = m; else hi = m; }
    const t = (u - xs[lo]) / (xs[hi] - xs[lo]); return ys[lo] + (ys[hi] - ys[lo]) * t;
  };
}
const smooth = (f, w = 0.012) => (u) => (f(u - w) + 2 * f(u) + f(u + w)) / 4;

// rounded trapezoid ring, counter-clockwise seen from the front, starting at the bottom centre
// returns { pts: [[x, y]...], seg: ["bottom" | "lowcorner" | "side" | "topcorner" | "top", ...] } (seg i = pts i -> i+1)
function ring(yb, yt, wb, wt, rb, rt, kc) {
  const h = Math.max(0.002, yt - yb);
  rb = Math.min(rb, h * 0.45, wb * 0.45); rt = Math.min(rt, h * 0.5, wt * 0.6);
  const right = [], seg = [];
  right.push([0, yb], [wb - rb, yb]); seg.push("bottom");
  for (let k = 1; k <= kc; k++) { const a = -Math.PI / 2 + (k / kc) * Math.PI / 2; right.push([wb - rb + rb * Math.cos(a), yb + rb + rb * Math.sin(a)]); seg.push("lowcorner"); }
  // side from (wb, yb+rb) to (wt, yt-rt), with a slight outward bulge at the shoulder
  const ns = 2;
  for (let k = 1; k <= ns; k++) { const t = k / ns; right.push([wb + (wt - wb) * t, yb + rb + (h - rb - rt) * t]); seg.push("side"); }
  for (let k = 1; k <= kc; k++) { const a = (k / kc) * Math.PI / 2; right.push([wt - rt + rt * Math.cos(a), yt - rt + rt * Math.sin(a)]); seg.push("topcorner"); }
  right.push([0, yt]); seg.push("top");
  // mirror: left side, back down to the bottom centre
  const pts = [...right], segs = [...seg];
  for (let k = right.length - 2; k >= 0; k--) { pts.push([-right[k][0], right[k][1]]); segs.push(seg[k]); }
  return { pts, seg: segs };
}

// builder for one mesh made of quads / boxes, with an optional colour per vertex
class Mesh {
  constructor(col) { this.p = []; this.c = []; this.col = !!col; }
  tri(a, b, c, rgb) { this.p.push(...a, ...b, ...c); if (this.col) for (let k = 0; k < 3; k++) this.c.push(...rgb); }
  quad(a, b, c, d, rgb) { this.tri(a, b, c, rgb); this.tri(a, c, d, rgb); }
  box(cx, cy, cz, sx, sy, sz, rgb, rotY = 0) {
    const g = new THREE.BoxGeometry(sx, sy, sz); if (rotY) g.rotateY(rotY); g.translate(cx, cy, cz);
    this.geom(g, rgb);
  }
  geom(g, rgb) {
    const ng = g.index ? g.toNonIndexed() : g, a = ng.attributes.position.array;
    for (let i = 0; i < a.length; i++) this.p.push(a[i]);
    if (this.col) for (let i = 0; i < a.length / 3; i++) this.c.push(...rgb);
  }
  build(smoothNormals = false) {
    let g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(this.p, 3));
    if (this.col) g.setAttribute("color", new THREE.Float32BufferAttribute(this.c, 3));
    if (smoothNormals && this.p.length) {
      g = weld(g);                       // weld shared vertices so the lofted panels shade smoothly
    }
    g.computeVertexNormals();
    return g;
  }
}
function weld(g, tol = 1e-4) {
  const a = g.attributes.position.array, c = g.attributes.color?.array, map = new Map(), pos = [], col = [], idx = [];
  for (let i = 0; i < a.length / 3; i++) {
    const k = `${Math.round(a[i * 3] / tol)},${Math.round(a[i * 3 + 1] / tol)},${Math.round(a[i * 3 + 2] / tol)}` + (c ? `,${c[i * 3].toFixed(3)}` : "");
    let j = map.get(k);
    if (j === undefined) { j = pos.length / 3; map.set(k, j); pos.push(a[i * 3], a[i * 3 + 1], a[i * 3 + 2]); if (c) col.push(c[i * 3], c[i * 3 + 1], c[i * 3 + 2]); }
    idx.push(j);
  }
  const o = new THREE.BufferGeometry();
  o.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
  if (c) o.setAttribute("color", new THREE.Float32BufferAttribute(col, 3));
  o.setIndex(idx); return o;
}

// one wheel: tyre (rounded section, lathed) + alloy rim with spokes on both faces; axle along x
export function wheelGeometry(r, w, hero, mid = false, far = false) {
  const S = hero ? 40 : 12, parts = [];
  const rimR = r * 0.64, e = Math.min(0.035, w * 0.2);
  if (mid || far) {                                // distance wheel: tyre + silver rim face each side (~64 / ~36 triangles)
    const sg = far ? 6 : 8;
    const prof = (far ? [[rimR, -w / 2], [r, -w / 2], [r, w / 2], [rimR, w / 2]] : [[rimR, -w / 2], [r, -w / 2 + e], [r, w / 2 - e], [rimR, w / 2]]).map(([x, y]) => new THREE.Vector2(x, y));
    parts.push([new THREE.LatheGeometry(prof, sg), C.tyre]);
    for (const sgn of [-1, 1]) { const f = new THREE.CircleGeometry(rimR, sg); f.rotateX(sgn * Math.PI / 2); f.translate(0, sgn * (w / 2 - 0.02), 0); parts.push([f, C.rim]); }
  } else {
  const prof = [[rimR, -w / 2], [r - e, -w / 2], [r - e * 0.3, -w / 2 + e * 0.3], [r, -w / 2 + e], [r, w / 2 - e], [r - e * 0.3, w / 2 - e * 0.3], [r - e, w / 2], [rimR, w / 2]]
    .map(([x, y]) => new THREE.Vector2(x, y));
  const tyre = new THREE.LatheGeometry(prof, S); parts.push([tyre, C.tyre]);
  // rim: dark barrel, bright lip, spokes, hub, brake disc behind
  const barrel = new THREE.CylinderGeometry(rimR, rimR, w * 0.9, S, 1, true); parts.push([barrel, C.rimDark]);
  if (hero) { const disc = new THREE.CylinderGeometry(rimR * 0.62, rimR * 0.62, w * 0.25, 24); parts.push([disc, C.disc]); }
  if (!hero) {                                     // fleet: spokes as plates through the whole rim, seen from both sides
    for (let k = 0; k < 5; k++) { const sp = new THREE.BoxGeometry(0.06, w * 0.86, rimR * 1.7); sp.rotateY((k / 5) * Math.PI); parts.push([sp, C.rim]); }
    const hub = new THREE.CylinderGeometry(rimR * 0.22, rimR * 0.22, w * 0.9, 6); parts.push([hub, C.rim]);
  } else for (const sgn of [-1, 1]) {
    const lip = new THREE.RingGeometry(rimR * 0.9, rimR * 1.02, S); lip.rotateX(sgn * Math.PI / 2); lip.translate(0, sgn * (w / 2 - 0.004), 0); parts.push([lip, C.rim]);
    const face = new THREE.CircleGeometry(rimR * 0.9, S); face.rotateX(sgn * Math.PI / 2); face.translate(0, sgn * (w / 2 - 0.03), 0); parts.push([face, C.rimDark]);
    const n = 5;
    for (let k = 0; k < n; k++) {
      const sp = new THREE.BoxGeometry(hero ? 0.05 : 0.06, 0.022, rimR * 0.82);
      sp.translate(0, 0, rimR * 0.48); sp.rotateY((k / n) * Math.PI * 2); sp.translate(0, sgn * (w / 2 - 0.018), 0); parts.push([sp, C.rim]);
      if (hero) { const sp2 = new THREE.BoxGeometry(0.03, 0.02, rimR * 0.8); sp2.translate(0.022, 0, rimR * 0.5); sp2.rotateY((k / n) * Math.PI * 2 + 0.2); sp2.translate(0, sgn * (w / 2 - 0.02), 0); parts.push([sp2, C.rim]); }
    }
    const hub = new THREE.CylinderGeometry(rimR * 0.2, rimR * 0.22, 0.03, hero ? 16 : 6); hub.translate(0, sgn * (w / 2 - 0.01), 0); parts.push([hub, C.rim]);
  }
  }
  const geos = parts.map(([g, rgb]) => {
    const ng = g.index ? g.toNonIndexed() : g; ng.deleteAttribute("uv"); ng.deleteAttribute("normal");
    const n = ng.attributes.position.count, cc = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) cc.set(rgb, i * 3);
    ng.setAttribute("color", new THREE.BufferAttribute(cc, 3)); return ng;
  });
  const g = mergeGeometries(geos); g.rotateZ(Math.PI / 2);         // lathe axis y -> axle along x
  g.computeVertexNormals(); return g;
}

export function buildCar(name, m, detail = "fleet") {
  const hero = detail === "hero", far = detail === "far", mid = detail === "mid" || far;   // mid: the same car with fewer sections and
  // small parts left out (distance); far: fewer sections again, lamps / grille / plates / wheels only (the many cars far away)
  const { length: L, width: W, height: H } = m.dims_m;
  const side = m.side, plan = m.plan;
  const body = (m.body || "").toLowerCase(), suv = SUV.test(body);
  const half = sampler(plan.u, plan.half.map((v) => v * W / 2));
  const tmax = Math.max(...side.top);
  const top0 = smooth(sampler(side.u, side.top.map((v) => v / tmax)));
  let tpk = 0; for (let u = 0; u <= 1; u += 0.005) tpk = Math.max(tpk, top0(u));
  const topM = (u) => top0(u) / tpk * H;
  // nose: the side views lose the bumper face in shadow (the traced top drops to the ground before u ~ 0.06), so
  // the front face is rebuilt as a slightly raked panel from bumper to bonnet edge
  const uN = 0.1, tN = topM(uN);
  const top = (u) => u >= uN ? topM(u) : tN * (0.8 + 0.2 * Math.sin((Math.PI / 2) * (u / uN)));
  const [c0, k] = side.belt_line || [0.6, 0.15];
  const belt = (u) => (c0 + k * u) * H;
  const [g0, g1] = plan.glass, [r0, r1] = plan.roof;
  const wr = (m.lods?.lod0?.wheel_r) || side.wheel_r * H, ww = Math.max(0.17, (m.lods?.lod0?.wheel_w) || 0.19);
  const wu = side.wheels || plan.wheels;
  const zOf = (u) => -L / 2 + u * L;
  const clear = suv ? 0.2 : 0.16;
  const ra = wr + 0.045;                                          // wheel arch radius
  const wheelsZ = wu.map(zOf);
  const archY = (z) => { let y = 0; for (const zw of wheelsZ) { const d = Math.abs(z - zw); if (d < ra) y = Math.max(y, wr + Math.sqrt(ra * ra - d * d)); } return y; };
  const lowTop = (u) => Math.min(top(u), belt(u));
  const kc = hero ? 5 : mid ? 1 : 2;

  // stations: dense at the nose and tail and around the arches
  const N = hero ? 90 : far ? 7 : mid ? 11 : 20, us = [];
  for (let i = 0; i <= N; i++) { const t = i / N; us.push(0.004 + 0.992 * (t - Math.sin(2 * Math.PI * t) / (2 * Math.PI) * 0.6)); }
  for (const w of wu) for (const d of (hero ? [-1, -0.7, -0.35, 0, 0.35, 0.7, 1] : far ? [-1, 1] : mid ? [-1, 0, 1] : [-1, -0.5, 0, 0.5, 1])) us.push(w + d * ra / L);
  us.sort((a, b) => a - b);
  const U = us.filter((u, i) => i === 0 || u - us[i - 1] > 0.002);

  // lower body (paint): rounded section from the sill (raised over the wheels: arches) to the beltline / bonnet / boot
  const paint = new Mesh(false), roof = new Mesh(false), trim = new Mesh(true);
  const lowerRings = U.map((u) => {
    const z = zOf(u), hw = half(u), yt = lowTop(u);
    const yb = Math.min(yt - 0.03, Math.max(clear, archY(z)));
    // shoulder: the side tucks in towards the top; the nose and tail round off (plan half-width already narrows)
    return { z, u, r: ring(yb, yt, hw * 0.985, hw - Math.min(0.07, hw * 0.06), 0.09, Math.min(0.2, (yt - yb) * 0.45), kc) };
  });
  const loft = (rings, pick) => {
    for (let i = 0; i < rings.length - 1; i++) {
      const A = rings[i], B = rings[i + 1], n = A.r.pts.length;
      const uMid = (A.u + B.u) / 2;
      for (let j = 0; j < n - 1; j++) {
        const p = (R, q) => [R.r.pts[q][0], R.r.pts[q][1], R.z];
        const target = pick(A.r.seg[j], uMid, j, n);
        if (!target) continue;
        const [mesh, rgb] = target;
        // winding: outward normals
        mesh.quad(p(A, j), p(A, j + 1), p(B, j + 1), p(B, j), rgb);
      }
    }
  };
  loft(lowerRings, (seg) => [paint]);
  // nose and tail caps
  const cap = (R, flip) => { const c = R.r.pts.reduce((s, q) => [s[0] + q[0], s[1] + q[1]], [0, 0]).map((v) => v / R.r.pts.length);
    for (let j = 0; j < R.r.pts.length - 1; j++) { const a = [...R.r.pts[j], R.z], b = [...R.r.pts[j + 1], R.z], cc = [c[0], c[1], R.z];
      flip ? paint.tri(cc, a, b) : paint.tri(cc, b, a); } };
  cap(lowerRings[0], false); cap(lowerRings[lowerRings.length - 1], true);

  // greenhouse: glass band with pillars and the roof panel
  const uA = g0 + 0.5 * (r0 - g0), uC = r1 + 0.3 * (g1 - r1), uB = uA + 0.52 * (uC - uA);
  const gh = U.filter((u) => top(u) - belt(u) > 0.015).map((u) => {
    const z = zOf(u), hw = half(u), yb = belt(u), yt = top(u);
    const wb = hw - Math.min(0.07, hw * 0.06) - 0.005, wt = Math.max(0.2, hw * (suv ? 0.76 : 0.72));
    return { z, u, r: ring(yb - 0.01, yt, wb, wt, 0.01, Math.min(0.16, (yt - yb) * 0.4), kc) };
  });
  const sideOpen = (u) => u > uA && u < uC;
  loft(gh, (seg, u, j, n) => {
    if (seg === "bottom" || seg === "lowcorner") return null;
    if (seg === "top") return u >= r0 && u <= r1 ? [roof] : [trim, C.glass];
    if (seg === "topcorner") return u >= r0 && u <= r1 ? [roof] : [paint];
    // side: window between the A and C pillars, black B pillar, painted C pillar and sill
    if (Math.abs(u - uB) < 0.014) return [trim, C.black];
    return sideOpen(u) ? [trim, C.glass] : [paint];
  });

  // ---- details (trim mesh, coloured per vertex)
  const yAt = (u) => lowTop(u);
  // surface z at the nose / tail for a point (x, y): first station whose section contains it
  const inside = (R, x, y) => { const p = R.r.pts; let c = false; for (let i = 0, j = p.length - 1; i < p.length; j = i++) {
    if ((p[i][1] > y) !== (p[j][1] > y) && x < (p[j][0] - p[i][0]) * (y - p[i][1]) / (p[j][1] - p[i][1]) + p[i][0]) c = !c; } return c; };
  const frontZ = (x, y) => { for (const R of lowerRings) if (inside(R, x, y)) return R.z; return zOf(0.05); };
  const rearZ = (x, y) => { for (let i = lowerRings.length - 1; i >= 0; i--) if (inside(lowerRings[i], x, y)) return lowerRings[i].z; return zOf(0.95); };
  // a part on the nose / tail: its outer face just proud of the furthest-out body point it covers
  const span = (x, y, sx, sy) => { const o = []; for (const a of [-0.5, 0, 0.5]) for (const b of [-0.5, 0, 0.5]) o.push([x + a * sx, y + b * sy]); return o; };
  const onFront = (x, y, sx, sy, rgb, depth = 0.12, out = 0.015, wide = false) => { const z = wide ? frontZ(x, y) : Math.min(...span(x, y, sx, sy).map(([a, b]) => frontZ(a, b)));
    trim.box(x, y, z - out + depth / 2, sx, sy, depth, rgb); };
  const onRear = (x, y, sx, sy, rgb, depth = 0.12, out = 0.015, wide = false) => { const z = wide ? rearZ(x, y) : Math.max(...span(x, y, sx, sy).map(([a, b]) => rearZ(a, b)));
    trim.box(x, y, z + out - depth / 2, sx, sy, depth, rgb); };
  const hwF = half(0.05), hwR = half(0.95);
  const yHL = yAt(0.03) - 0.1;
  const yTL = yAt(0.95) - 0.13;
  for (const s of [-1, 1]) {
    // headlamp: dark housing, bright projector lens and LED signature strip
    onFront(s * hwF * 0.64, yHL, 0.4, 0.13, C.black, 0.12, 0.012);
    if (far) onFront(s * hwF * 0.64, yHL + 0.005, 0.26, 0.075, C.lamp, 0.12, 0.022);
    else { onFront(s * hwF * 0.58, yHL + 0.005, 0.13, 0.075, C.lamp, 0.12, 0.022);
      onFront(s * hwF * 0.74, yHL + 0.005, 0.11, 0.065, C.lampIn, 0.12, 0.022);
      onFront(s * hwF * 0.64, yHL - 0.052, 0.36, 0.018, C.lamp, 0.12, 0.024); }
    onRear(s * hwR * 0.72, yTL, 0.36, 0.14, [0.25, 0.02, 0.025], 0.12, 0.012);
    onRear(s * hwR * 0.72, yTL + 0.025, 0.32, 0.035, C.tail, 0.12, 0.022);
    if (mid) continue;
    onFront(s * hwF * 0.78, 0.44, 0.15, 0.07, C.black, 0.12, 0.012);           // fog-lamp bezel
    onFront(s * hwF * 0.78, 0.44, 0.07, 0.04, C.lampIn, 0.12, 0.02);
    // tail lamp (above): dark-red housing with a bright red bar; amber indicator and reversing lamp
    onRear(s * hwR * 0.66, yTL - 0.035, 0.1, 0.035, C.amber, 0.12, 0.022);
    onRear(s * hwR * 0.82, yTL - 0.035, 0.1, 0.035, C.lamp, 0.12, 0.022);    // reversing lamp
  }
  onFront(0, yHL - 0.02, hwF * 0.78, 0.15, C.black, 0.12, 0.012, true);   // grille
  if (!mid) {
  onFront(0, yHL + 0.06, hwF * 0.78, 0.02, C.chrome, 0.12, 0.02, true);   // grille top bar
  onFront(0, yHL - 0.02, 0.16, 0.06, C.chrome, 0.12, 0.022, true);        // badge
  onRear(0, yTL + 0.02, 0.14, 0.05, C.chrome, 0.12, 0.022, true);
  }
  onFront(0, 0.36, hwF * 1.05, 0.12, C.black, 0.12, 0.01, true);           // lower intake
  onFront(0, 0.52, 0.5, 0.11, C.plate, 0.06, 0.015, true);
  onRear(0, yTL - 0.2, 0.5, 0.11, C.plate, 0.06, 0.015, true);
  onRear(0, clear + 0.12, hwR * 1.8, 0.16, suv ? C.black : C.trim, 0.14, 0.008, true);   // rear bumper lower
  onFront(0, clear + 0.09, hwF * 1.7, 0.12, suv ? C.black : C.trim, 0.14, 0.008, true);
  if (suv && !mid) { onFront(0, clear + 0.06, hwF * 0.9, 0.05, C.chrome, 0.12, 0.015, true); onRear(0, clear + 0.08, hwR * 0.9, 0.05, C.chrome, 0.12, 0.015, true); }  // skid plates
  // side: sill / cladding, wheel-arch flares, door seams, handles, mirrors
  const zs0 = wheelsZ[0] + ra + 0.02, zs1 = wheelsZ[1] - ra - 0.02;
  for (const s of [-1, 1]) {
    const hwm = half(0.5);
    trim.box(s * (hwm * 0.985 + 0.004), clear + 0.07, (zs0 + zs1) / 2, 0.03, 0.13, zs1 - zs0, suv ? C.black : C.trim);
    // flares: ribbon around each arch, standing out from the body side
    for (const zw of wheelsZ) {
      const uw = (zw + L / 2) / L, x = s * (half(uw) * 0.985 + 0.012), steps = hero ? 18 : far ? 2 : mid ? 3 : 7, wid = suv ? 0.07 : 0.03;
      for (let q = 0; q < steps; q++) {
        const a0 = Math.PI * q / steps, a1 = Math.PI * (q + 1) / steps;
        const P = (a, rr) => [x, wr + Math.sin(a) * rr, zw + Math.cos(a) * rr];
        const A0 = P(a0, ra), A1 = P(a1, ra), B0 = P(a0, ra + wid), B1 = P(a1, ra + wid);
        if (s > 0) trim.quad(A0, A1, B1, B0, suv ? C.black : C.trim); else trim.quad(A0, B0, B1, A1, suv ? C.black : C.trim);
      }
      // dark wheel well behind the wheel
      trim.box(0, (wr + ra) / 2 + 0.03, zw, half(uw) * 2 - 0.3, wr + 0.05, ra * 1.9, C.well);
    }
    if (mid) continue;
    // door seams (thin dark lines) and handles
    const seam = (u) => { const z = zOf(u), y0 = Math.max(clear + 0.12, archY(z) + 0.02), y1 = belt(u) - 0.02; if (y1 > y0) trim.box(s * (half(u) * 0.985 + 0.002), (y0 + y1) / 2, z, 0.006, y1 - y0, 0.006, C.trim); };
    seam(uA - 0.02); seam(uB); seam(Math.min(uC - 0.04, wu[1] - ra / L - 0.01));
    for (const uh of [uB - 0.08, uC - 0.12]) trim.box(s * (half(uh) * 0.985 + 0.012), belt(uh) - 0.09, zOf(uh), 0.02, 0.03, 0.14, C.chrome);
    // mirror on a short arm at the A-pillar base
    const um = g0 + 0.035, zm = zOf(um), xm = s * (half(um) - 0.02);
    trim.box(xm + s * 0.12, belt(um) + 0.1, zm, 0.2, 0.12, 0.09, C.black);
    trim.box(xm + s * 0.03, belt(um) + 0.06, zm, 0.08, 0.03, 0.05, C.black);
    if (suv) {                                                               // roof rails
      const z0 = zOf(r0 + 0.02), z1 = zOf(r1 - 0.01), um2 = (r0 + r1) / 2, wt = half(um2) * 0.76;
      for (const zz of [z0 + 0.06, z1 - 0.06]) trim.box(s * (wt - 0.1), top(um2) - 0.005, zz, 0.04, 0.05, 0.08, C.black);   // feet
      trim.box(s * (wt - 0.1), top(um2) + 0.03, (z0 + z1) / 2, 0.035, 0.03, z1 - z0, C.black);
    }
  }
  // dark underside so the car does not look hollow from low angles
  trim.box(0, clear + 0.01, 0, half(0.5) * 1.9, 0.02, L * 0.88, C.well);

  const wheels = wheelsZ.flatMap((z) => [-1, 1].map((s) => [s * (half((z + L / 2) / L) * 0.985 - ww / 2 - 0.02), wr, z]));
  return { body: paint.build(true), roof: roof.build(true), glass: trim.build(false), wheel: wheelGeometry(wr, ww, hero, mid && !far, far), wheels, r: wr, dims: m.dims_m };
}
