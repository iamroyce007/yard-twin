"""Slot method 1: painted lines (spec 3.1.1).

Works on the emptiest image date(s), where the white slot dividers are visible (at 0.58 m GSD a
10-15 cm line is a faint 1-px ridge; it shows clearly on empty asphalt and not at all under cars).

Per 32 m window (stride 16 m) inside the yard boundary:
1. white-ridge response = white top-hat of luminance (3 px), low saturation, thresholded
2. grid orientation from the window's gradient field (4-theta averaging)
3. the along-row axis u is the axis along which ridge pixels repeat with a period in the slot-pitch
   range (Rayleigh periodicity); dividers are at u = phase + k * pitch
4. rows = bands across u (along v) where the divider positions are densely covered (3.5-6.5 m long)
5. a slot centre is accepted between two adjacent dividers that are both visible in that band

Output: list of dict(x, y, heading_deg (car length axis bearing), pitch_m, depth_m, window, score)
in UTM. Duplicate centres from overlapping windows are merged (< 1 m).
"""
from __future__ import annotations

import math

import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.features import geometry_mask
from scipy import ndimage as ndi
from scipy.spatial import cKDTree

from .common import config
from .slots import periodicity

WIN_M, STRIDE_M = 32.0, 16.0


def ridge_response(img: np.ndarray) -> np.ndarray:
    a = img.astype(np.float32)
    L = a.mean(2)
    sat = a.max(2) - a.min(2)
    th = L - ndi.grey_opening(L, size=(3, 3))
    return np.where(sat < 45, th, 0)


def orientation(L: np.ndarray) -> tuple[float, float]:
    Ls = ndi.gaussian_filter(L, 0.8)
    gx, gy = ndi.sobel(Ls, 1), ndi.sobel(Ls, 0)
    mag = np.hypot(gx, gy)
    ang = np.arctan2(-gy, gx)
    c, s = (mag * np.cos(4 * ang)).sum(), (mag * np.sin(4 * ang)).sum()
    return (math.degrees(math.atan2(s, c)) / 4) % 90, float(math.hypot(c, s) / max(mag.sum(), 1e-6))


def detect(tif, boundary_utm, utm_epsg: int, thresh: float = 7.0, min_power: float = 0.3) -> list[dict]:
    cfg = config()["slots"]
    lo, hi = cfg["pitch_range_m"][0], 3.0
    with rasterio.open(tif) as src:
        img = src.read().transpose(1, 2, 0)
        T = src.transform
    to3857 = Transformer.from_crs(utm_epsg, 3857, always_xy=True)
    toutm = Transformer.from_crs(3857, utm_epsg, always_xy=True)
    import shapely
    b3857 = shapely.transform(boundary_utm, lambda xy: np.column_stack(to3857.transform(xy[:, 0], xy[:, 1])))
    inside = geometry_mask([b3857], out_shape=img.shape[:2], transform=T, invert=True)
    R = ridge_response(img)
    Lfull = img.astype(np.float32).mean(2)
    px = abs(T.a)
    gsd = None
    H, W = R.shape
    out = []
    # pixel -> utm for the whole grid is expensive; do it per window
    minx, miny, maxx, maxy = boundary_utm.bounds
    xs = np.arange(minx, maxx, STRIDE_M)
    ys = np.arange(miny, maxy, STRIDE_M)
    inv = ~T
    for x0 in xs:
        for y0 in ys:
            cx, cy = x0 + WIN_M / 2, y0 + WIN_M / 2
            ex, ey = to3857.transform(cx, cy)
            c, r = inv * (ex, ey)
            if gsd is None:
                ex2, _ = to3857.transform(cx + 100, cy)
                gsd = 100 / ((ex2 - ex) / px)          # metres per pixel on the ground
            half = int(WIN_M / 2 / gsd)
            r0, r1, c0, c1 = int(r) - half, int(r) + half, int(c) - half, int(c) + half
            if r0 < 0 or c0 < 0 or r1 >= H or c1 >= W:
                continue
            if inside[r0:r1, c0:c1].mean() < 0.4:
                continue
            Rw = R[r0:r1, c0:c1]
            mask = (Rw > thresh) & inside[r0:r1, c0:c1]
            if mask.sum() < 60 or mask.mean() > 0.3:          # too few ridges, or too many (texture / cars)
                continue
            theta, strength = orientation(Lfull[r0:r1, c0:c1])
            if strength < 0.05:
                continue
            rr, cc = np.nonzero(mask)
            # pixel -> ground metres relative to window centre (x east, y north)
            gx = (cc - half) * gsd
            gy = -(rr - half) * gsd
            best = None
            for ax in (theta, theta + 90):
                t = math.radians(ax)
                u = gx * math.cos(t) + gy * math.sin(t)
                P, pw = periodicity(u, lo, hi)
                if not np.isfinite(P):
                    continue
                # reject the 2.5 m harmonic of 5 m row-end lines: true dividers at period P have ~zero
                # Rayleigh power at 2P (alternating phase); lines spaced 2P apart have high power there
                pw2 = abs(np.exp(2j * np.pi * u / (2 * P)).mean())
                if pw2 > 0.6 * pw:
                    continue
                if best is None or pw > best[1]:
                    best = (P, pw, ax, u)
            if best is None or best[1] < min_power:
                continue
            P, pw, ax, u = best
            t = math.radians(ax)
            v = -gx * math.sin(t) + gy * math.cos(t)
            vb = math.degrees(math.atan2(-math.sin(t), math.cos(t))) % 180   # car length axis bearing
            # rows: each band across v gets its own divider phase (rows are offset from each other)
            BH = 2.0                                                          # half band height (m)
            vcs = np.arange(-WIN_M / 2 + BH, WIN_M / 2 - BH + 1e-9, 0.5)
            pows, phs, ns = [], [], []
            for vc in vcs:
                sel = np.abs(v - vc) <= BH
                if sel.sum() < 25:
                    pows.append(0.0); phs.append(0.0); ns.append(0)
                    continue
                z = np.exp(2j * np.pi * u[sel] / P).mean()
                pows.append(abs(z)); phs.append(np.angle(z) / (2 * np.pi) * P); ns.append(int(sel.sum()))
            pows = np.array(pows)
            for bi in range(len(vcs)):
                if pows[bi] < 0.35:
                    continue
                nb = np.abs(vcs - vcs[bi]) <= 2.5
                if pows[bi] < pows[nb].max():
                    continue                                                  # not the row centre
                vc, phase = vcs[bi], phs[bi]
                sel = np.abs(v - vc) <= BH
                k = np.round((u[sel] - phase) / P)
                on = np.abs(u[sel] - (phase + k * P)) <= 0.45
                ks, cnt = np.unique(k[on], return_counts=True)
                vis = set(ks[cnt >= 2].tolist())
                if len(vis) < 3:
                    continue
                # a painted row is continuous: bridge runs of up to 2 faded dividers between visible ones
                lo_k, hi_k = min(vis), max(vis)
                gap_ok = set()
                run = []
                for kk in range(int(lo_k), int(hi_k) + 1):
                    if kk in vis:
                        if len(run) <= 2:
                            gap_ok.update(run)
                        run = []
                    else:
                        run.append(kk)
                divs = vis | gap_ok
                for kk in sorted(divs):
                    if kk + 1 not in divs:
                        continue
                    um = phase + (kk + 0.5) * P
                    if abs(um) > WIN_M / 2 - 1:
                        continue
                    lx = cx + um * math.cos(t) - vc * math.sin(t)
                    ly = cy + um * math.sin(t) + vc * math.cos(t)
                    out.append(dict(x=lx, y=ly, heading_deg=round(vb, 1), pitch_m=round(P, 2),
                                    depth_m=2 * BH, score=round(float(pows[bi]), 3)))
    if not out:
        return []
    xy = np.array([[o["x"], o["y"]] for o in out])
    kd = cKDTree(xy)
    taken = np.zeros(len(out), bool)
    merged = []
    order = np.argsort([-o["score"] for o in out])
    for i in order:
        if taken[i]:
            continue
        nb = kd.query_ball_point(xy[i], 1.0)
        taken[nb] = True
        m = dict(out[i])
        m["x"], m["y"] = float(xy[nb, 0].mean()), float(xy[nb, 1].mean())
        m["windows"] = len(nb)
        merged.append(m)
    return merged
