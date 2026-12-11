"""Observed capacity (add-on 4.1): how many cars the imagery shows parked, per date.

corrected = detected x precision / recall, with both measured on the reviewed ground-truth tiles
(data/groundtruth/labels.geojson -> data/qa/detection_metrics.json). Until those labels are reviewed
the correction is NOT applied and the error is reported as unknown; the multi-date range is the only
spread we can state honestly.
"""
from __future__ import annotations

import json

import numpy as np

from twin.geo import DATA


def run(usable_slots: int) -> dict:
    s = json.loads((DATA / "detections" / "multidate" / "summary.json").read_text())
    rows = []
    for v in s["versions"]:
        rows.append(dict(version=v["version"], date=v["capture_date"], cars_in_zones=v["cars_in_zones"],
                         cars_in_boundary=v["cars_in_boundary"], registration_residual_m=round(v["registration"]["residual_m"], 2)
                         if v.get("registration") else 0.0))
    rows.sort(key=lambda r: r["date"])
    pr = None
    mp = DATA / "qa" / "detection_metrics.json"
    if mp.exists():
        m = json.loads(mp.read_text())
        if m.get("precision") and m.get("recall") and m.get("reviewed"):
            pr = (m["precision"], m["recall"], m.get("precision_ci"), m.get("recall_ci"))
    cz = np.array([r["cars_in_zones"] for r in rows])
    out = dict(dates=rows, reference=s["reference"], max_detected=int(cz.max()), min_detected=int(cz.min()),
               median_detected=int(np.median(cz)), usable_slots=usable_slots,
               max_fill_observed=round(float(cz.max()) / usable_slots, 3))
    if pr:
        p, r, pci, rci = pr
        out["correction"] = dict(precision=p, recall=r, factor=round(p / r, 3))
        out["max_corrected"] = round(cz.max() * p / r)
        if pci and rci:
            out["max_corrected_range"] = [round(cz.max() * pci[0] / rci[1]), round(cz.max() * pci[1] / rci[0])]
    else:
        out["correction"] = None
        out["note"] = ("precision/recall not measured (ground-truth labels not reviewed yet): counts are raw "
                       "detections; the classical detector misses cars in tightly packed rows and on dark/shaded "
                       "tiles, so these are probably undercounts, by an unknown amount")
    return out
