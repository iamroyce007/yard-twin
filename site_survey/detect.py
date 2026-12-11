"""Vehicle detection on the stitched mosaic.

Two detectors, merged:

1. YOLOv8-OBB pretrained on DOTA (`small vehicle`, `large vehicle`), run tiled on windows
   aligned to the global XYZ pixel grid (so results are cached and reused when the box grows).
   DOTA imagery is mostly 0.1-0.3 m GSD. Esri only has z18 (~0.58 m/px) here, where cars are
   ~4x8 px, and the model finds essentially no cars; it is kept because it is the right tool as
   soon as finer imagery is supplied, and it still catches some long vehicles.

2. A classical blob detector tuned for ~0.5 m GSD: difference-of-Gaussians on luminance plus a
   saturation term, local-maximum peaks, with vegetation / roof / OSM-building masks. It gives
   one point per car and an axial heading from local blob moments, but car length cannot be
   measured reliably at this GSD (length_m/width_m are nominal; size_measured = false).

Output: data/detections/vehicles.geojson (oriented rectangles) + QA images.
Usage: python -m site_survey.detect [--no-yolo]
"""
from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image, ImageDraw
from scipy import ndimage as ndi
from shapely.geometry import Polygon, mapping, shape
from shapely.strtree import STRtree
from skimage.feature import peak_local_max

from .common import DATA, ROOT, config, global_px_to_lonlat, ground_res_m, to_utm

DET = DATA / "detections"


# ----------------------------------------------------------------------------- utils
def load_mosaic(z: int):
    tif = DATA / "imagery" / f"site_z{z}.tif"
    meta = json.loads(tif.with_suffix(".json").read_text())
    with rasterio.open(tif) as src:
        img = src.read().transpose(1, 2, 0)
    return img, meta


def px_to_lonlat(meta, col, row):
    return global_px_to_lonlat(col + meta["px0"], row + meta["py0"], meta["zoom"])


def bearing_from_px_angle(theta_rad: float) -> float:
    """Pixel-space angle (x right, y down) of a long axis -> axial bearing 0..180 from north.
    Web Mercator is conformal and UTM grid convergence here is ~0.2 deg, so angles carry over."""
    dx, dy = math.cos(theta_rad), math.sin(theta_rad)
    return math.degrees(math.atan2(dx, -dy)) % 180.0


def obb_polygon_px(cx, cy, length, width, theta):
    """Rectangle corners in pixel space; theta = angle of the long axis."""
    ux, uy = math.cos(theta), math.sin(theta)
    vx, vy = -uy, ux
    hl, hw = length / 2, width / 2
    return [(cx + sx * hl * ux + sy * hw * vx, cy + sx * hl * uy + sy * hw * vy)
            for sx, sy in ((1, 1), (1, -1), (-1, -1), (-1, 1))]


def building_mask(meta, shape_hw) -> np.ndarray:
    """Rasterise OSM buildings (if fetched) into the mosaic grid."""
    p = DATA / "osm" / "buildings.geojson"
    m = np.zeros(shape_hw, dtype=bool)
    if not p.exists():
        return m
    from rasterio.features import rasterize
    from pyproj import Transformer
    t = Transformer.from_crs(4326, 3857, always_xy=True)
    with rasterio.open(DATA / "imagery" / f"site_z{meta['zoom']}.tif") as src:
        transform = src.transform
    geoms = []
    for f in json.loads(p.read_text())["features"]:
        g = shape(f["geometry"])
        if g.geom_type == "Polygon":
            geoms.append(Polygon([t.transform(x, y) for x, y in g.exterior.coords]))
    if geoms:
        m = rasterize(((g, 1) for g in geoms), out_shape=shape_hw, transform=transform).astype(bool)
    return m


def roof_mask(img, res_m: float, c: dict) -> np.ndarray:
    """Imagery-only building/roof mask: large, bright, low-saturation, smooth regions.
    Used because OSM buildings may be unavailable. Car lots stay clear (dark gaps, colour)."""
    a = img.astype(np.float32)
    Ls = ndi.gaussian_filter(a.mean(2), 5)
    Ss = ndi.gaussian_filter(a.max(2) - a.min(2), 5)
    m = (Ls > c["roof_L_coarse"]) & (Ss < c["roof_sat_max"])
    m = ndi.binary_opening(m, structure=np.ones((15, 15)))
    lab, n = ndi.label(m)
    if n:
        sizes = ndi.sum(m, lab, range(1, n + 1)) * res_m**2
        m = np.isin(lab, np.where(sizes > c["roof_min_area_m2"])[0] + 1)
    m = ndi.binary_fill_holes(ndi.binary_closing(m, structure=np.ones((21, 21))))
    return m


# ----------------------------------------------------------------------------- YOLO path
def detect_yolo(img, meta, cfg) -> list[dict]:
    from ultralytics import YOLO

    weights = ROOT / "models" / cfg["weights"]
    weights.parent.mkdir(exist_ok=True)
    model = YOLO(str(weights))   # downloaded into models/ on first use
    up = cfg.get("upsample", 1)
    win = cfg["window_px"] // up            # native pixels per window
    stride = int(win * (1 - cfg["overlap"]))
    cache = DET / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    H, W = img.shape[:2]
    # align windows to the global pixel grid
    gx0 = (meta["px0"] // stride) * stride
    gy0 = (meta["py0"] // stride) * stride
    out = []
    n = 0
    for gy in range(gy0, meta["py0"] + H, stride):
        for gx in range(gx0, meta["px0"] + W, stride):
            key = cache / f"yolo_z{meta['zoom']}_u{up}_{gx}_{gy}.json"
            r0, c0 = gy - meta["py0"], gx - meta["px0"]
            if r0 + win <= 0 or c0 + win <= 0:
                continue
            if key.exists():
                dets = json.loads(key.read_text())
            else:
                rr0, cc0 = max(r0, 0), max(c0, 0)
                tile = np.zeros((win, win, 3), np.uint8)
                part = img[rr0:r0 + win, cc0:c0 + win]
                tile[rr0 - r0:rr0 - r0 + part.shape[0], cc0 - c0:cc0 - c0 + part.shape[1]] = part
                if tile.max() == 0:
                    continue
                if up != 1:
                    tile = np.asarray(Image.fromarray(tile).resize((win * up, win * up), Image.BICUBIC))
                res = model.predict(tile[:, :, ::-1], imgsz=cfg["imgsz"], conf=cfg["conf"], verbose=False)[0]
                dets = []
                if res.obb is not None and len(res.obb):
                    for (cx, cy, w, h, rot), cl, cf in zip(res.obb.xywhr.tolist(), res.obb.cls.tolist(),
                                                           res.obb.conf.tolist()):
                        # global native-pixel coordinates
                        L, Wd, th = (w, h, rot) if w >= h else (h, w, rot + math.pi / 2)
                        dets.append(dict(gx=gx + cx / up, gy=gy + cy / up, length_px=L / up, width_px=Wd / up,
                                         theta=th, dota_class=model.names[int(cl)], confidence=cf))
                key.write_text(json.dumps(dets))
                n += 1
            for d in dets:
                col, row = d["gx"] - meta["px0"], d["gy"] - meta["py0"]
                if 0 <= col < W and 0 <= row < H:
                    out.append(dict(col=col, row=row, length_px=d["length_px"], width_px=d["width_px"],
                                    theta=d["theta"], dota_class=d["dota_class"],
                                    confidence=d["confidence"], method="yolov8m-obb"))
    print(f"[detect] yolo: {n} new windows inferred, {len(out)} raw detections "
          f"{Counter(d['dota_class'] for d in out)}")
    keep = {c for c in cfg["car_classes"] + cfg["truck_classes"]}
    out = [d for d in out if d["dota_class"] in keep]
    # NMS across overlapping windows (rotated-box IoU, per class, highest confidence first)
    kept, polys = [], []
    for d in sorted(out, key=lambda d: -d["confidence"]):
        pg = Polygon(obb_polygon_px(d["col"], d["row"], d["length_px"], d["width_px"], d["theta"]))
        if any(k["dota_class"] == d["dota_class"] and pg.intersection(q).area / max(pg.union(q).area, 1e-9) > cfg["iou_nms"]
               for k, q in zip(kept, polys)):
            continue
        kept.append(d); polys.append(pg)
    print(f"[detect] yolo after cross-window NMS: {len(kept)} (from {len(out)})")
    return kept


# ----------------------------------------------------------------------------- classical path
def detect_classic(img, meta, cfg) -> list[dict]:
    c = cfg["classic"]
    a = img.astype(np.float32)
    L = a.mean(2)
    sat = a.max(2) - a.min(2)
    dog = ndi.gaussian_filter(L, c["sigma1"]) - ndi.gaussian_filter(L, c["sigma2"])
    sat_s = ndi.gaussian_filter(sat, 1.0)
    resp = np.abs(dog) + c["sat_weight"] * sat_s * (sat_s > c["sat_min"])

    # masks: vegetation (excess green), water/shadow (very dark & smooth), roofs (large flat bright), OSM buildings
    R, G, B = (ndi.gaussian_filter(a[..., i], 2.0) for i in range(3))
    veg = (2 * G - R - B) > c["exg_max"]
    local_std = np.sqrt(np.maximum(ndi.uniform_filter(L**2, 9) - ndi.uniform_filter(L, 9) ** 2, 0))
    bright_flat = ndi.binary_opening((ndi.gaussian_filter(L, 2) > c["roof_L"]) & (local_std < c["roof_std"]),
                                     iterations=3)
    roof = ndi.binary_dilation(bright_flat, iterations=4)
    roofs = roof_mask(img, ground_res_m(meta["bbox"]["south"], meta["zoom"]), c)
    bmask = ndi.binary_dilation(building_mask(meta, L.shape) | roofs, iterations=2)
    save_mask(roofs | building_mask(meta, L.shape), meta, "roof_mask.tif")
    # texture context: cars come in groups, so require some neighbourhood activity
    activity = ndi.uniform_filter((np.abs(dog) > c["thresh"]).astype(np.float32), c["context_px"])
    bad = veg | roof | bmask | (activity < c["min_activity"])

    pk = peak_local_max(resp, min_distance=c["min_dist_px"], threshold_abs=c["thresh"], exclude_border=4)
    pk = [p for p in pk if not bad[p[0], p[1]]]
    # axial orientation from second moments of |dog| in a small window
    r = c["moment_px"]
    yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
    out = []
    pos = np.clip(np.abs(dog), 0, None)
    for y, x in pk:
        w = pos[y - r:y + r + 1, x - r:x + r + 1]
        if w.shape != yy.shape or w.sum() == 0:
            continue
        w = w / w.sum()
        mx, my = (w * xx).sum(), (w * yy).sum()
        cxx = (w * (xx - mx) ** 2).sum()
        cyy = (w * (yy - my) ** 2).sum()
        cxy = (w * (xx - mx) * (yy - my)).sum()
        theta = 0.5 * math.atan2(2 * cxy, cxx - cyy)
        ev = np.linalg.eigvalsh([[cxx, cxy], [cxy, cyy]])
        elong = float(math.sqrt(ev[1] / max(ev[0], 1e-6)))
        out.append(dict(col=float(x), row=float(y), theta=theta, elong=elong,
                        confidence=float(min(1.0, resp[y, x] / (3 * c["thresh"]))),
                        dota_class="small vehicle", method="classic-dog"))
    print(f"[detect] classic: {len(pk)} peaks after masks")
    return out


def save_mask(m: np.ndarray, meta, name: str):
    with rasterio.open(DATA / "imagery" / f"site_z{meta['zoom']}.tif") as src:
        prof = dict(driver="GTiff", width=src.width, height=src.height, count=1, dtype="uint8",
                    crs=src.crs, transform=src.transform, compress="deflate")
    with rasterio.open(DET / name, "w", **prof) as dst:
        dst.write(m.astype(np.uint8)[None])


# ----------------------------------------------------------------------------- merge + export
def to_features(dets, meta, cfg) -> list[dict]:
    z = meta["zoom"]
    res = None
    feats = []
    tu = to_utm()
    for d in dets:
        lon, lat = px_to_lonlat(meta, d["col"] + 0.5, d["row"] + 0.5)
        res = res or ground_res_m(lat, z)
        is_truck = d["dota_class"] in cfg["truck_classes"]
        if d["method"] == "classic-dog":
            L, Wd, measured = 4.5 / res, 1.8 / res, False
        else:
            L, Wd, measured = d["length_px"], d["width_px"], True
        corners = obb_polygon_px(d["col"] + 0.5, d["row"] + 0.5, L, Wd, d["theta"])
        ring = [px_to_lonlat(meta, x, y) for x, y in corners]
        x, y = tu.transform(lon, lat)
        feats.append(dict(type="Feature", geometry=mapping(Polygon(ring)), properties=dict(
            cls="truck" if is_truck else "car", dota_class=d["dota_class"], method=d["method"],
            confidence=round(d["confidence"], 3), heading_deg=round(bearing_from_px_angle(d["theta"]), 1),
            length_m=round(L * res, 2), width_m=round(Wd * res, 2), size_measured=measured,
            elongation=round(d.get("elong", L / max(Wd, 1e-6)), 2),
            lon=round(lon, 7), lat=round(lat, 7), x_utm=round(x, 2), y_utm=round(y, 2))))
    return feats


def merge(yolo, classic, meta):
    """Drop classic points that fall inside a YOLO box (YOLO measures size/heading properly)."""
    if not yolo:
        return classic
    polys = [Polygon(obb_polygon_px(d["col"], d["row"], d["length_px"], d["width_px"], d["theta"])) for d in yolo]
    tree = STRtree(polys)
    from shapely.geometry import Point
    keep = [d for d in classic if not len(tree.query(Point(d["col"], d["row"]), predicate="intersects"))]
    return yolo + keep


def qa_images(img, feats, meta, out_dir: Path):
    im = Image.fromarray(img.copy())
    d = ImageDraw.Draw(im)
    from pyproj import Transformer
    t = Transformer.from_crs(4326, 3857, always_xy=True)
    with rasterio.open(DATA / "imagery" / f"site_z{meta['zoom']}.tif") as src:
        inv = ~src.transform
    colours = {"car": (255, 40, 40), "truck": (40, 200, 255)}
    for f in feats:
        ring = [inv * t.transform(x, y) for x, y in f["geometry"]["coordinates"][0]]
        col = colours[f["properties"]["cls"]]
        if f["properties"]["size_measured"]:
            d.polygon(ring, outline=col)
        else:
            cx, cy = inv * t.transform(f["properties"]["lon"], f["properties"]["lat"])
            d.point([(cx, cy), (cx + 1, cy), (cx, cy + 1)], fill=col)
    im.save(out_dir / "qa_detections_full.jpg", quality=88)
    im.resize((im.width // 2, im.height // 2), Image.LANCZOS).save(out_dir / "qa_detections_half.jpg", quality=85)


def run(z: int | None = None, use_yolo: bool = True) -> list[dict]:
    cfg = config()["detect"]
    z = z or config()["site"]["zoom"]
    img, meta = load_mosaic(z)
    DET.mkdir(parents=True, exist_ok=True)
    yolo = detect_yolo(img, meta, cfg) if use_yolo else []
    classic = detect_classic(img, meta, cfg)
    feats = to_features(merge(yolo, classic, meta), meta, cfg)
    fc = dict(type="FeatureCollection", features=feats,
              properties=dict(zoom=z, gsd_m=round(ground_res_m(meta["bbox"]["south"], z), 3),
                              bbox=meta["bbox"], imagery="Esri World Imagery"))
    (DET / "vehicles.geojson").write_text(json.dumps(fc))
    cnt = Counter((f["properties"]["cls"], f["properties"]["method"]) for f in feats)
    print("[detect] counts:", dict(cnt))
    qa_images(img, feats, meta, DET)
    return feats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-yolo", action="store_true")
    a = ap.parse_args()
    run(use_yolo=not a.no_yolo)


if __name__ == "__main__":
    main()
