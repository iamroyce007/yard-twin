"""KPIs (spec 7.4) from simulation / live records.

Truck TAT (in -> out) split into waiting (gate -> bay position), picking (at bay -> last car at the
bay), loading (last car at bay -> loading done) and exit (paperwork + drive out); cars per truck and
load factor; pickup distance / time per car (mean, P90); allocation travel; yard occupancy by type and
zone; stock ageing (dwell of shipped cars, age of stock) and FIFO violations; alerts.
"""
from __future__ import annotations

from collections import Counter

import numpy as np


def _stats(x) -> dict:
    x = np.asarray([v for v in x if v is not None and np.isfinite(v)], float)
    if len(x) == 0:
        return dict(n=0, mean=None, p50=None, p90=None, max=None)
    return dict(n=int(len(x)), mean=round(float(x.mean()), 2), p50=round(float(np.percentile(x, 50)), 2),
                p90=round(float(np.percentile(x, 90)), 2), max=round(float(x.max()), 2))


def compute(rec: dict, t_from: float | None = None, t_to: float | None = None) -> dict:
    tr = [t for t in rec["trucks"] if t.get("t_out") is not None
          and (t_from is None or t["t_in"] >= t_from) and (t_to is None or t["t_in"] < t_to)]
    picks = [p for p in rec["picks"] if (t_from is None or p["t"] >= t_from) and (t_to is None or p["t"] < t_to)]
    allocs = [a for a in rec["allocs"] if (t_from is None or a["t"] >= t_from) and (t_to is None or a["t"] < t_to)]
    m = lambda f: [f(t) / 60 for t in tr]
    out = dict(
        trucks=len(tr),
        tat_min=_stats(m(lambda t: t["t_out"] - t["t_in"])),
        tat_waiting_min=_stats(m(lambda t: t["t_bay"] - t["t_in"])),
        tat_picking_min=_stats(m(lambda t: t["t_last_car"] - t["t_at_bay"])),
        tat_loading_min=_stats(m(lambda t: t["t_load_end"] - t["t_last_car"])),
        tat_exit_min=_stats(m(lambda t: t["t_out"] - t["t_load_end"])),
        cars_per_truck=_stats([t["loaded"] for t in tr]),
        load_factor=round(sum(t["loaded"] for t in tr) / max(sum(t["capacity"] for t in tr), 1), 4),
        order_fill=round(sum(t["loaded"] for t in tr) / max(sum(t["ordered"] for t in tr), 1), 4),
        pick_distance_m=_stats([p["distance_m"] for p in picks]),
        pick_time_min=_stats([p["time_s"] / 60 for p in picks]),
        relocations_per_pick=round(sum(p["relocations"] for p in picks) / max(len(picks), 1), 3),
        alloc_distance_m=_stats([a["distance_m"] for a in allocs]),
        alloc_fallback=sum(a["fallback"] for a in allocs),
        alloc_overflow=sum(a.get("overflow", False) for a in allocs),
        alloc_ms=_stats([a["ms"] for a in allocs]),
        fifo_violations=sum(t.get("fifo_violations", 0) for t in tr),
        fifo_violation_rate=round(sum(t.get("fifo_violations", 0) for t in tr) / max(len(picks), 1), 4),
        shortage_lines=sum(t.get("shortage_lines", 0) for t in tr),
        shortage_cars=sum(t.get("shortage_cars", 0) for t in tr),
        dwell_days_shipped=_stats([p["dwell_d"] for p in picks]),
        alerts=dict(Counter(a["type"] for a in rec.get("alerts", []))),
    )
    snaps = rec.get("snapshots", [])
    if snaps:
        last = snaps[-1]
        out["occupancy_end"] = last["occupancy"]
        out["stock_age_end_days"] = last["age"]
        out["occupancy_mean"] = {t: round(float(np.mean([s["occupancy"][t]["utilisation"] for s in snaps])), 4)
                                 for t in last["occupancy"]}
    return out


def compare(a: dict, b: dict) -> list[dict]:
    """Rows (metric, optimised, baseline, delta %) for the headline KPIs (lower is better unless noted)."""
    rows = []

    def add(name, va, vb, higher_better=False):
        d = None if (va is None or vb in (None, 0)) else round(100 * (va - vb) / abs(vb), 1)
        rows.append(dict(metric=name, optimised=va, baseline=vb, delta_pct=d,
                         better="optimised" if d is not None and ((d < 0) != higher_better) and d != 0 else
                         ("baseline" if d not in (None, 0) else "=")))
    for k, lab in (("tat_min", "Truck TAT mean (min)"), ("tat_waiting_min", "  waiting (min)"),
                   ("tat_picking_min", "  picking (min)"), ("tat_loading_min", "  loading after last car (min)"),
                   ("tat_exit_min", "  exit (min)")):
        add(lab, a[k]["mean"], b[k]["mean"])
    add("Truck TAT P90 (min)", a["tat_min"]["p90"], b["tat_min"]["p90"])
    add("Pickup distance per car mean (m)", a["pick_distance_m"]["mean"], b["pick_distance_m"]["mean"])
    add("Pickup distance per car P90 (m)", a["pick_distance_m"]["p90"], b["pick_distance_m"]["p90"])
    add("Pickup time per car mean (min)", a["pick_time_min"]["mean"], b["pick_time_min"]["mean"])
    add("Pickup time per car P90 (min)", a["pick_time_min"]["p90"], b["pick_time_min"]["p90"])
    add("Relocations per pick", a["relocations_per_pick"], b["relocations_per_pick"])
    add("Parking travel per car mean (m)", a["alloc_distance_m"]["mean"], b["alloc_distance_m"]["mean"])
    add("Cars per truck", a["cars_per_truck"]["mean"], b["cars_per_truck"]["mean"], True)
    add("Load factor", a["load_factor"], b["load_factor"], True)
    add("FIFO violations", a["fifo_violations"], b["fifo_violations"])
    add("Dwell of shipped cars P90 (days)", a["dwell_days_shipped"]["p90"], b["dwell_days_shipped"]["p90"])
    add("Shortage lines", a["shortage_lines"], b["shortage_lines"])
    return rows
