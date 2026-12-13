"""Free-form refinement of a fitted car body (on top of a shape_fit.py loft).

  python tools/car_assets/freeform.py --base 10 --iter 14 [--S 192 --N 80 --steps 1500 --lap 100 --bend 2] Model ...

The loft from iter<base> is resampled at S x N and every vertex gets a 3D offset (left/right symmetric by
construction). The offsets and, gently, the three cameras are fitted by gradient descent (torch) to the car
masks of the three configurator renders:
  * outline vertices (body vertices that project onto the rendered silhouette's edge) are pulled onto the photo
    mask edge (signed distance, squared, Huber), and
  * every photo mask edge pixel pulls its nearest outline vertex onto itself (so the body covers the mask),
  edge pixels explained by the wheels are ignored. Smoothness: Laplacian of the offset field on the S x N grid
  (moves stay smooth) plus bending of the surface itself along the car (removes lumps).
Result: iter<iter>/<Model>_fit.json whose `shape` carries the offsets, so bake.py / match_score.py /
fit_paints.py use it unchanged. IoU is reported the same way as shape_fit.py (GPU silhouette at 1/4 res) and
also at 1/2 res.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image
from scipy.ndimage import binary_dilation, binary_erosion, distance_transform_edt
from scipy.spatial import cKDTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shape_fit as SF  # noqa: E402
from photo_car2 import REF, car_mask  # noqa: E402
from photo_car import PROFILE_VIEW  # noqa: E402

ROOT = SF.ROOT
ROLL = False      # --roll: also fit a camera roll per view
LBW = 2.0         # --lbw: weight of "photo edge pulls nearest outline vertex" (coverage) vs outline-on-edge
BOUND = (0.02, 0.01)   # --bound-x, --bound-y (m): |x| <= W/2 + bx, y <= H + by, |z| <= L/2 (catalogue box)
TRUNC = 0.0       # --trunc: ignore photo edge pixels farther than this (px at 1/ds) from the body outline
torch.set_num_threads(max(1, torch.get_num_threads()))


def iou_at(car, shape, cams, masks, centre, ds):
    old = SF.DS
    SF.DS = ds
    V, F, _ = car.mesh(shape)
    out = []
    for p, m in zip(cams, masks):
        sm = cv2.resize(m.astype(np.uint8), (m.shape[1] // ds, m.shape[0] // ds), interpolation=cv2.INTER_AREA) > 0
        s = SF.sil(V, F, p, centre, sm.shape)
        out.append(float((s & sm).sum() / max((s | sm).sum(), 1)))
    SF.DS = old
    return out


def t_project(V, cam6, centre):
    """torch version of shape_fit.project (full-resolution pixels)."""
    az, el, f, D, cx, cy, roll = cam6
    c = torch.as_tensor(centre, dtype=V.dtype)
    eye = c + D * torch.stack([torch.cos(el) * torch.sin(az), torch.sin(el), torch.cos(el) * torch.cos(az)])
    fwd = c - eye; fwd = fwd / fwd.norm()
    up0 = torch.tensor([0.0, 1.0, 0.0], dtype=V.dtype)
    right = torch.linalg.cross(fwd, up0); right = right / right.norm()
    up = torch.linalg.cross(right, fwd)
    right, up = torch.cos(roll) * right + torch.sin(roll) * up, -torch.sin(roll) * right + torch.cos(roll) * up
    q = V - eye
    x, y, z = q @ right, q @ up, (q @ fwd).clamp_min(1e-3)
    return torch.stack([cx + f * x / z, cy - f * y / z], 1)


def refine(model, base, it, S, N, steps, lap_w, bend_w, ds, cam_lr, log, views=None):
    src = json.loads((ROOT / "data" / "3d" / "cars" / "candidates" / f"iter{base}" / f"{model}_fit.json").read_text())
    SF.K = src["knots"]
    n0 = 6 * SF.K + 1
    loft = np.array(src["shape"][:n0], float)
    prev_off = None
    if len(src["shape"]) > n0 and (int(src["shape"][n0]), int(src["shape"][n0 + 1])) == (S, N):
        prev_off = np.array(src["shape"][n0 + 3:], float).reshape(S, N, 3)
    car = SF.Car(model)
    centre = np.array([0.0, car.H / 2, 0.0])
    cams0 = [np.concatenate([np.array(p, float), [0.0] * (7 - len(p))]) for p in src["cameras"]]
    code = PROFILE_VIEW[model][0].split("_")[1]
    photos = [np.asarray(Image.open(REF / model / f"paint_{code}{suf}.jpg").convert("RGB")) for _, suf, _, _ in SF.VIEWS]
    masks = [car_mask(ph) for ph in photos]
    smask = [cv2.resize(m.astype(np.uint8), (m.shape[1] // ds, m.shape[0] // ds), interpolation=cv2.INTER_AREA) > 0 for m in masks]
    # signed distance to the mask edge (px at 1/ds): + outside, - inside
    sdf = [torch.tensor(distance_transform_edt(~m) - distance_transform_edt(m), dtype=torch.float32) for m in smask]
    edge = [np.argwhere(m & ~binary_erosion(m)) for m in smask]                  # (row, col)

    head = np.array([S, N, 0.0])
    base_shape = np.concatenate([loft, head, np.zeros(S * N * 3)])
    Vb, F = car.body(base_shape)
    nbv = S * N
    V0 = torch.tensor(Vb[:nbv], dtype=torch.float64).reshape(S, N, 3)
    caps = torch.tensor(Vb[nbv:], dtype=torch.float64)
    Fb = F
    Vw, Fw = car.Vw, car.Fw
    # symmetric parametrisation: ring index k and N-k are mirror images (x -> -x)
    H = N // 2 + 1
    half = torch.zeros(S, H, 3, dtype=torch.float64)
    if prev_off is not None:
        half = torch.tensor(prev_off[:, :H], dtype=torch.float64)
    half.requires_grad_(True)
    kk = np.arange(N); src_k = np.where(kk <= N // 2, kk, N - kk)
    sgn = torch.ones(N, 3, dtype=torch.float64); sgn[kk > N // 2, 0] = -1
    onplane = torch.ones(H, 3, dtype=torch.float64); onplane[0, 0] = 0; onplane[N // 2, 0] = 0
    # cameras: small deltas (az, el rad; log f, log D; cx, cy px)
    dcam = torch.zeros(len(cams0), 7, dtype=torch.float64, requires_grad=True)
    cscale = torch.tensor([1e-2, 1e-2, 1e-2, 1e-2, 5.0, 5.0, 1e-2 if ROLL else 0.0], dtype=torch.float64)
    opt = torch.optim.Adam([{"params": [half], "lr": 1e-3}, {"params": [dcam], "lr": cam_lr}])

    bx, by = BOUND
    lo = torch.tensor([-(car.W / 2 + bx), -1.0, -car.L / 2], dtype=torch.float64)
    hi = torch.tensor([car.W / 2 + bx, car.H + by, car.L / 2], dtype=torch.float64)

    def raw_off():
        h = half * onplane
        return h[:, src_k] * sgn

    def full_off():                                  # offsets that keep every vertex inside the catalogue box
        return torch.clamp(V0 + raw_off(), lo, hi) - V0

    def cam_t(j):
        c = torch.as_tensor(cams0[j])
        d = dcam[j] * cscale
        return torch.stack([c[0] + d[0], c[1] + d[1], c[2] * torch.exp(d[2]), c[3] * torch.exp(d[3]), c[4] + d[4], c[5] + d[5],
                            c[6] + d[6]])

    def cam_np(j):
        return cam_t(j).detach().numpy()

    def shape_now():
        return np.concatenate([loft, head, full_off().detach().numpy().reshape(-1)])

    def lap(G):                                       # periodic around (k), clamped along (s)
        up = torch.cat([G[:1], G[:-1]]); dn = torch.cat([G[1:], G[-1:]])
        return G - (up + dn + torch.roll(G, 1, 1) + torch.roll(G, -1, 1)) / 4

    px_per_m = float(np.mean([p[2] / p[3] for p in cams0])) / ds
    i0 = iou_at(car, shape_now(), cams0, masks, centre, SF.DS)
    log(f"  start (iter{base} at {S}x{N}): IoU 1/4 res {[round(v, 4) for v in i0]}")
    rim, nn_idx, keep = [None] * 3, [None] * 3, [None] * 3
    t0 = time.time()
    hist = []
    for step in range(steps + 1):
        V = V0 + full_off()
        if step % 5 == 0:                                   # outline vertices + nearest assignment (non-differentiable)
            Vn = V.detach().reshape(-1, 3).numpy()
            Vall = np.vstack([Vn, caps.numpy(), Vw]); Fall = np.vstack([Fb, Fw + nbv + 2])
            old = SF.DS; SF.DS = ds
            for j in range(len(cams0)):
                p = cam_np(j)
                h, w = smask[j].shape
                sil = SF.sil(Vall, Fall, p, centre, (h, w))
                wsil = binary_dilation(SF.sil(Vw, Fw, p, centre, (h, w)), iterations=3)
                cont = binary_dilation(sil & ~binary_erosion(sil), iterations=1) & ~wsil
                uv = SF.project(Vn, p, centre)[0] / ds
                ix = np.clip(np.round(uv[:, 0]).astype(int), 0, w - 1); iy = np.clip(np.round(uv[:, 1]).astype(int), 0, h - 1)
                r = np.where(cont[iy, ix])[0]
                rim[j] = r
                e = edge[j]
                e = e[~wsil[e[:, 0], e[:, 1]]]
                tree = cKDTree(uv[r])
                d, q = tree.query(e[:, ::-1])
                if TRUNC and step >= 25:                    # edge features far from the body (mirrors, antenna) do not pull
                    ok = d <= TRUNC
                    e, q = e[ok], q[ok]
                keep[j] = (e, r[q])
            SF.DS = old
        loss_fit = 0.0
        use = [j for j in range(len(cams0)) if views is None or SF.VIEWS[j][0] in views]
        for j in use:
            c = cam_t(j)
            Vf = V.reshape(-1, 3)
            uv = t_project(Vf, c, centre) / ds
            h, w = smask[j].shape
            # outline vertices onto the mask edge
            ur = uv[rim[j]]
            g = torch.stack([ur[:, 0] / (w - 1) * 2 - 1, ur[:, 1] / (h - 1) * 2 - 1], 1).float()[None, None]
            sd = torch.nn.functional.grid_sample(sdf[j][None, None], g, align_corners=True)[0, 0, 0].double()
            la = torch.nn.functional.huber_loss(sd, torch.zeros_like(sd), delta=3.0)
            # every mask edge pixel pulls its nearest outline vertex
            e, vi = keep[j]
            tgt = torch.tensor(e[:, ::-1].copy(), dtype=torch.float64)
            lb = torch.nn.functional.huber_loss(uv[vi], tgt, delta=3.0) * LBW
            loss_fit = loss_fit + la + lb
        loss_fit = loss_fit / len(use)
        off = full_off() * px_per_m
        reg_lap = (lap(off) ** 2).sum(-1).mean()
        Vp = V * px_per_m
        bend = ((Vp[2:] - 2 * Vp[1:-1] + Vp[:-2]) ** 2).sum(-1).mean()     # along the car only (lumps)
        loss = loss_fit + lap_w * reg_lap + bend_w * bend + 10 * (dcam ** 2).sum()
        if step % 100 == 0:
            hist.append((step, float(loss_fit.detach()), float(reg_lap.detach()), float(bend.detach())))
            log(f"  step {step:4d}: fit {float(loss_fit):.3f} px2  lap {float(reg_lap):.4f}  bend {float(bend):.3f}  "
                f"max offset {float(full_off().abs().max()) * 1000:.0f} mm  ({time.time() - t0:.0f}s)")
        if step % 250 == 0 and step:                       # checkpoint: a killed run resumes with --base <iter>
            ck = ROOT / "data" / "3d" / "cars" / "candidates" / f"iter{it}"
            ck.mkdir(parents=True, exist_ok=True)
            (ck / f"{model}_fit.json").write_text(json.dumps(dict(
                checkpoint_step=step, base=f"iter{base}", shape=[round(float(v), 5) for v in shape_now()],
                cameras=[[round(float(v), 5) for v in cam_np(j)] for j in range(len(cams0))], knots=SF.K,
                fit_iou={v[0]: None for v in SF.VIEWS})))
        if step == steps:
            break
        opt.zero_grad(); loss.backward(); opt.step()
    shape = shape_now()
    cams = [cam_np(j) for j in range(len(cams0))]
    per4 = iou_at(car, shape, cams, masks, centre, 4)
    per2 = iou_at(car, shape, cams, masks, centre, 2)
    out = ROOT / "data" / "3d" / "cars" / "candidates" / f"iter{it}"
    out.mkdir(parents=True, exist_ok=True)
    SF.OUT_DIR = out
    smalls = [cv2.resize(m.astype(np.uint8), (m.shape[1] // SF.DS, m.shape[0] // SF.DS), interpolation=cv2.INTER_AREA) > 0 for m in masks]
    SF.finish(car, shape, cams, photos, masks, smalls, centre)       # writes the <Model>_<view>_fit.jpg overlays
    rec = dict(fit_iou={SF.VIEWS[i][0]: round(v, 4) for i, v in enumerate(per4)},
               fit_iou_half_res={SF.VIEWS[i][0]: round(v, 4) for i, v in enumerate(per2)},
               base=f"iter{base}", freeform=dict(S=S, N=N, steps=steps, lap=lap_w, bend=bend_w, ds=ds, cam_lr=cam_lr,
                                                 max_offset_mm=round(float(np.abs(shape[n0 + 3:]).max()) * 1000, 1)),
               shape=[round(float(v), 5) for v in shape], cameras=[[round(float(v), 5) for v in p] for p in cams],
               knots=SF.K, history=hist)
    (out / f"{model}_fit.json").write_text(json.dumps(rec))
    Vc = car.body(shape)[0]
    dims = dict(width=round(float(np.ptp(Vc[:, 0])), 3), height=round(float(Vc[:, 1].max()), 3), length=round(float(np.ptp(Vc[:, 2])), 3))
    rec["dims_m"] = dims; rec["catalogue_m"] = dict(width=car.W, height=car.H, length=car.L)
    (out / f"{model}_fit.json").write_text(json.dumps(rec))
    log(f"  dims {dims} (catalogue W {car.W} H {car.H} L {car.L})")
    log(f"  IoU 1/4 res {rec['fit_iou']}  (start {[round(v, 4) for v in i0]})  1/2 res {rec['fit_iou_half_res']}")
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*", default=list(PROFILE_VIEW))
    ap.add_argument("--base", type=int, required=True)
    ap.add_argument("--iter", type=int, required=True)
    ap.add_argument("--S", type=int, default=192)
    ap.add_argument("--N", type=int, default=80)
    ap.add_argument("--steps", type=int, default=1500)
    ap.add_argument("--lap", type=float, default=100.0)
    ap.add_argument("--bend", type=float, default=2.0)
    ap.add_argument("--ds", type=int, default=2)
    ap.add_argument("--cam-lr", type=float, default=1e-2)
    ap.add_argument("--roll", action="store_true")
    ap.add_argument("--trunc", type=float, default=0.0)
    ap.add_argument("--lbw", type=float, default=2.0)
    ap.add_argument("--bound-x", type=float, default=0.02)
    ap.add_argument("--bound-y", type=float, default=0.01)
    ap.add_argument("--views", default=None, help="comma list: fit only these views (diagnostic)")
    a = ap.parse_args()
    globals()["ROLL"] = a.roll
    globals()["TRUNC"] = a.trunc
    globals()["LBW"] = a.lbw
    globals()["BOUND"] = (a.bound_x, a.bound_y)
    for m in a.models:
        print(m, flush=True)
        refine(m, a.base, a.iter, a.S, a.N, a.steps, a.lap, a.bend, a.ds, a.cam_lr, lambda s: print(s, flush=True),
               a.views.split(",") if a.views else None)


if __name__ == "__main__":
    main()
