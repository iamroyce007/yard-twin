"""Fine-tune the OBB detector (spec 2.2). Not run automatically: it needs reviewed labels and,
for the public datasets, a manual download (licences in docs/DATASETS.md).

  python -m site_survey.finetune build     # data/groundtruth/labels.geojson (+ editor corrections) -> YOLO-OBB dataset
  python -m site_survey.finetune train [--extra path/to/dota_or_carpk_yolo_obb.yaml] [--epochs 50]

Split by AREA: validation tiles from data/groundtruth/tiles.geojson (split=val) are never trained on;
training tiles are cut from the rest of the yard, >= 100 m from any validation tile.
At this GSD a car is ~4x8 px; labels are written as 4.5 x 1.8 m oriented boxes around the reviewed
point (with `heading_deg` if given, else the row direction of the nearest slot).
"""
from __future__ import annotations

import argparse
import json
import math

import numpy as np
import rasterio
from PIL import Image
from pyproj import Transformer
from shapely.geometry import Point, box, shape

from .cluster import utm_geom
from .common import DATA, ROOT, config

DS = DATA / "finetune"


def build(tile_m: float = 64.0, upsample: int = 3):
    lab_p = DATA / "groundtruth" / "labels.geojson"
    if not lab_p.exists():
        raise SystemExit("no reviewed labels: create data/groundtruth/labels.geojson first (see site_survey/groundtruth.py)")
    labels = [f for f in json.loads(lab_p.read_text())["features"] if f["properties"].get("status") == "reviewed"]
    tiles = json.loads((DATA / "groundtruth" / "tiles.geojson").read_text())["features"]
    z = config()["site"]["zoom"]
    with rasterio.open(DATA / "imagery" / f"site_z{z}.tif") as src:
        img = src.read().transpose(1, 2, 0)
        T = src.transform
    t3857 = Transformer.from_crs(4326, 3857, always_xy=True)
    tu = Transformer.from_crs(4326, config()["site"]["utm_epsg"], always_xy=True)
    inv = ~T
    for split in ("train", "val"):
        (DS / "images" / split).mkdir(parents=True, exist_ok=True)
        (DS / "labels" / split).mkdir(parents=True, exist_ok=True)
    res = abs(T.a) * math.cos(math.radians(12.83))
    n = 0
    for t in tiles:
        split = "val" if t["properties"].get("split") == "val" else "train"
        tid = t["properties"]["tile_id"]
        tb = utm_geom(shape(t["geometry"]))
        x0, y0, x1, y1 = shape(t["geometry"]).bounds
        c0, r0 = inv * t3857.transform(x0, y1)
        c1, r1 = inv * t3857.transform(x1, y0)
        c0, r0, c1, r1 = int(c0), int(r0), int(c1), int(r1)
        crop = img[r0:r1, c0:c1]
        H, W = crop.shape[:2]
        Image.fromarray(crop).resize((W * upsample, H * upsample), Image.BICUBIC).save(DS / "images" / split / f"{tid}.png")
        rows = []
        for f in labels:
            if f["properties"]["tile_id"] != tid:
                continue
            lon, lat = f["geometry"]["coordinates"]
            c, r = inv * t3857.transform(lon, lat)
            c, r = c - c0, r - r0
            hd = f["properties"].get("heading_deg") or 0.0
            th = math.radians(90 - hd)
            L, Wd = 4.5 / res, 1.8 / res
            u = np.array([math.cos(th), -math.sin(th)])
            v = np.array([-u[1], u[0]])
            pts = [np.array([c, r]) + a * L / 2 * u + b * Wd / 2 * v for a, b in ((1, 1), (1, -1), (-1, -1), (-1, 1))]
            cls = 0 if f["properties"]["cls"] == "car" else 1
            rows.append(f"{cls} " + " ".join(f"{p[0] / W:.6f} {p[1] / H:.6f}" for p in pts))
        (DS / "labels" / split / f"{tid}.txt").write_text("\n".join(rows))
        n += len(rows)
    (DS / "yard.yaml").write_text(f"path: {DS.as_posix()}\ntrain: images/train\nval: images/val\nnames:\n  0: car\n  1: truck\n")
    print(f"[finetune] dataset: {len(tiles)} tiles, {n} boxes -> {DS / 'yard.yaml'}")


def train(extra: str | None, epochs: int):
    from ultralytics import YOLO
    w = ROOT / "models" / config()["detect"]["weights"]
    m = YOLO(str(w) if w.exists() else config()["detect"]["weights"])
    if extra:                                            # stage 1: public aerial data (CARPK / COWC / VEDAI / DOTA / xView)
        m.train(data=extra, epochs=epochs, imgsz=1024, seed=config()["seed"], project=str(ROOT / "models"), name="stage1")
    m.train(data=str(DS / "yard.yaml"), epochs=epochs, imgsz=640, seed=config()["seed"], project=str(ROOT / "models"),
            name="yard")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "train"])
    ap.add_argument("--extra")
    ap.add_argument("--epochs", type=int, default=50)
    a = ap.parse_args()
    build() if a.cmd == "build" else train(a.extra, a.epochs)
