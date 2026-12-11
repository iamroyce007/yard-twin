"""Cut a configurator render out of its white studio background (and its floor shadow) for TripoSR.
Writes tools/triposr/work/<Model>_<view>.png: RGB car composited on 50 % grey, square, car ~85 % of the frame."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage as ndi

ROOT = Path(__file__).resolve().parents[2]
REF = ROOT / "data" / "3d" / "cars" / "reference"
OUT = Path(__file__).with_name("work")
SRC = {"Duster": "TENBW", "Kwid": "TEB76", "Kiger": "TERCA", "Triber": "TECNZ"}    # saturated paints


def cutout(p: Path) -> tuple[np.ndarray, np.ndarray]:
    a = np.asarray(Image.open(p).convert("RGB")).astype(float)
    mx, mn = a.max(2), a.min(2)
    sat = (mx - mn) / np.maximum(mx, 1)
    obj = mn < 240
    neutral = sat < 0.10
    # floor shadow: neutral grey, not dark (tyres / trim / glass are darker than ~95)
    shadow = obj & neutral & (mn > 95)
    core = obj & ~shadow
    core = ndi.binary_opening(core, np.ones((3, 3)))
    lab, n = ndi.label(core)
    if n:
        sizes = ndi.sum(core, lab, range(1, n + 1))
        core = lab == (1 + int(np.argmax(sizes)))
    m = ndi.binary_closing(core, np.ones((9, 9)), iterations=2)
    m = ndi.binary_fill_holes(m)
    # put back neutral pixels enclosed by the car (glass reflections, silver trim) above its lowest dark line
    return a, m


def square(a: np.ndarray, m: np.ndarray, ratio=0.85, size=512) -> Image.Image:
    ys, xs = np.where(m)
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    crop, cm = a[y0:y1 + 1, x0:x1 + 1], m[y0:y1 + 1, x0:x1 + 1]
    h, w = cm.shape
    S = int(max(h, w) / ratio)
    canvas = np.full((S, S, 3), 127.5)
    oy, ox = (S - h) // 2, (S - w) // 2
    region = canvas[oy:oy + h, ox:ox + w]
    alpha = ndi.gaussian_filter(cm.astype(float), 0.8)[..., None]
    canvas[oy:oy + h, ox:ox + w] = crop * alpha + region * (1 - alpha)
    return Image.fromarray(canvas.astype(np.uint8)).resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for model in sys.argv[1:] or SRC:
        code = SRC[model]
        for view in ("34", "side"):
            a, m = cutout(REF / model / f"paint_{code}_{view}.jpg")
            square(a, m).save(OUT / f"{model}_{view}.png")
            Image.fromarray((m * 255).astype(np.uint8)).save(OUT / f"{model}_{view}_mask.png")
            print(model, view, "mask px", int(m.sum()))
