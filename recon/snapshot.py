"""Snapshot of the cars seen on the reference imagery date, for the 3D view (source=detections).

Each detection (reference date, data/detections/multidate/v<ref>.geojson) -> ENU x, y; heading from
the nearest slot within 3 m (else the detector's own heading estimate); type from that slot; colour sampled from the imagery at the car centre (3x3 median). These
are what the satellite saw on that date, not the live state, and not ground truth (detector precision
and recall are unmeasured; reports/detection_metrics.md).
"""
from __future__ import annotations

import json

import numpy as np
from pyproj import Transformer
from scipy.spatial import cKDTree

from twin.geo import DATA, ll_to_utm


def build(enu, yard) -> dict:
    import rasterio
    import rasterio.transform
    ref = json.loads((DATA / "detections" / "multidate" / "summary.json").read_text())["reference"]
    fc = json.loads((DATA / "detections" / "multidate" / f"v{ref}.geojson").read_text())
    feats = [f for f in fc["features"] if f["geometry"]["type"] == "Point" and f["properties"].get("cls", "car") == "car"]
    pts = [f["geometry"]["coordinates"] for f in feats]
    det_h = np.array([f["properties"].get("heading_deg") or np.nan for f in feats], float)
    if not pts:
        return dict(fields=[], vehicles=[], total=0, matched_to_slot=0)
    ll = np.array(pts)
    ux, uy = ll_to_utm(ll[:, 0], ll[:, 1])
    tree = cKDTree(yard.slot_xy)
    d, j = tree.query(np.c_[ux, uy])
    near = d < 3.0
    heading = np.where(near, yard.slot_heading[j], np.nan_to_num(det_h, nan=0.0))
    types = np.where(near, yard.slot_type[j], "SEDAN")
    x, y, _ = enu.forward(ll[:, 0], ll[:, 1])
    with rasterio.open(DATA / "imagery" / "site_z18.tif") as src:
        t = Transformer.from_crs(4326, src.crs, always_xy=True)
        mx, my = t.transform(ll[:, 0], ll[:, 1])
        img = src.read([1, 2, 3])
        rr, cc = rasterio.transform.rowcol(src.transform, mx, my)
    rr = np.clip(np.array(rr), 1, img.shape[1] - 2)
    cc = np.clip(np.array(cc), 1, img.shape[2] - 2)
    cols = []
    for r, c in zip(rr, cc):
        px = img[:, r - 1:r + 2, c - 1:c + 2].reshape(3, -1)
        m = np.median(px, axis=1).astype(int)
        cols.append("#%02x%02x%02x" % tuple(m))
    veh = [[f"D{k:05d}", round(float(a), 2), round(float(b), 2), round(float(h), 1), "PARKED", str(tp), col,
            yard.slot_ids[int(jj)] if nr else None, None]
           for k, (a, b, h, tp, col, jj, nr) in enumerate(zip(x, y, heading, types, cols, j, near))]
    out = dict(fields=["vin", "x", "y", "h", "status", "body", "colour", "slot", "age_days"], vehicles=veh,
               source="detections, reference imagery date", matched_to_slot=int(near.sum()), total=len(veh))
    (DATA / "3d" / "snapshot_detections.json").write_text(json.dumps(out))
    return out
