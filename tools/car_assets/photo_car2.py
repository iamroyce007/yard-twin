"""Car candidate textured from three Renault configurator renders with fitted cameras.

  python tools/car_assets/photo_car2.py --iter 5 [Model ...]

1. Geometry: the loft of recon/cars (traced roof line, catalogue length/width/height) plus wheel cylinders.
2. For each render (side, front 3/4, rear 3/4) fit a perspective camera (azimuth, elevation, focal length,
   distance, image centre) by maximising silhouette overlap with the car in the photo.
3. Every face takes its texture from the render that sees it most head-on and unoccluded (a face-ID buffer
   decides occlusion). Faces on the far side use the near side's pixels (the car is symmetric).
Writes data/3d/cars/candidates/iter<N>/<Model>.glb and notes.json (camera fits and silhouette IoU).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import cv2
import numpy as np
import trimesh
from PIL import Image
from scipy.ndimage import binary_opening, distance_transform_edt
from scipy.optimize import minimize

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from recon.car_profile import PROFILE_VIEW  # noqa: E402
from recon.cars import STYLES, _interp, _ring  # noqa: E402
from twin.catalog import load as catalog  # noqa: E402

REF = ROOT / "data" / "3d" / "cars" / "reference"
DS = 4                                                   # silhouette fitting at 1/4 resolution


# ---------------------------------------------------------------- geometry
def geometry(model: str, n: int = 48):
    m = catalog().models[model]
    P = json.loads((REF / model / "profile.json").read_text())
    L, W, H = m.length_mm / 1000, m.width_mm / 1000, m.height_mm / 1000
    st = STYLES[m.body]
    hw = W / 2
    stations = []
    for q, t in zip(P["u"], P["top"]):
        _, _, f = _interp(st["body"], float(q))
        b = 0.10 * H
        stations.append((-L / 2 + float(q) * L, _ring(n, hw * f, b, max(float(t) * H, b + 0.08), hw * f * 0.80)))
    V, F, kind = [], [], []

    def add(tris, k, out):
        for (p0, p1, p2), o in zip(tris, out):
            p = np.array([p0, p1, p2], float)
            nr = np.cross(p[1] - p[0], p[2] - p[0])
            if np.linalg.norm(nr) < 1e-12:
                continue
            if np.dot(nr, o) < 0:
                p = p[[0, 2, 1]]
            b = len(V); V.extend(p); F.append([b, b + 1, b + 2]); kind.append(k)

    S = len(stations)
    for i in range(S - 1):
        (za, ra), (zb, rb) = stations[i], stations[i + 1]
        ym = (sum(p[1] for p in ra) + sum(p[1] for p in rb)) / (2 * n)
        for k in range(n):
            k2 = (k + 1) % n
            A = (*ra[k], za); B = (*ra[k2], za); C = (*rb[k], zb); D = (*rb[k2], zb)
            o = np.array([(ra[k][0] + rb[k2][0]) / W, ((ra[k][1] + rb[k2][1]) / 2 - ym) / (H / 2), (za + zb) / L])  # outward from the car centre
            add([(A, C, B), (B, C, D)], 0, [o, o])
    for i, sg in ((0, -1.0), (S - 1, 1.0)):
        z, ring = stations[i]
        c = (0.0, sum(p[1] for p in ring) / n, z)
        add([(c, (*ring[k], z), (*ring[(k + 1) % n], z)) for k in range(n)], 0, [np.array([0, 0, sg])] * n)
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
                add([(a_, c_, b_), (b_, c_, d_)], 2, [rad, rad])          # tread: tyre black
                add([((xo, r, az), a_, b_)], 0, [np.array([sx, 0, 0])])   # hub face: from the photos
    return np.array(V), np.array(F), np.array(kind), dict(L=L, W=W, H=H)


# ---------------------------------------------------------------- photos
def car_mask(img: np.ndarray):
    """Car pixels in a configurator render: not backdrop, glass holes filled, floor shadow removed."""
    from scipy.ndimage import binary_fill_holes
    g = img.min(axis=2).astype(int)
    sat = img.max(axis=2).astype(int) - g
    msk = binary_opening(g < 242, structure=np.ones((5, 5), bool))
    rows = np.where(msk.any(axis=1))[0]
    top, bot = rows.min(), rows.max()
    # floor shadow: neutral grey, in the lower part of the frame, not tyre-black
    low = np.zeros_like(msk); low[int(top + 0.70 * (bot - top)):] = True
    shadow = low & (sat < 16) & (g > 55)
    msk &= ~shadow
    msk = binary_opening(msk, structure=np.ones((9, 9), bool)) | (msk & (g < 60))   # drops the antenna, keeps tyres
    msk = binary_fill_holes(msk)
    return binary_opening(msk, structure=np.ones((5, 5), bool))


def fill_background(img: np.ndarray, msk: np.ndarray) -> np.ndarray:
    if msk.all():
        return img
    _, (iy, ix) = distance_transform_edt(~msk, return_indices=True)
    return img[iy, ix]


# ---------------------------------------------------------------- camera
def cam_matrix(p, centre):
    az, el, f, D, cx, cy = p
    eye = centre + D * np.array([math.cos(el) * math.sin(az), math.sin(el), math.cos(el) * math.cos(az)])
    fwd = centre - eye; fwd /= np.linalg.norm(fwd)
    right = np.cross(fwd, [0, 1, 0]); right /= np.linalg.norm(right)
    up = np.cross(right, fwd)
    return eye, np.stack([right, up, fwd]), f, cx, cy


def project(V, p, centre):
    eye, R, f, cx, cy = cam_matrix(p, centre)
    c = (V - eye) @ R.T
    z = np.maximum(c[:, 2], 1e-3)
    return np.stack([cx + f * c[:, 0] / z, cy - f * c[:, 1] / z], 1), c[:, 2]


def silhouette(V, F, p, centre, shape):
    uv, _ = project(V, p, centre)
    img = np.zeros(shape, np.uint8)
    cv2.fillPoly(img, np.round(uv[F] / DS * 8).astype(np.int32), 1, shift=3)
    return img.astype(bool)


def fit_camera(V, F, centre, msk, guesses, az_range):
    small = cv2.resize(msk.astype(np.uint8), (msk.shape[1] // DS, msk.shape[0] // DS), interpolation=cv2.INTER_AREA) > 0

    lo, hi = az_range

    def loss(p):
        s = silhouette(V, F, p, centre, small.shape)
        inter = (s & small).sum(); uni = (s | small).sum()
        pen = max(0, lo - p[0], p[0] - hi) * 5 + max(0, -p[1], p[1] - 0.5) * 5
        return 1 - inter / max(uni, 1) + pen

    ys, xs = np.where(msk)
    cx0, cy0 = (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2
    best = None
    for az in guesses:
        for el in (0.10, 0.20, 0.30):
            for f in (2500.0, 4000.0):
                ext = max(int(np.ptp(xs)), 1)
                D = f * 4.6 / ext                                    # car ~4.6 m across the image width
                p = np.array([az, el, f, D, cx0, cy0])
                l = loss(p)
                if best is None or l < best[0]:
                    best = (l, p)
    res = minimize(loss, best[1], method="Nelder-Mead",
                   options=dict(maxiter=900, xatol=1e-3, fatol=1e-5,
                                initial_simplex=None))
    p = res.x if res.fun < best[0] else best[1]
    return p, 1 - min(res.fun, best[0])


def face_ids(V, F, p, centre, shape):
    """Painter's algorithm ID buffer: which face is nearest at each pixel."""
    uv, z = project(V, p, centre)
    zf = z[F].mean(1)
    order = np.argsort(-zf)
    buf = np.full(shape, -1, np.int32)
    pts = np.round(uv[F] * 4).astype(np.int32)
    for fi in order:
        cv2.fillPoly(buf, [pts[fi]], int(fi), shift=2)
    return buf, uv


# ---------------------------------------------------------------- build
def build(model: str):
    fn, front = PROFILE_VIEW[model]
    code = fn.split("_")[1]
    views = [("side", REF / model / fn), ("front34", REF / model / f"paint_{code}_34.jpg"),
             ("rear34", REF / model / f"paint_{code}_rear34.jpg")]
    views = [(k, p) for k, p in views if p.exists()]
    V, F, kind, dims = geometry(model)
    L, W, H = dims["L"], dims["W"], dims["H"]
    centre = np.array([0.0, H / 2, 0.0])
    # azimuth guesses: camera on +x side (front at -z points right in the side render)
    # Renault's 3/4 cameras sit at +/-42 deg from the side camera: the silhouette alone cannot pin the
    # azimuth (IoU is flat over 115-155 deg), so it was set once by lining up the wheel hubs on the Duster
    # renders (front 132 deg, rear 48 deg) and only elevation, focal length, distance and centre are fitted.
    GUESS = {"side": [math.radians(a) for a in (88, 90, 92)], "front34": [math.radians(132)], "rear34": [math.radians(48)]}
    RANGE = {"side": (math.radians(84), math.radians(96)), "front34": (math.radians(130), math.radians(134)),
             "rear34": (math.radians(46), math.radians(50))}
    fits, imgs = {}, {}
    body = kind != 2
    Vb, Fb = V, F[body]
    for k, path in views:
        img = np.asarray(Image.open(path).convert("RGB"))
        msk = car_mask(img)
        p, iou = fit_camera(Vb, Fb, centre, msk, GUESS[k], RANGE[k])
        fits[k] = dict(params=[round(float(x), 4) for x in p], iou=round(float(iou), 3))
        imgs[k] = (fill_background(img, msk), p)
        print(f"  {model} {k}: IoU {iou:.3f}  az {math.degrees(p[0]):.0f} el {math.degrees(p[1]):.0f} f {p[2]:.0f}", flush=True)
    # per face, choose the view that sees it most head-on (mirror far-side faces onto the near side)
    nrm = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    nrm /= np.linalg.norm(nrm, axis=1, keepdims=True)
    cen = V[F].mean(1)
    near_sign = None
    score = np.full((len(F), len(views)), -1.0)
    proj = {}
    for j, (k, _) in enumerate(views):
        img, p = imgs[k]
        eye = cam_matrix(p, centre)[0]
        if k == "side":
            near_sign = 1.0 if eye[0] > 0 else -1.0
        proj[k] = p
    for j, (k, _) in enumerate(views):
        img, p = imgs[k]
        eye = cam_matrix(p, centre)[0]
        Vm = V.copy()
        # mirror every face onto the near side before testing visibility
        far = np.sign(cen[:, 0]) == -near_sign
        nm = nrm.copy(); nm[far, 0] *= -1
        cm = cen.copy(); cm[far, 0] *= -1
        d = eye - cm; d /= np.linalg.norm(d, axis=1, keepdims=True)
        facing = (nm * d).sum(1)
        Vmir = V.copy()
        Fm = F.copy()
        # visibility on the mirrored mesh: build it once per view
        VV = V.copy(); VV[:, 0] = np.where(np.isin(np.arange(len(V)), F[far].ravel()), -V[:, 0], V[:, 0])
        buf, _ = face_ids(VV, F, p, centre, img.shape[:2])
        vis = np.zeros(len(F), bool)
        ids = np.unique(buf[buf >= 0]); vis[ids] = True
        bias = 0.30 if k == "side" else 0.0                 # the side render is undistorted: prefer it
        score[:, j] = np.where(vis & (facing > 0.05), facing + bias, -1.0)
        proj[k] = (p, VV)
    best = score.argmax(1)
    ok = score.max(1) > 0.05
    # atlas: the three renders side by side
    hs = [imgs[k][0].shape[0] for k, _ in views]
    ws = [imgs[k][0].shape[1] for k, _ in views]
    AW, AH = sum(ws), max(hs) + 32
    atlas = np.zeros((AH, AW, 3), np.uint8); atlas[:] = (22, 22, 24)
    offs = np.cumsum([0] + ws)
    for j, (k, _) in enumerate(views):
        atlas[: hs[j], offs[j]: offs[j] + ws[j]] = imgs[k][0]
    # swatches: tyre black, trim, paint (median of the side photo's lower door)
    side_img = imgs["side"][0]
    sm = car_mask(np.asarray(Image.open(views[0][1]).convert("RGB")))
    ys, xs = np.where(sm)
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    door = side_img[int(y0 + 0.50 * (y1 - y0)): int(y0 + 0.62 * (y1 - y0)), int(x0 + 0.40 * (x1 - x0)): int(x0 + 0.60 * (x1 - x0))]
    paint = np.median(door.reshape(-1, 3), 0).astype(np.uint8)
    atlas[max(hs):, :100] = (16, 16, 17); atlas[max(hs):, 100:200] = paint
    sw = {"tyre": (50, max(hs) + 16), "paint": (150, max(hs) + 16)}
    UV = np.zeros((len(F), 3, 2))
    for fi in range(len(F)):
        if kind[fi] == 2 or not ok[fi]:
            px, py = sw["tyre"] if kind[fi] == 2 else sw["paint"]
            UV[fi] = [(px, py)] * 3
            continue
        j = best[fi]
        k = views[j][0]
        p, VV = proj[k]
        uv, _ = project(VV[F[fi]], p, centre)
        UV[fi] = uv + [offs[j], 0]
    UV = UV.reshape(-1, 2)
    UV[:, 0] /= (AW - 1); UV[:, 1] = 1 - UV[:, 1] / (AH - 1)
    Vf = V[F].reshape(-1, 3)
    Ff = np.arange(len(Vf)).reshape(-1, 3)
    mat = trimesh.visual.material.PBRMaterial(baseColorTexture=Image.fromarray(atlas), metallicFactor=0.1, roughnessFactor=0.5)
    tm = trimesh.Trimesh(Vf, Ff, visual=trimesh.visual.TextureVisuals(uv=UV, material=mat), process=False)
    share = {views[j][0]: round(float(((best == j) & ok).mean()), 3) for j in range(len(views))}
    return tm, dict(fits=fits, face_share=share, faces=len(Ff), paint="#%02x%02x%02x" % tuple(int(c) for c in paint))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*", default=list(PROFILE_VIEW))
    ap.add_argument("--iter", type=int, required=True)
    a = ap.parse_args()
    out = ROOT / "data" / "3d" / "cars" / "candidates" / f"iter{a.iter}"
    out.mkdir(parents=True, exist_ok=True)
    nf = out / "notes.json"
    notes = json.loads(nf.read_text()) if nf.exists() else {}
    for m in a.models:
        tm, info = build(m)
        tm.export(out / f"{m}.glb")
        notes[m] = info
        nf.write_text(json.dumps(notes, indent=1))
        print(m, info["face_share"], flush=True)


if __name__ == "__main__":
    main()
