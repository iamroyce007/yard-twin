"""Infer parking zones, truck staging and the draft yard boundary from vehicle detections.

- DBSCAN on car points (UTM metres) -> dense clusters
- each cluster scored: count, density, heading concentration (parked yards are aligned)
- concave hull (+ small buffer) -> draft parking_zone polygon
- zones chained to the seed point (gap <= link_m) form the primary yard; others are reported
  as `other_site` candidates (e.g. a neighbouring plant) and are not merged automatically
- truck (large-vehicle) detections clustered separately -> OBL bay / staging candidates
- edge test: which sides of the search box the primary yard touches (drives box growth)

Usage: python -m site_survey.cluster
"""
from __future__ import annotations

import json
import math

import numpy as np
import shapely
from shapely.geometry import MultiPoint, Point, box, mapping, shape
from shapely.ops import unary_union
from shapely import transform as _shp_transform_xy
from sklearn.cluster import DBSCAN

from .common import DATA, config, from_utm, to_utm


def axial_stats(headings_deg: np.ndarray) -> tuple[float, float]:
    """Mean axial direction (0..180) and concentration R (0..1) of undirected headings."""
    a = np.radians(headings_deg) * 2
    c, s = np.cos(a).mean(), np.sin(a).mean()
    return (math.degrees(math.atan2(s, c)) / 2) % 180, float(math.hypot(c, s))


def _apply(t, g):
    return _shp_transform_xy(g, lambda xy: np.column_stack(t.transform(xy[:, 0], xy[:, 1])))


def utm_geom(g):
    return _apply(to_utm(), g)


def wgs_geom(g):
    return _apply(from_utm(), g)


class RoofSampler:
    """Fraction of a UTM polygon covered by the (dilated) roof mask written by detect.py."""

    def __init__(self, dilate_px: int = 12):
        import rasterio
        from pyproj import Transformer
        from scipy import ndimage as ndi
        p = DATA / "detections" / "roof_mask.tif"
        self.ok = p.exists()
        if not self.ok:
            return
        with rasterio.open(p) as src:
            self.m = ndi.binary_dilation(src.read(1).astype(bool), iterations=dilate_px)
            self.transform = src.transform
        self.t = Transformer.from_crs(config()["site"]["utm_epsg"], 3857, always_xy=True)

    def fraction(self, g_utm) -> float:
        if not self.ok:
            return 0.0
        from rasterio.features import geometry_mask
        g = _apply(self.t, g_utm)
        inside = geometry_mask([g], out_shape=self.m.shape, transform=self.transform, invert=True)
        n = inside.sum()
        return float((self.m & inside).sum() / n) if n else 0.0


def pavement_boundary(zones_utm, cfg):
    """Region-grow paved hardstand that touches the primary car zones.

    pavement = low saturation, mid brightness, not vegetation/water/roof; an opening removes
    narrow access roads so growth does not leak along them; result is limited to `reach_m` of a
    car zone, holes filled, vectorised and simplified (UTM)."""
    import rasterio
    from pyproj import Transformer
    from rasterio.features import rasterize, shapes
    from scipy import ndimage as ndi
    from shapely.geometry import shape as shp

    c = cfg["pavement"]
    z = config()["site"]["zoom"]
    with rasterio.open(DATA / "imagery" / f"site_z{z}.tif") as src:
        a = src.read().transpose(1, 2, 0).astype(np.float32)
        T = src.transform
    rp = DATA / "detections" / "roof_mask.tif"
    roof = rasterio.open(rp).read(1).astype(bool) if rp.exists() else np.zeros(a.shape[:2], bool)
    res = abs(T.a) * math.cos(math.radians(config()["site"]["seed_lat"]))   # ground metres per px
    L = ndi.gaussian_filter(a.mean(2), 2)
    S = ndi.gaussian_filter(a.max(2) - a.min(2), 2)
    R, G, B = (ndi.gaussian_filter(a[..., i], 2) for i in range(3))
    veg = (2 * G - R - B) > c["exg_max"]
    pave = (S < c["sat_max"]) & (L > c["L_min"]) & ~veg & ~roof
    to3857 = Transformer.from_crs(config()["site"]["utm_epsg"], 3857, always_xy=True)
    zm = rasterize(((_apply(to3857, g), 1) for g in zones_utm), out_shape=L.shape, transform=T).astype(bool)
    k = max(3, int(round(c["min_width_m"] / res)))
    m = ndi.binary_opening(pave | zm, structure=np.ones((k, k)))
    m = ndi.binary_closing(m, structure=np.ones((5, 5)))
    lab, _ = ndi.label(m)
    ids = np.unique(lab[zm])
    yard = np.isin(lab, ids[ids > 0]) | zm
    reach = ndi.distance_transform_edt(~zm) * res <= c["reach_m"]
    yard = ndi.binary_fill_holes(ndi.binary_opening(yard & reach, structure=np.ones((5, 5))))
    polys = [shp(g) for g, v in shapes(yard.astype(np.uint8), mask=yard, transform=T) if v == 1]
    from4326 = Transformer.from_crs(3857, config()["site"]["utm_epsg"], always_xy=True)
    polys = [_apply(from4326, p) for p in polys]
    polys = [p for p in polys if p.area >= c["min_part_m2"]]
    if not polys:
        return None
    b = unary_union(polys).buffer(1).buffer(-1)
    return shapely.simplify(b, c["simplify_m"])


def load_detections():
    fc = json.loads((DATA / "detections" / "vehicles.geojson").read_text())
    return fc, fc["features"]


def run() -> dict:
    cfg = config()["cluster"]
    site = config()["site"]
    fc, feats = load_detections()
    cars = [f for f in feats if f["properties"]["cls"] == "car"]
    trucks = [f for f in feats if f["properties"]["cls"] == "truck"]
    XY = np.array([[f["properties"]["x_utm"], f["properties"]["y_utm"]] for f in cars])
    H = np.array([f["properties"]["heading_deg"] for f in cars])
    labels = DBSCAN(eps=cfg["eps_m"], min_samples=cfg["min_samples"]).fit_predict(XY)

    search_box = utm_geom(box(fc["properties"]["bbox"]["west"], fc["properties"]["bbox"]["south"],
                              fc["properties"]["bbox"]["east"], fc["properties"]["bbox"]["north"]))
    seed = Point(*to_utm().transform(site["seed_lon"], site["seed_lat"]))

    roof = RoofSampler()
    zones = []
    for lab in sorted(set(labels) - {-1}):
        idx = np.where(labels == lab)[0]
        if len(idx) < cfg["min_zone_cars"]:
            continue
        pts = MultiPoint(XY[idx].tolist())
        hull = shapely.concave_hull(pts, ratio=cfg["hull_ratio"]).buffer(cfg["hull_buffer_m"])
        area = hull.area
        density = len(idx) / area
        mean_h, R = axial_stats(H[idx])
        # parked-yard test: dense + aligned; villages/roofs are sparse or random
        roof_frac = roof.fraction(hull)
        is_yard = (density >= cfg["min_density"] and R >= cfg["min_alignment"]
                   and roof_frac <= cfg["max_roof_overlap"])
        zones.append(dict(label=int(lab), n=len(idx), geom=hull, area=area, density=density,
                          heading=mean_h, alignment=R, roof_frac=roof_frac, is_yard=bool(is_yard)))

    yard_like = [z for z in zones if z["is_yard"]]
    # primary yard: zones chained to the seed (single-linkage over hull gaps)
    primary = set()
    if yard_like:
        start = min(range(len(yard_like)), key=lambda i: yard_like[i]["geom"].distance(seed))
        frontier = [start]
        primary.add(start)
        while frontier:
            i = frontier.pop()
            for j, z in enumerate(yard_like):
                if j not in primary and yard_like[i]["geom"].distance(z["geom"]) <= cfg["link_m"]:
                    primary.add(j)
                    frontier.append(j)
    for i, z in enumerate(yard_like):
        z["role"] = "primary" if i in primary else "other_site"
    for z in zones:
        z.setdefault("role", "rejected")

    prim = [z for z in zones if z["role"] == "primary"]
    # draft boundary: grow over contiguous pavement from the primary zones (falls back to a
    # morphological closing of the zone hulls if imagery-based growth fails)
    boundary = None
    if prim:
        try:
            boundary = pavement_boundary([z["geom"] for z in prim], cfg)
        except Exception as e:  # pragma: no cover
            print("[cluster] pavement growth failed, using hull closing:", e)
        if boundary is None or boundary.is_empty:
            u = unary_union([z["geom"] for z in prim])
            boundary = u.buffer(cfg["close_m"], join_style="mitre").buffer(-cfg["close_m"] + 2, join_style="mitre")
            boundary = shapely.simplify(boundary, 1.0)

    # trucks
    truck_info = []
    if trucks:
        TXY = np.array([[f["properties"]["x_utm"], f["properties"]["y_utm"]] for f in trucks])
        tl = DBSCAN(eps=cfg["truck_eps_m"], min_samples=cfg["truck_min_samples"]).fit_predict(TXY)
        for f, lab in zip(trucks, tl):
            p = Point(f["properties"]["x_utm"], f["properties"]["y_utm"])
            truck_info.append(dict(feature=f, cluster=int(lab),
                                   dist_to_yard_m=round(boundary.distance(p), 1) if boundary else None,
                                   in_yard=bool(boundary and boundary.buffer(30).contains(p))))

    # edge test (only the primary yard drives growth)
    touch = set()
    if prim:
        minx, miny, maxx, maxy = search_box.bounds
        m = cfg["edge_margin_m"]
        for z in prim:
            bx = z["geom"].bounds
            if bx[0] - minx < m: touch.add("west")
            if maxx - bx[2] < m: touch.add("east")
            if bx[1] - miny < m: touch.add("south")
            if maxy - bx[3] < m: touch.add("north")
    other_touch = set()
    for z in zones:
        if z["role"] == "other_site":
            bx = z["geom"].bounds
            minx, miny, maxx, maxy = search_box.bounds
            if maxx - bx[2] < cfg["edge_margin_m"]: other_touch.add("east")
            if bx[0] - minx < cfg["edge_margin_m"]: other_touch.add("west")
            if maxy - bx[3] < cfg["edge_margin_m"]: other_touch.add("north")
            if bx[1] - miny < cfg["edge_margin_m"]: other_touch.add("south")

    # write drafts
    out = DATA / "drafts"
    out.mkdir(exist_ok=True)
    zf = []
    for k, z in enumerate(sorted(zones, key=lambda z: (-z["n"]))):
        zf.append(dict(type="Feature", geometry=mapping(wgs_geom(z["geom"])), properties=dict(
            kind="parking_zone_candidate", role=z["role"], cluster=z["label"], cars=z["n"],
            area_m2=round(z["area"]), density_per_100m2=round(100 * z["density"], 2),
            row_heading_deg=round(z["heading"], 1), alignment=round(z["alignment"], 2),
            roof_overlap=round(z["roof_frac"], 2))))
    (out / "zones_draft.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=zf)))
    if boundary is not None:
        (out / "yard_boundary_draft.geojson").write_text(json.dumps(dict(
            type="FeatureCollection", features=[dict(type="Feature", geometry=mapping(wgs_geom(boundary)),
                                                     properties=dict(kind="yard_boundary", area_m2=round(boundary.area)))])))
    tf = [dict(type="Feature", geometry=dict(type="Point", coordinates=[t["feature"]["properties"]["lon"],
                                                                        t["feature"]["properties"]["lat"]]),
               properties=dict(kind="truck", cluster=t["cluster"], dist_to_yard_m=t["dist_to_yard_m"],
                               in_yard=t["in_yard"], length_m=t["feature"]["properties"]["length_m"],
                               heading_deg=t["feature"]["properties"]["heading_deg"],
                               confidence=t["feature"]["properties"]["confidence"])) for t in truck_info]
    (out / "trucks_draft.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=tf)))

    summary = dict(
        dbscan_clusters=int(len(set(labels)) - (1 if -1 in labels else 0)),
        car_points=len(cars), noise_points=int((labels == -1).sum()),
        zones_primary=len(prim), zones_other_site=sum(z["role"] == "other_site" for z in zones),
        zones_rejected=sum(z["role"] == "rejected" for z in zones),
        cars_in_primary_zones=int(sum(z["n"] for z in prim)),
        primary_zone_area_m2=round(sum(z["area"] for z in prim)),
        yard_boundary_area_m2=round(boundary.area) if boundary is not None else 0,
        cars_in_other_sites=int(sum(z["n"] for z in zones if z["role"] == "other_site")),
        trucks_detected=len(trucks), trucks_in_or_near_yard=sum(t["in_yard"] for t in truck_info),
        primary_touches_edge=sorted(touch), other_site_touches_edge=sorted(other_touch),
    )
    (out / "cluster_summary.json").write_text(json.dumps(summary, indent=2))
    print("[cluster]", json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    run()
