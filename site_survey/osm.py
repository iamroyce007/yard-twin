"""Fetch OpenStreetMap features for the site bbox via Overpass and save as GeoJSON (cached).

Layers: buildings, parking, industrial landuse, highways (incl. service), barriers, gates.
Usage: python -m site_survey.osm [--refresh]
"""
from __future__ import annotations

import argparse
import json
import time

import requests
from shapely.geometry import LineString, Point, Polygon, mapping

from .common import DATA, bbox_around, config

OVERPASS = "https://overpass-api.de/api/interpreter"
LAYERS = {
    "buildings": 'way["building"]({b});relation["building"]({b});',
    "parking": 'way["amenity"="parking"]({b});relation["amenity"="parking"]({b});',
    "industrial": 'way["landuse"="industrial"]({b});relation["landuse"="industrial"]({b});',
    "highways": 'way["highway"]({b});',
    "barriers": 'way["barrier"]({b});node["barrier"]({b});',
    "gates": 'node["barrier"="gate"]({b});node["barrier"="lift_gate"]({b});node["entrance"]({b});',
}


def _query(body: str, attempts: int = 3) -> dict:
    q = f"[out:json][timeout:90];({body});out body geom;"
    last = None
    for attempt in range(attempts):
        try:
            r = requests.post(OVERPASS, data={"data": q}, timeout=180,
                              headers={"User-Agent": "yard-twin-prototype/0.1"})
            if r.status_code == 200:
                return r.json()
            last = f"HTTP {r.status_code}"
        except requests.RequestException as e:  # resets / timeouts happen on the public instance
            last = repr(e)
        print(f"[osm] retry {attempt + 1}: {last}")
        time.sleep(5 * 2**attempt)
    raise RuntimeError(f"Overpass failed: {last}")


def _to_features(js: dict) -> list[dict]:
    feats = []
    for el in js.get("elements", []):
        tags = el.get("tags", {})
        geom = None
        if el["type"] == "node":
            geom = Point(el["lon"], el["lat"])
        elif el["type"] == "way" and "geometry" in el:
            pts = [(g["lon"], g["lat"]) for g in el["geometry"]]
            closed = len(pts) >= 4 and pts[0] == pts[-1]
            is_area = closed and "highway" not in tags and tags.get("barrier") not in ("fence", "wall")
            geom = Polygon(pts) if is_area else LineString(pts)
        elif el["type"] == "relation":
            outers = [m for m in el.get("members", []) if m.get("role") == "outer" and "geometry" in m]
            for m in outers:
                pts = [(g["lon"], g["lat"]) for g in m["geometry"]]
                if len(pts) >= 4 and pts[0] == pts[-1]:
                    feats.append(dict(type="Feature", geometry=mapping(Polygon(pts)),
                                      properties={"osm_id": f"r{el['id']}", **tags}))
            continue
        if geom is not None and not geom.is_empty:
            feats.append(dict(type="Feature", geometry=mapping(geom),
                              properties={"osm_id": f"{el['type'][0]}{el['id']}", **tags}))
    return feats


def fetch(b: dict, refresh: bool = False) -> dict[str, int]:
    out = DATA / "osm"
    out.mkdir(parents=True, exist_ok=True)
    bb = f"{b['south']},{b['west']},{b['north']},{b['east']}"
    counts = {}
    for name, body in LAYERS.items():
        p = out / f"{name}.geojson"
        if p.exists() and not refresh:
            counts[name] = len(json.loads(p.read_text())["features"])
            continue
        feats = _to_features(_query(body.format(b=bb)))
        p.write_text(json.dumps(dict(type="FeatureCollection", features=feats,
                                     bbox=[b["west"], b["south"], b["east"], b["north"]])))
        counts[name] = len(feats)
        time.sleep(2)
    print("[osm]", counts)
    return counts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--box-m", type=float, default=None)
    a = ap.parse_args()
    s = config()["site"]
    fetch(bbox_around(s["seed_lat"], s["seed_lon"], (a.box_m or s["box_m"]) + 2 * s["grow_m"]), a.refresh)


if __name__ == "__main__":
    main()
