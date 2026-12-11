"""Phase 1 driver: imagery -> detections -> zones (growing the search box) -> slots/lanes -> annotations.

    python -m site_survey.discover            # full run (cached downloads / inference reused)
    python -m site_survey.discover --skip-osm

Box growth: if a primary-yard zone touches an edge of the search box, the box is extended by
`site.grow_m` on that side and imagery + detection + clustering are re-run (tiles and YOLO windows
are cached, so only the new strip costs anything), up to `site.max_grow_steps` times.
"""
from __future__ import annotations

import argparse
import json

from . import assemble, cluster, detect, lanes, slots, tiles
from .common import DATA, bbox_around, config, grow_bbox


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-osm", action="store_true")
    ap.add_argument("--no-yolo", action="store_true")
    a = ap.parse_args()
    s = config()["site"]
    z = s["zoom"]
    state_p = DATA / "site_bbox.json"
    b = bbox_around(s["seed_lat"], s["seed_lon"], s["box_m"])
    history = []
    for step in range(s["max_grow_steps"] + 1):
        tiles.build_mosaic(b, z, DATA / "imagery" / f"site_z{z}.tif")
        detect.run(z, use_yolo=not a.no_yolo)
        summ = cluster.run()
        history.append(dict(step=step, bbox=b, touches=summ["primary_touches_edge"]))
        if not summ["primary_touches_edge"]:
            break
        print(f"[discover] primary yard touches {summ['primary_touches_edge']} -> growing box")
        b = grow_bbox(b, set(summ["primary_touches_edge"]), s["grow_m"])
    state_p.write_text(json.dumps(dict(final_bbox=b, history=history), indent=2))
    if not a.skip_osm:
        try:
            from . import osm
            osm.fetch(b)
        except Exception as e:  # Overpass is optional: everything works without it
            print(f"[discover] OSM fetch failed ({e}); continuing without OSM")
    slots.run()
    lanes.run()
    assemble.assemble()


if __name__ == "__main__":
    main()
