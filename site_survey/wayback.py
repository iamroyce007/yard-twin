"""Esri World Imagery Wayback: find every distinct historical version of the yard and stitch each.

1. For every Wayback release (~200 since 2014), fetch the same 4 test tiles inside the yard (z18) and
   group releases whose tiles are byte-identical -> distinct image versions.
2. For each distinct version: capture date / source resolution / accuracy from the release's metadata
   service, a z19-z21 coverage probe, and a stitched mosaic of the yard (+ margin):
     data/imagery/wayback/v{k}_{date}_z18.tif   EPSG:3857, aligned to the XYZ grid (detector input)
     data/imagery/wayback/v{k}_{date}_utm.tif   EPSG:32644 with overviews (spec 1.3)
3. data/imagery/wayback/versions.json lists everything.

Imagery: Esri World Imagery Wayback (Esri, Maxar, Earthstar Geographics and the GIS user community).
Internal prototyping only; see docs/IMAGERY.md.

Usage: python -m site_survey.wayback [--refresh]
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import rasterio
import requests
from PIL import Image
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.warp import calculate_default_transform, reproject
from shapely.geometry import shape

from .common import DATA, TILE, config, lonlat_to_global_px

WB = DATA / "imagery" / "wayback"
CFG_URL = "https://s3-us-west-2.amazonaws.com/config.maptiles.arcgis.com/waybackconfig.json"
TILE_URL = ("https://wayback.maptiles.arcgis.com/arcgis/rest/services/World_Imagery/WMTS/1.0.0/"
            "default028mm/MapServer/tile/{rid}/{z}/{y}/{x}")
ORIGIN_3857 = 20037508.342789244
TEST_PTS = [(79.9445, 12.8315), (79.9395, 12.8350), (79.9430, 12.8330), (79.9440, 12.8370)]
_s = requests.Session()
_s.headers["User-Agent"] = "yard-twin-prototype/0.1"


def _get(url: str, tries: int = 4) -> bytes | None:
    for k in range(tries):
        try:
            r = _s.get(url, timeout=30)
            if r.status_code == 200:
                return r.content
            if r.status_code == 404:
                return None
        except requests.RequestException:
            pass
        time.sleep(1.5 * 2**k)
    return None


def tile(rid: str, z: int, x: int, y: int) -> bytes | None:
    p = WB / "tiles" / rid / str(z) / str(x) / f"{y}.jpg"
    if p.exists():
        return p.read_bytes()
    b = _get(TILE_URL.format(rid=rid, z=z, x=x, y=y))
    if b is not None:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b)
        time.sleep(config()["site"]["tile_delay_s"])
    return b


def is_blank(b: bytes | None) -> bool:
    return b is None or len(b) < 1000          # Wayback returns a 196-byte empty tile where it has no data


def releases() -> list[dict]:
    p = WB / "waybackconfig.json"
    if not p.exists():
        WB.mkdir(parents=True, exist_ok=True)
        p.write_bytes(_get(CFG_URL))
    cfg = json.loads(p.read_text())
    out = [dict(rid=k, title=v["itemTitle"], release=v["itemTitle"].split("Wayback ")[-1].rstrip(")"),
                metadata_url=v.get("metadataLayerUrl")) for k, v in cfg.items()]
    return sorted(out, key=lambda r: r["release"])


def test_tiles(z: int) -> list[tuple[int, int]]:
    return [tuple(int(v // TILE) for v in lonlat_to_global_px(lo, la, z)) for lo, la in TEST_PTS]


def metadata(url: str, lon: float, lat: float) -> dict:
    """Capture date etc. at a point from the release's metadata service (finest layer that answers)."""
    if not url:
        return {}
    js = _get(url + "?f=json")
    if not js:
        return {}
    layers = json.loads(js).get("layers", [])
    for lyr in layers:          # finest resolution first
        q = (f"{url}/{lyr['id']}/query?f=json&geometry={lon},{lat}&geometryType=esriGeometryPoint&inSR=4326"
             "&spatialRel=esriSpatialRelIntersects&outFields=*&returnGeometry=false")
        r = _get(q)
        if not r:
            continue
        feats = json.loads(r).get("features", [])
        if feats:
            a = feats[0]["attributes"]
            d = a.get("SRC_DATE2") or a.get("SRC_DATE")
            if isinstance(d, (int, float)) and d > 1e10:
                d = time.strftime("%Y-%m-%d", time.gmtime(d / 1000))
            elif isinstance(d, (int, float)):
                s = str(int(d))
                d = f"{s[:4]}-{s[4:6]}-{s[6:8]}"
            return dict(capture_date=d, src_res_m=a.get("SRC_RES"), src_acc_m=a.get("SRC_ACC"),
                        provider=a.get("NICE_DESC") or a.get("SRC_DESC"), layer=lyr["name"])
    return {}


def yard_bbox(margin_m: float = 200) -> dict:
    fc = json.loads((DATA / "yard_annotations.geojson").read_text())
    b = [shape(f["geometry"]) for f in fc["features"] if f["properties"]["kind"] == "yard_boundary"][0].bounds
    dlat = margin_m / 111_320
    dlon = margin_m / (111_320 * np.cos(np.radians((b[1] + b[3]) / 2)))
    return dict(west=b[0] - dlon, south=b[1] - dlat, east=b[2] + dlon, north=b[3] + dlat)


def mosaic(rid: str, bb: dict, z: int, out: Path) -> dict:
    x0, y0 = lonlat_to_global_px(bb["west"], bb["north"], z)
    x1, y1 = lonlat_to_global_px(bb["east"], bb["south"], z)
    tx0, ty0, tx1, ty1 = int(x0 // TILE), int(y0 // TILE), int(x1 // TILE), int(y1 // TILE)
    jobs = [(x, y) for x in range(tx0, tx1 + 1) for y in range(ty0, ty1 + 1)]
    with ThreadPoolExecutor(config()["site"]["tile_threads"]) as ex:
        blobs = list(ex.map(lambda j: tile(rid, z, *j), jobs))
    W, H = (tx1 - tx0 + 1) * TILE, (ty1 - ty0 + 1) * TILE
    img = np.zeros((3, H, W), np.uint8)
    blank = 0
    for (x, y), b in zip(jobs, blobs):
        if is_blank(b):
            blank += 1
            continue
        a = np.asarray(Image.open(io.BytesIO(b)).convert("RGB"))
        img[:, (y - ty0) * TILE:(y - ty0 + 1) * TILE, (x - tx0) * TILE:(x - tx0 + 1) * TILE] = a.transpose(2, 0, 1)
    res = 2 * ORIGIN_3857 / (TILE * 2**z)
    tr = from_origin(-ORIGIN_3857 + tx0 * TILE * res, ORIGIN_3857 - ty0 * TILE * res, res, res)
    prof = dict(driver="GTiff", width=W, height=H, count=3, dtype="uint8", crs="EPSG:3857", transform=tr,
                compress="deflate", tiled=True)
    with rasterio.open(out, "w", **prof) as dst:
        dst.write(img)
    meta = dict(bbox=bb, zoom=z, px0=tx0 * TILE, py0=ty0 * TILE, width=W, height=H, tiles=len(jobs),
                missing=blank, res_3857=res)
    out.with_suffix(".json").write_text(json.dumps(meta, indent=2))
    # UTM copy with overviews
    utm = out.with_name(out.name.replace(f"_z{z}.tif", "_utm.tif"))
    dst_crs = f"EPSG:{config()['site']['utm_epsg']}"
    with rasterio.open(out) as src:
        t2, w2, h2 = calculate_default_transform(src.crs, dst_crs, W, H, *src.bounds)
        p2 = dict(src.profile, crs=dst_crs, transform=t2, width=w2, height=h2)
        with rasterio.open(utm, "w", **p2) as d2:
            for i in range(1, 4):
                reproject(rasterio.band(src, i), rasterio.band(d2, i), resampling=Resampling.bilinear)
            d2.build_overviews([2, 4, 8], Resampling.average)
    return meta


def run(refresh: bool = False) -> list[dict]:
    WB.mkdir(parents=True, exist_ok=True)
    rel = releases()
    tz = test_tiles(18)

    def sig(r):
        return hashlib.md5(b"".join((tile(r["rid"], 18, x, y) or b"") for x, y in tz)).hexdigest()

    with ThreadPoolExecutor(8) as ex:
        sigs = list(ex.map(sig, rel))
    groups: dict[str, list[dict]] = {}
    for r, s in zip(rel, sigs):
        groups.setdefault(s, []).append(r)
    versions = []
    bb = yard_bbox()
    clon, clat = config()["site"]["seed_lon"], config()["site"]["seed_lat"]
    for k, (s, rs) in enumerate(sorted(groups.items(), key=lambda kv: kv[1][0]["release"])):
        first, last = rs[0], rs[-1]
        md = metadata(last["metadata_url"], clon, clat)
        cover = {}
        for z in (19, 20, 21):
            cover[z] = sum(not is_blank(tile(last["rid"], z, x, y)) for x, y in test_tiles(z))
        date = (md.get("capture_date") or first["release"]).replace("/", "-")
        name = f"v{k + 1}_{date}"
        out = WB / f"{name}_z18.tif"
        if refresh or not out.exists():
            print(f"[wayback] {name}: releases {first['release']}..{last['release']} -> mosaic")
            m = mosaic(last["rid"], bb, 18, out)
        else:
            m = json.loads(out.with_suffix(".json").read_text())
        versions.append(dict(version=k + 1, name=name, rid=last["rid"], releases=len(rs),
                             first_release=first["release"], last_release=last["release"],
                             metadata=md, coverage_z19_z21_test_tiles=cover, mosaic=out.name,
                             mosaic_utm=out.name.replace("_z18.tif", "_utm.tif"),
                             tiles=m["tiles"], blank_tiles=m["missing"]))
    (WB / "versions.json").write_text(json.dumps(versions, indent=2))
    for v in versions:
        print(f"[wayback] v{v['version']}: capture {v['metadata'].get('capture_date')} "
              f"res {v['metadata'].get('src_res_m')} m, releases {v['first_release']}..{v['last_release']} "
              f"z19+ tiles {v['coverage_z19_z21_test_tiles']}")
    return versions


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    run(ap.parse_args().refresh)


if __name__ == "__main__":
    main()
