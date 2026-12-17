"""Conflict detection: duplicate assignments, parking conflicts, movement conflicts.

Prevention happens where changes are made: a slot is reserved the moment a car is allocated or moved
(nothing else can take it), a car in an active move cannot get a second move, a VIN promised to a truck
cannot be planned onto another, credits of VINs already in the yard are rejected. `scan` is the audit:
it checks the live state for anything that still slipped through (sensor disagreements, manual edits).

Checks
  state       slot holds a car whose record points elsewhere; car record points at a slot holding another
  sensors     tracking says a slot holds VIN A while the state says VIN B (wrong-slot parking not yet resolved)
  trucks      a VIN on two trucks' lists; a defective VIN promised to a truck
  closures    cars parked in closed slots or slots cut off by road closures
  moves       two active moves to one slot; head-on: two active moves using the same lane segment in
              opposite directions; an active move whose route now crosses a closure
"""
from __future__ import annotations

from collections import defaultdict

import numpy as np

from engines.state import V_ASSIGNED, V_NAMES, V_PARKED


def scan(ctx) -> dict:
    st, y = ctx.st, ctx.yard
    out = defaultdict(list)
    n = st.n_vehicles
    for s in np.where(st.slot_occ >= 0)[0]:
        v = int(st.slot_occ[s])
        if int(st.v_slot[v]) != s or st.v_status[v] != V_PARKED:
            out["state"].append(dict(slot_id=y.slot_ids[s], vin=st.vin[v], text=f"{y.slot_ids[s]} holds {st.vin[v]} but its "
                                     f"record says {V_NAMES[int(st.v_status[v])]} in {_sid(y, st.v_slot[v])}"))
    for s in np.where(st.slot_res >= 0)[0]:
        v = int(st.slot_res[s])
        if int(st.v_slot[v]) != s or st.v_status[v] != V_ASSIGNED:
            out["state"].append(dict(slot_id=y.slot_ids[s], vin=st.vin[v], text=f"{y.slot_ids[s]} reserved for {st.vin[v]} which is "
                                     f"{V_NAMES[int(st.v_status[v])]} in {_sid(y, st.v_slot[v])}"))
    if ctx.tracking is not None:
        tr = ctx.tracking
        for i in np.where(st.slot_occ >= 0)[0]:
            tv = tr.slot_vin[i]
            sv = st.vin[int(st.slot_occ[i])]
            if tr.slot_status[i] == "OCCUPIED" and tv and tv != sv:
                out["sensors"].append(dict(slot_id=y.slot_ids[i], vin=sv, text=f"{y.slot_ids[i]}: sensors see {tv}, plan says {sv}"))
    on_truck = defaultdict(list)
    for t in ctx.trucks.t.values():
        if t["status"] in ("DEPARTED", "CANCELLED", "BROKEN"):
            continue
        for x in t["cars"]:
            on_truck[x["vin"]].append(t["truck_id"])
    for vin, ts in on_truck.items():
        if len(ts) > 1:
            out["trucks"].append(dict(vin=vin, text=f"{vin} is on trucks {', '.join(ts)}"))
    for v, d in st.v_defect.items():
        if v in st.v_reserved_for:
            out["trucks"].append(dict(vin=st.vin[v], text=f"{st.vin[v]} is held for a defect but promised to {st.v_reserved_for[v]}"))
    if ctx.closed is not None:
        for s in np.where(ctx.closed & (st.slot_occ >= 0))[0]:
            v = int(st.slot_occ[s])
            if v not in ctx.busy:
                out["closures"].append(dict(slot_id=y.slot_ids[s], vin=st.vin[v], text=f"{st.vin[v]} still parked in closed slot {y.slot_ids[s]}"))
        for s in np.where(ctx.cut_off & (st.slot_occ >= 0))[0]:
            v = int(st.slot_occ[s])
            out["closures"].append(dict(slot_id=y.slot_ids[s], vin=st.vin[v], text=f"{st.vin[v]} in {y.slot_ids[s]} has no route out"))
    out["moves"] += move_conflicts(ctx)
    total = sum(len(v) for v in out.values())
    return dict(ok=total == 0, total=total, by_type={k: len(v) for k, v in out.items()}, items=dict(out))


def move_conflicts(ctx) -> list[dict]:
    y, net = ctx.yard, ctx.net
    res = []
    by_slot = defaultdict(list)
    edges = {}
    on, _ = net.edge_state("car")
    for m in ctx.active.values():
        by_slot[m["to_slot"]].append(m["vin"])
        nodes = m.get("route_nodes") or []
        for a, b in zip(nodes, nodes[1:]):
            e = net.edge_of.get((a, b))
            if e is None:
                continue
            if net.is_lane[e]:
                edges.setdefault((a, b), []).append(m["vin"])
            if not on[e] and not m["kind"] == "reallocation":
                res.append(dict(vin=m["vin"], text=f"{m['vin']}'s route now crosses a closed or restricted segment "
                                f"({net.elane[e] or net.ekind[e]})"))
                break
    for s, vins in by_slot.items():
        if len(vins) > 1:
            res.append(dict(slot_id=s, text=f"{len(vins)} moves heading to {s}: {', '.join(vins)}"))
    seen = set()
    for (a, b), vins in edges.items():
        opp = edges.get((b, a))
        if opp and (b, a) not in seen:
            seen.add((a, b))
            res.append(dict(lane_id=net.elane[net.edge_of[(a, b)]], text=f"head-on: {vins[0]} and {opp[0]} on lane "
                            f"{net.elane[net.edge_of[(a, b)]]} in opposite directions"))
    return res


def check_move(ctx, v: int, s: int) -> list[str]:
    """Would moving vehicle v to slot s conflict with anything now? (empty = no)"""
    st, y = ctx.st, ctx.yard
    errs = []
    if v in ctx.busy:
        errs.append(f"{st.vin[v]} is already being moved")
    if any(m["to_slot"] == y.slot_ids[s] for m in ctx.active.values()):
        errs.append(f"another move is heading to {y.slot_ids[s]}")
    if v in st.v_reserved_for:
        errs.append(f"{st.vin[v]} is promised to truck {st.v_reserved_for[v]}")
    return errs


def _sid(y, s):
    return y.slot_ids[int(s)] if s >= 0 else "no slot"
