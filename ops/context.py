"""OpsContext: the operations layer's view of one running twin (yard, state, simulator, tracking, database).

It owns the overlay, the rule-aware network, the ledger, the driver roster and the truck registry, and
provides the one primitive every runtime change goes through: `move(vehicle, slot)`. A move updates the
state at once (old slot freed, new slot reserved, so nothing else can take it), and then either
  - animated: a driver from the roster (and the simulator's driver resource) drives the car along the
    rule-aware route, emitting MOVE positions like any other trip, and parks it; or
  - instant: the car is parked straight away (no simulator clock running, tests, real operations where
    the move is confirmed by a scan later).
Every move is a row in `moves` (planned -> in_progress -> done) and is audited.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta

import numpy as np

from engines.state import V_ARRIVED, V_ASSIGNED, V_LOADED, V_PARKED, V_PICKED, V_SHIPPED
from twin.geo import config, utm_to_ll

from . import store
from .drivers import Roster
from .inventory import Ledger, VinError, load_assets
from .network import RoadNetwork, Rules
from .overlay import Overlay
from .store import Audit, now_iso, q, x


class OpsContext:
    def __init__(self, yard, st, con, sim=None, tracking=None, publish=None, overlay: Overlay | None = None,
                 clock_iso=None, live=None, pcon=None):
        self.cfg = dict(config().get("ops") or {})
        self.yard, self.st, self.con, self.sim, self.tracking = yard, st, con, sim, tracking
        self.live = live
        self._publish = publish
        self._clock_iso = clock_iso
        self.pcon = pcon or store.connect_persistent()
        store.init(con, self.pcon)
        self.overlay = overlay or Overlay()
        self.net = RoadNetwork(yard)
        self.audit = Audit(self.pcon, self.now_iso)
        self.ledger = Ledger(con)
        self.extra = {r["vin"]: r for r in q(self.pcon, "SELECT * FROM vehicle_extra")}
        for r in self.extra.values():
            if r.get("category") and r["vin"] in st.vidx:
                st.v_cat[st.vidx[r["vin"]]] = r["category"]
        self.assets: dict = {}
        load_assets(self)
        self.cache: dict = {}
        self.closed = None
        self.cut_off = None
        self.busy: set[int] = set()                     # vehicles in an active move
        self.active: dict[str, dict] = {}               # move_id -> move (in progress)
        self.removed: dict[str, str] = {}               # vin -> reason (removed by hand)
        self.vin_counter = 0
        self.reserved_vins: set = set()
        self.affinity_override: dict = {}
        self.instant_override: bool | None = None
        self.roster = Roster(self)
        from .trucks import TruckBoard
        self.trucks = TruckBoard(self)
        self._state_key = None
        self.mode = "demo"

    # ------------------------------------------------------------------ clock / publish
    def now_s(self) -> float:
        return float(self.sim.env.now) if self.sim is not None else time.time()

    def now_iso(self) -> str:
        if self._clock_iso:
            return self._clock_iso()
        if self.sim is not None:
            return self.sim.iso(self.sim.env.now)
        return now_iso()

    def iso(self, s: float) -> str:
        return self.sim.iso(s) if self.sim is not None else datetime.fromtimestamp(s).isoformat(timespec="seconds")

    def sec(self, iso: str) -> float:
        return self.sim.sec(iso) if self.sim is not None else datetime.fromisoformat(iso).timestamp()

    def publish(self, msg: dict):
        if self._publish:
            self._publish(msg)
        elif self.tracking is not None:
            self.tracking.publish(msg)

    @property
    def instant(self) -> bool:
        if self.instant_override is not None:
            return self.instant_override
        lv = self.live
        return not (self.sim is not None and lv is not None and lv.thread is not None and lv.thread.is_alive()
                    and not lv.paused)

    def bay_distances(self, bay: str):
        key = ("bay", bay, self.net.rules.signature())
        if key not in self.cache:
            self.cache[key] = self.net.bay_distances(bay, "car")
        return self.cache[key]

    # ------------------------------------------------------------------ tracking helpers
    def _tr_slot(self, s: int, status: str, vin):
        if self.tracking is not None and s >= 0:
            with self.tracking.lock:
                if status == "FREE" and (self.closed is not None and (self.closed[s] or not self.st.base_usable[s])):
                    status = "BLOCKED"
                self.tracking._set_slot(self.yard.slot_ids[s], status, vin)

    def _tr_parked(self, v: int, s: int):
        tr = self.tracking
        if tr is None:
            return
        vin = self.st.vin[v]
        with tr.lock:
            veh = tr._veh(vin)
            if veh.get("model") is None:
                veh.update(model=self.st.v_model[v], variant=self.st.v_variant[v], colour=self.st.v_colour[v],
                           body_type=self.st.v_body[v], t_entry=float(self.st.v_entry[v]), entry_ts=self.iso(float(self.st.v_entry[v])))
            veh["planned_slot"] = self.yard.slot_ids[s]
            veh["status"] = "ASSIGNED"
            tr._parked(veh, self.yard.slot_ids[s], via="OPS")

    # ------------------------------------------------------------------ the move primitive
    def move(self, v: int, s: int, kind: str = "manual", reason: str = "", user: str = "system", evacuate: bool = False,
             priority: int = 5, src_key=None) -> dict | None:
        st, y = self.st, self.yard
        if v in self.busy:
            return None                                   # already moving: conflict prevented
        if st.slot_occ[s] >= 0 and st.slot_occ[s] != v or st.slot_res[s] >= 0 and st.slot_res[s] != v:
            raise ValueError(f"{y.slot_ids[s]} is not free")
        status = int(st.v_status[v])
        old = int(st.v_slot[v])
        if status == V_PARKED:
            st.unpark(v)
            self._tr_slot(old, "FREE", None)
        elif status == V_ASSIGNED and old >= 0:
            st.slot_res[old] = -1
            st.slot_mv[old] = -1
            st.slot_mvc[old] = -1
            self._tr_slot(old, "FREE", None)
        elif status in (V_ARRIVED, V_PICKED):
            pass
        else:
            raise ValueError(f"{st.vin[v]} is {status} and cannot be moved")
        st.reserve(s, v)
        vin = st.vin[v]
        mid = f"MV{uuid.uuid4().hex[:8].upper()}"
        rules = Rules(lane=self.net.rules.lane) if evacuate else None
        src = src_key or (("slot", y.slot_ids[old]) if old >= 0 and status != V_PICKED else y.entry)
        r = self.net.route(src, ("slot", y.slot_ids[s]), "car", rules=rules or self.net.rules)
        m = dict(move_id=mid, vin=vin, kind=kind, from_slot=y.slot_ids[old] if old >= 0 else None, to_slot=y.slot_ids[s],
                 to_point=None, driver_id=None, truck_id=None, status="in_progress", reason=reason, created_ts=self.now_iso(),
                 started_ts=self.now_iso(), done_ts=None, route_m=r.get("metres"), user=user, priority=priority,
                 route_nodes=r.get("nodes") or [], eta_s=r.get("seconds"))
        self._save_move(m)
        self.audit.record(user, "-", f"move.{kind}", vin, from_slot=m["from_slot"], to_slot=m["to_slot"], reason=reason)
        if self.tracking is not None:
            self._tr_slot(s, "RESERVED", vin)
            with self.tracking.lock:
                veh = self.tracking._veh(vin)
                veh.update(status="ASSIGNED", planned_slot=y.slot_ids[s], moving=True)
            path = y.path_ll(r["xy"]) if r.get("ok") else None
            self.publish(dict(k="assign", vin=vin, slot=y.slot_ids[s], path=path, move=kind))
        if self.instant:
            drv = self.roster.take("inbound", mid)
            self._finish(m, v, s, drv, r.get("metres") or 0.0, (r.get("seconds") or 0.0) + 60.0)
        else:
            self.busy.add(v)
            self.active[mid] = m
            self.sim.env.process(self._drive_move(m, v, src, s, rules))
        return {k: m[k] for k in ("move_id", "vin", "kind", "from_slot", "to_slot", "status", "route_m", "driver_id", "reason")}

    def _finish(self, m, v, s, drv, metres, est_s):
        st = self.st
        st.park(v, s)
        self._tr_parked(v, s)
        self.roster.release(drv, metres, est_s)
        m.update(status="done", done_ts=self.now_iso(), driver_id=drv)
        self._save_move(m)

    def _drive_move(self, m, v, src, s, rules):
        """SimPy process: wait for a yard driver, drive the car on the rule-aware route, park it."""
        sim, y = self.sim, self.yard
        drv = None
        try:
            with sim.in_drivers.request() as req:
                yield req
                drv = self.roster.take("inbound", m["move_id"])
                m.update(driver_id=drv, started_ts=self.now_iso())
                self._save_move(m)
                yield sim.env.timeout(self.cfg.get("walk_to_car_s", 60) + sim.c["unpark_manoeuvre_s"])
                h = float(y.slot_heading[y.slot_index()[src[1]]]) if src[0] == "slot" else None
                yield from self.drive(self.st.vin[v], src, ("slot", y.slot_ids[s]), rules=rules, start_heading=h)
                yield sim.env.timeout(sim.c["park_manoeuvre_s"])
                self._finish(m, v, s, drv, m.get("route_m") or 0.0, 0.0)
        finally:
            self.busy.discard(v)
            self.active.pop(m["move_id"], None)
            if m["status"] != "done":
                self.roster.release(drv)

    def drive(self, vin: str, a_key, b_key, rules=None, start_heading=None, cls: str = "car", model: str | None = None):
        """Emit MOVE samples of a rule-aware trajectory (twin/drive.py on the network under the rules)."""
        from twin import drive as D
        sim = self.sim
        G = self.net.digraph(cls, rules)
        try:
            tr = D.plan(G, a_key, b_key, model=model or self._model(vin), start_heading=start_heading)
        except (ValueError, KeyError):
            xy = self.net.path_xy(a_key, b_key, cls)
            yield from sim.move_along(vin, xy, max(20.0, sum(np.hypot(*np.diff(np.array(xy), axis=0).T)) / 3.0) if len(xy) > 1 else 20.0,
                                      kind=cls if cls == "truck" else "car")
            return
        t_prev, next_emit = 0.0, 0.0
        for smp in tr.samples:
            if smp["t"] + 1e-9 < next_emit and smp is not tr.samples[-1]:
                continue
            if smp["t"] > t_prev:
                yield sim.env.timeout(smp["t"] - t_prev)
                t_prev = smp["t"]
            sim.emit("MOVE", vin=vin, xy=(smp["x"], smp["y"]), heading=smp["h"], kind="car", exact=True,
                     v=smp["v"], gear=smp["gear"], steer=smp["steer"])
            next_emit = smp["t"] + 1.0

    def _model(self, vin):
        v = self.st.vidx.get(vin)
        return self.st.v_model[v] if v is not None else None

    def _save_move(self, m: dict):
        x(self.con, "INSERT OR REPLACE INTO moves (move_id, vin, kind, from_slot, to_slot, to_point, driver_id, truck_id, status, reason, "
                    "created_ts, started_ts, done_ts, route_m, user) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
          tuple(m.get(k) for k in ("move_id", "vin", "kind", "from_slot", "to_slot", "to_point", "driver_id", "truck_id", "status",
                                   "reason", "created_ts", "started_ts", "done_ts", "route_m", "user")))

    # ------------------------------------------------------------------ simulator hooks
    def on_event(self, e: dict):
        """Every simulator / sensor event passes here first: keeps the VIN ledger in step."""
        et = e.get("event_type")
        vin = e.get("vin")
        if not vin:
            return
        try:
            if et == "VDS_ENTRY":
                self.ledger.credit(vin, e.get("ts") or self.now_iso(), "VDS entry", ref=e.get("source"))
            elif et == "LOADED":
                self.ledger.debit(vin, e.get("ts") or self.now_iso(), "loaded", ref=(e.get("payload") or {}).get("truck_id"))
        except VinError as err:
            if self.tracking is not None and et == "VDS_ENTRY":
                with self.tracking.lock:
                    self.tracking._alert(dict(type="DUPLICATE_VIN", severity="high", vin=vin, text=str(err)))

    def tick(self):
        """Called about once a second by the live loop: time-based closures, zone caps, restores, drivers."""
        from . import parking
        key = (self.overlay.version, self.overlay.resolve(self.now_iso()).signature(),
               tuple(sorted(np.unique(self.yard.slot_zone[parking.zone_capped(self)]).tolist())))
        if key != self._state_key:
            self._state_key = key
            res = parking.apply(self, reason="scheduled change")
            if res["moves"] or res["restored"]:
                self.audit.record("system", "-", "overlay.apply", f"v{self.overlay.version}",
                                  moves=len(res["moves"]), restored=len(res["restored"]))
        elif self.st.preferred:
            parking.restore_preferred(self)
        self.trucks.tick()
        if int(self.now_s()) // 60 != getattr(self, "_last_sync", -1):
            self._last_sync = int(self.now_s()) // 60
            if self.closed is not None and (self.closed.any() or self.cut_off.any()):
                parking._sync_tracking(self)              # closed slots freed by tracking show BLOCKED, not FREE
        if int(self.now_s()) // 300 != getattr(self, "_last_sample", -1):
            self._last_sample = int(self.now_s()) // 300
            self.roster.sample()
