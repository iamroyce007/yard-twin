import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def yard():
    from twin.yard_model import load
    return load()


@pytest.fixture
def state(yard):
    """Empty yard state with demand from the synthetic model_demand table."""
    from engines.state import YardState
    from sim.generate import read
    demand = {(r["model"], r["variant"]): float(r["avg_daily_dispatch"]) for r in read("model_demand")}
    return YardState(yard, demand)


_serial = [100000]


def add_car(st, model="Kwid", variant="Evolution MT", colour="Fiery Red", body="HATCHBACK", entry=0.0):
    from twin.db import make_vin
    _serial[0] += 1
    vin = make_vin("MEX", "TST01", "T", "C", _serial[0])
    return st.add_vehicle(vin, model, variant, colour, body, entry)


def park(st, policy, v):
    a = policy.allocate(st, v)
    assert a.slot is not None
    st.reserve(a.slot, v)
    st.park(v)
    return a


@pytest.fixture
def rng():
    return np.random.default_rng(0)
