"""Terrain from the Copernicus GLO-30 DEM (free, AWS open data, no key).

Only the window around the yard is read from the cloud-optimised GeoTIFF and cached in
data/3d/dem_crop.tif. GLO-30 is a 30 m DSM (heights of roofs and trees are included, vertical error
~2-4 m), so it is used for gentle ground relief only; the yard surface itself is near-flat. If the
download fails the terrain is flat and the manifest says so.
"""
from __future__ import annotations

import json
import math

import numpy as np

from twin.geo import DATA

URL = ("https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N{lat:02d}_00_E{lon:03d}_00_DEM/"
       "Copernicus_DSM_COG_10_N{lat:02d}_00_E{lon:03d}_00_DEM.tif")
CROP = DATA / "3d" / "dem_crop.tif"


def fetch(bounds_ll: tuple, margin_deg: float = 0.004) -> dict:
    """bounds_ll = (minlon, minlat, maxlon, maxlat). Returns info dict; writes CROP."""
    import rasterio
    import rasterio.transform
    from rasterio.windows import from_bounds
    if CROP.exists():
        return dict(source="Copernicus GLO-30 (cached)", path=str(CROP.relative_to(DATA.parent)), ok=True)
    minx, miny, maxx, maxy = bounds_ll
    url = URL.format(lat=int(math.floor(miny)), lon=int(math.floor(minx)))
    try:
        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_TIMEOUT="30"):
            with rasterio.open("/vsicurl/" + url) as src:
                w = from_bounds(minx - margin_deg, miny - margin_deg, maxx + margin_deg, maxy + margin_deg, src.transform)
                w = w.round_offsets().round_lengths()
                a = src.read(1, window=w)
                prof = src.profile.copy()
                prof.update(width=a.shape[1], height=a.shape[0], transform=src.window_transform(w), driver="GTiff",
                            tiled=False, compress="deflate")
                prof.pop("blockxsize", None)
                prof.pop("blockysize", None)
        CROP.parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(CROP, "w", **prof) as dst:
            dst.write(a, 1)
        return dict(source="Copernicus GLO-30", url=url, ok=True)
    except Exception as e:  # noqa: BLE001
        return dict(source="flat (DEM download failed)", error=repr(e)[:200], ok=False)


def grid(enu, extent: tuple, n: int = 65) -> dict:
    """Heights (m, relative to the origin height) on an n x n grid over the ENU extent (x0, y0, x1, y1)."""
    x0, y0, x1, y1 = extent
    xs = np.linspace(x0, x1, n)
    ys = np.linspace(y0, y1, n)
    X, Y = np.meshgrid(xs, ys)
    if not CROP.exists():
        return dict(n=n, extent=extent, z=np.zeros((n, n)).round(2).tolist(), flat=True)
    import rasterio
    import rasterio.transform
    lon, lat, _ = enu.inverse(X.ravel(), Y.ravel(), 0.0)
    with rasterio.open(CROP) as src:
        a = src.read(1).astype(float)
        r, c = rasterio.transform.rowcol(src.transform, lon, lat)
    r = np.clip(np.array(r), 0, a.shape[0] - 1)
    c = np.clip(np.array(c), 0, a.shape[1] - 1)
    z = a[r, c].reshape(n, n)
    # DSM includes roofs/trees: a light median keeps the ground trend, then heights are made relative
    from scipy.ndimage import median_filter
    z = median_filter(z, size=5)
    return dict(n=n, extent=list(extent), z=(z - enu.h0).round(2).tolist(), flat=False,
                h_range=[round(float(z.min()), 1), round(float(z.max()), 1)])


def origin_height(lon: float, lat: float) -> float | None:
    if not CROP.exists():
        return None
    import rasterio
    import rasterio.transform
    with rasterio.open(CROP) as src:
        return float(next(src.sample([(lon, lat)]))[0])


def save(g: dict):
    (DATA / "3d" / "terrain.json").write_text(json.dumps(g))
