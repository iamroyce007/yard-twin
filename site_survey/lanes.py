"""Draft lanes (centrelines), gates and OBL bay candidates.

Lanes  : skeleton of free paved space inside the yard boundary that is at least one aisle wide
         (boundary - slots - obstructions - vegetation), traced into polylines, short spurs pruned.
         OSM service roads are added when data/osm/highways.geojson exists.
Gates  : places where paved roads outside the yard cross the boundary. Draft labels:
         entry_gate = candidate nearest the plant (VDS side), exit_gate = candidate nearest the
         public road; every candidate is kept as `gate_candidate` for review.
OBL    : widest open hardstand areas inside the boundary (car carriers need ~25 x 4 m plus
         manoeuvring), ranked by size and closeness to the exit gate.

Usage: python -m site_survey.lanes
"""
from __future__ import annotations

import json
import math

import networkx as nx
import numpy as np
from rasterio.features import rasterize
from rasterio.transform import from_origin
from scipy import ndimage as ndi
from shapely.geometry import LineString, Point, mapping, shape
from shapely.ops import unary_union
from skimage.morphology import skeletonize

from .cluster import utm_geom, wgs_geom
from .common import DATA, config, to_utm
from .slots import obstacles_utm

RES = 1.0   # metres per raster cell


def imagery_masks_on_grid(T, shape_hw):
    """Sample imagery-derived pavement / vegetation masks onto a UTM grid."""
    import rasterio
    from pyproj import Transformer
    z = config()["site"]["zoom"]
    with rasterio.open(DATA / "imagery" / f"site_z{z}.tif") as src:
        a = src.read().transpose(1, 2, 0).astype(np.float32)
        inv = ~src.transform
    L = ndi.gaussian_filter(a.mean(2), 2)
    S = ndi.gaussian_filter(a.max(2) - a.min(2), 2)
    R, G, B = (ndi.gaussian_filter(a[..., i], 2) for i in range(3))
    pc = config()["cluster"]["pavement"]
    veg = (2 * G - R - B) > pc["exg_max"]
    pave = (S < pc["sat_max"]) & (L > pc["L_min"]) & ~veg
    H, W = shape_hw
    rows, cols = np.mgrid[0:H, 0:W]
    xs = T.c + (cols + 0.5) * T.a
    ys = T.f + (rows + 0.5) * T.e
    t = Transformer.from_crs(config()["site"]["utm_epsg"], 3857, always_xy=True)
    mx, my = t.transform(xs.ravel(), ys.ravel())
    c, r = inv * (np.asarray(mx), np.asarray(my))
    c = np.clip(c.astype(int), 0, a.shape[1] - 1)
    r = np.clip(r.astype(int), 0, a.shape[0] - 1)
    return pave[r, c].reshape(H, W), veg[r, c].reshape(H, W)


def skeleton_to_lines(sk: np.ndarray, T) -> list[LineString]:
    """Trace a 1-px skeleton into polylines between junctions / endpoints."""
    ys, xs = np.nonzero(sk)
    pix = set(zip(ys.tolist(), xs.tolist()))
    G = nx.Graph()
    for y, x in pix:
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if (dy or dx) and (y + dy, x + dx) in pix:
                    G.add_edge((y, x), (y + dy, x + dx))
    nodes = {n for n in G if G.degree(n) != 2}
    seen = set()
    lines = []

    def xy(n):
        return (T.c + (n[1] + 0.5) * T.a, T.f + (n[0] + 0.5) * T.e)

    for n in nodes:
        for nb in G.neighbors(n):
            if (n, nb) in seen:
                continue
            path = [n, nb]
            seen.add((n, nb)); seen.add((nb, n))
            prev, cur = n, nb
            while cur not in nodes:
                nxt = [m for m in G.neighbors(cur) if m != prev]
                if not nxt:
                    break
                prev, cur = cur, nxt[0]
                seen.add((prev, cur)); seen.add((cur, prev))
                path.append(cur)
            if len(path) >= 2:
                lines.append(LineString([xy(p) for p in path]))
    return lines


def prune(lines: list[LineString], min_spur: float, iters: int = 4) -> list[LineString]:
    for _ in range(iters):
        ends = {}
        for i, l in enumerate(lines):
            for p in (l.coords[0], l.coords[-1]):
                k = (round(p[0], 1), round(p[1], 1))
                ends.setdefault(k, []).append(i)
        drop = set()
        for i, l in enumerate(lines):
            a = ends[(round(l.coords[0][0], 1), round(l.coords[0][1], 1))]
            b = ends[(round(l.coords[-1][0], 1), round(l.coords[-1][1], 1))]
            dangling = len(a) == 1 or len(b) == 1
            if dangling and l.length < min_spur:
                drop.add(i)
        if not drop:
            break
        lines = [l for i, l in enumerate(lines) if i not in drop]
    return lines


def run():
    cfg = config()["lanes"]
    dr = DATA / "drafts"
    boundary = utm_geom(shape(json.loads((dr / "yard_boundary_draft.geojson").read_text())["features"][0]["geometry"]))
    slots = [utm_geom(shape(f["geometry"])) for f in json.loads((dr / "slots_draft.geojson").read_text())["features"]]
    obs = obstacles_utm()
    pad = cfg["gate_search_m"] + 10
    minx, miny, maxx, maxy = boundary.buffer(pad).bounds
    W, H = int((maxx - minx) / RES) + 1, int((maxy - miny) / RES) + 1
    T = from_origin(minx, maxy, RES, RES)
    inb = rasterize([(boundary, 1)], out_shape=(H, W), transform=T).astype(bool)
    slot_m = rasterize(((s.buffer(0.2), 1) for s in slots), out_shape=(H, W), transform=T).astype(bool) if slots else np.zeros((H, W), bool)
    obs_m = rasterize([(obs, 1)], out_shape=(H, W), transform=T).astype(bool) if not obs.is_empty else np.zeros((H, W), bool)
    pave, veg = imagery_masks_on_grid(T, (H, W))

    # ---------------- skeleton over the yard + a band of outside pavement (to find gates)
    band = ~inb & (ndi.distance_transform_edt(~inb) * RES <= cfg["gate_search_m"])
    veg_core = ndi.binary_opening(veg, iterations=2)
    free = (inb & ~slot_m & ~obs_m & ~veg_core) | (band & pave & ~obs_m & ~veg_core)
    free = ndi.binary_closing(free, iterations=1)
    dt = ndi.distance_transform_edt(free)
    core = ndi.binary_opening(dt >= cfg["min_lane_width_m"] / 2 / RES, iterations=1)
    sk = skeletonize(core)
    raw = prune(skeleton_to_lines(sk, T), cfg["min_spur_m"])
    raw = [l.simplify(cfg["simplify_m"]) for l in raw if l.length >= 3]
    from shapely.ops import linemerge
    m = unary_union(raw)
    m = linemerge(m) if m.geom_type == "MultiLineString" else m
    raw = list(getattr(m, "geoms", [m]))

    # gates: skeleton lines that cross the boundary and run on outside for a while
    ring = boundary.boundary
    cands = []
    for l in raw:
        if not l.crosses(boundary):
            continue
        outside = l.difference(boundary)
        for part in getattr(outside, "geoms", [outside]):
            if part.length < cfg["gate_min_outside_m"]:
                continue
            far = max(boundary.distance(Point(part.coords[0])), boundary.distance(Point(part.coords[-1])))
            if far < cfg["gate_min_leave_m"]:      # dips into a concavity and comes back: not a gate
                continue
            x = part.intersection(ring.buffer(1.5))
            if x.is_empty:
                continue
            p = ring.interpolate(ring.project(x.centroid))
            c, r = ~T * (p.x, p.y)
            w = 2 * dt[int(r), int(c)] * RES if 0 <= int(r) < H and 0 <= int(c) < W else 0
            cands.append(dict(point=p, outside_m=part.length, road_width_m=w))
    uniq = []
    for c in sorted(cands, key=lambda c: -c["outside_m"]):
        if all(c["point"].distance(u["point"]) > 25 for u in uniq):
            uniq.append(c)

    # lanes: skeleton clipped to the yard
    lane_geoms = []
    for l in raw:
        inside = l.intersection(boundary.buffer(3))
        for part in getattr(inside, "geoms", [inside]):
            if part.geom_type == "LineString" and part.length >= cfg["min_spur_m"] / 2:
                lane_geoms.append(("draft:skeleton", part, None))
    # aisles from row gaps (slots.py) + connectors from aisle ends to the nearest lane
    ap = dr / "aisles_draft.geojson"
    aisles = [utm_geom(shape(f["geometry"])) for f in json.loads(ap.read_text())["features"]] if ap.exists() else []
    aisle_props = [f["properties"] for f in json.loads(ap.read_text())["features"]] if ap.exists() else []
    net = unary_union([g for _, g, _ in lane_geoms] + aisles)
    connectors = []
    for ag in aisles:
        others = net.difference(ag.buffer(0.5))
        for end in (Point(ag.coords[0]), Point(ag.coords[-1])):
            if others.is_empty or end.distance(others) < 1.0:
                continue
            d = end.distance(others)
            if d <= cfg["connector_max_m"]:
                from shapely.ops import nearest_points
                q = nearest_points(end, others)[1]
                seg = LineString([end, q])
                if not seg.crosses(obs) and boundary.buffer(5).contains(seg):
                    connectors.append(seg)
    lane_feats = []
    k = 0
    for src_, g, _ in lane_geoms:
        k += 1
        lane_feats.append((g, dict(kind="lane", lane_id=f"L{k:03d}", direction="two_way",
                                   speed_kmh=cfg["default_speed_kmh"], source=src_)))
    for g, pr in zip(aisles, aisle_props):
        lane_feats.append((g, dict(pr)))
    for g in connectors:
        k += 1
        lane_feats.append((g, dict(kind="lane", lane_id=f"C{k:03d}", direction="two_way",
                                   speed_kmh=cfg["aisle_speed_kmh"], source="draft:connector")))
    out_lanes = []
    for g, pr in lane_feats:
        widths = []
        for d in np.arange(0, g.length, 2.0):
            p = g.interpolate(d)
            c, r = ~T * (p.x, p.y)
            if 0 <= int(r) < H and 0 <= int(c) < W:
                widths.append(2 * dt[int(r), int(c)] * RES)
        pr.setdefault("width_m", round(float(np.median(widths)), 1) if widths else None)
        pr["length_m"] = round(g.length, 1)
        out_lanes.append(dict(type="Feature", geometry=mapping(wgs_geom(g)), properties=pr))
    lane_feats = out_lanes
    # OSM service roads inside / touching the yard
    hp = DATA / "osm" / "highways.geojson"
    if hp.exists():
        for f in json.loads(hp.read_text())["features"]:
            g = utm_geom(shape(f["geometry"]))
            if g.geom_type == "LineString" and g.intersects(boundary):
                gi = g.intersection(boundary.buffer(2))
                for part in getattr(gi, "geoms", [gi]):
                    if part.geom_type == "LineString" and part.length > 10:
                        lane_feats.append(dict(type="Feature", geometry=mapping(wgs_geom(part)), properties=dict(
                            kind="lane", lane_id=f"OSM-{f['properties'].get('osm_id')}",
                            direction="one_way" if f["properties"].get("oneway") == "yes" else "two_way",
                            speed_kmh=cfg["default_speed_kmh"], source="osm")))

    tu = to_utm()
    plant = Point(*tu.transform(*config()["site"]["plant_lonlat"]))
    road = Point(*tu.transform(*config()["site"]["public_road_lonlat"]))
    gate_feats = []
    if uniq:
        entry = min(uniq, key=lambda c: c["point"].distance(plant))
        rest = [c for c in uniq if c is not entry] or [entry]
        exitg = min(rest, key=lambda c: c["point"].distance(road))
        for i, c in enumerate(uniq):
            kind = "entry_gate" if c is entry else "exit_gate" if c is exitg else "gate_candidate"
            if len(uniq) < 2:
                kind = "gate_candidate"     # a single crossing cannot be both; let the fallbacks label entry/exit
            gate_feats.append(dict(type="Feature", geometry=mapping(wgs_geom(c["point"])), properties=dict(
                kind=kind, gate_id=f"G{i + 1}", road_width_m=round(c["road_width_m"], 1),
                outside_run_m=round(c["outside_m"]), confidence="low",
                source="draft:paved route crossing the boundary")))

    # fallback: no crossing found for entry / exit -> nearest boundary point to plant / public road
    kinds = {f["properties"]["kind"] for f in gate_feats}
    ring_all = boundary.boundary
    for kind, target, why in (("entry_gate", plant, "nearest boundary point to the plant (VDS side)"),
                              ("exit_gate", road, "nearest boundary point to the public-road junction")):
        if kind in kinds:
            continue
        p = ring_all.interpolate(ring_all.project(target))
        gate_feats.append(dict(type="Feature", geometry=mapping(wgs_geom(p)), properties=dict(
            kind=kind, gate_id=f"G{len(gate_feats) + 1}", confidence="very low", source=f"fallback: {why}")))
    # if the crossing-based "entry" was only chosen because it was the only one, demote it
    if len([f for f in gate_feats if f["properties"]["kind"] == "entry_gate"]) > 1:
        for f in gate_feats:
            if f["properties"]["kind"] == "entry_gate" and not f["properties"]["source"].startswith("fallback"):
                f["properties"]["kind"] = "gate_candidate"

    # ---------------- OBL bay candidates: widest open hardstand
    open_hs = inb & ~slot_m & ~obs_m & pave
    dt2 = ndi.distance_transform_edt(open_hs) * RES
    big = dt2 >= cfg["obl_min_halfwidth_m"]
    lab, n = ndi.label(big)
    exit_pt = next((shape(f["geometry"]) for f in gate_feats if f["properties"]["kind"] == "exit_gate"), None)
    exit_utm = utm_geom(exit_pt) if exit_pt is not None else None
    bays = []
    for k in range(1, n + 1):
        comp = lab == k
        ys, xs = np.nonzero(comp)
        j = int(np.argmax(dt2[ys, xs]))
        p = Point(T.c + (xs[j] + 0.5) * RES, T.f - (ys[j] + 0.5) * RES)
        area = float(((dt2 > 0) & ndi.binary_dilation(comp, iterations=int(cfg["obl_min_halfwidth_m"]))).sum())
        d_exit = p.distance(exit_utm) if exit_utm is not None else 0.0
        bays.append(dict(point=p, open_area_m2=area, clear_radius_m=float(dt2[ys[j], xs[j]]), d_exit=d_exit))
    bays.sort(key=lambda b: -(b["open_area_m2"] / (1 + b["d_exit"] / 200)))
    bay_feats = []
    for i, b in enumerate(bays[:cfg["obl_max_bays"]]):
        bay_feats.append(dict(type="Feature", geometry=mapping(wgs_geom(b["point"])), properties=dict(
            kind="obl_bay", bay_id=f"B{i + 1}", open_area_m2=round(b["open_area_m2"]),
            clear_radius_m=round(b["clear_radius_m"], 1), dist_to_exit_m=round(b["d_exit"]),
            confidence="low", source="draft:open hardstand (no car carriers detected in yard)")))

    for name, feats in (("lanes_draft", lane_feats), ("gates_draft", gate_feats), ("obl_bays_draft", bay_feats)):
        (dr / f"{name}.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=feats)))
    tot = sum(f["properties"].get("length_m") or 0 for f in lane_feats)
    print(f"[lanes] {len(lane_feats)} lane polylines ({tot:.0f} m), {len(gate_feats)} gate candidates "
          f"({[f['properties']['kind'] for f in gate_feats]}), {len(bay_feats)} OBL bay candidates")


if __name__ == "__main__":
    run()
