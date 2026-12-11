"""Geometric sanity filters applied after detection (spec 2.4). Every rule only *flags*; the caller
decides what to drop, and the counts are logged in reports/iterations.md.

Rules
  size        measured cars 3.3-5.3 m x 1.5-2.1 m, trucks 10-23 m (point detections have no size: skipped)
  overlap     two cars overlapping > 15 % IoU (oriented boxes) -> flag the lower-confidence one;
              for point detections: two points closer than `min_sep_m` (1.6 m) are the same car
  row         a car whose heading differs by > 10 deg from its row neighbours (median of k=6 within 4 m)
  persistent  same position (<= 1 m) on every image date -> probably a pole / container / equipment
"""
from __future__ import annotations

import numpy as np
from scipy.spatial import cKDTree
from shapely.geometry import Polygon

CAR_L = (3.3, 5.3)
CAR_W = (1.5, 2.1)
TRUCK_L = (10.0, 23.0)


def obb(x, y, length, width, heading_deg) -> Polygon:
    t = np.radians(90 - heading_deg)                   # bearing -> math angle
    u = np.array([np.cos(t), np.sin(t)])
    v = np.array([-u[1], u[0]])
    c = np.array([x, y])
    return Polygon([tuple(c + a * length / 2 * u + b * width / 2 * v) for a, b in ((1, 1), (1, -1), (-1, -1), (-1, 1))])


def axial_diff(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    d = np.abs((a - b) % 180)
    return np.minimum(d, 180 - d)


def apply(dets: list[dict], persistent_xy: np.ndarray | None = None, min_sep_m: float = 1.6) -> tuple[list[dict], dict]:
    """dets: dict(x, y, cls, confidence, heading_deg, length_m?, width_m?, size_measured?).
    Returns (dets with `flags` list, counts)."""
    n = len(dets)
    for d in dets:
        d["flags"] = []
    if n == 0:
        return dets, {}
    xy = np.array([[d["x"], d["y"]] for d in dets])
    conf = np.array([d.get("confidence", 0.5) for d in dets])
    hd = np.array([d.get("heading_deg", np.nan) for d in dets], float)
    # size
    for d in dets:
        if not d.get("size_measured"):
            continue
        L, W = d["length_m"], d["width_m"]
        if d["cls"] == "car" and not (CAR_L[0] <= L <= CAR_L[1] and CAR_W[0] <= W <= CAR_W[1]):
            d["flags"].append("size")
        if d["cls"] == "truck" and not (TRUCK_L[0] <= L <= TRUCK_L[1]):
            d["flags"].append("size")
    # overlap
    kd = cKDTree(xy)
    cars = np.array([d["cls"] == "car" for d in dets])
    for i, j in kd.query_pairs(6.0):
        if not (cars[i] and cars[j]):
            continue
        a, b = dets[i], dets[j]
        if a.get("size_measured") and b.get("size_measured"):
            pa = obb(a["x"], a["y"], a["length_m"], a["width_m"], a["heading_deg"])
            pb = obb(b["x"], b["y"], b["length_m"], b["width_m"], b["heading_deg"])
            inter = pa.intersection(pb).area
            iou = inter / max(pa.union(pb).area, 1e-9)
            dup = iou > 0.15
        else:
            dup = np.hypot(*(xy[i] - xy[j])) < min_sep_m
        if dup:
            lo = i if conf[i] < conf[j] else j
            if "overlap" not in dets[lo]["flags"]:
                dets[lo]["flags"].append("overlap")
    # row heading consistency (only where headings are measured)
    measured = np.array([bool(d.get("size_measured")) for d in dets]) & np.isfinite(hd)
    if measured.sum() >= 7:
        idx = np.where(measured)[0]
        kdm = cKDTree(xy[idx])
        dist, nn = kdm.query(xy[idx], k=7, distance_upper_bound=6.0)
        for r, i in enumerate(idx):
            nb = [idx[k] for k, dd in zip(nn[r][1:], dist[r][1:]) if np.isfinite(dd)]
            if len(nb) >= 3:                     # with 2 neighbours one outlier would flag its neighbours too
                med = np.degrees(np.angle(np.median(np.exp(2j * np.radians(hd[nb]))))) / 2 % 180
                if axial_diff(np.array([hd[i]]), np.array([med]))[0] > 10:
                    dets[i]["flags"].append("row_heading")
    # persistent
    if persistent_xy is not None and len(persistent_xy):
        d_, _ = cKDTree(persistent_xy).query(xy, distance_upper_bound=1.0)
        for i in np.where(np.isfinite(d_))[0]:
            dets[i]["flags"].append("persistent")
    counts = {}
    for d in dets:
        for f in d["flags"]:
            counts[f] = counts.get(f, 0) + 1
    counts["clean"] = sum(not d["flags"] for d in dets)
    return dets, counts


def keep(dets: list[dict], drop=("size", "overlap")) -> list[dict]:
    """Default policy: drop size and duplicate violations; keep row/persistent as flags only."""
    return [d for d in dets if not any(f in drop for f in d["flags"])]
