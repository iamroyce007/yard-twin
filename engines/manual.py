"""Manual truck loading: the user names the exact VINs for each truck (default 7 trucks x 7 cars).

For each truck the cars load upper deck first, then lower (engines.carrier: tallest ride low; typed order otherwise). Every VIN is checked (known, PARKED,
not promised to another truck, not entered twice) and described (model, variant, colour, body type, slot,
days in yard, older same-spec cars left behind). Trucks are then scheduled in the order given:
  - a truck goes to the OBL bay (B1-B3) that gets it out soonest,
  - it waits for a free bay position (config sim.bay_positions per bay) and for drivers from the shared
    outbound pool (config sim.drivers_outbound, at most sim.max_drivers_per_truck per truck),
  - pick routes are the optimised multi-driver routes of engines.routing (shortest drive on the one-way graph).
Times come with the error band measured on the simulated trucks: predicted vs actual bay-to-exit time.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import carrier as CAR
from . import loading as LD
from . import routing
from .pick import PickLine
from .state import V_PARKED, YardState

ROOT = Path(__file__).resolve().parents[1]


@lru_cache(maxsize=1)
def prediction_error() -> dict:
    """Error of the bay-to-exit prediction over the simulated trucks (actual - predicted), minutes."""
    f = ROOT / "data" / "sim" / "records_optimised.json"
    try:
        t = json.loads(f.read_text())["trucks"]
        e = np.array([(r["t_out"] - r["t_at_bay"] - r["pred_bay_to_out_s"]) / 60 for r in t
                      if r.get("t_out") and r.get("t_at_bay") and r.get("pred_bay_to_out_s")])
        if len(e) < 30:
            raise ValueError
        b = float(e.mean())                                   # systematic offset: added to every prediction
        r = e - b
        return dict(n=int(len(e)), bias_min=round(b, 2), mae_min=round(float(np.abs(r).mean()), 2),
                    p90_abs_min=round(float(np.percentile(np.abs(r), 90)), 2))
    except Exception:
        return dict(n=0, bias_min=0.0, mae_min=None, p90_abs_min=None)


def spec_of(st: YardState):
    inv = {code: key for key, code in st.mvc_codes.items()}
    return lambda v: inv.get(int(st.v_mvc[v]), ("?", "?", "?"))


def describe(st: YardState, vin: str, now: float, vehicles: dict | None = None) -> dict:
    """VIN -> what the yard knows about it, plus whether it can be loaded."""
    vin = vin.strip().upper()
    v = st.vidx.get(vin)
    if v is None:
        return dict(vin=vin, ok=False, problem="VIN not in the yard")
    m, var, col = spec_of(st)(v)
    status = int(st.v_status[v])
    slot = int(st.v_slot[v])
    try:
        from twin.catalog import load as catalog
        body = catalog().models[m].body
    except Exception:
        body = None
    d = dict(vin=vin, vidx=int(v), model=m, variant=var, colour=col, body_type=body,
             slot_id=st.yard.slot_ids[slot] if status == V_PARKED and slot >= 0 else None,
             days_in_yard=round((now - float(st.v_entry[v])) / 86400, 1),
             days_since_production=round((now - float(st.v_prod[v])) / 86400, 1), ok=True, problem=None)
    if slot >= 0 and status == V_PARKED:
        ll = st.yard.slot_ll[slot]                        # where the car is: slot centroid (lon, lat)
        d["slot_lonlat"] = [round(float(ll[0]), 7), round(float(ll[1]), 7)]
    if v in st.v_defect:
        d.update(ok=False, problem=f"reported defective: {st.v_defect[v]['defect']}", defective=True)
    elif status != V_PARKED:
        d.update(ok=False, problem="not parked (still moving or already shipped)")
    elif v in st.v_reserved_for:
        d.update(ok=False, problem=f"already promised to truck {st.v_reserved_for[v]}")
    # FIFO check by production time: free, non-defective cars of the same model+variant+colour built earlier
    d["older_same_spec"] = sum(1 for u in LD.available(st, int(st.v_mvc[v]), {v}) if st.v_prod[u] < st.v_prod[v])
    return d


def plan(st: YardState, trucks: list[dict], c: dict, now: float, vehicles: dict | None = None,
         max_trucks: int = 0, max_cars: int = 0, auto_substitute: bool = True,
         fifo_window_h: float = LD.FIFO_WINDOW_H) -> dict:
    y = st.yard
    if max_trucks and len(trucks) > max_trucks:     # 0 = no limit
        raise ValueError(f"at most {max_trucks} trucks")
    seen: dict[str, str] = {}
    out_trucks = []
    for k, t in enumerate(trucks):
        tid = (t.get("truck_id") or f"T{k + 1}").strip()
        vins = [s.strip().upper() for s in t.get("vins", []) if s and s.strip()]
        cap = int(t.get("capacity") or 0) or max_cars or max(7, len(vins))   # any carrier size
        if max_cars and len(vins) > max_cars:
            raise ValueError(f"truck {tid}: at most {max_cars} cars")
        if len(vins) > cap:
            raise ValueError(f"truck {tid}: {len(vins)} cars for a {cap}-car carrier")
        cars = []
        for vin in vins:
            d = describe(st, vin, now, vehicles)
            if vin in seen:
                d.update(ok=False, problem=f"also entered for truck {seen[vin]}")
            seen.setdefault(vin, tid)
            cars.append(d)
        out_trucks.append(dict(truck_id=tid, cars=cars, capacity=cap))

    # substitutions: an entered VIN that is defective / not parked / promised elsewhere / entered twice is
    # replaced by the best free car of the same spec for this truck's bay (oldest production, then nearest)
    taken = {d["vidx"] for t in out_trucks for d in t["cars"] if d.get("ok")}
    for t in out_trucks:
        ok_v = [d["vidx"] for d in t["cars"] if d.get("ok")]
        bay = LD.nearest_bay(st, ok_v) if ok_v else (list(y.bays)[0] if y.bays else None)
        for i, d in enumerate(t["cars"]):
            if d.get("ok") or d.get("vidx") is None or not auto_substitute:
                continue
            r, why = LD.choose(st, int(st.v_mvc[d["vidx"]]), bay, exclude=taken, window_h=fifo_window_h)
            if r is None:
                d["replacement_problem"] = why["rule"]
                continue
            taken.add(r)
            nd = describe(st, st.vin[r], now, vehicles)
            nd["substituted_for"] = dict(vin=d["vin"], problem=d["problem"])
            nd["choice"] = why
            t["cars"][i] = nd

    err = prediction_error()
    bays = list(y.bays)
    pos = int(c.get("bay_positions", 1))
    D = int(c.get("drivers_outbound", 12))
    max_dr = int(c.get("max_drivers_per_truck", 4))
    v_kmh = c["truck_speed_kmh"] / 3.6
    drivers_free = [0.0] * D
    bay_free = {b: [0.0] * pos for b in bays}
    spec = spec_of(st)
    for t in out_trucks:
        good = CAR.deck_plan([d for d in t["cars"] if d["ok"]], t["capacity"])    # loading order: upper deck, then lower
        t["loadable"] = len(good)
        if not good:
            t.update(bay=None, note="no loadable VINs")
            continue
        picks = []
        for seq, d in enumerate(good, 1):
            m, var, col = spec(d["vidx"])
            picks.append(PickLine(seq, m, var, col, 1, seq, [d["vidx"]]))
        n_dr = max(1, min(max_dr, len(good)))
        best = None
        for b in bays:
            row = y.bay_index(b)
            p = routing.plan(st, picks, row, n_dr, optimise=True, c=c)
            to_bay = y.truck_gate_to_bay_m.get(b, 300.0) / v_kmh
            back = y.bay_to_truck_gate_m.get(b, 300.0) / v_kmh
            slot_t = min(bay_free[b])
            at_bay = max(to_bay, slot_t)
            drv_t = sorted(drivers_free)[n_dr - 1]
            start = max(at_bay, drv_t)
            out_bay = start + p["pred_bay_to_out_s"] + (err["bias_min"] or 0.0) * 60    # bias-corrected
            exit_t = out_bay + back
            if best is None or exit_t < best["exit"]:
                best = dict(bay=b, p=p, to_bay=to_bay, at_bay=at_bay, start=start, out_bay=out_bay, exit=exit_t, back=back)
        b, p = best["bay"], best["p"]
        # book the bay position and the drivers
        i = int(np.argmin(bay_free[b])); bay_free[b][i] = best["out_bay"]
        order = np.argsort(drivers_free)[:n_dr]
        for j in order:
            drivers_free[j] = best["start"] + p["makespan_s"]
        for d in good:
            d.pop("vidx", None)
        for d in t["cars"]:
            d.pop("vidx", None)
        routes = routing.route_output(st, ("obl_bay", b), p)
        band = err["p90_abs_min"]
        t.update(bay=b, drivers=n_dr,
                 wait_min=round((best["start"] - best["to_bay"]) / 60, 1),
                 at_bay_min=round(best["at_bay"] / 60, 1), picking_starts_min=round(best["start"] / 60, 1),
                 picking_min=round(p["makespan_s"] / 60, 1), loaded_min=round((best["start"] + p["load_end_s"]) / 60, 1),
                 exit_min=round(best["exit"] / 60, 1), exit_err_p90_min=band,
                 drive_distance_m=round(p["distance_m"], 1), routes=routes)
    planned = [t for t in out_trucks if t.get("bay")]
    return dict(trucks=out_trucks,
                summary=dict(trucks=len(out_trucks), cars=sum(len(t["cars"]) for t in out_trucks),
                             loadable=sum(t["loadable"] for t in out_trucks),
                             all_out_min=round(max((t["exit_min"] for t in planned), default=0.0), 1),
                             drivers_pool=D, bay_positions=pos, bays=bays,
                             fifo_window_h=fifo_window_h, load_per_car_s=c["load_per_car_s"], truck_checkin_s=c.get("truck_checkin_s", 0)),
                prediction_error=err)
