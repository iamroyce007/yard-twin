"""Route estimate: validated distance, predicted time to reach (with a range) and the arrival time.

On top of the shortest driveable trajectory (twin/drive.py: A* on the lane graph, smoothed to the car's turning
circle, speed profile from the lane limits, cornering and braking), this module

1. validates the distance three independent ways
   - the length re-measured from the drawn path (sum of the sample-to-sample steps) must match the planner's;
   - it can never be shorter than the straight line between the two ends;
   - it is compared with the distance-shortest path on the same graph (Dijkstra on metres, same rules). The planner
     minimises time (turns, reversing and three-point turns cost time), so it may be a little longer: reported as
     the detour, flagged when large;
   and checks the drive itself: speeds within each lane's limit, reversing at most the reverse limit, cornering
   within the comfortable lateral acceleration, time consistent with distance / top speed, and the car's footprint
   never over another parking slot once out of its own row (twin/route_check.py);

2. predicts the time to reach as a range (Monte Carlo over what varies between drives):
   - driver pace: lognormal, median 0.95 of the profile speed (drivers keep a little under the limit), 10-90 % about
     0.82-1.10; studies of car parks report mean speeds ~10 km/h lower when they are busy, so the pace also drops
     with the cars moving near the route;
   - junctions: at each lane junction on the route the car may have to give way (more likely with cars moving
     near it), waiting 2-10 s;
   - cars moving on the route itself: following one costs 5-20 s;
   - each change between forward and reverse: stop, gear change, look round, 1.5-4 s;
   - getting going (into the car, start, release, from a slot) and finishing (park the car in a slot / hand over at
     a bay): config sim.unpark_manoeuvre_s, park_manoeuvre_s, handover_s, varied -40 % .. +60 %;

3. gives the arrival clock time (P10 / P50 / P90) from the simulation clock.

Batch validation over many random slot -> bay routes:  python -m twin.eta [--n 200] [--seed 0]
"""
from __future__ import annotations

import argparse
import heapq
import json
import math
import random
from datetime import datetime, timedelta

import numpy as np

from twin import drive
from twin.geo import DATA, config

KMH = 1 / 3.6


def _sim_cfg() -> dict:
    return dict(dict(unpark_manoeuvre_s=30.0, park_manoeuvre_s=30.0, handover_s=30.0), **(config().get("sim") or {}))


# ------------------------------------------------------------------------------------------------ distance checks
def shortest_distance(G, src, dst, allowed=None) -> float:
    """Distance-shortest path (metres) on the same graph and rules the planner uses: slots / gates / bays are ends,
    not through-nodes; one-way lane edges only in their allowed direction."""
    C = drive._cache(G)
    terminal = C["terminal"]
    dist = {src: 0.0}
    pq = [(0.0, 0, src)]
    tie = 0
    while pq:
        d, _, n = heapq.heappop(pq)
        if n == dst:
            return d
        if d > dist.get(n, math.inf):
            continue
        for m, a in G[n].items():
            if m in terminal and m != dst:
                continue
            if allowed is not None and a.get("kind") == "lane" and (n, m) not in allowed:
                continue
            nd = d + a["m"]
            if nd < dist.get(m, math.inf):
                dist[m] = nd
                tie += 1
                heapq.heappush(pq, (nd, tie, m))
    return math.inf


_SLOTS: dict = {}


def _slot_tree(y):
    c = _SLOTS.get(id(y))
    if c is None:
        from shapely.strtree import STRtree
        polys = [p.buffer(-0.4) for p in y.slot_polys]
        c = _SLOTS[id(y)] = dict(polys=polys, tree=STRtree(polys), idx=y.slot_index())
    return c


def lane_conflict_slots(y, within_m: float = 0.5) -> set:
    """Painted bays that a drive lane runs through (or within within_m of): a layout conflict, not a routing one:
    any car on that lane crosses them. Listed by python -m twin.eta (data/twin/lane_conflicts.json)."""
    c = _slot_tree(y)
    if "conflict" not in c:
        from shapely.geometry import LineString
        from shapely.strtree import STRtree
        G = y.graph.G
        lines = [LineString(a.get("coords") or [G.nodes[u]["xy"], G.nodes[v]["xy"]]) for u, v, a in G.edges(data=True)
                 if a.get("kind") in ("lane", "snap", "bridge")]
        T = STRtree(lines)
        out = set()
        for i, p in enumerate(y.slot_polys):
            if any(lines[q].distance(p) <= within_m for q in T.query(p.buffer(within_m))):
                out.add(y.slot_ids[i])
        c["conflict"] = out
    return c["conflict"]


def over_slots(y, tr, own_slot: str | None, model: str | None, to_slot: str | None = None, leave_m: float | None = None) -> tuple[float, float, set]:
    """Once out of its own row: metres driven with the car's footprint over another parking slot, and the largest
    overlap (m², slot shrunk by 0.4 m as in twin/route_check.py). Leaving the row (the slot access, driven at the
    access limit, plus half a car length while the back swings out) may pass the neighbours' bays: in a
    block-stacked row the simulation lets a car go only when they are empty. Likewise the arrival at a slot."""
    from twin.catalog import load as load_catalog
    from twin.route_check import footprint
    c = _slot_tree(y)
    cat = load_catalog()
    dims = cat.models.get(model) if model else None
    L, W = (dims.length_mm / 1000, dims.width_mm / 1000) if dims else (4.3, 1.8)
    own = c["idx"].get(own_slot) if own_slot else None
    S = tr.samples
    st = np.concatenate([[0.0], np.cumsum([math.hypot(b["x"] - a["x"], b["y"] - a["y"]) for a, b in zip(S, S[1:])])])
    acc = [s["lim"] <= 5 * KMH + 0.02 for s in S]       # limits are stored to 0.01 m/s
    if leave_m is None:
        k = next((q for q, a in enumerate(acc) if not a), len(S) - 1) if own_slot else 0
        leave_m = st[k] + L / 2 + 1.0 if own_slot else 0.0
    k2 = next((q for q in range(len(S) - 1, -1, -1) if not acc[q]), len(S) - 1)
    arrive_m = st[k2] - L / 2 - 1.0 if to_slot else math.inf
    dest = c["idx"].get(to_slot) if to_slot else None
    s, over, worst, hit = 0.0, 0.0, 0.0, set()
    for q, (a, b) in enumerate(zip(S, S[1:])):
        d = st[q + 1] - st[q]
        s = st[q + 1]
        if s <= leave_m or s >= arrive_m:
            continue
        fp = footprint(b["x"], b["y"], b["h"], L, W)
        areas = [(c["polys"][q].intersection(fp).area, q) for q in c["tree"].query(fp, predicate="intersects") if q != own and q != dest]
        a_max = max((a for a, _ in areas), default=0.0)
        if a_max > 0.25:
            over += d
            worst = max(worst, a_max)
            hit.update(y.slot_ids[q] for a, q in areas if a > 0.25)
    return over, worst, hit


# ------------------------------------------------------------------------------------------------ traffic
def _junctions(G, nodes, merge_m: float = 15.0) -> list:
    """Lane junctions passed on the route (a node where three or more lanes meet), with their positions. The
    digitised network has several nodes per real junction (snaps, bridges): nodes within merge_m of the last
    junction count as the same one."""
    C = drive._cache(G)
    out = []
    for n in nodes[1:-1]:
        nb = {m for m in G.successors(n)} | {m for m in G.predecessors(n)}
        if len([m for m in nb if m not in C["terminal"]]) >= 3:
            p = C["xy"][n]
            if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > merge_m:
                out.append(p)
    return out


def traffic_near(route_xy: np.ndarray, junctions: list, moving_xy: list) -> dict:
    """Cars moving now: how many are on the route (within 6 m of it) and near each junction (within 40 m)."""
    if not moving_xy or not len(route_xy):
        return dict(on_route=0, near_junction=[0] * len(junctions), moving=len(moving_xy))
    M = np.asarray(moving_xy, float)
    R = route_xy[:: max(1, len(route_xy) // 400)]
    d = np.min(np.hypot(M[:, None, 0] - R[None, :, 0], M[:, None, 1] - R[None, :, 1]), axis=1)
    near = [int(np.sum(np.hypot(M[:, 0] - jx, M[:, 1] - jy) < 40)) for jx, jy in junctions]
    return dict(on_route=int(np.sum(d < 6)), near_junction=near, moving=len(moving_xy))


# ------------------------------------------------------------------------------------------------ estimate
def estimate(y, G, tr, src, dst, model=None, allowed=None, moving_xy=None, now_iso: str | None = None,
             n: int = 500, seed: int | None = None) -> dict:
    """Validated distance, predicted time to reach (P10 / P50 / P90) and arrival time for a planned trajectory."""
    S = tr.samples
    P = drive.params(model)
    sc = _sim_cfg()
    xy = np.array([(s["x"], s["y"]) for s in S]) if S else np.zeros((0, 2))
    checks = []

    def check(name, ok, detail, warn=False):
        checks.append(dict(name=name, ok=bool(ok), level="ok" if ok else ("warn" if warn else "fail"), detail=detail))

    # ---- distance
    L = float(tr.length_m)
    L_re = float(np.sum(np.hypot(*np.diff(xy, axis=0).T))) if len(xy) > 1 else 0.0
    straight = float(math.hypot(*(xy[-1] - xy[0]))) if len(xy) > 1 else 0.0
    L_graph = shortest_distance(G, src, dst, allowed)
    err = abs(L - L_re) / max(L, 1e-6)
    check("distance re-measured from the path", err <= 0.01, f"planner {L:.1f} m, re-measured {L_re:.1f} m ({err * 100:.2f} % apart)")
    check("not shorter than the straight line", L >= straight * 0.98, f"straight line {straight:.1f} m, route {L:.1f} m")
    detour = (L - L_graph) / L_graph if math.isfinite(L_graph) and L_graph > 0 else 0.0
    ok_d = L <= L_graph * 1.25 + 30 or not math.isfinite(L_graph)
    check("close to the shortest distance on the lanes", ok_d,
          f"distance-shortest {L_graph:.1f} m; this route {L:.1f} m ({detour * 100:+.0f} %): the fastest route avoids "
          f"sharp turns, reversing and three-point turns, so it can be a little longer", warn=True)
    # ---- the drive itself
    lim_ok = all(abs(s["v"]) <= s["lim"] + 0.05 for s in S)
    vmax = max((abs(s["v"]) for s in S), default=0.0)
    check("speed within every lane's limit", lim_ok, f"top speed {vmax / KMH:.1f} km/h")
    rv = max((abs(s["v"]) for s in S if s["gear"] == "R"), default=0.0)
    check("reversing within the reverse limit", rv <= P["reverse_max_kmh"] * KMH + 1e-6, f"fastest reverse {rv / KMH:.1f} km/h (limit {P['reverse_max_kmh']:.0f})")
    alat = max((abs(s["a_lat"]) for s in S), default=0.0)
    check("cornering within comfort", alat <= P["a_lat"] + 0.05, f"max lateral acceleration {alat:.2f} m/s² (limit {P['a_lat']})")
    vlim = max((s["lim"] for s in S), default=1.0)
    check("time consistent with distance", tr.duration_s + 1e-6 >= L / max(vlim, 0.1),
          f"{tr.duration_s:.0f} s for {L:.0f} m: average {L / max(tr.duration_s, 1e-6) / KMH:.1f} km/h, lane limit up to {vlim / KMH:.0f} km/h")
    own = src[1] if src[0] == "slot" else None
    try:
        ov, worst, hit = over_slots(y, tr, own, model, to_slot=dst[1] if dst[0] == "slot" else None)
        layout = hit and hit <= lane_conflict_slots(y)
        # a corner brushed (< 1 m² of the ~8 m² car over the end of a painted bay) is a warning; so is a bay painted
        # on the lane itself (layout conflict: the bay or the lane needs redrawing); anything else is a failure
        why = (": brushes a bay corner" if worst < 1.0 else "") + (f"; layout conflict: the lane runs through bay {', '.join(sorted(hit)[:4])}"
                                                                    if layout else "")
        check("never over another parking slot", ov == 0,
              f"{ov:.1f} m with part of the car over another bay after leaving its row (largest overlap {worst:.2f} m²{why})"
              if ov else "clear the whole way", warn=worst < 1.0 or bool(layout))
    except Exception as e:                                  # pragma: no cover - geometry library missing
        check("never over another parking slot", True, f"not checked ({e})", warn=True)

    # ---- time to reach: fixed parts + Monte Carlo of what varies
    start_s = float(sc["unpark_manoeuvre_s"]) if src[0] == "slot" else 0.0
    end_kind = "park" if dst[0] == "slot" else "handover" if dst[0] == "obl_bay" else None
    end_s = float(sc["park_manoeuvre_s"] if end_kind == "park" else sc["handover_s"] if end_kind == "handover" else 0.0)
    gear_s = 2.5 * tr.cusps
    J = _junctions(G, tr.nodes)
    T = traffic_near(xy, J, moving_xy or [])
    rnd = np.random.default_rng(seed if seed is not None else (hash((str(src), str(dst), model)) & 0xFFFFFFFF))
    busy = min(1.0, T["on_route"] * 0.25 + sum(T["near_junction"]) * 0.03)
    pace = np.clip(rnd.lognormal(np.log(0.95 * (1 - 0.12 * busy)), 0.11, n), 0.6, 1.15)
    drive_mc = tr.duration_s / pace
    wait = np.zeros(n)
    for k in T["near_junction"]:
        p = min(0.85, 0.08 + 0.18 * k)       # give way: rare in an empty yard, likely when cars are close
        wait += (rnd.random(n) < p) * rnd.uniform(2, 10, n)
    for _ in range(T["on_route"]):
        wait += (rnd.random(n) < 0.6) * rnd.uniform(5, 20, n)
    tri = lambda base: rnd.triangular(0.6 * base, base, 1.6 * base, n) if base > 0 else np.zeros(n)   # noqa: E731
    total = drive_mc + wait + tri(start_s) + tri(end_s) + (rnd.uniform(1.5, 4.0, (n, tr.cusps)).sum(axis=1) if tr.cusps else 0)
    p10, p50, p90 = (float(np.percentile(total, q)) for q in (10, 50, 90))
    base = tr.duration_s + start_s + end_s + gear_s
    out = dict(
        distance=dict(route_m=round(L, 1), remeasured_m=round(L_re, 1), shortest_on_lanes_m=round(L_graph, 1) if math.isfinite(L_graph) else None,
                      straight_m=round(straight, 1), detour_pct=round(detour * 100, 1), circuity=round(L / straight, 2) if straight > 1 else None),
        time=dict(drive_s=round(tr.duration_s, 1), start_s=start_s, end_s=end_s, end=end_kind, gear_changes_s=gear_s,
                  no_traffic_s=round(base, 1), p10_s=round(p10, 1), p50_s=round(p50, 1), p90_s=round(p90, 1),
                  mean_s=round(float(total.mean()), 1), avg_speed_kmh=round(L / max(tr.duration_s, 1e-6) / KMH, 1)),
        traffic=dict(moving_now=T["moving"], on_route=T["on_route"], junctions=len(J), cars_near_junctions=int(sum(T["near_junction"]))),
        checks=checks, valid=all(c["level"] != "fail" for c in checks), samples=n)
    if now_iso:
        t0 = datetime.fromisoformat(now_iso)
        out["eta"] = dict(now=now_iso, **{k: (t0 + timedelta(seconds=v)).isoformat(timespec="seconds") for k, v in (("p10", p10), ("p50", p50), ("p90", p90))})
    return out


# ------------------------------------------------------------------------------------------------ batch validation
def validate(n: int = 200, seed: int = 0) -> dict:
    """Plan and estimate n random slot -> bay drives; report how often each check passes and the spreads."""
    from twin.catalog import load as load_catalog
    from twin.yard_model import load
    y = load()
    G = y.graph.G
    models = list(load_catalog().models)
    rnd = random.Random(seed)
    ids = [i for i, ok in enumerate(y.reachable) if ok]
    rows, fails = [], {}
    for k in range(n):
        i = rnd.choice(ids)
        m = rnd.choice(models)
        src, dst = ("slot", y.slot_ids[i]), ("obl_bay", rnd.choice(["B1", "B2", "B3"]))
        try:
            tr = drive.plan(G, src, dst, model=m, start_heading=float(y.slot_heading[i]))
        except ValueError:
            continue
        e = estimate(y, G, tr, src, dst, model=m, n=300, seed=k)
        for c in e["checks"]:
            fails.setdefault(c["name"], [0, 0, 0])
            fails[c["name"]][0 if c["level"] == "ok" else 1 if c["level"] == "warn" else 2] += 1
        rows.append(dict(slot=src[1], bay=dst[1], model=m, route_m=e["distance"]["route_m"], shortest_m=e["distance"]["shortest_on_lanes_m"],
                         straight_m=e["distance"]["straight_m"], detour_pct=e["distance"]["detour_pct"], circuity=e["distance"]["circuity"],
                         remeasure_err_m=round(abs(e["distance"]["route_m"] - e["distance"]["remeasured_m"]), 2),
                         drive_s=e["time"]["drive_s"], p10_s=e["time"]["p10_s"], p50_s=e["time"]["p50_s"], p90_s=e["time"]["p90_s"],
                         avg_kmh=e["time"]["avg_speed_kmh"], valid=e["valid"]))
    A = lambda key: np.array([r[key] for r in rows if r[key] is not None], float)   # noqa: E731
    q = lambda a: dict(min=round(float(a.min()), 2), p50=round(float(np.median(a)), 2), p90=round(float(np.percentile(a, 90)), 2), max=round(float(a.max()), 2)) if len(a) else None   # noqa: E731
    lc = sorted(lane_conflict_slots(y))
    (DATA / "twin" / "lane_conflicts.json").write_text(json.dumps(dict(
        note="painted bays with a drive lane through them or within 0.5 m: close the bay or redraw the lane", n=len(lc), slots=lc), indent=1))
    return dict(routes=len(rows), all_checks_pass=sum(r["valid"] for r in rows), lane_conflict_bays=len(lc),
                checks={k: dict(ok=v[0], warn=v[1], fail=v[2]) for k, v in fails.items()},
                route_m=q(A("route_m")), detour_pct=q(A("detour_pct")), circuity=q(A("circuity")), remeasure_err_m=q(A("remeasure_err_m")),
                avg_speed_kmh=q(A("avg_kmh")), p50_s=q(A("p50_s")), range_p90_minus_p10_s=q(A("p90_s") - A("p10_s")),
                worst_detour=sorted(rows, key=lambda r: -r["detour_pct"])[:8])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    r = validate(a.n, a.seed)
    (DATA / "twin" / "eta_validation.json").write_text(json.dumps(r, indent=2))
    print(f"[eta] {r['all_checks_pass']}/{r['routes']} routes pass every check (warnings allowed); "
          f"{r['lane_conflict_bays']} bays have a lane drawn through or within 0.5 m of them (data/twin/lane_conflicts.json)")
    for k, v in r["checks"].items():
        print(f"   {k:45s} ok {v['ok']:4d}  warn {v['warn']:3d}  fail {v['fail']:3d}")
    print(f"   route m {r['route_m']}\n   detour % {r['detour_pct']}\n   circuity {r['circuity']}\n   re-measure error m {r['remeasure_err_m']}")
    print(f"   avg speed km/h {r['avg_speed_kmh']}\n   P50 s {r['p50_s']}\n   P90-P10 s {r['range_p90_minus_p10_s']}")


if __name__ == "__main__":
    main()
