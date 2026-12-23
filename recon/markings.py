"""Ground markings in ENU: slot outlines (with id, type, confidence), lane centrelines, zone edges,
gates, OBL bays, and the optimised alternative layout for the what-if split view."""
from __future__ import annotations

import json

import numpy as np
from shapely.geometry import shape  # noqa: I001

from twin.geo import DATA, utm_to_ll

from .enu import to_enu


def _r(xy):
    return [[round(float(x), 2), round(float(y), 2)] for x, y in xy]


def build(enu, yard) -> dict:
    slots = []
    for i, sid in enumerate(yard.slot_ids):
        ring = np.array(yard.slot_polys[i].exterior.coords)[:4]
        lon, lat = utm_to_ll(ring[:, 0], ring[:, 1])
        x, y, _ = enu.forward(lon, lat)
        slots.append([sid, str(yard.slot_type[i]), str(yard.slot_status_conf[i]), int(bool(yard.reachable[i])),
                      _r(zip(x, y))])
    ann = json.loads((DATA / "yard_annotations.geojson").read_text())
    lanes, zones, points, bays, loading, raw_lanes = [], [], [], [], [], []
    boundary = None
    for f in ann["features"]:
        k = f["properties"]["kind"]
        g = shape(f["geometry"])
        if k == "lane":
            raw_lanes.append(dict(geom=to_enu(enu, g)))
        elif k == "parking_zone":
            ge = to_enu(enu, g)
            for p in (ge.geoms if ge.geom_type == "MultiPolygon" else [ge]):
                zones.append(dict(id=f["properties"].get("zone_id"), ring=_r(p.exterior.coords)))
        elif k == "yard_boundary":
            ge = to_enu(enu, g)
            if ge.geom_type == "MultiPolygon":
                ge = max(ge.geoms, key=lambda q: q.area)
            boundary = _r(ge.exterior.coords)
        elif k == "truck_loading_area":
            ge = to_enu(enu, g)
            for p in (ge.geoms if ge.geom_type == "MultiPolygon" else [ge]):
                loading.append(dict(id=f["properties"].get("area_id"), ring=_r(p.exterior.coords), source=f["properties"].get("source")))
        elif k == "obl_bay":
            ge = to_enu(enu, g)
            bays.append(dict(id=f["properties"].get("bay_id") or f["properties"].get("id"),
                             ring=_r(ge.exterior.coords) if ge.geom_type == "Polygon" else None,
                             c=_r([ge.centroid.coords[0]])[0]))
        elif g.geom_type == "Point":
            x, y, _ = enu.forward(g.x, g.y)
            points.append(dict(kind=k, xy=[round(float(x), 2), round(float(y), 2)]))
    # lanes as routed: the parts running through parking slots are cut out (twin/graph.py clip_lanes)
    from shapely.geometry import Polygon
    from twin.geo import config
    from twin.graph import clip_lanes
    tol = config().get("graph", {}).get("slot_tol_m", 1.0)
    if tol is not None:
        raw_lanes, _ = clip_lanes(raw_lanes, [Polygon(s[4]) for s in slots], tol)
    lanes = [_r(ln["geom"].coords) for ln in raw_lanes]
    alt = []
    p = DATA / "layouts" / "optimized_90b2.geojson"
    if p.exists():
        for f in json.loads(p.read_text())["features"]:
            g = to_enu(enu, shape(f["geometry"]))
            alt.append([f["properties"]["slot_type"], _r(list(g.exterior.coords)[:4])])
    return dict(slot_fields=["id", "type", "conf", "usable", "ring"], slots=slots, lanes=lanes, zones=zones,
                boundary=boundary, bays=bays, loading_areas=loading, points=points, alt_layout=dict(name="optimised 90° block 2-deep", slots=alt))
