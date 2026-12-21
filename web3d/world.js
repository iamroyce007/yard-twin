// Clean world render ("clean" mode, the default): a cut-and-clear reconstruction of the whole plant
// from data/3d/world/world.json (recon/world.py). Ground: land cover classified from the imagery
// (built / grass / trees / soil / water) painted as flat colours, not the photo. On top: asphalt road
// polygons with white edge lines, dashed centre lines and direction arrows, paved yard and zones,
// extruded buildings with roof colours sampled from the imagery, instanced low-poly trees.
// Frames: ENU metres, three.js y-up: ENU (x, y, z) -> three (x, z, -y).
import * as THREE from "three";
import { mergeGeometries, mergeVertices } from "three/addons/utils/BufferGeometryUtils.js";

const flat = (geo, y) => { geo.rotateX(-Math.PI / 2); geo.translate(0, y, 0); return geo; };
const shape = (o, h) => {
  const s = new THREE.Shape(o.map((p) => new THREE.Vector2(p[0], p[1])));
  for (const r of h || []) s.holes.push(new THREE.Path(r.map((p) => new THREE.Vector2(p[0], p[1]))));
  return s;
};

// thin quads along polylines (paint lines are ~0.15 m wide: a 1-px GL line would vanish up close)
function ribbons(lines, width, y) {
  const pos = [], idx = [];
  const hw = width / 2;
  for (const l of lines) for (let i = 1; i < l.length; i++) {
    const [ax, ay] = l[i - 1], [bx, by] = l[i], L = Math.hypot(bx - ax, by - ay);
    if (L < 1e-3) continue;
    const nx = (-(by - ay) / L) * hw, ny = ((bx - ax) / L) * hw, k = pos.length / 3;
    pos.push(ax + nx, y, -(ay + ny), ax - nx, y, -(ay - ny), bx - nx, y, -(by - ny), bx + nx, y, -(by + ny));
    idx.push(k, k + 1, k + 2, k, k + 2, k + 3);
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
  g.setAttribute("normal", new THREE.Float32BufferAttribute(new Array(pos.length).fill(0).map((_, i) => (i % 3 === 1 ? 1 : 0)), 3));
  g.setIndex(idx);
  return g;
}

function arrowGeom() {
  // painted lane arrow, 5 m long, pointing +x in the ENU plane
  const s = new THREE.Shape();
  [[-2.5, -0.2], [0.9, -0.2], [0.9, -0.75], [2.5, 0], [0.9, 0.75], [0.9, 0.2], [-2.5, 0.2]].forEach((p, i) => (i ? s.lineTo(...p) : s.moveTo(...p)));
  return new THREE.ShapeGeometry(s);
}

// corrugated metal sheet (roofs) and ribbed cladding (walls): small canvas textures tiled in metres
function ribTexture(period, light, dark, vertical) {
  const c = document.createElement("canvas"); c.width = c.height = 64; const g = c.getContext("2d");
  g.fillStyle = light; g.fillRect(0, 0, 64, 64);
  for (let i = 0; i < 8; i++) { g.fillStyle = dark; vertical ? g.fillRect(i * 8, 0, 2, 64) : g.fillRect(0, i * 8, 64, 2); }
  const t = new THREE.CanvasTexture(c); t.wrapS = t.wrapT = THREE.RepeatWrapping; t.repeat.set(1 / period, 1 / period);
  t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 8; return t;
}

// asphalt: fine aggregate noise with faint patches; concrete: slab joints every `slab` metres
function noiseTexture(base, spread, size = 256, joints = 0) {
  const c = document.createElement("canvas"); c.width = c.height = size; const g = c.getContext("2d");
  g.fillStyle = base; g.fillRect(0, 0, size, size);
  const im = g.getImageData(0, 0, size, size), d = im.data;
  let seed = 7; const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
  for (let i = 0; i < d.length; i += 4) { const n = (rnd() - 0.5) * spread; d[i] += n; d[i + 1] += n; d[i + 2] += n; }
  g.putImageData(im, 0, 0);
  g.globalAlpha = 0.025; for (let k = 0; k < 6; k++) { g.fillStyle = rnd() < 0.5 ? "#000" : "#fff"; g.beginPath(); g.arc(rnd() * size, rnd() * size, 50 + rnd() * 60, 0, 7); g.fill(); }
  g.globalAlpha = 1;
  if (joints) { g.fillStyle = "rgba(0,0,0,0.22)"; g.fillRect(0, 0, size, 2); g.fillRect(0, 0, 2, size); }
  const t = new THREE.CanvasTexture(c); t.wrapS = t.wrapT = THREE.RepeatWrapping; t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 8; return t;
}
// factory wall: concrete plinth, ribbed cladding, a band of windows; tiled 8 m wide x 12 m high (ExtrudeGeometry UVs are metres)
function wallTexture() {
  const W = 128, H = 192, c = document.createElement("canvas"); c.width = W; c.height = H; const g = c.getContext("2d");
  const m = H / 12, y = (h) => H - h * m;                   // canvas row of height h metres
  g.fillStyle = "#d9dde1"; g.fillRect(0, 0, W, H);
  for (let i = 0; i < W; i += 6) { g.fillStyle = "#c4c9ce"; g.fillRect(i, 0, 2, H); }
  g.fillStyle = "#9da2a6"; g.fillRect(0, y(1.1), W, 1.1 * m);                 // plinth
  g.fillStyle = "#7f8488"; g.fillRect(0, y(1.15), W, 2);
  g.fillStyle = "#2f3a45"; g.fillRect(4, y(4.6), W - 8, 1.3 * m);            // window band
  g.fillStyle = "#56687a"; g.fillRect(4, y(4.6), W - 8, 0.25 * m);
  for (let i = 4; i < W - 4; i += 21) { g.fillStyle = "#c9ced3"; g.fillRect(i, y(4.6), 3, 1.3 * m); }
  g.fillStyle = "#b9bfc4"; g.fillRect(0, y(12), W, 0.35 * m);               // coping at the top of a 12 m wall
  const t = new THREE.CanvasTexture(c); t.wrapS = t.wrapT = THREE.RepeatWrapping; t.repeat.set(1 / 8, 1 / 12);
  t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 8; return t;
}

// multi-lobed crowns (a few merged spheres, jittered) read as trees, not lollipops
function crownGeom(lobes, detail, seed) {
  // jitter by position (shared corners move together: no cracks), then weld so the leaves shade softly
  const hash = (x, y, z) => { const v = Math.sin(x * 12.99 + y * 78.23 + z * 37.71 + seed) * 43758.55; return v - Math.floor(v); };
  const parts = lobes.map(([x, y, z, r, sy]) => {
    const g = new THREE.IcosahedronGeometry(r, detail); g.deleteAttribute("uv"); g.deleteAttribute("normal");
    const a = g.attributes.position.array;
    for (let i = 0; i < a.length; i += 3) { const k = 1 + (hash(a[i], a[i + 1], a[i + 2]) - 0.5) * 0.22; a[i] *= k; a[i + 1] *= k * (sy || 1); a[i + 2] *= k; }
    g.translate(x, y, z); return mergeVertices(g);
  });
  const g = mergeGeometries(parts); g.computeVertexNormals(); return g;
}
function treeKits() {
  // three variants: broadleaf (round), tall canopy (ellipsoid), small shrub; shared trunk
  const crown = [
    crownGeom([[0, 5.4, 0, 2.3, 0.85], [1.3, 4.9, 0.6, 1.6], [-1.2, 5.0, -0.5, 1.7], [0.2, 6.3, -0.9, 1.5], [-0.4, 4.6, 1.2, 1.4]], 0, 11),
    crownGeom([[0, 5.6, 0, 1.9, 1.3], [0.7, 7.2, 0.3, 1.4, 1.2], [-0.6, 4.6, -0.4, 1.5], [0.1, 8.4, 0, 0.9, 1.2]], 0, 23),
    crownGeom([[0, 1.6, 0, 1.4, 0.8], [0.9, 1.3, 0.4, 1.0], [-0.8, 1.4, -0.3, 1.1]], 0, 37),
  ];
  const trunk = mergeGeometries([new THREE.CylinderGeometry(0.16, 0.3, 4.2, 7).translate(0, 2.1, 0),
    new THREE.CylinderGeometry(0.06, 0.11, 1.8, 5).rotateZ(0.7).translate(0.55, 3.8, 0), new THREE.CylinderGeometry(0.06, 0.1, 1.6, 5).rotateZ(-0.8).translate(-0.5, 3.6, 0.1)]
    .map((g) => { g.deleteAttribute("uv"); return g; }));
  return { crown, trunk };
}

export function buildWorld(w, opts = {}) {
  const root = new THREE.Group(); root.name = "world";
  const out = { root, ground: new THREE.Group(), roads: new THREE.Group(), marks: new THREE.Group(), bld: new THREE.Group(), trees: new THREE.Group() };
  Object.entries(out).forEach(([k, g]) => { if (k !== "root") { g.name = k; root.add(g); } });
  const [x0, y0, x1, y1] = w.extent;

  // ground: classified land cover
  const tex = new THREE.TextureLoader().load(opts.base + w.ground.path);
  tex.colorSpace = THREE.SRGBColorSpace; tex.anisotropy = opts.anisotropy || 8;
  const gmat = new THREE.MeshStandardMaterial({ map: tex, roughness: 1, metalness: 0 });
  const ground = new THREE.Mesh(flat(new THREE.PlaneGeometry(x1 - x0, y1 - y0), 0), gmat);
  ground.position.set((x0 + x1) / 2, 0, -(y0 + y1) / 2); ground.receiveShadow = true; out.ground.add(ground);
  // surroundings beyond the survey extent: soft grass so the horizon is not a void
  const skirt = new THREE.Mesh(flat(new THREE.PlaneGeometry(12000, 12000), -0.3), new THREE.MeshStandardMaterial({ color: 0x5d6b47, roughness: 1 }));
  skirt.receiveShadow = true; out.ground.add(skirt);

  // asphalt and paving
  const aTex = noiseTexture("#4a4d52", 26); aTex.repeat.set(1 / 9, 1 / 9);
  const cTex = noiseTexture("#a3a6a8", 14, 256, 1); cTex.repeat.set(1 / 6, 1 / 6);
  const asphalt = new THREE.MeshStandardMaterial({ color: 0xc9ccd0, map: aTex, roughness: 0.92, polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -2 });
  const paving = new THREE.MeshStandardMaterial({ color: 0xd4d6d8, map: cTex, roughness: 0.95, polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1 });
  const zone = new THREE.MeshStandardMaterial({ color: 0x9a9ea2, map: aTex, roughness: 0.95, polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1 });
  const loadMat = new THREE.MeshStandardMaterial({ color: 0x9a8f78, roughness: 0.95, polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -3 });
  const geoms = (list, y) => list.map((p) => flat(new THREE.ShapeGeometry(shape(p.o, p.h)), y));
  const add = (grp, list, y, m) => { if (!list?.length) return; const me = new THREE.Mesh(mergeGeometries(geoms(list, y)), m); me.receiveShadow = true; grp.add(me); };
  add(out.roads, w.paved?.yard, 0.02, paving);
  add(out.roads, w.paved?.zones, 0.03, zone);
  add(out.roads, w.roads, 0.04, asphalt);
  add(out.roads, w.paved?.loading, 0.05, loadMat);

  // paint: edge lines, centre dashes, arrows
  const white = new THREE.MeshStandardMaterial({ color: 0xf1f1ea, roughness: 0.6, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -4 });
  const yellow = new THREE.MeshStandardMaterial({ color: 0xf2c14e, roughness: 0.6, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -4 });
  if (w.road_edges?.length) out.marks.add(new THREE.Mesh(ribbons(w.road_edges, 0.18, 0.07), white));
  if (w.centre_dashes?.length) out.marks.add(new THREE.Mesh(ribbons(w.centre_dashes.map((d) => [[d[0], d[1]], [d[2], d[3]]]), 0.16, 0.075), yellow));
  if (w.arrows?.length) {
    const ag = flat(arrowGeom(), 0.08), im = new THREE.InstancedMesh(ag, white, w.arrows.length), m = new THREE.Matrix4(), q = new THREE.Quaternion(), up = new THREE.Vector3(0, 1, 0);
    w.arrows.forEach((a, i) => { q.setFromAxisAngle(up, a[2]); m.compose(new THREE.Vector3(a[0], 0, -a[1]), q, new THREE.Vector3(1, 1, 1)); im.setMatrixAt(i, m); });
    out.marks.add(im);
  }

  // buildings: walls light grey, roofs in the colour sampled from the imagery
  const walls = [], roofs = [], col = new THREE.Color();
  for (const b of w.buildings || []) {
    if (!b.o || b.o.length < 3) continue;
    const s = shape(b.o, b.h), z = b.z || 6;
    const wg = new THREE.ExtrudeGeometry(s, { depth: z, bevelEnabled: false, curveSegments: 1 }); wg.rotateX(-Math.PI / 2);
    walls.push(wg);
    const rg = flat(new THREE.ShapeGeometry(s), z + 0.25);     // above the extrusion cap: no z-fighting from afar
    col.set(b.roof || "#b9bcbf");
    const c = new Float32Array(rg.attributes.position.count * 3); for (let i = 0; i < c.length; i += 3) { c[i] = col.r; c[i + 1] = col.g; c[i + 2] = col.b; }
    rg.setAttribute("color", new THREE.BufferAttribute(c, 3)); roofs.push(rg);
  }
  if (walls.length) {
    const wm = new THREE.Mesh(mergeGeometries(walls), new THREE.MeshStandardMaterial({ color: 0xffffff, map: wallTexture(), roughness: 0.75 }));
    wm.castShadow = wm.receiveShadow = true; out.bld.add(wm);
    const rm = new THREE.Mesh(mergeGeometries(roofs), new THREE.MeshStandardMaterial({ vertexColors: true, map: ribTexture(7, "#ffffff", "#d6d6d6", false), roughness: 0.65, metalness: 0.2, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 }));
    rm.receiveShadow = true; out.bld.add(rm);
    const edges = new THREE.LineSegments(new THREE.EdgesGeometry(wm.geometry, 30), new THREE.LineBasicMaterial({ color: 0x6b7178, transparent: true, opacity: 0.55 }));
    out.bld.add(edges);
  }

  // rooftop plant (air handlers, vents) on the big sheds, and street lights along the roads
  const units = [], inside = (o, x, y) => { let c = false; for (let i = 0, j = o.length - 1; i < o.length; j = i++) {
    if ((o[i][1] > y) !== (o[j][1] > y) && x < (o[j][0] - o[i][0]) * (y - o[i][1]) / (o[j][1] - o[i][1]) + o[i][0]) c = !c; } return c; };
  for (const b of w.buildings || []) {
    if (!b.o || b.o.length < 3) continue;
    let ax = Infinity, ay = Infinity, bx = -Infinity, by = -Infinity; for (const [x, y] of b.o) { ax = Math.min(ax, x); ay = Math.min(ay, y); bx = Math.max(bx, x); by = Math.max(by, y); }
    const area = (bx - ax) * (by - ay); if (area < 1500) continue;
    let seed = Math.floor(Math.abs(ax * 13 + ay * 7)) % 100000 + 1; const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
    const n = Math.min(14, Math.floor(area / 2500) + 1), z = (b.z || 6) + 0.25;
    for (let k = 0, t = 0; k < n && t < n * 8; t++) {
      const x = ax + 6 + rnd() * (bx - ax - 12), y = ay + 6 + rnd() * (by - ay - 12);
      if (!inside(b.o, x, y) || !inside(b.o, x + 4, y) || !inside(b.o, x - 4, y) || !inside(b.o, x, y + 4) || !inside(b.o, x, y - 4)) continue;
      const big = rnd() < 0.4, g = big ? new THREE.BoxGeometry(5, 1.8, 3) : new THREE.CylinderGeometry(0.6, 0.6, 1.2, 10);
      g.translate(x, z + (big ? 0.9 : 0.6), -y); g.deleteAttribute("uv"); units.push(g); k++;
    }
  }
  if (units.length) { const um = new THREE.Mesh(mergeGeometries(units), new THREE.MeshStandardMaterial({ color: 0xb8bdc2, roughness: 0.5, metalness: 0.5 })); um.castShadow = true; out.bld.add(um); }
  const poles = [];
  for (const l of w.road_edges || []) {
    let acc = 0;
    for (let i = 1; i < l.length; i++) {
      const [ax, ay] = l[i - 1], [bx, by] = l[i], L = Math.hypot(bx - ax, by - ay); if (L < 1e-3) continue;
      for (let s = (45 - acc) % 45; s < L; s += 45) {
        const t = s / L, x = ax + (bx - ax) * t, y = ay + (by - ay) * t, nx = -(by - ay) / L, ny = (bx - ax) / L;
        poles.push([x - nx * 0.8, y - ny * 0.8, Math.atan2(ny, nx)]);
      }
      acc = (acc + L) % 45;
    }
  }
  if (poles.length) {
    const pg = mergeGeometries([new THREE.CylinderGeometry(0.08, 0.12, 9, 6).translate(0, 4.5, 0), new THREE.BoxGeometry(1.6, 0.08, 0.08).translate(0.8, 8.9, 0),
      new THREE.BoxGeometry(0.6, 0.12, 0.28).translate(1.55, 8.82, 0)].map((g) => { g.deleteAttribute("uv"); return g; }));
    const im = new THREE.InstancedMesh(pg, new THREE.MeshStandardMaterial({ color: 0x8d9399, roughness: 0.5, metalness: 0.6 }), poles.length);
    const m = new THREE.Matrix4(), q = new THREE.Quaternion(), up = new THREE.Vector3(0, 1, 0);
    poles.forEach(([x, y, a], i) => { q.setFromAxisAngle(up, a); m.compose(new THREE.Vector3(x, 0, -y), q, new THREE.Vector3(1, 1, 1)); im.setMatrixAt(i, m); });
    im.castShadow = true; out.marks.add(im);
  }

  // trees: instanced, per-instance tint and scale; in 160 m tiles, each with its own bounds, so the trees outside
  // the view (and outside the sun's shadow box) are skipped instead of drawn with the rest
  const T = w.trees || [];
  if (T.length) {
    const kit = treeKits(), m = new THREE.Matrix4(), q = new THREE.Quaternion(), up = new THREE.Vector3(0, 1, 0), c = new THREE.Color();
    const leaf = new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 0.85 });
    const bark = new THREE.MeshStandardMaterial({ color: 0x5b4636, roughness: 1 });
    const TILE = 160, tiles = new Map();
    T.forEach((t) => { const k = Math.floor(t[0] / TILE) + "," + Math.floor(t[1] / TILE); if (!tiles.has(k)) tiles.set(k, []); tiles.get(k).push(t); });
    for (const tt of tiles.values()) {
      const by = [[], [], []]; tt.forEach((t) => by[t[3] % 3].push(t));
      const trunks = new THREE.InstancedMesh(kit.trunk, bark, tt.length); let ti = 0;
      by.forEach((list, v) => {
        if (!list.length) return;
        const im = new THREE.InstancedMesh(kit.crown[v], leaf, list.length);
        list.forEach((t, i) => {
          const s = t[2], h = ((t[0] * 73.1 + t[1] * 31.7) % 1 + 1) % 1;
          q.setFromAxisAngle(up, h * 6.283);
          m.compose(new THREE.Vector3(t[0], 0, -t[1]), q, new THREE.Vector3(s, s * (0.9 + h * 0.25), s)); im.setMatrixAt(i, m);
          c.setHSL(0.22 + h * 0.09, 0.34 + h * 0.18, 0.16 + h * 0.09); im.setColorAt(i, c);
          if (v < 2) trunks.setMatrixAt(ti++, m);
        });
        im.computeBoundingSphere(); im.castShadow = true; im.receiveShadow = true; out.trees.add(im);
      });
      trunks.count = ti; if (ti) { trunks.computeBoundingSphere(); trunks.castShadow = true; out.trees.add(trunks); }
    }
  }
  // the scene's room environment is tuned for car paint; on the world it would wash out the sun shadows
  root.traverse((o) => { if (o.material && "envMapIntensity" in o.material) o.material.envMapIntensity = 0.25; });
  return out;
}

// daylight rig: sun with a shadow frustum that follows the camera target, so shadows stay crisp where you look
export function daylight(scene, renderer) {
  renderer.shadowMap.enabled = true; renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.toneMappingExposure = 1.05;
  const sun = new THREE.DirectionalLight(0xfff1dc, 3.0);
  sun.castShadow = true; sun.shadow.mapSize.set(4096, 4096); sun.shadow.bias = -0.0004; sun.shadow.normalBias = 0.6;
  const sc = sun.shadow.camera; sc.near = 10; sc.far = 2200;
  scene.add(sun, sun.target);
  const hemi = new THREE.HemisphereLight(0xcfe3ff, 0x4a4a3c, 0.55); scene.add(hemi);
  const dir = new THREE.Vector3(-0.62, 0.58, 0.52).normalize();   // late-morning sun from the south-west, ~35° up
  return {
    sun, hemi,
    follow(target, dist) {
      const r = Math.max(60, Math.min(900, dist * 0.9));
      sc.left = -r; sc.right = r; sc.top = r; sc.bottom = -r; sc.updateProjectionMatrix();
      sun.target.position.copy(target); sun.position.copy(target).addScaledVector(dir, 1000);
    },
    set(on) { sun.visible = hemi.visible = on; renderer.shadowMap.enabled = on; },
  };
}
