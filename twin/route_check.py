"""Route check: do planned drives run over other parking slots?

For a sample of slots, plan the drive to each OBL bay (twin/drive.py, the trajectory the 3D and the simulation
show) and sweep the car's footprint (catalogue length x width, at every trajectory sample) over every other
slot, shrunk by 0.4 m (a parked car is smaller than its painted bay). Reported per route: metres driven while
the footprint overlaps another slot, split into
  leaving  - the first 12 m out of the car's own slot (a car in a block-stacked row has to pass its neighbours'
             bays when they are empty: the simulation only lets it go once they are),
  driving  - the rest: on the lane network this should be zero.

    python -m twin.route_check [--n 300] [--seed 0]
"""
from __future__ import annotations

import argparse
import json
import math
import random

from shapely import affinity
from shapely.geometry import Polygon, box
from shapely.strtree import STRtree

from twin import drive
from twin.catalog import load as load_catalog
from twin.geo import DATA


def footprint(x, y, h_deg, length, width):
    r = box(-width / 2, -length / 2, width / 2, length / 2)
    return affinity.translate(affinity.rotate(r, -h_deg, origin=(0, 0)), x, y)


def check(n: int = 300, seed: int = 0, model_name: str | None = None) -> dict:
    from twin.yard_model import load     # the yard model the API routes on (data/twin/yard_model.pkl)
    y = load()
    cat = load_catalog()
    models = list(cat.models)
    polys = [p.buffer(-0.4) for p in y.slot_polys]
    tree = STRtree(polys)
    rnd = random.Random(seed)
    ids = [i for i, ok in enumerate(y.reachable) if ok]
    rows, worst = [], []
    for k in range(n):
        i = rnd.choice(ids)
        m = model_name or rnd.choice(models)
        dims = cat.models[m]
        L, W = dims.length_mm / 1000, dims.width_mm / 1000
        bay = rnd.choice(["B1", "B2", "B3"])
        try:
            tr = drive.plan(y.graph.G, ("slot", y.slot_ids[i]), ("obl_bay", bay), model=m, start_heading=float(y.slot_heading[i]))
        except ValueError:
            continue
        S = tr.samples
        s_along, leave_m, drive_m, last = 0.0, 0.0, 0.0, None
        hit_slots = set()
        for a, b in zip(S, S[1:]):
            d = math.hypot(b["x"] - a["x"], b["y"] - a["y"])
            s_along += d
            fp = footprint(b["x"], b["y"], b["h"], L, W)
            over = [q for q in tree.query(fp, predicate="intersects") if q != i and polys[q].intersection(fp).area > 0.25]
            if over:
                if s_along <= 12.0:
                    leave_m += d
                else:
                    drive_m += d
                    hit_slots.update(y.slot_ids[q] for q in over)
        rows.append(dict(slot=y.slot_ids[i], bay=bay, model=m, length_m=round(tr.length_m, 1), leaving_over_slots_m=round(leave_m, 1),
                         driving_over_slots_m=round(drive_m, 1)))
        if drive_m > 0:
            worst.append(dict(rows[-1], slots_crossed=sorted(hit_slots)[:8]))
    clean = sum(1 for r in rows if r["driving_over_slots_m"] == 0)
    out = dict(routes=len(rows), clean_routes=clean, share_clean=round(clean / max(1, len(rows)), 4),
               driving_over_slots_m_total=round(sum(r["driving_over_slots_m"] for r in rows), 1),
               leaving_over_slots_routes=sum(1 for r in rows if r["leaving_over_slots_m"] > 0),
               worst=sorted(worst, key=lambda r: -r["driving_over_slots_m"])[:15])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    r = check(a.n, a.seed)
    (DATA / "twin" / "route_check.json").write_text(json.dumps(r, indent=2))
    print(f"[routes] {r['clean_routes']}/{r['routes']} drives never run over another slot "
          f"({r['driving_over_slots_m_total']} m over slots in total); "
          f"{r['leaving_over_slots_routes']} pass a neighbour's bay while leaving a block-stacked row")
    for w in r["worst"][:8]:
        print("  ", w)


if __name__ == "__main__":
    main()
