"""Co-register image versions against a reference (sub-pixel phase correlation on a window grid).

A robust translation is fitted per version (median of window shifts). The residual is the
median absolute deviation of the window shifts from that translation, in metres: it tells
whether a single translation is enough (spec: residual < 1 m). An affine fit is also reported
for diagnosis, but only the translation is applied: at 0.58 m GSD over 1.5 km the affine terms
are below the noise.
"""
from __future__ import annotations

import numpy as np
from skimage.registration import phase_cross_correlation


def _gray(img: np.ndarray) -> np.ndarray:
    return img.astype(np.float32).mean(2)


def register(ref: np.ndarray, mov: np.ndarray, gsd_m: float, win: int = 384, grid: int = 4) -> dict:
    """Return dict(dx_px, dy_px, residual_m, n_windows, windows=[...]).
    (dx, dy) is the shift to ADD to coordinates measured in `mov` to land in `ref` pixel space."""
    A, B = _gray(ref), _gray(mov)
    H, W = A.shape
    out = []
    for gy in np.linspace(win, H - 2 * win, grid).astype(int):
        for gx in np.linspace(win, W - 2 * win, grid).astype(int):
            a, b = A[gy:gy + win, gx:gx + win], B[gy:gy + win, gx:gx + win]
            if a.std() < 5 or b.std() < 5 or (b == 0).mean() > 0.2 or (a == 0).mean() > 0.2:
                continue
            shift, err, _ = phase_cross_correlation(a, b, upsample_factor=10, normalization=None)
            out.append((gx + win / 2, gy + win / 2, float(shift[1]), float(shift[0]), float(err)))
    if not out:
        return dict(dx_px=0.0, dy_px=0.0, residual_m=float("nan"), n_windows=0, windows=[])
    w = np.array(out)
    dx, dy = np.median(w[:, 2]), np.median(w[:, 3])
    dev = np.hypot(w[:, 2] - dx, w[:, 3] - dy)
    keep = dev <= max(3 * np.median(dev), 1.0)          # drop windows where the scene changed (moved cars)
    dx, dy = np.median(w[keep, 2]), np.median(w[keep, 3])
    resid = float(np.median(np.hypot(w[keep, 2] - dx, w[keep, 3] - dy)) * gsd_m)
    # affine diagnostic: (x,y) -> shift
    aff = None
    if keep.sum() >= 4:
        X = np.column_stack([w[keep, 0], w[keep, 1], np.ones(keep.sum())])
        cx, *_ = np.linalg.lstsq(X, w[keep, 2], rcond=None)
        cy, *_ = np.linalg.lstsq(X, w[keep, 3], rcond=None)
        aff = [[float(v) for v in cx], [float(v) for v in cy]]
    return dict(dx_px=float(dx), dy_px=float(dy), shift_m=float(np.hypot(dx, dy) * gsd_m), residual_m=resid,
                n_windows=int(keep.sum()), affine_diag=aff,
                windows=[dict(x=a, y=b, dx=c, dy=d) for a, b, c, d, _ in out])
