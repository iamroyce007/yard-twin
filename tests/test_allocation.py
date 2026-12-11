"""Slot allocation: every VIN gets a valid slot in < 1 s; type compatibility; fallback; full yard."""
import time

import numpy as np

from conftest import add_car, park
from engines.allocation import allocate
from engines.baseline import Optimised
from twin.yard_model import COMPATIBLE


def test_every_vin_gets_a_slot_fast(state):
    pol = Optimised()
    worst = 0.0
    used = set()
    for k in range(600):
        body = ("HATCHBACK", "SEDAN", "SUV")[k % 3]
        v = add_car(state, body=body, entry=k * 60.0)
        t0 = time.perf_counter()
        a = pol.allocate(state, v)
        worst = max(worst, time.perf_counter() - t0)
        assert a.slot is not None, f"no slot for {body}"
        assert a.slot_type in COMPATIBLE[body]
        assert state.usable[a.slot]
        assert a.slot not in used
        used.add(a.slot)
        state.reserve(a.slot, v)
        state.park(v)
    assert worst < 1.0, f"slowest allocation {worst:.3f} s"


def test_allocation_score_terms_are_reported(state):
    v = add_car(state)
    a = allocate(state, v, None)
    assert a.slot is not None and a.score is not None
    assert {"position_band", "fifo_block", "zone_mix"} <= set(a.terms)


def test_fallback_to_larger_type_when_type_full(state, yard):
    # make every usable hatchback slot occupied
    hb = np.where((yard.slot_type == "HATCHBACK") & state.usable)[0]
    state.slot_occ[hb] = 0
    v = add_car(state, body="HATCHBACK")
    a = Optimised().allocate(state, v)
    assert a.slot is not None
    assert a.fallback and a.slot_type in ("SEDAN", "SUV")


def test_no_slot_when_all_compatible_full(state, yard):
    suv = np.where((yard.slot_type == "SUV") & state.usable)[0]
    state.slot_occ[suv] = 0
    v = add_car(state, body="SUV")
    a = Optimised().allocate(state, v)
    assert a.slot is None                       # an SUV never goes into a smaller slot


def test_unusable_slots_never_allocated(state, yard):
    pol = Optimised()
    for k in range(300):
        v = add_car(state, body="SEDAN", entry=float(k))
        a = park(state, pol, v)
        assert yard.reachable[a.slot]
        if yard.overlap_dropped is not None:
            assert not yard.overlap_dropped[a.slot]
