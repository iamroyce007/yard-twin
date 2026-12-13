"""Fit a car body to the Renault configurator renders, then texture it from them.

  python tools/car_assets/shape_fit.py --iter 7 [--gens 250] [Model ...]

Body: a loft of superellipse cross-sections. Along the car, K control knots each carry roof height,
ground-line height, half-width and roof taper (plus one global squareness exponent). Length, width and height
come from data/models.csv; wheel centres from the traced profile and the catalogue wheelbase.
Cameras: side (azimuth free within +/-6 deg), front 3/4 (132 deg) and rear 3/4 (48 deg) with free elevation,
focal length, distance and image centre.
Fit: CMA-ES minimises the summed (1 - silhouette IoU) over the three renders, shape and cameras together.
Texture: each face takes the render that sees it most head-on and unoccluded; far-side faces use the
mirror image of the near side. Writes the GLB, the fitted parameters and a fit log to candidates/iter<N>/.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import cma
import cv2
import numpy as np
import trimesh
from PIL import Image
from scipy.interpolate import PchipInterpolator

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from photo_car2 import REF, car_mask, fill_background  # noqa: E402
from recon.car_profile import PROFILE_VIEW  # noqa: E402
from recon.cars import STYLES, _interp  # noqa: E402
from twin.catalog import load as catalog  # noqa: E402

K = 20            # control knots along the car (--knots)
S = 96            # loft stations
N = 40            # points per cross-section
DS = 4            # fit at 1/4 resolution
OUT_DIR = Path(".")
SMOOTH = 0.0      # --smooth
INIT = None       # --init: start from another iteration's <Model>_fit.json
SIGMA = 0.3       # --sigma: CMA step size for warm starts
PHOTO = 0.0       # --photo: weight of the cross-view colour-consistency term
VIEWS = [("side", "_side", 90.0, 6.0), ("front34", "_34", 132.0, 0.0), ("rear34", "_rear34", 48.0, 0.0)]


# ------------------------------------------------------------------ geometry
class Car:
    def __init__(self, model: str):
        m = catalog().models[model]
        self.model = model
        self.L, self.W, self.H = m.length_mm / 1000, m.width_mm / 1000, m.height_mm / 1000
        P = json.loads((REF / model / "profile.json").read_text())
        st = STYLES[m.body]
        self.uk = np.linspace(0, 1, K)
        top = np.interp(self.uk, P["u"], P["top"])
        wf = np.array([_interp(st["body"], float(q))[2] for q in self.uk])
        # initial shape: traced roof line, flat sill at 12 % height, style half-widths, 80 % roof taper,
        # lower body 92 % of the widest width, widest point at 45 % of the section height
        self.x0_shape = np.concatenate([top, np.full(K, 0.12), wf, np.full(K, 0.80), np.full(K, 0.92),
                                        np.full(K, 0.45), [0.45]])
        r = P.get("tyre_r_m") or st["wheel_r"]
        wu = [w["u"] for w in P["wheels"]]
        mid = (wu[0] + wu[1]) / 2 * self.L - self.L / 2
        WB = m.wheelbase_mm / 1000
        self.wheels = [(sx, az) for az in (mid - WB / 2, mid + WB / 2) for sx in (-1, 1)]
        self.r = r
        self.Vw, self.Fw, self.kw = self._wheels()

    def _wheels(self, seg=28):
        V, F, kind = [], [], []
        hw = self.W / 2
        for sx, az in self.wheels:
            xo, xi = sx * (hw + 0.01), sx * (hw - 0.20)
            a = 2 * np.pi * np.arange(seg) / seg
            zz, yy = az + self.r * np.cos(a), self.r + self.r * np.sin(a)
            b = len(V)
            V += [(xo, y, z) for y, z in zip(yy, zz)] + [(xi, y, z) for y, z in zip(yy, zz)] + [(xo, self.r, az)]
            c = b + 2 * seg
            for j in range(seg):
                j2 = (j + 1) % seg
                F += [(b + j, b + seg + j, b + j2), (b + j2, b + seg + j, b + seg + j2)]; kind += [2, 2]
                F += [(c, b + j, b + j2)]; kind += [0]
        V, F, kind = np.array(V, float), np.array(F), np.array(kind)
        # hub discs face outwards (+x on the right wheels, -x on the left)
        nr = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
        flip = (kind == 0) & (nr[:, 0] * np.sign(V[F[:, 0], 0]) < 0)
        F[flip] = F[flip][:, [0, 2, 1]]
        return V, F, kind

    def decode(self, x):
        top, bot, wf, tw, bw, hm = (x[i * K:(i + 1) * K] for i in range(6))
        e = x[6 * K]
        top = np.clip(top, 0.15, 1.02); bot = np.clip(bot, 0.03, 0.45)
        bot = np.minimum(bot, top - 0.08)
        return (top, bot, np.clip(wf, 0.3, 1.02), np.clip(tw, 0.3, 1.0), np.clip(bw, 0.5, 1.0),
                np.clip(hm, 0.15, 0.85), float(np.clip(e, 0.15, 1.0)))

    def body(self, x):
        """Lofted body. If x carries more than the 6K+1 loft parameters, the rest is a free-form layer:
        [S, N, 0] then S*N*3 per-vertex offsets (m) added to the loft resampled at that S x N (freeform.py)."""
        x = np.asarray(x, float)
        n0 = 6 * K + 1
        S, N = globals()["S"], globals()["N"]
        off = None
        if len(x) > n0:
            S, N = int(x[n0]), int(x[n0 + 1])
            off = x[n0 + 3: n0 + 3 + S * N * 3].reshape(S * N, 3)
            x = x[:n0]
        top, bot, wf, tw, bw, hm, e = self.decode(x)
        us = np.linspace(0, 1, S)
        T = PchipInterpolator(self.uk, top)(us) * self.H
        B = PchipInterpolator(self.uk, bot)(us) * self.H
        Wf = PchipInterpolator(self.uk, wf)(us) * self.W / 2
        Tw = PchipInterpolator(self.uk, tw)(us)[:, None]
        Bw = PchipInterpolator(self.uk, bw)(us)[:, None]
        Hm = PchipInterpolator(self.uk, hm)(us)[:, None]
        z = -self.L / 2 + us * self.L
        a = 2 * np.pi * np.arange(N) / N
        s, c = np.sin(a), -np.cos(a)
        f = ((c + 1) / 2)[None]
        # width profile up the section: lower-body width -> widest at Hm -> roof taper
        prof = np.where(f < Hm, Bw + (1 - Bw) * f / Hm, 1 + (Tw - 1) * (f - Hm) / (1 - Hm))
        X = Wf[:, None] * prof * (np.sign(s) * np.abs(s) ** e)[None]
        Y = B[:, None] + (T - B)[:, None] * (0.5 + 0.5 * np.sign(c) * np.abs(c) ** e)[None]
        V = np.stack([X, Y, np.repeat(z[:, None], N, 1)], -1).reshape(-1, 3)
        if off is not None:
            V = V + off
        i = np.arange(S - 1)[:, None] * N
        k = np.arange(N)[None]
        a_, b_ = i + k, i + (k + 1) % N
        c_, d_ = a_ + N, b_ + N
        F = np.concatenate([np.stack([a_, c_, b_], -1).reshape(-1, 3), np.stack([b_, c_, d_], -1).reshape(-1, 3)])
        cf, cb = len(V), len(V) + 1
        V = np.vstack([V, [0, (T[0] + B[0]) / 2, z[0]], [0, (T[-1] + B[-1]) / 2, z[-1]]])
        if off is not None:                               # caps follow their ring
            V[cf] += off[:N].mean(0) * [0, 1, 1]; V[cb] += off[-N:].mean(0) * [0, 1, 1]
        kk = np.arange(N)
        F = np.vstack([F, np.stack([np.full(N, cf), kk, (kk + 1) % N], 1),
                       np.stack([np.full(N, cb), (S - 1) * N + kk, (S - 1) * N + (kk + 1) % N], 1)])
        # wind outwards from the car centre
        P0, P1, P2 = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
        nr = np.cross(P1 - P0, P2 - P0)
        ctr = (P0 + P1 + P2) / 3
        out = np.stack([ctr[:, 0] / self.W, (ctr[:, 1] - self.H / 2) / self.H, ctr[:, 2] / self.L], 1)
        flip = (nr * out).sum(1) < 0
        F[flip] = F[flip][:, [0, 2, 1]]
        return V, F

    def mesh(self, x):
        V, F = self.body(x)
        n = len(V)
        return (np.vstack([V, self.Vw]), np.vstack([F, self.Fw + n]),
                np.concatenate([np.zeros(len(F), int), self.kw]))


# ------------------------------------------------------------------ cameras
def cam(p, centre):
    """p = (az, el, f, D, cx, cy[, roll]); roll (rad, optional, default 0) turns the image about the view axis."""
    az, el, f, D, cx, cy = p[:6]
    roll = float(p[6]) if len(p) > 6 else 0.0
    eye = centre + D * np.array([math.cos(el) * math.sin(az), math.sin(el), math.cos(el) * math.cos(az)])
    fwd = centre - eye; fwd /= np.linalg.norm(fwd)
    right = np.cross(fwd, [0, 1, 0]); right /= np.linalg.norm(right)
    up = np.cross(right, fwd)
    if roll:
        right, up = math.cos(roll) * right + math.sin(roll) * up, -math.sin(roll) * right + math.cos(roll) * up
    return eye, np.stack([right, up, fwd]), f, cx, cy


def project(V, p, centre):
    eye, R, f, cx, cy = cam(p, centre)
    c = (V - eye) @ R.T
    z = np.maximum(c[:, 2], 1e-3)
    return np.stack([cx + f * c[:, 0] / z, cy - f * c[:, 1] / z], 1), c[:, 2]


_GL = {}


def sil(V, F, p, centre, shape):
    """Filled silhouette at `shape` (already downscaled by DS), rendered on the GPU."""
    import moderngl
    if "ctx" not in _GL:
        c = moderngl.create_standalone_context()
        _GL["ctx"] = c
        _GL["prog"] = c.program(vertex_shader="#version 330\nin vec2 p; void main(){gl_Position=vec4(p,0.,1.);}",
                                fragment_shader="#version 330\nout vec4 o; void main(){o=vec4(1.);}")
    c = _GL["ctx"]
    h, w = shape
    key = ("fbo", w, h)
    if key not in _GL:
        _GL[key] = c.simple_framebuffer((w, h), components=1)
    fbo = _GL[key]
    uv, z = project(V, p, centre)
    uv = uv / DS
    ndc = np.stack([2 * uv[:, 0] / w - 1, 1 - 2 * uv[:, 1] / h], 1).astype("f4")
    data = ndc[F].reshape(-1, 2)
    vbo = c.buffer(data.tobytes())
    vao = c.vertex_array(_GL["prog"], [(vbo, "2f", "p")])
    fbo.use(); fbo.clear(0.0)
    vao.render(moderngl.TRIANGLES)
    img = np.frombuffer(fbo.read(components=1), np.uint8).reshape(h, w)[::-1]
    vao.release(); vbo.release()
    return img > 0


# ------------------------------------------------------------------ fit
def fit(car: Car, gens: int, log):
    code = PROFILE_VIEW[car.model][0].split("_")[1]
    photos, masks, smalls, cam0 = [], [], [], []
    for name, suf, az, _ in VIEWS:
        img = np.asarray(Image.open(REF / car.model / f"paint_{code}{suf}.jpg").convert("RGB"))
        m = car_mask(img)
        photos.append(img); masks.append(m)
        smalls.append(cv2.resize(m.astype(np.uint8), (m.shape[1] // DS, m.shape[0] // DS), interpolation=cv2.INTER_AREA) > 0)
        ys, xs = np.where(m)
        f = 4000.0
        cam0.append(np.array([math.radians(az), 0.12, f, f * car.L * 1.05 / np.ptp(xs), (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2]))
    centre = np.array([0.0, car.H / 2, 0.0])
    nshape = len(car.x0_shape)
    sphotos = [cv2.GaussianBlur(cv2.resize(ph, (sm.shape[1], sm.shape[0]), interpolation=cv2.INTER_AREA).astype(np.float32),
                                (0, 0), 1.5) for ph, sm in zip(photos, smalls)]
    nb = len(car.body(car.x0_shape)[1])
    # optimiser space: shape params as is; per camera (daz, el, log f, log D, cx/100, cy/100)
    def enc_cam(p, az0):
        return [math.degrees(p[0]) - az0, p[1] * 5, math.log(p[2]), math.log(p[3]), p[4] / 100, p[5] / 100]

    def dec_cam(q, az0, span):
        daz = float(np.clip(q[0], -span, span)) if span else 0.0
        return np.array([math.radians(az0 + daz), float(np.clip(q[1] / 5, -0.05, 0.6)), math.exp(q[2]), math.exp(q[3]), q[4] * 100, q[5] * 100])

    x0 = list(car.x0_shape)
    for (name, _, az, _), p in zip(VIEWS, cam0):
        x0 += enc_cam(p, az)
    x0 = np.array(x0)

    def split(x):
        cams = [dec_cam(x[nshape + 6 * i: nshape + 6 * i + 6], az, span) for i, (_, _, az, span) in enumerate(VIEWS)]
        return x[:nshape], cams

    def loss(x):
        xs, cams = split(x)
        V, F, _ = car.mesh(xs)
        # smoothness: penalise wiggles (second differences) along the car in every shape channel
        tot = SMOOTH * sum(float((np.diff(xs[i * K:(i + 1) * K], 2) ** 2).sum()) for i in range(6)) * len(VIEWS)
        for p, sm in zip(cams, smalls):
            s = sil(V, F, p, centre, sm.shape)
            tot += 1 - (s & sm).sum() / max((s | sm).sum(), 1)
        if PHOTO:
            tot += PHOTO * photo_term(car, V, F, nb, cams, sphotos, smalls, centre)[0] * len(VIEWS)
        return tot / len(VIEWS)

    # first: cameras only (shape fixed), then everything
    sig = np.concatenate([np.full(nshape, 0.03), np.tile([1.0, 0.3, 0.05, 0.05, 0.3, 0.3], len(VIEWS))])
    t0 = time.time()
    l0 = loss(x0)
    mask_cam = np.concatenate([np.zeros(nshape, bool), np.ones(6 * len(VIEWS), bool)])
    def run(x, free, iters, sigma):
        def l(sub):
            y = x.copy(); y[free] = sub; return loss(y)
        es = cma.CMAEvolutionStrategy(x[free], sigma, dict(CMA_stds=sig[free] / sigma, maxiter=iters, verbose=-9, seed=1))
        es.optimize(l)
        if es.result.fbest >= loss(x):
            return x, loss(x)
        y = x.copy(); y[free] = es.result.xbest
        return y, es.result.fbest
    if INIT is not None:
        prev = json.loads((ROOT / "data" / "3d" / "cars" / "candidates" / f"iter{INIT}" / f"{car.model}_fit.json").read_text())
        xi = list(prev["shape"])
        for (name, _, az, _), p in zip(VIEWS, prev["cameras"]):
            xi += enc_cam(np.array(p), az)
        xw = np.array(xi)
        lw = loss(xw)
        Vw, Fw, _ = car.mesh(xw[:nshape])
        log(f"  warm start from iter{INIT}: loss {lw:.4f}; photo pairs {photo_term(car, Vw, Fw, nb, split(xw)[1], sphotos, smalls, centre)[1]}")
        x2, l2 = run(xw, np.ones(len(xw), bool), gens, SIGMA)
        xs, cams = split(x2)
        V2, F2, _ = car.mesh(xs)
        log(f"  after: loss {l2:.4f}; photo pairs {photo_term(car, V2, F2, nb, cams, sphotos, smalls, centre)[1]}  ({time.time() - t0:.0f}s)")
        return finish(car, xs, cams, photos, masks, smalls, centre)
    # per-view camera fit first (Nelder-Mead from a small grid), shape fixed
    from scipy.optimize import minimize
    V0, F0, _ = car.mesh(car.x0_shape)
    x1 = x0.copy()
    for i, ((name, _, az, span), sm) in enumerate(zip(VIEWS, smalls)):
        sl = slice(nshape + 6 * i, nshape + 6 * i + 6)
        def lv(q, sl=sl, sm=sm, az=az, span=span):
            s = sil(V0, F0, dec_cam(q, az, span), centre, sm.shape)
            return 1 - (s & sm).sum() / max((s | sm).sum(), 1)
        best = None
        for el in (0.0, 0.5, 1.0):
            for lf in (math.log(2500.0), math.log(4000.0), math.log(6000.0)):
                q = x0[sl].copy(); q[1] = el; q[3] += lf - q[2]; q[2] = lf
                v = lv(q)
                if best is None or v < best[0]:
                    best = (v, q)
        r = minimize(lv, best[1], method="Nelder-Mead", options=dict(maxiter=1500, xatol=1e-4, fatol=1e-6))
        x1[sl] = r.x if r.fun < best[0] else best[1]
    l1 = loss(x1)
    log(f"  cameras only: mean IoU {1 - l0:.3f} -> {1 - l1:.3f}  ({time.time() - t0:.0f}s)")
    x2, l2 = run(x1, np.ones(len(x1), bool), gens, 1.0)
    log(f"  shape+cameras: mean IoU {1 - l1:.3f} -> {1 - l2:.3f}  ({time.time() - t0:.0f}s)")
    xs, cams = split(x2)
    return finish(car, xs, cams, photos, masks, smalls, centre)


def finish(car, xs, cams, photos, masks, smalls, centre):
    per = []
    V, F, _ = car.mesh(xs)
    for p, sm in zip(cams, smalls):
        s = sil(V, F, p, centre, sm.shape)
        per.append(float((s & sm).sum() / max((s | sm).sum(), 1)))
    for (name, *_), p, m, ph in zip(VIEWS, cams, masks, photos):
        s = sil(V, F, p, centre, (m.shape[0] // DS, m.shape[1] // DS))
        s = cv2.resize(s.astype(np.uint8), m.shape[::-1], interpolation=cv2.INTER_NEAREST) > 0
        o = (ph // 2).copy(); o[m & ~s] = (0, 200, 0); o[s & ~m] = (220, 0, 0)
        Image.fromarray(o).resize((640, 480)).save(OUT_DIR / f"{car.model}_{name}_fit.jpg")
    return xs, cams, photos, masks, centre, per


# ------------------------------------------------------------------ texture
def depth_map(V, F, p, centre, shape):
    """Camera-space depth of the nearest surface at every photo pixel (GPU, depth-tested)."""
    import moderngl
    sil(V, F[:1], p, centre, (8, 8))                           # make sure the shared context exists
    c = _GL["ctx"]
    if "dprog" not in _GL:
        _GL["dprog"] = c.program(
            vertex_shader="#version 330\nin vec4 clip; in float d; out float vd; void main(){gl_Position=clip; vd=d;}",
            fragment_shader="#version 330\nin float vd; out float o; void main(){o=vd;}")
    h, w = shape
    eye, R, f, cx, cy = cam(p, centre)
    cc = (V - eye) @ R.T
    z = np.maximum(cc[:, 2], 1e-3)
    u = cx + f * cc[:, 0] / z; v = cy - f * cc[:, 1] / z
    near, far = 0.5, 80.0
    zn = (z - near) / (far - near) * 2 - 1
    clip = np.stack([(2 * u / w - 1) * z, (1 - 2 * v / h) * z, zn * z, z], 1)
    data = np.hstack([clip[F].reshape(-1, 4), z[F].reshape(-1, 1)]).astype("f4")
    vbo = c.buffer(data.tobytes())
    vao = c.vertex_array(_GL["dprog"], [(vbo, "4f 1f", "clip", "d")])
    col = c.texture((w, h), 1, dtype="f4"); dep = c.depth_renderbuffer((w, h))
    fbo = c.framebuffer([col], dep)
    fbo.use(); c.enable(moderngl.DEPTH_TEST); c.disable(moderngl.CULL_FACE)
    fbo.clear(1e9, 0, 0, 0, depth=1.0)
    vao.render(moderngl.TRIANGLES)
    out = np.frombuffer(fbo.read(components=1, dtype="f4"), np.float32).reshape(h, w)[::-1].copy()
    for o in (vao, vbo, col, dep, fbo):
        o.release()
    c.disable(moderngl.DEPTH_TEST)
    return out


def depth_fast(V, F, p, centre, shape):
    """depth_map with cached GPU buffers (used inside the fit loss)."""
    import moderngl
    sil(V, F[:1], p, centre, (8, 8))
    c = _GL["ctx"]
    if "dprog" not in _GL:
        depth_map(V, F[:1], p, centre, (8, 8))
    h, w = shape
    key = ("dfbo", w, h)
    if key not in _GL:
        col = c.texture((w, h), 1, dtype="f4"); dep = c.depth_renderbuffer((w, h))
        _GL[key] = (c.framebuffer([col], dep), col, dep)
    fbo = _GL[key][0]
    eye, R, f, cx, cy = cam(p, centre)
    cc = (V - eye) @ R.T
    z = np.maximum(cc[:, 2], 1e-3)
    u = cx + f * cc[:, 0] / z; v = cy - f * cc[:, 1] / z
    near, far = 0.5, 80.0
    zn = (z - near) / (far - near) * 2 - 1
    clip = np.stack([(2 * u / w - 1) * z, (1 - 2 * v / h) * z, zn * z, z], 1)
    data = np.hstack([clip[F].reshape(-1, 4), z[F].reshape(-1, 1)]).astype("f4")
    vbo = c.buffer(data.tobytes())
    vao = c.vertex_array(_GL["dprog"], [(vbo, "4f 1f", "clip", "d")])
    fbo.use(); c.enable(moderngl.DEPTH_TEST); c.disable(moderngl.CULL_FACE)
    fbo.clear(1e9, 0, 0, 0, depth=1.0)
    vao.render(moderngl.TRIANGLES)
    out = np.frombuffer(fbo.read(components=1, dtype="f4"), np.float32).reshape(h, w)[::-1]
    vao.release(); vbo.release()
    c.disable(moderngl.DEPTH_TEST)
    return out


def small_cam(p):
    q = np.array(p, float).copy(); q[2] /= DS; q[4] /= DS; q[5] /= DS
    return q


def photo_term(car, V, F, nb, cams, sphotos, smalls, centre):
    """Cross-view colour consistency: body points that two photos both see directly should have the same
    (blurred) colour in both. Returns the weighted mean |dRGB|/255 over view pairs, and per-pair values."""
    Fb = F[:nb]
    P0, P1, P2 = V[Fb[:, 0]], V[Fb[:, 1]], V[Fb[:, 2]]
    cen = (P0 + P1 + P2) / 3
    nrm = np.cross(P1 - P0, P2 - P0)
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    cols, wts = [], []
    for p, ph, sm in zip(cams, sphotos, smalls):
        q = small_cam(p)
        h, w = sm.shape
        dm = depth_fast(V, F, q, centre, (h, w))
        uv, z = project(cen, q, centre)
        eye = cam(q, centre)[0]
        d = eye - cen; d /= np.linalg.norm(d, axis=1, keepdims=True)
        facing = (nrm * d).sum(1)
        xi = np.clip(uv[:, 0], 0, w - 1.001); yi = np.clip(uv[:, 1], 0, h - 1.001)
        ix, iy = xi.astype(int), yi.astype(int)
        inside = (uv[:, 0] >= 0) & (uv[:, 0] < w - 1) & (uv[:, 1] >= 0) & (uv[:, 1] < h - 1)
        vis = inside & (np.abs(dm[iy, ix] - z) < 0.02 + 0.01 * z) & sm[iy, ix] & (facing > 0.25)
        fx, fy = (xi - ix)[:, None], (yi - iy)[:, None]
        c = (ph[iy, ix] * (1 - fx) * (1 - fy) + ph[iy, ix + 1] * fx * (1 - fy) +
             ph[iy + 1, ix] * (1 - fx) * fy + ph[iy + 1, ix + 1] * fx * fy)
        cols.append(c); wts.append(np.where(vis, facing, 0.0))
    per = []
    tot, n = 0.0, 0
    for a in range(len(cams)):
        for b in range(a + 1, len(cams)):
            wgt = np.minimum(wts[a], wts[b])
            if wgt.sum() < 1.0:
                per.append(None); continue
            e = float((np.abs(cols[a] - cols[b]).mean(1) * wgt).sum() / wgt.sum()) / 255
            per.append(round(e, 4)); tot += e; n += 1
    return (tot / n if n else 0.0), per


def texture(car: Car, xs, cams, photos, masks, centre):
    V, F, kind = car.mesh(xs)
    nrm = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    cen = V[F].mean(1)
    mir = np.array([-1.0, 1.0, 1.0])
    # two candidates per face and view: the face itself, or its mirror twin (the car is left/right symmetric);
    # the twin is used only when no photo sees the face itself
    score = np.full((len(F), len(VIEWS), 2), -1.0)
    for j, p in enumerate(cams):
        eye = cam(p, centre)[0]
        h, w = photos[j].shape[:2]
        depth = depth_map(V, F, p, centre, (h, w))
        bias = 0.25 if VIEWS[j][0] == "side" else 0.0
        for t, (cc, nn) in enumerate(((cen, nrm), (cen * mir, nrm * mir))):
            d = eye - cc; dist = np.linalg.norm(d, axis=1); d /= dist[:, None]
            facing = (nn * d).sum(1)
            uv, zc = project(cc, p, centre)
            inside = (uv[:, 0] >= 0) & (uv[:, 0] < w) & (uv[:, 1] >= 0) & (uv[:, 1] < h)
            ui = np.clip(np.round(uv).astype(int), 0, [w - 1, h - 1])
            vis = inside & (zc <= depth[ui[:, 1], ui[:, 0]] + 0.04)
            oncar = masks[j][ui[:, 1], ui[:, 0]]
            sc = facing + bias + np.where(oncar, 0.5, 0.0) - (2.0 if t else 0.0)   # direct always beats mirrored
            score[:, j, t] = np.where(vis & (facing > 0.05), sc, -9.0)
    flat = score.reshape(len(F), -1)
    pick = flat.argmax(1); ok = flat.max(1) > -8.0
    best, twin = pick // 2, pick % 2 == 1
    hs = [ph.shape[0] for ph in photos]; ws = [ph.shape[1] for ph in photos]
    AW, AH = sum(ws), max(hs) + 32
    atlas = np.full((AH, AW, 3), 22, np.uint8)
    offs = np.cumsum([0] + ws)
    for j, ph in enumerate(photos):
        atlas[: hs[j], offs[j]: offs[j] + ws[j]] = fill_background(ph, masks[j])
    # paint swatch: median of the side photo's lower door
    m0 = masks[0]; ys, xs_ = np.where(m0)
    y0, y1, x0, x1 = ys.min(), ys.max(), xs_.min(), xs_.max()
    door = photos[0][int(y0 + 0.50 * (y1 - y0)): int(y0 + 0.62 * (y1 - y0)), int(x0 + 0.40 * (x1 - x0)): int(x0 + 0.60 * (x1 - x0))]
    paint = np.median(door.reshape(-1, 3), 0).astype(np.uint8)
    atlas[max(hs):, :100] = 16; atlas[max(hs):, 100:200] = paint
    UV = np.zeros((len(F), 3, 2))
    Vm = V * mir
    for j, p in enumerate(cams):
        for t, VV in ((False, V), (True, Vm)):
            sel = ok & (best == j) & (twin == t)
            uv, _ = project(VV, p, centre)
            UV[sel] = uv[F[sel]] + [offs[j], 0]
    UV[~ok] = [150, max(hs) + 16]
    UV[kind == 2] = [50, max(hs) + 16]
    UV = UV.reshape(-1, 2)
    UV[:, 0] /= (AW - 1); UV[:, 1] = 1 - UV[:, 1] / (AH - 1)
    Vf = V[F].reshape(-1, 3); Ff = np.arange(len(Vf)).reshape(-1, 3)
    mat = trimesh.visual.material.PBRMaterial(baseColorTexture=Image.fromarray(atlas), metallicFactor=0.1, roughnessFactor=0.5)
    tm = trimesh.Trimesh(Vf, Ff, visual=trimesh.visual.TextureVisuals(uv=UV, material=mat), process=False)
    share = {VIEWS[j][0]: round(float((ok & (best == j)).mean()), 3) for j in range(len(VIEWS))}
    share["untextured"] = round(float((~ok).mean()), 3)
    return tm, share


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*", default=list(PROFILE_VIEW))
    ap.add_argument("--iter", type=int, required=True)
    ap.add_argument("--gens", type=int, default=250)
    ap.add_argument("--knots", type=int, default=K)
    ap.add_argument("--smooth", type=float, default=0.0)
    ap.add_argument("--init", type=int, default=None)
    ap.add_argument("--photo", type=float, default=0.0)
    ap.add_argument("--sigma", type=float, default=0.3)
    ap.add_argument("--retexture", action="store_true", help="reuse <Model>_fit.json, only rebuild the texture")
    a = ap.parse_args()
    globals()["K"] = a.knots
    globals()["SMOOTH"] = a.smooth
    globals()["INIT"] = a.init
    globals()["PHOTO"] = a.photo
    globals()["SIGMA"] = a.sigma
    out = ROOT / "data" / "3d" / "cars" / "candidates" / f"iter{a.iter}"
    out.mkdir(parents=True, exist_ok=True)
    global OUT_DIR
    OUT_DIR = out
    nf = out / "notes.json"
    notes = json.loads(nf.read_text()) if nf.exists() else {}
    for m in a.models:
        print(m, flush=True)
        if a.retexture:
            prev = json.loads((out / f"{m}_fit.json").read_text())
            globals()["K"] = prev["knots"]
            car = Car(m)
            xs, cams = np.array(prev["shape"]), [np.array(c) for c in prev["cameras"]]
            code = PROFILE_VIEW[m][0].split("_")[1]
            photos = [np.asarray(Image.open(REF / m / f"paint_{code}{suf}.jpg").convert("RGB")) for _, suf, _, _ in VIEWS]
            masks = [car_mask(ph) for ph in photos]
            centre = np.array([0.0, car.H / 2, 0.0])
            per = [prev["fit_iou"][v[0]] for v in VIEWS]
        else:
            car = Car(m)
            xs, cams, photos, masks, centre, per = fit(car, a.gens, lambda s: print(s, flush=True))
        tm, share = texture(car, xs, cams, photos, masks, centre)
        tm.export(out / f"{m}.glb")
        rec = dict(fit_iou={VIEWS[i][0]: round(v, 4) for i, v in enumerate(per)}, face_share=share,
                        shape=[round(float(v), 4) for v in xs],
                        cameras=[[round(float(v), 4) for v in p] for p in cams], knots=K)
        (out / f"{m}_fit.json").write_text(json.dumps(rec, indent=1))     # per model: parallel runs are safe
        notes = {}
        for fj in sorted(out.glob("*_fit.json")):
            notes[fj.name[:-9]] = json.loads(fj.read_text())
        nf.write_text(json.dumps(notes, indent=1))
        print("  fit IoU", rec["fit_iou"], "faces from", share, flush=True)


if __name__ == "__main__":
    main()
