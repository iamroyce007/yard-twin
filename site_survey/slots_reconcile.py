"""Reconcile the three slot methods (spec 3.1) into one slot set with a confidence status.

Methods
  pattern  slots_pattern: rows / pitch from car detections on all usable dates (site_survey.slots.zone_grid)
  lines    slots_lines:   painted dividers on the emptiest date(s)
  rules    slots_rules:   standard double-row layout filling the zone polygon

Status per slot
  confirmed   >= 2 methods agree (centres within 0.5 m, headings within 10 deg)
  probable    1 method + a car detected within 1.0 m on any well-registered date
  unverified  otherwise
  manual      drawn or regenerated in the editor (set by assemble; never overwritten)

Base geometry per zone: pattern slots if the zone has detected rows; otherwise painted-line slots
if there are >= 20; otherwise the rules layout. New zones are created where >= 12 painted-line slots
cluster outside every existing zone (marked bays that were empty on every date).
"""
from __future__ import annotations

import math

import numpy as np
from scipy.spatial import cKDTree
from shapely.geometry import MultiPoint, Point, Polygon
from shapely.prepared import prep

from .sanity_filters import axial_diff
from .slots import zone_grid

AGREE_M = 0.5
AGREE_DEG = 10.0
SEEN_M = 1.0


def slot_poly(x, y, heading_deg, width, length) -> Polygon:
    t = math.radians(90 - heading_deg)               # car length axis (bearing) -> math angle
    v = np.array([math.cos(t), math.sin(t)])
    u = np.array([-v[1], v[0]])
    c = np.array([x, y])
    return Polygon([tuple(c + a * width / 2 * u + b * length / 2 * v) for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))])


def slot_heading(poly: Polygon) -> float:
    """Bearing (0..180) of the long axis of a slot rectangle."""
    cs = np.array(poly.exterior.coords)[:4]
    e1, e2 = cs[1] - cs[0], cs[2] - cs[1]
    e = e1 if np.hypot(*e1) >= np.hypot(*e2) else e2
    return math.degrees(math.atan2(e[0], e[1])) % 180


def snap(slots: list[dict], cars: np.ndarray, pitch: float) -> int:
    """Move each grid slot along its row onto the car parked in it (a car within 0.45 pitch along the
    row and 1.5 m across). Real rows are not perfectly regular; this keeps the grid where the yard is
    empty and follows the cars where it is not. Returns the number of slots moved."""
    if not slots or len(cars) == 0:
        return 0
    from shapely import affinity
    kd = cKDTree(cars)
    moved = 0
    for s in slots:
        c = np.array(s["geom"].centroid.coords[0])
        hd = math.radians(slot_heading(s["geom"]))
        v = np.array([math.sin(hd), math.cos(hd)])          # car length axis
        u = np.array([v[1], -v[0]])                          # along the row
        best = None
        for j in kd.query_ball_point(c, 2.0):
            d = cars[j] - c
            du, dv = float(d @ u), float(d @ v)
            if abs(du) <= 0.45 * pitch and abs(dv) <= 1.5 and (best is None or abs(du) < abs(best)):
                best = du
        if best is not None and abs(best) > 0.05:
            s["geom"] = affinity.translate(s["geom"], *(best * u))
            moved += 1
    return moved


def _agree(base_xy, base_hd, other_xy, other_hd) -> np.ndarray:
    if len(other_xy) == 0 or len(base_xy) == 0:
        return np.zeros(len(base_xy), bool)
    d, k = cKDTree(other_xy).query(base_xy, distance_upper_bound=AGREE_M)
    ok = np.isfinite(d)
    out = np.zeros(len(base_xy), bool)
    idx = np.where(ok)[0]
    out[idx] = axial_diff(base_hd[idx], other_hd[k[idx]]) <= AGREE_DEG
    return out


def zone_slots(zid: str, zone, cars_all: np.ndarray, cars_seen: np.ndarray, line_slots: list[dict], cfg: dict,
               obstacles, boundary, slot_type: str) -> tuple[list[dict], dict, list]:
    sizes = cfg["sizes_m"]
    pat, pinfo = zone_grid(zone, cars_all, cfg, obstacles, boundary, zid, None)
    aisles = pinfo.pop("_aisles")
    rul, rinfo = zone_grid(zone, np.zeros((0, 2)), cfg, obstacles, boundary, zid + "r", None, _synthetic=True)
    rinfo.pop("_aisles")
    pz = prep(zone.buffer(1.0))
    lines = [l for l in line_slots if pz.contains(Point(l["x"], l["y"]))]
    lxy = np.array([[l["x"], l["y"]] for l in lines]) if lines else np.zeros((0, 2))
    lhd = np.array([l["heading_deg"] for l in lines]) if lines else np.zeros(0)

    if not pinfo["synthetic"]:
        base_kind = "pattern"
        snap(pat, cars_all, pinfo["pitch_m"])
        base = [dict(geom=s["geom"], row=s["row"]) for s in pat]
    elif len(lines) >= 20:
        base_kind = "lines"
        sw, sl = sizes[slot_type]
        base = [dict(geom=slot_poly(l["x"], l["y"], l["heading_deg"], min(sw, l["pitch_m"]), sl), row=None) for l in lines]
        base = [b for b in base if not (obstacles is not None and not obstacles.is_empty and b["geom"].intersects(obstacles))]
        aisles = []
    else:
        base_kind = "rules"
        base = [dict(geom=s["geom"], row=s["row"]) for s in rul]
    bxy = np.array([b["geom"].centroid.coords[0] for b in base]) if base else np.zeros((0, 2))
    bhd = np.array([slot_heading(b["geom"]) for b in base]) if base else np.zeros(0)
    pxy = np.array([s["geom"].centroid.coords[0] for s in pat]) if pat and not pinfo["synthetic"] else np.zeros((0, 2))
    phd = np.array([slot_heading(s["geom"]) for s in pat]) if len(pxy) else np.zeros(0)
    rxy = np.array([s["geom"].centroid.coords[0] for s in rul]) if rul else np.zeros((0, 2))
    rhd = np.array([slot_heading(s["geom"]) for s in rul]) if rul else np.zeros(0)
    agree = {
        "pattern": _agree(bxy, bhd, pxy, phd) if base_kind != "pattern" else np.ones(len(bxy), bool),
        "lines": _agree(bxy, bhd, lxy, lhd) if base_kind != "lines" else np.ones(len(bxy), bool),
        "rules": _agree(bxy, bhd, rxy, rhd) if base_kind != "rules" else np.ones(len(bxy), bool),
    }
    if len(cars_seen) and len(bxy):
        d, _ = cKDTree(cars_seen).query(bxy, distance_upper_bound=SEEN_M)
        seen = np.isfinite(d)
    else:
        seen = np.zeros(len(bxy), bool)
    out = []
    rown = {}
    for i, b in enumerate(base):
        methods = [m for m in ("pattern", "lines", "rules") if agree[m][i]]
        status = "confirmed" if len(methods) >= 2 else ("probable" if seen[i] else "unverified")
        row = b["row"] or f"{zid}-L{int(round(bxy[i] @ np.array([math.sin(math.radians(bhd[i])), -math.cos(math.radians(bhd[i]))]) / 5.0)):+04d}"
        rown[row] = rown.get(row, 0) + 1
        out.append(dict(geom=b["geom"], slot_id=f"{row}-{rown[row]:03d}", zone_id=zid, row=row, slot_type=slot_type,
                        confidence_status=status, methods=methods, car_seen=bool(seen[i]),
                        base_method=base_kind, review=status == "unverified",
                        type_source="zone plan (config slots.zone_types)"))
    stats = dict(zone_id=zid, base=base_kind, slots=len(out), pattern=len(pxy), lines=len(lxy), rules=len(rxy),
                 confirmed=sum(o["confidence_status"] == "confirmed" for o in out),
                 probable=sum(o["confidence_status"] == "probable" for o in out),
                 unverified=sum(o["confidence_status"] == "unverified" for o in out),
                 lines_agree_with_base=int(agree["lines"].sum()) if base_kind != "lines" else None,
                 pitch_m=pinfo["pitch_m"], pitch_source=pinfo["pitch_source"], rows=pinfo["rows"],
                 row_bearing_deg=pinfo["row_bearing_deg"])
    return out, stats, aisles


def new_zones_from_lines(line_slots: list[dict], zones: dict, boundary, obstacles, min_slots: int = 12) -> list[Polygon]:
    from sklearn.cluster import DBSCAN
    pz = [prep(z.buffer(2.0)) for z in zones.values()]
    rest = [l for l in line_slots if not any(p.contains(Point(l["x"], l["y"])) for p in pz)]
    if len(rest) < min_slots:
        return []
    xy = np.array([[l["x"], l["y"]] for l in rest])
    lab = DBSCAN(eps=4.0, min_samples=4).fit_predict(xy)
    out = []
    for k in set(lab) - {-1}:
        pts = xy[lab == k]
        if len(pts) < min_slots:
            continue
        hull = MultiPoint([tuple(p) for p in pts]).convex_hull.buffer(3.0)
        hull = hull.intersection(boundary)
        if obstacles is not None and not obstacles.is_empty:
            hull = hull.difference(obstacles)
        if hull.area > 150:
            out.append(max(getattr(hull, "geoms", [hull]), key=lambda g: g.area))
    return out
