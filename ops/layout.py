"""GIS layout tools for data/yard_annotations.geojson (the static plant layout).

  validate(fc)       slot / lane / zone id clashes, overlapping slots, slots outside the boundary or on an
                     obstruction, slots with no lane in reach, disconnected lane pieces, lanes through
                     obstructions, bad lane rules, missing gates / bays. Each issue carries a map location.
  new_lot(...)       generate slots for a drawn parking lot (zone): unique zone id, slot type, capacity
  crop(fc, poly)     crop the plant to a polygon: boundary clipped, features outside dropped, lanes clipped
  diff(a, b)         what changed between two layouts (for the audit log and the publish preview)
  bundle / unbundle  export / import layout + overlay as one JSON file

The annotation file stays the single source of truth for geometry; publishing an edited layout rebuilds
the yard model and carries the live inventory across by slot id (ops/runtime.py).
"""
from __future__ import annotations

import json
import re
import shutil
import time
from collections import Counter, defaultdict

import numpy as np
import shapely
from shapely.geometry import Point, mapping, shape
from shapely.ops import unary_union
from shapely.strtree import STRtree

from twin.geo import DATA, config, geom_to_ll, geom_to_utm

ANN = DATA / "yard_annotations.geojson"
HIST = DATA / "annotations_history"
POINT_KINDS = ("entry_gate", "exit_gate", "obl_bay", "inspection_point", "stop_1")
SLOT_TYPES = ("SUV", "SEDAN", "HATCHBACK")


def load() -> dict:
    return json.loads(ANN.read_text())


def save(fc: dict, label: str = "") -> str:
    """Write the annotation file; the previous version goes to data/annotations_history/."""
    HIST.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    if ANN.exists():
        shutil.copy(ANN, HIST / f"yard_annotations_{stamp}.geojson")
    fc.setdefault("properties", {})["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    if label:
        fc["properties"]["last_change"] = label
    tmp = ANN.with_suffix(".tmp")
    tmp.write_text(json.dumps(fc))
    tmp.replace(ANN)
    return stamp


def history() -> list[dict]:
    if not HIST.exists():
        return []
    out = []
    for p in sorted(HIST.glob("yard_annotations_*.geojson"), reverse=True)[:100]:
        out.append(dict(name=p.stem.replace("yard_annotations_", ""), bytes=p.stat().st_size))
    return out


def restore(name: str) -> dict:
    if not re.fullmatch(r"\d{8}_\d{6}", name):
        raise ValueError("bad history name")
    p = HIST / f"yard_annotations_{name}.geojson"
    if not p.exists():
        raise FileNotFoundError(name)
    return json.loads(p.read_text())


def _by_kind(fc):
    by = defaultdict(list)
    for f in fc["features"]:
        by[f["properties"].get("kind")].append(f)
    return by


def _loc(g) -> list:
    c = geom_to_ll(g.centroid) if g.geom_type != "Point" else geom_to_ll(g)
    return [round(c.x, 7), round(c.y, 7)]


def validate(fc: dict, overlap_frac: float = 0.2) -> dict:
    cfg = config()
    issues = []

    def add(kind, severity, text, where=None, ref=None):
        issues.append(dict(kind=kind, severity=severity, text=text, lonlat=where, ref=ref))

    if fc.get("type") != "FeatureCollection":
        raise ValueError("expected a GeoJSON FeatureCollection")
    for i, f in enumerate(fc["features"]):
        if "kind" not in (f.get("properties") or {}):
            add("schema", "error", f"feature {i} has no kind")
        try:
            shape(f["geometry"])
        except Exception as e:  # noqa: BLE001
            add("schema", "error", f"feature {i} has invalid geometry: {e}")
    by = _by_kind(fc)
    for k in ("entry_gate", "exit_gate"):
        if len(by[k]) != 1:
            add("points", "error", f"exactly one {k} needed, found {len(by[k])}")
    if not by["obl_bay"]:
        add("points", "error", "no loading bay (obl_bay)")
    bays = Counter(f["properties"].get("bay_id") for f in by["obl_bay"])
    for b, n in bays.items():
        if n > 1 or not b:
            add("points", "error", f"loading bay id {b!r} used {n} times")
    if not by["yard_boundary"]:
        add("boundary", "error", "no yard_boundary")
    boundary = unary_union([geom_to_utm(shape(f["geometry"])) for f in by["yard_boundary"]]) if by["yard_boundary"] else None
    obstr = unary_union([geom_to_utm(shape(f["geometry"])) for f in by["obstruction"]]) if by["obstruction"] else None
    # ---- ids
    for kind, key in (("slot", "slot_id"), ("lane", "lane_id"), ("parking_zone", "zone_id")):
        cnt = Counter(f["properties"].get(key) for f in by[kind])
        for k, n in cnt.items():
            if not k:
                add("ids", "error", f"{n} {kind} feature(s) without {key}")
            elif n > 1:
                f = next(f for f in by[kind] if f["properties"].get(key) == k)
                # lanes: pieces of one OSM way share its id on purpose (a lane rule then covers every piece)
                add("ids", "warning" if kind == "lane" else "error", f"{key} {k} used by {n} features"
                    + (" (lane rules apply to all of them)" if kind == "lane" else ""), _loc(geom_to_utm(shape(f["geometry"]))), k)
    # ---- slots
    polys, ids = [], []
    for f in by["slot"]:
        p = f["properties"]
        g = geom_to_utm(shape(f["geometry"]))
        if p.get("slot_type") not in SLOT_TYPES:
            add("slots", "warning", f"slot {p.get('slot_id')} has type {p.get('slot_type')!r} (allowed {', '.join(SLOT_TYPES)})",
                _loc(g), p.get("slot_id"))
        polys.append(g)
        ids.append(p.get("slot_id"))
    n_overlap = 0
    if polys:
        P = np.array(polys, dtype=object)
        a, b = STRtree(P).query(P, predicate="intersects")
        k = a < b
        a, b = a[k], b[k]
        if len(a):
            fr = shapely.area(shapely.intersection(P[a], P[b])) / np.minimum(shapely.area(P[a]), shapely.area(P[b]))
            bad = fr > overlap_frac
            n_overlap = int(bad.sum())
            for i, j, f_ in list(zip(a[bad], b[bad], fr[bad]))[:200]:
                add("overlap", "warning", f"slots {ids[i]} and {ids[j]} overlap {f_:.0%}", _loc(P[i]), ids[i])
        if boundary is not None:
            inside = shapely.contains(boundary, shapely.centroid(P))
            for i in np.where(~inside)[0][:200]:
                add("slots", "warning", f"slot {ids[i]} lies outside the yard boundary", _loc(P[i]), ids[i])
        if obstr is not None and not obstr.is_empty:
            hit = shapely.intersects(P, obstr) & (shapely.area(shapely.intersection(P, obstr)) > 1.0)
            for i in np.where(hit)[0][:200]:
                add("slots", "warning", f"slot {ids[i]} overlaps an obstruction", _loc(P[i]), ids[i])
    # ---- lanes
    lanes = []
    for f in by["lane"]:
        p = f["properties"]
        g = geom_to_utm(shape(f["geometry"]))
        if g.geom_type != "LineString":
            add("lanes", "error", f"lane {p.get('lane_id')} is not a line", _loc(g), p.get("lane_id"))
            continue
        if p.get("direction", "two_way") not in ("two_way", "one_way"):
            add("lanes", "error", f"lane {p.get('lane_id')} direction {p.get('direction')!r} (two_way | one_way)", _loc(g), p.get("lane_id"))
        sp = p.get("speed_kmh")
        if sp is not None and not (1 <= float(sp) <= 80):
            add("lanes", "error", f"lane {p.get('lane_id')} speed {sp} km/h out of range", _loc(g), p.get("lane_id"))
        if g.length < 0.5:
            add("lanes", "warning", f"lane {p.get('lane_id')} is shorter than 0.5 m and is ignored", _loc(g), p.get("lane_id"))
        if obstr is not None and not obstr.is_empty and g.intersection(obstr).length > cfg["graph"].get("obstruction_tol_m", 2.0):
            add("lanes", "warning", f"lane {p.get('lane_id')} runs through an obstruction (that part is removed)", _loc(g), p.get("lane_id"))
        lanes.append((p.get("lane_id"), g))
    comps = []
    if lanes:
        snap = cfg["graph"].get("snap_m", 4.0)
        L = np.array([g for _, g in lanes], dtype=object)
        a, b = STRtree(L).query(shapely.buffer(L, snap / 2), predicate="intersects")
        import scipy.sparse as sp_
        from scipy.sparse.csgraph import connected_components
        M = sp_.coo_matrix((np.ones(len(a)), (a, b)), shape=(len(L), len(L)))
        ncomp, lab = connected_components(M, directed=False)
        sizes = np.bincount(lab)
        main = int(np.argmax(sizes))
        for c in range(ncomp):
            if c == main:
                continue
            members = np.where(lab == c)[0]
            comps.append([lanes[i][0] for i in members])
            add("connectivity", "warning", f"{len(members)} lane(s) not connected to the main network "
                f"({', '.join(str(lanes[i][0]) for i in members[:4])}{'…' if len(members) > 4 else ''}); "
                f"the model joins gaps up to {cfg['graph'].get('bridge_max_m', 80)} m with inferred bridges",
                _loc(lanes[members[0]][1]), lanes[members[0]][0])
        # slots far from any lane
        if polys:
            far = shapely.distance(shapely.centroid(np.array(polys, dtype=object)), unary_union(L)) > cfg["graph"].get("max_access_m", 45.0)
            for i in np.where(far)[0][:200]:
                add("access", "error", f"slot {ids[i]} has no lane within {cfg['graph'].get('max_access_m', 45)} m", _loc(polys[i]), ids[i])
        for k in POINT_KINDS:
            for f in by[k]:
                g = geom_to_utm(shape(f["geometry"]))
                d = unary_union(L).distance(g)
                if d > 60:
                    add("access", "warning", f"{k} {f['properties'].get('bay_id') or f['properties'].get('gate_id') or ''} is {d:.0f} m from the nearest lane", _loc(g))
    errors = sum(1 for i in issues if i["severity"] == "error")
    return dict(ok=errors == 0, errors=errors, warnings=len(issues) - errors, issues=issues,
                counts={k: len(v) for k, v in by.items()}, overlapping_slot_pairs=n_overlap, lane_islands=comps[:50])


def next_zone_id(fc) -> str:
    used = {f["properties"].get("zone_id") for f in fc["features"] if f["properties"].get("kind") == "parking_zone"}
    k = 1
    while f"Z{k:02d}" in used:
        k += 1
    return f"Z{k:02d}"


def new_lot(fc: dict, zone: dict, zone_id: str | None = None, slot_type: str | None = None, capacity: int | None = None,
            name: str | None = None) -> dict:
    """Generate the slots + aisles for a drawn lot polygon (not saved; the editor adds them to its draft)."""
    from site_survey.slots import car_points_utm, zone_grid
    zid = zone_id or next_zone_id(fc)
    by = _by_kind(fc)
    if any(f["properties"].get("zone_id") == zid for f in by["parking_zone"]) and not zone_id:
        raise ValueError(f"zone id {zid} already used")
    if slot_type and slot_type not in SLOT_TYPES:
        raise ValueError(f"slot type must be one of {SLOT_TYPES}")
    zg = geom_to_utm(shape(zone["geometry"] if "geometry" in zone else zone))
    if zg.geom_type != "Polygon" or zg.area < 30:
        raise ValueError("draw a polygon of at least 30 m2")
    try:
        cars = car_points_utm()
    except (OSError, KeyError):
        cars = np.zeros((0, 2))
    obs = unary_union([geom_to_utm(shape(f["geometry"])) for f in by["obstruction"]]) if by["obstruction"] else None
    bnd = unary_union([geom_to_utm(shape(f["geometry"])) for f in by["yard_boundary"]]) if by["yard_boundary"] else None
    slots, info = zone_grid(zg, cars, config()["slots"], obs.intersection(zg.buffer(5)) if obs is not None else None, bnd, zid, slot_type)
    aisles = info.pop("_aisles", [])
    existing = {f["properties"].get("slot_id") for f in by["slot"]}
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    sf = []
    for s in slots:
        g = s.pop("geom")
        if s["slot_id"] in existing:
            s["slot_id"] = f"{s['slot_id']}N"
        s.update(kind="slot", edited=True, source="user:new_lot", review=False, confidence_status="manual",
                 fid=f"slot:{s['slot_id']}:{now}")
        if slot_type:
            s["slot_type"] = slot_type
        sf.append(dict(type="Feature", geometry=mapping(geom_to_ll(g)), properties=s))
    if capacity is not None and capacity < len(sf):
        pass                                        # capacity caps allocation (overlay zone_caps), not geometry
    lf = [dict(type="Feature", geometry=mapping(geom_to_ll(a["geom"])), properties=dict(
        kind="lane", lane_id=f"{zid}-A{k + 1:02d}", direction="two_way", speed_kmh=config()["lanes"]["aisle_speed_kmh"],
        width_m=a.get("width_m"), edited=True, source="user:new_lot", fid=f"lane:{zid}-A{k + 1:02d}:{now}"))
          for k, a in enumerate(aisles)]
    zf = dict(type="Feature", geometry=zone["geometry"] if "geometry" in zone else zone,
              properties=dict(kind="parking_zone", zone_id=zid, zone_name=name or zid, slot_type=slot_type or "MIXED",
                              capacity=int(capacity) if capacity is not None else len(sf), slots=len(sf), edited=True,
                              source="user:new_lot", fid=f"parking_zone:{zid}:{now}"))
    info = {k: v for k, v in info.items() if isinstance(v, (int, float, str))}
    if bnd is not None and not bnd.buffer(2).contains(zg):
        info["warning"] = ("the lot reaches outside the yard boundary: slots outside it are not generated; "
                           "extend the boundary first" if sf else
                           "the lot is outside the yard boundary, so no slots were generated: extend the boundary first")
    return dict(zone=zf, slots=sf, aisles=lf, zone_id=zid, info=info)


def crop(fc: dict, polygon: dict) -> dict:
    """Crop the plant: boundary = boundary ∩ polygon; slots / points outside dropped; lanes clipped."""
    P = geom_to_utm(shape(polygon))
    if P.geom_type not in ("Polygon", "MultiPolygon"):
        raise ValueError("crop needs a polygon")
    out, dropped = [], Counter()
    for f in fc["features"]:
        k = f["properties"].get("kind")
        g = geom_to_utm(shape(f["geometry"]))
        if k == "yard_boundary":
            gi = g.intersection(P)
            if gi.is_empty:
                dropped[k] += 1
                continue
            out.append(dict(f, geometry=mapping(geom_to_ll(gi))))
        elif k == "lane":
            gi = g.intersection(P)
            if gi.is_empty:
                dropped[k] += 1
                continue
            if gi.geom_type == "MultiLineString":
                gi = max(gi.geoms, key=lambda x: x.length)
            if gi.geom_type != "LineString":
                dropped[k] += 1
                continue
            out.append(dict(f, geometry=mapping(geom_to_ll(gi))))
        elif P.contains(g.centroid):
            out.append(f)
        else:
            dropped[k] += 1
    return dict(fc, features=out), dict(dropped)


def _key(f):
    p = f["properties"]
    k = p.get("kind")
    ident = p.get("slot_id") or p.get("lane_id") or p.get("zone_id") or p.get("bay_id") or p.get("gate_id") or p.get("fid")
    return (k, ident)


def diff(a: dict, b: dict) -> dict:
    A = {_key(f): f for f in a["features"]}
    B = {_key(f): f for f in b["features"]}
    added = [k for k in B if k not in A]
    removed = [k for k in A if k not in B]
    changed = [k for k in B if k in A and (A[k]["geometry"] != B[k]["geometry"] or A[k]["properties"] != B[k]["properties"])]
    def summ(keys):
        return dict(Counter(k[0] for k in keys))
    return dict(added=summ(added), removed=summ(removed), changed=summ(changed),
                sample=dict(added=[list(k) for k in added[:20]], removed=[list(k) for k in removed[:20]],
                            changed=[list(k) for k in changed[:20]]))


def bundle(fc: dict, overlay: dict) -> dict:
    return dict(type="yard-twin-layout", version=1, exported=time.strftime("%Y-%m-%dT%H:%M:%S"), annotations=fc, overlay=overlay)


def unbundle(doc: dict) -> tuple[dict | None, dict | None]:
    if doc.get("type") == "FeatureCollection":
        return doc, None
    if doc.get("type") != "yard-twin-layout":
        raise ValueError("expected a yard-twin-layout bundle or a GeoJSON FeatureCollection")
    return doc.get("annotations"), doc.get("overlay")
