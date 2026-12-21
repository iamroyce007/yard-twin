"""Layout consistency check: is the yard the same everywhere it is drawn or used?

Sources compared
  annotations  data/yard_annotations.geojson        (the source of truth: what the annotator edits)
  model        twin/yard_model.py (routing graph, /yard/slots for the 2D map, the simulation)
  3D           data/3d/markings.json (3D slot outlines, lanes), data/3d/world/world.json (3D asphalt)
  2D lanes     /yard/static lanes (same clip_lanes call as routing)
  config       sim.usable_slots

Checks
  1. slot ids: same set and count in annotations, model and 3D; no duplicates
  2. slot geometry: model and 3D outlines sit on the annotated outline (centroid offset, metres)
  3. rows / columns: per zone the number of rows and slots per row; per row the slots line up (offset
     from the row's fitted centre line) and are evenly spaced (pitch, gaps, overlaps between neighbours)
  4. boundaries: slots outside the yard boundary, slots outside their own zone polygon, zones outside the yard
  5. lanes: the routed lanes, the 2D-map lanes and the 3D lanes are the same pieces; no lane runs through slots;
     3D asphalt does not cover parking bays
  6. capacity: usable slots in the model = sim.usable_slots; reachable counts

    python -m twin.layout_check      -> data/twin/layout_check.json + reports/layout_check.md
"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict

import numpy as np
from shapely.geometry import LineString, Polygon, shape
from shapely.ops import unary_union

from twin.geo import DATA, ROOT, config, geom_to_utm


def _rows_report(ids, polys, rows, skip=None):
    """Per row: slots line up and are evenly spaced (UTM metres). `skip`: slots left out (duplicates already
    marked unusable by the overlap check)."""
    by = defaultdict(list)
    for i, r in enumerate(rows):
        if skip is None or not skip[i]:
            by[r].append(i)
    out, bad = {}, []
    for r, idx in by.items():
        c = np.array([polys[i].centroid.coords[0] for i in idx])
        if len(idx) < 3:
            out[r] = dict(slots=len(idx))
            continue
        m = c.mean(0)
        u, s, vt = np.linalg.svd(c - m)
        d = vt[0]                                         # row direction
        t = (c - m) @ d
        off = np.abs((c - m) @ np.array([-d[1], d[0]]))
        o = np.argsort(t)
        pitch = np.diff(t[o])
        med = float(np.median(pitch)) if len(pitch) else 0.0
        gaps = int((pitch > 1.6 * med).sum()) if med > 0 else 0
        tight = int((pitch < 0.6 * med).sum()) if med > 0 else 0
        rec = dict(slots=len(idx), pitch_m=round(med, 2), max_off_line_m=round(float(off.max()), 2), gaps=gaps, too_close=tight,
                   length_m=round(float(t.max() - t.min()), 1))
        out[r] = rec
        if rec["max_off_line_m"] > 1.5 or tight:
            bad.append(dict(row=r, **rec))
    return out, bad


def check() -> dict:
    from twin.graph import clip_lanes
    from twin.yard_model import load
    cfg = config()
    fc = json.loads((DATA / "yard_annotations.geojson").read_text())
    by = defaultdict(list)
    for f in fc["features"]:
        by[f["properties"]["kind"]].append(f)
    A = by["slot"]
    a_ids = [f["properties"]["slot_id"] for f in A]
    a_poly = [geom_to_utm(shape(f["geometry"])) for f in A]
    a_rows = [f["properties"].get("row") or "?" for f in A]
    a_zone = [f["properties"].get("zone_id") or "?" for f in A]
    y = load()
    mk = json.loads((DATA / "3d" / "markings.json").read_text())
    issues = []

    # 1. ids
    dup = [k for k, n in Counter(a_ids).items() if n > 1]
    m_ids = list(y.slot_ids)
    d_ids = [s[0] for s in mk["slots"]]
    ids = dict(annotations=len(a_ids), model=len(m_ids), markings_3d=len(d_ids), duplicates_in_annotations=dup[:20],
               model_equals_annotations=sorted(i.split("~")[0] for i in m_ids) == sorted(a_ids),
               markings_equal_model=d_ids == m_ids)
    if not (ids["model"] == ids["annotations"] == ids["markings_3d"]):
        issues.append(f"slot counts differ: annotations {ids['annotations']}, model {ids['model']}, 3D {ids['markings_3d']}")
    if not ids["markings_equal_model"]:
        issues.append("3D markings are out of date (python -m recon.build or the markings step): slot ids differ from the model")

    # 2. geometry: model vs annotations (UTM), 3D vs model (ENU -> compare shape: side lengths and spacing)
    off = [a_poly[i].centroid.distance(y.slot_polys[i].centroid) for i in range(min(len(a_poly), len(y.slot_polys)))]
    from recon.enu import origin
    from twin.geo import utm_to_ll
    e = origin()
    cxy = np.array([p.centroid.coords[0] for p in y.slot_polys])
    lon, lat = utm_to_ll(cxy[:, 0], cxy[:, 1])
    ex, ey, _ = e.forward(lon, lat)
    d3 = np.array([Polygon(s[4]).centroid.coords[0] for s in mk["slots"]]) if mk["slots"] else np.zeros((0, 2))
    n3 = min(len(d3), len(ex))
    off3 = np.hypot(d3[:n3, 0] - ex[:n3], d3[:n3, 1] - ey[:n3]) if n3 else np.zeros(0)
    geom = dict(model_vs_annotations_max_m=round(max(off) if off else 0.0, 3), markings_3d_vs_model_max_m=round(float(off3.max()) if len(off3) else 0.0, 3))
    if geom["model_vs_annotations_max_m"] > 0.05:
        issues.append(f"model slot outlines moved up to {geom['model_vs_annotations_max_m']} m from the annotations")
    if geom["markings_3d_vs_model_max_m"] > 0.1:
        issues.append(f"3D slot outlines are up to {geom['markings_3d_vs_model_max_m']} m from the model")

    # 3. rows / columns
    zones = defaultdict(lambda: dict(rows=set(), slots=0))
    for r, z in zip(a_rows, a_zone):
        zones[z]["rows"].add(r); zones[z]["slots"] += 1
    rows, bad_rows = _rows_report(a_ids, a_poly, a_rows, skip=y.overlap_dropped if len(y.overlap_dropped) == len(a_ids) else None)
    zone_rows = {}
    for z, v in sorted(zones.items()):
        per = [rows[r]["slots"] for r in v["rows"] if r in rows] or [0]
        zone_rows[z] = dict(slots=v["slots"], rows=len(v["rows"]), slots_per_row_min=min(per), slots_per_row_max=max(per),
                            columns=max(per))
    rows_sum = dict(rows=len(rows), zones=len(zone_rows), rows_off_line_or_overlapping=len(bad_rows),
                    rows_with_gaps=sum(1 for r in rows.values() if r.get("gaps")))

    # 4. boundaries
    yb = unary_union([geom_to_utm(shape(f["geometry"])) for f in by["yard_boundary"]])
    zp = {f["properties"]["zone_id"]: geom_to_utm(shape(f["geometry"])) for f in by["parking_zone"]}
    out_yard = [a_ids[i] for i, p in enumerate(a_poly) if not yb.contains(p.centroid)]
    out_zone = [a_ids[i] for i, p in enumerate(a_poly) if a_zone[i] in zp and not zp[a_zone[i]].buffer(0.5).contains(p.centroid)]
    no_zone = sorted({z for z in a_zone if z not in zp})
    zone_out = [z for z, p in zp.items() if p.difference(yb.buffer(1.0)).area > 0.05 * p.area]
    bounds = dict(slots_outside_yard_boundary=len(out_yard), examples_outside_yard=out_yard[:10],
                  slots_outside_own_zone=len(out_zone), examples_outside_zone=out_zone[:10], zones_without_polygon=no_zone,
                  zones_partly_outside_yard=zone_out, yard_area_m2=round(yb.area))
    if out_yard:
        issues.append(f"{len(out_yard)} slots have their centre outside the yard boundary (e.g. {', '.join(out_yard[:3])})")
    if out_zone:
        issues.append(f"{len(out_zone)} slots lie outside their own zone polygon (e.g. {', '.join(out_zone[:3])})")

    # 5. lanes
    tol = cfg.get("graph", {}).get("slot_tol_m", 1.0)
    raw = [dict(geom=geom_to_utm(shape(f["geometry"]))) for f in by["lane"]]
    routed, clipped_m = clip_lanes(raw, list(y.slot_polys), tol) if tol is not None else (raw, 0.0)
    block = unary_union([p.buffer(-1.0) for p in y.slot_polys])
    through = sum(ln["geom"].intersection(block).length for ln in routed)
    through_raw = sum(r["geom"].intersection(block).length for r in raw)
    world = json.loads((DATA / "3d" / "world" / "world.json").read_text())
    roads = unary_union([Polygon(p["o"], p.get("h") or []).buffer(0) for p in world.get("roads", []) if len(p["o"]) > 2])
    s3 = unary_union([Polygon(s[4]).buffer(-0.3) for s in mk["slots"]])
    asphalt_on_bays = roads.intersection(s3).area if not roads.is_empty else 0.0
    lanes = dict(annotated=len(raw), routed_pieces=len(routed), markings_3d=len(mk["lanes"]), clipped_out_m=round(clipped_m, 1),
                 deep_in_slots_before_m=round(through_raw, 1), deep_in_slots_after_m=round(through, 1),
                 asphalt_3d_on_bays_m2=round(asphalt_on_bays, 1))
    if lanes["routed_pieces"] != lanes["markings_3d"]:
        issues.append(f"3D lanes ({lanes['markings_3d']}) differ from the routed lanes ({lanes['routed_pieces']}): rebuild the 3D markings")
    if through > 20.0:                       # a few metres where lanes graze row ends are tolerated (slot_tol_m per lane)
        issues.append(f"{through:.0f} m of routed lane still runs deep inside slots")
    if asphalt_on_bays > 50:
        issues.append(f"3D asphalt covers {asphalt_on_bays:.0f} m2 of parking bays: rebuild the world (python -m recon.world)")

    # 6. capacity
    usable = int(y.reachable.sum())
    cap = dict(slots=len(y.slot_ids), overlap_dropped=int(y.overlap_dropped.sum()), usable=usable,
               unreachable=int((~y.reachable & ~y.overlap_dropped).sum()), sim_usable_slots=cfg.get("sim", {}).get("usable_slots"),
               graph_components=y.graph.report.get("weak_components"))
    if cap["sim_usable_slots"] != usable:
        issues.append(f"config sim.usable_slots {cap['sim_usable_slots']} != usable slots in the model {usable}")

    return dict(ok=not issues, issues=issues, slot_ids=ids, geometry=geom, rows=rows_sum, zones=zone_rows,
                rows_to_review=bad_rows[:40], boundaries=bounds, lanes=lanes, capacity=cap)


def report_md(r: dict) -> str:
    L = ["# Layout consistency check", "", "Generated by `python -m twin.layout_check`: the yard compared across the annotations, "
         "the routing/simulation model, the 2D map and the 3D layout.", "",
         f"**Result: {'consistent' if r['ok'] else 'see issues'}**", ""]
    if r["issues"]:
        L += ["## Issues", ""] + [f"- {i}" for i in r["issues"]] + [""]
    s, g, b, ln, c = r["slot_ids"], r["geometry"], r["boundaries"], r["lanes"], r["capacity"]
    L += ["## Summary", "", "| Check | Value |", "|---|---|",
          f"| Slots: annotations / model (2D map, routing, sim) / 3D | {s['annotations']} / {s['model']} / {s['markings_3d']} |",
          f"| 3D slot ids identical to the model, same order | {'yes' if s['markings_equal_model'] else 'NO'} |",
          f"| Largest outline offset: model vs annotations / 3D vs model | {g['model_vs_annotations_max_m']} m / {g['markings_3d_vs_model_max_m']} m |",
          f"| Zones / rows | {r['rows']['zones']} / {r['rows']['rows']} |",
          f"| Rows off their line or with overlapping neighbours (duplicates already dropped left out) | {r['rows']['rows_off_line_or_overlapping']} |",
          f"| Rows with a gap (missing slot, > 1.6 x pitch) | {r['rows']['rows_with_gaps']} |",
          f"| Slots outside the yard boundary / outside their zone | {b['slots_outside_yard_boundary']} / {b['slots_outside_own_zone']} |",
          f"| Lanes: annotated / routed pieces / 3D pieces | {ln['annotated']} / {ln['routed_pieces']} / {ln['markings_3d']} |",
          f"| Lane length deep inside slots: before / after clipping | {ln['deep_in_slots_before_m']} m / {ln['deep_in_slots_after_m']} m |",
          f"| 3D asphalt over parking bays | {ln['asphalt_3d_on_bays_m2']} m² |",
          f"| Usable slots (model) / config sim.usable_slots | {c['usable']} / {c['sim_usable_slots']} |",
          f"| Overlap-dropped / unreachable | {c['overlap_dropped']} / {c['unreachable']} |",
          f"| Road network pieces (weakly connected components) | {c['graph_components']} |", "",
          "## Zones: rows and columns", "", "| Zone | Slots | Rows | Slots per row (min-max) |", "|---|---|---|---|"]
    for z, v in r["zones"].items():
        L.append(f"| {z} | {v['slots']} | {v['rows']} | {v['slots_per_row_min']}-{v['slots_per_row_max']} |")
    if r["rows_to_review"]:
        L += ["", "## Rows to review", "", "| Row | Slots | Pitch m | Max off line m | Gaps | Too close |", "|---|---|---|---|---|---|"]
        for w in r["rows_to_review"]:
            L.append(f"| {w['row']} | {w['slots']} | {w['pitch_m']} | {w['max_off_line_m']} | {w['gaps']} | {w['too_close']} |")
    return "\n".join(L) + "\n"


def main():
    r = check()
    (DATA / "twin" / "layout_check.json").write_text(json.dumps(r, indent=1, default=str))
    (ROOT / "reports" / "layout_check.md").write_text(report_md(r))
    print(f"[layout] {'consistent' if r['ok'] else 'ISSUES'}: slots {r['slot_ids']['annotations']}/{r['slot_ids']['model']}/{r['slot_ids']['markings_3d']} "
          f"(annotations/model/3D), {r['rows']['zones']} zones, {r['rows']['rows']} rows, lanes {r['lanes']['routed_pieces']} routed / "
          f"{r['lanes']['markings_3d']} 3D, usable {r['capacity']['usable']}")
    for i in r["issues"]:
        print("  -", i)


if __name__ == "__main__":
    main()
