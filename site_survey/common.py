"""Shared helpers: config loading, paths, projections, bbox maths."""
from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

import yaml
from pyproj import Transformer

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


@lru_cache(maxsize=1)
def config() -> dict:
    with open(ROOT / "config.yaml") as f:
        return yaml.safe_load(f)


@lru_cache(maxsize=4)
def to_utm(epsg: int | None = None) -> Transformer:
    epsg = epsg or config()["site"]["utm_epsg"]
    return Transformer.from_crs(4326, epsg, always_xy=True)


@lru_cache(maxsize=4)
def from_utm(epsg: int | None = None) -> Transformer:
    epsg = epsg or config()["site"]["utm_epsg"]
    return Transformer.from_crs(epsg, 4326, always_xy=True)


def bbox_around(lat: float, lon: float, box_m: float) -> dict:
    """Square bbox (metres) around a point -> dict(west,south,east,north) in degrees."""
    half = box_m / 2
    dlat = half / 111_320.0
    dlon = half / (111_320.0 * math.cos(math.radians(lat)))
    return dict(west=lon - dlon, south=lat - dlat, east=lon + dlon, north=lat + dlat)


def grow_bbox(b: dict, sides: set[str], grow_m: float) -> dict:
    lat = (b["south"] + b["north"]) / 2
    dlat = grow_m / 111_320.0
    dlon = grow_m / (111_320.0 * math.cos(math.radians(lat)))
    b = dict(b)
    if "west" in sides:
        b["west"] -= dlon
    if "east" in sides:
        b["east"] += dlon
    if "south" in sides:
        b["south"] -= dlat
    if "north" in sides:
        b["north"] += dlat
    return b


# --- XYZ (slippy map) maths --------------------------------------------------
TILE = 256


def lonlat_to_global_px(lon: float, lat: float, z: int) -> tuple[float, float]:
    n = TILE * 2**z
    x = (lon + 180.0) / 360.0 * n
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


def global_px_to_lonlat(x: float, y: float, z: int) -> tuple[float, float]:
    n = TILE * 2**z
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lon, lat


def ground_res_m(lat: float, z: int) -> float:
    return 156543.03392804097 * math.cos(math.radians(lat)) / 2**z
