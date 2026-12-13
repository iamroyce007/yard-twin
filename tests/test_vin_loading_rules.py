"""VIN loading rules (user, 2026-12-11): exact spec, oldest production, nearest to the bay; defect -> fallback."""
from conftest import add_car, park

from engines import loading as LD
from engines import manual
from engines.baseline import Optimised
from twin.geo import config

C = config()["sim"]
H = 3600.0


def _cars(state, n, variant="Evolution MT", colour="Fiery Red"):
    pol = Optimised()
    out = []
    for k in range(n):
        v = add_car(state, "Kwid", variant, colour, "HATCHBACK", entry=float(k))
        park(state, pol, v)
        out.append(v)
    return out


def _bay(state):
    return list(state.yard.bays)[0]


def test_oldest_production_beats_nearest_outside_window(state):
    a, b = _cars(state, 2)
    bay = _bay(state)
    near, far = sorted((a, b), key=lambda v: LD.bay_distance(state, v, bay))
    if LD.bay_distance(state, near, bay) == LD.bay_distance(state, far, bay):
        return                                            # identical distances: nothing to distinguish
    state.v_prod[far] = 0.0
    state.v_prod[near] = 48 * H                           # nearer, but built two days later
    v, why = LD.choose(state, int(state.v_mvc[a]), bay, window_h=24)
    assert v == far and why["hours_newer_than_oldest"] == 0.0


def test_nearest_wins_inside_fifo_window(state):
    a, b = _cars(state, 2)
    bay = _bay(state)
    near, far = sorted((a, b), key=lambda v: LD.bay_distance(state, v, bay))
    state.v_prod[far] = 0.0
    state.v_prod[near] = 5 * H                            # 5 h newer: inside the 24 h window
    v, why = LD.choose(state, int(state.v_mvc[a]), bay, window_h=24)
    assert v == near and why["in_fifo_window"] == 2


def test_only_exact_variant_and_colour(state):
    (a,) = _cars(state, 1, variant="Evolution MT")
    (other,) = _cars(state, 1, variant="Evolution AMT")    # different variant, older
    state.v_prod[other] = -1e6
    v, _ = LD.choose(state, int(state.v_mvc[a]), _bay(state))
    assert v == a


def test_defect_swaps_in_fallback_for_the_truck(state):
    cars = _cars(state, 3)
    bad = cars[0]
    state.v_reserved_for[bad] = "T1"
    res = LD.report_defect(state, state.vin[bad], "scratch on rear door", now=0.0)
    assert res["held"] and res["truck_id"] == "T1"
    rep = state.vidx[res["replacement"]["vin"]]
    assert rep != bad and state.v_reserved_for[rep] == "T1" and bad not in state.v_reserved_for
    assert state.v_mvc[rep] == state.v_mvc[bad]
    # the defective car is never chosen again and shows as defective
    assert bad not in LD.available(state, int(state.v_mvc[bad]))
    d = manual.describe(state, state.vin[bad], now=0.0)
    assert d["ok"] is False and d.get("defective")
    # entering it in a plan auto-substitutes a free car of the same spec
    p = manual.plan(state, [dict(truck_id="T2", vins=[state.vin[bad]])], C, now=0.0)
    car = p["trucks"][0]["cars"][0]
    assert car["ok"] and car["substituted_for"]["vin"] == state.vin[bad] and car["vin"] not in (state.vin[bad], state.vin[rep])
    LD.clear_defect(state, state.vin[bad])
    assert bad in LD.available(state, int(state.v_mvc[bad]))


def test_defect_with_no_spare_reports_problem(state):
    (a,) = _cars(state, 1)
    state.v_reserved_for[a] = "T1"
    res = LD.report_defect(state, state.vin[a], "dent", now=0.0)
    assert res["replacement"] is None and "no car" in res["replacement_problem"]


def test_deck_plan_tallest_low_and_order():
    from engines.carrier import deck_plan
    # catalogue heights (data/models.csv): Duster 1659 > Triber 1643 > Kiger 1605 > Kwid 1474 mm
    cars = [dict(vin=str(i), model=m) for i, m in enumerate(["Kwid", "Duster", "Kwid", "Triber", "Kiger", "Kwid", "Duster"])]
    out = deck_plan(cars)
    assert [d["deck_pos"] for d in out] == [1, 2, 3, 4, 5, 6, 7] and [d["load_seq"] for d in out] == list(range(1, 8))
    assert {d["vin"] for d in out if d["deck"] == "lower"} == {"1", "3", "6"}          # two Dusters + Triber ride low
    same = deck_plan([dict(vin=str(i), body_type="HATCHBACK") for i in range(7)])
    assert [d["vin"] for d in same] == [str(i) for i in range(7)]                      # identical cars: typed order
