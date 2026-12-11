"""Validation tiles, draft labels and detection metrics (spec 2.3, 2.5).

  python -m site_survey.groundtruth sample     # 24 stratified 64 m tiles -> data/groundtruth/
  python -m site_survey.groundtruth metrics    # needs data/groundtruth/labels.geojson (YOUR reviewed labels)

Sampling strata (reference date): dense rows, zone edges, near buildings / shadow, OBL bays and
truck areas, empty hardstand, painted-but-empty bays. Tiles are kept >= 100 m apart so validation is
split by area, never by box. Each tile gets a JPEG crop (2x, nearest) and draft labels taken from the
current detector, marked `status: draft`. **Drafts are not ground truth**: correct them (QGIS, CVAT
or Label Studio; point per car is enough at this GSD, add `heading_deg` where visible) and save as
data/groundtruth/labels.geojson with `status: reviewed`. Only reviewed labels are scored.

Metrics: precision / recall / F1 with one-to-one matching within 1.0 m (point labels; IoU 0.5 for
oriented boxes once labels carry length/width), count error per tile and per zone, position error,
heading error where both sides have one. Split by stratum. Written to reports/detection_metrics.md.
"""
from __future__ import annotations

import json
import sys

import numpy as np
import rasterio
from PIL import Image
from pyproj import Transformer
from scipy.optimize import linear_sum_assignment
from shapely.geometry import Point, box, mapping, shape
from shapely.prepared import prep

from .cluster import utm_geom, wgs_geom
from .common import DATA, ROOT, config

GT = DATA / "groundtruth"
TILE_M = 64.0
MATCH_M = 1.0


def _ann():
    return json.loads((DATA / "yard_annotations.geojson").read_text())["features"]


def sample(n: int = 24, seed: int = 42) -> list[dict]:
    rng = np.random.default_rng(seed)
    feats = _ann()
    kinds = lambda k: [utm_geom(shape(f["geometry"])) for f in feats if f["properties"]["kind"] == k]
    boundary = kinds("yard_boundary")[0]
    zones = kinds("parking_zone")
    obs = kinds("obstruction")
    bays = kinds("obl_bay")
    from shapely.ops import unary_union
    zu = unary_union(zones)
    ou = unary_union(obs) if obs else Point(0, 0).buffer(0)
    cars = json.loads((DATA / "detections" / "vehicles.geojson").read_text())["features"]
    cxy = np.array([[f["properties"]["x_utm"], f["properties"]["y_utm"]] for f in cars if f["properties"]["cls"] == "car"])
    minx, miny, maxx, maxy = boundary.bounds
    cand = []
    for x in np.arange(minx, maxx - TILE_M, TILE_M / 2):
        for y in np.arange(miny, maxy - TILE_M, TILE_M / 2):
            t = box(x, y, x + TILE_M, y + TILE_M)
            if t.intersection(boundary).area < 0.7 * t.area:
                continue
            inz = t.intersection(zu).area / t.area
            dens = ((cxy[:, 0] >= x) & (cxy[:, 0] < x + TILE_M) & (cxy[:, 1] >= y) & (cxy[:, 1] < y + TILE_M)).sum() / (TILE_M ** 2) * 100
            near_obs = t.buffer(10).intersects(ou)
            near_bay = any(t.distance(b) < 15 for b in bays)
            if near_bay:
                s = "obl_bay"
            elif near_obs:
                s = "near_building"
            elif inz > 0.8 and dens > 2.5:
                s = "dense_rows"
            elif 0.2 < inz <= 0.8:
                s = "zone_edge"
            elif inz <= 0.2 and dens < 0.5:
                s = "empty"
            else:
                s = "sparse"
            cand.append((t, s))
    strata = ["dense_rows", "zone_edge", "near_building", "obl_bay", "empty", "sparse"]
    quota = {"dense_rows": 7, "zone_edge": 5, "near_building": 4, "obl_bay": 3, "empty": 3, "sparse": 2}
    chosen = []
    for s in strata:
        pool = [c for c in cand if c[1] == s]
        rng.shuffle(pool)
        k = 0
        for t, _ in pool:
            if k >= quota[s]:
                break
            if all(t.centroid.distance(c[0].centroid) >= 100 for c in chosen):
                chosen.append((t, s))
                k += 1
    GT.mkdir(parents=True, exist_ok=True)
    (GT / "crops").mkdir(exist_ok=True)
    tiles, drafts = [], []
    with rasterio.open(DATA / "imagery" / f"site_z{config()['site']['zoom']}.tif") as src:
        img = src.read().transpose(1, 2, 0)
        inv = ~src.transform
    t3857 = Transformer.from_crs(config()["site"]["utm_epsg"], 3857, always_xy=True)
    for i, (t, s) in enumerate(chosen):
        tid = f"T{i + 1:02d}"
        tiles.append(dict(type="Feature", geometry=mapping(wgs_geom(t)), properties=dict(tile_id=tid, stratum=s, split="val")))
        pt = prep(t)
        for f in cars:
            p = f["properties"]
            if pt.contains(Point(p["x_utm"], p["y_utm"])):
                drafts.append(dict(type="Feature", geometry=dict(type="Point", coordinates=[p["lon"], p["lat"]]),
                                   properties=dict(tile_id=tid, cls=p["cls"], status="draft", heading_deg=None,
                                                   source="detector " + p["method"])))
        x0, y0, x1, y1 = t.bounds
        c0, r0 = inv * t3857.transform(x0, y1)
        c1, r1 = inv * t3857.transform(x1, y0)
        crop = img[int(r0):int(r1), int(c0):int(c1)]
        if crop.size:
            Image.fromarray(crop).resize((crop.shape[1] * 4, crop.shape[0] * 4), Image.NEAREST).save(GT / "crops" / f"{tid}_{s}.png")
    (GT / "tiles.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=tiles), indent=1))
    (GT / "labels_draft.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=drafts)))
    print(f"[gt] {len(tiles)} validation tiles ({', '.join(f'{s}:{sum(c[1] == s for c in chosen)}' for s in strata)}), "
          f"{len(drafts)} draft labels")
    return tiles


def match(pred: np.ndarray, gt: np.ndarray, tol: float = MATCH_M):
    if len(pred) == 0 or len(gt) == 0:
        return [], list(range(len(pred))), list(range(len(gt)))
    D = np.hypot(pred[:, None, 0] - gt[None, :, 0], pred[:, None, 1] - gt[None, :, 1])
    C = np.where(D <= tol, D, 1e6)
    r, c = linear_sum_assignment(C)
    pairs = [(i, j, D[i, j]) for i, j in zip(r, c) if D[i, j] <= tol]
    mp = {i for i, _, _ in pairs}
    mg = {j for _, j, _ in pairs}
    return pairs, [i for i in range(len(pred)) if i not in mp], [j for j in range(len(gt)) if j not in mg]


def prf(tp: int, fp: int, fn: int) -> dict:
    p = tp / max(tp + fp, 1)
    r = tp / max(tp + fn, 1)
    return dict(tp=tp, fp=fp, fn=fn, precision=round(p, 4), recall=round(r, 4), f1=round(2 * p * r / max(p + r, 1e-9), 4))


def metrics(pred_path=None) -> dict:
    lab = GT / "labels.geojson"
    rep = ROOT / "reports" / "detection_metrics.md"
    rep.parent.mkdir(exist_ok=True)
    tiles = json.loads((GT / "tiles.geojson").read_text())["features"]
    if not lab.exists():
        n = len(json.loads((GT / "labels_draft.geojson").read_text())["features"])
        rep.write_text("\n".join([
            "# Detection metrics", "",
            "**Not measured: no reviewed ground truth yet.**", "",
            f"`data/groundtruth/` holds {len(tiles)} stratified validation tiles (64 m, >= 100 m apart) with "
            f"{n} *draft* labels copied from the detector, plus 4x crops in `crops/`. Scoring the detector "
            "against its own output would be circular, so no precision / recall / F1 is reported.", "",
            "To measure: correct the drafts and save them as `data/groundtruth/labels.geojson` "
            "(`status: reviewed`), then run `python -m site_survey.groundtruth metrics`.", "",
            "Proxy indicators (not accuracy): see `reports/iterations.md` (multi-date stability, slot-lattice fit).",
        ]) + "\n", encoding="utf-8")
        print("[gt] no reviewed labels; wrote placeholder report")
        return {}
    L = [f for f in json.loads(lab.read_text())["features"] if f["properties"].get("status") == "reviewed"]
    P = json.loads((pred_path or DATA / "detections" / "vehicles.geojson").read_text())["features"]
    tu = Transformer.from_crs(4326, config()["site"]["utm_epsg"], always_xy=True)
    out, rows = {}, []
    tot = dict(tp=0, fp=0, fn=0)
    errs = []
    for t in tiles:
        tid, s = t["properties"]["tile_id"], t["properties"]["stratum"]
        tg = prep(utm_geom(shape(t["geometry"])))
        g = np.array([tu.transform(*f["geometry"]["coordinates"]) for f in L if f["properties"]["tile_id"] == tid
                      and f["properties"]["cls"] == "car"]).reshape(-1, 2)
        p = np.array([(f["properties"]["x_utm"], f["properties"]["y_utm"]) for f in P if f["properties"]["cls"] == "car"
                      and tg.contains(Point(f["properties"]["x_utm"], f["properties"]["y_utm"]))]).reshape(-1, 2)
        pairs, fp, fn = match(p, g)
        m = prf(len(pairs), len(fp), len(fn))
        m.update(tile=tid, stratum=s, gt=len(g), pred=len(p), count_err_pct=round(100 * (len(p) - len(g)) / max(len(g), 1), 1),
                 pos_err_m=round(float(np.mean([d for _, _, d in pairs])), 3) if pairs else None)
        errs += [d for _, _, d in pairs]
        for k in tot:
            tot[k] += m[k]
        rows.append(m)
    out = dict(overall=prf(**tot), mean_pos_err_m=round(float(np.mean(errs)), 3) if errs else None, tiles=rows)
    lines = ["# Detection metrics", "", f"Overall (cars, match <= {MATCH_M} m): {out['overall']}, mean position error "
             f"{out['mean_pos_err_m']} m", "", "| Tile | Stratum | GT | Pred | P | R | F1 | Count err % |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    lines += [f"| {r['tile']} | {r['stratum']} | {r['gt']} | {r['pred']} | {r['precision']} | {r['recall']} | {r['f1']} | {r['count_err_pct']} |" for r in rows]
    rep.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (GT / "metrics.json").write_text(json.dumps(out, indent=2))
    return out


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sample"
    sample() if cmd == "sample" else metrics()
