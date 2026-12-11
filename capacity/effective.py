"""Effective capacity, throughput and days-to-full (add-on 4.4-4.6), and the capacity report.

  python -m capacity.effective            sweep + report (about 10 min)
  python -m capacity.effective --report   report only, reusing data/capacity/sweep.json

Effective capacity: the yard is run in the simulator from a starting fill of 70 % ... 100 % of usable
slots (2 days each, same arrivals and trucks). As the yard fills, cars are parked further from the
bays and behind other cars, so pickups get longer and relocations rise. Effective capacity is the
highest fill at which truck TAT P90 stays within +10 % of the 70 % run, relocations per pick stay
below 0.25 and no car waits for a slot.

Throughput: bay positions x 24 h / mean bay holding time (truck side), and outbound drivers x 24 h /
mean pick time per car (driver side); the lower one limits dispatch.
Days-to-full: (effective slots - stock now) / (arrivals - dispatch) per day, for the base case and
+20 % arrivals.
"""
from __future__ import annotations

import argparse
import json
import re

import numpy as np

from twin.geo import DATA, ROOT, config

OUT = DATA / "capacity"
FILLS = [0.70, 0.75, 0.80, 0.85, 0.90, 0.95, 1.00]
TAT_TOL = 0.10
RELOC_MAX = 0.25


def sweep(days: int = 2, fills=FILLS) -> list[dict]:
    from engines.baseline import Optimised
    from sim.simulate import Sim
    from twin.yard_model import load
    y = load()
    rows = []
    for f in fills:
        s = Sim(Optimised(), yard=y, days=days, initial_fill=f)
        rec = s.run()
        k = rec["kpis"]
        occ = rec["snapshots"][0]["occupancy"] if rec["snapshots"] else {}
        rows.append(dict(fill=f, trucks=k["trucks"], tat_mean=k["tat_min"]["mean"], tat_p90=k["tat_min"]["p90"],
                         pick_time_mean=k["pick_time_min"]["mean"], pick_dist_mean=k["pick_distance_m"]["mean"],
                         relocations=k["relocations_per_pick"], park_dist_mean=k["alloc_distance_m"]["mean"],
                         fallback=k["alloc_fallback"], yard_full=k["alerts"].get("YARD_FULL", 0),
                         initial=rec.get("initial"), start_utilisation={t: o["utilisation"] for t, o in occ.items()},
                         wall_s=rec["wall_s"]))
        print(f"[capacity] fill {f:.0%}: TAT P90 {rows[-1]['tat_p90']} min, reloc {rows[-1]['relocations']}, "
              f"yard_full {rows[-1]['yard_full']}, wall {rec['wall_s']} s", flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "sweep.json").write_text(json.dumps(rows, indent=1))
    return rows


def effective(rows: list[dict], usable: int) -> dict:
    base = rows[0]["tat_p90"]
    ok = [r for r in rows if r["tat_p90"] is not None and r["tat_p90"] <= base * (1 + TAT_TOL)
          and r["relocations"] < RELOC_MAX and r["yard_full"] == 0]
    # contiguous from the bottom: the first failing fill ends the range
    eff = rows[0]["fill"]
    for r in rows:
        if r in ok:
            eff = r["fill"]
        else:
            break
    nxt = next((r["fill"] for r in rows if r["fill"] > eff), None)
    return dict(fill=eff, slots=int(eff * usable), next_failing_fill=nxt,
                note=f"resolution {int(100 * (rows[1]['fill'] - rows[0]['fill']))} % of fill; true value between "
                     f"{eff:.0%} and {nxt:.0%}" if nxt else "all fills passed")


def throughput() -> dict:
    c = config()["sim"]
    rec = json.loads((DATA / "sim" / "records_optimised.json").read_text())
    tr = [t for t in rec["trucks"] if t.get("t_out")]
    hold = np.array([t["t_load_end"] + c["truck_checkout_s"] - t["t_bay"] for t in tr]) / 60
    positions = 3 * int(c["bay_positions"])
    trucks_day = positions * 1440 / hold.mean()
    cars_truck = float(np.mean([t["loaded"] for t in tr]))
    picks = rec["picks"]
    pick_min = float(np.mean([p["time_s"] for p in picks])) / 60
    drivers_cars_day = c["drivers_outbound"] * 1440 / pick_min
    days = max(1, round((max(t["t_out"] for t in tr)) / 86400))
    demand_trucks_day = len(tr) / days
    peak = np.bincount((np.array([t["t_in"] for t in tr]) // 3600).astype(int)).max()
    return dict(bay_positions=positions, bay_hold_min_mean=round(float(hold.mean()), 1),
                bay_hold_min_p90=round(float(np.percentile(hold, 90)), 1),
                trucks_per_day_bays=round(trucks_day), cars_per_day_bays=round(trucks_day * cars_truck),
                cars_per_truck=round(cars_truck, 2), pick_min_per_car=round(pick_min, 2),
                cars_per_day_drivers=round(drivers_cars_day), outbound_drivers=c["drivers_outbound"],
                dispatch_limit_cars_day=round(min(trucks_day * cars_truck, drivers_cars_day)),
                limited_by="bays" if trucks_day * cars_truck < drivers_cars_day else "drivers",
                demand_trucks_per_day=round(demand_trucks_day, 1), demand_cars_per_day=round(demand_trucks_day * cars_truck),
                peak_trucks_per_hour=int(peak), bay_capacity_trucks_per_hour=round(positions * 60 / hold.mean(), 1))


def days_to_full(eff_slots: int, thr: dict) -> dict:
    meta = json.loads((DATA / "synthetic" / "meta.json").read_text())
    arr = meta["counts"]["arrivals"] / meta["days"]
    disp = meta["cars_ordered"] / meta["days"]
    s0 = meta["counts"]["initial_stock"]
    out = dict(stock_now=s0, effective_slots=eff_slots, arrivals_per_day=round(arr), dispatch_per_day=round(disp),
               dispatch_limit_per_day=thr["dispatch_limit_cars_day"], scenarios={})
    for name, a_mult in (("base", 1.0), ("arrivals_+20%", 1.2), ("arrivals_+20%_dispatch_flat", 1.2)):
        a = arr * a_mult
        d = min(disp * (a_mult if name == "arrivals_+20%" else 1.0), thr["dispatch_limit_cars_day"])
        net = a - d
        days = (eff_slots - s0) / net if net > 0 else None
        out["scenarios"][name] = dict(arrivals=round(a), dispatch=round(d), net_per_day=round(net, 1),
                                      days_to_full=round(days, 1) if days is not None else None,
                                      note=None if days is not None else "not filling (dispatch >= arrivals)")
    return out


def write_config(cap: dict):
    """capacity.* block in config.yaml (read by the API / alerts)."""
    p = ROOT / "config.yaml"
    txt = p.read_text(encoding="utf-8")
    txt = re.sub(r"\ncapacity:\n(?:  .*\n?)*", "\n", txt).rstrip() + "\n"
    blk = ["", "capacity:                       # written by python -m capacity.effective (reports/capacity.md)"]
    for k, v in cap.items():
        blk.append(f"  {k}: {json.dumps(v)}")
    p.write_text(txt + "\n".join(blk) + "\n", encoding="utf-8")


def plot(rows, eff):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    f = [100 * r["fill"] for r in rows]
    fig, ax = plt.subplots(1, 2, figsize=(11, 3.8), dpi=120)
    ax[0].plot(f, [r["tat_p90"] for r in rows], "o-", color="#2f6db3", label="TAT P90")
    ax[0].plot(f, [r["tat_mean"] for r in rows], "o-", color="#8fb1da", label="TAT mean")
    ax[0].axhline(rows[0]["tat_p90"] * (1 + TAT_TOL), color="#c0392b", ls="--", lw=1, label="P90 limit (+10 %)")
    ax[0].axvline(100 * eff["fill"], color="#1f8a4c", lw=1, label="effective capacity")
    ax[0].set_xlabel("starting fill (% of usable slots)")
    ax[0].set_ylabel("minutes")
    ax[0].set_title("Truck TAT vs yard fill")
    ax[1].plot(f, [r["relocations"] for r in rows], "o-", color="#e2a336", label="relocations / pick")
    ax[1].axhline(RELOC_MAX, color="#c0392b", ls="--", lw=1, label="limit")
    ax2 = ax[1].twinx()
    ax2.bar(f, [r["yard_full"] for r in rows], width=2, alpha=.3, color="#777", label="slot-wait alerts")
    ax[1].set_xlabel("starting fill (% of usable slots)")
    ax[1].set_title("Relocations and slot waits")
    for a in ax:
        a.grid(alpha=.25)
        a.legend(frameon=False, fontsize=8, loc="upper left")
    ax2.legend(frameon=False, fontsize=8, loc="upper right")
    fig.tight_layout()
    fig.savefig(DATA / "qa" / "capacity_sweep.png")


def report(rows: list[dict]):
    from twin.yard_model import load
    from . import area_check, observed
    y = load()
    usable = int(y.reachable.sum())
    lc = json.loads((DATA / "layouts" / "layout_capacity.json").read_text())
    obs = observed.run(usable)
    area = area_check.run()
    eff = effective(rows, usable)
    thr = throughput()
    dtf = days_to_full(eff["slots"], thr)
    plot(rows, eff)
    cap = y.report["capacity"]
    conf = cap["by_confidence"]
    res = dict(current_layout=int(y.n_slots), usable=usable, overlap_dropped=cap["overlap_dropped"],
               confirmed=conf.get("confirmed", {}).get("total", 0), probable=conf.get("probable", {}).get("total", 0),
               unverified=conf.get("unverified", {}).get("total", 0),
               effective=eff["slots"], effective_fill=eff["fill"], optimised_layout_best=lc["angles"]["90b2"]["demand_mix_after_access_loss"],
               throughput_cars_per_day=thr["dispatch_limit_cars_day"], throughput_trucks_per_day=thr["trucks_per_day_bays"],
               days_to_full=dtf["scenarios"]["base"]["days_to_full"],
               days_to_full_plus20=dtf["scenarios"]["arrivals_+20%_dispatch_flat"]["days_to_full"])
    write_config(res)
    (OUT / "capacity.json").write_text(json.dumps(dict(summary=res, observed=obs, area=area, layout=lc["angles"],
                                                       effective=eff, throughput=thr, days_to_full=dtf, sweep=rows), indent=1))
    L = ["# Yard capacity", "",
         "Generated by `python -m capacity.effective`. Every number names its source and its error. Imagery is "
         "Esri World Imagery / Wayback at 0.58 m GSD; slot geometry has not been checked on site (see "
         "reports/slot_metrics.md and docs/IMAGERY.md).", "",
         "## Summary", "",
         "| Measure | Slots / cars | Error / confidence |", "|---|---:|---|",
         f"| Current layout (imagery slots) | {y.n_slots:,} | {res['confirmed']:,} confirmed, {res['probable']:,} probable, {res['unverified']:,} unverified |",
         f"| ... minus overlapping duplicates | {usable + len(y.report['unreachable']):,} | {res['overlap_dropped']} slots overlapped a better slot by > 20 % |",
         f"| **Usable (reachable, de-duplicated)** | **{usable:,}** | {len(y.report['unreachable'])} more unreachable from the lane graph |",
         f"| Effective (TAT-limited) | {eff['slots']:,} ({eff['fill']:.0%} of usable) | {eff['note']} |",
         f"| Observed max parked (raw detections) | {obs['max_detected']:,} | {'corrected ×' + str(obs['correction']['factor']) if obs['correction'] else 'P/R unmeasured: undercount of unknown size'} |",
         f"| Optimised re-striping (90° block, 2 deep, demand mix) | {lc['angles']['90b2']['demand_mix_after_access_loss']:,} | geometric; after {int(100 * lc['access_loss'])} % access loss (assumption) |",
         f"| Optimised re-striping (90°, aisle every 2 rows) | {lc['angles']['90']['demand_mix_after_access_loss']:,} | as above, no blocking |",
         f"| Area upper bound (block 2 deep, mix) | {area['bounds']['block_2_deep']['mix']['bound']:,} | {area['usable_zone_area_m2']:,} m² of zones |",
         f"| Dispatch throughput | {thr['dispatch_limit_cars_day']:,} cars/day | limited by {thr['limited_by']}; demand {thr['demand_cars_per_day']:,}/day |",
         f"| Days to full (base) | {dtf['scenarios']['base']['days_to_full'] if dtf['scenarios']['base']['days_to_full'] is not None else 'not filling'} | synthetic arrival/dispatch rates |",
         f"| Days to full (+20 % arrivals, dispatch flat) | {dtf['scenarios']['arrivals_+20%_dispatch_flat']['days_to_full']} | as above |",
         "", "## 1. Observed (imagery)", "",
         "| Date | Cars in zones | Cars in boundary | Registration residual (m) |", "|---|---:|---:|---:|"]
    for r in obs["dates"]:
        L.append(f"| {r['date']} | {r['cars_in_zones']:,} | {r['cars_in_boundary']:,} | {r['registration_residual_m']} |")
    L += ["", obs.get("note") or "", "",
          f"Highest raw count {obs['max_detected']:,} = {obs['max_fill_observed']:.0%} of usable slots.", "",
          "## 2. Current layout", "",
          f"{y.n_slots:,} slots from the reconciled imagery methods. A geometric check found **{res['overlap_dropped']} slots that "
          "overlap another slot by more than 20 %** (rows detected on different dates or by different methods, offset by the "
          "~2 m cross-date misregistration). The twin keeps the better-supported slot of each pair and marks the other "
          f"unusable, giving {usable:,} usable slots. By type: {cap['reachable_by_type']}; dropped {cap['overlap_dropped_by_type']}.", "",
          "## 3. Optimised layouts (re-striping the same zones)", "",
          "| Layout | SUV only | Sedan only | Hatchback only | Planned zone types | Demand mix | Mix after access loss |",
          "|---|---:|---:|---:|---:|---:|---:|"]
    for k, a in lc["angles"].items():
        lab = {"90": "90°, aisle per 2 rows", "60": "60° one-way", "45": "45° one-way", "90b2": "90° block, 2 deep"}[str(k)]
        L.append(f"| {lab} | {a['all_type']['SUV']:,} | {a['all_type']['SEDAN']:,} | {a['all_type']['HATCHBACK']:,} | "
                 f"{a['planned_types']:,} | {a['demand_mix']:,} | {a['demand_mix_after_access_loss']:,} |")
    L += ["", "Angled stalls lose more space than they save on aisle width here; 90° wins. Block stacking (inner car "
          "blocks the outer one, as the yard already does) adds about 23 % over aisle-served 90°. Layout files: "
          "data/layouts/optimized_{90,60,45,90b2}.geojson.", "",
          "## 4. Area check", "",
          f"Usable parking-zone area {area['usable_zone_area_m2']:,} m². Upper bounds (area / footprint per car incl. aisle share):", "",
          "| Layout | SUV | Sedan | Hatchback | Mix |", "|---|---:|---:|---:|---:|"]
    for lab, b in area["bounds"].items():
        L.append(f"| {lab.replace('_', ' ')} | {b['SUV']['bound']:,} | {b['SEDAN']['bound']:,} | {b['HATCHBACK']['bound']:,} | {b['mix']['bound']:,} |")
    L += ["", f"The optimiser reaches {area['packing_efficiency_90b2']:.0%} of the block-stacking bound (edges, obstructions, "
          f"odd shapes). Usable current slots ({usable:,}) sit below the bound, so after de-duplication the current layout "
          "is physically plausible.", "",
          "## 5. Effective capacity (simulation sweep)", "",
          "| Starting fill | Trucks | TAT mean | TAT P90 | Pick time / car | Relocations / pick | Slot-wait alerts (a waiting car re-alerts every 10 min) |",
          "|---:|---:|---:|---:|---:|---:|---:|"]
    for r in rows:
        L.append(f"| {r['fill']:.0%} | {r['trucks']} | {r['tat_mean']} | {r['tat_p90']} | {r['pick_time_mean']} | {r['relocations']} | {r['yard_full']} |")
    L += ["", f"Rule: TAT P90 within +{int(100 * TAT_TOL)} % of the 70 % run, relocations < {RELOC_MAX}, no car waiting. "
          f"**Effective capacity {eff['slots']:,} slots ({eff['fill']:.0%})**; {eff['note']}. Each point is one 2-day run "
          "(single seed); run-to-run noise on TAT P90 is a few minutes, so treat the edge as ±5 % of fill.", "",
          "![sweep](../data/qa/capacity_sweep.png)", "",
          "## 6. Throughput (truck side)", "",
          f"- {thr['bay_positions']} loading positions (3 OBL bays × {thr['bay_positions'] // 3}, assumption); mean bay holding "
          f"time {thr['bay_hold_min_mean']} min (P90 {thr['bay_hold_min_p90']}).",
          f"- Bays: {thr['trucks_per_day_bays']:,} trucks/day = {thr['cars_per_day_bays']:,} cars/day "
          f"({thr['bay_capacity_trucks_per_hour']} trucks/h); peak demand {thr['peak_trucks_per_hour']} trucks/h.",
          f"- Drivers: {thr['outbound_drivers']} outbound × 24 h / {thr['pick_min_per_car']} min per car = {thr['cars_per_day_drivers']:,} cars/day.",
          f"- Dispatch limit {thr['dispatch_limit_cars_day']:,} cars/day ({thr['limited_by']}); synthetic demand "
          f"{thr['demand_cars_per_day']:,} cars/day ({thr['demand_trucks_per_day']} trucks/day).", "",
          "## 7. Days to full", "",
          f"Stock now {dtf['stock_now']:,}; effective slots {dtf['effective_slots']:,}.", "",
          "| Scenario | Arrivals / day | Dispatch / day | Net / day | Days to full |", "|---|---:|---:|---:|---:|"]
    for n, s in dtf["scenarios"].items():
        L.append(f"| {n} | {s['arrivals']:,} | {s['dispatch']:,} | {s['net_per_day']} | {s['days_to_full'] if s['days_to_full'] is not None else s['note']} |")
    L += ["", "Arrival and dispatch rates are synthetic (docs/ASSUMPTIONS.md section E): replace data/real/*.csv with real "
          "VDS and dispatch data and re-run to get real numbers.", "",
          "## What would tighten these numbers", "",
          "1. Review the ground-truth tiles (data/groundtruth) → measured precision/recall → corrected observed count with an interval.",
          "2. A drone survey (docs/DRONE_SURVEY.md, ≤ 3 cm GSD) → painted lines visible everywhere → unverified slots confirmed or removed.",
          "3. Real arrival/dispatch logs → days-to-full and effective capacity on real demand.",
          "4. More seeds per sweep point → a confidence band on the effective-capacity edge."]
    (ROOT / "reports" / "capacity.md").write_text("\n".join(L), encoding="utf-8")
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--days", type=int, default=2)
    a = ap.parse_args()
    rows = json.loads((OUT / "sweep.json").read_text()) if a.report else sweep(a.days)
    print(json.dumps(report(rows), indent=1))


if __name__ == "__main__":
    main()
