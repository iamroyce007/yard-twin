"""Side profile of each catalogue model, measured on the configurator side views (data/3d/cars/reference/<model>/
paint_*_side.jpg, internal reference only), for the procedural car builder (web3d/carbuild.js).

Per model, at 61 stations u = 0 (front bumper) .. 1 (rear bumper), as fractions of the car's height (0 = ground):
  top      roofline / bonnet / boot top (highest car pixel, roof rails ignored by a 3-column median)
  belt     lower edge of the side windows (beltline); outside the glass, the bonnet / boot top
  win      upper edge of the side windows
  bottom   lowest body pixel between the wheels (sill)
and glass = [u0, u1] of the side glass, wheels = [u_front, u_rear] wheel centres, wheel_r = tyre radius / height.
Several paint images are measured and the median taken. Written into data/3d/cars.json models.<m>.side.

    python -m tools.car_assets.side_profile
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage as ndi

ROOT = Path(__file__).resolve().parents[2]
REF = ROOT / "data" / "3d" / "cars" / "reference"
CARS = ROOT / "data" / "3d" / "cars.json"
N = 61


def measure(path: Path) -> dict | None:
    im = np.asarray(Image.open(path).convert("RGB")).astype(float) / 255
    mx, mn = im.max(2), im.min(2)
    sat = (mx - mn) / np.maximum(mx, 1e-3)
    # car = paint (saturated) or dark / mid-grey parts (tyres, trim, windows); the soft ground shadow is a light,
    # unsaturated grey: dropped. Only strongly coloured paints are measured (white / silver blend into the shadow).
    paint = sat > 0.25
    car = paint | (mx < 0.62)
    car = ndi.binary_opening(car, iterations=2)
    lab, n = ndi.label(car)
    if n == 0:
        return None
    big = np.argmax(ndi.sum(car, lab, range(1, n + 1))) + 1
    car = ndi.binary_fill_holes(ndi.binary_closing(lab == big, iterations=4))
    ys, xs = np.nonzero(car)
    if paint[car].mean() < 0.3:
        return None
    x0, x1 = xs.min(), xs.max()
    gy = ys.max()                                   # ground: lowest tyre pixel
    top_y = ys.min()
    H = gy - top_y
    L = x1 - x0
    # front: the configurator side views face right; check by the bonnet being lower than the boot area
    cols = np.arange(x0, x1 + 1)
    top = np.array([np.nonzero(car[:, c])[0].min() if car[:, c].any() else gy for c in cols], float)
    top = ndi.median_filter(top, 5)
    # wheels: dark, round, near the ground; find the two tyre centres from the lowest 30 % dark mass
    dark = car & (mx < 0.25)
    low = dark[int(gy - 0.10 * H):gy + 1]              # tyre contact band: below the cladding
    colsum = low.sum(0)[x0:x1 + 1].astype(float)
    sm = ndi.uniform_filter1d(colsum, max(3, int(0.08 * L)))
    half = len(sm) // 2
    wf, wr = int(np.argmax(sm[half:]) + half), int(np.argmax(sm[:half]))    # front (right half), rear (left half)
    # side windows: grey / dark unsaturated pixels inside the car above the mid height
    glass = car & (sat < 0.15) & (mx > 0.3) & (mx < 0.75)
    glass[int(top_y + 0.5 * H):] = False                 # side windows are in the upper half
    glass = ndi.binary_opening(glass, iterations=2)
    gl, gn = ndi.label(glass)
    if gn:
        sizes = ndi.sum(glass, gl, range(1, gn + 1))
        keep = np.isin(gl, 1 + np.nonzero(sizes > 0.02 * sizes.max())[0])
        glass = keep
    belt = np.full(len(cols), np.nan); win = np.full(len(cols), np.nan)
    for k, c in enumerate(cols):
        g = np.nonzero(glass[:, c])[0]
        if len(g) > 2:
            belt[k], win[k] = g.max(), g.min()
    gcols = np.nonzero(~np.isnan(belt))[0]
    bottom = np.array([np.nonzero(car[:int(gy - 0.02 * H), c])[0].max() if car[:int(gy - 0.02 * H), c].any() else gy for c in cols], float)

    def res(a, fill=None):
        a = a.copy()
        if fill is not None:
            a[np.isnan(a)] = fill[np.isnan(a)]
        # u: 0 = front (right edge), 1 = rear (left edge)
        u_px = 1 - (cols - x0) / L
        o = np.argsort(u_px)
        return np.interp(np.linspace(0, 1, N), u_px[o], a[o])

    h = lambda py: (gy - py) / H                    # noqa: E731
    out = dict(top=h(res(top)), belt=h(res(belt, top)), win=h(res(win, top)), bottom=h(res(bottom)))
    if len(gcols):
        u_g = 1 - (gcols[[0, -1]]) / L
        out["glass"] = sorted(float(v) for v in u_g)
    out["wheels"] = sorted([float(1 - wf / L), float(1 - wr / L)])
    # tyre radius: dark tyre height around the front wheel column
    col = dark[:, x0 + wf]
    ty = np.nonzero(col[int(gy - 0.5 * H):gy + 1])[0]
    out["wheel_r"] = float((len(ty) and (ty.max() - ty.min()) / 2) / H) if len(ty) else 0.2
    out["aspect"] = float(L / H)
    return out


def main():
    doc = json.loads(CARS.read_text())
    for name, m in doc["models"].items():
        meas = [r for p in sorted((REF / name).glob("paint_*_side.jpg")) if (r := measure(p))]
        if not meas:
            print(name, "no reference")
            continue
        med = {k: np.median(np.array([r[k] for r in meas]), axis=0) for k in ("top", "belt", "win", "bottom")}
        side = {k: [round(float(v), 4) for v in med[k]] for k in med}
        side["u"] = [round(float(v), 4) for v in np.linspace(0, 1, N)]
        side["glass"] = [round(float(np.median([r["glass"][i] for r in meas if "glass" in r])), 4) for i in (0, 1)]
        side["wheels"] = [round(float(np.median([r["wheels"][i] for r in meas])), 4) for i in (0, 1)]
        side["wheel_r"] = round(float(np.median([r["wheel_r"] for r in meas])), 4)
        side["aspect_img"] = round(float(np.median([r["aspect"] for r in meas])), 3)
        side["aspect_catalogue"] = round(m["dims_m"]["length"] / m["dims_m"]["height"], 3)
        # beltline: straight line fitted where the side windows are clearly open (window taller than 12 % of H)
        u = np.array(side["u"]); b = np.array(side["belt"]); w = np.array(side["win"])
        ok = (w - b > 0.12) & (u > m["plan"]["glass"][0]) & (u < m["plan"]["glass"][1])
        if ok.sum() >= 4:
            k, c0 = np.polyfit(u[ok], b[ok], 1)
            # lower edge of the window band, robust: the 30th percentile of the residual shifts the line onto the sill
            c0 += float(np.percentile(b[ok] - (k * u[ok] + c0), 30))
            side["belt_line"] = [round(float(c0), 4), round(float(k), 4)]      # belt(u) = c0 + k * u
        side["source"] = f"{len(meas)} configurator side views (data/3d/cars/reference/{name}), median"
        m["side"] = side
        print(name, "belt", side.get("belt_line"), "glass", side["glass"], "wheels", side["wheels"], "r", side["wheel_r"], "aspect img/cat", side["aspect_img"], side["aspect_catalogue"])
    CARS.write_text(json.dumps(doc, separators=(",", ":")))


if __name__ == "__main__":
    main()
