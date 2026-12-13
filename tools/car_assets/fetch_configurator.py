"""Fetch manufacturer configurator renders (Renault India 3dv image service) per model and paint, at the
user's request (2026-12-10). The service gives 6 fixed views per configuration (no 360 spin, no top view).
Cached: an image already on disk is not fetched again. Images are (c) Renault, internal reference only.

  python -m tools.car_assets.fetch_configurator [Model ...]

Writes data/3d/cars/reference/<Model>/view_<k>.jpg (default paint) and paint_<CODE>_side.jpg / _34.jpg,
and paints.json: {code: {name, hex, roof_hex, side_px}} sampled from the side view.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
SPEC = Path(__file__).with_name("configurator_spec.json")
REF = ROOT / "data" / "3d" / "cars" / "reference"
UA = {"User-Agent": "Mozilla/5.0 (yard-twin reference fetch)"}


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def frames(url: str) -> list[str]:
    x = get(url).decode()
    return [u.replace("&amp;", "&") for u in re.findall(r'directUrl="([^"]+)"', x)]


def car_box(a: np.ndarray):
    g = a.min(axis=2)
    m = g < 243
    ys, xs = np.where(m[: int(m.shape[0] * 0.70)])
    return (xs.min(), ys.min(), xs.max(), ys.max()) if len(xs) else None


def side_index(paths: list[Path]) -> int:
    """The side view: widest, flattest car bounding box among the exterior frames."""
    best, bi = 0, 0
    for i, p in enumerate(paths[:3]):
        b = car_box(np.asarray(Image.open(p).convert("RGB")).astype(int))
        if b and (b[2] - b[0]) / max(1, b[3] - b[1]) > best:
            best, bi = (b[2] - b[0]) / max(1, b[3] - b[1]), i
    return bi


def sample_paint(p: Path):
    """Median body colour on the doors (well below the glass, above the black cladding), and the roof."""
    a = np.asarray(Image.open(p).convert("RGB")).astype(int)
    x0, y0, x1, y1 = car_box(a)
    L, H = x1 - x0, y1 - y0
    door = a[y0 + int(0.36 * H): y0 + int(0.50 * H), x0 + int(0.30 * L): x0 + int(0.70 * L)].reshape(-1, 3)
    # lit side of the panel: drop dark trim/handles/reflections and specular highlights
    br = door.sum(1); lo, hi = np.percentile(br, [30, 70]); door = door[(br >= lo) & (br <= hi)]
    roof = a[y0 + 2: y0 + int(0.04 * H), x0 + int(0.40 * L): x0 + int(0.60 * L)].reshape(-1, 3)
    roof = roof[roof.min(1) < 243] if (roof.min(1) < 243).any() else roof
    hx = lambda c: "#%02x%02x%02x" % tuple(int(v) for v in c)
    return hx(np.median(door, 0)), hx(np.median(roof, 0)), [int(L), int(H)]


def swatch_hex(spec: dict, code: str, out: Path) -> str:
    """Base paint from the configurator's paint close-up (Ext_Color camera): median of the pixels between
    the 40th and 85th brightness percentile (drops the black gaps and the specular streaks)."""
    f = out / f"swatch_{code}.jpg"
    if not f.exists():
        cfg = spec["base"].split("configuration=")[1].split("&")[0].replace("{PAINT}", code)
        db = spec["base"].split("databaseId=")[1].split("&")[0]
        f.write_bytes(get(f"https://3dv.renault.com/ImageFromBookmark?configuration={cfg}&databaseId={db}"
                          "&bookmarkSet=Ext_Color&bookmark=Ext_Color&profile=THUMBNAIL_358x358_11_jpg"))
    a = np.asarray(Image.open(f).convert("RGB")).astype(int).reshape(-1, 3)
    br = a.sum(1); lo, hi = np.percentile(br, [40, 85]); a = a[(br >= lo) & (br <= hi)]
    return "#%02x%02x%02x" % tuple(int(v) for v in np.median(a, 0))


def run(model: str, spec: dict):
    out = REF / model; out.mkdir(parents=True, exist_ok=True)
    paints = spec["paints"]
    pj = out / "paints.json"
    res = json.loads(pj.read_text()) if pj.exists() else {}
    first = next(iter(paints))
    fr = frames(spec["base"].replace("{PAINT}", first))
    views = []
    for k, u in enumerate(fr, 1):
        f = out / f"view_{k}.jpg"
        if not f.exists():
            f.write_bytes(get(u)); time.sleep(0.3)
        views.append(f)
    si = side_index(views)
    for code, name in paints.items():
        f = out / f"paint_{code}_side.jpg"
        f34 = out / f"paint_{code}_34.jpg"
        frear = out / f"paint_{code}_rear34.jpg"
        if f.exists() and not frear.exists():
            try:
                frear.write_bytes(get(frames(spec["base"].replace("{PAINT}", code))[1])); time.sleep(0.3)
            except Exception as e:
                print(f"  {model} {code} rear: {e}")
        if not f.exists():
            try:
                fr = frames(spec["base"].replace("{PAINT}", code))
            except Exception as e:                                   # invalid combination for this trim
                print(f"  {model} {code} {name}: {e}"); continue
            f.write_bytes(get(fr[si])); f34.write_bytes(get(fr[0])); frear.write_bytes(get(fr[1])); time.sleep(0.3)
        side_hex, roof, px = sample_paint(f)
        hx = swatch_hex(spec, code, out)
        res[code] = dict(name=name, hex=hx, side_hex=side_hex, roof_hex=roof, side_px=px)
        print(f"  {model} {code:7s} {name:28s} body {hx} roof {roof}")
    res["_side_view"] = f"view_{si + 1}.jpg"
    pj.write_text(json.dumps(res, indent=1))
    (out / "SOURCE.txt").write_text(
        f"Source: Renault India configurator, {spec['page']}\nImage service 3dv.renault.com, bookmark set CONFIG_MULTISTATIC "
        "(6 fixed views; no 360 spin or top view is offered).\nFetched 2026-12-10 at the user's request. (c) Renault - "
        "manufacturer imagery, internal reference for this twin only; do not redistribute.\n")


if __name__ == "__main__":
    spec = json.loads(SPEC.read_text())
    for m in sys.argv[1:] or spec:
        print(m); run(m, spec[m])
