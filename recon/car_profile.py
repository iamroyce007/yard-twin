"""Trace a car's side profile from a manufacturer side-view render on a white background
(data/3d/cars/reference/<Model>/side.jpg or the view named in PROFILE_VIEW), so the 3D shape follows the
real silhouette instead of the generic body-style stations.

Output data/3d/cars/reference/<Model>/profile.json, all heights as a share of the overall height and
positions u as a share of the overall length from the FRONT:
  top[u]   roof / hood / tailgate silhouette      belt[u]  lower edge of the side glass (null = no glass)
  wheels   [{u, r}] wheel centres and radius (share of height)
Pixel error of the trace is about +-2 px on a ~1000 px long car (~+-9 mm), plus whatever the camera's
perspective adds (the render is near-orthographic; check the wheelbase error printed at the end).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / "data" / "3d" / "cars" / "reference"
# side render to trace (a saturated paint, so white body vs white background and black trim vs glass both separate)
PROFILE_VIEW = {"Duster": ("paint_TENBW_side.jpg", "right"), "Kwid": ("paint_TEB76_side.jpg", "right"),
                "Kiger": ("paint_TERCA_side.jpg", "right"), "Triber": ("paint_TECNZ_side.jpg", "right")}
# wheel radius from the published tyre size (the render's tyre is flattened at the contact patch)
TYRE_R_M = {"Kwid": 0.293, "Kiger": 0.320, "Triber": 0.311, "Duster": 0.345}   # 165/70R14, 195/60R16, 185/65R15, 215/60R17
N = 120


def trace(model: str) -> dict:
    fn, front = PROFILE_VIEW[model]
    a = np.asarray(Image.open(REF / model / fn).convert("RGB")).astype(int)
    if front == "left":
        a = a[:, ::-1]
    g = a.min(axis=2)
    H_, W_ = g.shape
    dark = g < 70                                          # tyres, trim, glass edges
    # ground: lowest row that still has a solid run of tyre pixels
    rows = np.where(dark.sum(axis=1) > 40)[0]
    ground = int(rows.max())
    obj = (g < 243)[: ground + 1]                          # car + shadow above ground (cut at ground)
    # drop thin features (roof antenna, mirror stalk): keep pixels with a 7 px solid run below them
    from scipy.ndimage import binary_opening
    obj = binary_opening(obj, structure=np.ones((7, 5), bool))
    cols = np.where(obj[: int(ground * 0.85)].any(axis=0))[0]   # shadow sits low: use the upper part for extent
    x0, x1 = int(cols.min()), int(cols.max())
    top_px = np.array([np.argmax(obj[:, x]) if obj[:, x].any() else ground for x in range(x0, x1 + 1)])
    Hpx = ground - int(top_px.min())
    Lpx = x1 - x0
    # glass: mid-dark grey/blue pixels between the roof line and 60 % height
    glass = (g > 40) & (g < 175) & (np.abs(a[..., 2] - a[..., 0]) < 60)
    belt_px = []
    for i, x in enumerate(range(x0, x1 + 1)):
        lo = ground - int(0.62 * Hpx)
        col = glass[top_px[i]: lo, x]
        idx = np.where(col)[0]
        belt_px.append(top_px[i] + int(idx.max()) if len(idx) > 6 else None)
    # wheels: dark columns in the bottom 40 % -> two clusters
    # wheels: near the ground only the two tyre patches are dark (the body shadow stops higher up);
    # radius from the chord: R = (h^2 + (w/2)^2) / 2h at height h above the ground
    def runs(y):
        d = np.where(dark[y, x0: x1 + 1])[0]
        return [q for q in np.split(d, np.where(np.diff(d) > 8)[0] + 1) if len(q) > 10]
    wheels = []
    for k in range(4, int(0.08 * Hpx)):
        rr = runs(ground - k)
        if len(rr) == 2:
            for q in rr:
                h, w = k, q[-1] - q[0]
                wheels.append(((q[0] + q[-1]) / 2, (h * h + (w / 2) ** 2) / (2 * h)))
    cs = np.array(wheels)
    split = cs[:, 0] < cs[:, 0].mean()
    wheels = [dict(cx=float(np.median(cs[m_, 0])), r=float(np.median(cs[m_, 1]))) for m_ in (split, ~split)]
    # front points right: u = 0 at the right end
    us = np.linspace(0, 1, N)
    xs = (x1 - x0) - us * Lpx                               # column offset for each u
    top = np.interp(xs, np.arange(len(top_px)), top_px)
    top = np.convolve(np.pad(top, 2, mode="edge"), np.ones(5) / 5, mode="valid")
    bp = np.array([np.nan if b is None else b for b in belt_px], float)
    belt = np.interp(xs, np.arange(len(bp)), bp)
    out = dict(model=model, source=f"{fn} (Renault configurator render, see SOURCE.txt)", length_px=Lpx, height_px=Hpx,
               u=[round(float(u), 4) for u in us],
               top=[round(float((ground - t) / Hpx), 4) for t in top],
               belt=[None if np.isnan(b) else round(float((ground - b) / Hpx), 4) for b in belt],
               wheels=[dict(u=round(float(1 - w["cx"] / Lpx), 4)) for w in wheels][::-1], tyre_r_m=TYRE_R_M.get(model))
    (REF / model / "profile.json").write_text(json.dumps(out))
    return out


if __name__ == "__main__":
    for m in sys.argv[1:] or PROFILE_VIEW:
        p = trace(m)
        w = p["wheels"]
        from twin.catalog import load as cat
        c = cat().models[m]
        wb = (w[1]["u"] - w[0]["u"]) * c.length_mm
        print(m, f"L/H traced {p['length_px']/p['height_px']:.3f} vs data {c.length_mm/c.height_mm:.3f}; "
                 f"wheelbase traced {wb:.0f} mm vs data {c.wheelbase_mm} mm ({wb - c.wheelbase_mm:+.0f})")
        print(" top", p["top"][::12]); print(" belt", p["belt"][::12])
