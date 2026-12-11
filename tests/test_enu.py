"""ENU frame: round trip lon/lat -> ENU -> lon/lat within 1 cm across the yard; axes and scale."""
import numpy as np

from twin.geo import ENU


def _metres(lon1, lat1, lon2, lat2):
    from pyproj import Geod
    return Geod(ellps="WGS84").inv(lon1, lat1, lon2, lat2)[2]


def test_round_trip_under_1cm():
    e = ENU(79.9409116, 12.8330636, 54.5)
    rng = np.random.default_rng(1)
    lon = 79.9409116 + rng.uniform(-0.01, 0.01, 2000)          # ~±1 km
    lat = 12.8330636 + rng.uniform(-0.01, 0.01, 2000)
    h = rng.uniform(-10, 30, 2000)
    x, y, z = e.forward(lon, lat, h)
    lon2, lat2, h2 = e.inverse(x, y, z)
    err = np.array(_metres(lon, lat, lon2, lat2))
    assert err.max() < 0.01
    assert np.abs(h2 - h).max() < 0.01


def test_axes_and_scale():
    e = ENU(80.0, 13.0, 0.0)
    x, y, _ = e.forward(80.001, 13.0)
    assert x > 0 and abs(y) < 0.05                           # east is +x
    assert abs(x - _metres(80.0, 13.0, 80.001, 13.0)) < 0.01
    x, y, _ = e.forward(80.0, 13.001)
    assert y > 0 and abs(x) < 1e-6                           # north is +y
    assert abs(y - _metres(80.0, 13.0, 80.0, 13.001)) < 0.01


def test_default_origin_matches_scene_origin():
    import json
    from twin.geo import DATA
    p = DATA / "3d" / "scene_origin.json"
    e = ENU.default()
    if p.exists():
        o = json.loads(p.read_text())
        assert (e.lon0, e.lat0) == (o["lon0"], o["lat0"])
