"""Area check (add-on 4.3): an independent upper bound on slots from parking area alone.

  footprint per car = W x L + (aisle x W / 2) / k        (k = rows deep on each side of an aisle)
  upper bound       = usable parking area / footprint

A layout count above the bound means slots overlap or the area is wrong; a count far below it means
the layout wastes space. Usable area = parking zones minus obstructions (roofs, drawn obstructions).
"""
from __future__ import annotations

import json

from twin.geo import DATA, config


def run() -> dict:
    lc = json.loads((DATA / "layouts" / "layout_capacity.json").read_text())
    area = sum(z["area_m2"] for z in lc["per_zone"].values())
    sizes = config()["slots"]["sizes_m"]
    mix = config()["sim"]["body_mix"]
    aisle = 6.0
    out = dict(usable_zone_area_m2=area, bounds={})
    for k, lab in ((1, "aisle_every_2_rows"), (2, "block_2_deep")):
        per = {}
        for t, (W, L) in sizes.items():
            fp = W * L + aisle * W / 2 / k
            per[t] = dict(footprint_m2=round(fp, 2), bound=round(area / fp))
        fp_mix = sum(mix[t] * per[t]["footprint_m2"] for t in sizes)
        per["mix"] = dict(footprint_m2=round(fp_mix, 2), bound=round(area / fp_mix))
        out["bounds"][lab] = per
    out["packing_efficiency_90"] = round(lc["angles"]["90"]["demand_mix"] / out["bounds"]["aisle_every_2_rows"]["mix"]["bound"], 3)
    out["packing_efficiency_90b2"] = round(lc["angles"]["90b2"]["demand_mix"] / out["bounds"]["block_2_deep"]["mix"]["bound"], 3)
    return out
