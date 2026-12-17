"""Dynamic parking control on top of YardState.

  apply(ctx)            evaluate the overlay at the twin clock: closed slots (slot / area closures), slots cut
                        off by road closures, zone capacity caps and slot categories -> st.usable; vehicles in
                        newly closed slots are reallocated (next-best slot, moved by a driver); vehicles whose
                        preferred slot reopened are moved back.
  preview(ctx, spec)    what a closure would do, without changing anything: affected slots, lanes, vehicles and
                        their proposed new slots, slots / bays cut off, detours on reference trips.
  recommend(...)        k best slots for a VIN (next-best), or alternatives around an occupied preferred slot.
  assign(...)           manual override: put a VIN in a chosen slot (checked for conflicts).

st.usable  = base_usable (geometry) & ~closed & reachable under the rules & ~zone at capacity.
A slot in a closure must be emptied; a slot in a zone at capacity just takes no new car.
"""
from __future__ import annotations

import numpy as np
import shapely
from shapely.strtree import STRtree

from engines import allocation as A
from engines.state import V_ASSIGNED, V_PARKED

from .network import Rules


def _slot_tree(yard):
    if not hasattr(yard, "_ops_tree"):
        yard._ops_tree = STRtree(yard.slot_polys)
    return yard._ops_tree


def closed_mask(yard, rules: Rules) -> np.ndarray:
    m = np.zeros(yard.n_slots, bool)
    si = yard.slot_index()
    for s in rules.closed_slots:
        i = si.get(s)
        if i is not None:
            m[i] = True
    tree = _slot_tree(yard)
    for p in rules.closed_polys:
        m[np.asarray(tree.query(p, predicate="intersects"), np.int64)] = True
    return m


def zone_capped(ctx) -> np.ndarray:
    st, y = ctx.st, ctx.yard
    caps = ctx.overlay.doc.get("zone_caps") or {}
    m = np.zeros(y.n_slots, bool)
    if not caps:
        return m
    used = (st.slot_occ >= 0) | (st.slot_res >= 0)
    for z, cap in caps.items():
        zm = y.slot_zone == z
        if int((used & zm).sum()) >= int(cap):
            m |= zm
    return m


def categories(ctx) -> np.ndarray:
    y = ctx.yard
    cat = np.full(y.n_slots, "", dtype="<U16")
    si = y.slot_index()
    for s, c in (ctx.overlay.doc.get("slot_categories") or {}).items():
        i = si.get(s)
        if i is not None:
            cat[i] = c
    return cat


def occupants(st, mask: np.ndarray) -> list[int]:
    """Vehicles parked in or heading to (reserved) the masked slots."""
    idx = np.where(mask)[0]
    vs = [int(st.slot_occ[s]) for s in idx if st.slot_occ[s] >= 0] + [int(st.slot_res[s]) for s in idx if st.slot_res[s] >= 0]
    return sorted(set(vs), key=lambda v: (v not in st.v_reserved_for, float(st.v_entry[v])))


def plan_moves(st, vehicles: list[int], extra_unusable: np.ndarray | None = None, avoid_near=None) -> list[dict]:
    """Dry run: next-best slot for each vehicle in turn (no two get the same slot). Nothing is changed."""
    saved_usable = st.usable.copy()
    taken = []
    out = []
    try:
        if extra_unusable is not None:
            st.usable &= ~extra_unusable
        for v in vehicles:
            a = A.allocate(st, v)
            if a.slot is None:
                out.append(dict(v=v, vin=st.vin[v], from_slot=_sid(st, v), to=None, reason=a.reason or "no free slot"))
                continue
            st.slot_res[a.slot] = -2                     # placeholder: taken in this dry run
            taken.append(a.slot)
            out.append(dict(v=v, vin=st.vin[v], from_slot=_sid(st, v), to=a.slot, to_slot=a.slot_id, slot_type=a.slot_type,
                            fallback=a.fallback, score=a.score))
    finally:
        for s in taken:
            if st.slot_res[s] == -2:
                st.slot_res[s] = -1
        st.usable[:] = saved_usable
    return out


def _sid(st, v):
    s = int(st.v_slot[v])
    return st.yard.slot_ids[s] if s >= 0 else None


def apply(ctx, reason: str = "overlay", auto_move: bool | None = None, user: str = "system") -> dict:
    """Bring st.usable and the tracking view in line with the overlay at the twin clock."""
    st, y, net = ctx.st, ctx.yard, ctx.net
    now = ctx.now_iso()
    rules = ctx.overlay.resolve(now)
    net.set_rules(rules)
    closed = closed_mask(y, rules)
    key = ("reach", rules.signature())
    reach = ctx.cache.get(key)
    if reach is None:
        reach = net.slot_reachability("car", rules)
        ctx.cache.clear()
        ctx.cache[key] = reach
    st.slot_cat = categories(ctx)
    capped = zone_capped(ctx)
    before_closed = ctx.closed.copy() if ctx.closed is not None else np.zeros(y.n_slots, bool)
    usable = st.base_usable & ~closed & reach & ~capped
    newly_closed = closed & ~before_closed
    reopened = before_closed & ~closed
    st.usable[:] = usable
    ctx.closed = closed
    ctx.cut_off = st.base_usable & ~reach & ~closed
    _sync_tracking(ctx)
    auto = ctx.cfg.get("auto_reallocate", True) if auto_move is None else auto_move
    res = dict(version=ctx.overlay.version, closed_slots=int(closed.sum()), cut_off_slots=int(ctx.cut_off.sum()),
               capped_slots=int((capped & st.base_usable).sum()), usable_slots=int(usable.sum()),
               newly_closed=int(newly_closed.sum()), reopened=int(reopened.sum()), moves=[], restored=[], stranded=[])
    # vehicles that must leave closed slots
    evac = occupants(st, closed)
    if evac and auto:
        for m in plan_moves(st, evac):
            if m["to"] is None:
                res["stranded"].append(dict(vin=m["vin"], slot_id=m["from_slot"], reason=m["reason"]))
                continue
            v = m["v"]
            if st.v_slot[v] >= 0 and v not in st.preferred:
                st.preferred[v] = int(st.v_slot[v])
            mv = ctx.move(v, m["to"], kind="reallocation", reason=f"slot closed ({reason})", user=user, evacuate=True)
            if mv:
                res["moves"].append(mv)
    elif evac:
        res["stranded"] += [dict(vin=st.vin[v], slot_id=_sid(st, v), reason="awaiting manual reallocation") for v in evac]
    # vehicles cut off by road closures cannot be driven out: report
    for v in occupants(st, ctx.cut_off):
        res["stranded"].append(dict(vin=st.vin[v], slot_id=_sid(st, v), reason="no route to this slot under current closures"))
    if ctx.cfg.get("restore_preferred", True):
        res["restored"] = restore_preferred(ctx, user=user)
    ctx.publish(dict(k="overlay", version=ctx.overlay.version, closed=int(closed.sum()), cut_off=int(ctx.cut_off.sum()),
                     moves=len(res["moves"]), restored=len(res["restored"]), stranded=len(res["stranded"])))
    return res


def restore_preferred(ctx, user: str = "system") -> list[dict]:
    """Move vehicles back to their preferred slot once it is usable and free again."""
    st = ctx.st
    out = []
    for v, s in list(st.preferred.items()):
        if st.v_status[v] != V_PARKED:
            if st.v_status[v] > V_PARKED:              # picked / loaded / shipped: preference no longer matters
                st.preferred.pop(v, None)
            continue
        if int(st.v_slot[v]) == s:
            st.preferred.pop(v, None)
            continue
        if v in st.v_reserved_for or v in ctx.busy:
            continue
        if st.usable[s] and st.slot_occ[s] == -1 and st.slot_res[s] == -1 and st.yard.slot_type[s] in st.compatible_types(st.v_body[v]):
            mv = ctx.move(v, s, kind="restore", reason="preferred slot available again", user=user)
            if mv:
                st.preferred.pop(v, None)
                out.append(mv)
    return out


def _sync_tracking(ctx):
    tr = ctx.tracking
    if tr is None:
        return
    st = ctx.st
    with tr.lock:
        for i in range(ctx.yard.n_slots):
            cur = tr.slot_status[i]
            if cur in ("OCCUPIED", "RESERVED"):
                continue
            want = "FREE" if st.usable[i] or (st.base_usable[i] and not ctx.closed[i] and not ctx.cut_off[i]) else "BLOCKED"
            if cur != want:
                tr._set_slot(ctx.yard.slot_ids[i], want, None)


def preview(ctx, spec: dict) -> dict:
    """Impact of a closure (or several) before it is applied."""
    from .overlay import normalise_closure
    st, y, net = ctx.st, ctx.yard, ctx.net
    c = normalise_closure(dict(spec, start=None, lifted=False), "preview")
    c["start"] = None
    now = ctx.now_iso()
    base = ctx.overlay.resolve(now)
    after = ctx.overlay.resolve(now, extra=[c])
    closed_before = closed_mask(y, base)
    closed_after = closed_mask(y, after)
    new_closed = closed_after & ~closed_before & st.base_usable
    reach_after = net.slot_reachability("car", after)
    cut = st.usable & ~reach_after & ~closed_after
    lanes = set(c["lane_ids"])
    for p in after.closed_polys[len(base.closed_polys):]:
        lanes |= set(net.lanes_in(p))
    veh = occupants(st, new_closed)
    moves = plan_moves(st, veh, extra_unusable=new_closed | cut)
    val = net.validate(after)
    trips = []
    for b in y.bays:
        for src, cls in ((y.entry, "car"), (y.exit, "truck")):
            r0 = net.route(src, ("obl_bay", b), cls, rules=base)
            r1 = net.route(src, ("obl_bay", b), cls, rules=after)
            trips.append(dict(src=src[1], dst=b, cls=cls, before_m=r0.get("metres"), after_m=r1.get("metres"),
                              ok=r1["ok"], detour_m=round(r1["metres"] - r0["metres"], 1) if r0["ok"] and r1["ok"] else None))
    vin_moves = [dict(vin=m["vin"], from_slot=m["from_slot"], to_slot=m.get("to_slot"), fallback=m.get("fallback"),
                      reason=m.get("reason")) for m in moves]
    return dict(closure=c, affected_slots=[y.slot_ids[i] for i in np.where(new_closed)[0]],
                affected_slot_count=int(new_closed.sum()), affected_lanes=sorted(lanes),
                affected_vehicles=vin_moves, unplaceable=[m for m in vin_moves if not m["to_slot"]],
                slots_cut_off=[y.slot_ids[i] for i in np.where(cut)[0][:300]], slots_cut_off_count=int(cut.sum()),
                stranded_by_road=[st.vin[v] for v in occupants(st, cut)][:200],
                usable_after=int((st.usable & ~new_closed & ~cut).sum()), usable_now=int(st.usable.sum()),
                validation=dict(ok=val["ok"], problems=val["problems"]), trips=trips)


def recommend(ctx, v: int, k: int = 5, near_slot: int | None = None) -> list[dict]:
    """Next-best slots for vehicle v. With near_slot (a preferred slot that is taken or closed): the best
    alternatives ranked by allocation score plus distance from the preferred slot."""
    st, y = ctx.st, ctx.yard
    held = int(st.v_slot[v]) if st.v_slot[v] >= 0 else None
    # rank as if the vehicle's own slot were free (it is moving)
    occ = st.slot_occ[held] if held is not None else None
    res = st.slot_res[held] if held is not None else None
    if held is not None:
        st.slot_occ[held] = -1
        st.slot_res[held] = -1
    try:
        if near_slot is None:
            cands = A.rank(st, v, k)
            out = [_alloc_dict(y, a) for a in cands]
        else:
            cands = A.rank(st, v, max(k * 8, 40))
            p = y.slot_xy[near_slot]
            for a in cands:
                a.terms["metres_from_preferred"] = round(float(np.hypot(*(y.slot_xy[a.slot] - p))), 1)
            sc = np.array([a.score for a in cands]) if cands else np.zeros(0)
            dist = np.array([a.terms["metres_from_preferred"] for a in cands]) if cands else np.zeros(0)
            if len(cands):
                comb = (sc - sc.min()) / max(np.ptp(sc), 1e-9) + dist / max(dist.max(), 1e-9)
                cands = [cands[i] for i in np.argsort(comb)[:k]]
            out = [_alloc_dict(y, a) for a in cands]
    finally:
        if held is not None:
            st.slot_occ[held] = occ
            st.slot_res[held] = res
    return out


def _alloc_dict(y, a) -> dict:
    return dict(slot_id=a.slot_id, slot_type=a.slot_type, zone_id=str(y.slot_zone[a.slot]), score=a.score,
                fallback=a.fallback, terms=a.terms, lonlat=[float(c) for c in y.slot_ll[a.slot]],
                dist_to_obl_m=round(float(y.dist_to_obl_m[a.slot]), 1) if np.isfinite(y.dist_to_obl_m[a.slot]) else None)


def check_slot(ctx, v: int, s: int, force: bool = False) -> list[str]:
    """Reasons a vehicle may not go into slot s (empty list = ok). force waives type, zone-cap and category."""
    st, y = ctx.st, ctx.yard
    errs = []
    if ctx.closed is not None and ctx.closed[s]:
        errs.append(f"{y.slot_ids[s]} is closed")
    elif not st.base_usable[s]:
        errs.append(f"{y.slot_ids[s]} is not usable (unreachable or overlapping another slot)")
    elif ctx.cut_off is not None and ctx.cut_off[s]:
        errs.append(f"{y.slot_ids[s]} cannot be reached under the current road closures")
    if st.slot_occ[s] >= 0 and st.slot_occ[s] != v:
        errs.append(f"{y.slot_ids[s]} is occupied by {st.vin[int(st.slot_occ[s])]}")
    if st.slot_res[s] >= 0 and st.slot_res[s] != v:
        errs.append(f"{y.slot_ids[s]} is reserved for {st.vin[int(st.slot_res[s])]}")
    if not force:
        if y.slot_type[s] not in st.compatible_types(st.v_body[v]):
            errs.append(f"{st.v_body[v]} does not fit a {y.slot_type[s]} slot (force to override)")
        if not st.usable[s] and not errs:
            errs.append(f"{y.slot_ids[s]}'s zone is at capacity (force to override)")
        cat = st.slot_cat[s] if len(st.slot_cat) else ""
        if cat and cat != st.v_cat.get(v, ""):
            errs.append(f"{y.slot_ids[s]} is reserved for category {cat!r} (force to override)")
    return errs


def assign(ctx, v: int, s: int, force: bool = False, reason: str = "manual override", user: str = "system",
           prefer: bool = False) -> dict:
    st = ctx.st
    errs = check_slot(ctx, v, s, force)
    if errs:
        raise ValueError("; ".join(errs))
    if int(st.v_slot[v]) == s and st.v_status[v] in (V_PARKED, V_ASSIGNED):
        return dict(vin=st.vin[v], to_slot=st.yard.slot_ids[s], status="already there")
    if prefer:
        st.preferred[v] = s
    return ctx.move(v, s, kind="manual", reason=reason, user=user) or {}
