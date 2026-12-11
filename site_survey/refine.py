"""Phase 1b: refined slot layout from the multi-date stack (accuracy add-on, sections 1-3).

  python -m site_survey.refine            (needs: wayback + multidate already run)

1. corrections (data/corrections.geojson): seed block cleared and added as a zone, 3 OBL bays,
   Stop 1 / inspection point
2. painted-line slots on the emptiest dates, locally co-registered to the reference date per zone
3. per zone: pattern / lines / rules -> reconciled slots with confidence status (slots_reconcile)
4. new zones where painted bays exist outside every detected zone
5. lanes / gates rebuilt on the new slot set, corrections applied, annotations re-assembled
   (user edits are kept: assemble never overwrites `edited` features)
6. reports/slot_metrics.md + data/qa/slot_confidence.jpg
"""
from __future__ import annotations

import json
import time
from collections import Counter

import numpy as np
import rasterio
from shapely.geometry import Point, mapping, shape
from shapely.ops import unary_union
from skimage.registration import phase_cross_correlation

from . import assemble, corrections, lanes, slots_lines
from .cluster import utm_geom, wgs_geom
from .common import DATA, ROOT, config, ground_res_m
from .slots import car_points_utm, obstacles_utm
from .slots_pattern import cars_all_dates
from .slots_reconcile import new_zones_from_lines, zone_slots
from .wayback import WB

DR = DATA / "drafts"


def _gray(tif):
    with rasterio.open(tif) as s:
        return s.read().astype(np.float32).mean(0), s.transform


def local_shifts(zones: dict, mov_tif, ref_tif, gsd: float, pad_m: float = 20) -> dict:
    """Per-zone translation (UTM metres) that maps the moving date onto the reference date."""
    from pyproj import Transformer
    A, T = _gray(ref_tif)
    B, _ = _gray(mov_tif)
    to3857 = Transformer.from_crs(config()["site"]["utm_epsg"], 3857, always_xy=True)
    inv = ~T
    out = {}
    for zid, z in zones.items():
        minx, miny, maxx, maxy = z.buffer(pad_m).bounds
        c0, r0 = inv * to3857.transform(minx, maxy)
        c1, r1 = inv * to3857.transform(maxx, miny)
        c0, r0, c1, r1 = int(max(c0, 0)), int(max(r0, 0)), int(min(c1, A.shape[1])), int(min(r1, A.shape[0]))
        if c1 - c0 < 64 or r1 - r0 < 64:
            continue
        a, b = A[r0:r1, c0:c1], B[r0:r1, c0:c1]
        sh, err, _ = phase_cross_correlation(a, b, upsample_factor=10, normalization=None)
        dy, dx = float(sh[0]), float(sh[1])
        if np.hypot(dx, dy) * gsd > 8:                 # implausible: keep the global value
            continue
        out[zid] = (dx * gsd, -dy * gsd, float(err))
    return out


def markings_shifts(mov: list[dict], ref: list[dict], zones: dict, search_m: float = 3.0, min_pairs: int = 12) -> dict:
    """Per zone, the translation that best maps this date's painted-line slots onto the reference
    date's painted-line slots (brute-force 0.1 m grid, inliers within 0.4 m). Zones with fewer than
    `min_pairs` inliers keep the global shift."""
    from scipy.spatial import cKDTree
    if not ref or not mov:
        return {}
    R = np.array([[l["x"], l["y"]] for l in ref])
    M = np.array([[l["x"], l["y"]] for l in mov])
    out = {}
    grid = np.arange(-search_m, search_m + 1e-9, 0.1)
    for zid, z in zones.items():
        from shapely.prepared import prep
        pzz = prep(z.buffer(5))
        ri = [i for i, p in enumerate(R) if pzz.contains(Point(*p))]
        mi = [i for i, p in enumerate(M) if pzz.contains(Point(*p))]
        if len(ri) < min_pairs or len(mi) < min_pairs:
            continue
        kd = cKDTree(R[ri])
        best = (0, 0.0, 0.0)
        for dx in grid:
            for dy in grid:
                d, _ = kd.query(M[mi] + (dx, dy), distance_upper_bound=0.4)
                n = int(np.isfinite(d).sum())
                if n > best[0]:
                    best = (n, dx, dy)
        if best[0] >= min_pairs:
            out[zid] = (float(best[1]), float(best[2]), best[0])
    return out


def run() -> dict:
    t0 = time.time()
    cfg = config()
    scfg = cfg["slots"]
    corr = corrections.load()
    summ = json.loads((DATA / "detections" / "multidate" / "summary.json").read_text())
    versions = {v["version"]: v for v in json.loads((WB / "versions.json").read_text())}
    ref_v = summ["reference"]
    gsd = summ["gsd_m"]
    ref_tif = WB / versions[ref_v]["mosaic"]

    boundary = utm_geom(shape(json.loads((DR / "yard_boundary_draft.geojson").read_text())["features"][0]["geometry"]))
    obs = obstacles_utm().intersection(boundary.buffer(30))
    zfc = json.loads((DR / "zones_detected.geojson").read_text())   # Phase-1 detected zones (never rewritten)
    prim = [f for f in zfc["features"] if f["properties"].get("role") == "primary"]
    zones = {f["properties"]["zone_id"]: utm_geom(shape(f["geometry"])) for f in prim}
    added = {}
    for f in corr:
        if f["properties"]["kind"] == "zone_add":
            g = utm_geom(shape(f["geometry"]))
            g = max(getattr(g, "geoms", [g]), key=lambda q: q.area).buffer(0)
            added[f["properties"]["zone_id"]] = (g, f["properties"])
            zones[f["properties"]["zone_id"]] = g

    # ---- painted lines on the emptiest dates (well-covered ones), locally registered to the reference
    # reference-date painted lines need no registration; older (emptier) dates are aligned to them per
    # zone by matching painted-line slots to painted-line slots (point-set registration on markings)
    ranked = sorted(summ["versions"], key=lambda v: v["cars_in_zones"])
    ref_s = next(v for v in summ["versions"] if v["version"] == ref_v)
    line_dates = [ref_s] + [v for v in ranked if v["version"] != ref_v][:2]
    line_slots, line_log = [], []
    ref_lines = None
    pz = {k: z.buffer(2.0) for k, z in zones.items()}
    for v in line_dates:
        tif = WB / versions[v["version"]]["mosaic"]
        raw = slots_lines.detect(tif, boundary, cfg["site"]["utm_epsg"])
        loc = {}
        if v["version"] != ref_v:
            gdx = v["registration"]["dx_px"] * gsd
            gdy = -v["registration"]["dy_px"] * gsd
            for l in raw:
                l["x"] += gdx
                l["y"] += gdy
            loc = markings_shifts(raw, ref_lines, pz)
        n_local = 0
        for l in raw:
            p = Point(l["x"], l["y"])
            zid = next((k for k, z in pz.items() if z.contains(p)), None)
            if zid in loc:
                l["x"] += loc[zid][0]
                l["y"] += loc[zid][1]
                n_local += 1
            l.update(date=v["capture_date"], version=v["version"],
                     registration="reference" if v["version"] == ref_v else ("markings" if zid in loc else "global"))
        if ref_lines is None:
            ref_lines = list(raw)
        # merge with slots already found on another date
        if line_slots and raw:
            from scipy.spatial import cKDTree
            kd = cKDTree(np.array([[l["x"], l["y"]] for l in line_slots]))
            d, _ = kd.query(np.array([[l["x"], l["y"]] for l in raw]), distance_upper_bound=1.2)
            raw = [l for l, dd in zip(raw, d) if not np.isfinite(dd)]
        line_slots += raw
        line_log.append(dict(version=v["version"], date=v["capture_date"], cars_in_zones=v["cars_in_zones"],
                             line_slots_new=len(raw), locally_registered=n_local,
                             zone_shifts_m={k: [round(a, 2), round(b, 2), n] for k, (a, b, n) in loc.items()}))
        print(f"[refine] lines v{v['version']} {v['capture_date']}: +{len(raw)} slots ({n_local} registered on markings)")

    # ---- new zones from painted bays outside every zone
    nz = new_zones_from_lines(line_slots, zones, boundary, obs)
    k0 = max(int(z[1:]) for z in zones) + 1
    for i, g in enumerate(nz):
        zid = f"Z{k0 + i:02d}"
        zones[zid] = g
        added[zid] = (g, dict(zone_id=zid, zone_name=f"{zid} marked bays", slot_type=None,
                              reason="painted bays found on an empty date, outside every detected zone"))
    print(f"[refine] {len(nz)} new zones from painted bays")

    # ---- per zone reconcile
    cars_all = cars_all_dates()
    cars_seen = cars_all_dates(max_resid_m=1.0)
    cars_ref = car_points_utm()          # pattern geometry: reference date only (pooling dates smears the pitch)
    ztypes = scfg.get("zone_types", {})
    all_slots, stats, aisle_feats = [], [], []
    taken = None
    for zid in sorted(zones):
        z = zones[zid]
        if taken is not None:                       # zones must not overlap: earlier zones win
            z = z.difference(taken)
            if z.is_empty or z.area < 60:
                continue
            z = max(getattr(z, "geoms", [z]), key=lambda g: g.area)
        taken = z if taken is None else taken.union(z)
        st = (added.get(zid, (None, {}))[1].get("slot_type") or ztypes.get(zid) or ztypes.get("default", "SEDAN"))
        sl, stt, ais = zone_slots(zid, z, cars_ref, cars_seen, line_slots, scfg, obs.intersection(z.buffer(5)),
                                  boundary, st)
        stt["slot_type"] = st
        stats.append(stt)
        all_slots += sl
        for k, a in enumerate(ais):
            aisle_feats.append(dict(type="Feature", geometry=mapping(wgs_geom(a["geom"])), properties=dict(
                kind="lane", lane_id=f"{zid}-A{k + 1:02d}", direction="two_way",
                speed_kmh=cfg["lanes"]["aisle_speed_kmh"], width_m=a["width_m"], between=a["between"],
                source="draft:row-gap")))
        zones[zid] = z

    # ---- write drafts
    sfeats = []
    for s in all_slots:
        g = s.pop("geom")
        sfeats.append(dict(type="Feature", geometry=mapping(wgs_geom(g)), properties=dict(kind="slot", **s)))
    (DR / "slots_draft.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=sfeats)))
    (DR / "aisles_draft.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=aisle_feats)))
    st_by = {s["zone_id"]: s for s in stats}
    for f in prim:
        zid = f["properties"]["zone_id"]
        if zid in st_by:
            f["geometry"] = mapping(wgs_geom(zones[zid]))
            f["properties"].update(slot_type_plan=st_by[zid]["slot_type"], slots=st_by[zid]["slots"])
        else:
            f["properties"]["role"] = "merged"
    for zid, (g, p) in added.items():
        if zid in st_by:
            zfc["features"].append(dict(type="Feature", geometry=mapping(wgs_geom(zones[zid])), properties=dict(
                zone_id=zid, role="primary", cars=0, area_m2=round(zones[zid].area), slot_type_plan=st_by[zid]["slot_type"],
                slots=st_by[zid]["slots"], source=p.get("reason"), row_bearing_deg=st_by[zid]["row_bearing_deg"],
                pitch_m=st_by[zid]["pitch_m"], pitch_source=st_by[zid]["pitch_source"], rows=st_by[zid]["rows"])))
    (DR / "zones_draft.geojson").write_text(json.dumps(zfc))
    ofeats = [dict(type="Feature", geometry=mapping(wgs_geom(g)), properties=dict(
        kind="obstruction", obstruction_type="building/roof (imagery+OSM)"))
        for g in (getattr(obs, "geoms", [obs]) if not obs.is_empty else []) if g.area >= 30]
    (DR / "obstructions_draft.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=ofeats)))
    (DR / "line_slots.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=[
        dict(type="Feature", geometry=mapping(wgs_geom(Point(l["x"], l["y"]))), properties={k: v for k, v in l.items() if k not in ("x", "y")})
        for l in line_slots])))

    lanes.run()
    # corrections: OBL bays, Stop 1, inspection
    bays = [dict(type="Feature", geometry=f["geometry"], properties=dict(kind="obl_bay", bay_id=f["properties"]["bay_id"],
                                                                          source="correction: " + f["properties"]["reason"]))
            for f in corr if f["properties"]["kind"] == "obl_bay"]
    if bays:
        (DR / "obl_bays_draft.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=bays)))
    gfc = json.loads((DR / "gates_draft.geojson").read_text())
    gfc["features"] = [f for f in gfc["features"] if f["properties"].get("kind") not in ("stop_1", "inspection_point")]
    for f in corr:
        if f["properties"]["kind"] == "point":
            gfc["features"].append(dict(type="Feature", geometry=f["geometry"], properties=dict(
                kind=f["properties"]["point_kind"], source="correction: " + f["properties"]["reason"])))
    (DR / "gates_draft.geojson").write_text(json.dumps(gfc))
    fc = assemble.assemble()

    # ---- report
    tot = Counter(s["confidence_status"] for s in (f["properties"] for f in sfeats))
    by_type = Counter(f["properties"]["slot_type"] for f in sfeats)
    res = dict(slots=len(sfeats), by_status=dict(tot), by_type=dict(by_type), zones=len(stats), new_zones=len(nz),
               line_slots=len(line_slots), line_dates=line_log, per_zone=stats, seconds=round(time.time() - t0, 1))
    (DATA / "qa" / "slot_refine.json").write_text(json.dumps(res, indent=2))
    write_report(res)
    print(f"[refine] {len(sfeats)} slots: {dict(tot)}; by type {dict(by_type)} ({res['seconds']} s)")
    return res


def write_report(res: dict):
    rep = ROOT / "reports"
    rep.mkdir(exist_ok=True)
    n = res["slots"]
    bs = res["by_status"]
    lines = ["# Slot metrics", "",
             f"Generated {time.strftime('%Y-%m-%d %H:%M')} by `python -m site_survey.refine`.", "",
             "## Ground-truth metrics (spec 3.3)", "",
             "**Not measured yet.** Slot recall / precision / centre error need your reviewed slot labels on the",
             "validation zones (`data/groundtruth/`, see `reports/detection_metrics.md`). Until then the table",
             "below gives the method-agreement statistics, which are *not* accuracy numbers.", "",
             "## Confidence status", "",
             "| Status | Slots | Share |", "|---|---:|---:|"]
    for k in ("confirmed", "probable", "unverified", "manual"):
        lines.append(f"| {k} | {bs.get(k, 0)} | {bs.get(k, 0) / max(n, 1):.1%} |")
    lines += [f"| **total** | **{n}** | |", "",
              f"Confirmed + probable: **{(bs.get('confirmed', 0) + bs.get('probable', 0)) / max(n, 1):.1%}** (target >= 90%).", "",
              f"By type: {res['by_type']}", "",
              "## Painted-line evidence", "",
              "| Date | Cars in zones | New line slots | Locally registered |", "|---|---:|---:|---:|"]
    for l in res["line_dates"]:
        lines.append(f"| {l['date']} (v{l['version']}) | {l['cars_in_zones']} | {l['line_slots_new']} | {l['locally_registered']} |")
    lines += ["", "## Per zone", "",
              "| Zone | Type | Base | Slots | Confirmed | Probable | Unverified | Line slots in zone | Pitch (m) |",
              "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for s in res["per_zone"]:
        lines.append(f"| {s['zone_id']} | {s['slot_type']} | {s['base']} | {s['slots']} | {s['confirmed']} | {s['probable']} | "
                     f"{s['unverified']} | {s['lines']} | {s['pitch_m']} ({s['pitch_source']}) |")
    (rep / "slot_metrics.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run()
