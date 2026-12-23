"""Manual truck loading (user, 2026-12-11): 7 trucks x 7 cars, VINs typed by the user."""
import pytest
from conftest import add_car, park

from engines import manual
from engines.baseline import Optimised
from twin.geo import config

C = config()["sim"]


def _parked(state, n, model="Kwid", variant="Evolution MT", colour="Fiery Red", body="HATCHBACK"):
    pol = Optimised()
    out = []
    for k in range(n):
        v = add_car(state, model, variant, colour, body, entry=float(k))
        park(state, pol, v)
        out.append(state.vin[v])
    return out


def test_vin_info_and_problems(state):
    vins = _parked(state, 3)
    d = manual.describe(state, vins[2].lower(), now=86400.0)
    assert d["ok"] and d["model"] == "Kwid" and d["variant"] == "Evolution MT" and d["colour"] == "Fiery Red"
    assert d["slot_id"] and d["older_same_spec"] == 2          # two older same-spec cars still parked
    assert manual.describe(state, "MEXNOTAREALVIN000", now=0.0)["ok"] is False
    p = manual.plan(state, [dict(truck_id="A", vins=[vins[0]]), dict(truck_id="B", vins=[vins[0], vins[1]])], C, now=0.0)
    b = p["trucks"][1]["cars"]
    # the duplicate is replaced by the remaining free car of the same spec (vins[2])
    assert b[0]["ok"] is True and b[0]["vin"] == vins[2]
    assert b[0]["substituted_for"]["vin"] == vins[0] and "also entered" in b[0]["substituted_for"]["problem"]
    assert b[1]["ok"] is True
    p2 = manual.plan(state, [dict(truck_id="A", vins=[vins[0]]), dict(truck_id="B", vins=[vins[0]])], C, now=0.0,
                     auto_substitute=False)
    assert p2["trucks"][1]["cars"][0]["ok"] is False


def test_limits(state):
    vins = _parked(state, 8)
    with pytest.raises(ValueError):
        manual.plan(state, [dict(truck_id="A", vins=vins)], C, now=0.0, max_cars=7)
    with pytest.raises(ValueError):
        manual.plan(state, [dict(truck_id=f"T{k}", vins=[]) for k in range(8)], C, now=0.0, max_trucks=7)


def test_load_order_and_driver_pool(state):
    vins = _parked(state, 21)
    trucks = [dict(truck_id=f"T{k + 1}", vins=vins[7 * k: 7 * k + 7]) for k in range(3)]
    c = dict(C, drivers_outbound=4, max_drivers_per_truck=4, bay_positions=4)
    p = manual.plan(state, trucks, c, now=0.0)
    t = p["trucks"]
    assert all(x["bay"] for x in t) and all(x["drivers"] == 4 for x in t)
    # only 4 drivers in the pool: the trucks must pick one after another
    assert t[1]["picking_starts_min"] >= t[0]["picking_starts_min"] + t[0]["picking_min"] - 0.11   # each value rounded to 0.1 min
    assert t[2]["picking_starts_min"] >= t[1]["picking_starts_min"] + t[1]["picking_min"] - 0.11
    # load sequence follows the typed order
    seqs = {s["vin"]: s["load_seq"] for r in t[0]["routes"] for s in r["stops"]}
    assert [seqs[v] for v in vins[:7]] == list(range(1, 8))
    assert t[0]["exit_err_p90_min"] is None or t[0]["exit_err_p90_min"] > 0
