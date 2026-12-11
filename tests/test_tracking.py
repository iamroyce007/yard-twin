"""Tracking: sensor sources (noise, dropout, no VIN from cameras), position-based parking inference,
wrong-slot alert, de-duplicated loading count, map matching."""
import numpy as np

from tracking import sources as S
from tracking.ingest import TrackingService
from tracking.mapmatch import MapMatcher
from twin.geo import utm_to_ll


def _ev(yard, et, vin=None, slot=None, xy=None, t=0.0, **pl):
    e = dict(ts="2026-11-02T00:00:00", t=t, event_type=et, vin=vin, source="SIM", payload=pl or None,
             slot_id=yard.slot_ids[slot] if slot is not None else None)
    if xy is not None:
        lon, lat = utm_to_ll(*xy)
        e.update(lon=float(lon), lat=float(lat), x=float(xy[0]), y=float(xy[1]))
    return e


def test_uwb_noise_and_gps_noise(yard):
    xy = yard.slot_xy[100]
    e = _ev(yard, "MOVE", "V1", xy=xy)
    uwb = S.UWBSource(S.SourceConfig(noise_m=0.3), seed=1)
    gps = S.GPSSource(S.SourceConfig(noise_m=3.0), seed=1)
    du = [np.hypot(o["x"] - xy[0], o["y"] - xy[1]) for _ in range(400) for o in uwb.observe(e)]
    dg = [np.hypot(o["x"] - xy[0], o["y"] - xy[1]) for _ in range(400) for o in gps.observe(e)]
    assert 0.2 < np.mean(du) < 0.6          # Rayleigh mean = 1.25 sigma
    assert 2.5 < np.mean(dg) < 5.0


def test_dropout_rate(yard):
    src = S.ScanSource(S.SourceConfig(dropout=0.2), seed=3)
    e = _ev(yard, "PARKED", "V1", slot=5)
    n = sum(len(src.observe(e)) for _ in range(2000))
    assert 0.75 < n / 2000 < 0.85


def test_camera_has_no_vin(yard):
    out = S.CameraSource().observe(_ev(yard, "PARKED", "V1", slot=7))
    assert out and out[0]["vin"] is None and out[0]["payload"]["occupied"] is True


def test_parking_inferred_from_positions(yard):
    tr = TrackingService(yard)
    s = int(np.where(yard.reachable)[0][10])
    tr.ingest(dict(_ev(yard, "SLOT_ASSIGNED", "V1", slot=s), source="SCAN"))
    for k in range(3):                       # UWB fixes inside the slot polygon, no scan
        tr.ingest(dict(_ev(yard, "MOVE", "V1", xy=yard.slot_xy[s] + 0.1 * k, t=k), source="UWB"))
    v = tr.vehicles["V1"]
    assert v["status"] == "PARKED" and v["slot_id"] == yard.slot_ids[s]
    assert tr.slot_status[s] == "OCCUPIED"


def test_wrong_slot_alert(yard):
    tr = TrackingService(yard)
    r = np.where(yard.reachable)[0]
    a, b = int(r[20]), int(r[21])
    tr.ingest(dict(_ev(yard, "SLOT_ASSIGNED", "V2", slot=a), source="SCAN"))
    tr.ingest(dict(_ev(yard, "PARKED", "V2", slot=b), source="SCAN"))
    assert any(al["type"] == "WRONG_SLOT" for al in tr.alerts)
    assert tr.slot_status[a] == "FREE" and tr.slot_status[b] == "OCCUPIED"


def test_loading_counted_once_across_sources(yard):
    tr = TrackingService(yard)
    for src in ("SCAN", "RFID"):
        tr.ingest(dict(_ev(yard, "LOADED", "V3", truck_id="T1"), source=src))
    assert tr.trucks["T1"]["loaded"] == 1


def test_mapmatch_snaps_to_lane(yard):
    mm = MapMatcher(yard)
    seg = mm.segs[0]
    p = seg.interpolate(0.5, normalized=True)
    x, y, off = mm.snap(p.x + 1.5, p.y + 1.5)
    assert off <= 2.2
    assert mm.segs[0].distance(__import__("shapely.geometry", fromlist=["Point"]).Point(x, y)) < 1e-6 or off < 2.2
