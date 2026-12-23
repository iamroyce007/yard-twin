"""Clean 3D world for the whole plant (the yard and everything around it), in the scene's ENU frame.

    python -m recon.world            -> data/3d/world/world.json + data/3d/world/ground.png

What it reconstructs, and from what:
- land cover (trees, grass, bare soil, water, built-up) from the 0.6 m imagery (data/imagery/site_z18.tif),
  classified per pixel by greenness and colour, then cleaned (median + opening/closing). It becomes a
  stylised ground texture (no cars or shadows baked in) and tree positions where the canopy is.
- asphalt: yard lanes buffered by their annotated width (6 m aisles / 7 m roads when unknown) and OSM
  roads outside the yard buffered by road class (data/osm/highways.geojson, ODbL), including the test
  track; the paved yard and its parking zones and loading area from the annotations.
- markings: dashed centre lines on two-way roads, edge lines, one-way arrows from the as-built road graph.
- buildings: OSM footprints (data/osm/buildings.geojson) plus the yard structures, extruded; roof colour is
  the mean imagery colour inside the footprint. Heights are assumed from footprint area (no OSM height
  tags here; docs/ASSUMPTIONS.md W1).
Everything is deterministic (seeded) so a rebuild gives the same world.
"""
from __future__ import annotations

import json
import math
import time

import numpy as np
from PIL import Image
from scipy import ndimage as ndi
from shapely.geometry import LineString, MultiPolygon, Polygon, box, shape
from shapely.ops import unary_union
from shapely.prepared import prep

from twin.geo import DATA, ENU, config

from .enu import to_enu

OUT = DATA / "3d" / "world"
IMG = DATA / "imagery" / "plant_z18.tif"          # whole plant (data/plant_bbox.json); falls back to the yard mosaic
if not IMG.exists():
    IMG = DATA / "imagery" / "site_z18.tif"
M_PER_PX = 1.0                     # ground texture resolution
TREE_CELL = 7.0                    # one tree per cell of canopy (m)
MAX_TREES = 30000
MAX_TEX = 4096                     # ground texture never larger than this (GPU limit on phones / laptops)

ROAD_W = {"motorway": 16, "trunk": 14, "primary": 14, "secondary": 10, "tertiary": 8, "unclassified": 6,
          "residential": 6, "service": 5, "living_street": 5, "track": 3.5, "raceway": 12, "road": 6}
CENTRE_DASH = {"motorway", "trunk", "primary", "secondary", "tertiary", "raceway"}

# stylised land-cover palette (sRGB): calm, readable, close to the real tones
PALETTE = {0: (88, 92, 86),        # built-up / unclassified ground
           1: (70, 104, 60),       # grass / low vegetation
           2: (46, 74, 44),        # under tree canopy
           3: (150, 128, 98),      # bare soil
           4: (42, 70, 92)}        # water


def _r(v, k=2):
    return round(float(v), k)


def _ring(coords):
    return [[_r(x, 1), _r(y, 1)] for x, y in list(coords)[:-1]]


def _polys(g) -> list[Polygon]:
    if g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    if isinstance(g, MultiPolygon):
        return list(g.geoms)
    return [p for p in getattr(g, "geoms", []) if isinstance(p, Polygon)]


def _poly_json(p: Polygon, simplify=0.15) -> dict:
    p = p.simplify(simplify, preserve_topology=True)
    return dict(o=_ring(p.exterior.coords), h=[_ring(i.coords) for i in p.interiors if Polygon(i).area > 2])


# ---------------------------------------------------------------- imagery classification
def classify(extent, e: ENU):
    """Land-cover classes on an ENU grid (1 m) + the RGB image sampled on the same grid."""
    import rasterio
    from pyproj import Transformer
    x0, y0, x1, y1 = extent
    W, H = int((x1 - x0) / M_PER_PX), int((y1 - y0) / M_PER_PX)
    xs = x0 + (np.arange(W) + 0.5) * M_PER_PX
    ys = y1 - (np.arange(H) + 0.5) * M_PER_PX
    gx, gy = np.meshgrid(xs, ys)
    lon, lat, _ = e.inverse(gx.ravel(), gy.ravel())
    mx, my = Transformer.from_crs(4326, 3857, always_xy=True).transform(lon, lat)
    with rasterio.open(IMG) as r:
        a = r.read([1, 2, 3])
        inv = ~r.transform
        col, row = inv * (np.asarray(mx), np.asarray(my))
        col = np.clip(col.astype(int), 0, r.width - 1)
        row = np.clip(row.astype(int), 0, r.height - 1)
        inside = (np.asarray(mx) >= r.bounds.left) & (np.asarray(mx) <= r.bounds.right) & \
                 (np.asarray(my) >= r.bounds.bottom) & (np.asarray(my) <= r.bounds.top)
    rgb = a[:, row, col].reshape(3, H, W).astype(np.float32)
    rgb = np.stack([ndi.median_filter(c, 3) for c in rgb])
    R, G, B = rgb
    br = rgb.mean(0)
    exg = 2 * G - R - B
    m = ndi.uniform_filter(br, 7)
    std = np.sqrt(np.maximum(ndi.uniform_filter(br * br, 7) - m * m, 0))          # texture over ~7 m
    # thresholds from samples of known features (lawn, forest, ponds, roofs, bare soil): docs/ASSUMPTIONS.md W2
    tree = (std > 7.5) & (br < 135) & ((exg > 8) | (G > B + 12))                   # canopy: textured green/olive
    grass = (std <= 7.5) & (exg > 22) & (br < 150)                                 # lawns and fields: smooth green
    soil = (R - B > 30) & (br > 80) & (br < 165) & (exg < 15) & (std < 12) & ~tree
    water = (br < 75) & (std < 3.0)
    tree = ndi.binary_opening(ndi.binary_closing(tree, iterations=2), iterations=2)
    water = ndi.binary_opening(water, iterations=3)
    lab, n = ndi.label(soil)                                          # drop specks (red cars, roof stains): soil >= 80 m2
    if n:
        sizes = ndi.sum(soil, lab, range(1, n + 1))
        soil = np.isin(lab, 1 + np.where(sizes >= 80)[0])
    lab, n = ndi.label(water)
    if n:
        sizes = ndi.sum(water, lab, range(1, n + 1))
        water = np.isin(lab, 1 + np.where(sizes >= 1500)[0])          # ponds >= 1,500 m2, not building shadows
    cls = np.zeros((H, W), np.uint8)
    cls[grass] = 1
    cls[soil] = 3
    cls[tree] = 2
    cls[water] = 4
    cls = ndi.median_filter(cls, 5)
    cls[~inside.reshape(H, W)] = 1
    return cls, rgb, (xs, ys)


GROUND_UP = 2          # ground texture up to 0.5 m: class edges are smoothed, not 1 m stair steps (capped at MAX_TEX px)


def ground_png(cls, rgb=None) -> Image.Image:
    """Flat land-cover colours at 0.5 m. Class boundaries come from blurred one-hot maps upsampled and
    re-argmaxed (smooth curves instead of pixel steps). Vegetation keeps a soft brightness relief from
    the imagery (+-12 %) so lawns and canopy are not flat paint; built ground stays clean."""
    k = sorted(PALETTE)
    up_f = min(GROUND_UP, MAX_TEX / max(cls.shape))
    prob = np.stack([ndi.zoom(ndi.gaussian_filter((cls == c).astype(np.float32), 1.0), up_f, order=1) for c in k])
    up = np.asarray(k, np.uint8)[prob.argmax(0)]
    lut = np.zeros((256, 3), np.float32)
    for c, col in PALETTE.items():
        lut[c] = col
    img = lut[up]
    if rgb is not None:
        br = ndi.zoom(ndi.gaussian_filter(rgb.mean(0), 0.8), up_f, order=1)[:up.shape[0], :up.shape[1]]
        veg = np.isin(up, (1, 2))
        rel = np.ones_like(br)
        for c in (1, 2):
            m = up == c
            if m.any():
                rel[m] = br[m] / max(np.median(br[m]), 1)
        rel = np.where(veg, np.clip(rel, 0.88, 1.12), 1.0)
        img *= rel[..., None]
    rng = np.random.default_rng(7)                                  # subtle grain so large areas are not flat
    noise = ndi.gaussian_filter(rng.normal(0, 3.0, up.shape), 1.2)[..., None]
    img = np.clip(ndi.gaussian_filter(img, (0.6, 0.6, 0)) + noise, 0, 255).astype(np.uint8)
    return Image.fromarray(img)


def trees_from(cls, grid, blockers, seed=11) -> list:
    xs, ys = grid
    canopy = (cls == 2).astype(np.float32)
    k = int(TREE_CELL / M_PER_PX)
    H, W = canopy.shape
    rng = np.random.default_rng(seed)
    pb = prep(blockers)
    out = []
    for r in range(0, H - k, k):
        for c in range(0, W - k, k):
            f = canopy[r:r + k, c:c + k].mean()
            if f < 0.5:
                continue
            x = xs[c] + rng.uniform(0.15, 0.85) * TREE_CELL
            y = ys[r] - rng.uniform(0.15, 0.85) * TREE_CELL
            if pb.contains(LineString([(x, y), (x + 0.01, y)]).centroid):
                continue
            s = 0.75 + 0.45 * f + rng.uniform(-0.15, 0.2)                # crown scale
            out.append([_r(x, 1), _r(y, 1), _r(s, 2), int(rng.integers(0, 3))])
    if len(out) > MAX_TREES:
        idx = rng.choice(len(out), MAX_TREES, replace=False)
        out = [out[i] for i in sorted(idx)]
    return out


# ---------------------------------------------------------------- vector layers
def _lane_dirs(yard):
    """lane_id -> 'forward' | 'reverse' for lanes that are one-way in the as-built graph."""
    try:
        from ops.network import RoadNetwork
        net = RoadNetwork(yard)
    except Exception:  # noqa: BLE001 - arrows are optional decoration
        return {}
    out = {}
    for lid, idx in net.lane_edges.items():
        on = net.easbuilt[idx]
        f = net.efwd[idx]
        if on.any() and not (on & ~f).any():
            out[lid] = "forward"
        elif on.any() and not (on & f).any():
            out[lid] = "reverse"
    return out


def _arrows(line: LineString, reverse: bool, every=38.0) -> list:
    out = []
    L = line.length
    if L < 14:
        return out
    n = max(1, int(L // every))
    for k in range(n):
        d = (k + 0.5) * L / n
        p, q = line.interpolate(max(0, d - 1)), line.interpolate(min(L, d + 1))
        ang = math.atan2(q.y - p.y, q.x - p.x) + (math.pi if reverse else 0)
        c = line.interpolate(d)
        out.append([_r(c.x, 1), _r(c.y, 1), _r(ang, 3)])
    return out


def _dashes(line: LineString, dash=3.0, gap=6.0) -> list:
    segs, d, L = [], 0.0, line.length
    while d < L:
        a, b = line.interpolate(d), line.interpolate(min(L, d + dash))
        segs.append([_r(a.x, 1), _r(a.y, 1), _r(b.x, 1), _r(b.y, 1)])
        d += dash + gap
    return segs


def _roofs_from_imagery(cls, rgb, grid, foot, yard_b, roads) -> list:
    """Building footprints from the imagery where no map footprint exists: built-up pixels that are bright
    (light metal / concrete roofs) and smooth, grouped into blobs >= 600 m2, squared off when nearly
    rectangular (docs/ASSUMPTIONS.md W3). The paved yard, roads and known footprints are excluded."""
    from rasterio import features
    from rasterio.transform import Affine
    xs, ys = grid
    br = rgb.mean(0)
    m = ndi.uniform_filter(br, 9)
    std = np.sqrt(np.maximum(ndi.uniform_filter(br * br, 9) - m * m, 0))
    mask = (cls == 0) & (br > 158) & (std < 16)
    mask = ndi.binary_opening(ndi.binary_closing(mask, iterations=2), iterations=3)
    tr = Affine(M_PER_PX, 0, xs[0] - M_PER_PX / 2, 0, -M_PER_PX, ys[0] + M_PER_PX / 2)
    block = unary_union([yard_b.buffer(2), roads.buffer(1), *[p.buffer(3) for p, _, _ in foot]])
    pb = prep(block)
    out = []
    for geom, v in features.shapes(mask.astype(np.uint8), mask=mask, transform=tr):
        p = shape(geom)
        if p.area < 600:
            continue
        p = p.buffer(2).buffer(-3).buffer(1).simplify(1.5)
        for q in _polys(p.difference(block)):
            if q.area < 600 or pb.contains(q):
                continue
            r = q.minimum_rotated_rectangle
            q = r if q.area / max(r.area, 1) > 0.82 else q.simplify(2.5)
            out.append(q)
    return out


def build() -> dict:
    t0 = time.time()
    from twin.yard_model import load as load_yard
    e = ENU.default()
    man = json.loads((DATA / "3d" / "manifest.json").read_text())
    pb = DATA / "plant_bbox.json"
    bb = json.loads(pb.read_text())["bbox"] if pb.exists() and IMG.name.startswith("plant") else \
        json.loads((DATA / "site_bbox.json").read_text())["final_bbox"]
    ext_g = to_enu(e, box(bb["west"], bb["south"], bb["east"], bb["north"]))
    x0, y0, x1, y1 = (math.floor(v) for v in ext_g.bounds)
    extent = [x0, y0, x1, y1]
    world = box(*extent)
    fc = json.loads((DATA / "yard_annotations.geojson").read_text())
    by = {}
    for f in fc["features"]:
        by.setdefault(f["properties"]["kind"], []).append(f)
    yard_b = unary_union([to_enu(e, shape(f["geometry"])) for f in by.get("yard_boundary", [])])

    # roads: yard lanes (annotated width) + OSM roads (class width)
    yard = load_yard()
    dirs = _lane_dirs(yard)
    lane_geoms, marks, arrows, edges_src = [], [], [], []
    # lanes as routed: cut out of parking slots (twin/graph.py clip_lanes), so no asphalt runs over parked cars
    from twin.graph import clip_lanes
    slot_enu = [to_enu(e, shape(f["geometry"])) for f in by.get("slot", [])]
    raw = [dict(geom=to_enu(e, shape(f["geometry"])), f=f) for f in by.get("lane", [])]
    tol = config().get("graph", {}).get("slot_tol_m", 1.0)
    if tol is not None:
        raw, _ = clip_lanes(raw, slot_enu, tol)
    for ln in raw:
        f, g = ln["f"], ln["geom"]
        p = f["properties"]
        if g.length < 1:
            continue
        lid = str(p.get("lane_id", ""))
        w = float(p.get("width_m") or (7.0 if lid.startswith("OSM") else 6.0))
        w = min(max(w, 4.0), 16.0)
        lane_geoms.append(g.buffer(w / 2, cap_style=1, join_style=1))
        d = dirs.get(lid)
        if d:
            arrows += _arrows(g, d == "reverse")
        elif w >= 7.5 and g.length > 25:
            marks += _dashes(g)
    osm_roads = []
    hw = json.loads((DATA / "osm" / "highways.geojson").read_text())["features"]
    pyard = prep(yard_b.buffer(-3)) if not yard_b.is_empty else None
    for f in hw:
        p = f["properties"]
        k = p.get("highway")
        if k not in ROAD_W or f["geometry"]["type"] != "LineString":
            continue
        g = to_enu(e, shape(f["geometry"])).intersection(world)
        if g.is_empty or g.length < 2:
            continue
        if pyard is not None and pyard.contains(g):
            continue                                         # inside the yard the annotated lanes are used
        lanes = p.get("lanes")
        w = ROAD_W[k]
        try:
            w = max(w, float(lanes) * 3.5) if lanes else w
        except ValueError:
            pass
        osm_roads.append(g.buffer(w / 2, cap_style=2 if k == "raceway" else 1, join_style=1))
        if k in CENTRE_DASH:
            for part in getattr(g, "geoms", [g]):
                if p.get("oneway") == "yes":
                    arrows += _arrows(part, False, 70)
                else:
                    marks += _dashes(part, 3.0, 7.0)
    roads = unary_union(lane_geoms + osm_roads).intersection(world)
    # parking bays are concrete with painted lines, not road: the buffered aisle asphalt stops at the bays
    if slot_enu:
        roads = roads.difference(unary_union([s.buffer(0.05) for s in slot_enu]))
    road_polys = [_poly_json(p) for p in _polys(roads) if p.area > 4]
    edge_lines = []
    for p in _polys(roads.buffer(-0.35)):
        for ring in [p.exterior, *p.interiors]:
            c = list(ring.simplify(0.3).coords)
            if len(c) > 2:
                edge_lines.append([[_r(x, 1), _r(y, 1)] for x, y in c])

    # paved: the yard, its parking zones and the loading area
    zones = [to_enu(e, shape(f["geometry"])) for f in by.get("parking_zone", [])]
    loading = [to_enu(e, shape(f["geometry"])) for f in by.get("truck_loading_area", [])]
    paved = dict(yard=[_poly_json(p, 0.3) for p in _polys(yard_b)],
                 zones=[_poly_json(p, 0.2) for z in zones for p in _polys(z)],
                 loading=[_poly_json(p, 0.2) for z in loading for p in _polys(z)])

    # buildings: OSM + yard structures, roof colour from imagery
    cls, rgb, grid = classify(extent, e)
    xs, ys = grid
    blds, foot = [], []
    for f in json.loads((DATA / "osm" / "buildings.geojson").read_text())["features"]:
        g = to_enu(e, shape(f["geometry"]))
        for p in _polys(g.intersection(world)):
            if p.area >= 12:
                foot.append((p, "osm", f["properties"].get("osm_id")))
    try:
        for s in json.loads((DATA / "3d" / "structures.json").read_text()):
            p = Polygon(s["outer"], s.get("holes") or [])
            if p.is_valid and p.area >= 12 and not any(p.intersection(q).area > 0.4 * p.area for q, _, _ in foot):
                foot.append((p, s.get("source", "yard"), s.get("id")))
    except (OSError, ValueError):
        pass
    # roofs the maps do not have (assembly halls north of the yard, neighbours): large bright smooth blobs
    foot += [(p, "imagery", f"img{i}") for i, p in enumerate(_roofs_from_imagery(cls, rgb, grid, foot, yard_b, roads))]
    for p, src, ident in foot:
        a = p.area
        h = 18.0 if a > 30000 else 14.0 if a > 8000 else 10.0 if a > 2000 else 7.0 if a > 400 else 4.5
        minx, miny, maxx, maxy = p.bounds
        c0, c1 = np.searchsorted(xs, [minx, maxx])
        r0, r1 = np.searchsorted(-ys, [-maxy, -miny])
        roof = (190, 194, 198)
        if c1 > c0 and r1 > r0:
            sub = rgb[:, r0:r1, c0:c1].reshape(3, -1)
            if sub.shape[1]:
                roof = tuple(int(v) for v in np.clip(np.median(sub, 1) * 1.08 + 8, 60, 235))
        blds.append(dict(**_poly_json(p, 0.25), z=h, roof="#%02x%02x%02x" % roof, src=src, id=ident))

    # trees: canopy cells not on roads, buildings, the paved yard or water
    blockers = unary_union([roads.buffer(1.5), yard_b, *[p.buffer(2) for p, _, _ in foot]])
    trees = trees_from(cls, grid, blockers)

    OUT.mkdir(parents=True, exist_ok=True)
    ground_png(cls, rgb).save(OUT / "ground.jpg", quality=86, optimize=True)
    (OUT / "ground.png").unlink(missing_ok=True)
    share = {k: round(float((cls == k).mean()), 3) for k in PALETTE}
    doc = dict(built=time.strftime("%Y-%m-%dT%H:%M:%S"), extent=extent, ground=dict(path="world/ground.jpg", m_per_px=round(M_PER_PX * max(cls.shape) / MAX_TEX, 3) if max(cls.shape) * GROUND_UP > MAX_TEX else M_PER_PX / GROUND_UP,
               classes=dict(built=share[0], grass=share[1], trees=share[2], soil=share[3], water=share[4])),
               roads=road_polys, road_edges=edge_lines, centre_dashes=marks, arrows=arrows, paved=paved,
               buildings=blds, trees=trees,
               sources=dict(landcover="classified from data/imagery/site_z18.tif (Esri World Imagery, 0.6 m)",
                            roads="annotated yard lanes + OpenStreetMap highways (ODbL)",
                            buildings="OpenStreetMap buildings (ODbL) + yard structures; heights assumed by area",
                            origin=man.get("origin")))
    (OUT / "world.json").write_text(json.dumps(doc, separators=(",", ":")))
    print(f"[world] extent {extent}, {len(road_polys)} road polygons, {len(marks)} dashes, {len(arrows)} arrows, "
          f"{len(blds)} buildings, {len(trees)} trees, land cover {share} in {time.time() - t0:.1f} s")
    return doc


if __name__ == "__main__":
    build()
