"""Loading trucks run by the operations layer: affinity-based plans, driver-aware schedules, and fallbacks.

Life cycle  PLANNED -> ARRIVING -> WAITING (for a loading position) -> AT_BAY -> LOADING -> DEPARTED
            side states: DELAYED (ETA moved), ROUTE_BLOCKED (no truck route to any bay under the rules),
            BROKEN (mechanical failure), CANCELLED.

plan       the operator enters the number of cars (e.g. 5, 6, 7) and optionally order lines; cars are chosen by
           affinity (ops/affinity.py) for the best bay, ordered for the carrier deck (engines/carrier.py), and
           scheduled over the outbound drivers that are available (VRP of engines/routing.py on rule-aware
           distances). The cars are promised to the truck at once, so no other truck or plan can take them.
dispatch   the truck enters the running twin: it drives gate -> bay on the truck network, drivers fetch the cars
           (each car needs a free driver: the roster limits how many move at once), the ramp loads them in
           load sequence, the truck leaves. Every car is tracked PARKED -> PICKED -> at bay -> LOADED.
breakdown  the truck is stopped. Cars not yet picked are released; cars driving to it or waiting at its bay
           are staged; loaded cars are unloaded (ledger credit). Staged and released cars move to an
           alternative truck (given, or the best truck still planned / arriving with spare room, or a
           standby truck called in); whatever does not fit is driven back into a yard slot.
delay      ETA moved; the cars stay promised; an overdue truck raises an alert.
Cars added to a truck while it is loading (a transfer) are fetched in the same loading loop.
"""
from __future__ import annotations

import contextlib
import copy
import uuid

import numpy as np
import simpy

from engines import routing
from engines.state import V_LOADED, V_PARKED, V_PICKED, V_SHIPPED

from . import affinity as AF
from .store import now_iso

MAX_CAPACITY = 40            # any carrier size up to this (sanity bound, not a layout rule)
ACTIVE = ("PLANNED", "ARRIVING", "DELAYED", "WAITING", "AT_BAY", "LOADING", "ROUTE_BLOCKED")


class TruckBoard:
    def __init__(self, ctx):
        self.ctx = ctx
        self.t: dict[str, dict] = {}
        self.proc: dict = {}

    # ------------------------------------------------------------------ helpers
    def _c(self) -> dict:
        sim = self.ctx.sim
        from twin.geo import config
        return sim.c if sim is not None else config()["sim"]

    def get(self, tid: str) -> dict:
        t = self.t.get(tid)
        if t is None:
            raise KeyError(f"truck {tid} not found")
        return t

    def public(self, t: dict) -> dict:
        st = self.ctx.st
        cars = []
        for c in t["cars"]:
            v = st.vidx.get(c["vin"])
            cars.append(dict(c, status=_car_status(st, v, t, c["vin"])))
        return {k: v for k, v in t.items() if k not in ("cars", "_ev")} | dict(cars=cars, loaded=len(t["loaded"]),
                                                                              planned=len(t["cars"]))

    def list(self, active_only: bool = False) -> list[dict]:
        return [self.public(t) for t in self.t.values() if not active_only or t["status"] in ACTIVE]

    # ------------------------------------------------------------------ planning
    def plan(self, spec: dict, user: str = "system") -> dict:
        ctx, st, y = self.ctx, self.ctx.st, self.ctx.yard
        cap = int(spec.get("capacity") or 7)
        if not 1 <= cap <= MAX_CAPACITY:
            raise ValueError(f"capacity must be 1..{MAX_CAPACITY}")
        n = int(spec.get("n_cars") or cap)
        if not 1 <= n <= cap:
            raise ValueError(f"number of cars must be 1..{cap} (truck capacity)")
        tid = (spec.get("truck_id") or f"T{uuid.uuid4().hex[:5].upper()}").upper()
        if not tid.startswith("T"):
            tid = "T" + tid
        if tid in self.t and self.t[tid]["status"] in ACTIVE:
            raise ValueError(f"truck {tid} already has an active plan")
        lines = spec.get("lines") or None
        bays = [spec["bay"]] if spec.get("bay") else list(y.bays)
        exclude = set(spec.get("exclude_vidx") or [])
        best = None
        for b in bays:
            sel = AF.select(ctx, b, n, lines, spec.get("weights"), exclude)
            if not sel["chosen"]:
                continue
            sch = self.schedule(b, [v for _, v in sel["chosen"]], tid, cap)
            key = (len(sel["shortages"]), -len(sel["chosen"]), sch["makespan_s"])
            if best is None or key < best[0]:
                best = (key, b, sel, sch)
        if best is None:
            raise ValueError("no loadable cars for this truck (all promised, held, moving or cut off)")
        _, bay, sel, sch = best
        sc = sel["score"]
        cars = []
        for (i, v) in sel["chosen"]:
            st.v_reserved_for[v] = tid
        rank = {int(v): i for i, v in enumerate(sc["vidx"])}
        for c in sch["cars"]:
            v = st.vidx[c["vin"]]
            i = rank.get(v)
            c.update(affinity=round(float(sc["affinity"][i]), 4) if i is not None else None,
                     order=sc["order_ref"][i] if i is not None else None)
            cars.append(c)
        eta = spec.get("eta") or ctx.now_iso()
        t = dict(truck_id=tid, carrier=spec.get("carrier") or "ops", capacity=cap, n_cars=n, bay=bay, status="PLANNED",
                 eta=str(eta)[:19], created=ctx.now_iso(), created_by=user, cars=cars, loaded=[], events=[],
                 drivers=sch["n_drivers"], driver_shortage=sch["shortage"], predicted=sch["predicted"],
                 shortages=sel["shortages"], weights=sc["weights"], lines=lines, replaces=spec.get("replaces"))
        self.t[tid] = t
        self._log(t, f"planned {len(cars)} cars at bay {bay} by {user}")
        ctx.audit.record(user, "-", "truck.plan", tid, bay=bay, vins=[c["vin"] for c in cars])
        return self.public(t)

    def schedule(self, bay: str, vidx: list[int], tid: str, capacity: int | None = None) -> dict:
        """Deck order + driver schedule for cars at a bay, on rule-aware distances."""
        from engines.carrier import deck_plan
        ctx, st, y = self.ctx, self.ctx.st, self.ctx.yard
        c = self._c()
        rows = [dict(vin=st.vin[v], model=st.v_model[v], variant=st.v_variant[v], colour=st.v_colour[v],
                     body_type=st.v_body[v], slot_id=y.slot_ids[int(st.v_slot[v])] if st.v_slot[v] >= 0 else None) for v in vidx]
        try:
            rows = deck_plan(rows, capacity)
        except ValueError:
            rows = [dict(r, load_seq=i + 1, deck_pos=i + 1) for i, r in enumerate(rows)]
        dm, ds = ctx.bay_distances(bay)
        bi = y.bay_index(bay)
        jobs = []
        for k, r in enumerate(rows):
            v = st.vidx[r["vin"]]
            s = int(st.v_slot[v])
            wm = float(y.walk_bay_to_slot_m[bi, s]) if s >= 0 else 0.0
            ws = routing.walk_time(wm, c)
            dmv = float(dm[s]) if s >= 0 and np.isfinite(dm[s]) else 0.0
            dsv = float(ds[s]) if s >= 0 and np.isfinite(ds[s]) else 0.0
            reloc = int(sum(1 for b in y.blockers[s] if st.slot_occ[b] >= 0)) if s >= 0 else 0
            dur = ws + c["unpark_manoeuvre_s"] + reloc * c["relocation_s"] + dsv + c["handover_s"]
            jobs.append(routing.Job(v, r["vin"], s, r["slot_id"] or "", 1, int(r.get("load_seq", k + 1)), wm, ws, dmv, dsv, reloc, dur))
        avail = len(ctx.roster.available("outbound"))
        need = min(int(c["max_drivers_per_truck"]), len(jobs))
        n_dr = max(1, min(avail, need))
        shortage = avail < need
        routes = routing.order_routes(jobs, routing.solve_vrp(jobs, n_dr, c.get("ortools_time_limit_s", 0.05)))
        sch = routing.schedule(jobs, routes)
        rp = routing.ramp(jobs, sch["arrival"], c["truck_checkin_s"], c)
        to_bay = y.truck_gate_to_bay_m.get(bay, 300.0) / (c["truck_speed_kmh"] / 3.6)
        back = y.bay_to_truck_gate_m.get(bay, 300.0) / (c["truck_speed_kmh"] / 3.6)
        cars = []
        for k, r in enumerate(routes):
            for i in r:
                j = jobs[i]
                row = next((x for x in rows if x["vin"] == j.vin), {})
                cars.append(dict(vin=j.vin, slot_id=j.slot_id, load_seq=j.load_seq,
                                 deck_pos=row.get("deck_pos"), deck=row.get("deck"), model=row.get("model"),
                                 variant=row.get("variant"), colour=row.get("colour"), body_type=row.get("body_type"),
                                 start_s=round(sch["arrival"][i] - j.dur_s, 1),
                                 driver_slot=k + 1, eta_at_bay_s=round(sch["arrival"][i], 1), drive_m=round(j.drive_m, 1),
                                 walk_m=round(j.walk_m, 1), relocations=j.relocations))
        cars.sort(key=lambda r: r["load_seq"])
        return dict(cars=cars, n_drivers=n_dr, shortage=shortage, makespan_s=sch["makespan"],
                    predicted=dict(to_bay_min=round(to_bay / 60, 1), picking_min=round(sch["makespan"] / 60, 1),
                                   loading_end_min=round(rp["load_end"] / 60, 1),
                                   tat_min=round((to_bay + rp["load_end"] + c["truck_checkout_s"] + back) / 60, 1),
                                   distance_m=round(sum(j.walk_m + j.drive_m for j in jobs), 1),
                                   drivers_available=avail, drivers_needed=need))

    # ------------------------------------------------------------------ builder: trucks and cars one by one
    def create(self, spec: dict, user: str = "system") -> dict:
        """An empty truck: cars are then added one at a time (add_car)."""
        ctx, y = self.ctx, self.ctx.yard
        cap = int(spec.get("capacity") or 7)
        if not 1 <= cap <= MAX_CAPACITY:
            raise ValueError(f"capacity must be 1..{MAX_CAPACITY}")
        tid = (spec.get("truck_id") or f"T{uuid.uuid4().hex[:5].upper()}").upper().replace(" ", "")
        if not tid.startswith("T"):
            tid = "T" + tid
        if tid in self.t and self.t[tid]["status"] in ACTIVE:
            raise ValueError(f"truck {tid} already exists")
        bay = spec.get("bay") or None
        if bay and bay not in y.bays:
            raise ValueError(f"unknown bay {bay}")
        t = dict(truck_id=tid, carrier=spec.get("carrier") or "ops", capacity=cap, n_cars=0, bay=bay, bay_fixed=bool(bay),
                 status="PLANNED", eta=str(spec.get("eta") or ctx.now_iso())[:19], created=ctx.now_iso(), created_by=user,
                 cars=[], loaded=[], events=[], drivers=0, driver_shortage=False, predicted=None, shortages=[],
                 weights=spec.get("weights"), lines=spec.get("lines") or None, replaces=None,
                 dealer=spec.get("dealer") or "", notes=spec.get("notes") or "")
        self.t[tid] = t
        self._log(t, f"created empty ({cap}-car carrier) by {user}")
        ctx.audit.record(user, "-", "truck.create", tid, capacity=cap, bay=bay)
        return self.public(t)

    def _editable(self, t):
        if t["status"] not in ("PLANNED", "DELAYED"):
            raise ValueError(f"{t['truck_id']} is {t['status']}: cars can only change before the truck arrives")

    def suggest(self, tid: str, k: int = 10, model: str | None = None) -> dict:
        """Best next cars for this truck: affinity at its bay (or at each bay while it has none)."""
        ctx = self.ctx
        t = self.get(tid)
        bays = [t["bay"]] if t["bay"] else list(ctx.yard.bays)
        rows = []
        for b in bays:
            sc = AF.score(ctx, b, t.get("weights"), model=model or None)
            rows += [dict(r, bay=b) for r in AF.ranked_rows(ctx, sc, k)]
        rows.sort(key=lambda r: -r["affinity"])
        seen, out = set(), []
        for r in rows:
            if r["vin"] not in seen:
                seen.add(r["vin"])
                out.append(r)
        return dict(truck_id=tid, bay=t["bay"], room=t["capacity"] - len(t["cars"]), suggestions=out[:k])

    def add_car(self, tid: str, vin: str | None = None, model: str | None = None, user: str = "system") -> dict:
        """Add one car: a named VIN (checked), or the best car by affinity (optionally of one model)."""
        ctx, st = self.ctx, self.ctx.st
        t = self.get(tid)
        self._editable(t)
        if len(t["cars"]) >= t["capacity"]:
            raise ValueError(f"{tid} is full ({t['capacity']} cars): raise its capacity or add another truck")
        if vin:
            vin = vin.strip().upper()
            v = st.vidx.get(vin)
            if v is None:
                raise ValueError(f"{vin} is not in the yard")
            if any(c["vin"] == vin for c in t["cars"]):
                raise ValueError(f"{vin} is already on {tid}")
            if v not in set(AF.candidates(ctx).tolist()):
                other = st.v_reserved_for.get(v)
                why = (f"promised to {other}" if other else "held for a defect" if v in st.v_defect else
                       "moving" if v in ctx.busy else "not parked" if st.v_status[v] != V_PARKED else "cut off by a closure")
                raise ValueError(f"{vin} cannot be loaded: {why}")
            aff = None
        else:
            sug = self.suggest(tid, 1, model)["suggestions"]
            if not sug:
                raise ValueError("no loadable car" + (f" of model {model}" if model else "") + " for this truck")
            vin, aff = sug[0]["vin"], sug[0]["affinity"]
            v = st.vidx[vin]
        with self._undo_on_error(t):
            st.v_reserved_for[v] = tid
            t["cars"].append(dict(vin=vin, slot_id=ctx.yard.slot_ids[int(st.v_slot[v])], added_by=user, affinity=aff,
                                  how="manual" if aff is None else "suggested"))
            self._replan(t)
        self._log(t, f"{vin} added by {user}")
        ctx.audit.record(user, "-", "truck.add_car", tid, vin=vin)
        return self.public(t)

    def remove_car(self, tid: str, vin: str, user: str = "system") -> dict:
        ctx, st = self.ctx, self.ctx.st
        t = self.get(tid)
        self._editable(t)
        vin = vin.strip().upper()
        if not any(c["vin"] == vin for c in t["cars"]):
            raise KeyError(f"{vin} is not on {tid}")
        with self._undo_on_error(t):
            t["cars"] = [c for c in t["cars"] if c["vin"] != vin]
            v = st.vidx.get(vin)
            if v is not None and st.v_reserved_for.get(v) == tid:
                st.v_reserved_for.pop(v, None)
            self._replan(t)
        self._log(t, f"{vin} removed by {user}")
        ctx.audit.record(user, "-", "truck.remove_car", tid, vin=vin)
        return self.public(t)

    def update(self, tid: str, patch: dict, user: str = "system") -> dict:
        """Change capacity, bay, ETA, carrier, dealer or notes of a truck that has not arrived."""
        t = self.get(tid)
        self._editable(t)
        with self._undo_on_error(t):
            self._update(t, patch)
        self.ctx.audit.record(user, "-", "truck.update", tid, **{k: v for k, v in patch.items() if v is not None})
        return self.public(t)

    def _update(self, t, patch: dict):
        if patch.get("capacity") is not None:
            cap = int(patch["capacity"])
            lo = max(1, len(t["cars"]))
            if not lo <= cap <= MAX_CAPACITY:
                raise ValueError(f"capacity must be {lo}..{MAX_CAPACITY} ({len(t['cars'])} cars already on it)")
            t["capacity"] = cap
        if "bay" in patch:
            if patch["bay"] and patch["bay"] not in self.ctx.yard.bays:
                raise ValueError(f"unknown bay {patch['bay']}")
            t["bay"], t["bay_fixed"] = (patch["bay"] or None), bool(patch["bay"])
        for k in ("eta", "carrier", "dealer", "notes"):
            if patch.get(k) is not None:
                t[k] = str(patch[k])[:19] if k == "eta" else str(patch[k])
        self._replan(t)

    @contextlib.contextmanager
    def _undo_on_error(self, t):
        """A change that fails half-way (e.g. the planner) leaves the truck and the promised cars exactly as before."""
        st = self.ctx.st
        saved = copy.deepcopy({k: v for k, v in t.items() if k != "_ev"})
        promised = {v: x for v, x in st.v_reserved_for.items() if x == t["truck_id"]}
        try:
            yield
        except Exception:
            for v in [v for v, x in st.v_reserved_for.items() if x == t["truck_id"]]:
                st.v_reserved_for.pop(v, None)
            st.v_reserved_for.update(promised)
            t.update(saved)
            raise

    def _replan(self, t):
        """Deck plan, bay (the quickest for these cars unless the user fixed it), driver schedule, predicted TAT."""
        ctx, st = self.ctx, self.ctx.st
        vidx = [st.vidx[c["vin"]] for c in t["cars"] if c["vin"] in st.vidx]
        t["n_cars"] = len(vidx)
        if not vidx:
            t.update(drivers=0, driver_shortage=False, predicted=None, bay=t["bay"] if t.get("bay_fixed") else None)
            return
        bays = [t["bay"]] if t.get("bay_fixed") and t["bay"] else list(ctx.yard.bays)
        best = None
        for b in bays:
            sch = self.schedule(b, vidx, t["truck_id"], t["capacity"])
            if best is None or sch["makespan_s"] < best[1]["makespan_s"]:
                best = (b, sch)
        bay, sch = best
        prev = {c["vin"]: c for c in t["cars"]}
        cars = []
        for c in sch["cars"]:
            p = prev.get(c["vin"], {})
            c.update({k: p.get(k) for k in ("added_by", "affinity", "how", "order")})
            cars.append(c)
        t.update(bay=bay, cars=cars, drivers=sch["n_drivers"], driver_shortage=sch["shortage"], predicted=sch["predicted"])

    def set_n_cars(self, tid: str, n: int, user: str = "system") -> dict:
        t = self.get(tid)
        if t["status"] not in ("PLANNED", "DELAYED"):
            raise ValueError("the number of cars can only change before the truck arrives")
        spec = dict(truck_id=tid, capacity=t["capacity"], n_cars=n, bay=t["bay"], carrier=t["carrier"], eta=t["eta"],
                    lines=t["lines"], weights=t["weights"])
        self._release(t)
        t["status"] = "CANCELLED"
        return self.plan(spec, user)

    # ------------------------------------------------------------------ dispatch / process
    def dispatch(self, tid: str, user: str = "system") -> dict:
        ctx = self.ctx
        t = self.get(tid)
        if t["status"] not in ("PLANNED", "DELAYED"):
            raise ValueError(f"{tid} is {t['status']}")
        t["status"] = "ARRIVING"
        self._log(t, f"dispatched by {user}")
        ctx.audit.record(user, "-", "truck.dispatch", tid)
        if ctx.instant:
            self._complete_instant(t)
        else:
            self.proc[tid] = ctx.sim.env.process(self._run(t))
        return self.public(t)

    def _complete_instant(self, t):
        ctx, st = self.ctx, self.ctx.st
        t["status"] = "LOADING"
        for c in sorted(t["cars"], key=lambda c: c["load_seq"]):
            v = st.vidx[c["vin"]]
            if st.v_status[v] == V_PARKED:
                s = int(st.v_slot[v])
                st.unpark(v)
                ctx._tr_slot(s, "FREE", None)
            if st.v_status[v] in (V_PICKED,):
                self._load(t, v)
        self._depart(t)

    def _load(self, t, v):
        ctx, st = self.ctx, self.ctx.st
        vin = st.vin[v]
        st.v_status[v] = V_LOADED
        t["loaded"].append(vin)
        if ctx.sim is not None and not ctx.instant:
            y = ctx.yard
            ctx.sim.emit("LOADED", vin=vin, slot=None, truck_id=t["truck_id"], bay=t["bay"], deck_pos=len(t["loaded"]),
                         xy=y.points[("obl_bay", t["bay"])])
        else:
            ctx.on_event(dict(event_type="LOADED", vin=vin, ts=ctx.now_iso(), payload=dict(truck_id=t["truck_id"])))
            if ctx.tracking is not None:
                with ctx.tracking.lock:
                    tv = ctx.tracking._veh(vin)
                    tv.update(status="LOADED", truck_id=t["truck_id"], moving=False)
                ctx.publish(dict(k="loaded", vin=vin, truck_id=t["truck_id"], deck_pos=len(t["loaded"])))

    def _depart(self, t):
        st = self.ctx.st
        for vin in t["loaded"]:
            v = st.vidx[vin]
            st.v_status[v] = V_SHIPPED
            st.v_reserved_for.pop(v, None)
        t["status"] = "DEPARTED"
        t["departed"] = self.ctx.now_iso()
        self._close_orders(t)
        self._log(t, f"departed with {len(t['loaded'])} cars")

    def _close_orders(self, t):
        from .store import x
        for c in t["cars"]:
            if c.get("order") and c["vin"] in t["loaded"]:
                oid, ln = c["order"].split("/")
                x(self.ctx.pcon, "UPDATE sales_orders SET allocated = allocated + 1 WHERE order_id=? AND line_no=?", (oid, int(ln)))
                x(self.ctx.pcon, "UPDATE sales_orders SET status='CLOSED' WHERE order_id=? AND line_no=? AND allocated >= qty",
                  (oid, int(ln)))

    def _run(self, t):
        ctx, sim, y = self.ctx, self.ctx.sim, self.ctx.yard
        env, c = sim.env, self._c()
        tid = t["truck_id"]
        bay_pos_taken = False
        try:
            while ctx.sec(t["eta"]) > env.now:              # ETA can move (delay) while we wait
                yield env.timeout(min(60.0, ctx.sec(t["eta"]) - env.now))
            gate = y.exit
            sim.emit("TRUCK_IN", vin=None, xy=y.points[gate], truck_id=tid, carrier=t["carrier"], capacity=t["capacity"])
            t["arrived"] = ctx.now_iso()
            self._log(t, "at the gate")
            while True:                                      # route disruption: wait for a truck route to a bay
                bay = self._reachable_bay(t)
                if bay:
                    break
                if t["status"] != "ROUTE_BLOCKED":
                    t["status"] = "ROUTE_BLOCKED"
                    self._alert("TRUCK_ROUTE_BLOCKED", tid, f"{tid}: no truck route from the gate to any bay under the current closures")
                yield env.timeout(60)
            if bay != t["bay"]:
                self._log(t, f"bay {t['bay']} unreachable, using {bay}")
                t["bay"] = bay
            t["status"] = "WAITING"
            while sim.free_pos.get(bay, 0) <= 0:
                ev = env.event()
                sim.bay_wait.append(ev)
                yield ev
            sim.free_pos[bay] -= 1
            bay_pos_taken = True
            r = ctx.net.route(gate, ("obl_bay", bay), "truck")
            yield from sim.move_along(tid, r["xy"], r["seconds"] if r["ok"] else 120.0, kind="truck", step_s=6)
            t["status"] = "AT_BAY"
            sim.emit("TRUCK_IN", vin=None, xy=y.points[("obl_bay", bay)], truck_id=tid, bay=bay, stage="at_bay",
                     routes=[[x["vin"] for x in t["cars"]]], pred_tat_s=t["predicted"]["tat_min"] * 60)
            self._log(t, f"at bay {bay}")
            yield env.timeout(c["truck_checkin_s"])
            t["status"] = "LOADING"
            truck_drivers = simpy.Resource(env, max(1, t["drivers"]))
            t["_ev"] = {}
            while True:                                      # loop picks up cars transferred in while loading
                pending = [x for x in sorted(t["cars"], key=lambda x: x["load_seq"]) if x["vin"] not in t["loaded"]]
                for x in pending:
                    if x["vin"] not in t["_ev"]:
                        t["_ev"][x["vin"]] = env.event()
                        env.process(self._fetch(t, x, truck_drivers))
                if not pending:
                    break
                nxt = pending[0]
                ev = t["_ev"][nxt["vin"]]
                if not ev.triggered:
                    yield ev
                if ev.value is False:                        # car could not be fetched: drop it from the truck
                    t["cars"] = [x for x in t["cars"] if x["vin"] != nxt["vin"]]
                    continue
                yield env.timeout(c["load_per_car_s"])
                self._load(t, ctx.st.vidx[nxt["vin"]])
            yield env.timeout(c["truck_checkout_s"])
            sim.free_pos[bay] += 1
            bay_pos_taken = False
            if sim.bay_wait:
                sim.bay_wait.pop(0).succeed()
            r = ctx.net.route(("obl_bay", bay), gate, "truck")
            yield from sim.move_along(tid, r["xy"], r["seconds"] if r["ok"] else 120.0, kind="truck", step_s=6)
            sim.emit("TRUCK_OUT", vin=None, xy=y.points[gate], truck_id=tid, loaded=len(t["loaded"]),
                     tat_s=round(env.now - ctx.sec(t["arrived"]), 1), pred_tat_s=t["predicted"]["tat_min"] * 60)
            self._depart(t)
        except simpy.Interrupt as e:
            self._log(t, f"stopped: {e.cause}")
            if bay_pos_taken:
                sim.free_pos[t["bay"]] += 1
                if sim.bay_wait:
                    sim.bay_wait.pop(0).succeed()
        finally:
            self.proc.pop(tid, None)

    def _fetch(self, t, x, truck_drivers):
        """One car: a driver walks to it, unparks it, drives it to the truck's bay (or from a staging bay)."""
        ctx, sim, st, y = self.ctx, self.ctx.sim, self.ctx.st, self.ctx.yard
        env, c = sim.env, self._c()
        v = st.vidx[x["vin"]]
        ev = t["_ev"][x["vin"]]
        drv = None
        try:
            with truck_drivers.request() as r1, sim.out_drivers.request() as r2:
                yield r1
                yield r2
                if st.v_reserved_for.get(v) != t["truck_id"] or t["status"] not in ("LOADING", "AT_BAY"):
                    ev.succeed(False)
                    return
                drv = ctx.roster.take("outbound", f"{t['truck_id']}:{x['vin']}")
                x["driver_id"] = drv
                staged = x.get("staged_at")
                bay_key = ("obl_bay", t["bay"])
                if st.v_status[v] == V_PARKED:
                    s = int(st.v_slot[v])
                    bi = y.bay_index(t["bay"])
                    reloc = int(sum(1 for b in y.blockers[s] if st.slot_occ[b] >= 0))
                    yield env.timeout(routing.walk_time(float(y.walk_bay_to_slot_m[bi, s]), c) + c["unpark_manoeuvre_s"]
                                      + reloc * c["relocation_s"])
                    if st.v_status[v] != V_PARKED:
                        ev.succeed(False)
                        return
                    st.unpark(v)
                    ctx.busy.add(v)
                    sim.emit("PICKED", vin=x["vin"], slot=s, truck_id=t["truck_id"], xy=tuple(y.slot_xy[s]))
                    src = ("slot", y.slot_ids[s])
                    yield from ctx.drive(x["vin"], src, bay_key, start_heading=float(y.slot_heading[s]))
                elif staged and staged != t["bay"]:
                    ctx.busy.add(v)
                    yield from ctx.drive(x["vin"], ("obl_bay", staged), bay_key)
                elif st.v_status[v] != V_PICKED:
                    ev.succeed(False)
                    return
                yield env.timeout(c["handover_s"])
                x["at_bay"] = ctx.now_iso()
                x.pop("staged_at", None)
                ctx.busy.discard(v)
                if t["status"] in ("LOADING", "AT_BAY"):
                    ev.succeed(True)
                else:                                          # the truck broke down while the car was driving
                    self._stage(t, v)
                    ev.succeed(False)
                    if v not in st.v_reserved_for:             # no truck took it over: back into a yard slot
                        from engines.allocation import allocate
                        a = allocate(st, v)
                        if a.slot is not None:
                            ctx.busy.discard(v)
                            ctx.move(v, a.slot, kind="return", reason=f"returned from broken truck {t['truck_id']}",
                                     src_key=bay_key)
        finally:
            ctx.busy.discard(v)
            if drv:
                ctx.roster.release(drv, x.get("drive_m") or 0.0)
            if not ev.triggered:
                ev.succeed(False)

    def _reachable_bay(self, t) -> str | None:
        net, y = self.ctx.net, self.ctx.yard
        order = [t["bay"]] + [b for b in y.bays if b != t["bay"]]
        for b in order:
            if net.route(y.exit, ("obl_bay", b), "truck")["ok"] and net.route(("obl_bay", b), y.exit, "truck")["ok"]:
                return b
        return None

    # ------------------------------------------------------------------ disruptions
    def delay(self, tid: str, minutes: float, reason: str = "", user: str = "system") -> dict:
        from datetime import datetime, timedelta
        t = self.get(tid)
        if t["status"] not in ("PLANNED", "ARRIVING", "DELAYED"):
            raise ValueError(f"{tid} is already {t['status']}; a delay only moves the arrival")
        new = datetime.fromisoformat(max(t["eta"], self.ctx.now_iso())) + timedelta(minutes=float(minutes))
        t["eta"] = new.isoformat(timespec="seconds")
        if t["status"] == "PLANNED":
            t["status"] = "DELAYED"
        t["delay_min"] = t.get("delay_min", 0) + float(minutes)
        self._log(t, f"delayed {minutes} min ({reason or 'no reason given'}), new ETA {t['eta']}")
        self.ctx.audit.record(user, "-", "truck.delay", tid, minutes=minutes, reason=reason, eta=t["eta"])
        self._alert("TRUCK_DELAYED", tid, f"{tid} delayed {minutes:.0f} min: new ETA {t['eta'][11:16]}")
        return self.public(t)

    def cancel(self, tid: str, user: str = "system") -> dict:
        t = self.get(tid)
        if t["status"] in ("LOADING", "DEPARTED"):
            raise ValueError(f"{tid} is {t['status']}; use breakdown to stop a loading truck")
        self._interrupt(tid, "cancelled")
        self._release(t)
        t["status"] = "CANCELLED"
        self.ctx.audit.record(user, "-", "truck.cancel", tid)
        return self.public(t)

    def breakdown(self, tid: str, alt: str | None = None, unload: bool = True, reason: str = "mechanical failure",
                  user: str = "system") -> dict:
        ctx, st = self.ctx, self.ctx.st
        t = self.get(tid)
        if t["status"] in ("DEPARTED", "CANCELLED", "BROKEN"):
            raise ValueError(f"{tid} is {t['status']}")
        prev = t["status"]
        t["status"] = "BROKEN"
        t["broken"] = dict(ts=ctx.now_iso(), reason=reason, during=prev)
        self._interrupt(tid, f"breakdown: {reason}")
        self._alert("TRUCK_BREAKDOWN", tid, f"{tid} broke down ({reason}) while {prev.lower()}")
        released, staged, unloaded = [], [], []
        for x in t["cars"]:
            v = st.vidx[x["vin"]]
            s = int(st.v_status[v])
            if s == V_PARKED:
                released.append(v)
            elif s == V_PICKED:
                if v in ctx.busy:
                    continue                                   # still driving: staged on arrival (_fetch)
                self._stage(t, v)
                staged.append(v)
            elif s == V_LOADED and unload:
                st.v_status[v] = V_PICKED
                t["loaded"].remove(x["vin"])
                ctx.ledger.credit(x["vin"], ctx.now_iso(), f"unloaded from broken truck {tid}", ref=tid, user=user)
                self._stage(t, v)
                unloaded.append(v)
        moving = [st.vidx[x["vin"]] for x in t["cars"] if st.vidx[x["vin"]] in ctx.busy]
        movers = released + staged + unloaded
        target = self._alternative(t, alt, len(movers) + len(moving), user)
        res = dict(truck_id=tid, during=prev, released=[st.vin[v] for v in released], staged=[st.vin[v] for v in staged],
                   unloaded=[st.vin[v] for v in unloaded], still_driving=[st.vin[v] for v in moving],
                   alternative=target["truck_id"] if target else None, transferred=[], returned_to_yard=[], left_in_slot=[])
        for v in movers + moving:
            st.v_reserved_for.pop(v, None)
        t["cars"] = [x for x in t["cars"] if st.vidx[x["vin"]] not in set(movers + moving)]
        room = (target["capacity"] - len(target["cars"])) if target else 0
        for v in movers + moving:
            vin = st.vin[v]
            if target and room > 0:
                st.v_reserved_for[v] = target["truck_id"]
                seq = max([x["load_seq"] for x in target["cars"]], default=0) + 1
                car = dict(vin=vin, slot_id=ctx.yard.slot_ids[int(st.v_slot[v])] if st.v_status[v] == V_PARKED else None,
                           load_seq=seq, deck_pos=None, transferred_from=tid)
                if st.v_status[v] == V_PICKED and v not in ctx.busy:
                    car["staged_at"] = t["bay"]
                target["cars"].append(car)
                res["transferred"].append(vin)
                room -= 1
            elif st.v_status[v] == V_PICKED and v not in ctx.busy:
                a = __import__("engines.allocation", fromlist=["allocate"]).allocate(st, v)
                if a.slot is not None:
                    ctx.move(v, a.slot, kind="return", reason=f"returned from broken truck {tid}", user=user,
                             src_key=("obl_bay", t["bay"]))
                    res["returned_to_yard"].append(vin)
            elif st.v_status[v] == V_PARKED:
                res["left_in_slot"].append(vin)
        if target:
            self._log(target, f"took {len(res['transferred'])} cars from broken truck {tid}")
        ctx.audit.record(user, "-", "truck.breakdown", tid, **{k: v for k, v in res.items() if k != "truck_id"})
        self._log(t, f"breakdown handled: {len(res['transferred'])} transferred, {len(res['returned_to_yard'])} back to yard")
        return res

    def _alternative(self, t, alt: str | None, need: int, user: str) -> dict | None:
        if alt:
            a = self.get(alt)
            if a["status"] not in ACTIVE:
                raise ValueError(f"alternative {alt} is {a['status']}")
            return a
        cands = [a for a in self.t.values() if a["truck_id"] != t["truck_id"] and a["status"] in ("PLANNED", "DELAYED", "ARRIVING", "WAITING", "AT_BAY", "LOADING")
                 and a["capacity"] - len(a["cars"]) > 0]
        if cands:
            return max(cands, key=lambda a: (a["capacity"] - len(a["cars"]), a["bay"] == t["bay"]))
        if not self.ctx.cfg.get("standby_trucks", True) or need == 0:
            return None
        from datetime import datetime, timedelta
        eta = (datetime.fromisoformat(self.ctx.now_iso()) + timedelta(minutes=float(self.ctx.cfg.get("standby_eta_min", 30)))
               ).isoformat(timespec="seconds")
        rid = f"{t['truck_id']}R"
        r = dict(truck_id=rid, carrier=f"standby for {t['truck_id']}", capacity=t["capacity"], n_cars=0, bay=t["bay"],
                 status="PLANNED", eta=eta, created=self.ctx.now_iso(), created_by=user, cars=[], loaded=[], events=[],
                 drivers=max(1, t.get("drivers", 1)), driver_shortage=False, predicted=dict(t["predicted"]), shortages=[],
                 weights=t["weights"], lines=None, replaces=t["truck_id"])
        self.t[rid] = r
        self._log(r, f"standby truck called in for {t['truck_id']}, ETA {eta}")
        return r

    def _stage(self, t, v):
        """Car standing at the bay of truck t (picked or unloaded), waiting for a truck."""
        ctx = self.ctx
        vin = ctx.st.vin[v]
        t.setdefault("staged", [])
        if vin not in t["staged"]:
            t["staged"].append(vin)
        for x in t["cars"]:
            if x["vin"] == vin:
                x["staged_at"] = t["bay"]
        # a transfer target may already list this car: mark where it waits
        for a in self.t.values():
            for x in a["cars"]:
                if x["vin"] == vin and a is not t:
                    x["staged_at"] = t["bay"]
                    if a["status"] in ("LOADING",) and ctx.sim is not None and not ctx.instant and vin in a.get("_ev", {}):
                        pass

    def _release(self, t):
        st = self.ctx.st
        for x in t["cars"]:
            v = st.vidx.get(x["vin"])
            if v is not None and st.v_reserved_for.get(v) == t["truck_id"] and st.v_status[v] == V_PARKED:
                st.v_reserved_for.pop(v, None)

    def _interrupt(self, tid, cause):
        p = self.proc.get(tid)
        if p is not None and p.is_alive:
            try:
                p.interrupt(cause)
            except RuntimeError:
                pass

    def _log(self, t, text):
        t["events"].append(dict(ts=self.ctx.now_iso(), text=text))
        self.ctx.publish(dict(k="ops_truck", truck_id=t["truck_id"], status=t["status"], text=text))

    def _alert(self, typ, tid, text):
        tr = self.ctx.tracking
        if tr is not None:
            with tr.lock:
                tr._alert(dict(type=typ, severity="high", truck_id=tid, text=text, vin=None))

    def tick(self):
        now = self.ctx.now_iso()
        thr = float(self.ctx.cfg.get("truck_overdue_min", 15))
        from datetime import datetime, timedelta
        for t in self.t.values():
            if t["status"] in ("PLANNED", "DELAYED") and not t.get("overdue_alerted"):
                if now > (datetime.fromisoformat(t["eta"]) + timedelta(minutes=thr)).isoformat(timespec="seconds"):
                    t["overdue_alerted"] = True
                    self._alert("TRUCK_OVERDUE", t["truck_id"], f"{t['truck_id']} not dispatched {thr:.0f} min after its ETA")


def _car_status(st, v, t, vin) -> str:
    if v is None:
        return "unknown"
    s = int(st.v_status[v])
    if vin in t["loaded"]:
        return "loaded"
    if s == V_PARKED:
        return "in slot" if st.v_reserved_for.get(v) == t["truck_id"] else "released"
    if s == V_PICKED:
        return "staged at bay" if vin in (t.get("staged") or []) else "driving to bay"
    if s == V_LOADED:
        return "loaded (other truck)"
    if s == V_SHIPPED:
        return "shipped"
    return "moving"
