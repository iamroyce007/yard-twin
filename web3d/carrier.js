// Car-carrier truck and how cars are loaded onto it.
// A tractor with a two-deck trailer: the lower deck is a solid floor, the upper deck two open wheel tracks (so
// the cars underneath stay visible), a head position over the cab, and a pair of rear ramps that are lowered at
// the bay. Cars drive up the ramps forwards and park in a deck position; they stay on the truck and leave with it.
//
// Truck frame: x right, y up, front at -z, origin = footprint centre on the ground (L long, W wide).
import * as THREE from "three";
import { mergeGeometries } from "three/addons/utils/BufferGeometryUtils.js";

const COL = { cab: [0.86, 0.87, 0.88], cabStripe: [0.75, 0.1, 0.12], glass: [0.05, 0.07, 0.09], black: [0.04, 0.04, 0.045],
  frame: [0.16, 0.17, 0.19], deck: [0.33, 0.35, 0.37], rail: [0.85, 0.65, 0.1], tyre: [0.03, 0.03, 0.03], hub: [0.6, 0.62, 0.65],
  lamp: [0.95, 0.95, 0.9], tail: [0.7, 0.05, 0.05], chrome: [0.7, 0.72, 0.75] };

function coloured(g, rgb) {
  const ng = g.index ? g.toNonIndexed() : g; ng.deleteAttribute("uv"); ng.deleteAttribute("normal");
  const n = ng.attributes.position.count, c = new Float32Array(n * 3); for (let i = 0; i < n; i++) c.set(rgb, i * 3);
  ng.setAttribute("color", new THREE.BufferAttribute(c, 3)); return ng;
}
function box(parts, cx, cy, cz, sx, sy, sz, rgb, rx = 0) {
  const g = new THREE.BoxGeometry(sx, sy, sz); if (rx) g.rotateX(rx); g.translate(cx, cy, cz); parts.push(coloured(g, rgb));
}
function wheel(parts, x, z, r = 0.5, w = 0.32) {
  const t = new THREE.CylinderGeometry(r, r, w, 14); t.rotateZ(Math.PI / 2); t.translate(x, r, z); parts.push(coloured(t, COL.tyre));
  const h = new THREE.CylinderGeometry(r * 0.55, r * 0.55, w + 0.02, 10); h.rotateZ(Math.PI / 2); h.translate(x, r, z); parts.push(coloured(h, COL.hub));
}

export function carrierLayout(d) {
  const L = d.l || 18, W = d.w || 2.6;
  const zf = -L / 2, cabL = 2.5;
  return {
    L, W, cabL, zf,
    lowerY: 0.95, upperY: 2.72, headY: 3.35,
    trailer0: zf + cabL + 0.3, trailer1: L / 2,
    rampLen: 3.2,
  };
}

// deck position k (1-based) -> [x, y, z] in the truck frame. Loading order as on a real carrier: the head
// position over the cab first, then the upper deck front to back, then the lower deck front to back.
export function deckSlot(k, d) {
  const C = carrierLayout(d), span = C.trailer1 - C.trailer0, pitch = span / 3;
  const zs = [0, 1, 2].map((i) => C.trailer0 + pitch * (i + 0.5));
  const order = [[0, C.headY, C.zf + 1.25], ...zs.map((z) => [0, C.upperY, z]), ...zs.map((z) => [0, C.lowerY, z])];
  return order[(Math.max(1, k) - 1) % order.length];
}

// path from a start point (truck frame) up the rear ramps to the deck position, as [x, y, z] points
export function loadPath(start, slot, d) {
  const C = carrierLayout(d), back = C.L / 2;
  const pts = [start];
  // line up behind the truck first (a little to the side if the car comes from beside the trailer)
  if (Math.abs(start[0]) > 1.2 || start[2] < back + 4) pts.push([Math.sign(start[0] || 1) * 1.5, 0, back + C.rampLen + 6]);
  pts.push([0, 0, back + C.rampLen + 3], [0, 0, back + C.rampLen], [0, C.lowerY, back - 0.2]);
  if (slot[1] > C.lowerY + 0.1) {
    // up the trailer's inner ramp onto the upper deck
    pts.push([0, C.lowerY, back - 0.8], [0, C.upperY, back - 4.6]);
    if (slot[1] > C.upperY + 0.1) pts.push([0, C.upperY, C.trailer0 + 0.6], [0, C.headY, C.trailer0 - 1.0]);
  }
  pts.push(slot);
  return pts;
}

export function carrierGeometry(d) {
  const C = carrierLayout(d), W = C.W, p = [];
  // ---- tractor
  const zc = C.zf + C.cabL / 2;
  box(p, 0, 1.75, zc, W - 0.1, 1.9, C.cabL - 0.2, COL.cab);                         // cab box
  box(p, 0, 2.9, zc + 0.15, W - 0.2, 0.45, C.cabL - 0.6, COL.cab);                   // sleeper roof
  box(p, 0, 2.05, C.zf + 0.06, W - 0.35, 0.9, 0.06, COL.glass);                     // windscreen
  for (const s of [-1, 1]) {
    box(p, s * (W / 2 - 0.02), 2.05, zc - 0.35, 0.05, 0.7, 0.9, COL.glass);          // door windows
    box(p, s * (W / 2 + 0.12), 2.1, C.zf + 0.3, 0.06, 0.45, 0.12, COL.black);       // mirrors
    box(p, s * (W / 2 - 0.35), 0.95, C.zf + 0.02, 0.32, 0.18, 0.06, COL.lamp);      // headlamps
  }
  box(p, 0, 1.1, C.zf + 0.04, W - 1.0, 0.55, 0.05, COL.chrome);                    // grille
  box(p, 0, 0.62, C.zf + 0.08, W, 0.3, 0.2, COL.black);                              // bumper
  box(p, 0, 1.25, zc, W + 0.01, 0.12, C.cabL - 0.3, COL.cabStripe);                 // livery stripe
  // ---- chassis (dark frame along the whole length) and wheels
  box(p, 0, 0.72, 0, 1.0, 0.25, C.L - 0.4, COL.frame);
  for (const s of [-1, 1]) {
    wheel(p, s * (W / 2 - 0.2), C.zf + 1.4);
    for (const z of [C.trailer0 + 0.9, C.trailer0 + 2.0]) wheel(p, s * (W / 2 - 0.2), z);      // drive axles
    for (const z of [C.trailer1 - 3.4, C.trailer1 - 2.3, C.trailer1 - 1.2]) wheel(p, s * (W / 2 - 0.2), z);
  }
  // ---- trailer: lower deck floor, side rails, posts, upper deck wheel tracks, head rack over the cab
  const tz = (C.trailer0 + C.trailer1) / 2, tl = C.trailer1 - C.trailer0;
  box(p, 0, C.lowerY - 0.06, tz, W - 0.1, 0.12, tl, COL.deck);
  for (const s of [-1, 1]) {
    box(p, s * (W / 2 - 0.04), C.lowerY + 0.05, tz, 0.08, 0.22, tl, COL.frame);
    box(p, s * (W / 2 - 0.04), C.upperY + 0.2, tz, 0.06, 0.08, tl, COL.rail);       // upper guard rail
    box(p, s * (W / 2 - 0.04), C.upperY - 0.08, tz, 0.1, 0.16, tl, COL.frame);      // upper deck side beam
    box(p, s * 0.72, C.upperY - 0.05, tz, 0.55, 0.06, tl, COL.deck);                // upper wheel tracks
    for (let k = 0; k <= 6; k++) box(p, s * (W / 2 - 0.04), (C.lowerY + C.upperY) / 2 + 0.1, C.trailer0 + (tl * k) / 6, 0.09, C.upperY - C.lowerY + 0.4, 0.09, COL.frame);
    box(p, s * (W / 2 - 0.04), C.headY - 0.08, C.zf + 1.25, 0.08, 0.12, C.cabL + 0.6, COL.frame);   // head rack
    box(p, s * 0.72, C.headY - 0.05, C.zf + 1.25, 0.55, 0.06, C.cabL + 0.6, COL.deck);
    box(p, s * (W / 2 - 0.04), (C.headY + 0.75) / 2, C.trailer0 + 0.05, 0.1, C.headY - 0.75, 0.1, COL.frame);
    box(p, s * (W / 2 - 0.3), C.lowerY - 0.2, C.trailer1 - 0.05, 0.3, 0.12, 0.06, COL.tail);  // tail lamps
  }
  const g = mergeGeometries(p); g.computeVertexNormals(); return g;
}

// the two rear ramps, lowered (at the bay) or stowed upright (on the road)
export function rampGeometry(d, lowered = true) {
  const C = carrierLayout(d), p = [];
  const len = Math.hypot(C.rampLen, C.lowerY), ang = Math.atan2(C.lowerY, C.rampLen);
  for (const s of [-1, 1]) {
    const g = new THREE.BoxGeometry(0.5, 0.06, len);
    if (lowered) { g.rotateX(-ang); g.translate(s * 0.72, C.lowerY / 2, C.L / 2 + C.rampLen / 2); }
    else { g.rotateX(-Math.PI / 2 + 0.12); g.translate(s * 0.72, C.lowerY + len / 2 - 0.1, C.L / 2 + 0.1); }
    p.push(coloured(g, COL.deck));
  }
  const g = mergeGeometries(p); g.computeVertexNormals(); return g;
}
