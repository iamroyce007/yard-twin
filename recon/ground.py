"""Ground texture: the imagery mosaic resampled onto the ENU grid (north-up, x east), so the viewer
can drape it on a plane with no geodesy. Each output pixel is mapped ENU -> lon/lat -> mosaic pixel
(bilinear). Source: data/imagery/site_z18.tif (EPSG:3857), or a drone orthophoto when one exists
(data/drone/odm_orthophoto.tif, level L2).
"""
from __future__ import annotations

import numpy as np
from PIL import Image
from pyproj import Transformer
from scipy.ndimage import map_coordinates

from twin.geo import DATA


def build(enu, extent: tuple, max_px: int = 4096, src_path=None) -> dict:
    import rasterio
    src_path = src_path or DATA / "imagery" / "site_z18.tif"
    x0, y0, x1, y1 = extent
    W, H = x1 - x0, y1 - y0
    scale = max(W, H) / max_px
    scale = max(scale, 0.3)
    nx, ny = int(round(W / scale)), int(round(H / scale))
    xs = x0 + (np.arange(nx) + 0.5) * scale
    ys = y1 - (np.arange(ny) + 0.5) * scale                   # row 0 = north
    out = np.zeros((ny, nx, 3), np.uint8)
    with rasterio.open(src_path) as src:
        img = src.read([1, 2, 3]).astype(np.float32)
        t = Transformer.from_crs(4326, src.crs, always_xy=True)
        inv = ~src.transform
        step = 512
        for r0 in range(0, ny, step):
            Y, X = np.meshgrid(ys[r0:r0 + step], xs, indexing="ij")
            lon, lat, _ = enu.inverse(X.ravel(), Y.ravel(), 0.0)
            mx, my = t.transform(lon, lat)
            col, row = inv * (np.asarray(mx), np.asarray(my))
            for b in range(3):
                v = map_coordinates(img[b], [np.asarray(row) - 0.5, np.asarray(col) - 0.5], order=1, mode="nearest")
                out[r0:r0 + step, :, b] = np.clip(v, 0, 255).reshape(Y.shape).astype(np.uint8)
    p = DATA / "3d" / "ground.jpg"
    Image.fromarray(out).save(p, quality=88)
    return dict(path="ground.jpg", extent=list(extent), px=[nx, ny], m_per_px=round(scale, 3),
                source=str(src_path.relative_to(DATA.parent)).replace("\\", "/"))
