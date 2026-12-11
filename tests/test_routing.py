"""Routing: every job served exactly once, load sequence kept at the ramp, optimised makespan no
worse than the baseline, shuttle rule."""
from conftest import add_car, park
from engines import pick, routing
from engines.baseline import Optimised
from twin.geo import config

C = config()["sim"]


def _picks(state, n=8):
    pol = Optimised()
    for k in range(40):
        colour = ("Fiery Red", "Zanskar Blue")[k % 2]
        park(state, pol, add_car(state, colour=colour, entry=k * 600.0))
    return pick.select(state, [dict(model="Kwid", variant="Evolution MT", colour="Fiery Red", qty=n // 2, load_seq=2),
                               dict(model="Kwid", variant="Evolution MT", colour="Zanskar Blue", qty=n - n // 2, load_seq=1)])


def test_each_job_once(state, yard):
    picks = _picks(state)
    for opt in (True, False):
        p = routing.plan(state, picks, yard.bay_index(yard.bays[0]), 4, optimise=opt, c=C)
        served = sorted(i for r in p["routes"] for i in r)
        assert served == list(range(len(p["jobs"])))


def test_load_sequence_respected(state, yard):
    picks = _picks(state)
    p = routing.plan(state, picks, yard.bay_index(yard.bays[0]), 4, optimise=True, c=C)
    order = p.get("load_order") or sorted(range(len(p["jobs"])), key=lambda i: (p["jobs"][i].load_seq, p["arrival"][i]))
    seqs = [p["jobs"][i].load_seq for i in order]
    assert seqs == sorted(seqs)
    assert p["load_end_s"] >= p["makespan_s"]


def test_optimised_not_worse_than_round_robin(state, yard):
    picks = _picks(state, 8)
    worse = 0
    for b in yard.bays:
        row = yard.bay_index(b)
        o = routing.plan(state, picks, row, 3, optimise=True, c=C)
        r = routing.plan(state, picks, row, 3, optimise=False, c=C)
        worse += o["makespan_s"] > r["makespan_s"] + 1e-6
    assert worse == 0


def test_shuttle_threshold():
    short = routing.walk_time(C["shuttle_threshold_m"] - 1, C)
    long_ = routing.walk_time(C["shuttle_threshold_m"] + 1, C)
    assert abs(short - (C["shuttle_threshold_m"] - 1) / C["walk_speed_ms"]) < 1e-9
    assert long_ < (C["shuttle_threshold_m"] + 1) / C["walk_speed_ms"] + C["shuttle_wait_s"]
