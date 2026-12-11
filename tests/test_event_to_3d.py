"""Event -> 3D: an event posted to the API comes back from /events and over WS /live with local ENU
x, y equal to the ENU transform of its lon/lat (so the 3D viewer does no geodesy)."""
import json

import pytest
from fastapi.testclient import TestClient

from twin.geo import ENU


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import os
    os.environ["YARD_DB"] = str(tmp_path_factory.mktemp("db") / "yard.db")   # never touch a running server's DB
    import api.main as M
    M.config().setdefault("api", {})["autostart"] = False       # no running sim thread in tests
    with TestClient(M.app) as c:
        yield c


def test_event_round_trip_enu(client, yard):
    s = int(yard.reachable.nonzero()[0][0])
    lon, lat = float(yard.slot_ll[s, 0]), float(yard.slot_ll[s, 1])
    vin = "MEXTEST3D" + "00000001"
    # lifecycle events are always persisted (MOVE is thinned to 1 in 3 for the replay log)
    r = client.post("/events", json=dict(ts="2026-11-02T00:00:05", source="SCAN", vin=vin, lat=lat, lon=lon,
                                         event_type="VDS_ENTRY", payload=dict(body_type="SEDAN")))
    assert r.status_code == 200
    ev = client.get("/events", params=dict(types="VDS_ENTRY", limit=100000)).json()["events"]
    mine = [e for e in ev if e["vin"] == vin]
    assert mine, "event not persisted"
    x, y, _ = ENU.default().forward(lon, lat)
    assert abs(mine[-1]["x"] - x) < 0.01 and abs(mine[-1]["y"] - y) < 0.01


def test_ws_pos_has_enu(client, yard):
    s = int(yard.reachable.nonzero()[0][5])
    lon, lat = float(yard.slot_ll[s, 0]), float(yard.slot_ll[s, 1])
    vin = "MEXTEST3D" + "00000002"
    with client.websocket_connect("/live") as ws:
        client.post("/events", json=dict(ts="2026-11-02T00:00:06", source="SCAN", vin=vin, lat=lat, lon=lon,
                                         event_type="VDS_ENTRY", payload=dict(body_type="SUV", colour="Ocean Blue")))
        for _ in range(5):
            msgs = json.loads(ws.receive_text())["msgs"]
            pos = [m for m in msgs if m.get("k") == "pos" and m.get("vin") == vin]
            if pos:
                break
        assert pos
        m = pos[-1]
        # VDS_ENTRY positions are map-matched to the lane graph (<= 8 m); x, y must be the ENU of lon/lat sent
        x, y, _ = ENU.default().forward(m["lon"], m["lat"])
        assert abs(m["x"] - x) < 0.02 and abs(m["y"] - y) < 0.02


def test_3d_snapshot_endpoint(client):
    r = client.get("/3d/snapshot")
    assert r.status_code == 200
    d = r.json()
    assert d["fields"][:3] == ["vin", "x", "y"] and len(d["vehicles"]) > 1000
