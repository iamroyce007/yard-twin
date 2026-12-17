"""Pickup routing (Requirement 2, output) and truck TAT prediction.

Physical model: a driver walks (or takes the shuttle) from the OBL bay to the car's slot, moves any
cars blocking it, drives the car back to the bay along the lane graph, hands it over, and goes for the
next one. So with the bay as depot the arc costs are

  depot -> j : walk(bay, j) + unpark + relocations(j)
  i -> j     : drive(i, bay) + handover + walk(bay, j) + unpark + relocations(j)
  i -> depot : drive(i, bay) + handover

and the multi-driver problem is a VRP that minimises the makespan (time the last car reaches the bay),
solved with OR-Tools (global span cost). With one driver it is the TSP over the selected slots that
starts and ends at the bay. The truck's loading sequence (last dealer's cars first on) is respected:
each driver fetches the cars in load-sequence order and the ramp loads strictly in that order.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from twin.geo import config

from .state import YardState


@dataclass
class Job:
    v: int
    vin: str
    s: int
    slot_id: str
    line_no: int
    load_seq: int
    walk_m: float
    walk_s: float
    drive_m: float
    drive_s: float
    relocations: int
    dur_s: float


def walk_time(m: float, c: dict) -> float:
    if m > c["shuttle_threshold_m"]:
        return c["shuttle_wait_s"] + m / c["shuttle_speed_ms"]
    return m / c["walk_speed_ms"]


def make_jobs(st: YardState, picks, bay_row: int, c: dict | None = None) -> list[Job]:
    c = c or config()["sim"]
    y = st.yard
    jobs = []
    for pl in picks:
        for v in pl.vins:
            s = int(st.v_slot[v])
            wm = float(y.walk_bay_to_slot_m[bay_row, s])
            dm = float(y.drive_slot_to_bay_m[bay_row, s])
            ds = float(y.drive_slot_to_bay_s[bay_row, s])
            reloc = int(sum(1 for b in y.blockers[s] if st.slot_occ[b] >= 0))
            ws = walk_time(wm, c)
            dur = ws + c["unpark_manoeuvre_s"] + reloc * c["relocation_s"] + ds + c["handover_s"]
            jobs.append(Job(v, st.vin[v], s, y.slot_ids[s], pl.line_no, pl.load_seq, wm, ws, dm, ds, reloc, dur))
    return jobs


def solve_vrp(jobs: list[Job], n_drivers: int, time_limit_s: float = 0.15) -> list[list[int]]:
    """Return job indices per driver minimising the makespan (OR-Tools routing)."""
    n = len(jobs)
    if n == 0:
        return [[] for _ in range(n_drivers)]
    n_drivers = max(1, min(n_drivers, n))
    if n_drivers == 1:
        return [list(range(n))]
    try:
        from ortools.constraint_solver import pywrapcp, routing_enums_pb2
    except ImportError:                       # OR-Tools not installed: longest-job-first balance (never fails)
        return lpt(jobs, n_drivers)
    out_leg = [int(round(j.drive_s)) for j in jobs]                         # drive slot -> bay
    hand = int(round(config()["sim"]["handover_s"]))
    to_slot = [int(round(j.dur_s - j.drive_s - hand)) for j in jobs]       # walk + unpark + relocations
    man = pywrapcp.RoutingIndexManager(n + 1, n_drivers, 0)
    r = pywrapcp.RoutingModel(man)

    def transit(a, b):
        i, j = man.IndexToNode(a), man.IndexToNode(b)
        t = 0
        if i != 0:
            t += out_leg[i - 1] + hand
        if j != 0:
            t += to_slot[j - 1]
        return t

    cb = r.RegisterTransitCallback(transit)
    r.SetArcCostEvaluatorOfAllVehicles(cb)
    r.AddDimension(cb, 0, 10 ** 7, True, "time")
    r.GetDimensionOrDie("time").SetGlobalSpanCostCoefficient(100)
    p = pywrapcp.DefaultRoutingSearchParameters()
    p.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PARALLEL_CHEAPEST_INSERTION
    p.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    p.time_limit.FromMilliseconds(max(10, int(time_limit_s * 1000)))
    sol = r.SolveWithParameters(p)
    if sol is None:
        return lpt(jobs, n_drivers)
    routes = []
    for k in range(n_drivers):
        idx = r.Start(k)
        seq = []
        idx = sol.Value(r.NextVar(idx))
        while not r.IsEnd(idx):
            seq.append(man.IndexToNode(idx) - 1)
            idx = sol.Value(r.NextVar(idx))
        routes.append(seq)
    return routes


def lpt(jobs: list[Job], n_drivers: int) -> list[list[int]]:
    loads = np.zeros(n_drivers)
    routes = [[] for _ in range(n_drivers)]
    for i in sorted(range(len(jobs)), key=lambda i: -jobs[i].dur_s):
        k = int(np.argmin(loads))
        routes[k].append(i)
        loads[k] += jobs[i].dur_s
    return routes


def order_routes(jobs: list[Job], routes: list[list[int]]) -> list[list[int]]:
    """Within each driver: load-sequence order first, then shortest job first (earlier arrivals)."""
    return [sorted(r, key=lambda i: (jobs[i].load_seq, jobs[i].dur_s)) for r in routes]


def round_robin(jobs: list[Job], n_drivers: int) -> list[list[int]]:
    """Baseline: order-line sequence, drivers taken in turn, no optimisation."""
    routes = [[] for _ in range(max(1, n_drivers))]
    for i in range(len(jobs)):
        routes[i % len(routes)].append(i)
    return routes


def schedule(jobs: list[Job], routes: list[list[int]], start_s: float = 0.0, driver_ready: list[float] | None = None) -> dict:
    """Arrival time of every car at the bay (relative seconds) given routes."""
    arr = {}
    ends = []
    for k, r in enumerate(routes):
        t = start_s + (driver_ready[k] if driver_ready else 0.0)
        for i in r:
            t += jobs[i].dur_s
            arr[i] = t
        ends.append(t)
    return dict(arrival=arr, makespan=max(ends) if ends else start_s)


def ramp(jobs: list[Job], arrival: dict, checkin_done: float, c: dict | None = None) -> dict:
    """Strict load-sequence ramp: returns loading end and per-car load times."""
    c = c or config()["sim"]
    order = sorted(arrival, key=lambda i: (jobs[i].load_seq, arrival[i]))
    t = checkin_done
    first = None
    loaded = {}
    for i in order:
        start = max(t, arrival[i])
        first = start if first is None else first
        t = start + c["load_per_car_s"]
        loaded[i] = t
    return dict(load_start=first if first is not None else checkin_done, load_end=t, loaded=loaded)


def plan(st: YardState, picks, bay_row: int, n_drivers: int, optimise: bool = True, c: dict | None = None) -> dict:
    """Jobs + routes + predicted pick / load timeline (relative to the truck reaching its bay)."""
    c = c or config()["sim"]
    jobs = make_jobs(st, picks, bay_row, c)
    if optimise:
        routes = order_routes(jobs, solve_vrp(jobs, n_drivers, c["ortools_time_limit_s"]))
    else:
        routes = round_robin(jobs, n_drivers)
    sch = schedule(jobs, routes)
    rp = ramp(jobs, sch["arrival"], c["truck_checkin_s"], c)
    return dict(jobs=jobs, routes=routes, arrival=sch["arrival"], makespan_s=sch["makespan"], load_end_s=rp["load_end"],
                pred_bay_to_out_s=rp["load_end"] + c["truck_checkout_s"],
                distance_m=sum(j.walk_m + j.drive_m for j in jobs))


def route_output(st: YardState, bay_key, p: dict) -> list[dict]:
    """Per driver: ordered (VIN, slot, path polyline lon/lat, ETA s) for the API / UI."""
    y = st.yard
    g = y.graph
    b = g.idx(bay_key)
    _, pred_walk = g.sssp([b], "walk_m", pred=True)
    out = []
    for k, r in enumerate(p["routes"]):
        stops = []
        for i in r:
            j = p["jobs"][i]
            sn = int(y.slot_node[j.s])
            _, pd = g.sssp([sn], "drive_m", pred=True)
            walk = y.path_ll(g.path_xy(pred_walk[0], b, sn))
            drive = y.path_ll(g.path_xy(pd[0], sn, b))
            stops.append(dict(vin=j.vin, slot_id=j.slot_id, eta_s=round(p["arrival"][i], 1), walk_m=round(j.walk_m, 1),
                              drive_m=round(j.drive_m, 1), relocations=j.relocations, load_seq=j.load_seq,
                              walk_path=walk, drive_path=drive))
        out.append(dict(driver=k + 1, stops=stops))
    return out


def jobs_dict(p: dict) -> list[dict]:
    return [asdict(j) for j in p["jobs"]]
