"""Operations layer, unit level: rule-aware road network, closure overlay (timing, undo/redo), VIN ledger,
driver waves, layout validation / crop / new lot, tracking re-park."""
import sqlite3

import numpy as np
import pytest


# ---------------------------------------------------------------- road network
@pytest.fixture(scope="module")
def net(yard):
    from ops.network import RoadNetwork
    return RoadNetwork(yard)


def _lane_with_both_directions(net):
    for lid, idx in net.lane_edges.items():
        if len(idx) >= 4 and net.efwd[idx].any() and (~net.efwd[idx]).any():
            return lid, idx
    raise AssertionError("no lane with both directions")


def test_access_table():
    from ops.network import access_ok
    assert access_ok("all", "car") and access_ok("car_only", "car") and not access_ok("car_only", "truck")
    assert access_ok("truck_only", "truck") and not access_ok("truck_only", "car")
    assert access_ok("car_only", "emergency") and access_ok("truck_only", "emergency")
    assert not access_ok("no_entry", "emergency")
    assert access_ok("emergency_only", "emergency") and not access_ok("emergency_only", "car")
    assert access_ok("restricted", "truck", ["truck"]) and not access_ok("restricted", "car", ["truck"])
    with pytest.raises(ValueError):
        access_ok("bogus", "car")


def test_direction_rules(net):
    from ops.network import Rules
    lid, idx = _lane_with_both_directions(net)
    two, _ = net.edge_state("car", Rules(lane={lid: dict(direction="two_way")}))
    fwd, _ = net.edge_state("car", Rules(lane={lid: dict(direction="forward")}))
    rev, _ = net.edge_state("car", Rules(lane={lid: dict(direction="reverse")}))
    assert two[idx].all()
    assert (fwd[idx] == net.efwd[idx]).all() and (rev[idx] == ~net.efwd[idx]).all()
    assert not (fwd[idx] & rev[idx]).any() and (fwd[idx] | rev[idx]).all()
    other = np.ones(len(net.eu), bool)
    other[idx] = False
    assert (fwd[other] == net.easbuilt[other]).all()          # nothing else changes


def test_vehicle_class_and_speed(net):
    from ops.network import Rules
    lid, idx = _lane_with_both_directions(net)
    r = Rules(lane={lid: dict(direction="two_way", access="truck_only", speed_kmh=5)})
    car, _ = net.edge_state("car", r)
    truck, sec = net.edge_state("truck", r)
    assert not car[idx].any() and truck[idx].all()
    assert np.allclose(sec[idx], net.em[idx] / (5 / 3.6))


def test_closed_lane_reroutes_or_blocks(net, yard):
    from ops.network import Rules
    base = net.route(yard.entry, ("obl_bay", yard.bays[0]), "car", Rules())
    assert base["ok"] and base["metres"] > 50 and base["lanes"]
    lane = base["lanes"][len(base["lanes"]) // 2]
    after = net.route(yard.entry, ("obl_bay", yard.bays[0]), "car", Rules(closed_lanes={lane}))
    if after["ok"]:
        assert lane not in after["lanes"] and after["metres"] >= base["metres"]
    else:
        assert "no car route" in after["reason"]


def test_polygon_closure_disables_edges(net, yard):
    from shapely.geometry import Point
    from ops.network import Rules
    c = yard.slot_polys[1234].centroid
    poly = Point(c.x, c.y).buffer(25)
    on, _ = net.edge_state("car", Rules(closed_polys=[poly]))
    inside = net.edges_in(poly)
    assert len(inside) > 0 and not on[inside].any()


def test_validate_baseline_and_closed_slot_not_cut_off(net, yard):
    from ops.network import Rules
    v = net.validate(Rules())
    assert v["ok"], v["problems"]
    assert all(t["in_ok"] and t["out_ok"] for t in v["trucks"].values())
    sid = yard.slot_ids[int(np.where(yard.reachable)[0][500])]
    v2 = net.validate(Rules(closed_slots={sid}))
    assert sid not in v2["slots_cut_off"] and v2["slots_cut_off_count"] == v["slots_cut_off_count"]


# ---------------------------------------------------------------- overlay
@pytest.fixture
def ov(tmp_path):
    from ops.overlay import Overlay
    return Overlay(tmp_path / "overlay.json")


def test_closure_validation():
    from ops.overlay import normalise_closure
    with pytest.raises(ValueError):
        normalise_closure(dict(slot_ids=["A"], mode="temporary"), "u")                 # no end
    with pytest.raises(ValueError):
        normalise_closure(dict(slot_ids=["A"], start="2026-11-02T10:00", end="2026-11-02T09:00"), "u")
    with pytest.raises(ValueError):
        normalise_closure(dict(kind="construction"), "u")                               # no target
    with pytest.raises(ValueError):
        normalise_closure(dict(slot_ids=["A"], diversion={"L1": dict(direction="sideways")}), "u")
    c = normalise_closure(dict(lane_ids=["L1"], end="2026-11-02T09:00"), "u")
    assert c["mode"] == "temporary" and c["target"] == "lanes" and c["id"].startswith("C")


def test_closure_timeline(ov):
    from ops.overlay import status
    c = ov.add_closure(dict(slot_ids=["Z01-R01-001"], start="2026-11-02T08:00:00", end="2026-11-02T12:00:00"))
    assert status(c, "2026-11-02T07:59:59") == "scheduled"
    assert status(c, "2026-11-02T08:00:00") == "active"
    assert status(c, "2026-11-02T12:00:00") == "expired"            # reopens by itself
    assert ov.next_change("2026-11-02T07:00:00") == "2026-11-02T08:00:00"
    assert ov.resolve("2026-11-02T07:00:00").closed_slots == set()
    assert ov.resolve("2026-11-02T09:00:00").closed_slots == {"Z01-R01-001"}
    ov.lift(c["id"])
    assert ov.resolve("2026-11-02T09:00:00").closed_slots == set()


def test_overlay_undo_redo_and_persistence(ov, tmp_path):
    from ops.overlay import Overlay
    v0 = ov.version
    c = ov.add_closure(dict(slot_ids=["S1"]))
    ov.set_lane_rule("L7", dict(direction="reverse", speed_kmh=10))
    assert ov.doc["lane_rules"]["L7"]["direction"] == "reverse"
    assert ov.undo() and "L7" not in ov.doc["lane_rules"]
    assert ov.undo() and not ov.doc["closures"]
    assert ov.redo() and ov.doc["closures"][0]["id"] == c["id"]
    assert ov.version > v0
    again = Overlay(tmp_path / "overlay.json")                     # survives a restart
    assert [x["id"] for x in again.doc["closures"]] == [c["id"]]


def test_diversion_applies_only_while_active(ov):
    ov.add_closure(dict(slot_ids=["S1"], start="2026-11-02T08:00:00", end="2026-11-02T10:00:00",
                        diversion={"L9": dict(direction="two_way")}))
    assert "L9" not in ov.resolve("2026-11-02T07:00:00").lane
    assert ov.resolve("2026-11-02T09:00:00").lane["L9"]["direction"] == "two_way"


# ---------------------------------------------------------------- VINs and ledger
@pytest.fixture
def ledger():
    from ops.inventory import Ledger
    from ops.store import init
    con = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    con.row_factory = sqlite3.Row
    init(con)
    return Ledger(con)


def test_vin_validation():
    from ops.inventory import validate_vin
    from twin.db import make_vin
    vin = make_vin("MEX", "KWXEM", "T", "C", 123456)
    assert validate_vin(vin)[0]
    bad = vin[:8] + ("0" if vin[8] != "0" else "1") + vin[9:]
    assert not validate_vin(bad)[0]                                  # check digit
    assert not validate_vin(vin[:-1])[0]                             # length
    assert not validate_vin(vin[:3] + "I" + vin[4:])[0]              # I, O, Q not allowed


def test_ledger_credit_debit_and_duplicates(ledger):
    from ops.inventory import VinError
    ledger.credit("V1", "2026-11-02T00:00:00", "entry")
    with pytest.raises(VinError):
        ledger.credit("V1", "2026-11-02T00:01:00", "entry again")    # duplicate entry rejected
    ledger.debit("V1", "2026-11-02T01:00:00", "loaded")
    with pytest.raises(VinError):
        ledger.debit("V1", "2026-11-02T01:01:00", "loaded again")
    ledger.credit("V1", "2026-11-02T02:00:00", "returned")           # back again is fine
    h = ledger.history("V1")
    assert [r["txn"] for r in h] == ["CREDIT", "DEBIT", "CREDIT"] and h[-1]["balance_after"] == 1
    assert ledger.in_yard() == 1


# ---------------------------------------------------------------- drivers
def test_driver_waves_by_priority():
    from ops.drivers import waves
    jobs = [dict(vin=f"V{i}", priority=p, load_seq=i) for i, p in enumerate([5, 1, 5, 2, 9, 1, 5])]
    w = waves(jobs, 3)
    assert [len(x) for x in w] == [3, 3, 1]
    assert [j["priority"] for j in w[0]] == [1, 1, 2]
    assert waves(jobs, 0) and len(waves(jobs, 0)) == 7                # no drivers: one at a time


# ---------------------------------------------------------------- layout editor
@pytest.fixture(scope="module")
def fc():
    from ops.layout import load
    return load()


def test_current_layout_valid(fc):
    from ops.layout import validate
    v = validate(fc)
    assert v["ok"] and v["errors"] == 0


def test_layout_errors_detected(fc):
    import copy
    from ops.layout import validate
    bad = copy.deepcopy(fc)
    slots = [f for f in bad["features"] if f["properties"]["kind"] == "slot"]
    slots[1]["properties"]["slot_id"] = slots[0]["properties"]["slot_id"]          # duplicate id
    lanes = [f for f in bad["features"] if f["properties"]["kind"] == "lane"]
    lanes[0]["properties"]["direction"] = "sideways"
    v = validate(bad)
    kinds = {i["kind"] for i in v["issues"] if i["severity"] == "error"}
    assert not v["ok"] and "ids" in kinds and "lanes" in kinds


def test_crop_and_new_lot(fc):
    from shapely.geometry import box, mapping
    from ops.layout import crop, new_lot
    from twin.geo import geom_to_ll, geom_to_utm
    from shapely.geometry import shape
    b = [f for f in fc["features"] if f["properties"]["kind"] == "yard_boundary"][0]
    bu = geom_to_utm(shape(b["geometry"]))
    minx, miny, maxx, maxy = bu.bounds
    half = geom_to_ll(box(minx, miny, (minx + maxx) / 2, maxy))
    cropped, dropped = crop(fc, mapping(half))
    n0 = sum(f["properties"]["kind"] == "slot" for f in fc["features"])
    n1 = sum(f["properties"]["kind"] == "slot" for f in cropped["features"])
    assert 0 < n1 < n0 and dropped.get("slot", 0) == n0 - n1
    # a 40 x 60 m lot next to the yard
    lot_u = box(maxx + 30, miny, maxx + 70, miny + 60)
    lot = dict(type="Feature", geometry=mapping(geom_to_ll(lot_u)), properties={})
    out = new_lot(fc, lot)
    assert not out["slots"] and "boundary" in out["info"]["warning"]       # outside the yard: refused with a reason
    import copy
    fc2 = copy.deepcopy(fc)                                                  # extend the boundary, then it works
    for f in fc2["features"]:
        if f["properties"]["kind"] == "yard_boundary":
            f["geometry"] = mapping(geom_to_ll(bu.union(lot_u.buffer(5)).convex_hull))
    r = new_lot(fc2, lot, slot_type="SEDAN", capacity=20)
    assert r["zone_id"] and len(r["slots"]) > 20 and r["aisles"]
    assert r["zone"]["properties"]["capacity"] == 20
    assert {s["properties"]["slot_type"] for s in r["slots"]} == {"SEDAN"}
    ids = [s["properties"]["slot_id"] for s in r["slots"]]
    assert len(set(ids)) == len(ids)


# ---------------------------------------------------------------- tracking
def test_repark_frees_inferred_slot(yard):
    """A slot inferred mid-manoeuvre must not stay OCCUPIED once the car parks where it was going."""
    from tracking.ingest import TrackingService
    tr = TrackingService(yard)
    a, b = yard.slot_ids[10], yard.slot_ids[20]
    v = tr._veh("VTEST")
    v.update(status="ASSIGNED", planned_slot=b)
    tr._parked(v, a, via="SIM-position")                             # wrong slot inferred
    assert tr.slot_status[10] == "OCCUPIED"
    v.update(status="ASSIGNED", planned_slot=b)
    tr._parked(v, b, via="OPS")
    assert tr.slot_status[20] == "OCCUPIED" and tr.slot_status[10] == "FREE" and tr.slot_vin[10] is None
