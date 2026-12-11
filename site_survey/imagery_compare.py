"""Compare free imagery sources/zooms over the same yard test tiles (spec 1.1).

For each source and zoom N: is the tile real (not a placeholder)? GSD; sharpness = variance of the
Laplacian, edge density (Canny), high-frequency FFT energy share. "Native or upsampled": build the
zoom-N area from zoom N+1 tiles, downsample 2x and compare the high-frequency energy of N+1 with that
of N upsampled 2x. If N+1 holds no more high-frequency energy than an upsampled N (ratio < 1.15), N+1
adds no detail.

Sources: Esri World Imagery (live), Esri Wayback (every distinct version, z17-z21).
Other free sub-metre sources considered are listed in docs/IMAGERY.md (none usable without a key
or with terms that allow this use).

Output: data/qa/imagery_compare.json, data/qa/imagery_crops.jpg
Usage: python -m site_survey.imagery_compare
"""
from __future__ import annotations

import io
import json

import cv2
import numpy as np
from PIL import Image, ImageDraw

from . import tiles as esri
from .common import DATA, TILE, ground_res_m, lonlat_to_global_px
from .wayback import TEST_PTS, WB, is_blank, tile as wb_tile

LAT = 12.8315


def metrics(a: np.ndarray) -> dict:
    g = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY).astype(np.float32)
    lap = cv2.Laplacian(g, cv2.CV_32F).var()
    edges = cv2.Canny(g.astype(np.uint8), 50, 150).mean() / 255
    F = np.abs(np.fft.fftshift(np.fft.fft2(g - g.mean()))) ** 2
    h, w = g.shape
    yy, xx = np.mgrid[-h // 2:h - h // 2, -w // 2:w - w // 2]
    r = np.hypot(yy / (h / 2), xx / (w / 2))
    hf = F[r > 0.5].sum() / max(F.sum(), 1e-9)
    return dict(lap_var=round(float(lap), 1), edge_density=round(float(edges), 4), hf_energy=round(float(hf), 5))


def area(get, z: int, lon: float, lat: float, n: int = 2) -> np.ndarray | None:
    """n x n tiles at zoom z whose top-left tile contains the point."""
    x0, y0 = (int(v // TILE) for v in lonlat_to_global_px(lon, lat, z))
    rows = []
    for dy in range(n):
        row = []
        for dx in range(n):
            b = get(z, x0 + dx, y0 + dy)
            if b is None:
                return None
            row.append(np.asarray(Image.open(io.BytesIO(b)).convert("RGB")))
        rows.append(np.hstack(row))
    return np.vstack(rows)


def esri_get(z, x, y):
    p = esri.fetch_tile(z, x, y, 0.05)
    return p.read_bytes() if p is not None else None


def wb_get(rid):
    def g(z, x, y):
        b = wb_tile(rid, z, x, y)
        return None if is_blank(b) else b
    return g


def native_test(get, z: int, lon: float, lat: float) -> dict | None:
    """Does zoom z+1 add detail over zoom z (same ground area)?"""
    lo = area(get, z, lon, lat, 1)
    if lo is None:
        return None
    x0, y0 = (int(v // TILE) for v in lonlat_to_global_px(lon, lat, z))
    hi_tiles = []
    for dy in range(2):
        row = []
        for dx in range(2):
            b = get(z + 1, 2 * x0 + dx, 2 * y0 + dy)
            if b is None:
                return dict(zoom_hi=z + 1, available=False)
            row.append(np.asarray(Image.open(io.BytesIO(b)).convert("RGB")))
        hi_tiles.append(np.hstack(row))
    hi = np.vstack(hi_tiles)
    up = cv2.resize(lo, (hi.shape[1], hi.shape[0]), interpolation=cv2.INTER_CUBIC)
    mh, mu = metrics(hi), metrics(up)
    ratio = mh["hf_energy"] / max(mu["hf_energy"], 1e-9)
    return dict(zoom_hi=z + 1, available=True, hf_ratio_vs_upsampled=round(ratio, 2),
                lap_ratio_vs_upsampled=round(mh["lap_var"] / max(mu["lap_var"], 1e-9), 2),
                adds_detail=bool(ratio >= 1.15))


def run() -> dict:
    versions = json.loads((WB / "versions.json").read_text())
    sources = [("Esri World Imagery (live)", esri_get)] + [
        (f"Wayback v{v['version']} ({v['metadata'].get('capture_date')}, releases {v['first_release']}..{v['last_release']})",
         wb_get(v["rid"])) for v in versions]
    rows, crops = [], []
    for name, get in sources:
        for z in (17, 18, 19, 20, 21):
            ms, real = [], 0
            for lon, lat in TEST_PTS:
                a = area(get, z, lon, lat, 1)
                if a is None:
                    continue
                real += 1
                ms.append(metrics(a))
            row = dict(source=name, zoom=z, gsd_cm=round(ground_res_m(LAT, z) * 100, 1), real_test_tiles=real)
            if ms:
                for k in ms[0]:
                    row[k] = round(float(np.mean([m[k] for m in ms])), 5)
                nt = [native_test(get, z, lon, lat) for lon, lat in TEST_PTS[:2]]
                nt = [n for n in nt if n]
                if nt:
                    row["next_zoom_available"] = any(n["available"] for n in nt)
                    if row["next_zoom_available"]:
                        row["next_zoom_hf_ratio"] = round(float(np.mean([n["hf_ratio_vs_upsampled"] for n in nt if n["available"]])), 2)
                        row["next_zoom_adds_detail"] = all(n["adds_detail"] for n in nt if n["available"])
                if z == 18:
                    a = area(get, 18, *TEST_PTS[0], 1)
                    crops.append((name, a))
            rows.append(row)
            print("[compare]", row)
    # crop sheet (z18, first test tile, one per version)
    if crops:
        w = 256
        sheet = Image.new("RGB", (w * min(4, len(crops)), (w + 18) * ((len(crops) + 3) // 4)), (20, 20, 20))
        d = ImageDraw.Draw(sheet)
        for i, (name, a) in enumerate(crops):
            x, y = (i % 4) * w, (i // 4) * (w + 18)
            sheet.paste(Image.fromarray(a), (x, y + 18))
            d.text((x + 3, y + 3), name.split(" (")[0] + " " + (name.split("(")[1].split(",")[0] if "(" in name else ""), fill=(255, 255, 255))
        sheet.save(DATA / "qa" / "imagery_crops.jpg", quality=90)
    # zoom ladder crop for the live source
    ladder = []
    for z in (17, 18, 19):
        a = area(esri_get, z, *TEST_PTS[0], 1)
        if a is not None:
            ladder.append((z, a))
    usable = [r for r in rows if r["real_test_tiles"] == len(TEST_PTS)]
    best = max(usable, key=lambda r: (r["zoom"], r.get("lap_var", 0)))
    out = dict(rows=rows, best=best, test_points=TEST_PTS)
    (DATA / "qa" / "imagery_compare.json").write_text(json.dumps(out, indent=2))
    print("[compare] best:", best["source"], "z", best["zoom"])
    return out


if __name__ == "__main__":
    run()
