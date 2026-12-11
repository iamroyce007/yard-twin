"""FIFO pick: the oldest matching VINs are picked, reserved cars are skipped, shortages get
suggestions, and the nearest-VIN baseline is detected as a FIFO violation."""
from conftest import add_car, park
from engines import pick
from engines.baseline import Optimised


def _stock(state, n=10, colour="Fiery Red", variant="Evolution MT", start=0.0):
    pol = Optimised()
    vs = []
    for k in range(n):
        v = add_car(state, variant=variant, colour=colour, entry=start + k * 3600.0)
        park(state, pol, v)
        vs.append(v)
    return vs


def test_oldest_first(state):
    vs = _stock(state, 10)
    out = pick.select(state, [dict(model="Kwid", variant="Evolution MT", colour="Fiery Red", qty=4)])
    assert out[0].vins == vs[:4]
    assert out[0].shortage == 0
    assert pick.fifo_violations(state, out[0].vins) == 0


def test_two_lines_same_mvc_do_not_double_pick(state):
    vs = _stock(state, 6)
    out = pick.select(state, [dict(model="Kwid", variant="Evolution MT", colour="Fiery Red", qty=3),
                              dict(model="Kwid", variant="Evolution MT", colour="Fiery Red", qty=3)])
    assert out[0].vins == vs[:3] and out[1].vins == vs[3:6]


def test_reserved_for_other_truck_skipped(state):
    vs = _stock(state, 5)
    state.v_reserved_for[vs[0]] = "T_OTHER"
    out = pick.select(state, [dict(model="Kwid", variant="Evolution MT", colour="Fiery Red", qty=2)])
    assert out[0].vins == vs[1:3]


def test_shortage_and_suggestions(state):
    _stock(state, 2)
    _stock(state, 5, colour="Zanskar Blue", start=10.0)
    out = pick.select(state, [dict(model="Kwid", variant="Evolution MT", colour="Fiery Red", qty=4)])
    assert out[0].shortage == 2
    s = out[0].suggestions
    assert s and s[0]["colour"] == "Zanskar Blue" and s[0]["variant"] == "Evolution MT" and s[0]["available"] == 5


def test_nearest_baseline_violates_fifo(state, yard):
    _stock(state, 40)
    lines = [dict(model="Kwid", variant="Evolution MT", colour="Fiery Red", qty=6)]
    near = pick.select_nearest(state, lines, yard.bay_index(yard.bays[0]))
    fifo = pick.select(state, lines)
    assert pick.fifo_violations(state, fifo[0].vins) == 0
    # nearest picks are only FIFO-clean if they happen to be the oldest
    if set(near[0].vins) != set(fifo[0].vins):
        assert pick.fifo_violations(state, near[0].vins) > 0
