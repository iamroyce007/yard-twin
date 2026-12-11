"""Buildings and obstructions as extruded footprints (ENU).

Footprints: OSM buildings (data/osm/buildings.geojson) plus obstructions drawn in the annotator.
Heights: OSM `height` or `building:levels` x 3.5 m when tagged; otherwise an assumed 9 m for
industrial sheds / 4 m for small structures (< 150 m²), flagged `height_assumed` (docs/ASSETS.md).
"""
from __future__ import annotations

import json

from shapely.geometry import shape

from twin.geo import DATA

from .enu import to_enu


def _height(p: dict, area: float) -> tuple[float, bool]:
    for k in ("height", "building:height"):
        if p.get(k):
            try:
                return float(str(p[k]).split()[0]), False
            except ValueError:
                pass
    if p.get("building:levels"):
        try:
            return 3.5 * float(p["building:levels"]), False
        except ValueError:
            pass
    return (9.0 if area > 150 else 4.0), True


def build(enu, clip=None) -> list[dict]:
    out = []
    ob = DATA / "osm" / "buildings.geojson"
    srcs = []
    if ob.exists():
        srcs += [(f, "osm") for f in json.loads(ob.read_text())["features"]]
    ann = json.loads((DATA / "yard_annotations.geojson").read_text())
    loading = [shape(f["geometry"]) for f in ann["features"] if f["properties"]["kind"] == "truck_loading_area"]
    # an OSM building mostly inside a user-marked truck loading area is that area, not a building
    srcs = [(f, s) for f, s in srcs if not any(shape(f["geometry"]).intersection(a).area > 0.5 * shape(f["geometry"]).area
                                               for a in loading if shape(f["geometry"]).intersects(a))]
    srcs += [(f, "annotator") for f in ann["features"] if f["properties"]["kind"] == "obstruction"]
    for f, src in srcs:
        g = shape(f["geometry"])
        if g.geom_type not in ("Polygon", "MultiPolygon"):
            continue
        ge = to_enu(enu, g)
        if clip is not None and not ge.intersects(clip):
            continue
        for part in (ge.geoms if ge.geom_type == "MultiPolygon" else [ge]):
            part = part.simplify(0.3)
            if part.area < 4:
                continue
            h, assumed = _height(f["properties"], part.area)
            if src == "annotator":
                h, assumed = 3.0, True                  # drawn obstructions: low generic block
            out.append(dict(id=f["properties"].get("osm_id") or f["properties"].get("fid") or f"S{len(out)}", source=src,
                            h=round(h, 1), height_assumed=assumed,
                            outer=[[round(x, 2), round(y, 2)] for x, y in list(part.exterior.coords)[:-1]],
                            holes=[[[round(x, 2), round(y, 2)] for x, y in list(r.coords)[:-1]] for r in part.interiors]))
    return out
