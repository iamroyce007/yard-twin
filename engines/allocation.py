"""Slot allocation (Requirement 1).

For an arriving VIN, among FREE slots of the matching type (fallback: compatible larger type, flagged):

  score(s) = w1 * |dist_to_obl_norm(s) - (1 - demand_norm(model))|      demand band (see note)
           + w2 * FIFO_blocking_penalty(s)
           + w3 * zone_mixing_penalty(s)
           + w4 * travel_from_entry_norm(s)
           + prefer_confirmed * [slot unverified]

Note on the first term: the spec writes w1 * dist_norm * (1 - demand_norm). Minimised literally, that
term vanishes for fast movers (no pull to the bays) and makes slow movers avoid distance, i.e. it
gives the near slots to slow movers. The intent ("fast movers get slots closer to the OBL bays") is
implemented as a target distance band: fast movers aim at dist 0, slow movers at the back of the
yard, so near slots stay free for fast movers. (docs/ASSUMPTIONS.md E3)

FIFO_blocking_penalty: 1 if the slot blocks an occupied slot holding the same model / variant /
colour (an older car of the same spec would be buried), 0.5 if it blocks any occupied slot, else 0.
zone_mixing_penalty: 1 - share of occupied neighbour slots holding the same model-variant
(0.5 when no neighbour is occupied), so like cars group together.
Effective capacity (capacity add-on 6): above `overflow_utilisation` of a type's effective capacity
the car still gets a slot but the result carries overflow=True and the suggested overflow zones.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from twin.geo import config

from .state import YardState


@dataclass
class Allocation:
    slot: int | None
    slot_id: str | None
    slot_type: str | None
    fallback: bool = False
    overflow: bool = False
    score: float | None = None
    terms: dict = field(default_factory=dict)
    reason: str = ""
    overflow_zones: list = field(default_factory=list)


def weights() -> dict:
    return config()["allocation"]


def score_candidates(st: YardState, v: int, t: str, w: dict | None = None, mask: np.ndarray | None = None):
    """Score every free, usable slot of type `t` for vehicle v (lower is better).
    Returns (cand slot indices, score array, term dict of arrays, eta). `mask` further restricts the slots
    (e.g. an operator's chosen zone); slots tagged with a category only take vehicles of that category."""
    w = w or weights()
    free = st.free_mask(t)
    if mask is not None:
        free &= mask
    cat = getattr(st, "slot_cat", None)
    if cat is not None:
        vc = st.v_cat.get(v, "") if hasattr(st, "v_cat") else ""
        free &= (cat == "") | (cat == vc)
    cand = np.where(free)[0]
    if len(cand) == 0:
        return cand, np.zeros(0), {}, None
    mv = int(st.v_mv[v])
    mvc = int(st.v_mvc[v])
    dn = st.demand_norm.get(mv, 0.5)
    eta = None
    if w.get("position", "fifo_order_eta") == "fifo_order_eta" and st.order_units:
        # FIFO order time: the car that ships soonest parks nearest the loading bays (the lorry)
        eta = st.ship_eta_s(v)
        target = 1.0 if eta is None else min(eta / (w.get("eta_horizon_days", 14) * 86400.0), 1.0)
    else:
        target = 1.0 - dn                              # older rule: demand band by model-variant sales rate
    t1 = np.abs(st.dist_obl_norm[cand] - target)
    occ = (st.slot_occ >= 0).astype(float)
    same = (st.slot_mvc == mvc).astype(float) * occ
    any_occ = (st.B @ occ)[cand]
    any_same = (st.B @ same)[cand]
    t2 = np.where(any_same > 0, 1.0, np.where(any_occ > 0, 0.5, 0.0))
    nb = st.yard.neighbours[cand]
    valid = nb >= 0
    nb_mv = np.where(valid, st.slot_mv[np.where(valid, nb, 0)], -1)
    n_occ = (nb_mv >= 0).sum(1)
    n_same = (nb_mv == mv).sum(1)
    t3 = np.where(n_occ > 0, 1.0 - n_same / np.maximum(n_occ, 1), 0.5)
    t4 = st.entry_norm[cand]
    t5 = st.unverified[cand].astype(float)
    score = w["w1"] * t1 + w["w2"] * t2 + w["w3"] * t3 + w["w4"] * t4 + w.get("prefer_confirmed", 0) * t5
    terms = dict(position_band=t1, fifo_block=t2, zone_mix=t3, entry=t4, unverified=t5, demand_norm=dn, target=target)
    return cand, score, terms, eta


def _terms_at(terms: dict, j: int, eta) -> dict:
    return dict(position_band=round(float(terms["position_band"][j]), 3), fifo_block=float(terms["fifo_block"][j]),
                zone_mix=round(float(terms["zone_mix"][j]), 3), entry=round(float(terms["entry"][j]), 3),
                unverified=bool(terms["unverified"][j]), demand_norm=round(terms["demand_norm"], 3),
                ship_eta_h=None if eta is None else round(eta / 3600, 1), target_dist_norm=round(float(terms["target"]), 3))


def allocate(st: YardState, v: int, w: dict | None = None, effective: dict | None = None,
             mask: np.ndarray | None = None) -> Allocation:
    w = w or weights()
    body = st.v_body[v]
    for k, t in enumerate(st.compatible_types(body)):
        cand, score, terms, eta = score_candidates(st, v, t, w, mask)
        if len(cand) == 0:
            continue
        j = int(np.argmin(score))
        s = int(cand[j])
        a = Allocation(slot=s, slot_id=st.yard.slot_ids[s], slot_type=t, fallback=k > 0, score=round(float(score[j]), 4),
                       terms=_terms_at(terms, j, eta), reason="fallback to larger type" if k > 0 else "")
        if effective:
            occ_t = st.occupancy()[t]
            cap = effective.get(t)
            if cap and occ_t["used"] + 1 > w.get("overflow_utilisation", 0.95) * cap:
                a.overflow = True
                a.overflow_zones = overflow_zones(st, t)
        return a
    return Allocation(slot=None, slot_id=None, slot_type=None, reason=f"no free slot for {body} or larger")


def rank(st: YardState, v: int, k: int = 5, w: dict | None = None, mask: np.ndarray | None = None) -> list[Allocation]:
    """The k best slots for vehicle v over all compatible types (own type first, then larger types),
    best first: the next-best recommendations and the alternatives when a preferred slot is taken."""
    w = w or weights()
    out: list[Allocation] = []
    for kk, t in enumerate(st.compatible_types(st.v_body[v])):
        cand, score, terms, eta = score_candidates(st, v, t, w, mask)
        if len(cand) == 0:
            continue
        order = np.argsort(score)[: k - len(out)]
        for j in order:
            s = int(cand[j])
            out.append(Allocation(slot=s, slot_id=st.yard.slot_ids[s], slot_type=t, fallback=kk > 0,
                                  score=round(float(score[j]), 4), terms=_terms_at(terms, int(j), eta),
                                  reason="fallback to larger type" if kk > 0 else ""))
        if len(out) >= k:
            break
    return out


def overflow_zones(st: YardState, t: str, n: int = 3) -> list:
    free = st.free_mask(t)
    z = st.yard.slot_zone[free]
    if len(z) == 0:
        return []
    u, c = np.unique(z, return_counts=True)
    return [str(x) for x in u[np.argsort(-c)][:n]]


def allocate_random(st: YardState, v: int, rng: np.random.Generator) -> Allocation:
    """Baseline: random free slot of the right type (same compatibility fallback)."""
    for k, t in enumerate(st.compatible_types(st.v_body[v])):
        cand = np.where(st.free_mask(t))[0]
        if len(cand):
            s = int(rng.choice(cand))
            return Allocation(slot=s, slot_id=st.yard.slot_ids[s], slot_type=t, fallback=k > 0, reason="baseline random")
    return Allocation(slot=None, slot_id=None, slot_type=None, reason="no free slot")
