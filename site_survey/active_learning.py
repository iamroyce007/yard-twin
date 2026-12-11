"""Active learning round (spec 2.2): pick the 50 most uncertain detections for human review.

Uncertainty = closeness of the confidence to the decision threshold, raised for detections that
are (a) not seen on any other well-registered date, (b) off the slot lattice (> 1 m from a slot
centre), or (c) flagged by the sanity filters. Picks are spread over the yard (>= 15 m apart) and
never taken from validation tiles.

  python -m site_survey.active_learning [--n 50]
Writes data/groundtruth/active_round{k}.geojson (status: to_review). Confirm / fix / delete each in
QGIS or the editor, set status: reviewed, and merge them into data/groundtruth/train_labels.geojson.
"""
from __future__ import annotations

import argparse
import json

import numpy as np
from scipy.spatial import cKDTree
from shapely.geometry import Point, shape
from shapely.ops import unary_union

from .cluster import utm_geom
from .common import DATA


def run(n: int = 50, thresh: float = 0.5) -> list[dict]:
    det = [f for f in json.loads((DATA / "detections" / "vehicles.geojson").read_text())["features"]
           if f["properties"]["cls"] == "car"]
    xy = np.array([[f["properties"]["x_utm"], f["properties"]["y_utm"]] for f in det])
    conf = np.array([f["properties"]["confidence"] for f in det])
    from .slots_pattern import cars_all_dates
    other = cars_all_dates(max_resid_m=1.0)
    d_other, _ = cKDTree(other).query(xy, k=2)
    seen_elsewhere = d_other[:, 1] < 1.0                       # k=2: the first hit is usually itself
    slots = [utm_geom(shape(f["geometry"])).centroid for f in json.loads((DATA / "yard_annotations.geojson").read_text())["features"]
             if f["properties"]["kind"] == "slot"]
    sxy = np.array([[p.x, p.y] for p in slots])
    d_slot, _ = cKDTree(sxy).query(xy)
    u = 1 - np.abs(conf - thresh) / max(thresh, 1 - thresh)
    u += 0.3 * (~seen_elsewhere) + 0.3 * (d_slot > 1.0)
    gt = DATA / "groundtruth" / "tiles.geojson"
    val = unary_union([utm_geom(shape(f["geometry"])) for f in json.loads(gt.read_text())["features"]]) if gt.exists() else None
    picks = []
    for i in np.argsort(-u):
        p = Point(*xy[i])
        if val is not None and val.contains(p):
            continue
        if any(np.hypot(*(xy[i] - xy[j])) < 15 for j in picks):
            continue
        picks.append(i)
        if len(picks) >= n:
            break
    k = 1 + len(list((DATA / "groundtruth").glob("active_round*.geojson")))
    feats = [dict(type="Feature", geometry=dict(type="Point", coordinates=[det[i]["properties"]["lon"], det[i]["properties"]["lat"]]),
                  properties=dict(status="to_review", uncertainty=round(float(u[i]), 3), confidence=float(conf[i]),
                                  seen_other_dates=bool(seen_elsewhere[i]), dist_to_slot_m=round(float(d_slot[i]), 2)))
             for i in picks]
    out = DATA / "groundtruth" / f"active_round{k}.geojson"
    out.write_text(json.dumps(dict(type="FeatureCollection", features=feats), indent=1))
    print(f"[active] round {k}: {len(feats)} detections to review -> {out.name}")
    return feats


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=50)
    run(ap.parse_args().n)
