"""Sentinel-2 L2A (10 m, free) over the yard: how full the yard looks across months.

Scenes from the Element84 Earth Search STAC (AWS open data, no key; same Copernicus data and licence
as the Copernicus Data Space). Only the yard window of each COG is read (`visual` = true colour 10 m,
B08 for NDVI) and cached in data/inspection/s2/.

Fill index per zone = mean visible brightness of non-vegetated pixels. Parked cars (mostly white and
silver) brighten dark asphalt, so the index rises with occupancy. It is calibrated against the Esri
car counts per zone on the date nearest to an Esri capture; the fit quality (R²) is reported and the
index is only trusted as a trend if R² is reasonable. 10 m pixels cannot count cars.
"""
from __future__ import annotations

import json

import numpy as np
import requests

from twin.geo import DATA

STAC = "https://earth-search.aws.element84.com/v1/search"
OUT = DATA / "inspection" / "s2"


def search(bbox, start="2023-01-01", end="2025-12-31", cloud=10, limit=60) -> list[dict]:
    body = {"collections": ["sentinel-2-l2a"], "bbox": list(bbox), "datetime": f"{start}T00:00:00Z/{end}T23:59:59Z",
            "query": {"eo:cloud_cover": {"lt": cloud}}, "limit": limit, "sortby": [{"field": "properties.datetime", "direction": "asc"}]}
    r = requests.post(STAC, json=body, timeout=60)
    r.raise_for_status()
    return r.json()["features"]


def read_window(href: str, bbox_ll, out_path):
    import rasterio
    from rasterio.warp import transform_bounds
    from rasterio.windows import from_bounds
    if out_path.exists():
        with rasterio.open(out_path) as s:
            return s.read(), s.transform, s.crs
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_TIMEOUT="60"):
        with rasterio.open(href) as src:
            b = transform_bounds("EPSG:4326", src.crs, *bbox_ll)
            w = from_bounds(*b, src.transform).round_offsets().round_lengths()
            a = src.read(window=w)
            t = src.window_transform(w)
            prof = dict(driver="GTiff", width=a.shape[2], height=a.shape[1], count=a.shape[0], dtype=a.dtype, crs=src.crs, transform=t)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(out_path, "w", **prof) as d:
        d.write(a)
    return a, t, src.crs


def run() -> dict:
    from rasterio.features import geometry_mask
    from shapely.geometry import mapping, shape
    from shapely.ops import transform as stransform
    from pyproj import Transformer
    ann = json.loads((DATA / "yard_annotations.geojson").read_text())
    bnd = shape(next(f for f in ann["features"] if f["properties"]["kind"] == "yard_boundary")["geometry"])
    zones = {f["properties"]["zone_id"]: shape(f["geometry"]) for f in ann["features"] if f["properties"]["kind"] == "parking_zone"}
    bbox = bnd.buffer(0.003).bounds
    items = search(bbox)
    rows = []
    for it in items:
        d = it["properties"]["datetime"][:10]
        try:
            vis, t, crs = read_window(it["assets"]["visual"]["href"], bbox, OUT / f"{d}_visual.tif")
            nir, _, _ = read_window(it["assets"]["nir"]["href"], bbox, OUT / f"{d}_b08.tif")
        except Exception as e:  # noqa: BLE001
            print(f"[s2] {d}: {e!r}"[:160])
            continue
        tr = Transformer.from_crs(4326, crs, always_xy=True).transform
        red = vis[0].astype(float)
        ndvi = (nir[0].astype(float) / 10000 - red / 255 * 0.3) / (nir[0].astype(float) / 10000 + red / 255 * 0.3 + 1e-6)
        bright = vis[:3].astype(float).mean(0)
        per = {}
        for zid, z in zones.items():
            zg = stransform(tr, z)
            m = geometry_mask([mapping(zg)], out_shape=bright.shape, transform=t, invert=True)
            m &= ndvi < 0.35
            if m.sum() >= 4:
                per[zid] = round(float(bright[m].mean()), 2)
        rows.append(dict(date=d, cloud=round(it["properties"]["eo:cloud_cover"], 2), zones=per,
                         yard=round(float(np.mean(list(per.values()))), 2) if per else None))
        print(f"[s2] {d}: yard index {rows[-1]['yard']}", flush=True)
    res = dict(scenes=len(rows), rows=rows, source="Sentinel-2 L2A via Earth Search (AWS open data), Copernicus licence")
    res["calibration"] = calibrate(rows)
    (DATA / "inspection" / "sentinel2.json").write_text(json.dumps(res, indent=1))
    plot(res)
    return {k: v for k, v in res.items() if k != "rows"}


def calibrate(rows) -> dict:
    """Index vs Esri 2025-08-24 cars per zone, using the S2 scene nearest that date."""
    md = json.loads((DATA / "detections" / "multidate" / "summary.json").read_text())
    ref = next(v for v in md["versions"] if v["version"] == md["reference"])
    from datetime import date
    rd = date.fromisoformat(ref["capture_date"])
    near = min(rows, key=lambda r: abs((date.fromisoformat(r["date"]) - rd).days)) if rows else None
    if not near:
        return {}
    import shapely  # noqa: F401
    ann = json.loads((DATA / "yard_annotations.geojson").read_text())
    from shapely.geometry import shape
    from twin.geo import geom_to_utm
    area = {f["properties"]["zone_id"]: geom_to_utm(shape(f["geometry"])).area for f in ann["features"] if f["properties"]["kind"] == "parking_zone"}
    xs, ys = [], []
    for z, cars in ref.get("per_zone", {}).items():
        if z in near["zones"] and area.get(z, 0) > 1500:
            xs.append(near["zones"][z])
            ys.append(cars / area[z] * 1000)                 # cars per 1000 m²
    if len(xs) < 5:
        return dict(n=len(xs), note="too few zones to calibrate")
    xs, ys = np.array(xs), np.array(ys)
    A = np.c_[xs, np.ones_like(xs)]
    coef, *_ = np.linalg.lstsq(A, ys, rcond=None)
    pred = A @ coef
    r2 = 1 - ((ys - pred) ** 2).sum() / ((ys - ys.mean()) ** 2).sum()
    return dict(s2_date=near["date"], esri_date=ref["capture_date"], days_apart=abs((date.fromisoformat(near["date"]) - rd).days),
                n_zones=len(xs), r2=round(float(r2), 3), slope=round(float(coef[0]), 4),
                trusted_as_trend=bool(r2 >= 0.4))


def plot(res):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    r = [x for x in res["rows"] if x["yard"] is not None]
    if not r:
        return
    fig, ax = plt.subplots(figsize=(10, 3.2), dpi=120)
    ax.plot([x["date"] for x in r], [x["yard"] for x in r], "o-")
    c = res.get("calibration", {})
    ax.set_title(f"Sentinel-2 yard fill index (10 m; calibration R² = {c.get('r2', 'n/a')} vs Esri cars per zone)")
    ax.tick_params(axis="x", rotation=60, labelsize=7)
    ax.grid(alpha=.3)
    fig.tight_layout()
    (DATA / "inspection" / "crops").mkdir(parents=True, exist_ok=True)
    fig.savefig(DATA / "inspection" / "crops" / "s2_fill_timeline.png")


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
