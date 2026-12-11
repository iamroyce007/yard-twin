"""QA images + site report for the Phase-1 checkpoint.

Writes data/qa/:
  qa_detections_overview.jpg  every detection over the 2 km mosaic (cars red, trucks cyan boxes)
  qa_detections_zoom.jpg      2x zoom on the seed lot: one dot per detected car
  qa_zones.jpg                DBSCAN zones by role, draft boundary, trucks
  qa_layout.jpg               current yard_annotations.geojson (slots by type, lanes, gates, bays)
  site_report.json / .md      yard area, zones, vehicles, slots, trucks, open questions
Usage: python -m site_survey.qa
"""
from __future__ import annotations

import json
from collections import Counter

import numpy as np
from shapely.geometry import Point, shape
from shapely.ops import unary_union
from shapely.prepared import prep

from .cluster import utm_geom
from .common import DATA, config
from .render import Canvas, load

QA = DATA / "qa"


def _bbox(geoms, pad_deg=0.0012):
    u = unary_union(geoms)
    x0, y0, x1, y1 = u.bounds
    return (x0 - pad_deg, y0 - pad_deg, x1 + pad_deg, y1 + pad_deg)


def run():
    QA.mkdir(parents=True, exist_ok=True)
    det = load(DATA / "detections" / "vehicles.geojson")
    zones = load(DATA / "drafts" / "zones_draft.geojson")
    trucks = load(DATA / "drafts" / "trucks_draft.geojson")
    ann = load(DATA / "yard_annotations.geojson")
    s = config()["site"]
    by_kind = {}
    for f in ann["features"]:
        by_kind.setdefault(f["properties"]["kind"], []).append(f)
    boundary_geoms = [shape(f["geometry"]) for f in by_kind.get("yard_boundary", [])]
    yard_crop = _bbox(boundary_geoms)

    # 1 detections overview
    c = Canvas(scale=0.5, dim=0.85)
    for f in det["features"]:
        p = f["properties"]
        if p["cls"] == "car":
            c.geom(dict(type="Point", coordinates=[p["lon"], p["lat"]]), outline=(255, 50, 50, 230), radius=0.6)
    for f in det["features"]:
        if f["properties"]["cls"] == "truck":
            c.geom(f["geometry"], outline=(0, 230, 255, 255), width=3)
    c.legend([("car (classic detector)", (255, 50, 50, 255)), ("large vehicle (YOLOv8-OBB)", (0, 230, 255, 255))])
    c.save(QA / "qa_detections_overview.jpg")

    # 2 zoom on the seed lot
    lat, lon = s["seed_lat"], s["seed_lon"]
    crop = (lon - 0.0022, lat - 0.0011, lon + 0.0010, lat + 0.0013)
    c = Canvas(crop=crop, scale=3.0)
    for f in det["features"]:
        p = f["properties"]
        if crop[0] < p["lon"] < crop[2] and crop[1] < p["lat"] < crop[3]:
            c.geom(dict(type="Point", coordinates=[p["lon"], p["lat"]]),
                   outline=(255, 40, 40, 255) if p["cls"] == "car" else (0, 230, 255, 255), radius=2.2)
    c.geom(dict(type="Point", coordinates=[lon, lat]), outline=(255, 255, 0, 255), radius=9)
    c.text(lon, lat, "  seed point")
    c.legend([("detected car (1 dot per car)", (255, 40, 40, 255)), ("seed point", (255, 255, 0, 255))])
    c.save(QA / "qa_detections_zoom.jpg")

    # 3 zones by role
    c = Canvas(scale=0.55, dim=0.85)
    col = {"primary": (0, 255, 0, 255), "other_site": (255, 200, 0, 255), "rejected": (150, 150, 150, 200)}
    for f in zones["features"]:
        r = f["properties"]["role"]
        c.geom(f["geometry"], outline=col[r], fill=col[r][:3] + (60,) if r != "rejected" else None, width=2)
    for f in by_kind.get("yard_boundary", []):
        c.geom(f["geometry"], outline=(255, 0, 255, 255), width=3)
    for f in trucks["features"]:
        c.geom(f["geometry"], outline=(0, 0, 0, 255), fill=(0, 220, 255, 255), radius=5)
    c.geom(dict(type="Point", coordinates=[lon, lat]), outline=(255, 255, 0, 255), radius=7)
    c.legend([("primary yard zone", col["primary"]), ("other site (not merged)", col["other_site"]),
              ("rejected cluster (sparse / unaligned / roof)", (150, 150, 150, 255)),
              ("draft yard boundary", (255, 0, 255, 255)), ("truck (YOLO)", (0, 220, 255, 255)),
              ("seed point", (255, 255, 0, 255))])
    c.save(QA / "qa_zones.jpg")

    # 4 layout from annotations
    c = Canvas(crop=yard_crop, scale=1.0)
    for f in by_kind.get("obstruction", []):
        c.geom(f["geometry"], outline=(255, 60, 60, 255), fill=(255, 60, 60, 70), width=1)
    for f in by_kind.get("parking_zone", []):
        c.geom(f["geometry"], outline=(255, 210, 60, 255), width=1)
    scol = {"SUV": (255, 154, 46, 230), "SEDAN": (46, 232, 122, 230), "HATCHBACK": (46, 168, 255, 230)}
    for f in by_kind.get("slot", []):
        c.geom(f["geometry"], outline=scol.get(f["properties"].get("slot_type"), (180, 180, 180, 230)), width=1)
    for f in by_kind.get("lane", []):
        src = f["properties"].get("source", "")
        c.geom(f["geometry"], outline=(255, 255, 255, 255) if "connector" in src else (53, 224, 255, 255), width=2)
    for f in by_kind.get("yard_boundary", []):
        c.geom(f["geometry"], outline=(255, 61, 240, 255), width=3)
    pcol = {"entry_gate": (34, 221, 85, 255), "exit_gate": (255, 51, 68, 255), "gate_candidate": (255, 255, 255, 255),
            "obl_bay": (47, 123, 255, 255)}
    for k, cc in pcol.items():
        for f in by_kind.get(k, []):
            c.geom(f["geometry"], outline=(0, 0, 0, 255), fill=cc, radius=9)
            c.text(*f["geometry"]["coordinates"], "  " + (f["properties"].get("gate_id") or f["properties"].get("bay_id") or k))
    c.legend([("yard boundary", (255, 61, 240, 255)), ("parking zone", (255, 210, 60, 255)),
              ("slot SEDAN (draft type)", scol["SEDAN"]), ("slot SUV", scol["SUV"]), ("slot HATCHBACK", scol["HATCHBACK"]),
              ("lane / aisle", (53, 224, 255, 255)), ("connector", (255, 255, 255, 255)), ("obstruction", (255, 60, 60, 255)),
              ("entry gate (draft)", pcol["entry_gate"]), ("exit gate (draft)", pcol["exit_gate"]),
              ("gate candidate", pcol["gate_candidate"]), ("OBL bay candidate", pcol["obl_bay"])])
    c.save(QA / "qa_layout.jpg")

    # report
    summ = json.loads((DATA / "drafts" / "cluster_summary.json").read_text())
    b_utm = unary_union([utm_geom(g) for g in boundary_geoms]) if boundary_geoms else None
    pb = prep(b_utm) if b_utm is not None else None
    cars_in = sum(1 for f in det["features"] if f["properties"]["cls"] == "car" and pb
                  and pb.contains(Point(f["properties"]["x_utm"], f["properties"]["y_utm"])))
    slots = by_kind.get("slot", [])
    st = Counter(f["properties"].get("slot_type") for f in slots)
    per_zone = Counter(f["properties"].get("zone_id") for f in slots)
    zinfo = []
    for z in by_kind.get("parking_zone", []):
        p = z["properties"]
        zinfo.append(dict(zone=p["zone_id"], area_m2=p.get("area_m2"), cars_detected=p.get("cars_detected"),
                          slots=per_zone.get(p["zone_id"], 0), rows=p.get("rows"), pitch_m=p.get("pitch_m"),
                          row_bearing_deg=p.get("row_bearing_deg"), slot_type_draft=p.get("slot_type_draft")))
    meta = json.loads((DATA / "imagery" / f"site_z{s['zoom']}.json").read_text())
    rep = dict(
        imagery=dict(source="Esri World Imagery", zoom=s["zoom"], gsd_m=det["properties"]["gsd_m"],
                     mosaic_px=[meta["width"], meta["height"]], bbox=meta["bbox"],
                     note="Esri has no z19 coverage here (placeholder tiles); z18 used"),
        detections=dict(cars=sum(f["properties"]["cls"] == "car" for f in det["features"]),
                        trucks=sum(f["properties"]["cls"] == "truck" for f in det["features"]),
                        methods=dict(Counter(f["properties"]["method"] for f in det["features"]))),
        yard=dict(boundary_area_m2=round(b_utm.area) if b_utm is not None else None,
                  boundary_area_ha=round(b_utm.area / 1e4, 1) if b_utm is not None else None,
                  zones=len(by_kind.get("parking_zone", [])), cars_detected_inside_boundary=cars_in,
                  slots_total=len(slots), slots_by_type=dict(st),
                  detected_cars_per_slot=round(cars_in / max(len(slots), 1), 2),   # NOT occupancy: includes cars outside slotted zones + false positives
                  lanes=len(by_kind.get("lane", [])),
                  lane_length_m=round(sum(utm_geom(shape(f["geometry"])).length for f in by_kind.get("lane", []))),
                  obstructions=len(by_kind.get("obstruction", [])),
                  gates={k: len(by_kind.get(k, [])) for k in ("entry_gate", "exit_gate", "gate_candidate")},
                  obl_bay_candidates=len(by_kind.get("obl_bay", []))),
        clustering=summ,
        trucks=[dict(lon=f["geometry"]["coordinates"][0], lat=f["geometry"]["coordinates"][1],
                     dist_to_yard_m=f["properties"]["dist_to_yard_m"], length_m=f["properties"]["length_m"])
                for f in trucks["features"]],
        zones=zinfo,
    )
    (QA / "site_report.json").write_text(json.dumps(rep, indent=2))
    print(json.dumps({k: rep[k] for k in ("imagery", "detections", "yard")}, indent=2))
    return rep


if __name__ == "__main__":
    run()
