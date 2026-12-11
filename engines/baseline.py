"""Policies: the optimised engines vs the baseline (spec 7.5).

Optimised: scored slot allocation; FIFO pick (oldest matching VIN); OBL bay position chosen by the
          predicted pick makespan; multi-driver VRP routes (makespan) in load-sequence order.
Baseline (primary, FIFO-respecting): random free slot of the right type; oldest matching VIN; first
          free bay position; cars fetched in order-line sequence, drivers taken in turn, no route
          optimisation. Same business rule as the optimised policy, so the comparison is like for like.
Baseline "nearest" (spec 7.5 literally): as above but the nearest matching VIN is taken (no FIFO).
          It travels less per pick but leaves older cars behind; reported separately with its FIFO
          violations (docs/ASSUMPTIONS.md E4).
"""
from __future__ import annotations

import numpy as np

from . import allocation, pick, routing
from .state import YardState


class Optimised:
    name = "optimised"

    def __init__(self, weights: dict | None = None, effective: dict | None = None):
        self.w = weights
        self.effective = effective

    def allocate(self, st: YardState, v: int):
        return allocation.allocate(st, v, self.w, self.effective)

    def choose_bay(self, st: YardState, lines: list[dict], free_bays: list[str], n_drivers: int, c: dict):
        """Pick list is FIFO (bay-independent); choose the bay whose predicted makespan is lowest."""
        picks = pick.select(st, lines)
        best = None
        for b in free_bays:
            row = st.yard.bay_index(b)
            jobs = routing.make_jobs(st, picks, row, c)
            ms = routing.schedule(jobs, routing.lpt(jobs, max(1, min(n_drivers, len(jobs)))))["makespan"]
            if best is None or ms < best[0]:
                best = (ms, b)
        return best[1], picks

    def routes(self, st: YardState, picks, bay_row: int, n_drivers: int, c: dict):
        return routing.plan(st, picks, bay_row, n_drivers, optimise=True, c=c)


class Baseline:
    name = "baseline"

    def __init__(self, seed: int = 42, nearest: bool = False):
        self.rng = np.random.default_rng(seed)
        self.nearest = nearest
        if nearest:
            self.name = "baseline_nearest"

    def allocate(self, st: YardState, v: int):
        return allocation.allocate_random(st, v, self.rng)

    def choose_bay(self, st: YardState, lines: list[dict], free_bays: list[str], n_drivers: int, c: dict):
        b = sorted(free_bays)[0]
        if self.nearest:
            return b, pick.select_nearest(st, lines, st.yard.bay_index(b))
        return b, pick.select(st, lines)

    def routes(self, st: YardState, picks, bay_row: int, n_drivers: int, c: dict):
        return routing.plan(st, picks, bay_row, n_drivers, optimise=False, c=c)
