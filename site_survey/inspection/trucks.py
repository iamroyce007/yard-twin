"""Long vehicles (car carriers, trailers) on every Wayback date: YOLOv8-OBB on each date's mosaic,
with a per-date inference cache (detect.py's cache key has no date). At 0.58 m a car carrier
(18-23 m) is 30-40 px long and is detected; cars are not.

Output data/inspection/trucks_multidate.geojson: one feature per long vehicle per date, with heading,
length, inside_yard, nearest lane / bay, and the date's registration shift applied to the reference.
"""
from __future__ import annotations

import json

import numpy as np
import rasterio
from shapely.geometry import Point, shape

from site_survey import detect
from twin.geo import DATA, config, ll_to_utm

OUT = DATA / "inspection"
WB = DATA / "imagery" / "wayback"


def versions() -> list[dict]:
    s = json.loads((DATA / "detections" / "multidate" / "summary.json").read_text())
    return s["versions"] + ([dict(version=s["reference"], capture_date="ref")] if not any(v["version"] == s["reference"] for v in s["versions"]) else [])


def run() -> dict:
    cfg = config()["detect"]
    ann = json.loads((DATA / "yard_annotations.geojson").read_text())
    boundary = shape(next(f for f in ann["features"] if f["properties"]["kind"] == "yard_boundary")["geometry"])
    bu = boundary.buffer(0.0015)          # ~160 m
    feats, per = [], {}
    for v in versions():
        k = v["version"]
        tif = next(WB.glob(f"v{k}_*_z18.tif"), None)
        if tif is None:
            continue
        meta = json.loads(tif.with_suffix(".json").read_text())
        with rasterio.open(tif) as src:
            img = src.read([1, 2, 3]).transpose(1, 2, 0)
        detect.DET = DATA / "detections" / "multidate" / f"yolo_v{k}"      # per-date cache
        dets = detect.detect_yolo(img, meta, cfg)
        fs = detect.to_features(dets, meta, dict(cfg, truck_classes=config()["detect"].get("truck_classes", ["large vehicle"])))
        reg = v.get("registration") or {}
        dx = (reg.get("dx_px") or 0) * 0.582
        dy = (reg.get("dy_px") or 0) * 0.582
        n = 0
        for f in fs:
            p = f["properties"]
            if p["cls"] != "truck" or p["length_m"] < 10:
                continue
            pt = Point(p["lon"], p["lat"])
            if not bu.contains(pt):
                continue
            x, y = ll_to_utm(p["lon"], p["lat"])
            p.update(version=k, date=v["capture_date"], inside_yard=bool(boundary.contains(pt)),
                     carrier_like=bool(16 <= p["length_m"] <= 25), x_ref=round(float(x) - dx, 2), y_ref=round(float(y) + dy, 2),
                     registration_residual_m=round(reg.get("residual_m", 0.0), 2))
            feats.append(f)
            n += 1
        per[v["capture_date"] + f" (v{k})"] = n
        print(f"[inspect] v{k} {v['capture_date']}: {n} long vehicles near/in yard", flush=True)
    detect.DET = DATA / "detections"
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "trucks_multidate.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=feats)))
    return dict(per_date=per, total=len(feats))


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
