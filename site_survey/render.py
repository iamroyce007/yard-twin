"""Render GeoJSON layers over the mosaic for QA images.

Usage (python): render(out_path, layers=[(geojson_path_or_fc, style_fn)], crop=(lon0,lat0,lon1,lat1), scale=1)
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image, ImageDraw, ImageFont
from pyproj import Transformer

from .common import DATA, config

_t3857 = Transformer.from_crs(4326, 3857, always_xy=True)


class Canvas:
    def __init__(self, z: int | None = None, crop=None, scale: float = 1.0, dim: float = 1.0):
        z = z or config()["site"]["zoom"]
        with rasterio.open(DATA / "imagery" / f"site_z{z}.tif") as src:
            img = src.read().transpose(1, 2, 0)
            self.inv = ~src.transform
        self.off = (0, 0)
        if crop:
            c0, r0 = self.inv * _t3857.transform(crop[0], crop[3])
            c1, r1 = self.inv * _t3857.transform(crop[2], crop[1])
            c0, r0, c1, r1 = map(int, (max(c0, 0), max(r0, 0), c1, r1))
            img = img[r0:r1, c0:c1]
            self.off = (c0, r0)
        im = Image.fromarray((img * dim).astype(np.uint8))
        self.scale = scale
        if scale != 1:
            im = im.resize((int(im.width * scale), int(im.height * scale)), Image.LANCZOS)
        self.im = im.convert("RGBA")
        self.ov = Image.new("RGBA", self.im.size, (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.ov)
        try:
            self.font = ImageFont.truetype("DejaVuSans-Bold.ttf", max(12, int(14 * max(scale, 1))))
        except OSError:
            self.font = ImageFont.load_default()

    def px(self, lon, lat):
        c, r = self.inv * _t3857.transform(lon, lat)
        return ((c - self.off[0]) * self.scale, (r - self.off[1]) * self.scale)

    def geom(self, g: dict, outline=None, fill=None, width=2, radius=2):
        t = g["type"]
        if t == "Point":
            x, y = self.px(*g["coordinates"][:2])
            self.d.ellipse([x - radius, y - radius, x + radius, y + radius], fill=fill or outline, outline=outline)
        elif t in ("LineString",):
            self.d.line([self.px(*p[:2]) for p in g["coordinates"]], fill=outline, width=width)
        elif t == "MultiLineString":
            for ls in g["coordinates"]:
                self.d.line([self.px(*p[:2]) for p in ls], fill=outline, width=width)
        elif t == "Polygon":
            self.d.polygon([self.px(*p[:2]) for p in g["coordinates"][0]], outline=outline, fill=fill, width=width)
        elif t == "MultiPolygon":
            for poly in g["coordinates"]:
                self.d.polygon([self.px(*p[:2]) for p in poly[0]], outline=outline, fill=fill, width=width)

    def text(self, lon, lat, s, fill=(255, 255, 255, 255)):
        x, y = self.px(lon, lat)
        self.d.text((x, y), s, fill=fill, font=self.font, stroke_width=2, stroke_fill=(0, 0, 0, 255))

    def legend(self, items: list[tuple[str, tuple]]):
        y = 10
        for label, col in items:
            self.d.rectangle([10, y, 28, y + 16], fill=col, outline=(0, 0, 0, 255))
            self.d.text((34, y), label, fill=(255, 255, 255, 255), font=self.font, stroke_width=2,
                        stroke_fill=(0, 0, 0, 255))
            y += 24

    def save(self, path: Path, quality=88):
        Image.alpha_composite(self.im, self.ov).convert("RGB").save(path, quality=quality)


def load(p) -> dict:
    return json.loads(Path(p).read_text()) if not isinstance(p, dict) else p
