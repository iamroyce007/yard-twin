"""Seeded synthetic plant / dispatch data (Phase 3), until real VDS / SAP exports arrive.

  python -m sim.generate            -> data/synthetic/*.csv + data/qa/synthetic_distributions.png

Files (same columns as the real exports; drop real CSVs with these names into data/real/ and they
are used instead, file by file):
  models.csv          model, variant, body_type, colours (|-separated), share
  model_demand.csv    model, variant, avg_daily_dispatch, frequency_rank
  initial_stock.csv   vin, model, variant, colour, body_type, production_ts, vds_entry_ts   (in the yard at t0)
  arrivals.csv        vin, model, variant, colour, body_type, production_ts, vds_entry_ts   (VDS arrivals, 30 days)
  trucks.csv          truck_id, carrier, capacity, truck_in_ts
  orders.csv          order_id, truck_id, dealer, line_no, model, variant, colour, qty, load_seq
  drivers.csv         driver_id, pool (inbound | outbound), shift

Design
- 8 models (3 SUV, 2 sedan, 3 hatchback), 2-4 variants, 5-8 colours; model shares follow a Pareto-like
  (Zipf, s = 1.1) law, so 2-3 models are clear fast movers.
- arrivals ~ Poisson per hour with a 3-shift profile; mean set from the yard's usable slots so that
  stock = throughput x dwell keeps occupancy in the 60-90 % band (config sim.target_occupancy)
- dwell target per model: fast movers ~4 days, slow movers ~15 days; the initial stock per
  model-variant-colour is production rate x dwell target, with ages spread over that window
- trucks: car carriers of capacity 6-8 (weights in config), arrivals 05:00-23:00 with two peaks;
  each truck serves 1-3 dealers; order lines drawn from the dispatch mix (model, variant, colour);
  load_seq: the last dealer's cars go on first
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from twin.db import VIN_CHARS, make_vin
from twin.geo import DATA, config

OUT = DATA / "synthetic"
REAL = DATA / "real"

# Models, variants and colours come only from data/models.csv, variants.csv, colours.csv (twin.catalog).
# Shares are the only simulation inputs not in those files (docs/ASSUMPTIONS.md F1-F3):
#   model share   = 2025 production; Duster has none -> config sim.duster_share_production (flagged)
#   variant share = equal within a model; paint share = equal over the paints offered on that variant


def _shift_profile() -> np.ndarray:
    """Relative VDS arrival rate per hour of day (3 shifts, lunch dips, shift-change gaps)."""
    p = np.ones(24)
    p[[6, 14, 22]] = 0.4          # shift change
    p[[12, 20, 3]] = 0.7          # breaks
    return p / p.sum()


def _truck_profile() -> np.ndarray:
    p = np.zeros(24)
    p[5:23] = 1.0
    p[[8, 9, 10]] = 1.8           # morning peak
    p[[15, 16, 17]] = 1.5         # afternoon peak
    return p / p.sum()


def build(seed: int | None = None, days: int | None = None) -> dict:
    cfg = config()
    sc = cfg["sim"]
    seed = cfg["seed"] if seed is None else seed
    days = days or sc["days"]
    rng = np.random.default_rng(seed)
    t0 = datetime.fromisoformat(sc["start"])
    OUT.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------- master data (twin.catalog)
    from twin.catalog import load as load_catalog
    cat = load_catalog()
    prod = {m: (cat.models[m].production_2025 if cat.models[m].production_2025 is not None else sc["duster_share_production"])
            for m in cat.models}
    tot_p = sum(prod.values())
    mshare = {m: prod[m] / tot_p for m in cat.models}
    master = []
    for m in cat.models:
        vs = cat.variants_of(m)
        for v in vs:
            paints = cat.colours_for(m, v.variant)
            for c in paints:
                master.append(dict(model=m, variant=v.variant, body_type=cat.slot_class(m), colour=c.paint,
                                   roof_colour=c.roof_colour if c.tone == "dual" else None,
                                   share=mshare[m] / len(vs) / len(paints)))
    tot = sum(m["share"] for m in master)
    for m in master:
        m["share"] /= tot
    # dwell target: higher-volume models move faster
    rank = {n: r + 1 for r, n in enumerate(sorted(mshare, key=lambda k: -mshare[k]))}
    dwell = {n: sc["dwell_fast_days"] + (sc["dwell_slow_days"] - sc["dwell_fast_days"]) * (rank[n] - 1) / max(len(mshare) - 1, 1)
             for n in mshare}

    # ------------------------------------------------------------- volumes
    usable = sc.get("usable_slots") or 9000
    mean_dwell = sum(mshare[n] * dwell[n] for n in mshare)
    daily = sc.get("arrivals_per_day") or int(round(sc["target_occupancy"] * usable / mean_dwell))
    daily = int(np.clip(daily, sc["arrivals_per_day_range"][0], sc["arrivals_per_day_range"][1]))

    serial = [100000]
    wmi, plant = sc["vin_wmi"], sc["vin_plant"]
    year_code = "T"   # 2026

    def vin_for(m):
        serial[0] += 1
        vds = (m["model"][:3] + "".join(w[0] for w in m["variant"].split())[:2]).upper().ljust(5, "X")
        vds = "".join(c if c in VIN_CHARS else "X" for c in vds)
        return make_vin(wmi, vds, year_code, plant, serial[0])

    probs = np.array([m["share"] for m in master])
    # initial stock: per MVC = production rate x dwell, ages uniform over 1.6 x dwell (FIFO keeps the oldest leaving)
    init = []
    for i, m in enumerate(master):
        n = rng.poisson(daily * m["share"] * dwell[m["model"]])
        for _ in range(n):
            age_d = rng.uniform(0.05, 1.6 * dwell[m["model"]])
            ts = t0 - timedelta(days=float(age_d))
            init.append(dict(vin=vin_for(m), model=m["model"], variant=m["variant"], colour=m["colour"], roof_colour=m["roof_colour"] or "", body_type=m["body_type"],
                             production_ts=(ts - timedelta(hours=float(rng.uniform(2, 8)))).isoformat(timespec="seconds"),
                             vds_entry_ts=ts.isoformat(timespec="seconds")))
    init.sort(key=lambda r: r["vds_entry_ts"])
    # arrivals
    prof = _shift_profile()
    arr = []
    for d in range(days):
        day_n = rng.poisson(daily * (0.92 if (t0 + timedelta(days=d)).weekday() == 6 else 1.0))
        hours = rng.choice(24, size=day_n, p=prof)
        for h in np.sort(hours):
            ts = t0 + timedelta(days=d, hours=int(h), seconds=float(rng.uniform(0, 3600)))
            m = master[rng.choice(len(master), p=probs)]
            arr.append(dict(vin=vin_for(m), model=m["model"], variant=m["variant"], colour=m["colour"], roof_colour=m["roof_colour"] or "", body_type=m["body_type"],
                            production_ts=(ts - timedelta(hours=float(rng.uniform(2, 8)))).isoformat(timespec="seconds"),
                            vds_entry_ts=ts.isoformat(timespec="seconds")))
    arr.sort(key=lambda r: r["vds_entry_ts"])
    # trucks + orders: dispatch ~ production
    caps, cw = zip(*sc["truck_capacity_weights"].items())
    caps = np.array([int(c) for c in caps])
    cw = np.array(cw, float) / sum(cw)
    dealers = [f"DLR{k:03d}" for k in range(1, sc["dealers"] + 1)]
    trucks, orders = [], []
    tprof = _truck_profile()
    carriers = sc["carriers"]
    tid = 0
    for d in range(days):
        target = rng.poisson(daily * sc["dispatch_ratio"])
        cars = 0
        day_trucks = []
        while cars < target:
            cap = int(rng.choice(caps, p=cw))
            day_trucks.append(cap)
            cars += cap
        hours = np.sort(rng.choice(24, size=len(day_trucks), p=tprof))
        for cap, h in zip(day_trucks, hours):
            tid += 1
            truck_id = f"T{tid:05d}"
            ts = t0 + timedelta(days=d, hours=int(h), seconds=float(rng.uniform(0, 3600)))
            trucks.append(dict(truck_id=truck_id, carrier=str(rng.choice(carriers)), capacity=cap,
                               truck_in_ts=ts.isoformat(timespec="seconds")))
            nd = int(rng.choice([1, 2, 3], p=[0.5, 0.35, 0.15]))
            dl = list(rng.choice(dealers, nd, replace=False))
            fill = cap if rng.random() < sc["full_load_prob"] else int(rng.integers(max(cap - 2, 1), cap + 1))
            split = np.bincount(rng.choice(nd, fill), minlength=nd)
            ln = 0
            for di, (dealer, q) in enumerate(zip(dl, split)):
                if q == 0:
                    continue
                oid = f"O{tid:05d}{di + 1}"
                picks = rng.choice(len(master), q, p=probs)
                for mi, qq in zip(*np.unique(picks, return_counts=True)):
                    ln += 1
                    m = master[mi]
                    orders.append(dict(order_id=oid, truck_id=truck_id, dealer=dealer, line_no=ln, model=m["model"],
                                       variant=m["variant"], colour=m["colour"], qty=int(qq), load_seq=nd - di))
    drivers = [dict(driver_id=f"DI{k:02d}", pool="inbound", shift="all") for k in range(1, sc["drivers_inbound"] + 1)] + \
              [dict(driver_id=f"DO{k:02d}", pool="outbound", shift="all") for k in range(1, sc["drivers_outbound"] + 1)]
    demand = {}
    for m in master:
        k = (m["model"], m["variant"])
        demand[k] = demand.get(k, 0) + daily * sc["dispatch_ratio"] * m["share"]
    ranked = sorted(demand, key=lambda k: -demand[k])
    md = [dict(model=k[0], variant=k[1], avg_daily_dispatch=round(demand[k], 2), frequency_rank=ranked.index(k) + 1) for k in ranked]
    models_rows = {}
    for m in master:
        r = models_rows.setdefault((m["model"], m["variant"]), dict(model=m["model"], variant=m["variant"], body_type=m["body_type"],
                                                                     colours=[], share=0.0))
        r["colours"].append(m["colour"])
        r["share"] += m["share"]
    for r in models_rows.values():
        r["colours"] = "|".join(r["colours"])
        r["share"] = round(r["share"], 5)
    tables = dict(models=list(models_rows.values()), model_demand=md, initial_stock=init, arrivals=arr, trucks=trucks,
                  orders=orders, drivers=drivers)
    for name, rows in tables.items():
        _write(OUT / f"{name}.csv", rows)
    meta = dict(seed=seed, days=days, start=t0.isoformat(), daily_arrivals_mean=daily, usable_slots=usable,
                mean_dwell_days=round(mean_dwell, 2), dwell_target_days={k: round(v, 1) for k, v in dwell.items()},
                model_share={k: round(v, 4) for k, v in mshare.items()}, counts={k: len(v) for k, v in tables.items()},
                cars_ordered=sum(o["qty"] for o in orders))
    (OUT / "meta.json").write_text(json.dumps(meta, indent=2))
    plot(tables, meta)
    print(f"[generate] {meta['counts']}; {daily} arrivals/day; initial stock {len(init)}; "
          f"{meta['cars_ordered']} cars ordered on {len(trucks)} trucks")
    return meta


def _write(p: Path, rows: list[dict]):
    if not rows:
        return
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def read(name: str) -> list[dict]:
    """Real export if present (data/real/<name>.csv), else the synthetic one."""
    p = REAL / f"{name}.csv"
    if not p.exists():
        p = OUT / f"{name}.csv"
    with open(p, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def plot(t: dict, meta: dict):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from collections import Counter
    fig, ax = plt.subplots(2, 2, figsize=(12, 7.5), dpi=120)
    md = t["model_demand"]
    mm = Counter()
    for r in md:
        mm[r["model"]] += r["avg_daily_dispatch"]
    names = [k for k, _ in mm.most_common()]
    body = {r["model"]: r["body_type"] for r in t["models"]}
    colours = {"SUV": "#2f6db3", "SEDAN": "#3a9a5b", "HATCHBACK": "#d08a2a"}
    ax[0, 0].bar(names, [mm[n] for n in names], color=[colours[body[n]] for n in names])
    ax[0, 0].set_title("Dispatch demand by model (cars/day): Pareto-like, fast movers left")
    from matplotlib.patches import Patch
    ax[0, 0].legend(handles=[Patch(color=c, label=b) for b, c in colours.items()], frameon=False)
    days = Counter(r["vds_entry_ts"][:10] for r in t["arrivals"])
    ax[0, 1].plot(sorted(days), [days[k] for k in sorted(days)], "o-", ms=3)
    ax[0, 1].set_title("VDS arrivals per day")
    ax[0, 1].tick_params(axis="x", labelrotation=60, labelsize=7)
    hrs = Counter(int(r["vds_entry_ts"][11:13]) for r in t["arrivals"])
    th = Counter(int(r["truck_in_ts"][11:13]) for r in t["trucks"])
    ax[1, 0].bar(np.arange(24) - 0.2, [hrs[h] / meta["days"] for h in range(24)], 0.4, label="VDS arrivals / h")
    ax[1, 0].bar(np.arange(24) + 0.2, [th[h] / meta["days"] * 7 for h in range(24)], 0.4, label="truck slots x7 / h")
    ax[1, 0].set_title("Hourly profile (mean per day)")
    ax[1, 0].legend(frameon=False)
    t0 = datetime.fromisoformat(meta["start"])
    ages = [(t0 - datetime.fromisoformat(r["vds_entry_ts"])).total_seconds() / 86400 for r in t["initial_stock"]]
    ax[1, 1].hist(ages, bins=40, color="#666")
    ax[1, 1].set_title(f"Initial stock age at t0 (days), n = {len(ages)}")
    for a in ax.flat:
        a.grid(alpha=.25)
    fig.tight_layout()
    fig.savefig(DATA / "qa" / "synthetic_distributions.png")


if __name__ == "__main__":
    build()
