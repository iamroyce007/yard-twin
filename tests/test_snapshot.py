"""3D snapshots: the detections snapshot and the live snapshot put every vehicle on the ground
inside the scene extent, with headings in range and known types."""
import json

import numpy as np
import pytest

from twin.geo import DATA

M = DATA / "3d" / "manifest.json"
pytestmark = pytest.mark.skipif(not M.exists(), reason="run python -m recon.build first")


def _check(fields, vehicles, extent):
    ix = {f: i for i, f in enumerate(fields)}
    x0, y0, x1, y1 = extent
    for v in vehicles:
        assert x0 <= v[ix["x"]] <= x1 and y0 <= v[ix["y"]] <= y1, v
        assert 0 <= v[ix["h"]] < 360.001
        assert v[ix["body"]] in ("SUV", "SEDAN", "HATCHBACK")


def test_detections_snapshot():
    man = json.loads(M.read_text())
    s = json.loads((DATA / "3d" / "snapshot_detections.json").read_text())
    assert s["total"] == len(s["vehicles"]) > 0
    _check(s["fields"], s["vehicles"], man["extent"])
    assert all(v[s["fields"].index("colour")].startswith("#") for v in s["vehicles"])


def test_snapshot_heading_follows_slot(yard):
    s = json.loads((DATA / "3d" / "snapshot_detections.json").read_text())
    f = s["fields"]
    si = yard.slot_index()
    with_slot = [v for v in s["vehicles"] if v[f.index("slot")]][:200]
    for v in with_slot:
        assert abs(v[f.index("h")] - round(float(yard.slot_heading[si[v[f.index("slot")]]]), 1)) < 0.11


def test_live_snapshot_from_state(yard):
    """Live snapshot as /3d/snapshot builds it: ENU of the parked slot centre."""
    from twin.geo import ENU
    e = ENU.default()
    man = json.loads(M.read_text())
    i = np.where(yard.reachable)[0][:300]
    x, y, _ = e.forward(yard.slot_ll[i, 0], yard.slot_ll[i, 1])
    rows = [["V", float(a), float(b), float(yard.slot_heading[k]) % 360, "PARKED", str(yard.slot_type[k]), "#fff", None, 0]
            for a, b, k in zip(x, y, i)]
    _check(["vin", "x", "y", "h", "status", "body", "colour", "slot", "age_days"], rows, man["extent"])
