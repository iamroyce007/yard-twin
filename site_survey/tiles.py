"""Download Esri World Imagery XYZ tiles for a bbox (cached) and stitch a georeferenced GeoTIFF.

Imagery: Esri World Imagery (Esri, Maxar, Earthstar Geographics and the GIS user community).
Used for internal prototyping only; see README for terms.

The mosaic is in EPSG:3857 and aligned to the global XYZ pixel grid at the chosen zoom,
so pixel (col,row) of the mosaic == global pixel (col + px0, row + py0).

Usage: python -m site_survey.tiles [--box-m 2000]
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import rasterio
import requests
from PIL import Image
from rasterio.transform import from_origin

from .common import DATA, TILE, bbox_around, config, lonlat_to_global_px

ORIGIN_3857 = 20037508.342789244
TILE_DIR = DATA / "imagery" / "tiles"
# Esri serves a 2521-byte "Map data not yet available" JPEG where it has no coverage.
PLACEHOLDER_MD5 = {"f27d9de7f80c13501f470595e327aa6d"}


def is_placeholder(b: bytes) -> bool:
    return hashlib.md5(b).hexdigest() in PLACEHOLDER_MD5
_session = requests.Session()
_session.headers["User-Agent"] = "yard-twin-prototype/0.1"


def tile_range(b: dict, z: int):
    x0, y0 = lonlat_to_global_px(b["west"], b["north"], z)
    x1, y1 = lonlat_to_global_px(b["east"], b["south"], z)
    return int(x0 // TILE), int(y0 // TILE), int(x1 // TILE), int(y1 // TILE)


def fetch_tile(z: int, x: int, y: int, delay: float) -> Path | None:
    p = TILE_DIR / str(z) / str(x) / f"{y}.jpg"
    if p.exists() and p.stat().st_size > 0:
        return None if is_placeholder(p.read_bytes()) else p
    p.parent.mkdir(parents=True, exist_ok=True)
    url = config()["site"]["tile_url"].format(z=z, x=x, y=y)
    for attempt in range(5):
        try:
            r = _session.get(url, timeout=30)
            if r.status_code == 200 and r.content:
                p.write_bytes(r.content)
                time.sleep(delay)
                return None if is_placeholder(r.content) else p
            if r.status_code in (404,):
                return None
        except requests.RequestException:
            pass
        time.sleep(1.5 * 2**attempt)
    return None


def build_mosaic(b: dict, z: int, out: Path) -> dict:
    cfg = config()["site"]
    tx0, ty0, tx1, ty1 = tile_range(b, z)
    jobs = [(x, y) for x in range(tx0, tx1 + 1) for y in range(ty0, ty1 + 1)]
    cached = sum((TILE_DIR / str(z) / str(x) / f"{y}.jpg").exists() for x, y in jobs)
    print(f"[tiles] z{z} x{tx0}-{tx1} y{ty0}-{ty1}: {len(jobs)} tiles ({cached} cached)")
    with ThreadPoolExecutor(cfg["tile_threads"]) as ex:
        paths = list(ex.map(lambda j: fetch_tile(z, j[0], j[1], cfg["tile_delay_s"]), jobs))
    missing = sum(p is None for p in paths)
    W, H = (tx1 - tx0 + 1) * TILE, (ty1 - ty0 + 1) * TILE
    img = np.zeros((3, H, W), dtype=np.uint8)
    for (x, y), p in zip(jobs, paths):
        if p is None:
            continue
        a = np.asarray(Image.open(io.BytesIO(p.read_bytes())).convert("RGB"))
        r0, c0 = (y - ty0) * TILE, (x - tx0) * TILE
        img[:, r0:r0 + TILE, c0:c0 + TILE] = a.transpose(2, 0, 1)
    res = 2 * ORIGIN_3857 / (TILE * 2**z)
    transform = from_origin(-ORIGIN_3857 + tx0 * TILE * res, ORIGIN_3857 - ty0 * TILE * res, res, res)
    out.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(out, "w", driver="GTiff", width=W, height=H, count=3, dtype="uint8",
                       crs="EPSG:3857", transform=transform, compress="JPEG", tiled=True,
                       photometric="YCBCR") as dst:
        dst.write(img)
    meta = dict(bbox=b, zoom=z, px0=tx0 * TILE, py0=ty0 * TILE, width=W, height=H,
                tiles=len(jobs), missing=missing, res_3857=res,
                source="Esri World Imagery", fetched=time.strftime("%Y-%m-%d"))
    out.with_suffix(".json").write_text(json.dumps(meta, indent=2))
    print(f"[tiles] wrote {out} {W}x{H}px, missing/placeholder tiles: {missing}")
    if missing > 0.5 * len(jobs):
        raise RuntimeError(f"z{z}: {missing}/{len(jobs)} tiles have no imagery; try a lower zoom")
    return meta


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--box-m", type=float, default=None)
    ap.add_argument("--zoom", type=int, default=None)
    a = ap.parse_args()
    s = config()["site"]
    z = a.zoom or s["zoom"]
    b = bbox_around(s["seed_lat"], s["seed_lon"], a.box_m or s["box_m"])
    build_mosaic(b, z, DATA / "imagery" / f"site_z{z}.tif")


if __name__ == "__main__":
    main()
