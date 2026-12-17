"""Live yard dashboard: one call with every headline number the control room watches.

Cars (in yard, incoming, outgoing, moving, promised), trucks by state, drivers, slots, closures, alerts,
today's hourly in/out from the VIN ledger, stock by model and the busiest zones.
"""
from __future__ import annotations

from collections import Counter

import numpy as np

from engines.state import V_ARRIVED, V_ASSIGNED, V_LOADED, V_PARKED, V_PICKED, V_SHIPPED

from .store import q

TRUCK_STATES = ("PLANNED", "ARRIVING", "GATE", "WAITING", "AT_BAY", "LOADING", "DELAYED", "ROUTE_BLOCKED", "BROKEN", "OUT")


def build(ctx) -> dict:
    st, y, tr = ctx.st, ctx.yard, ctx.tracking
    now = ctx.now_iso()
    day = now[:10]
    n = st.n_vehicles
    vs = st.v_status[:n]
    cnt = Counter(int(s) for s in vs)
    in_yard = cnt[V_ARRIVED] + cnt[V_ASSIGNED] + cnt[V_PARKED] + cnt[V_PICKED]

    # ledger: today's credits (arrivals, excluding the opening balance) and debits (loaded / removed) per hour
    rows = q(ctx.con, "SELECT substr(ts, 12, 2) AS h, txn, COUNT(*) AS n FROM vin_ledger WHERE ts >= ? "
                      "AND reason != 'opening balance' GROUP BY h, txn", (day,))
    hours = [dict(h=f"{h:02d}", incoming=0, outgoing=0) for h in range(24)]
    inc = out = 0
    for r in rows:
        try:
            h = int(r["h"])
        except (TypeError, ValueError):
            continue
        if r["txn"] == "CREDIT":
            hours[h]["incoming"] += r["n"]
            inc += r["n"]
        elif r["txn"] == "DEBIT":
            hours[h]["outgoing"] += r["n"]
            out += r["n"]
    cur_h = int(now[11:13])
    hours = hours[:cur_h + 1]

    # trucks: in the yard (tracking) + planned by ops but not arrived
    tstat = Counter()
    tat, loaded_today = [], 0
    for t in list(tr.trucks.values()) if tr is not None else []:
        s = t.get("status", "")
        if s == "OUT":
            if str(t.get("ts_in", ""))[:10] == day or (t.get("t_out") or 0) >= ctx.now_s() - 86400:
                tstat["OUT"] += 1
                if t.get("tat_s"):
                    tat.append(t["tat_s"] / 60)
        else:
            tstat[s] += 1
    for t in ctx.trucks.t.values():
        if t["status"] in ("PLANNED", "DELAYED", "BROKEN", "ROUTE_BLOCKED"):
            tstat[t["status"]] += 1
        elif t["status"] == "ARRIVING":
            tstat["ARRIVING"] += 1
        elif t["status"] == "DEPARTED" and (tr is None or t["truck_id"] not in tr.trucks) and str(t.get("created", ""))[:10] == day:
            tstat["OUT"] += 1                       # finished at once (twin paused): never passed the gate tracker
    in_yard_trucks = sum(tstat[s] for s in ("GATE", "WAITING", "AT_BAY", "LOADING", "ROUTE_BLOCKED"))

    cap = ctx.roster.capacity()
    usable = st.usable
    occ = st.slot_occ >= 0
    res = st.slot_res >= 0
    alerts = list(tr.alerts)[:200] if tr is not None else []
    recent = [a for a in alerts if a.get("t", 0) >= ctx.now_s() - 3600]

    models = Counter(st.v_model[v] for v in range(n) if vs[v] in (V_ARRIVED, V_ASSIGNED, V_PARKED, V_PICKED))
    zones = Counter(str(y.slot_zone[i]) for i in np.where(occ)[0])
    zcap = Counter(str(y.slot_zone[i]) for i in np.where(usable | occ)[0])
    busiest = sorted(((z, zones[z], zcap[z]) for z in zcap), key=lambda x: -x[2])[:10]      # the 10 largest lots

    from . import overlay as OV
    closures = Counter(OV.status(c, now) for c in ctx.overlay.doc["closures"])
    return dict(
        clock=now, mode=getattr(ctx.live, "mode", "demo") if ctx.live is not None else "demo",
        cars=dict(in_yard=in_yard, parked=cnt[V_PARKED], incoming_to_slot=cnt[V_ARRIVED] + cnt[V_ASSIGNED],
                  being_picked=cnt[V_PICKED], promised=len(st.v_reserved_for), held_defect=len(st.v_defect),
                  moving_ops=len(ctx.busy), incoming_today=inc, outgoing_today=out,
                  shipped_total=cnt[V_LOADED] + cnt[V_SHIPPED]),
        trucks=dict(in_yard=in_yard_trucks, arriving=tstat["ARRIVING"] + tstat["GATE"], waiting=tstat["WAITING"],
                    at_bay=tstat["AT_BAY"], loading=tstat["LOADING"], planned=tstat["PLANNED"], delayed=tstat["DELAYED"],
                    broken=tstat["BROKEN"], blocked=tstat["ROUTE_BLOCKED"], departed_today=tstat["OUT"],
                    tat_mean_min=round(float(np.mean(tat)), 1) if tat else None,
                    tat_p90_min=round(float(np.percentile(tat, 90)), 1) if tat else None),
        drivers=dict(free=cap["max_simultaneous_moves"],
                     inbound=dict(free=cap["inbound"]["free"], busy=cap["inbound"].get("sim_busy", cap["inbound"]["busy"]),
                                  off=cap["inbound"]["off"], on_shift=cap["inbound"]["on_shift"]),
                     outbound=dict(free=cap["outbound"]["free"], busy=cap["outbound"].get("sim_busy", cap["outbound"]["busy"]),
                                   off=cap["outbound"]["off"], on_shift=cap["outbound"]["on_shift"])),
        slots=dict(total=int(y.n_slots), usable=int(usable.sum()), base_usable=int(st.base_usable.sum()),
                   occupied=int(occ.sum()), reserved=int(res.sum()), free=int((usable & ~occ & ~res).sum()),
                   closed=int(ctx.closed.sum()) if ctx.closed is not None else 0,
                   cut_off=int(ctx.cut_off.sum()) if ctx.cut_off is not None else 0,
                   occupancy_pct=round(100 * float(occ.sum()) / max(1, int(st.base_usable.sum())), 1)),
        closures=dict(active=closures["active"], scheduled=closures["scheduled"]),
        alerts=dict(last_hour=len(recent), high=sum(1 for a in recent if a.get("severity") == "high"),
                    latest=[{k: a.get(k) for k in ("ts", "type", "severity", "text", "vin", "slot_id")} for a in alerts[:8]]),
        hourly=hours,
        models=[dict(model=m, n=c) for m, c in models.most_common()],
        zones=[dict(zone=z, occupied=o, capacity=c) for z, o, c in busiest],
    )
