"""Binding of the operations layer to the running twin (api/main.py `Live`), demo / live mode, layout publish.

attach(lv)            builds the OpsContext for lv's current simulator and tracking service, opens the VIN
                      ledger with the stock in the yard, applies the overlay, makes the simulator's own trips
                      follow the runtime rules (sim.net).
set_mode(lv, mode)    demo: synthetic arrivals and trucks run (the original simulation).
                      live: every synthetic process stops; the clock runs at 1x; vehicles, trucks and moves
                      only come from the API / sensors (POST /events). The stock in the yard is kept.
publish_layout(lv)    the edited annotation file is rebuilt into a new yard model and the live inventory is
                      carried across by slot id (cars whose slot disappeared get the next-best slot).
Both go through transplant(): the simulator is rebuilt on the same clock and the state copied into it.
Cars in the middle of a trip are placed at their destination slot (or back in their slot); trucks of
the old simulator and active ops trucks are stopped and their cars released (listed in the result).
"""
from __future__ import annotations

import json
import threading
import time

import simpy

from engines.state import V_ARRIVED, V_ASSIGNED, V_PARKED, V_PICKED
from twin.geo import DATA, config

from . import parking
from .context import OpsContext
from .overlay import Overlay

_OVERLAY: Overlay | None = None


def overlay() -> Overlay:
    global _OVERLAY
    if _OVERLAY is None:
        _OVERLAY = Overlay()
    return _OVERLAY


def attach(lv) -> OpsContext:
    ctx = OpsContext(lv.yard, lv.sim.st, lv.con, sim=lv.sim, tracking=lv.tracking, live=lv, overlay=overlay(),
                     pcon=getattr(lv, "pcon", None))
    lv.pcon = ctx.pcon
    ctx.mode = getattr(lv, "mode", "demo")
    lv.ops = ctx
    lv.sim.net = ctx.net
    st = lv.sim.st
    ctx.ledger.opening([st.vin[v] for v in range(st.n_vehicles) if st.v_status[v] <= V_PICKED], ctx.now_iso())
    ctx.roster.sync_sim()
    ctx.instant_override = True                    # nothing animates before the clock starts
    try:
        parking.apply(ctx, reason="start")
    finally:
        ctx.instant_override = None
    return ctx


def _stop(lv) -> bool:
    running = bool(lv.thread and lv.thread.is_alive() and not lv.paused)
    lv.stop.set()
    if lv.thread:
        lv.thread.join(timeout=10)
    return running


def transplant(lv, new_yard=None, mode: str | None = None, user: str = "system") -> dict:
    from engines.baseline import Baseline, Optimised
    from sim.simulate import Sim
    from tracking.ingest import TrackingService
    with lv.lock:
        was_running = _stop(lv)
        old, old_ctx = lv.sim, getattr(lv, "ops", None)
        ost = old.st
        yard = new_yard or lv.yard
        mode = mode or getattr(lv, "mode", "demo")
        now = float(old.env.now)
        pol = Optimised() if lv.policy_name == "optimised" else Baseline(config()["seed"], nearest=lv.policy_name == "baseline_nearest")
        sim = Sim(pol, yard=yard, days=old.days, emit=lv.on_sim_event, paced=True, realtime=lv.speed)
        sim.env = simpy.Environment(initial_time=now)
        sim.in_drivers = simpy.Resource(sim.env, old.in_drivers.capacity)
        sim.out_drivers = simpy.Resource(sim.env, old.out_drivers.capacity)
        sim.rec = old.rec
        st = sim.st
        si = yard.slot_index()
        placed, moved, unplaced = 0, [], []
        orphans = []
        stopped_trucks = sorted({t for t in ost.v_reserved_for.values()})
        for v in range(ost.n_vehicles):
            status = int(ost.v_status[v])
            if status > V_PICKED:
                continue
            nv = st.add_vehicle(ost.vin[v], ost.v_model[v], ost.v_variant[v], ost.v_colour[v], ost.v_body[v],
                                float(ost.v_entry[v]), float(ost.v_prod[v]))
            if v in ost.v_defect:
                st.v_defect[nv] = ost.v_defect[v]
            if v in ost.v_cat:
                st.v_cat[nv] = ost.v_cat[v]
            if v in ost.preferred and ost.yard.slot_ids[ost.preferred[v]] in si:
                st.preferred[nv] = si[ost.yard.slot_ids[ost.preferred[v]]]
            s_old = int(ost.v_slot[v])
            sid = ost.yard.slot_ids[s_old] if s_old >= 0 else None
            s = si.get(sid) if sid else None
            if status in (V_PARKED, V_ASSIGNED, V_PICKED) and s is not None and st.base_usable[s] \
                    and st.slot_occ[s] == -1 and st.slot_res[s] == -1:
                st.reserve(s, nv)
                st.park(nv)
                placed += 1
            else:
                orphans.append((nv, sid))
        st.now = now
        sim.st.now = now
        for nv, sid in sorted(orphans, key=lambda o: st.v_entry[o[0]]):
            a = pol.allocate(st, nv)
            if a.slot is None:
                unplaced.append(dict(vin=st.vin[nv], was=sid))
                continue
            st.reserve(a.slot, nv)
            st.park(nv)
            moved.append(dict(vin=st.vin[nv], was=sid, now=a.slot_id))
        lv.sim = sim
        lv.yard = yard
        lv.mode = mode
        lv.tracking = TrackingService(yard, lv.con, lv.enu)
        lv.tracking.subscribe(lv._fanout)
        lv.bootstrap_tracking()
        if mode == "demo":
            end = sim.end
            for r in sim.arrivals:
                if now <= sim.sec(r["vds_entry_ts"]) < end:
                    sim.env.process(sim.car(r))
            for r in sim.truck_rows:
                if now <= sim.sec(r["truck_in_ts"]) < end:
                    sim.env.process(sim.truck(r))
            sim.env.process(sim.snapshots())
        else:
            lv.speed = 1.0
        lv.started = True
        prev_trucks = old_ctx.trucks.list(active_only=True) if old_ctx else []
        ctx = attach(lv)
        ctx.audit.record(user, "-", "runtime.transplant", mode, placed=placed, moved=len(moved), unplaced=len(unplaced))
        try:
            from api import main as M
            M._static_cache.clear()
        except Exception:  # noqa: BLE001
            pass
        lv.stop.clear()
        if was_running:
            lv.start()
        lv._fanout(dict(k="layout", mode=mode, slots=yard.n_slots, version=ctx.overlay.version))
        return dict(mode=mode, slots=yard.n_slots, usable=int(st.usable.sum()), vehicles=placed + len(moved),
                    kept_in_slot=placed, reallocated=moved[:200], reallocated_count=len(moved), unplaced=unplaced,
                    stopped_sim_trucks=stopped_trucks, stopped_ops_trucks=[t["truck_id"] for t in prev_trucks],
                    running=was_running)


def set_mode(lv, mode: str, user: str = "system") -> dict:
    if mode not in ("demo", "live"):
        raise ValueError("mode must be demo or live")
    res = transplant(lv, mode=mode, user=user)
    if mode == "live" and not res["running"]:
        lv.start(1.0)
        res["running"] = True
    if mode == "demo":                       # back to the demo: running again at the demo speed
        lv.start(float(config()["sim"]["accel"]))
        res["running"] = True
    return res


def publish_layout(lv, user: str = "system") -> dict:
    """Rebuild the yard model from the (already saved) annotation file and carry the state across."""
    import twin.yard_model as ym
    t0 = time.time()
    yard = ym.load(rebuild=True)
    res = transplant(lv, new_yard=yard, user=user)
    try:
        from recon import markings
        from twin.geo import ENU
        mk = markings.build(ENU.default(), yard)
        (DATA / "3d" / "markings.json").write_text(json.dumps(mk))
        res["markings_3d"] = "rebuilt"
    except Exception as e:  # noqa: BLE001
        res["markings_3d"] = f"not rebuilt: {e}"
    res["rebuild_s"] = round(time.time() - t0, 1)
    res["validation"] = dict(slots=yard.report.get("slots"), reachable=yard.report.get("reachable"),
                             graph=yard.report.get("graph"))
    return res
