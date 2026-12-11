"""Multi-date stack: co-register every Wayback version, detect cars on each, build the occupancy
timeline, flag persistent (non-car) objects and pick the emptiest / fullest dates.

Outputs
  data/detections/multidate/v{k}.geojson     car points per version (co-registered to the reference)
  data/detections/multidate/summary.json     per-version registration, counts (yard, per zone)
  data/detections/multidate/persistent.geojson  objects at the same spot on every usable date
  data/qa/occupancy_timeline.png

Usage: python -m site_survey.multidate
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import rasterio
from scipy.spatial import cKDTree
from shapely.geometry import Point, mapping, shape
from shapely.prepared import prep

from . import detect as det
from .cluster import utm_geom
from .common import DATA, config, global_px_to_lonlat, ground_res_m, to_utm
from .coregister import register
from .wayback import WB

OUT = DATA / "detections" / "multidate"


def _patch_detector(tif: Path):
    """detect.py masks are tied to site_z18.tif; point them at this version's grid, and stop it
    overwriting the reference roof mask."""
    def building_mask(meta, shape_hw):
        from pyproj import Transformer
        from rasterio.features import rasterize
        from shapely.geometry import Polygon
        p = DATA / "osm" / "buildings.geojson"
        m = np.zeros(shape_hw, bool)
        if not p.exists():
            return m
        t = Transformer.from_crs(4326, 3857, always_xy=True)
        with rasterio.open(tif) as src:
            tr = src.transform
        gs = [Polygon([t.transform(x, y) for x, y in shape(f["geometry"]).exterior.coords])
              for f in json.loads(p.read_text())["features"] if f["geometry"]["type"] == "Polygon"]
        return rasterize(((g, 1) for g in gs), out_shape=shape_hw, transform=tr).astype(bool) if gs else m
    det.building_mask = building_mask
    det.save_mask = lambda *a, **k: None


def load(tif: Path):
    meta = json.loads(tif.with_suffix(".json").read_text())
    with rasterio.open(tif) as src:
        img = src.read().transpose(1, 2, 0)
    return img, meta


def zones_utm():
    fc = json.loads((DATA / "yard_annotations.geojson").read_text())
    zs = {f["properties"]["zone_id"]: utm_geom(shape(f["geometry"])) for f in fc["features"]
          if f["properties"]["kind"] == "parking_zone"}
    b = [utm_geom(shape(f["geometry"])) for f in fc["features"] if f["properties"]["kind"] == "yard_boundary"][0]
    return zs, b


def run() -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    versions = json.loads((WB / "versions.json").read_text())
    usable = [v for v in versions if v["blank_tiles"] < 0.2 * v["tiles"]]
    ref = usable[-1]
    ref_img, ref_meta = load(WB / ref["mosaic"])
    gsd = ground_res_m(ref_meta["bbox"]["south"], 18)
    zones, boundary = zones_utm()
    pz = {k: prep(g) for k, g in zones.items()}
    pb = prep(boundary)
    tu = to_utm()
    cfg = config()["detect"]
    summary, pts_by_v = [], {}
    for v in usable:
        tif = WB / v["mosaic"]
        img, meta = load(tif)
        reg = register(ref_img, img, gsd) if v is not ref else dict(dx_px=0.0, dy_px=0.0, shift_m=0.0,
                                                                     residual_m=0.0, n_windows=0)
        _patch_detector(tif)
        dets = det.detect_classic(img, meta, cfg)
        xy, feats = [], []
        for d in dets:
            col, row = d["col"] + 0.5 + reg["dx_px"], d["row"] + 0.5 + reg["dy_px"]
            lon, lat = global_px_to_lonlat(col + meta["px0"], row + meta["py0"], 18)
            x, y = tu.transform(lon, lat)
            if not pb.contains(Point(x, y)):
                continue
            xy.append((x, y))
            feats.append(dict(type="Feature", geometry=dict(type="Point", coordinates=[round(lon, 7), round(lat, 7)]),
                              properties=dict(cls="car", confidence=round(d["confidence"], 3), x_utm=round(x, 2),
                                              y_utm=round(y, 2), heading_deg=round(det.bearing_from_px_angle(d["theta"]), 1),
                                              version=v["version"])))
        xy = np.array(xy) if xy else np.zeros((0, 2))
        pts_by_v[v["version"]] = xy
        per_zone = {k: int(sum(p.contains(Point(*q)) for q in xy)) for k, p in pz.items()}
        (OUT / f"v{v['version']}.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=feats)))
        s = dict(version=v["version"], name=v["name"], capture_date=v["metadata"].get("capture_date"),
                 src_res_m=v["metadata"].get("src_res_m"), provider=v["metadata"].get("provider"),
                 registration={k: reg[k] for k in ("dx_px", "dy_px", "shift_m", "residual_m", "n_windows")},
                 cars_in_boundary=len(xy), cars_in_zones=sum(per_zone.values()), per_zone=per_zone)
        summary.append(s)
        print(f"[multidate] v{v['version']} {s['capture_date']}: shift {reg['shift_m']:.2f} m "
              f"(resid {reg['residual_m']:.2f} m), {len(xy)} cars in boundary, {s['cars_in_zones']} in zones")

    # persistent objects: a detection with a neighbour within 1.0 m on EVERY usable date
    vs = list(pts_by_v)
    base = pts_by_v[vs[-1]]
    hits = np.ones(len(base), bool)
    for k in vs[:-1]:
        if len(pts_by_v[k]) == 0:
            continue
        d, _ = cKDTree(pts_by_v[k]).query(base, distance_upper_bound=1.0)
        hits &= np.isfinite(d)
    from .cluster import wgs_geom
    pers = [dict(type="Feature", geometry=mapping(wgs_geom(Point(*p))), properties=dict(kind="persistent_object",
                                                                                     x_utm=float(p[0]), y_utm=float(p[1])))
            for p in base[hits]]
    (OUT / "persistent.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=pers)))
    emptiest = min(summary, key=lambda s: s["cars_in_zones"])
    fullest = max(summary, key=lambda s: s["cars_in_zones"])
    res = dict(reference=ref["version"], gsd_m=round(gsd, 3), versions=summary, persistent_objects=int(hits.sum()),
               persistent_share=round(float(hits.mean()), 4) if len(hits) else 0.0,
               emptiest=emptiest["version"], fullest=fullest["version"])
    (OUT / "summary.json").write_text(json.dumps(res, indent=2))
    _plot(summary)
    print(f"[multidate] persistent (same spot on all {len(vs)} dates): {int(hits.sum())}; "
          f"emptiest v{emptiest['version']} ({emptiest['cars_in_zones']}), fullest v{fullest['version']} ({fullest['cars_in_zones']})")
    return res


def _plot(summary):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(8, 3.4), dpi=130)
    lab = [s["capture_date"] or s["name"] for s in summary]
    ax.plot(lab, [s["cars_in_boundary"] for s in summary], "o-", label="detected in yard boundary")
    ax.plot(lab, [s["cars_in_zones"] for s in summary], "s-", label="detected in parking zones")
    ax.set_ylabel("cars detected (uncorrected)")
    ax.set_title("Yard occupancy across image dates (Esri Wayback, z18)")
    ax.grid(alpha=.3)
    ax.legend(frameon=False)
    plt.setp(ax.get_xticklabels(), rotation=30, ha="right")
    fig.tight_layout()
    (DATA / "qa").mkdir(exist_ok=True)
    fig.savefig(DATA / "qa" / "occupancy_timeline.png")


if __name__ == "__main__":
    run()
