"""Affinity scoring: which parked cars should go on a loading truck first.

For a truck at bay b, every parked car that is free to load (not promised to another truck, not held for a
defect, not being moved, reachable under the current road rules) gets terms in 0..1, higher = load sooner:

  distance   1 - drive metres (slot -> bay, current rules) / max over candidates     (proximity to the truck)
  demand     sales rate of the model-variant, normalised (fast movers first)
  newness    1 for a model launched within `new_model_months`, decaying after that   (newer models first)
  orders     best match to an open sales order: exact model+variant+colour 1.0, model+variant 0.6, model 0.3,
             scaled by the order's priority and how soon it is due
  age        days in the yard / max days (FIFO: older cars first)
  blocking   1 - occupied slots in front of it / 3                                    (fewer relocations)

  affinity = sum(w_k * term_k) / sum(w_k)        weights in config ops.affinity.weights (API-overridable)

Cars are ranked by affinity; a loading plan takes the top N (or, with order lines, the top cars matching
each line), then orders them for the carrier deck (engines/carrier.py) and schedules the drivers.
"""
from __future__ import annotations

import math
from datetime import datetime

import numpy as np

from engines.state import V_PARKED

TERMS = ("distance", "demand", "newness", "orders", "age", "blocking")
DEFAULT_WEIGHTS = dict(distance=0.30, demand=0.15, newness=0.10, orders=0.25, age=0.15, blocking=0.05)


def settings(ctx) -> dict:
    a = dict(ctx.cfg.get("affinity") or {})
    a["weights"] = dict(DEFAULT_WEIGHTS, **(a.get("weights") or {}))
    a.setdefault("new_model_months", 12)
    a.setdefault("model_launch", {})
    if ctx.affinity_override:
        o = ctx.affinity_override
        a["weights"] = dict(a["weights"], **(o.get("weights") or {}))
        for k in ("new_model_months", "model_launch"):
            if k in o:
                a[k] = o[k] if k != "model_launch" else dict(a["model_launch"], **o[k])
    return a


def model_age_months(launch: str | None, now_iso: str) -> float | None:
    if not launch:
        return None
    try:
        a = datetime.fromisoformat(str(launch)[:10])
        b = datetime.fromisoformat(now_iso[:10])
    except ValueError:
        return None
    return (b - a).days / 30.44


def newness(age_m: float | None, thr: float) -> float:
    if age_m is None:
        return 0.0
    if age_m <= thr:
        return 1.0
    return float(math.exp(-(age_m - thr) / max(thr, 1.0)))


def open_orders(ctx) -> list[dict]:
    from .store import q
    return q(ctx.pcon, "SELECT * FROM sales_orders WHERE status='OPEN' AND qty > allocated ORDER BY priority DESC, due_ts")


def order_term(model, variant, colour, orders, now_iso) -> tuple[float, str | None]:
    best, ref = 0.0, None
    for o in orders:
        if o["model"] != model:
            continue
        if o.get("variant") and o["variant"] != variant:
            m = 0.3
        elif o.get("colour") and o["colour"] != colour:
            m = 0.6
        else:
            m = 1.0 if o.get("colour") else (0.6 if o.get("variant") else 0.3)
        pr = 0.6 + 0.2 * (min(max(int(o.get("priority") or 1), 1), 3) - 1)
        urg = 1.0
        if o.get("due_ts"):
            try:
                days = (datetime.fromisoformat(o["due_ts"][:19]) - datetime.fromisoformat(now_iso[:19])).total_seconds() / 86400
                urg = 1.0 if days <= 1 else max(0.5, 1.0 - (days - 1) / 14)
            except ValueError:
                pass
        s = m * pr * urg
        if s > best:
            best, ref = s, f"{o['order_id']}/{o['line_no']}"
    return best, ref


def candidates(ctx, exclude: set | None = None) -> np.ndarray:
    st = ctx.st
    n = st.n_vehicles
    ok = st.v_status[:n] == V_PARKED
    idx = np.where(ok)[0]
    ex = exclude or set()
    cut = ctx.cut_off if ctx.cut_off is not None else np.zeros(ctx.yard.n_slots, bool)
    return np.array([v for v in idx if v not in st.v_reserved_for and v not in st.v_defect and v not in ctx.busy
                     and v not in ex and not cut[st.v_slot[v]]], np.int64)


def score(ctx, bay: str, weights: dict | None = None, exclude: set | None = None, model: str | None = None) -> dict:
    """Affinity of every loadable car for a truck at `bay`. Returns arrays (vidx sorted best first) + terms."""
    st, y = ctx.st, ctx.yard
    a = settings(ctx)
    w = dict(a["weights"], **(weights or {}))
    cand = candidates(ctx, exclude)
    if model:
        cand = np.array([v for v in cand if st.v_model[v] == model], np.int64)
    if len(cand) == 0:
        return dict(vidx=cand, affinity=np.zeros(0), terms={}, weights=w, order_ref=[], drive_m=np.zeros(0))
    slots = st.v_slot[cand]
    dm, ds = ctx.bay_distances(bay)
    d = dm[slots]
    fin = np.isfinite(d)
    cand, slots, d = cand[fin], slots[fin], d[fin]
    now = ctx.now_iso()
    dmax = max(float(d.max()) if len(d) else 1.0, 1.0)
    t_dist = 1.0 - d / dmax
    t_dem = np.array([st.demand_norm.get(int(st.v_mv[v]), 0.5) for v in cand])
    launch = a["model_launch"]
    t_new = np.array([newness(model_age_months(launch.get(st.v_model[v]), now), float(a["new_model_months"])) for v in cand])
    orders = open_orders(ctx)
    ot = [order_term(st.v_model[v], st.v_variant[v], st.v_colour[v], orders, now) for v in cand]
    t_ord = np.array([o[0] for o in ot])
    ages = ctx.now_s() - st.v_entry[cand]
    t_age = ages / max(float(ages.max()), 1.0)
    occ = st.slot_occ
    reloc = np.array([sum(1 for b in y.blockers[s] if occ[b] >= 0) for s in slots])
    t_blk = 1.0 - np.minimum(reloc, 3) / 3.0
    T = dict(distance=t_dist, demand=t_dem, newness=t_new, orders=t_ord, age=t_age, blocking=t_blk)
    wsum = sum(max(float(w.get(k, 0)), 0) for k in TERMS) or 1.0
    aff = sum(max(float(w.get(k, 0)), 0) * T[k] for k in TERMS) / wsum
    order = np.argsort(-aff, kind="stable")
    return dict(vidx=cand[order], affinity=aff[order], terms={k: v[order] for k, v in T.items()}, weights=w,
                order_ref=[ot[i][1] for i in order], drive_m=d[order], relocations=reloc[order])


def ranked_rows(ctx, sc: dict, limit: int = 50) -> list[dict]:
    st, y = ctx.st, ctx.yard
    out = []
    for i, v in enumerate(sc["vidx"][:limit]):
        v = int(v)
        out.append(dict(rank=i + 1, vin=st.vin[v], model=st.v_model[v], variant=st.v_variant[v], colour=st.v_colour[v],
                        slot_id=y.slot_ids[int(st.v_slot[v])], affinity=round(float(sc["affinity"][i]), 4),
                        drive_m=round(float(sc["drive_m"][i]), 1), relocations=int(sc["relocations"][i]),
                        order=sc["order_ref"][i],
                        terms={k: round(float(sc["terms"][k][i]), 3) for k in TERMS}))
    return out


def select(ctx, bay: str, n: int, lines: list[dict] | None = None, weights: dict | None = None,
           exclude: set | None = None) -> dict:
    """Pick the cars for one truck: top-n by affinity, or per order line the best-affinity cars that match it."""
    sc = score(ctx, bay, weights, exclude)
    st = ctx.st
    chosen, short = [], []
    if lines:
        used = set()
        for ln in lines:
            need = int(ln.get("qty", 1))
            for i, v in enumerate(sc["vidx"]):
                if need == 0:
                    break
                v = int(v)
                if v in used or st.v_model[v] != ln["model"]:
                    continue
                if ln.get("variant") and st.v_variant[v] != ln["variant"]:
                    continue
                if ln.get("colour") and st.v_colour[v] != ln["colour"]:
                    continue
                used.add(v)
                chosen.append((i, v))
                need -= 1
            if need:
                short.append(dict(line=ln, missing=need))
        chosen = chosen[:n] if n else chosen
    else:
        chosen = [(i, int(v)) for i, v in enumerate(sc["vidx"][:n])]
    return dict(score=sc, chosen=chosen, shortages=short)
