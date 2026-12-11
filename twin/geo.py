"""Coordinate systems shared by every layer.

- WGS84 lon/lat (storage, API, Leaflet)
- UTM 44N, EPSG:32644 (metric work: graph, allocation, simulation)
- local ENU at the seed point (3D view): x east, y north, z up, metres. Exact (via ECEF), so a
  lat/lon -> ENU -> lat/lon round trip is well below 1 cm.
"""
from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

import numpy as np
import yaml
from pyproj import Transformer

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


@lru_cache(maxsize=1)
def config() -> dict:
    with open(ROOT / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


@lru_cache(maxsize=1)
def _to_utm():
    return Transformer.from_crs(4326, config()["site"]["utm_epsg"], always_xy=True)


@lru_cache(maxsize=1)
def _from_utm():
    return Transformer.from_crs(config()["site"]["utm_epsg"], 4326, always_xy=True)


def ll_to_utm(lon, lat):
    return _to_utm().transform(lon, lat)


def utm_to_ll(x, y):
    return _from_utm().transform(x, y)


def geom_to_utm(g):
    import shapely
    return shapely.transform(g, lambda xy: np.column_stack(_to_utm().transform(xy[:, 0], xy[:, 1])))


def geom_to_ll(g):
    import shapely
    return shapely.transform(g, lambda xy: np.column_stack(_from_utm().transform(xy[:, 0], xy[:, 1])))


# ----------------------------------------------------------------------------- ENU
_A = 6378137.0
_F = 1 / 298.257223563
_E2 = _F * (2 - _F)


def _ecef(lon, lat, h=0.0):
    lon, lat = np.radians(lon), np.radians(lat)
    n = _A / np.sqrt(1 - _E2 * np.sin(lat) ** 2)
    return ((n + h) * np.cos(lat) * np.cos(lon), (n + h) * np.cos(lat) * np.sin(lon), (n * (1 - _E2) + h) * np.sin(lat))


class ENU:
    """Local east-north-up frame at (lon0, lat0, h0)."""

    def __init__(self, lon0: float, lat0: float, h0: float = 0.0):
        self.lon0, self.lat0, self.h0 = lon0, lat0, h0
        self.o = np.array(_ecef(lon0, lat0, h0))
        lo, la = math.radians(lon0), math.radians(lat0)
        self.R = np.array([[-math.sin(lo), math.cos(lo), 0],
                           [-math.sin(la) * math.cos(lo), -math.sin(la) * math.sin(lo), math.cos(la)],
                           [math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la)]])

    @classmethod
    def default(cls) -> "ENU":
        p = DATA / "3d" / "scene_origin.json"
        if p.exists():
            o = json.loads(p.read_text())
            return cls(o["lon0"], o["lat0"], o.get("h0", 0.0))
        s = config()["site"]
        return cls(s["seed_lon"], s["seed_lat"], 0.0)

    def forward(self, lon, lat, h=0.0):
        p = np.array(_ecef(np.asarray(lon, float), np.asarray(lat, float), np.asarray(h, float)))
        d = p - self.o.reshape(3, *([1] * (p.ndim - 1)))
        e = np.tensordot(self.R, d, axes=1)
        return e[0], e[1], e[2]

    def inverse(self, x, y, z=0.0):
        x, y, z = (np.asarray(v, float) for v in (x, y, z))
        d = np.tensordot(self.R.T, np.array(np.broadcast_arrays(x, y, z)), axes=1)
        X, Y, Z = d[0] + self.o[0], d[1] + self.o[1], d[2] + self.o[2]
        lon = np.degrees(np.arctan2(Y, X))
        p = np.hypot(X, Y)
        lat = np.arctan2(Z, p * (1 - _E2))
        for _ in range(6):                                  # Bowring-style iteration, converges to < 1e-12 rad
            n = _A / np.sqrt(1 - _E2 * np.sin(lat) ** 2)
            h = p / np.cos(lat) - n
            lat = np.arctan2(Z, p * (1 - _E2 * n / (n + h)))
        n = _A / np.sqrt(1 - _E2 * np.sin(lat) ** 2)
        h = p / np.cos(lat) - n
        return lon, np.degrees(lat), h

    def as_dict(self) -> dict:
        return dict(lon0=self.lon0, lat0=self.lat0, h0=self.h0, frame="ENU", axes="x east, y north, z up (m)",
                    ecef_origin=self.o.tolist(), rotation_ecef_to_enu=self.R.tolist())


def heading_from_vec(dx: float, dy: float) -> float:
    """Compass bearing (deg, 0 = north, clockwise) of a planar vector (x east, y north)."""
    return math.degrees(math.atan2(dx, dy)) % 360.0
