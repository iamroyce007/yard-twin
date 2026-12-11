"""Annotation editor backend (FastAPI).

    python -m annotator.server            # http://127.0.0.1:8010

GET  /                         editor page
GET  /tiles/{z}/{x}/{y}.jpg    satellite tiles from the local cache (fetched from Esri once if missing)
GET  /api/annotations          data/yard_annotations.geojson
PUT  /api/annotations          save (previous version kept in data/annotations_history/)
GET  /api/layer/{name}         read-only reference layers: detections, trucks, osm_*, draft_*
POST /api/regen_slots          {zone: Feature, slot_type?: str} -> regenerated slots + aisles for that zone
GET  /api/summary              capacity counts from the current annotations
"""
from __future__ import annotations

import json
import shutil
import time
from collections import Counter
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from shapely.geometry import Polygon, mapping, shape
from shapely.ops import unary_union

from site_survey import tiles as tiles_mod
from site_survey.cluster import utm_geom, wgs_geom
from site_survey.common import DATA, config
from site_survey.slots import car_points_utm, zone_grid

HERE = Path(__file__).parent
ANN = DATA / "yard_annotations.geojson"
HIST = DATA / "annotations_history"
app = FastAPI(title="yard-twin annotator")
app.mount("/vendor", StaticFiles(directory=HERE / "vendor"), name="vendor")
_cache: dict = {}


@app.get("/")
def index():
    return FileResponse(HERE / "index.html")


@app.get("/tiles/{z}/{x}/{y}.jpg")
def tile(z: int, x: int, y: int):
    p = tiles_mod.fetch_tile(z, x, y, 0.0)
    if p is None:
        return Response(status_code=404)
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/config")
def get_config():
    s = config()["site"]
    return dict(seed=[s["seed_lat"], s["seed_lon"]], zoom=s["zoom"], slot_sizes=config()["slots"]["sizes_m"])


@app.get("/api/annotations")
def get_annotations():
    if not ANN.exists():
        raise HTTPException(404, "run `python -m site_survey.discover` first")
    return JSONResponse(json.loads(ANN.read_text()))


@app.put("/api/annotations")
def put_annotations(fc: dict = Body(...)):
    if fc.get("type") != "FeatureCollection":
        raise HTTPException(400, "expected a FeatureCollection")
    for f in fc["features"]:
        if "kind" not in f.get("properties", {}):
            raise HTTPException(400, f"feature without kind: {f.get('properties')}")
        shape(f["geometry"])  # validate geometry
    HIST.mkdir(exist_ok=True)
    if ANN.exists():
        shutil.copy(ANN, HIST / f"yard_annotations_{time.strftime('%Y%m%d_%H%M%S')}.geojson")
    fc.setdefault("properties", {})["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    ANN.write_text(json.dumps(fc))
    return dict(ok=True, features=len(fc["features"]), summary=_summary(fc))


def _summary(fc: dict) -> dict:
    kinds = Counter(f["properties"]["kind"] for f in fc["features"])
    slots = [f["properties"] for f in fc["features"] if f["properties"]["kind"] == "slot"]
    return dict(kinds=dict(kinds),
                slots_by_type=dict(Counter(p.get("slot_type", "UNKNOWN") for p in slots)),
                slots_by_zone=dict(Counter(p.get("zone_id", "?") for p in slots)),
                slots_to_review=sum(bool(p.get("review")) for p in slots))


@app.get("/api/summary")
def summary():
    return _summary(json.loads(ANN.read_text()))


@app.get("/api/layer/{name}")
def layer(name: str):
    if name == "detections":
        if "det" not in _cache:
            fc = json.loads((DATA / "detections" / "vehicles.geojson").read_text())
            # compact: points only, cars + trucks
            _cache["det"] = dict(type="FeatureCollection", features=[
                dict(type="Feature", geometry=dict(type="Point", coordinates=[f["properties"]["lon"], f["properties"]["lat"]]),
                     properties=dict(cls=f["properties"]["cls"], c=f["properties"]["confidence"]))
                for f in fc["features"]])
        return _cache["det"]
    if name.startswith("osm_"):
        p = DATA / "osm" / f"{name[4:]}.geojson"
    elif name.startswith("draft_"):
        p = DATA / "drafts" / f"{name[6:]}_draft.geojson"
    else:
        raise HTTPException(404)
    if not p.exists():
        return dict(type="FeatureCollection", features=[], missing=True)
    return JSONResponse(json.loads(p.read_text()))


@app.post("/api/regen_slots")
def regen_slots(body: dict = Body(...)):
    zone = body["zone"]
    zp = zone["properties"]
    zid = zp.get("zone_id") or zp.get("zone_name") or "ZU"
    stype = body.get("slot_type") or zp.get("slot_type")
    force = stype if stype in config()["slots"]["sizes_m"] else None
    if "cars" not in _cache:
        _cache["cars"] = car_points_utm()
    # obstructions = what the annotation file says (the user may have deleted false roofs);
    # the client may send its unsaved obstruction list
    ann = json.loads(ANN.read_text()) if ANN.exists() else dict(features=[])
    obs_feats = body.get("obstructions")
    if obs_feats is None:
        obs_feats = [f for f in ann["features"] if f["properties"]["kind"] == "obstruction"]
    obs = unary_union([utm_geom(shape(f["geometry"])) for f in obs_feats]) if obs_feats else Polygon()
    bnd = [utm_geom(shape(f["geometry"])) for f in ann["features"] if f["properties"]["kind"] == "yard_boundary"]
    boundary = unary_union(bnd) if bnd else None
    zg = utm_geom(shape(zone["geometry"]))
    slots, info = zone_grid(zg, _cache["cars"], config()["slots"], obs.intersection(zg.buffer(5)), boundary, zid, force)
    aisles = info.pop("_aisles")
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    sf = []
    for s in slots:
        g = s.pop("geom")
        s.update(kind="slot", edited=True, source="user:regen", review=force is None, fid=f"slot:{s['slot_id']}:{now}")
        sf.append(dict(type="Feature", geometry=mapping(wgs_geom(g)), properties=s))
    lf = [dict(type="Feature", geometry=mapping(wgs_geom(a["geom"])), properties=dict(
        kind="lane", lane_id=f"{zid}-A{k + 1:02d}", direction="two_way", speed_kmh=config()["lanes"]["aisle_speed_kmh"],
        width_m=a["width_m"], edited=True, source="user:regen", fid=f"lane:{zid}-A{k + 1:02d}:{now}"))
          for k, a in enumerate(aisles)]
    return dict(slots=sf, aisles=lf, info=info)


def main():
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8010)


if __name__ == "__main__":
    main()
