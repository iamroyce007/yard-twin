"""Car candidate built from the traced side profile with the Renault side render projected onto it.

  python tools/car_assets/photo_car.py --iter 3 [Model ...]

Writes data/3d/cars/candidates/iter<N>/<Model>.glb (+ notes.json) for review at /3d/app/preview.html?iter=<N>.
The body is a loft whose silhouette is the traced roof line; its sides carry the side render (doors, glass,
lights, badges and wheels as Renault drew them); roof/bonnet get the calibrated paint; wheels are cylinders
whose hubs carry the same render so they line up with the arches.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image
from scipy.ndimage import binary_opening

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from recon.car_profile import PROFILE_VIEW  # noqa: E402
from recon.cars import STYLES, _interp, _ring  # noqa: E402
from twin.catalog import load as catalog  # noqa: E402

REF = ROOT / "data" / "3d" / "cars" / "reference"
# front fascia in the 3/4 render as fractions of the car's bounding box there (x0, y0, x1, y1);
# image-left of the fascia maps to +x (the projection flips across the nose)
FASCIA = {"Duster": (0.648, 0.343, 0.985, 0.715)}
FASCIA_DEFAULT = (0.64, 0.36, 0.985, 0.73)
# tailgate in the rear 3/4 render (the rear face is the left third of the car there)
TAIL = {}
TAIL_DEFAULT = (0.005, 0.03, 0.335, 0.74)


def fill_background(im):
    """Replace the render's white backdrop with the nearest car pixel, so faces that reach past the
    photo's silhouette pick up body colour instead of white."""
    from scipy.ndimage import distance_transform_edt
    a = np.asarray(im.convert("RGB"))
    bg = a.min(axis=2) > 238
    bg = ~binary_opening(~bg, structure=np.ones((3, 3), bool))
    if bg.all() or not bg.any():
        return im
    _, (iy, ix) = distance_transform_edt(bg, return_indices=True)
    return Image.fromarray(a[iy, ix])


def bbox34(im):
    g = np.asarray(im.convert("L"))
    msk = binary_opening(g[: int(g.shape[0] * 0.97)] < 240, structure=np.ones((9, 9), bool))   # drops the antenna
    ys, xs = np.where(msk)
    return xs.min(), xs.max(), ys.min(), ys.max()


def crop_frac(im, box, fr, size):
    bx0, bx1, by0, by1 = box
    x0, y0, x1, y1 = fr
    return im.crop((int(bx0 + x0 * (bx1 - bx0)), int(by0 + y0 * (by1 - by0)),
                    int(bx0 + x1 * (bx1 - bx0)), int(by0 + y1 * (by1 - by0)))).resize(size, Image.LANCZOS)


def extent(a: np.ndarray):
    """Car bounding box in the side render (same rules as recon/car_profile.trace)."""
    g = a.min(axis=2)
    dark = g < 70
    ground = int(np.where(dark.sum(axis=1) > 40)[0].max())
    obj = binary_opening((g < 243)[: ground + 1], structure=np.ones((7, 5), bool))
    cols = np.where(obj[: int(ground * 0.85)].any(axis=0))[0]
    x0, x1 = int(cols.min()), int(cols.max())
    top = int(np.where(obj[:, x0:x1 + 1].any(axis=1))[0].min())
    return x0, x1, top, ground


def build(model: str, n: int = 40):
    fn, front = PROFILE_VIEW[model]
    img = Image.open(REF / model / fn).convert("RGB")
    if front == "left":
        img = img.transpose(Image.FLIP_LEFT_RIGHT)
    a = np.asarray(img).astype(int)
    x0, x1, ytop, ground = extent(a)
    crop = fill_background(img.crop((x0, ytop, x1 + 1, ground + 1)))
    cw, ch = crop.size
    paints = json.loads((REF / model / "paints.json").read_text())
    code = fn.split("_")[1]
    pc = paints.get(code, {})
    # paint for roof / bonnet: median of the lower door panel in this same render (matches its exposure)
    ca = np.asarray(crop).reshape(-1, 3).reshape(ch, cw, 3)
    door = ca[int(ch * 0.50): int(ch * 0.62), int(cw * 0.40): int(cw * 0.60)].reshape(-1, 3)
    hexp = "#%02x%02x%02x" % tuple(int(c) for c in np.median(door, axis=0))
    # atlas: side render on top, a 64 px strip with paint / dark trim / tyre swatches below
    strip = 64
    im34 = Image.open(REF / model / fn.replace("_side", "_34")).convert("RGB")
    fh = ch // 2
    fascia = fill_background(crop_frac(im34, bbox34(im34), FASCIA.get(model, FASCIA_DEFAULT), (cw, fh)))
    rear_f = REF / model / fn.replace("_side", "_rear34")
    imr = Image.open(rear_f).convert("RGB") if rear_f.exists() else None
    rh = ch // 2 if imr else 0
    atlas = Image.new("RGB", (cw, ch + strip + fh + rh), (20, 20, 22))
    atlas.paste(crop, (0, 0))
    atlas.paste(fascia, (0, ch + strip))
    if imr:
        atlas.paste(fill_background(crop_frac(imr, bbox34(imr), TAIL.get(model, TAIL_DEFAULT), (cw, rh))), (0, ch + strip + fh))
    third = cw // 3
    atlas.paste(Image.new("RGB", (third, strip), hexp), (0, ch))
    atlas.paste(Image.new("RGB", (third, strip), (28, 30, 33)), (third, ch))
    atlas.paste(Image.new("RGB", (cw - 2 * third, strip), (18, 18, 19)), (2 * third, ch))
    AH = ch + strip + fh + rh

    def uv_side(z, y, L, H):                         # project (z, y) onto the render
        u = (z + L / 2) / L                          # 0 = front (-z)
        px = (cw - 1) - u * (cw - 1)
        py = (1 - y / H) * (ch - 1)
        return px / (cw - 1), 1 - py / (AH - 1)

    def uv_front(x, y, L, H):                        # front fascia from the 3/4 render
        sx = 1 - min(1, max(0, (x + W / 2) / W))
        ty = min(1, max(0, (y - 0.10 * H) / (y_nose - 0.10 * H)))
        py = ch + strip + (1 - ty) * (fh - 1)
        return sx, 1 - py / (AH - 1)

    def uv_rear(x, y):                               # tailgate from the rear 3/4 render
        sx = min(1, max(0, (x + W / 2) / W))
        ty = min(1, max(0, (y - 0.10 * H) / (y_roof_r - 0.10 * H)))
        py = ch + strip + fh + (1 - ty) * (rh - 1)
        return sx, 1 - py / (AH - 1)

    def uv_patch(k):                                 # 0 paint, 1 trim, 2 tyre
        return ((k + 0.5) * third / cw, 1 - (ch + strip / 2) / (AH - 1))

    m = catalog().models[model]
    P = json.loads((REF / model / "profile.json").read_text())
    L, W, H = m.length_mm / 1000, m.width_mm / 1000, m.height_mm / 1000
    st = STYLES[m.body]
    u = np.array(P["u"]); top = np.array(P["top"])
    hw = W / 2
    y_nose = float(np.interp(0.06, u, top)) * H        # bonnet leading-edge height
    y_roof_r = float(np.interp(0.95, u, top)) * H      # roof height at the tailgate
    bl = [b for b in P["belt"][-30:] if b is not None]
    y_tail = (float(np.median(bl)) if bl else 0.62) * H  # rear belt line
    stations = []
    for q, t in zip(u, top):
        _, _, f = _interp(st["body"], float(q))
        b = 0.10 * H
        tt = max(float(t) * H, b + 0.08)
        stations.append((-L / 2 + float(q) * L, _ring(n, hw * f, b, tt, hw * f * 0.80)))
    V, F, UV = [], [], []

    def tri(p0, p1, p2, kind=None, out=None):
        p = np.array([p0, p1, p2], float)
        nrm = np.cross(p[1] - p[0], p[2] - p[0]); ln = np.linalg.norm(nrm)
        if ln < 1e-12:
            return
        nrm /= ln
        if out is not None and np.dot(nrm, out) < 0:          # wind every face outwards
            p = p[[0, 2, 1]]; nrm = -nrm
        base = len(V)
        for v in p:
            V.append(v)
            if kind == "front":
                UV.append(uv_front(v[0], v[1], L, H))
            elif kind == "rear":
                UV.append(uv_rear(v[0], v[1]) if rh else uv_patch(0))
            elif kind is not None:
                UV.append(uv_patch(kind))
            elif nrm[2] < -0.45 and v[2] < -L / 2 + 0.2 * L and v[1] < y_nose + 0.02:
                UV.append(uv_front(v[0], v[1], L, H))
            elif nrm[2] < -0.3 and v[1] > y_nose + 0.02 and abs(nrm[0]) < 0.6:      # windscreen
                UV.append(uv_patch(1))
            elif nrm[2] > 0.45 and abs(nrm[0]) < 0.6 and v[2] > L / 2 - 0.2 * L:     # tailgate
                UV.append(uv_rear(v[0], v[1]) if rh else (uv_patch(1) if v[1] > y_tail else uv_patch(0)))
            elif abs(nrm[0]) > 0.35:
                UV.append(uv_side(v[2], v[1], L, H))
            elif nrm[1] < -0.5:
                UV.append(uv_patch(1))
            else:                                    # roof / bonnet / boot lid: paint, but keep the glasshouse dark
                q = (v[2] + L / 2) / L
                i = min(len(u) - 1, int(q * (len(u) - 1)))
                belt = P["belt"][i]
                UV.append(uv_patch(1) if (belt is not None and v[1] > belt * H + 0.03 and v[1] < top[i] * H - 0.06) else uv_patch(0))
        F.append([base, base + 1, base + 2])

    S = len(stations)
    for i in range(S - 1):
        (za, ra), (zb, rb) = stations[i], stations[i + 1]
        ymid = (sum(p[1] for p in ra) + sum(p[1] for p in rb)) / (2 * n)
        for k in range(n):
            k2 = (k + 1) % n
            A = (ra[k][0], ra[k][1], za); B = (ra[k2][0], ra[k2][1], za)
            C = (rb[k][0], rb[k][1], zb); D = (rb[k2][0], rb[k2][1], zb)
            o = np.array([(ra[k][0] + rb[k2][0]) / W, ((ra[k][1] + rb[k2][1]) / 2 - ymid) / (H / 2), (za + zb) / L])  # outward from the car centre
            tri(A, C, B, out=o); tri(B, C, D, out=o)
    for i, sgn in ((0, -1.0), (S - 1, 1.0)):
        z, ring = stations[i]
        c = (0.0, sum(p[1] for p in ring) / n, z)
        for k in range(n):
            p0 = (ring[k][0], ring[k][1], z); p1 = (ring[(k + 1) % n][0], ring[(k + 1) % n][1], z)
            tri(c, p0, p1, "front" if sgn < 0 else "rear", out=np.array([0, 0, sgn]))
    # wheels: cylinders proud of the body side, hub caps projected from the render
    r = P.get("tyre_r_m") or st["wheel_r"]
    wu = [w["u"] for w in P["wheels"]]
    mid = (wu[0] + wu[1]) / 2 * L - L / 2
    WB = m.wheelbase_mm / 1000
    seg = 36
    for az in (mid - WB / 2, mid + WB / 2):
        for sx in (-1, 1):
            xo, xi = sx * (hw + 0.012), sx * (hw - 0.20)
            ring = [(az + r * math.cos(2 * math.pi * j / seg), r + r * math.sin(2 * math.pi * j / seg)) for j in range(seg)]
            for j in range(seg):
                (z0, y0), (z1, y1) = ring[j], ring[(j + 1) % seg]
                a_, b_, c_, d_ = (xo, y0, z0), (xo, y1, z1), (xi, y0, z0), (xi, y1, z1)
                rad = np.array([0.0, (y0 + y1) / 2 - r, (z0 + z1) / 2 - az])
                tri(a_, c_, b_, 2, out=rad); tri(b_, c_, d_, 2, out=rad)
                tri((xo, r, az), a_, b_, out=np.array([sx, 0, 0]))
    V = np.array(V); F = np.array(F); UV = np.array(UV)
    mat = trimesh.visual.material.PBRMaterial(baseColorTexture=atlas, metallicFactor=0.15, roughnessFactor=0.45)
    tm = trimesh.Trimesh(V, F, visual=trimesh.visual.TextureVisuals(uv=UV, material=mat), process=False)
    tm.merge_vertices(merge_tex=False, merge_norm=False)
    return tm, dict(source=fn, faces=len(tm.faces), paint=hexp, L=L, W=W, H=H)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*", default=list(PROFILE_VIEW))
    ap.add_argument("--iter", type=int, required=True)
    a = ap.parse_args()
    out = ROOT / "data" / "3d" / "cars" / "candidates" / f"iter{a.iter}"
    out.mkdir(parents=True, exist_ok=True)
    notes = {}
    for mname in a.models:
        tm, info = build(mname)
        tm.export(out / f"{mname}.glb")
        notes[mname] = info
        print(mname, info)
    (out / "notes.json").write_text(json.dumps(notes, indent=1))


if __name__ == "__main__":
    main()
