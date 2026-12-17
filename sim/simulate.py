"""Discrete-event simulation of the yard (SimPy), headless or in accelerated real time.

  python -m sim.simulate --compare            30 days, optimised vs baseline -> reports/kpi_comparison.md
  python -m sim.simulate --policy optimised --days 2
  python -m sim.simulate --sweep-utilisation  occupancy 70-100 % -> TAT / FIFO curve (capacity add-on 4.5)

Processes
  car    VDS entry -> allocation (reserve) -> inbound driver drives entry->slot -> PARKED -> walks back
         (with probability sim.p_wrong_slot the driver parks in a neighbouring free slot: a wrong-slot event)
  truck  TRUCK_IN at the truck gate -> waits for a loading position on an OBL bay -> pick list (FIFO or
         baseline) -> drives to the bay -> drivers fetch the cars (routes from the policy) -> ramp loads in
         load-sequence order -> paperwork -> TRUCK_OUT
Every state change calls `emit(event)`; in live mode cars also emit MOVE positions along their graph
paths, which the mock sensor sources (tracking/sources.py) turn into SCAN / RFID / UWB / GPS / CAMERA
events with noise and dropout.
"""
from __future__ import annotations

import argparse
import json
import math
import time
from collections import defaultdict
from datetime import datetime, timedelta

import numpy as np
import simpy

from engines import kpis, pick, routing
from engines.pick import PickLine
from engines.baseline import Baseline, Optimised
from engines.state import V_LOADED, V_PARKED, V_SHIPPED, YardState
from twin.geo import DATA, ROOT, config, heading_from_vec, utm_to_ll
from twin.yard_model import YardModel, load as load_yard

from .generate import read

OUT = DATA / "sim"


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s)


def manual_picks(st, vidx: list[int]):
    inv = {code: key for key, code in st.mvc_codes.items()}
    out = []
    for seq, v in enumerate(vidx, 1):
        if st.v_status[v] != V_PARKED:
            continue
        m, var, col = inv.get(int(st.v_mvc[v]), ("?", "?", "?"))
        out.append(PickLine(seq, m, var, col, 1, seq, [v]))
    return out


class Sim:
    def __init__(self, policy, yard: YardModel | None = None, days: int | None = None, emit=None, realtime: float | None = None,
                 overrides: dict | None = None, initial_fill: float | None = None, seed: int | None = None,
                 paced: bool = False):
        self.cfg = config()
        self.c = dict(self.cfg["sim"], **(overrides or {}))
        self.policy = policy
        self.yard = yard or load_yard()
        self.days = days or self.c["days"]
        self.t0 = _ts(self.c["start"])
        self.emit_cb = emit
        self.live = emit is not None and (realtime is not None or paced)
        self.rng = np.random.default_rng(self.cfg["seed"] if seed is None else seed)
        if realtime and not paced:
            self.env = simpy.rt.RealtimeEnvironment(factor=1.0 / realtime, strict=False)
        else:
            self.env = simpy.Environment()
        demand = {(r["model"], r["variant"]): float(r["avg_daily_dispatch"]) for r in read("model_demand")}
        self.st = YardState(self.yard, demand)
        self.rec = dict(trucks=[], picks=[], allocs=[], alerts=[], snapshots=[], policy=policy.name)
        self.in_drivers = simpy.Resource(self.env, self.c["drivers_inbound"])
        self.out_drivers = simpy.Resource(self.env, self.c["drivers_outbound"])
        self.free_pos = {b: int(self.c["bay_positions"]) for b in self.yard.bays}
        self.bay_wait: list = []
        self.truck_rows = read("trucks")
        cap_override = self.c.get("truck_capacity_override")
        orders = defaultdict(list)
        for o in read("orders"):
            orders[o["truck_id"]].append(dict(o, qty=int(o["qty"]), line_no=int(o["line_no"]),
                                              load_seq=int(o.get("load_seq") or 1)))
        if cap_override:
            for t in self.truck_rows:
                t["capacity"] = cap_override
                tot = 0
                keep = []
                for ln in orders[t["truck_id"]]:
                    q = min(ln["qty"], cap_override - tot)
                    if q > 0:
                        keep.append(dict(ln, qty=q))
                        tot += q
                orders[t["truck_id"]] = keep
        self.orders = orders
        self.fixed: dict[str, list[int]] = {}           # truck id -> exact vehicle indices (manual loading)
        # order book -> per model-variant-colour unit due times (truck arrival), for FIFO ship-time positioning
        units = defaultdict(list)
        t_in = {t["truck_id"]: self.sec(t["truck_in_ts"]) for t in self.truck_rows}
        for tid, lines in orders.items():
            for ln in lines:
                units[(ln["model"], ln["variant"], ln["colour"])] += [t_in.get(tid, 0.0)] * ln["qty"]
        self.st.set_orders(units, days=max(1.0, (max(t_in.values(), default=0) - min(t_in.values(), default=0)) / 86400),
                           lookahead_days=self.cfg["allocation"].get("order_lookahead_days", 3))
        self.initial = read("initial_stock")
        self.arrivals = read("arrivals")
        self.initial_fill = initial_fill
        self.end = self.days * 86400.0
        self.positions: dict[int, tuple] = {}

    # ---------------------------------------------------------------- helpers
    def sec(self, iso: str) -> float:
        return (_ts(iso) - self.t0).total_seconds()

    def iso(self, s: float) -> str:
        return (self.t0 + timedelta(seconds=float(s))).isoformat(timespec="seconds")

    def emit(self, etype: str, vin=None, slot=None, xy=None, heading=None, **payload):
        if self.emit_cb is None:
            return
        e = dict(ts=self.iso(self.env.now), t=self.env.now, event_type=etype, vin=vin,
                 slot_id=self.yard.slot_ids[slot] if isinstance(slot, (int, np.integer)) and slot >= 0 else slot,
                 source="SIM", payload=payload or None)
        if xy is not None:
            lon, lat = utm_to_ll(xy[0], xy[1])
            e.update(lon=float(lon), lat=float(lat), x=float(xy[0]), y=float(xy[1]))
        if heading is not None:
            e["heading"] = round(float(heading), 1)
        self.emit_cb(e)

    def alert(self, kind: str, **kw):
        self.rec["alerts"].append(dict(t=self.env.now, type=kind, **kw))
        self.emit("ALERT", vin=kw.get("vin"), slot=kw.get("slot"), alert=kind, **{k: v for k, v in kw.items() if k not in ("vin", "slot")})

    def path(self, a_key, b_key, mode="drive_m", cls: str = "car") -> list:
        net = getattr(self, "net", None)                 # ops layer: routes follow closures and lane rules
        if net is not None and mode == "drive_m":
            xy = net.path_xy(a_key, b_key, cls)
            if xy:
                return xy
        g = self.yard.graph
        a, b = g.idx(a_key), g.idx(b_key)
        _, pred = g.sssp([a], mode, pred=True)
        return g.path_xy(pred[0], a, b)

    def drive_to(self, vin: str, a_key, b_key, budget: float, start_heading=None, step_s: float = 1.0):
        """Live mode: drive a car on the Phase 5 trajectory (twin/drive.py) and emit MOVE samples with speed,
        gear and steering; then wait out the rest of `budget` (manoeuvring). Falls back to the plain path."""
        from twin import drive
        if not hasattr(self, "_vin_model"):
            self._vin_model = {r["vin"]: r.get("model") for r in list(self.initial) + list(self.arrivals)}
        try:
            net = getattr(self, "net", None)
            G = net.digraph("car") if net is not None else self.yard.graph.G
            tr = drive.plan(G, a_key, b_key, model=self._vin_model.get(vin), start_heading=start_heading)
        except (ValueError, KeyError):
            yield from self.move_along(vin, self.path(a_key, b_key), budget)
            return
        t_prev, next_emit = 0.0, 0.0
        for smp in tr.samples:
            if smp["t"] + 1e-9 < next_emit and smp is not tr.samples[-1]:
                continue
            if smp["t"] > t_prev:
                yield self.env.timeout(smp["t"] - t_prev)
                t_prev = smp["t"]
            self.emit("MOVE", vin=vin, xy=(smp["x"], smp["y"]), heading=smp["h"], kind="car", exact=True,
                      v=smp["v"], gear=smp["gear"], steer=smp["steer"])
            next_emit = smp["t"] + step_s
        if budget > tr.duration_s:
            yield self.env.timeout(budget - tr.duration_s)

    def move_along(self, vin: str, xy: list, duration: float, kind: str = "car", step_s: float = 4.0):
        """Live mode: emit MOVE positions along a polyline for `duration` sim-seconds."""
        if not self.live or len(xy) < 2 or duration <= 0:
            yield self.env.timeout(max(duration, 0))
            return
        pts = np.array(xy)
        seg = np.hypot(*np.diff(pts, axis=0).T)
        cum = np.concatenate([[0], np.cumsum(seg)])
        L = cum[-1] if cum[-1] > 0 else 1.0
        n = max(2, int(duration / step_s))
        for k in range(1, n + 1):
            yield self.env.timeout(duration / n)
            d = L * k / n
            i = min(int(np.searchsorted(cum, d, side="right")) - 1, len(seg) - 1)
            f = 0 if seg[i] == 0 else (d - cum[i]) / seg[i]
            p = pts[i] + f * (pts[i + 1] - pts[i])
            h = heading_from_vec(*(pts[i + 1] - pts[i]))
            self.emit("MOVE", vin=vin, xy=p, heading=h, kind=kind)

    # ---------------------------------------------------------------- initial stock
    def seed_stock(self):
        rows = self.initial
        if self.initial_fill is not None:
            target = int(self.initial_fill * self.yard.reachable.sum())
            rows = list(rows)
            # scale the initial stock to the requested fill (resample with replacement, keep ages)
            if target > len(rows):
                extra = [dict(r, vin=r["vin"][:-6] + f"{900000 + k:06d}") for k, r in
                         enumerate(self.rng.choice(rows, target - len(rows)))]
                from twin.db import vin_check_digit
                for r in extra:
                    v = r["vin"]
                    r["vin"] = v[:8] + vin_check_digit(v) + v[9:]
                rows = sorted(rows + extra, key=lambda r: r["vds_entry_ts"])
            else:
                idx = np.sort(self.rng.choice(len(rows), target, replace=False))
                rows = [rows[i] for i in idx]
        dropped = 0
        for r in rows:
            v = self.st.add_vehicle(r["vin"], r["model"], r["variant"], r["colour"], r["body_type"], self.sec(r["vds_entry_ts"]),
                                    self.sec(r["production_ts"]) if r.get("production_ts") else None)
            self.st.now = self.env.now
            a = self.policy.allocate(self.st, v)
            if a.slot is None:
                dropped += 1
                continue
            self.st.reserve(a.slot, v)
            self.st.park(v)
        self.rec["initial"] = dict(cars=len(rows) - dropped, dropped=dropped)

    # ---------------------------------------------------------------- processes
    def admit(self, r: dict, v: int | None = None):
        """Synchronous part of an arrival: register the VIN and try to allocate + reserve a slot.
        Returns (v, allocation | None, ms)."""
        st, y = self.st, self.yard
        if v is None:
            v = st.add_vehicle(r["vin"], r["model"], r["variant"], r["colour"], r["body_type"], self.env.now,
                               self.sec(r["production_ts"]) if r.get("production_ts") else None)
            from twin.db import roof_colour
            self.emit("VDS_ENTRY", vin=r["vin"], xy=y.points[y.entry], model=r["model"], variant=r["variant"],
                      colour=r["colour"], body_type=r["body_type"], roof_colour=roof_colour(r["model"], r["colour"]))
        t0 = time.perf_counter()
        st.now = self.env.now
        a = self.policy.allocate(st, v)
        ms = (time.perf_counter() - t0) * 1000
        if a.slot is None:
            return v, None, ms
        s = a.slot
        st.reserve(s, v)
        self.rec["allocs"].append(dict(t=self.env.now, vin=r["vin"], slot=y.slot_ids[s], distance_m=float(y.drive_entry_to_slot_m[s]),
                                       fallback=a.fallback, overflow=a.overflow, ms=ms))
        self.emit("SLOT_ASSIGNED", vin=r["vin"], slot=s, score=a.score, fallback=a.fallback, overflow=a.overflow,
                  path=y.path_ll(self.path(y.entry, ("slot", y.slot_ids[s]))) if self.live else None)
        occ = st.occupancy()[a.slot_type]
        for thr in sorted(self.cfg["alerts"]["type_full_warn"], reverse=True):
            if occ["utilisation"] >= thr:
                if self.rng.random() < 0.02:          # rate-limit repeated warnings
                    self.alert("TYPE_NEARLY_FULL", slot_type=a.slot_type, utilisation=occ["utilisation"], threshold=thr)
                break
        return v, a, ms

    def car(self, r: dict):
        env = self.env
        t = self.sec(r["vds_entry_ts"])
        if t > env.now:
            yield env.timeout(t - env.now)
        v, a, _ = self.admit(r)
        while a is None:
            self.alert("YARD_FULL", vin=r["vin"], body_type=r["body_type"])
            yield env.timeout(600)
            v, a, _ = self.admit(r, v)
        yield from self.drive_and_park(r, v, a.slot)

    def drive_and_park(self, r: dict, v: int, s: int):
        env, st, y, c = self.env, self.st, self.yard, self.c
        with self.in_drivers.request() as req:
            yield req
            travel = float(y.drive_entry_to_slot_s[s]) + c["park_manoeuvre_s"]
            if self.live:
                yield from self.drive_to(r["vin"], y.entry, ("slot", y.slot_ids[s]), travel)
            else:
                yield env.timeout(travel)
            actual = s
            if self.rng.random() < c.get("p_wrong_slot", 0.0):
                nb = [int(j) for j in y.neighbours[s] if j >= 0 and st.slot_occ[j] == -1 and st.slot_res[j] == -1
                      and y.slot_type[j] == y.slot_type[s]]
                if nb:
                    actual = nb[0]
            if actual != s:
                st.slot_res[s] = -1
                st.slot_mv[s] = -1
                st.slot_mvc[s] = -1
                st.park(v, actual)
                self.alert("WRONG_SLOT", vin=r["vin"], slot=actual, planned=y.slot_ids[s])
            else:
                st.park(v)
            self.emit("PARKED", vin=r["vin"], slot=actual, xy=tuple(y.slot_xy[actual]), heading=float(y.slot_heading[actual]))
            yield env.timeout(routing.walk_time(float(y.walk_entry_to_slot_m[actual]), c))

    def driver_route(self, truck_id: str, jobs: list, route: list, arrived: dict, bay_key):
        env, st, y, c = self.env, self.st, self.yard, self.c
        with self.out_drivers.request() as req:
            yield req
            for i in route:
                j = jobs[i]
                v = j.v
                s = int(st.v_slot[v])
                yield env.timeout(j.walk_s + c["unpark_manoeuvre_s"] + j.relocations * c["relocation_s"])
                st.unpark(v)
                self.emit("PICKED", vin=j.vin, slot=s, truck_id=truck_id, xy=tuple(y.slot_xy[s]))
                t_start = env.now - j.walk_s - c["unpark_manoeuvre_s"] - j.relocations * c["relocation_s"]
                if self.live:
                    yield from self.drive_to(j.vin, ("slot", y.slot_ids[s]), bay_key, j.drive_s,
                                             start_heading=float(y.slot_heading[s]))
                else:
                    yield env.timeout(j.drive_s)
                yield env.timeout(c["handover_s"])
                self.rec["picks"].append(dict(t=env.now, truck=truck_id, vin=j.vin, distance_m=j.walk_m + j.drive_m,
                                              time_s=env.now - t_start, relocations=j.relocations,
                                              dwell_d=(env.now - st.v_entry[v]) / 86400))
                arrived[i].succeed()

    def truck(self, row: dict):
        env, st, y, c = self.env, self.st, self.yard, self.c
        t = self.sec(row["truck_in_ts"])
        if t > env.now:
            yield env.timeout(t - env.now)
        tid = row["truck_id"]
        lines = self.orders.get(tid, [])
        ordered = len(self.fixed[tid]) if tid in self.fixed else sum(l["qty"] for l in lines)
        rec = dict(truck_id=tid, capacity=int(row["capacity"]), ordered=ordered, t_in=env.now, manual=tid in self.fixed)
        gate = y.exit
        self.emit("TRUCK_IN", vin=None, xy=y.points[gate], truck_id=tid, carrier=row["carrier"], capacity=rec["capacity"])
        while not any(n > 0 for n in self.free_pos.values()):
            ev = env.event()
            self.bay_wait.append(ev)
            yield ev
        free = [b for b, n in self.free_pos.items() if n > 0]
        n_dr = max(1, min(c["max_drivers_per_truck"], rec["ordered"]))
        if tid in self.fixed:                            # manual loading: the user's VINs, in the user's order
            picks = manual_picks(st, self.fixed[tid])

            def makespan(b):
                js = routing.make_jobs(st, picks, y.bay_index(b), c)
                return routing.schedule(js, routing.lpt(js, max(1, min(n_dr, len(js)))))["makespan"]
            bay = min(free, key=makespan)
        else:
            bay, picks = self.policy.choose_bay(st, lines, free, n_dr, c)
        self.free_pos[bay] -= 1
        rec.update(t_bay=env.now, bay=bay)
        vins = [v for pl in picks for v in pl.vins]
        rec["fifo_violations"] = pick.fifo_violations(st, vins)
        for v in vins:
            st.v_reserved_for[v] = tid
        short = [pl for pl in picks if pl.shortage]
        rec["shortage_lines"] = len(short)
        rec["shortage_cars"] = sum(pl.shortage for pl in short)
        for pl in short:
            self.alert("SHORTAGE", truck_id=tid, model=pl.model, variant=pl.variant, colour=pl.colour, missing=pl.shortage,
                       suggestions=pl.suggestions[:2])
        bay_key = ("obl_bay", bay)
        to_bay = y.truck_gate_to_bay_m.get(bay, 300.0) / (c["truck_speed_kmh"] / 3.6)
        if self.live:
            yield from self.move_along(tid, self.path(gate, bay_key, cls="truck"), to_bay, kind="truck", step_s=6)
        else:
            yield env.timeout(to_bay)
        rec["t_at_bay"] = env.now
        row_i = y.bay_index(bay)
        plan = self.policy.routes(st, picks, row_i, n_dr, c)
        rec["pred_bay_to_out_s"] = plan["pred_bay_to_out_s"]
        jobs = plan["jobs"]
        self.emit("TRUCK_IN", vin=None, xy=y.points[bay_key], truck_id=tid, bay=bay, stage="at_bay",
                  routes=[[jobs[i].vin for i in r] for r in plan["routes"]],
                  pred_tat_s=round(env.now - rec["t_in"] + plan["pred_bay_to_out_s"], 1))
        arrived = {i: env.event() for i in range(len(jobs))}
        for k, r in enumerate(plan["routes"]):
            if r:
                env.process(self.driver_route(tid, jobs, r, arrived, bay_key))
        checkin_done = env.now + c["truck_checkin_s"]
        remaining = sorted(range(len(jobs)), key=lambda i: (jobs[i].load_seq, plan["arrival"].get(i, 0)))
        loaded = 0
        t_last = env.now
        if remaining:
            yield env.timeout(max(0.0, checkin_done - env.now))
        while remaining:
            seq = jobs[remaining[0]].load_seq
            group = [i for i in remaining if jobs[i].load_seq == seq]
            ready = [i for i in group if arrived[i].triggered]
            if not ready:
                yield simpy.AnyOf(env, [arrived[i] for i in group])
                continue
            i = ready[0]
            remaining.remove(i)
            t_last = max(t_last, env.now)
            yield env.timeout(c["load_per_car_s"])
            st.v_status[jobs[i].v] = V_LOADED
            loaded += 1
            self.emit("LOADED", vin=jobs[i].vin, slot=None, truck_id=tid, bay=bay, deck_pos=loaded, xy=y.points[bay_key])
        rec["t_last_car"] = max([p["t"] for p in self.rec["picks"] if p["truck"] == tid], default=rec["t_at_bay"])
        rec["t_load_end"] = env.now
        rec["loaded"] = loaded
        yield env.timeout(c["truck_checkout_s"])
        self.free_pos[bay] += 1
        if self.bay_wait:
            self.bay_wait.pop(0).succeed()
        back = y.bay_to_truck_gate_m.get(bay, 300.0) / (c["truck_speed_kmh"] / 3.6)
        if self.live:
            yield from self.move_along(tid, self.path(bay_key, gate, cls="truck"), back, kind="truck", step_s=6)
        else:
            yield env.timeout(back)
        for i in range(len(jobs)):
            st.v_status[jobs[i].v] = V_SHIPPED
            st.v_reserved_for.pop(jobs[i].v, None)
        rec["t_out"] = env.now
        self.emit("TRUCK_OUT", vin=None, xy=y.points[gate], truck_id=tid, tat_s=round(env.now - rec["t_in"], 1),
                  loaded=loaded, pred_tat_s=round(rec["t_at_bay"] - rec["t_in"] + rec["pred_bay_to_out_s"], 1))
        self.rec["trucks"].append(rec)

    def snapshots(self):
        env, st = self.env, self.st
        while True:
            parked = np.where(st.v_status[:st.n_vehicles] == V_PARKED)[0]
            ages = (env.now - st.v_entry[parked]) / 86400 if len(parked) else np.zeros(1)
            zones = defaultdict(lambda: [0, 0])
            for z, o, u in zip(self.yard.slot_zone, st.slot_occ, st.usable):
                if u:
                    zones[z][1] += 1
                    zones[z][0] += int(o >= 0)
            self.rec["snapshots"].append(dict(t=env.now, occupancy=st.occupancy(), parked=int(len(parked)),
                                              age=dict(mean=round(float(ages.mean()), 2), p90=round(float(np.percentile(ages, 90)), 2),
                                                       over_threshold=int((ages > self.cfg["alerts"]["ageing_days"]).sum())),
                                              zones={k: round(a / max(b, 1), 3) for k, (a, b) in zones.items()}))
            yield env.timeout(86400 if not self.live else 3600)

    # ---------------------------------------------------------------- run
    def setup(self):
        self.seed_stock()
        for r in self.arrivals:
            if self.sec(r["vds_entry_ts"]) < self.end:
                self.env.process(self.car(r))
        for r in self.truck_rows:
            if self.sec(r["truck_in_ts"]) < self.end:
                self.env.process(self.truck(r))
        self.env.process(self.snapshots())

    def run(self) -> dict:
        t0 = time.time()
        self.setup()
        self.env.run(until=self.end + 6 * 3600)
        self.rec["wall_s"] = round(time.time() - t0, 1)
        self.rec["kpis"] = kpis.compute(self.rec, 0, self.end)
        return self.rec


def save(rec: dict, name: str):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"kpis_{name}.json").write_text(json.dumps(rec["kpis"], indent=2))
    (OUT / f"records_{name}.json").write_text(json.dumps({k: v for k, v in rec.items() if k != "kpis"}, default=float))


def compare(days: int | None = None, overrides: dict | None = None, quiet: bool = False) -> dict:
    res = {}
    for pol in (Optimised(), Baseline(config()["seed"]), Baseline(config()["seed"], nearest=True)):
        s = Sim(pol, days=days, overrides=overrides)
        rec = s.run()
        res[pol.name] = rec
        if not quiet:
            k = rec["kpis"]
            print(f"[sim] {pol.name}: {k['trucks']} trucks, TAT mean {k['tat_min']['mean']} min (P90 {k['tat_min']['p90']}), "
                  f"pick dist {k['pick_distance_m']['mean']} m, FIFO viol {k['fifo_violations']}, wall {rec['wall_s']} s")
    return res


def write_comparison(res: dict, days: int):
    rows = kpis.compare(res["optimised"]["kpis"], res["baseline"]["kpis"])
    rep = ROOT / "reports"
    rep.mkdir(exist_ok=True)
    a, b = res["optimised"]["kpis"], res["baseline"]["kpis"]
    lines = ["# KPI comparison: optimised vs baseline", "",
             f"Same synthetic data, {days} simulated days (seed {config()['seed']}), "
             f"{a['trucks']} / {b['trucks']} trucks completed. Generated by `python -m sim.simulate --compare`.", "",
             "| KPI | Optimised | Baseline | Δ % | Better |", "|---|---:|---:|---:|---|"]
    for r in rows:
        lines.append(f"| {r['metric']} | {r['optimised']} | {r['baseline']} | {r['delta_pct'] if r['delta_pct'] is not None else ''} | {r['better']} |")
    if "baseline_nearest" in res:
        n = res["baseline_nearest"]["kpis"]
        lines += ["", "## Secondary: spec baseline with nearest-matching VIN (no FIFO)", "",
                  "| KPI | Optimised | Baseline nearest | Δ % | Better |", "|---|---:|---:|---:|---|"]
        for r in kpis.compare(a, n):
            lines.append(f"| {r['metric']} | {r['optimised']} | {r['baseline']} | {r['delta_pct'] if r['delta_pct'] is not None else ''} | {r['better']} |")
        lines += ["", f"The nearest-VIN baseline shortens picks by leaving older cars behind: {n['fifo_violations']} FIFO "
                  f"violations ({n['fifo_violation_rate']:.1%} of picks) and a dwell P90 of {n['dwell_days_shipped']['p90']} days "
                  f"vs {a['dwell_days_shipped']['p90']} optimised. It breaks the FIFO rule, so it is not the primary comparison."]
    lines += ["", "Occupancy at the end (utilisation by type):", "",
              f"- optimised: { {k: v['utilisation'] for k, v in a.get('occupancy_end', {}).items()} }",
              f"- baseline: { {k: v['utilisation'] for k, v in b.get('occupancy_end', {}).items()} }", "",
              f"Allocation time per VIN (optimised): mean {a['alloc_ms']['mean']} ms, max {a['alloc_ms']['max']} ms (target < 1000 ms).",
              "", f"Alerts optimised: {a['alerts']}", "", f"Alerts baseline: {b['alerts']}", ""]
    (rep / "kpi_comparison.md").write_text("\n".join(lines), encoding="utf-8")
    plot_comparison(res)


def plot_comparison(res: dict):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(1, 3, figsize=(14, 4), dpi=120)
    col = {"optimised": "#2f6db3", "baseline": "#b0b0b0", "baseline_nearest": "#e0a040"}
    for n, rec in res.items():
        tat = [(t["t_out"] - t["t_in"]) / 60 for t in rec["trucks"] if t.get("t_out")]
        ax[0].hist(tat, bins=60, alpha=0.6, color=col[n], label=n, range=(0, np.percentile(tat, 99)))
        d = [p["distance_m"] for p in rec["picks"]]
        ax[1].hist(d, bins=60, alpha=0.6, color=col[n], label=n, range=(0, np.percentile(d, 99)))
    parts = ["tat_waiting_min", "tat_picking_min", "tat_loading_min", "tat_exit_min"]
    lab = ["waiting", "picking", "loading", "exit"]
    bottom = np.zeros(2)
    for p_, l_ in zip(parts, lab):
        vals = np.array([res[n]["kpis"][p_]["mean"] or 0 for n in ("optimised", "baseline")])
        ax[2].bar(["optimised", "baseline"], vals, bottom=bottom, label=l_)
        bottom += vals
    ax[0].set_title("Truck TAT (min)")
    ax[1].set_title("Pickup distance per car (m)")
    ax[2].set_title("Mean TAT split (min)")
    for a in ax:
        a.legend(frameon=False)
        a.grid(alpha=.25)
    fig.tight_layout()
    fig.savefig(DATA / "qa" / "kpi_comparison.png")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--compare", action="store_true")
    ap.add_argument("--policy", default="optimised")
    ap.add_argument("--days", type=int, default=None)
    a = ap.parse_args()
    if a.compare:
        res = compare(a.days)
        for n, r in res.items():
            save(r, n)
        write_comparison(res, a.days or config()["sim"]["days"])
    else:
        pol = Optimised() if a.policy == "optimised" else Baseline(config()["seed"])
        rec = Sim(pol, days=a.days).run()
        save(rec, pol.name)
        print(json.dumps(rec["kpis"], indent=1)[:3000])


if __name__ == "__main__":
    main()
