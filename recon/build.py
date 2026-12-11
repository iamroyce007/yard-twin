"""Build the 3D scene (Phase 7).

  python -m recon.build --level L0    imagery ground + DEM terrain + OSM/annotated structures
  python -m recon.build --level L1    + slot/lane markings, detections snapshot, alternative layout, glTF tiles
  python -m recon.build --level L2    + drone orthophoto/DSM from ODM if present (data/drone/)

Writes data/3d/: scene_origin.json, manifest.json, ground.jpg, terrain.json, structures.json,
markings.json, assets.json, snapshot_detections.json, tiles/{scene.glb,tileset.json}.
"""
from __future__ import annotations

import argparse
import json
import time

from twin.geo import DATA

from . import assets, enu as E, ground, markings, odm, snapshot, structures, terrain, tiles3d

OUT = DATA / "3d"


def run(level: str = "L1") -> dict:
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    b = E.boundary_ll()
    dem = terrain.fetch(b.bounds)
    h0 = terrain.origin_height(b.centroid.x, b.centroid.y) or 0.0
    e = E.write_origin(h0)
    be = E.to_enu(e, b)                    # may be multi-part: the extent covers every part
    x0, y0, x1, y1 = be.bounds
    m = 60.0
    extent = (round(x0 - m), round(y0 - m), round(x1 + m), round(y1 + m))
    man = dict(level=level, built=time.strftime("%Y-%m-%dT%H:%M:%S"), origin=json.loads(E.ORIGIN.read_text()),
               extent=list(extent), files={}, sources={}, limits=[])
    drone = odm.outputs() if level == "L2" else {}
    g = ground.build(e, extent, src_path=drone.get("orthophoto"))
    man["files"]["ground"] = g
    tg = terrain.grid(e, extent)
    terrain.save(tg)
    man["files"]["terrain"] = dict(path="terrain.json", n=tg["n"], flat=tg["flat"], h_range=tg.get("h_range"))
    man["sources"]["dem"] = dem
    st = structures.build(e, clip=be.buffer(150))
    (OUT / "structures.json").write_text(json.dumps(st))
    man["files"]["structures"] = dict(path="structures.json", count=len(st), height_assumed=sum(s["height_assumed"] for s in st))
    (OUT / "assets.json").write_text(json.dumps(assets.build()))
    man["files"]["assets"] = dict(path="assets.json")
    from recon import cars
    (OUT / "cars.json").write_text(json.dumps(cars.build(), separators=(",", ":")))
    man["files"]["cars"] = dict(path="cars.json", note="original parametric shapes sized from data/models.csv")
    if level in ("L1", "L2"):
        from twin.yard_model import load
        y = load()
        mk = markings.build(e, y)
        (OUT / "markings.json").write_text(json.dumps(mk))
        man["files"]["markings"] = dict(path="markings.json", slots=len(mk["slots"]), lanes=len(mk["lanes"]),
                                        alt_layout_slots=len(mk["alt_layout"]["slots"]))
        sn = snapshot.build(e, y)
        man["files"]["snapshot_detections"] = dict(path="snapshot_detections.json", vehicles=sn["total"], matched=sn["matched_to_slot"])
        man["files"]["tiles"] = tiles3d.build(e, st, tg)
    man["sources"].update(imagery=g["source"], structures="OpenStreetMap (ODbL) + annotator obstructions",
                          drone=list(drone) or None)
    man["limits"] = [
        f"ground texture {g['m_per_px']} m/px resampled from 0.58 m GSD imagery; cars on it are imagery pixels, not models",
        "terrain: Copernicus GLO-30 DSM, 30 m, vertical error ~2-4 m, smoothed" if not tg["flat"] else "terrain: flat (no DEM)",
        f"{man['files']['structures']['height_assumed']} of {len(st)} structure heights assumed (no OSM height tags)",
        "vehicle models are procedural proxies sized by type",
    ]
    man["seconds"] = round(time.time() - t0, 1)
    (OUT / "manifest.json").write_text(json.dumps(man, indent=1))
    return man


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--level", default="L1", choices=["L0", "L1", "L2"])
    print(json.dumps(run(ap.parse_args().level), indent=1))
