"""Detection ensemble (spec 2.1): YOLOv8-OBB (DOTA) with sliced inference at 2 scales and test-time
augmentation (identity, h-flip, v-flip, rot90), fused with weighted box fusion on oriented-box centres,
plus the classical blob detector.

By default it runs on the validation tiles only (CPU budget) and writes
data/detections/ensemble_val.geojson with `agree` (number of passes that found the object);
`--full` runs the whole yard.

At 0.58 m GSD the DOTA model returns no cars (Phase 1 finding A2); the ensemble exists so the same
command produces real oriented boxes the day a <= 0.3 m orthophoto (drone, spec 1.5) is dropped in.

Usage: python -m site_survey.detect_ensemble [--full] [--scales 2 3]
"""
from __future__ import annotations

import argparse
import json
import math

import numpy as np
import rasterio
from pyproj import Transformer
from shapely.geometry import shape

from .cluster import utm_geom
from .common import DATA, ROOT, config

TTA = ("id", "hflip", "vflip", "rot90")


def _aug(a: np.ndarray, k: str) -> np.ndarray:
    return {"id": a, "hflip": a[:, ::-1], "vflip": a[::-1], "rot90": np.rot90(a)}[k].copy()


def _unaug(x, y, theta, k, w, h):
    """Map a centre/angle found on the augmented image back to the original (w, h = original size)."""
    if k == "id":
        return x, y, theta
    if k == "hflip":
        return w - x, y, math.pi - theta
    if k == "vflip":
        return x, h - y, -theta
    if k == "rot90":                     # np.rot90: (r, c) -> (w-1-c, r)
        return w - y, x, theta + math.pi / 2
    raise ValueError(k)


def run_on(img: np.ndarray, model, scales=(2, 3), slice_px: int = 640, overlap: float = 0.25, conf: float = 0.15):
    import cv2
    out = []
    H, W = img.shape[:2]
    for s in scales:
        up = cv2.resize(img, (W * s, H * s), interpolation=cv2.INTER_CUBIC)
        step = int(slice_px * (1 - overlap))
        for r0 in range(0, max(up.shape[0] - slice_px, 0) + 1, step):
            for c0 in range(0, max(up.shape[1] - slice_px, 0) + 1, step):
                win = up[r0:r0 + slice_px, c0:c0 + slice_px]
                for k in TTA:
                    a = _aug(win, k)
                    res = model.predict(a, imgsz=slice_px, conf=conf, verbose=False)[0]
                    if res.obb is None or len(res.obb) == 0:
                        continue
                    for (cx, cy, w, h, th), c, cl in zip(res.obb.xywhr.cpu().numpy(), res.obb.conf.cpu().numpy(),
                                                         res.obb.cls.cpu().numpy()):
                        x, y, t = _unaug(cx, cy, th, k, win.shape[1], win.shape[0])
                        L, Wd = max(w, h), min(w, h)
                        if h > w:
                            t += math.pi / 2
                        out.append(dict(col=(x + c0) / s, row=(y + r0) / s, length_px=L / s, width_px=Wd / s, theta=t,
                                        confidence=float(c), dota_class=model.names[int(cl)], scale=s, tta=k))
    return wbf(out)


def wbf(dets: list[dict], radius_px: float = 2.5) -> list[dict]:
    """Weighted box fusion on oriented boxes: cluster by centre, confidence-weighted average of
    centre / size / axial angle; `agree` = number of (scale, tta) passes in the cluster."""
    if not dets:
        return []
    from scipy.spatial import cKDTree
    xy = np.array([[d["col"], d["row"]] for d in dets])
    kd = cKDTree(xy)
    order = np.argsort([-d["confidence"] for d in dets])
    used = np.zeros(len(dets), bool)
    fused = []
    for i in order:
        if used[i]:
            continue
        nb = [j for j in kd.query_ball_point(xy[i], radius_px) if not used[j] and dets[j]["dota_class"] == dets[i]["dota_class"]]
        used[nb] = True
        w = np.array([dets[j]["confidence"] for j in nb])
        ang = np.angle(np.sum(w * np.exp(2j * np.array([dets[j]["theta"] for j in nb])))) / 2
        passes = {(dets[j]["scale"], dets[j]["tta"]) for j in nb}
        fused.append(dict(col=float(np.average(xy[nb, 0], weights=w)), row=float(np.average(xy[nb, 1], weights=w)),
                          length_px=float(np.average([dets[j]["length_px"] for j in nb], weights=w)),
                          width_px=float(np.average([dets[j]["width_px"] for j in nb], weights=w)),
                          theta=float(ang), confidence=float(w.mean() * min(1.0, len(passes) / 4)),
                          dota_class=dets[i]["dota_class"], agree=len(passes), method="yolo-ensemble"))
    return fused


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--scales", type=int, nargs="+", default=[2, 3])
    a = ap.parse_args()
    from ultralytics import YOLO
    w = ROOT / "models" / config()["detect"]["weights"]
    model = YOLO(str(w) if w.exists() else config()["detect"]["weights"])
    z = config()["site"]["zoom"]
    with rasterio.open(DATA / "imagery" / f"site_z{z}.tif") as src:
        img = src.read().transpose(1, 2, 0)
        T = src.transform
    t3857 = Transformer.from_crs(config()["site"]["utm_epsg"], 3857, always_xy=True)
    back = Transformer.from_crs(3857, 4326, always_xy=True)
    inv = ~T
    if a.full:
        regions = [("yard", 0, 0, img.shape[1], img.shape[0])]
    else:
        tiles = json.loads((DATA / "groundtruth" / "tiles.geojson").read_text())["features"]
        regions = []
        for t in tiles:
            x0, y0, x1, y1 = utm_geom(shape(t["geometry"])).bounds
            c0, r0 = inv * t3857.transform(x0, y1)
            c1, r1 = inv * t3857.transform(x1, y0)
            regions.append((t["properties"]["tile_id"], int(c0), int(r0), int(c1), int(r1)))
    feats, counts = [], {}
    for rid, c0, r0, c1, r1 in regions:
        dets = run_on(img[r0:r1, c0:c1], model, tuple(a.scales))
        counts[rid] = dict(cars=sum(d["dota_class"] == "small vehicle" for d in dets),
                           trucks=sum(d["dota_class"] == "large vehicle" for d in dets))
        for d in dets:
            x, y = T * (d["col"] + c0, d["row"] + r0)
            lon, lat = back.transform(x, y)
            feats.append(dict(type="Feature", geometry=dict(type="Point", coordinates=[lon, lat]),
                              properties=dict(region=rid, cls="car" if d["dota_class"] == "small vehicle" else "truck",
                                              confidence=round(d["confidence"], 3), agree=d["agree"])))
        print(f"[ensemble] {rid}: {counts[rid]}")
    out = DATA / "detections" / ("ensemble_full.geojson" if a.full else "ensemble_val.geojson")
    out.write_text(json.dumps(dict(type="FeatureCollection", features=feats, properties=dict(counts=counts,
                                                                                             scales=a.scales, tta=TTA))))
    print(f"[ensemble] {len(feats)} fused detections -> {out.name}")


if __name__ == "__main__":
    main()
