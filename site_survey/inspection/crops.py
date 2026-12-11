"""Side-by-side crops of one area from several sources, for the inspection report.

Panels: Esri 2025-08-24 (reference), Wayback 2023-05-19, Wayback 2022-03-22 (emptiest yard: painted
lines), Wayback 2020-05-23, Sentinel-2 10 m (nearest date; enlarged for display only), and the
reference image dimmed with OSM + current annotations + long-vehicle detections overlaid.
Each Wayback panel title carries its registration residual against the reference.
"""
from __future__ import annotations

import json

import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.windows import from_bounds
from shapely.geometry import box, shape

from twin.geo import DATA

WB = DATA / "imagery" / "wayback"
OUT = DATA / "inspection" / "crops"
PANELS = [(8, "Esri 2025-08-24 (ref)"), (5, "Wayback 2023-05-19"), (4, "Wayback 2022-03-22 (emptiest)"), (3, "Wayback 2020-05-23")]
KIND_COL = {"yard_boundary": "#ffcc00", "parking_zone": "#ffffff", "lane": "#7fd3ff", "obstruction": "#ff5050",
            "obl_bay": "#ff9f1a", "entry_gate": "#00ff88", "exit_gate": "#ff00aa", "stop_1": "#00ffff",
            "inspection_point": "#00ffff", "truck_staging": "#ffa0ff"}


def _read(tif, bbox_ll):
    with rasterio.open(tif) as s:
        b = Transformer.from_crs(4326, s.crs, always_xy=True).transform_bounds(*bbox_ll)
        w = from_bounds(*b, s.transform)
        a = s.read([1, 2, 3], window=w, boundless=True, fill_value=0)
        return a.transpose(1, 2, 0), s.crs, s.window_transform(w)


def _residuals():
    s = json.loads((DATA / "detections" / "multidate" / "summary.json").read_text())
    return {v["version"]: (v.get("registration") or {}).get("residual_m", 0.0) for v in s["versions"]}


def _s2(ref="2025-08-24"):
    from datetime import date
    p = sorted((DATA / "inspection" / "s2").glob("*_visual.tif"))
    if not p:
        return None, None
    r = date.fromisoformat(ref)
    best = min(p, key=lambda q: abs((date.fromisoformat(q.name[:10]) - r).days))
    return best, best.name[:10]


def make(name: str, bbox_ll, title: str, extra_points=None, annotations=True, s2=True) -> str:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    res = _residuals()
    panels = []
    for k, lab in PANELS:
        tif = next(WB.glob(f"v{k}_*_z18.tif"), None)
        if tif is not None:
            img, _, _ = _read(tif, bbox_ll)
            panels.append((img, lab + (f"\nresidual {res.get(k, 0):.1f} m" if k != 8 else "")))
    if s2:
        sp, sd = _s2()
        if sp is not None:
            img, _, _ = _read(sp, bbox_ll)
            panels.append((img, f"Sentinel-2 {sd} (10 m)"))
    ref = panels[0][0]
    n = len(panels) + (1 if annotations else 0)
    fig, axes = plt.subplots(1, n, figsize=(3.3 * n, 3.6), dpi=110)
    ext = (bbox_ll[0], bbox_ll[2], bbox_ll[1], bbox_ll[3])
    for ax, (img, lab) in zip(axes, panels):
        ax.imshow(img, extent=ext, interpolation="nearest" if "Sentinel" in lab else "bilinear")
        ax.set_title(lab, fontsize=8)
    if annotations:
        ax = axes[-1]
        ax.imshow((ref * 0.45).astype(np.uint8), extent=ext)
        ann = json.loads((DATA / "yard_annotations.geojson").read_text())
        bb = box(*bbox_ll)
        for f in ann["features"]:
            k = f["properties"]["kind"]
            if k == "slot" or k not in KIND_COL:
                continue
            g = shape(f["geometry"])
            if not g.intersects(bb):
                continue
            _draw(ax, g, KIND_COL[k], lw=0.6 if k == "lane" else 1.2)
        osm = DATA / "osm" / "highways.geojson"
        if osm.exists():
            for f in json.loads(osm.read_text())["features"]:
                g = shape(f["geometry"])
                if g.intersects(bb):
                    _draw(ax, g, "#aaaaaa", lw=0.8, ls="--")
        tp = DATA / "inspection" / "trucks_multidate.geojson"
        if tp.exists():
            for f in json.loads(tp.read_text())["features"]:
                g = shape(f["geometry"])
                if g.intersects(bb):
                    _draw(ax, g, "#ff9f1a" if f["properties"]["carrier_like"] else "#ffe08a", lw=1.0)
        for (x, y, lab) in extra_points or []:
            ax.plot(x, y, "o", ms=6, mfc="none", mec="#00ff88")
            ax.annotate(lab, (x, y), color="#00ff88", fontsize=7, xytext=(4, 4), textcoords="offset points")
        ax.set_title("ref dimmed + annotations,\nOSM roads (dashed), long vehicles all dates", fontsize=8)
        ax.set_xlim(ext[0], ext[1])
        ax.set_ylim(ext[2], ext[3])
    for ax in axes:
        ax.set_xticks([])
        ax.set_yticks([])
    fig.suptitle(title, fontsize=10)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"{name}.jpg"
    fig.savefig(p, dpi=110)
    plt.close(fig)
    return str(p.relative_to(DATA.parent)).replace("\\", "/")


def _draw(ax, g, col, lw=1.0, ls="-"):
    gs = getattr(g, "geoms", [g])
    for p in gs:
        if p.geom_type == "Polygon":
            x, y = p.exterior.xy
            ax.plot(x, y, color=col, lw=lw, ls=ls)
        elif p.geom_type == "LineString":
            x, y = p.xy
            ax.plot(x, y, color=col, lw=lw, ls=ls)
        elif p.geom_type == "Point":
            ax.plot(p.x, p.y, "o", ms=5, color=col)


def bbox_around(lon, lat, half_m: float):
    dlat = half_m / 111320
    dlon = half_m / (111320 * np.cos(np.radians(lat)))
    return (lon - dlon, lat - dlat, lon + dlon, lat + dlat)
