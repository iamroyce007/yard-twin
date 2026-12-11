"""Scene origin and the local ENU frame used by everything 3D.

One origin per site, written once to data/3d/scene_origin.json: the yard-boundary centroid, height
from the DEM. All 3D coordinates (geometry, snapshots, live positions from the API) are metres east
(x), north (y) and up (z) of it. The transform is exact (WGS84 -> ECEF -> ENU, twin.geo.ENU); the
round trip is tested to < 1 cm (tests/test_enu.py).
"""
from __future__ import annotations

import json

from shapely.geometry import shape

from twin.geo import DATA, ENU

ORIGIN = DATA / "3d" / "scene_origin.json"


def boundary_ll():
    fc = json.loads((DATA / "yard_annotations.geojson").read_text())
    return shape(next(f for f in fc["features"] if f["properties"]["kind"] == "yard_boundary")["geometry"])


def write_origin(h0: float = 0.0) -> ENU:
    c = boundary_ll().centroid
    e = ENU(round(c.x, 7), round(c.y, 7), round(float(h0), 2))
    ORIGIN.parent.mkdir(parents=True, exist_ok=True)
    ORIGIN.write_text(json.dumps(dict(lon0=e.lon0, lat0=e.lat0, h0=e.h0, frame="ENU (x east, y north, z up), metres",
                                      ellipsoid="WGS84", source="yard boundary centroid; h0 = DEM height (EGM2008)")))
    return e


def origin() -> ENU:
    return ENU.default()


def to_enu(e: ENU, geom):
    """Shapely geometry lon/lat -> ENU x, y (2D)."""
    from shapely.ops import transform

    def f(x, y, z=None):
        a, b, _ = e.forward(x, y)
        return a, b
    return transform(f, geom)
