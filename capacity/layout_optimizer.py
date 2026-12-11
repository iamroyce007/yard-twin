"""Optimised-layout capacity (add-on 4.2): how many slots each parking zone could hold if it were
re-striped, at 90°, 60° and 45° stall angles, for each car type and for the planned mix.

Geometry per double-loaded module (two stall rows sharing one aisle; "90b2" = two rows deep on each
side, i.e. block stacking where the inner car blocks the outer one, as finished-vehicle yards do):
  stall depth across the aisle   d = L·sinθ + W·cosθ
  stall pitch along the aisle    p = W / sinθ
  aisle width                    90°: 6.0 m two-way, 60°: 4.5 m one-way, 45°: 4.0 m one-way
Modules are laid across each zone at the zone's long-axis bearing and at +90°, with 3 phase offsets;
a stall counts only if its whole footprint lies inside the zone minus obstructions (buffer 0.3 m).
The best of those is kept per (zone, angle, type). Writes data/layouts/optimized_<angle>.geojson
(planned-mix layout) and data/layouts/layout_capacity.json.

Limits: zones are the drawn/detected parking polygons; cross-aisles, fire lanes and access to the
lane network are not re-planned (a real re-striping would lose some stalls to them, see `ACCESS_LOSS`).
"""
from __future__ import annotations

import json
import math

import numpy as np
import shapely
from shapely.affinity import rotate, translate
from shapely.geometry import Polygon, box, mapping
from shapely.ops import unary_union

from twin.geo import DATA, config, geom_to_ll

OUT = DATA / "layouts"
ANGLES = {90: 6.0, 60: 4.5, 45: 4.0, "90b2": 6.0}   # 90b2: 90° block stacking, 2 deep each side of the aisle
DEPTH = {"90b2": 2}
ACCESS_LOSS = 0.06            # share of stalls assumed lost to cross-aisles / access when re-striping (assumption E6)


def _bearing(poly) -> float:
    r = poly.minimum_rotated_rectangle
    c = np.array(r.exterior.coords)[:4]
    e = np.diff(np.vstack([c, c[:1]]), axis=0)
    k = int(np.argmax(np.hypot(e[:, 0], e[:, 1])))
    return math.degrees(math.atan2(e[k, 1], e[k, 0]))          # math angle of the long side


def _theta(key) -> float:
    return float(str(key).split("b")[0])


def _stalls(area, W: float, L: float, theta: float, aisle: float, ang: float, phase: float, k: int = 1):
    """Stall footprints (rotated W x L rectangles) for one orientation/phase."""
    c = area.centroid
    a = rotate(area, -ang, origin=c)                            # aisles run along x in this frame
    minx, miny, maxx, maxy = a.bounds
    th = math.radians(theta)
    d = L * math.sin(th) + W * math.cos(th)
    p = W / math.sin(th)
    mod = 2 * k * d + aisle
    base = box(-W / 2, -L / 2, W / 2, L / 2)
    tilt = 90 - theta
    up = rotate(base, tilt, origin=(0, 0))                     # stall row below the aisle (nose up)
    dn = rotate(base, -tilt, origin=(0, 0))
    out = []
    y = miny + phase * mod
    while y < maxy:
        rows = [(y + d / 2 + i * d, up) for i in range(k)] + [(y + k * d + aisle + d / 2 + i * d, dn) for i in range(k)]
        for yc, shape in rows:
            xs = np.arange(minx + p / 2, maxx, p)
            out += [translate(shape, x, yc) for x in xs]
        y += mod
    if not out:
        return [], a, c
    arr = np.array(out, dtype=object)
    shapely.prepare(a)
    ok = shapely.contains(a, arr)
    return list(arr[ok]), a, c


def zone_layout(area, W, L, theta, aisle, bearing, k=1):
    best = (0, None, None)
    for ang in (bearing, bearing + 90):
        for ph in (0.0, 0.33, 0.66):
            st, a, c = _stalls(area, W, L, theta, aisle, ang, ph, k)
            if len(st) > best[0]:
                best = (len(st), [rotate(s, ang, origin=c) for s in st], ang)
    return best


def run(yard=None, write_geojson=True) -> dict:
    from site_survey.slots import obstacles_utm
    from twin.yard_model import load
    y = yard or load()
    cfg = config()
    sizes = cfg["slots"]["sizes_m"]
    zt = cfg["slots"]["zone_types"]
    obst = obstacles_utm()
    ann = json.loads((DATA / "yard_annotations.geojson").read_text())
    from shapely.geometry import shape
    from twin.geo import geom_to_utm
    drawn = [geom_to_utm(shape(f["geometry"])) for f in ann["features"] if f["properties"]["kind"] == "obstruction"]
    obst_u = unary_union([obst] + drawn).buffer(0.3)
    if obst_u.is_empty:
        obst_u = None
    mix = cfg["sim"]["body_mix"]
    res = dict(angles={}, per_zone={}, sizes_m=sizes, aisle_m=ANGLES, access_loss=ACCESS_LOSS, mix=mix)
    feats = {th: [] for th in ANGLES}
    for zid, z in y.zones.items():
        area = z["poly"]
        if obst_u is not None:
            area = area.difference(obst_u)
        area = area.buffer(-0.3)
        if area.is_empty or area.area < 50:
            continue
        parts = list(area.geoms) if area.geom_type == "MultiPolygon" else [area]
        b = _bearing(max(parts, key=lambda g: g.area))
        zr = res["per_zone"][zid] = dict(area_m2=round(area.area), planned_type=zt.get(zid, zt.get("default", "SEDAN")),
                                         current=int((y.slot_zone == zid).sum()))
        for th, aisle in ANGLES.items():
            for t, (W, L) in sizes.items():
                n = 0
                for part in parts:
                    if part.area < 50:
                        continue
                    k, stalls, _ = zone_layout(part, W, L, _theta(th), aisle, b, DEPTH.get(th, 1))
                    n += k
                    if t == zr["planned_type"] and write_geojson and stalls:
                        feats[th] += [dict(type="Feature", geometry=mapping(geom_to_ll(s)),
                                           properties=dict(zone_id=zid, slot_type=t, angle=th)) for s in stalls]
                zr[f"{th}_{t}"] = n
    # totals
    for th in ANGLES:
        tot = {t: sum(z[f"{th}_{t}"] for z in res["per_zone"].values()) for t in sizes}
        planned = sum(z[f"{th}_{z['planned_type']}"] for z in res["per_zone"].values())
        # demand mix: every zone striped for the mix; stall count = harmonic blend of single-type counts
        mixed = sum(1.0 / sum(mix[t] / max(z[f"{th}_{t}"], 1e-9) for t in sizes) for z in res["per_zone"].values()
                    if all(z[f"{th}_{t}"] > 0 for t in sizes))
        res["angles"][th] = dict(all_type=tot, planned_types=planned, demand_mix=round(mixed),
                                 planned_after_access_loss=round(planned * (1 - ACCESS_LOSS)),
                                 demand_mix_after_access_loss=round(mixed * (1 - ACCESS_LOSS)))
    res["current_layout"] = int(len(y.slot_ids))
    # plausibility: a zone whose current slot count beats 2-deep block stacking of its planned type is
    # denser than any drivable layout -> its current slots are probably over-counted (overlapping rows)
    for zid, z in res["per_zone"].items():
        cap = z.get(f"90b2_{z['planned_type']}", 0)
        z["m2_per_current_slot"] = round(z["area_m2"] / max(z["current"], 1), 1)
        z["current_exceeds_block2"] = bool(z["current"] > 1.05 * cap)
    res["zones_current_exceeds_block2"] = [k for k, z in res["per_zone"].items() if z["current_exceeds_block2"]]
    res["current_in_flagged_zones"] = int(sum(res["per_zone"][k]["current"] for k in res["zones_current_exceeds_block2"]))
    res["best"] = max(res["angles"].items(), key=lambda kv: kv[1]["planned_after_access_loss"])[0]
    OUT.mkdir(parents=True, exist_ok=True)
    if write_geojson:
        for th, f in feats.items():
            (OUT / f"optimized_{th}.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=f)))
    (OUT / "layout_capacity.json").write_text(json.dumps(res, indent=1))
    return res


if __name__ == "__main__":
    r = run()
    print(json.dumps({k: v for k, v in r.items() if k != "per_zone"}, indent=1))
