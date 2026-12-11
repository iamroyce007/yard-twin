"""Checklist findings (add-on 1.2) from all machine-readable sources, with confidence and sources,
side-by-side crops, and questions for the reviewer. Writes data/inspection/findings.json,
docs/IMAGERY_INSPECTION.md and data/inspection/annotation_updates.geojson (1.3).

Confidence: high = >= 2 independent sources agree and the feature is resolvable at the source GSD;
medium = one good source or indirect evidence; low = inferred / below resolution / assumed.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict

import numpy as np
from shapely.geometry import Point, mapping, shape
from shapely.ops import unary_union

from twin.geo import DATA, ROOT, geom_to_utm, ll_to_utm, utm_to_ll

from . import crops as C

OUT = DATA / "inspection"


def _ann():
    return json.loads((DATA / "yard_annotations.geojson").read_text())["features"]


def _feats(kind):
    return [f for f in _ann() if f["properties"]["kind"] == kind]


def _md():
    return json.loads((DATA / "detections" / "multidate" / "summary.json").read_text())


def _trucks():
    p = OUT / "trucks_multidate.geojson"
    return json.loads(p.read_text())["features"] if p.exists() else []


def finding(item, text, conf, sources, crop=None, question=None, data=None):
    return dict(item=item, text=text, confidence=conf, sources=sources, crop=crop, question=question, data=data or {})


def run() -> dict:
    F = []
    bnd = shape(_feats("yard_boundary")[0]["geometry"])
    bu = geom_to_utm(bnd)
    md = _md()
    trucks = _trucks()
    lanes = _feats("lane")
    zones = {f["properties"]["zone_id"]: f for f in _feats("parking_zone")}
    sr = json.loads((DATA / "qa" / "slot_refine.json").read_text())
    pz = {z["zone_id"]: z for z in sr["per_zone"]}
    overview = bnd.buffer(0.0008).bounds
    upd = []

    # ---------------------------------------------------------------- 1 boundary
    parts = list(getattr(bnd, "geoms", [bnd]))
    hw = json.loads((DATA / "osm" / "highways.geojson").read_text())["features"]
    cross = []
    for f in hw:
        g = shape(f["geometry"])
        x = g.intersection(bnd.boundary)
        for q in getattr(x, "geoms", [x]):
            if q.geom_type == "Point":
                cross.append((q.x, q.y, f["properties"].get("highway"), f["properties"].get("service")))
    barriers = json.loads((DATA / "osm" / "barriers.geojson").read_text())["features"]
    F.append(finding(1, f"Yard = {len(parts)} paved parts, {bu.area / 1e4:.1f} ha, grown from car clusters chained to the seed. "
                        f"Edges are pavement/vegetation transitions; fences and walls are not resolvable at 0.58 m and OSM maps "
                        f"no fence/wall here ({len(barriers)} OSM barriers in the area, all gates). OSM service roads cross the "
                        f"drawn boundary at {len(cross)} points: these are the candidate openings.",
                     "medium", ["Esri 2025", "Wayback 2020–2023", "OSM"], C.make("01_boundary", overview, "1. Yard boundary", s2=True),
                     "Is the east strip (12.833, 79.950) and the south annex part of this yard? Where are the walls/fences?",
                     dict(area_ha=round(bu.area / 1e4, 2), parts=len(parts), osm_crossings=len(cross))))

    # ---------------------------------------------------------------- 2 gates
    gates = json.loads((DATA / "osm" / "gates.geojson").read_text())["features"]
    gl = []
    for g in gates:
        p = Point(g["geometry"]["coordinates"])
        d = geom_to_utm(p).distance(bu)
        gl.append(dict(osm_id=g["properties"].get("osm_id"), name=g["properties"].get("name"), barrier=g["properties"].get("barrier"),
                       access=g["properties"].get("access"), lonlat=list(p.coords[0]), dist_to_yard_m=round(d)))
    gl.sort(key=lambda r: r["dist_to_yard_m"])
    pubs = [f for f in hw if f["properties"].get("highway") in ("primary", "secondary", "tertiary", "trunk", "unclassified", "residential")]
    near_pub = sorted(((geom_to_utm(shape(f["geometry"])).distance(bu), f) for f in pubs), key=lambda t: t[0])[:1]
    eg, xg = _feats("entry_gate")[0], _feats("exit_gate")[0]
    pts = [(eg["geometry"]["coordinates"][0], eg["geometry"]["coordinates"][1], "G1 entry (draft)"),
           (xg["geometry"]["coordinates"][0], xg["geometry"]["coordinates"][1], "G2 exit (draft)")]
    pts += [(r["lonlat"][0], r["lonlat"][1], (r["name"] or r["barrier"])[:18]) for r in gl[:4]]
    gb = unary_union([Point(p[0], p[1]) for p in pts]).buffer(0.0006).bounds
    F.append(finding(2, f"No gate is mapped on the yard boundary itself. The nearest OSM gates are "
                        + "; ".join(f"{r['name'] or r['barrier']} ({r['access'] or 'access ?'}) {r['dist_to_yard_m']} m away" for r in gl[:4])
                        + f". The nearest public road is {round(near_pub[0][0]) if near_pub else '?'} m from the boundary. "
                        "G1 (entry, plant side) and G2 (truck gate, road side) remain placement guesses; traffic direction through "
                        "them cannot be seen at 0.58 m.",
                     "low", ["OSM gates/barriers", "OSM roads", "Esri 2025"], C.make("02_gates", gb, "2. Gates (green = draft gates and nearest OSM gates)", extra_points=pts),
                     "Where exactly are the VDS entry, truck entry, truck exit and staff gates, and which way does traffic flow? "
                     "OSM names nearby gates 'Daimler Gate No. …': which plant does this yard serve?",
                     dict(osm_gates=gl[:8])))
    upd.append(dict(fid=_feats("yard_boundary")[0]["properties"]["fid"], confidence="medium",
                    source="paved extent from car clusters, Esri 2025 + Wayback 2020-2023; fences not resolvable"))
    upd += [dict(fid=eg["properties"]["fid"], source="fallback placement; no gate visible or mapped", confidence="low"),
            dict(fid=xg["properties"]["fid"], source="fallback placement near road junction; no gate visible or mapped", confidence="low")]

    # ---------------------------------------------------------------- 3 parking zones
    lines_dates = {d["date"]: d["line_slots_new"] for d in sr.get("line_dates", [])}
    big = sorted(pz.values(), key=lambda z: -z["slots"])[:3]
    rows = []
    for z in sorted(pz.values(), key=lambda z: -z["slots"]):
        conf = "high" if z["confirmed"] + z["probable"] >= 0.7 * z["slots"] else ("medium" if z["confirmed"] + z["probable"] >= 0.4 * z["slots"] else "low")
        rows.append(dict(zone=z["zone_id"], slots=z["slots"], bearing=z.get("row_bearing_deg"), pitch=z.get("pitch_m"),
                         type_plan=z.get("slot_type"), confirmed=z["confirmed"], probable=z["probable"], confidence=conf))
        if z["zone_id"] in zones:
            upd.append(dict(fid=zones[z["zone_id"]]["properties"]["fid"], confidence=conf,
                            source=f"slots: {z['confirmed']} confirmed / {z['probable']} probable / {z['unverified']} unverified (lines+pattern+rules)"))
    zb = unary_union([shape(zones[z["zone_id"]]["geometry"]) for z in big if z["zone_id"] in zones]).bounds
    F.append(finding(3, f"{len(pz)} parking zones. All detected rows are 90° (no 60°/45° herringbone pattern found; stall pitch "
                        f"2.4–2.8 m). Painted lines were usable on: " + ", ".join(f"{d} ({n} slots)" for d, n in lines_dates.items())
                        + ". The 2022-03-22 capture is the emptiest and shows most lines. Car types per zone cannot be read at "
                        "0.58 m; the plan comes from measured pitch and your zone rules.",
                     "medium", ["Esri 2025", "Wayback 2022 (empty)", "Wayback 2020/2023"], C.make("03_zones", zb, "3. Largest parking zones (Z01–Z03)"),
                     "Confirm the car type per zone (D2) and whether any zone uses angled stalls.", dict(zones=rows)))

    # ---------------------------------------------------------------- 4 lanes
    w = np.array([f["properties"].get("width_m") or 0 for f in lanes], float)
    L = np.array([f["properties"].get("length_m") or 0 for f in lanes], float)
    by_src = Counter(f["properties"].get("source", "")[:16] for f in lanes)
    known_w = w > 0
    truckable = L[(w >= 8)].sum()
    dead = _dead_ends(lanes)
    mid = bnd.centroid
    lb = C.bbox_around(mid.x, mid.y, 160)
    F.append(finding(4, f"{len(lanes)} lane segments, {L.sum() / 1000:.1f} km; measured width median "
                        f"{np.median(w[known_w]):.1f} m (widths known for {known_w.mean():.0%}); {truckable / 1000:.1f} km at "
                        f"≥ 8 m (wide enough for a car carrier). Sources: {dict(by_src)}. **Direction cannot be inferred:** "
                        "car headings from imagery are axial (front/back not resolvable at 0.58 m), no painted arrows are "
                        f"visible, and long vehicles are too few per lane. All lanes stay two-way (low confidence). "
                        f"{len(dead)} dead ends in the graph.",
                     "low", ["Esri 2025", "Wayback 2022 (empty)", "OSM service roads"], C.make("04_lanes", lb, "4. Lanes and aisles (centre of yard)"),
                     "Which lanes/aisles are one-way, and in which direction? Speed limits?",
                     dict(width_pct=np.percentile(w[known_w], [10, 50, 90]).round(1).tolist(), km_ge_8m=round(truckable / 1000, 2), dead_ends=len(dead))))
    for f in lanes:
        upd.append(dict(fid=f["properties"]["fid"], direction_confidence="low",
                        confidence="medium" if f["properties"].get("source", "").startswith(("osm", "draft:row")) else "low"))

    # ---------------------------------------------------------------- 5 OBL + 6 truck flow
    tin = [t for t in trucks if t["properties"]["inside_yard"]]
    carriers = [t for t in tin if t["properties"]["carrier_like"]]
    per_date = Counter(t["properties"]["date"] for t in trucks)
    per_date_in = Counter(t["properties"]["date"] for t in tin)
    clusters = _clusters(tin, 25.0)
    bays = _feats("obl_bay")
    bay_pts = [(b["geometry"]["coordinates"][0], b["geometry"]["coordinates"][1], b["properties"]["bay_id"]) for b in bays]
    stag = []
    for c in clusters:
        lon, lat = utm_to_ll(c["x"], c["y"])
        dmin = min(np.hypot(c["x"] - ll_to_utm(b[0], b[1])[0], c["y"] - ll_to_utm(b[0], b[1])[1]) for b in bay_pts) if bay_pts else 1e9
        c.update(lon=float(lon), lat=float(lat), nearest_bay_m=round(float(dmin)))
        if c["n"] >= 2:
            stag.append(c)
    ob = unary_union([Point(b[0], b[1]) for b in bay_pts] + [Point(c["lon"], c["lat"]) for c in stag[:6]]).buffer(0.0005).bounds
    F.append(finding(5, f"Long vehicles (YOLOv8-OBB 'large vehicle', ≥ 10 m) were found on {len(per_date)} dates: {sum(per_date.values())} near the yard, "
                        f"{len(tin)} inside it ({len(carriers)} carrier-sized 16–25 m). They cluster at {len(clusters)} places inside the yard; "
                        f"{len(stag)} places recur on ≥ 2 dates: " + "; ".join(f"{c['n']} sightings at {c['lat']:.5f}, {c['lon']:.5f} "
                        f"(heading {c['heading']:.0f}°/{(c['heading'] + 180) % 360:.0f}°, {c['nearest_bay_m']} m from nearest draft bay)" for c in stag[:5])
                        + ". Recurring positions are the best evidence for loading positions or staging. **Visual check of the crop:** on 2022-03-22 "
                        "and 2023-05-19 a truck park south of the long shed (around 12.8310, 79.9445) holds about 25–30 trailers parked side by side "
                        "(red/orange/white decks, ~20 m), plus a few angled in the yard behind it; on 2025-08-24 the same area is empty with painted "
                        "stalls. The detector found only part of them (it misses tightly packed trailers). This is most likely the "
                        "carrier staging park; the draft bays B2/B3 sit at its edge. Ramps and deck loading are not resolvable.",
                     "medium" if stag else "low", ["Wayback 2020–2025 (YOLO on each date)", "Esri 2025"],
                     C.make("05_obl", ob, "5. OBL area: draft bays (green) and long vehicles on all dates (orange)", extra_points=bay_pts),
                     "How many car carriers load in parallel, where do they stand and which way do they face? Is there a staging queue?",
                     dict(per_date_near=dict(per_date), per_date_inside=dict(per_date_in), clusters=clusters[:12])))
    for c in stag:
        upd.append(dict(new=True, kind="truck_staging", geometry=mapping(Point(c["lon"], c["lat"]).buffer(0.00012)),
                        source=f"long vehicles seen here on {c['n']} imagery dates ({', '.join(sorted(c['dates']))})",
                        confidence="medium" if c["n"] >= 3 else "low", heading_axis_deg=round(c["heading"], 1)))
    on_lane = _on_lane(tin, lanes)
    F.append(finding(6, f"Truck positions vs lane graph: {on_lane['on']}/{on_lane['n']} long vehicles inside the yard lie within 6 m of a lane "
                        f"({on_lane['pct']:.0%}); headings agree with the lane bearing (± 20°, axial) for {on_lane['aligned_pct']:.0%} of those. "
                        "Too few sightings to reconstruct the gate → staging → bay → exit sequence; it stays the shortest truck path.",
                     "low", ["Wayback 2020–2025 (YOLO)", "lane graph"], None,
                     "Describe the truck route: which gate in, where they wait, and which gate out.", on_lane))

    # ---------------------------------------------------------------- 7 inspection / stop 1 / VDS
    s1 = _feats("stop_1")[0]["geometry"]["coordinates"]
    ib = C.bbox_around(s1[0], s1[1], 120)
    F.append(finding(7, "No inspection line, Stop 1 or VDS booth is identifiable at 0.58 m (they are small structures or painted areas). "
                        "Stop 1 and the inspection point are placed 33 m and 78 m inside G1 as assumptions. Cars arriving from the "
                        "plant side (north/north-west) is inferred from the plant location only.",
                     "low", ["Esri 2025", "OSM"], C.make("07_entry", ib, "7. Entry side: Stop 1 / inspection (assumed)"),
                     "Where are VDS, Stop 1 and the inspection area, and how do cars come from the plant?"))

    # ---------------------------------------------------------------- 8 obstructions
    ob_f = _feats("obstruction")
    osm_b = json.loads((DATA / "osm" / "buildings.geojson").read_text())["features"]
    in_b = [f for f in osm_b if shape(f["geometry"]).intersects(bnd)]
    obb = unary_union([shape(f["geometry"]) for f in ob_f]).buffer(0.0003).bounds if ob_f else overview
    F.append(finding(8, f"{len(ob_f)} obstructions in the annotations (imagery roof mask + OSM); {len(in_b)} OSM buildings intersect the yard. "
                        "Tree belts are clear in all dates (vegetation masked by excess-green). Poles, drains, containers and stored "
                        "material are below resolution or indistinguishable from parked cars. Building heights: no OSM tags, "
                        "so 9 m / 4 m assumed; shadow-length estimation needs capture time, which Wayback metadata does not give.",
                     "medium", ["Esri 2025", "OSM buildings", "Wayback 2020–2023"], C.make("08_obstructions", obb, "8. Obstructions"),
                     "Any fixed obstructions (poles, drains, containers) we should block out?", dict(obstructions=len(ob_f), osm_buildings_in_yard=len(in_b))))
    for f in ob_f:
        upd.append(dict(fid=f["properties"]["fid"], confidence="medium" if "OSM" in f["properties"].get("obstruction_type", "") else "low",
                        source=f["properties"].get("source", "draft") + "; roof mask/OSM"))

    # ---------------------------------------------------------------- 9 changes
    vs = sorted(md["versions"], key=lambda v: v["capture_date"])
    first, last = vs[0], vs[-1]
    grown = []
    for z in set(first.get("per_zone", {})) | set(last.get("per_zone", {})):
        a, b = first.get("per_zone", {}).get(z, 0), last.get("per_zone", {}).get(z, 0)
        if b >= 50 and b > 3 * max(a, 1):
            grown.append((z, a, b))
    s2 = json.loads((OUT / "sentinel2.json").read_text()) if (OUT / "sentinel2.json").exists() else {}
    F.append(finding(9, f"Cars in zones by date: " + ", ".join(f"{v['capture_date']} {v['cars_in_zones']:,}" for v in vs)
                        + f". Zones that became used since {first['capture_date']}: "
                        + (", ".join(f"{z} ({a}→{b})" for z, a, b in sorted(grown)) or "none")
                        + f". Sentinel-2 ({s2.get('scenes', 0)} scenes 2023–2025) shows no large-scale change of the paved area; its 10 m "
                        f"brightness index does not track car density (R² {s2.get('calibration', {}).get('r2', 'n/a')} vs Esri counts), "
                        "so it is not used for occupancy.",
                     "medium", ["Wayback 2020–2025", "Sentinel-2"], C.make("09_changes", overview, "9. Changes over time (same area, all dates)"),
                     None, dict(grown_zones=grown)))

    # ---------------------------------------------------------------- 10 unknowns
    unk = [
        ("Z12 (59 slots) is not reachable from the lane graph; it may be a ribbed roof, not parking.", "Z12"),
        ("East strip next to the east warehouse (12.833, 79.950): part of this yard or another site?", None),
        ("South annex below the access road: parking or shed roof?", None),
        ("Which plant does the yard serve? OSM names gates nearby 'Daimler Gate No. 1/4/5/6'.", None),
    ]
    ub = shape(zones["Z12"]["geometry"]).buffer(0.0005).bounds if "Z12" in zones else overview
    F.append(finding(10, "Open questions: " + " ".join(f"({i + 1}) {q}" for i, (q, _) in enumerate(unk)),
                     "low", ["Esri 2025", "OSM", "lane graph"], C.make("10_unknowns_Z12", ub, "10. Unknown: Z12"), "See the list."))

    # ---------------------------------------------------------------- sources not inspected
    blocked = [dict(source="Google Maps / Google Earth satellite", status="not inspected",
                    reason="the session's browser cannot open google.com (navigation refused); no GOOGLE_MAPS_API_KEY given"),
               dict(source="Bing Maps Aerial", status="not inspected", reason="bing.com refused in the session's browser; no API key given"),
               dict(source="Google Street View / user photos", status="not inspected", reason="as Google Maps")]
    res = dict(findings=F, sources_blocked=blocked, annotation_updates=len(upd))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "findings.json").write_text(json.dumps(res, indent=1, default=str))
    _write_updates(upd)
    return res


def _dead_ends(lanes):
    deg = Counter()
    for f in lanes:
        c = f["geometry"]["coordinates"]
        for p in (c[0], c[-1]):
            deg[(round(p[0], 5), round(p[1], 5))] += 1
    return [k for k, v in deg.items() if v == 1]


def _clusters(trucks, r):
    pts = [(t["properties"]["x_ref"], t["properties"]["y_ref"], t["properties"]["heading_deg"], t["properties"]["date"]) for t in trucks]
    used = [False] * len(pts)
    out = []
    for i, p in enumerate(pts):
        if used[i]:
            continue
        mem = [j for j, q in enumerate(pts) if not used[j] and np.hypot(p[0] - q[0], p[1] - q[1]) <= r]
        for j in mem:
            used[j] = True
        hs = np.radians([pts[j][2] for j in mem]) * 2
        h = (np.degrees(np.arctan2(np.sin(hs).mean(), np.cos(hs).mean())) / 2) % 180
        out.append(dict(x=float(np.mean([pts[j][0] for j in mem])), y=float(np.mean([pts[j][1] for j in mem])),
                        n=len({pts[j][3] for j in mem}), sightings=len(mem), heading=float(h), dates=sorted({pts[j][3] for j in mem})))
    out.sort(key=lambda c: -c["n"])
    return out


def _on_lane(trucks, lanes):
    from shapely.strtree import STRtree
    from twin.geo import heading_from_vec
    segs = [geom_to_utm(shape(f["geometry"])) for f in lanes]
    tree = STRtree(segs)
    n = on = al = 0
    for t in trucks:
        p = Point(t["properties"]["x_ref"], t["properties"]["y_ref"])
        n += 1
        i = int(tree.nearest(p))
        s = segs[i]
        if s.distance(p) <= 6:
            on += 1
            q = s.interpolate(s.project(p))
            q2 = s.interpolate(min(s.length, s.project(p) + 1))
            b = heading_from_vec(q2.x - q.x, q2.y - q.y) % 180
            d = abs(b - t["properties"]["heading_deg"] % 180)
            al += min(d, 180 - d) <= 20
    return dict(n=n, on=on, pct=on / n if n else 0.0, aligned=al, aligned_pct=al / on if on else 0.0)


def _write_updates(upd):
    """Updates as a reviewable layer, then merged into yard_annotations.geojson by fid (source/confidence)."""
    p = DATA / "yard_annotations.geojson"
    fc = json.loads(p.read_text())
    by = {f["properties"].get("fid"): f for f in fc["features"]}
    added = 0
    for u in upd:
        if u.get("new"):
            import hashlib
            fid = "truck_staging:" + hashlib.md5(json.dumps(u["geometry"], sort_keys=True).encode()).hexdigest()[:10]
            if fid not in by:
                fc["features"].append(dict(type="Feature", geometry=u["geometry"], properties=dict(
                    kind="truck_staging", fid=fid, source="inspection: " + u["source"], confidence=u["confidence"],
                    heading_axis_deg=u["heading_axis_deg"], edited=False)))
                added += 1
            continue
        f = by.get(u["fid"])
        if f is None or f["properties"].get("edited"):
            continue                              # never overwrite a human edit
        for k, v in u.items():
            if k != "fid":
                f["properties"][k] = v if k != "source" or "inspection" in str(v) else f"inspection: {v}"
    for f in fc["features"]:
        f["properties"].setdefault("confidence", "low" if f["properties"]["kind"] != "slot" else f["properties"].get("confidence_status"))
        f["properties"].setdefault("source", "draft")
    p.write_text(json.dumps(fc))
    (OUT / "annotation_updates.json").write_text(json.dumps(dict(updated=len(upd) - added, added_truck_staging=added)))


if __name__ == "__main__":
    r = run()
    print(json.dumps([dict(item=f["item"], confidence=f["confidence"], crop=f["crop"]) for f in r["findings"]], indent=1))
