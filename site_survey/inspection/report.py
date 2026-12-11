"""docs/IMAGERY_INSPECTION.md from data/inspection/findings.json, plus the source table (add-on 1.1)
with alignment offsets against OSM.

  python -m site_survey.inspection.report          (runs trucks -> sentinel2 -> findings if missing)
"""
from __future__ import annotations

import json

import numpy as np

from twin.geo import DATA, ROOT

OUT = DATA / "inspection"


def osm_offset() -> dict:
    """Shift of OSM building footprints vs the Esri reference roof mask (phase correlation, metres).
    Positive dx = OSM is east of the imagery."""
    import rasterio
    from rasterio.features import rasterize
    from shapely.geometry import shape
    from pyproj import Transformer
    from shapely.ops import transform
    from skimage.registration import phase_cross_correlation
    mp = DATA / "detections" / "roof_mask.tif"
    bp = DATA / "osm" / "buildings.geojson"
    if not (mp.exists() and bp.exists()):
        return {}
    with rasterio.open(mp) as s:
        m = s.read(1).astype(float)
        t = Transformer.from_crs(4326, s.crs, always_xy=True).transform
        shapes = [transform(t, shape(f["geometry"])) for f in json.loads(bp.read_text())["features"]]
        o = rasterize([(g, 1) for g in shapes if not g.is_empty], out_shape=m.shape, transform=s.transform).astype(float)
        res = abs(s.transform.a)
    if o.sum() < 100 or m.sum() < 100:
        return {}
    shift, err, _ = phase_cross_correlation(m, o, upsample_factor=10)
    # shift = (rows, cols) to move OSM onto the mask; ground metres at this latitude
    k = res * np.cos(np.radians(12.83))
    return dict(dx_m=round(float(-shift[1] * k), 2), dy_m=round(float(shift[0] * k), 2),
                magnitude_m=round(float(np.hypot(*shift) * k), 2), method="phase correlation of OSM buildings vs Esri roof mask")


def sources_table(osm) -> list[dict]:
    md = json.loads((DATA / "detections" / "multidate" / "summary.json").read_text())
    s2 = json.loads((OUT / "sentinel2.json").read_text()) if (OUT / "sentinel2.json").exists() else {}
    base = osm.get("magnitude_m")
    rows = []
    for v in sorted(md["versions"], key=lambda v: v["capture_date"]):
        r = (v.get("registration") or {})
        rows.append(dict(source=f"Esri {'World Imagery' if v['version'] == md['reference'] else 'Wayback v' + str(v['version'])}",
                         date=v["capture_date"], provider=v.get("provider"), res=f"0.58 m served ({v.get('src_res_m')} m native)",
                         offset=(f"{base:.1f} m vs OSM" if v["version"] == md["reference"] and base is not None else
                                 f"{r.get('shift_m', 0):.1f} m vs ref (residual {r.get('residual_m', 0):.1f} m)"),
                         unique=f"{v['cars_in_zones']:,} cars in zones" + ("; emptiest, painted lines" if v["version"] == md.get("emptiest") else ""),
                         terms="Esri terms: internal use, view/analyse, no redistribution"))
    if s2:
        d = [r["date"] for r in s2.get("rows", [])]
        rows.append(dict(source="Sentinel-2 L2A (Earth Search, AWS)", date=f"{d[0]} … {d[-1]} ({len(d)} scenes)" if d else "-",
                         provider="ESA Copernicus", res="10 m", offset="< 1 px (10 m) by product spec, not measured",
                         unique="frequent revisits; coarse change; cannot count cars (R² "
                                f"{s2.get('calibration', {}).get('r2', 'n/a')})", terms="Copernicus open licence, attribution"))
    rows += [dict(source="OpenStreetMap (Overpass)", date="current", provider="OSM contributors", res="vector",
                  offset="reference for alignment", unique="roads, named gates ('Daimler Gate No. …'), buildings", terms="ODbL, attribution"),
             dict(source="Copernicus GLO-30 DEM", date="2011–2015", provider="DLR/Airbus", res="30 m", offset="-",
                  unique="terrain (DSM incl. roofs/trees)", terms="free, attribution"),
             dict(source="Google Maps / Earth satellite", date="-", provider="Google", res="-", offset="-",
                  unique="NOT INSPECTED: google.com refused in this session's browser; no API key", terms="view only / Map Tiles API with key"),
             dict(source="Bing Maps Aerial", date="-", provider="Microsoft", res="-", offset="-",
                  unique="NOT INSPECTED: bing.com refused in this session's browser; no API key", terms="view only / API with key"),
             dict(source="Google Street View", date="-", provider="Google", res="-", offset="-",
                  unique="NOT INSPECTED (as Google Maps)", terms="view only")]
    return rows


def write():
    f = json.loads((OUT / "findings.json").read_text())
    osm = osm_offset()
    rows = sources_table(osm)
    names = {1: "Yard boundary", 2: "Gates", 3: "Parking zones", 4: "Lanes and aisles", 5: "OBL loading area",
             6: "Truck flow", 7: "Inspection / Stop 1 / VDS", 8: "Obstructions", 9: "Changes over time", 10: "Unknowns"}
    L = ["# Imagery inspection", "",
         "Generated by `python -m site_survey.inspection.report`. Each finding gives a confidence (high / medium / low), the "
         "sources that support it, and a side-by-side crop. Crop panels: Esri 2025-08-24 (reference), Wayback 2023, 2022 "
         "(emptiest yard), 2020, Sentinel-2 at 10 m (enlarged for display only), and the reference dimmed with annotations, "
         "OSM roads and long-vehicle detections from every date.", "",
         "**Limits of this inspection.** Google Maps/Earth, Bing and Street View were **not** inspected: their sites are blocked in "
         "this session's browser and no API keys were given. Nothing from them was downloaded or traced. Every other source is "
         "used within its terms. At 0.58 m GSD, fences, poles, painted arrows, ramps and car fronts are below resolution.", "",
         "## Sources (1.1)", "",
         "| Source | Capture | Provider | Resolution | Alignment | What it adds | Terms |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r['source']} | {r['date']} | {r['provider']} | {r['res']} | {r['offset']} | {r['unique']} | {r['terms']} |")
    if osm:
        L += ["", f"OSM vs Esri reference: dx {osm['dx_m']} m, dy {osm['dy_m']} m ({osm['method']})."]
    L += ["", "## Findings (1.2)", ""]
    for x in f["findings"]:
        L += [f"### {x['item']}. {names[x['item']]}: confidence **{x['confidence']}**", "", x["text"], "",
              f"Sources: {', '.join(x['sources'])}."]
        if x.get("question"):
            L += ["", f"**Question for you:** {x['question']}"]
        if x.get("crop"):
            L += ["", f"![{names[x['item']]}](../{x['crop']})"]
        L.append("")
    L += ["## Annotation updates (1.3)", "",
          "`data/yard_annotations.geojson` now carries `source` and `confidence` on every feature, never on ones you edited. "
          "A backup is kept in data/annotations_history/. Recurring long-vehicle positions were added as `truck_staging` "
          "features. The annotation editor (port 8010) shows low-confidence features in magenta (dashed, or ringed for "
          "points), and lanes of unknown direction dotted.", "",
          f"Changes: {json.loads((OUT / 'annotation_updates.json').read_text())}", "",
          "## Checkpoint 1", "", "Please correct the draft (gates, bays, truck staging, lane directions, zone types) in the editor, or answer "
          "the questions above. Routing (section 2) is built on these answers."]
    (ROOT / "docs" / "IMAGERY_INSPECTION.md").write_text("\n".join(L), encoding="utf-8")
    return osm


if __name__ == "__main__":
    import shutil
    import time
    h = DATA / "annotations_history"
    h.mkdir(exist_ok=True)
    shutil.copy(DATA / "yard_annotations.geojson", h / f"yard_annotations_{time.strftime('%Y%m%d_%H%M%S')}_pre_inspection.geojson")
    if not (OUT / "trucks_multidate.geojson").exists():
        from . import trucks
        trucks.run()
    if not (OUT / "sentinel2.json").exists():
        from . import sentinel2
        sentinel2.run()
    from . import findings
    findings.run()
    print(json.dumps(write(), indent=1))
