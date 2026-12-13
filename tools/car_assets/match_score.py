"""Score a car candidate against the Renault configurator renders.

  python tools/car_assets/match_score.py --iter 6 [Model ...] [--save]

For each render (side, front 3/4, rear 3/4):
  - fit the camera to the candidate (photo_car2.fit_camera; 3/4 azimuths fixed at 132 / 48 deg),
  - render the candidate offscreen (moderngl, unlit texture, perspective-correct),
  - outline IoU = overlap of rendered coverage and the car mask in the photo,
  - colour = 1 - mean |RGB difference| / 255 over the photo's car pixels the render covers,
  - match = IoU x colour.
Overall = mean match over the views. --save writes side-by-side comparison images next to the GLBs.
Candidates from shape_fit.py are scored with their saved cameras; others get a GPU-silhouette camera fit.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import cv2
import moderngl
import numpy as np
import trimesh
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from photo_car2 import REF, car_mask  # noqa: E402
from shape_fit import DS, cam as cam_matrix, project, sil  # noqa: E402
from twin.catalog import load as catalog  # noqa: E402
from recon.car_profile import PROFILE_VIEW  # noqa: E402

VIEWS = {"side": ("_side", [math.radians(a) for a in (88, 90, 92)], (math.radians(84), math.radians(96))),
         "front34": ("_34", [math.radians(132)], (math.radians(130), math.radians(134))),
         "rear34": ("_rear34", [math.radians(48)], (math.radians(46), math.radians(50)))}

VS = """#version 330
in vec4 clip; in vec2 uv; out vec2 v_uv;
void main() { gl_Position = clip; v_uv = uv; }"""
FS = """#version 330
uniform sampler2D tex; in vec2 v_uv; out vec4 col;
void main() { col = vec4(texture(tex, v_uv).rgb, 1.0); }"""

_ctx = None


def ctx():
    """The GL context shape_fit.py / bake.py use. A second standalone context in the same process leaves the
    other one's draws going to the wrong context: every bake after a score came out corrupted (banded)."""
    global _ctx
    if _ctx is None:
        import shape_fit as SF
        SF.sil(np.zeros((3, 3)), np.array([[0, 1, 2]]), np.array([1.57, 0.1, 3000, 10, 0, 0]), np.zeros(3), (8, 8))
        _ctx = SF._GL["ctx"]
    return _ctx


def load(glb: Path):
    s = trimesh.load(glb)
    g = list(s.geometry.values())[0] if hasattr(s, "geometry") else s
    tex = g.visual.material.baseColorTexture.convert("RGB")
    return np.asarray(g.vertices, float), np.asarray(g.faces), np.asarray(g.visual.uv, float), tex


def render(V, F, UV, tex: Image.Image, p, centre, shape):
    h, w = shape
    c = ctx()
    eye, R, f, cx, cy = cam_matrix(p, centre)
    cam = (V - eye) @ R.T
    z = np.maximum(cam[:, 2], 1e-3)
    u = cx + f * cam[:, 0] / z
    v = cy - f * cam[:, 1] / z
    near, far = 0.5, 60.0
    zn = (z - near) / (far - near) * 2 - 1
    clip = np.stack([(2 * u / w - 1) * z, (1 - 2 * v / h) * z, zn * z, z], 1).astype("f4")
    data = np.hstack([clip[F].reshape(-1, 4), UV[F].reshape(-1, 2).astype("f4")]).astype("f4")
    prog = c.program(vertex_shader=VS, fragment_shader=FS)
    vbo = c.buffer(data.tobytes())
    vao = c.vertex_array(prog, [(vbo, "4f 2f", "clip", "uv")])
    t = c.texture(tex.size, 3, tex.transpose(Image.FLIP_TOP_BOTTOM).tobytes())
    t.build_mipmaps(); t.use(0)
    fbo = c.simple_framebuffer((w, h), components=4)
    fbo.use(); c.enable(moderngl.DEPTH_TEST); c.disable(moderngl.CULL_FACE)
    fbo.clear(1.0, 1.0, 1.0, 0.0)
    vao.render(moderngl.TRIANGLES)
    img = np.frombuffer(fbo.read(components=4), np.uint8).reshape(h, w, 4)[::-1]
    for o in (vao, vbo, prog, t, fbo):
        o.release()
    return img[..., :3].copy(), img[..., 3] > 0


def fit_camera(V, F, centre, msk, guesses, rng):
    """Camera fit on GPU silhouettes (Nelder-Mead from a small grid), for candidates without saved cameras."""
    from scipy.optimize import minimize
    small = cv2.resize(msk.astype(np.uint8), (msk.shape[1] // DS, msk.shape[0] // DS), interpolation=cv2.INTER_AREA) > 0
    ys, xs = np.where(msk)

    def loss(p):
        if not rng[0] <= p[0] <= rng[1]:
            return 2.0
        s = sil(V, F, p, centre, small.shape)
        return 1 - (s & small).sum() / max((s | small).sum(), 1)
    best = None
    for az in guesses:
        for el in (0.0, 0.1, 0.2):
            for f in (2500.0, 4000.0, 6000.0):
                p = np.array([az, el, f, f * 4.4 / np.ptp(xs), (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2])
                v = loss(p)
                if best is None or v < best[0]:
                    best = (v, p)
    r = minimize(loss, best[1], method="Nelder-Mead", options=dict(maxiter=1500))
    p = r.x if r.fun < best[0] else best[1]
    return p, 1 - min(r.fun, best[0])


def score_view(V, F, UV, tex, model, code, view, save=None, cam_saved=None):
    suffix, guesses, rng = VIEWS[view]
    path = REF / model / f"paint_{code}{suffix}.jpg"
    if not path.exists():
        return None
    photo = np.asarray(Image.open(path).convert("RGB"))
    msk = car_mask(photo)
    H = catalog().models[model].height_mm / 1000
    centre = np.array([0.0, H / 2, 0.0])
    p = np.array(cam_saved) if cam_saved is not None else fit_camera(V, F, centre, msk, guesses, rng)[0]
    rgb, cov = render(V, F, UV, tex, p, centre, msk.shape)
    iou = (cov & msk).sum() / max((cov | msk).sum(), 1)
    both = cov & msk
    colour = 1 - np.abs(rgb[both].astype(int) - photo[both].astype(int)).mean() / 255 if both.any() else 0.0
    if save is not None:
        ys, xs = np.where(msk | cov)
        y0, y1, x0, x1 = max(ys.min() - 20, 0), ys.max() + 20, max(xs.min() - 20, 0), xs.max() + 20
        a = photo[y0:y1, x0:x1]; b = rgb[y0:y1, x0:x1]
        Image.fromarray(np.hstack([b, a])).save(save)
    return dict(iou=float(iou), colour=float(colour), match=float(iou * colour))


def score(model: str, glb: Path, save_dir: Path | None = None):
    V, F, UV, tex = load(glb)
    code = PROFILE_VIEW[model][0].split("_")[1]
    fj = glb.with_name(f"{model}_fit.json")
    cams = json.loads(fj.read_text())["cameras"] if fj.exists() else None    # shape_fit candidates
    out = {}
    for i, view in enumerate(VIEWS):
        s = score_view(V, F, UV, tex, model, code, view,
                       save=(save_dir / f"{model}_{view}_compare.jpg") if save_dir else None,
                       cam_saved=cams[i] if cams else None)
        if s:
            out[view] = {k: round(v, 4) for k, v in s.items()}
    out["overall"] = round(float(np.mean([v["match"] for v in out.values()])), 4)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*", default=list(PROFILE_VIEW))
    ap.add_argument("--iter", type=int, required=True)
    ap.add_argument("--save", action="store_true")
    a = ap.parse_args()
    d = ROOT / "data" / "3d" / "cars" / "candidates" / f"iter{a.iter}"
    res = {}
    for m in a.models:
        res[m] = score(m, d / f"{m}.glb", d if a.save else None)
        r = res[m]
        print(f"{m:7s} overall {r['overall']:.3f} | " + " | ".join(
            f"{v}: IoU {r[v]['iou']:.3f} colour {r[v]['colour']:.3f}" for v in VIEWS if v in r), flush=True)
    (d / "scores.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
