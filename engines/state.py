"""Live yard state shared by the engines, the simulator and the API (in memory; persisted by the caller).

Vehicles are indexed 0..V-1; slots follow the yard model's order. Everything the engines need in
their inner loops is a numpy array so allocation and picking stay well under a second.
"""
from __future__ import annotations

import bisect
from collections import defaultdict

import numpy as np

from twin.yard_model import COMPATIBLE, YardModel

V_ARRIVED, V_ASSIGNED, V_PARKED, V_PICKED, V_LOADED, V_SHIPPED = range(6)
V_NAMES = ["ARRIVED", "ASSIGNED", "PARKED", "PICKED", "LOADED", "SHIPPED"]


class YardState:
    def __init__(self, yard: YardModel, demand: dict | None = None):
        self.yard = yard
        S = yard.n_slots
        self.slot_occ = np.full(S, -1, np.int64)          # vehicle index parked in the slot
        self.slot_res = np.full(S, -1, np.int64)          # vehicle index the slot is reserved for
        self.slot_mv = np.full(S, -1, np.int64)           # model-variant code of occupant / reservation
        self.slot_mvc = np.full(S, -1, np.int64)          # model-variant-colour code
        self.usable = yard.reachable.copy()
        self.base_usable = yard.reachable.copy()          # usable before runtime closures (ops overlay)
        self.slot_cat = np.full(S, "", dtype="<U16")      # slot category ("" = general); ops/parking sets it
        self.v_cat: dict[int, str] = {}                   # vehicle category (only slots of that category, or general)
        self.preferred: dict[int, int] = {}               # vidx -> slot to move back to when it becomes usable
        self.slot_type = yard.slot_type
        self.unverified = yard.slot_status_conf == "unverified"
        d = yard.dist_to_obl_m.copy()
        d[~np.isfinite(d)] = np.nanmax(d[np.isfinite(d)])
        self.dist_obl_norm = (d - d.min()) / max(d.max() - d.min(), 1e-9)
        e = yard.drive_entry_to_slot_m.copy()
        e[~np.isfinite(e)] = np.nanmax(e[np.isfinite(e)])
        self.entry_norm = (e - e.min()) / max(e.max() - e.min(), 1e-9)
        from scipy.sparse import csr_matrix
        r = [i for i, bl in enumerate(yard.blocks) for _ in bl]
        c = [j for bl in yard.blocks for j in bl]
        self.B = csr_matrix((np.ones(len(r)), (r, c)), shape=(S, S))           # B[s, j] = 1: s blocks j
        # vehicles
        self.vin: list[str] = []
        self.vidx: dict[str, int] = {}
        self.v_model: list[str] = []
        self.v_variant: list[str] = []
        self.v_colour: list[str] = []
        self.v_body: list[str] = []
        self.v_entry = np.zeros(0)
        self.v_status = np.zeros(0, np.int64)
        self.v_slot = np.zeros(0, np.int64)
        self.v_mv = np.zeros(0, np.int64)
        self.v_mvc = np.zeros(0, np.int64)
        self.v_reserved_for = {}                         # vidx -> truck id
        self.v_prod = np.zeros(0)                        # production timestamp (s), from the VIN record
        self.v_defect = {}                               # vidx -> {defect, reported_ts, truck_id}: held, never picked
        self.mv_codes: dict[tuple, int] = {}
        self.mvc_codes: dict[tuple, int] = {}
        self.parked: dict[int, list] = defaultdict(list)  # mvc code -> sorted [(entry_ts, vidx)]
        self.demand = demand or {}
        self.demand_norm: dict[int, float] = {}
        # order book for FIFO ship-time positioning (allocation.position = fifo_order_eta)
        self.now = 0.0                                    # sim seconds, set by the caller before allocating
        self.order_units: dict[tuple, np.ndarray] = {}    # (model, variant, colour) -> sorted unit due times (s)
        self.order_rate: dict[tuple, float] = {}          # (model, variant, colour) -> units per day
        self.lookahead_s = 3 * 86400.0

    def set_orders(self, units: dict, days: float, lookahead_days: float = 3.0):
        """units: (model, variant, colour) -> list of due times (s) of single cars on truck orders."""
        self.order_units = {k: np.sort(np.asarray(v, float)) for k, v in units.items()}
        self.order_rate = {k: len(v) / max(days, 1e-9) for k, v in units.items()}
        self.lookahead_s = lookahead_days * 86400.0

    def ship_eta_s(self, v: int) -> float | None:
        """Expected seconds until vehicle v ships under FIFO. Cars of the same model-variant-colour already
        in the yard ship first; the order book is known `lookahead` ahead, beyond it the average order rate
        is used. None = no orders for this combination (ships last)."""
        key = (self.v_model[v], self.v_variant[v], self.v_colour[v])
        ahead = sum(1 for e, j in self.parked[int(self.v_mvc[v])] if j != v and e <= self.v_entry[v])
        t = self.order_units.get(key)
        known = 0
        if t is not None and len(t):
            i0, i1 = np.searchsorted(t, self.now), np.searchsorted(t, self.now + self.lookahead_s)
            known = int(i1 - i0)
            if ahead < known:
                return float(t[i0 + ahead] - self.now)
        rate = self.order_rate.get(key, 0.0)
        if rate <= 0:
            return None
        return self.lookahead_s + (ahead - known + 1) / rate * 86400.0

    # ------------------------------------------------------------ vehicles
    def _code(self, table: dict, key) -> int:
        if key not in table:
            table[key] = len(table)
        return table[key]

    def add_vehicle(self, vin: str, model: str, variant: str, colour: str, body: str, entry_ts: float,
                    prod_ts: float | None = None) -> int:
        i = len(self.vin)
        self.vin.append(vin)
        self.vidx[vin] = i
        self.v_model.append(model)
        self.v_variant.append(variant)
        self.v_colour.append(colour)
        self.v_body.append(body)
        mv = self._code(self.mv_codes, (model, variant))
        mvc = self._code(self.mvc_codes, (model, variant, colour))
        if mv not in self.demand_norm:
            self.demand_norm[mv] = self._dn(model, variant)
        if i >= len(self.v_entry):
            n = max(1024, 2 * len(self.v_entry))
            self.v_entry = np.resize(self.v_entry, n)
            self.v_status = np.resize(self.v_status, n)
            self.v_slot = np.resize(self.v_slot, n)
            self.v_mv = np.resize(self.v_mv, n)
            self.v_mvc = np.resize(self.v_mvc, n)
            self.v_prod = np.resize(self.v_prod, n)
        self.v_entry[i] = entry_ts
        self.v_prod[i] = entry_ts if prod_ts is None else prod_ts       # unknown production time -> yard entry
        self.v_status[i] = V_ARRIVED
        self.v_slot[i] = -1
        self.v_mv[i] = mv
        self.v_mvc[i] = mvc
        return i

    def _dn(self, model, variant) -> float:
        if not self.demand:
            return 0.5
        vals = np.array(list(self.demand.values()), float)
        v = self.demand.get((model, variant), 0.0)
        lo, hi = vals.min(), vals.max()
        return float((v - lo) / max(hi - lo, 1e-9))

    @property
    def n_vehicles(self) -> int:
        return len(self.vin)

    # ------------------------------------------------------------ slot transitions
    def reserve(self, s: int, v: int):
        assert self.slot_occ[s] == -1 and self.slot_res[s] == -1, f"slot {s} not free"
        self.slot_res[s] = v
        self.slot_mv[s] = self.v_mv[v]
        self.slot_mvc[s] = self.v_mvc[v]
        self.v_slot[v] = s
        self.v_status[v] = V_ASSIGNED

    def park(self, v: int, s: int | None = None):
        s = self.v_slot[v] if s is None else s
        if self.slot_res[s] == v:
            self.slot_res[s] = -1
        self.slot_occ[s] = v
        self.slot_mv[s] = self.v_mv[v]
        self.slot_mvc[s] = self.v_mvc[v]
        self.v_slot[v] = s
        self.v_status[v] = V_PARKED
        bisect.insort(self.parked[int(self.v_mvc[v])], (float(self.v_entry[v]), v))

    def unpark(self, v: int):
        s = int(self.v_slot[v])
        lst = self.parked[int(self.v_mvc[v])]
        k = bisect.bisect_left(lst, (float(self.v_entry[v]), v))
        if k < len(lst) and lst[k][1] == v:
            lst.pop(k)
        if s >= 0 and self.slot_occ[s] == v:
            self.slot_occ[s] = -1
            self.slot_mv[s] = -1
            self.slot_mvc[s] = -1
        self.v_status[v] = V_PICKED

    def free_mask(self, slot_type: str | None = None) -> np.ndarray:
        m = (self.slot_occ == -1) & (self.slot_res == -1) & self.usable
        if slot_type:
            m &= self.slot_type == slot_type
        return m

    def occupancy(self) -> dict:
        out = {}
        for t in ("SUV", "SEDAN", "HATCHBACK"):
            tm = (self.slot_type == t) & self.usable
            occ = ((self.slot_occ >= 0) | (self.slot_res >= 0)) & tm
            out[t] = dict(slots=int(tm.sum()), used=int(occ.sum()), free=int(tm.sum() - occ.sum()),
                          utilisation=round(float(occ.sum()) / max(int(tm.sum()), 1), 4))
        return out

    def compatible_types(self, body: str) -> list[str]:
        return COMPATIBLE.get(body, [body])
