"""FIFO order-time positioning (user, 2026-12-10): the car that ships soonest parks nearest the lorry."""
from conftest import add_car, park
from engines.baseline import Optimised


def test_next_to_ship_parks_nearer_the_bays(state):
    key = ("Kwid", "Evolution MT", "Fiery Red")
    # a truck takes 1 such car in 2 h; the next one only in 10 days
    state.set_orders({key: [2 * 3600.0, 10 * 86400.0]}, days=30, lookahead_days=14)
    state.now = 0.0
    pol = Optimised()
    first = add_car(state, *key, entry=0.0)
    assert abs(state.ship_eta_s(first) - 2 * 3600) < 1
    a1 = park(state, pol, first)
    second = add_car(state, *key, entry=60.0)
    # FIFO: the first car is ahead in the queue, so the second waits for the 10-day order
    assert abs(state.ship_eta_s(second) - 10 * 86400) < 1
    a2 = park(state, pol, second)
    d = state.dist_obl_norm
    assert d[a1.slot] < d[a2.slot], (d[a1.slot], d[a2.slot])
    assert a1.terms["ship_eta_h"] == 2.0


def test_no_orders_parks_far(state):
    state.set_orders({("Kwid", "Evolution MT", "Fiery Red"): [3600.0]}, days=30)
    v = add_car(state, "Duster", "Techno 1.8 Hybrid AT", "Sunset Red", "SUV")
    assert state.ship_eta_s(v) is None
    a = Optimised().allocate(state, v)
    assert a.terms["target_dist_norm"] == 1.0
