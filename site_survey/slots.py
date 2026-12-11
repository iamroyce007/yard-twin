"""Infer row direction, slot pitch and a draft slot grid for each parking zone.

Per zone (UTM metres):
1. lattice orientation from image gradients (4-theta averaging -> direction mod 90 deg)
2. along-row axis = the axis where car positions repeat at a slot-width period (2.2-3.2 m);
   pitch = that period
3. row centrelines = peaks of the car-position histogram across rows
4. slots laid out along each row at `pitch`, depth = slot length, clipped to zone / boundary,
   minus obstructions
5. slot type drafted from pitch (car length is not measurable at z18) and flagged for review

Usage: python -m site_survey.slots   (writes data/drafts/slots_draft.geojson)
Also used by the annotator server to regenerate one zone's grid after it is edited.
"""
from __future__ import annotations

import json
import math

import numpy as np
from scipy import ndimage as ndi
from scipy.signal import find_peaks
from shapely.geometry import LineString, Point, Polygon, mapping, shape
from shapely.prepared import prep

from .cluster import _apply, utm_geom, wgs_geom
from .common import DATA, config, to_utm

_IMG = {}


def _imagery():
    if "a" not in _IMG:
        import rasterio
        from pyproj import Transformer
        z = config()["site"]["zoom"]
        with rasterio.open(DATA / "imagery" / f"site_z{z}.tif") as src:
            _IMG["L"] = src.read().astype(np.float32).mean(0)
            _IMG["T"] = src.transform
        _IMG["to3857"] = Transformer.from_crs(config()["site"]["utm_epsg"], 3857, always_xy=True)
        _IMG["a"] = True
    return _IMG


def lattice_orientation(zone_utm) -> tuple[float, float]:
    """Dominant grid direction (degrees, math convention in UTM: 0 = east, CCW) mod 90, and strength."""
    from rasterio.features import geometry_mask
    im = _imagery()
    g = _apply(im["to3857"], zone_utm)
    inv = ~im["T"]
    minx, miny, maxx, maxy = g.bounds
    c0, r0 = inv * (minx, maxy)
    c1, r1 = inv * (maxx, miny)
    c0, r0 = max(int(c0) - 2, 0), max(int(r0) - 2, 0)
    c1, r1 = int(c1) + 3, int(r1) + 3
    L = im["L"][r0:r1, c0:c1]
    if L.size < 100:
        return 0.0, 0.0
    from rasterio.transform import Affine
    T = im["T"] * Affine.translation(c0, r0)
    m = geometry_mask([g], out_shape=L.shape, transform=T, invert=True)
    Ls = ndi.gaussian_filter(L, 0.8)
    gx, gy = ndi.sobel(Ls, 1), ndi.sobel(Ls, 0)
    mag = np.hypot(gx, gy)[m]
    # pixel y is down; convert gradient angle to math convention (y up)
    ang = np.arctan2(-gy[m], gx[m])
    c, s = (mag * np.cos(4 * ang)).sum(), (mag * np.sin(4 * ang)).sum()
    theta = (math.degrees(math.atan2(s, c)) / 4) % 90
    strength = float(math.hypot(c, s) / max(mag.sum(), 1e-6))
    return theta, strength


def periodicity(proj: np.ndarray, lo: float, hi: float, bin_m: float = 0.1) -> tuple[float, float]:
    """Return (best period in [lo,hi], normalised spectral power) of 1-D point positions."""
    if len(proj) < 10:
        return float("nan"), 0.0
    periods = np.arange(lo, hi + 1e-9, 0.02)
    # Rayleigh-style test: |mean exp(2 pi i x / P)|
    powers = np.array([abs(np.exp(2j * np.pi * proj / P).mean()) for P in periods])
    k = int(np.argmax(powers))
    return float(periods[k]), float(powers[k])


def zone_grid(zone_utm, car_xy: np.ndarray, cfg_slots: dict, obstacles_utm=None, boundary_utm=None,
              zone_id: str = "Z", force_type: str | None = None,
              _synthetic: bool = False) -> tuple[list[dict], dict]:
    """Generate slot polygons for one zone. Returns (slots, zone_info)."""
    sizes = cfg_slots["sizes_m"]
    theta, strength = lattice_orientation(zone_utm)
    pz = prep(zone_utm.buffer(1.0))
    inside = np.array([pz.contains(Point(x, y)) for x, y in car_xy]) if len(car_xy) else np.zeros(0, bool)
    pts = car_xy[inside] if len(car_xy) else car_xy
    # across-row axis = the one whose position histogram is most "gappy" (aisles = empty bands);
    # testing pitch on both axes is unreliable: nose-to-tail rows (5 m) have a 2.5 m harmonic.
    def gappiness(axis_deg):
        if len(pts) < 10:
            return 0.0
        t = math.radians(axis_deg)
        p = pts @ np.array([math.cos(t), math.sin(t)])
        h, _ = np.histogram(p, np.arange(p.min() - 1, p.max() + 1.5, 0.5))
        hs = ndi.gaussian_filter1d(h.astype(float), 1.0)
        return float(hs.std() / max(hs.mean(), 1e-6))

    g0, g1 = gappiness(theta), gappiness(theta + 90)
    across = theta if g0 >= g1 else theta + 90          # direction of the v axis
    row_dir = (across - 90) % 180                        # rows run perpendicular to it
    t = math.radians(row_dir)
    pitch, pitch_power = periodicity(pts @ np.array([math.cos(t), math.sin(t)]) if len(pts) else np.zeros(0),
                                     *cfg_slots["pitch_range_m"])
    if not (pitch_power >= cfg_slots["min_pitch_power"] and np.isfinite(pitch)):
        pitch = cfg_slots["default_pitch_m"]
        pitch_source = "default"
    else:
        pitch_source = "measured"

    # slot type from pitch (draft); dimensions follow config sizes
    if force_type and force_type in sizes:
        stype = force_type
    elif pitch >= cfg_slots["pitch_suv_min_m"]:
        stype = "SUV"
    elif pitch <= cfg_slots["pitch_hatch_max_m"]:
        stype = "HATCHBACK"
    else:
        stype = "SEDAN"
    sw, sl = sizes[stype]
    step = max(pitch, sw)   # never overlap slots

    t = math.radians(row_dir)
    u = np.array([math.cos(t), math.sin(t)])        # along row
    v = np.array([-math.sin(t), math.cos(t)])       # across rows (car length axis)

    # rows: peaks in histogram of v-projection
    rows = []
    if len(pts) >= 5:
        pv = pts @ v
        lo, hi = pv.min() - 3, pv.max() + 3
        bins = np.arange(lo, hi + 0.5, 0.5)
        h, _ = np.histogram(pv, bins)
        hs = ndi.gaussian_filter1d(h.astype(float), 2.0)
        pk, _ = find_peaks(hs, distance=max(1, int(cfg_slots["min_row_sep_m"] / 0.5)),
                           height=0.25 * hs.max(), prominence=0.1 * hs.max())
        rows = [(bins[i] + 0.25) for i in pk]
    synthetic = False
    if _synthetic or len(pts) < max(cfg_slots["synthetic_min_cars"], cfg_slots["synthetic_min_density"] * zone_utm.area):
        rows = []
    if len(rows) == 0:
        # no detected rows (empty or masked area): lay out double rows + aisle across the zone.
        # orientation: lattice candidate closest to the zone's long axis is the row direction
        mrr = zone_utm.minimum_rotated_rectangle
        cs = list(mrr.exterior.coords)
        e1 = np.subtract(cs[1], cs[0]); e2 = np.subtract(cs[2], cs[1])
        long_ax = e1 if np.hypot(*e1) >= np.hypot(*e2) else e2
        long_deg = math.degrees(math.atan2(long_ax[1], long_ax[0])) % 180
        cands = [theta % 180, (theta + 90) % 180] if strength > 0.05 else [long_deg]
        row_dir = min(cands, key=lambda c: min(abs(c - long_deg), 180 - abs(c - long_deg)))
        t = math.radians(row_dir)
        u = np.array([math.cos(t), math.sin(t)])
        v = np.array([-math.sin(t), math.cos(t)])
        pv = np.array(zone_utm.exterior.coords) @ v
        module = 2 * sl + cfg_slots["synthetic_aisle_m"]
        o = pv.min() + cfg_slots["synthetic_aisle_m"] / 2
        while o + sl <= pv.max():
            rows.append(o + sl / 2)
            if o + 2 * sl <= pv.max():
                rows.append(o + 1.5 * sl)
            o += module
        pts = np.zeros((0, 2))
        pu_all = np.zeros(0)
        pitch, pitch_source, synthetic = max(cfg_slots["default_pitch_m"], sw), "synthetic", True
        step = max(pitch, sw)
    zone_rows = []
    slots = []
    pzone = prep(zone_utm.buffer(cfg_slots["clip_tol_m"]))
    pbound = prep(boundary_utm) if boundary_utm is not None else None
    pobs = prep(obstacles_utm) if obstacles_utm is not None and not obstacles_utm.is_empty else None
    pu_all = pts @ u if len(pts) else np.zeros(0)
    n = 0
    for r_i, rv in enumerate(rows):
        if synthetic:
            pz_u = np.array(zone_utm.exterior.coords) @ u
            pu = np.array([pz_u.min() + step / 2, pz_u.max() - step / 2])
        else:
            band = np.abs(pts @ v - rv) <= sl / 2
            if band.sum() < 3:
                continue
            pu = pu_all[band]
        a0, a1 = pu.min() - step / 2, pu.max() + step / 2
        # extend the row across the zone polygon (empty slots are slots too)
        line_pts = [rv * v + s * u for s in np.arange(a0 - 200, a1 + 200, step)]
        cand = [s for s, p in zip(np.arange(a0 - 200, a1 + 200, step), line_pts) if pzone.contains(Point(*p))]
        if not cand:
            continue
        # snap the phase to the observed cars
        phase = (np.angle(np.exp(2j * np.pi * pu / step).mean()) / (2 * np.pi)) * step
        k0 = math.floor((min(cand) - phase) / step)
        k1 = math.ceil((max(cand) - phase) / step)
        row_slots = 0
        for k in range(k0, k1 + 1):
            s = phase + k * step
            c = s * u + rv * v
            hw, hl = sw / 2, sl / 2
            poly = Polygon([tuple(c + a * hw * u + b * hl * v) for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
            if not pzone.contains(poly.centroid) or not zone_utm.buffer(cfg_slots["clip_tol_m"]).contains(poly):
                continue
            if pbound is not None and not pbound.contains(poly.centroid):
                continue
            if pobs is not None and pobs.intersects(poly):
                continue
            n += 1
            row_slots += 1
            slots.append(dict(geom=poly, slot_id=f"{zone_id}-R{r_i + 1:02d}-{row_slots:03d}", zone_id=zone_id,
                              row=f"{zone_id}-R{r_i + 1:02d}", slot_type=stype, review=True,
                              type_source=f"pitch:{pitch:.2f}m" if pitch_source == "measured" else pitch_source))
        if row_slots:
            us = [sl_["geom"].centroid.coords[0] for sl_ in slots[-row_slots:]]
            uu = [np.dot(c, u) for c in us]
            zone_rows.append(dict(row=f"{zone_id}-R{r_i + 1:02d}", offset_m=float(rv), slots=row_slots,
                                  u0=float(min(uu)), u1=float(max(uu))))
    # aisles = gaps between consecutive rows wide enough to drive (lanes come from these)
    aisles = []
    zr = sorted(zone_rows, key=lambda r: r["offset_m"])
    for a_, b_ in zip(zr, zr[1:]):
        gap = (b_["offset_m"] - a_["offset_m"]) - sl
        if gap >= cfg_slots["min_aisle_m"]:
            mid = (a_["offset_m"] + b_["offset_m"]) / 2
            u0 = min(a_["u0"], b_["u0"]) - sw / 2 - cfg_slots["aisle_overhang_m"]
            u1 = max(a_["u1"], b_["u1"]) + sw / 2 + cfg_slots["aisle_overhang_m"]
            ln = LineString([tuple(mid * v + u0 * u), tuple(mid * v + u1 * u)])
            aisles.append(dict(geom=ln, zone_id=zone_id, width_m=round(gap, 1),
                               between=[a_["row"], b_["row"]]))
    # a lane along each outermost row face as well (cars must exit the end rows)
    for r_, sign in ((zr[0], -1), (zr[-1], 1)) if zr else ():
        off = r_["offset_m"] + sign * (sl / 2 + cfg_slots["min_aisle_m"] / 2 + 0.5)
        ln = LineString([tuple(off * v + (r_["u0"] - sw / 2 - cfg_slots["aisle_overhang_m"]) * u),
                         tuple(off * v + (r_["u1"] + sw / 2 + cfg_slots["aisle_overhang_m"]) * u)])
        if boundary_utm is None or boundary_utm.buffer(2).contains(ln.centroid):
            aisles.append(dict(geom=ln, zone_id=zone_id, width_m=None, between=[r_["row"], "edge"]))
    if n == 0 and not synthetic:
        return zone_grid(zone_utm, car_xy, cfg_slots, obstacles_utm, boundary_utm, zone_id, force_type, _synthetic=True)
    info = dict(zone_id=zone_id, row_heading_math_deg=round(row_dir, 1),
                row_bearing_deg=round((90 - row_dir) % 180, 1), lattice_strength=round(strength, 3),
                pitch_m=round(float(pitch), 2), pitch_source=pitch_source, synthetic=synthetic, pitch_power=round(pitch_power, 3),
                axis_gappiness=[round(g0, 2), round(g1, 2)],
                slot_type_draft=stype, rows=len(zone_rows), slots=n, aisles=len(aisles))
    info["_aisles"] = aisles
    return slots, info


def obstacles_utm():
    """Roof mask (imagery) + OSM buildings as one UTM geometry."""
    import rasterio
    from pyproj import Transformer
    from rasterio.features import shapes
    from shapely.ops import unary_union
    polys = []
    p = DATA / "detections" / "roof_mask.tif"
    if p.exists():
        with rasterio.open(p) as src:
            m = src.read(1)
            t = Transformer.from_crs(3857, config()["site"]["utm_epsg"], always_xy=True)
            for g, val in shapes(m, mask=m.astype(bool), transform=src.transform):
                polys.append(_apply(t, shape(g)))
    ob = DATA / "osm" / "buildings.geojson"
    if ob.exists():
        for f in json.loads(ob.read_text())["features"]:
            if f["geometry"]["type"] == "Polygon":
                polys.append(utm_geom(shape(f["geometry"])))
    u = unary_union(polys) if polys else Polygon()
    # corrections: areas the roof mask got wrong (e.g. packed white cars)
    cp = DATA / "corrections.geojson"
    if cp.exists():
        clear = [utm_geom(shape(f["geometry"])) for f in json.loads(cp.read_text())["features"]
                 if f["properties"]["kind"] == "clear_area"]
        if clear:
            u = u.difference(unary_union(clear).buffer(1.0))
    return u


def car_points_utm() -> np.ndarray:
    fc = json.loads((DATA / "detections" / "vehicles.geojson").read_text())
    return np.array([[f["properties"]["x_utm"], f["properties"]["y_utm"]] for f in fc["features"]
                     if f["properties"]["cls"] == "car"])


def run():
    cfg = config()["slots"]
    zones = json.loads((DATA / "drafts" / "zones_draft.geojson").read_text())["features"]
    bpath = DATA / "drafts" / "yard_boundary_draft.geojson"
    boundary = utm_geom(shape(json.loads(bpath.read_text())["features"][0]["geometry"])) if bpath.exists() else None
    obs = obstacles_utm()
    if boundary is not None:
        obs = obs.intersection(boundary.buffer(30))
    xy = car_points_utm()
    feats, infos, aisle_feats = [], [], []
    prim = [z for z in zones if z["properties"]["role"] == "primary"]
    for i, z in enumerate(prim):
        zid = f"Z{i + 1:02d}"
        z["properties"]["zone_id"] = zid
        slots, info = zone_grid(utm_geom(shape(z["geometry"])), xy, cfg, obs, boundary, zid)
        aisles = info.pop("_aisles")
        infos.append(info)
        z["properties"].update(info)
        for k, a in enumerate(aisles):
            aisle_feats.append(dict(type="Feature", geometry=mapping(wgs_geom(a["geom"])), properties=dict(
                kind="lane", lane_id=f"{zid}-A{k + 1:02d}", direction="two_way",
                speed_kmh=config()["lanes"]["aisle_speed_kmh"], width_m=a["width_m"],
                between=a["between"], source="draft:row-gap")))
        for s in slots:
            g = s.pop("geom")
            feats.append(dict(type="Feature", geometry=mapping(wgs_geom(g)), properties=dict(kind="slot", **s)))
    (DATA / "drafts" / "slots_draft.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=feats)))
    (DATA / "drafts" / "aisles_draft.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=aisle_feats)))
    (DATA / "drafts" / "zones_draft.geojson").write_text(json.dumps(dict(type="FeatureCollection", features=zones)))
    (DATA / "drafts" / "obstructions_draft.geojson").write_text(json.dumps(dict(
        type="FeatureCollection",
        features=[dict(type="Feature", geometry=mapping(wgs_geom(g)), properties=dict(kind="obstruction",
                                                                                       obstruction_type="building/roof (imagery)"))
                  for g in (getattr(obs, "geoms", [obs]) if not obs.is_empty else [])
                  if g.area >= 30])))
    from collections import Counter
    tot = Counter(f["properties"]["slot_type"] for f in feats)
    print(f"[slots] {len(feats)} draft slots in {len(prim)} zones; by type {dict(tot)}")
    for i in infos:
        print("   ", i)
    return infos


if __name__ == "__main__":
    run()
