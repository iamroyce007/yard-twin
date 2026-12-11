"""Automatic Phase-1 corrections (made without a site visit; every one is listed in
docs/ASSUMPTIONS.md section D and can be undone by editing data/corrections.geojson or in the editor).

Feature kinds in data/corrections.geojson:
  clear_area     imagery "roof" that is really parked cars -> removed from obstructions, becomes a zone
  zone_add       parking zone to add (zone_id, slot_type)
  bay_keep       OBL bays that stay active (others are dropped)
  point          inspection_point / stop_1 placements
Usage: python -m site_survey.corrections   (rebuilds the file from the rules below)
"""
from __future__ import annotations

import json

from shapely.geometry import Point, box, mapping, shape

from .common import DATA, config

OUT = DATA / "corrections.geojson"
SHED_NORTH_EDGE_LAT = 12.831372      # the long white shed south of the seed block starts here (read off v8)


def build() -> dict:
    s = config()["site"]
    seed = Point(s["seed_lon"], s["seed_lat"])
    obs = json.loads((DATA / "drafts" / "obstructions_draft.geojson").read_text())["features"]
    feats = []
    for f in obs:
        g = shape(f["geometry"])
        if g.distance(seed) == 0:
            minx, miny, maxx, maxy = g.bounds
            cars = g.intersection(box(minx, SHED_NORTH_EDGE_LAT, maxx, maxy))
            feats.append(dict(type="Feature", geometry=mapping(cars), properties=dict(
                kind="clear_area", reason="packed white cars mis-read as a roof (Phase-1 known error 1)")))
            feats.append(dict(type="Feature", geometry=mapping(cars.buffer(-0.000005)), properties=dict(
                kind="zone_add", zone_id="Z22", zone_name="Z22 seed block", slot_type="SUV",
                reason="seed-point car block (Phase-1 known error 1)")))
    bays = {f["properties"]["bay_id"]: f for f in
            json.loads((DATA / "drafts" / "obl_bays_draft.geojson").read_text())["features"]}
    for new_id, old_id in (("B1", "B1"), ("B2", "B4"), ("B3", "B2")):
        if old_id in bays:
            feats.append(dict(type="Feature", geometry=bays[old_id]["geometry"], properties=dict(
                kind="obl_bay", bay_id=new_id, draft_id=old_id,
                reason="3 parallel bays on the SE hardstand next to the exit gate; draft B3 (north lot, "
                       "~600 m from the exit) dropped")))
    ann = json.loads((DATA / "drafts" / "gates_draft.geojson").read_text())["features"]
    entry = [shape(f["geometry"]) for f in ann if f["properties"].get("kind") == "entry_gate"]
    if entry:
        e = entry[0]
        # Stop 1 and inspection just inside the entry gate, on the N-S access road (south of the gate)
        feats.append(dict(type="Feature", geometry=mapping(Point(e.x - 0.00002, e.y - 0.00030)),
                          properties=dict(kind="point", point_kind="stop_1", reason="assumed: 33 m inside the entry gate")))
        feats.append(dict(type="Feature", geometry=mapping(Point(e.x - 0.00004, e.y - 0.00070)),
                          properties=dict(kind="point", point_kind="inspection_point",
                                          reason="assumed: 78 m inside the entry gate")))
    fc = dict(type="FeatureCollection", features=feats)
    OUT.write_text(json.dumps(fc, indent=1))
    print(f"[corrections] {len(feats)} corrections -> {OUT.name}")
    return fc


def load() -> list[dict]:
    if not OUT.exists():
        build()
    return json.loads(OUT.read_text())["features"]


def clear_areas():
    return [shape(f["geometry"]) for f in load() if f["properties"]["kind"] == "clear_area"]


if __name__ == "__main__":
    build()
