"""Blended texture bake for a fitted car (shape_fit.py output).

  python tools/car_assets/bake.py --iter 8 [--res 2048] [--sharp 4] [Model ...]

The fitted mesh is UV-unwrapped (xatlas). Every texel's 3D point and normal are rasterised in UV space on
the GPU; each render (side, front 3/4, rear 3/4) contributes its photo colour where the point is visible
(depth test against that camera) with weight facing^sharp (side render x1.5). Points no render sees take
the mirror image across the car's centre plane; anything still unseen gets the door paint (body) or tyre
black (tread). Gutters are dilated so mip-mapping never pulls in background. Writes <Model>.glb (replaces
the face-picked texture) and <Model>_bake.json.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import moderngl
import numpy as np
import trimesh
import xatlas
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import shape_fit as SF  # noqa: E402
from photo_car2 import REF, car_mask, fill_background  # noqa: E402
from recon.car_profile import PROFILE_VIEW  # noqa: E402

BOOST = 1.5
VS = """#version 330
in vec2 uv; in vec3 pos; in vec3 nrm; in float kind;
out vec3 vp; out vec3 vn; out float vk;
void main() { gl_Position = vec4(uv * 2.0 - 1.0, 0.0, 1.0); vp = pos; vn = nrm; vk = kind; }"""
FS = """#version 330
in vec3 vp; in vec3 vn; in float vk;
layout(location=0) out vec4 o_pos; layout(location=1) out vec4 o_nrm;
void main() { o_pos = vec4(vp, 1.0); o_nrm = vec4(normalize(vn), vk); }"""


MESH_HOOK = None  # optional (car, V, F, kind) -> (V, F, kind) applied to the fitted mesh before baking
SMOOTH = 40       # Taubin iterations for the normals that choose the photo (0: flat face normals)


def bilinear(img, uv):
    h, w = img.shape[:2]
    x = np.clip(uv[:, 0], 0, w - 1.001); y = np.clip(uv[:, 1], 0, h - 1.001)
    x0, y0 = x.astype(int), y.astype(int); fx, fy = (x - x0)[:, None], (y - y0)[:, None]
    return (img[y0, x0] * (1 - fx) * (1 - fy) + img[y0, x0 + 1] * fx * (1 - fy)
            + img[y0 + 1, x0] * (1 - fx) * fy + img[y0 + 1, x0 + 1] * fx * fy)


def uv_raster(V, F, kind, UVv, idx, res, vnorm=None):
    """Per-texel world position, normal and part kind (rasterised in UV space)."""
    SF.sil(V, F[:1], np.array([1.57, 0.1, 3000, 10, 0, 0]), np.zeros(3), (8, 8))   # creates the shared GL context
    c = SF._GL["ctx"]
    prog = c.program(vertex_shader=VS, fragment_shader=FS)
    # flat face normals so a texel's normal is its face's
    P = V[idx]                                     # (T, 3, 3)
    n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    N3 = vnorm[idx].reshape(-1, 3) if vnorm is not None else np.repeat(n, 3, 0)
    data = np.concatenate([UVv[idx].reshape(-1, 2), P.reshape(-1, 3), N3,
                           np.repeat(kind.astype("f4"), 3)[:, None]], 1).astype("f4")
    vbo = c.buffer(data.tobytes())
    vao = c.vertex_array(prog, [(vbo, "2f 3f 3f 1f", "uv", "pos", "nrm", "kind")])
    tp, tn = c.texture((res, res), 4, dtype="f4"), c.texture((res, res), 4, dtype="f4")
    fbo = c.framebuffer([tp, tn])
    fbo.use(); c.disable(moderngl.DEPTH_TEST); fbo.clear(0, 0, 0, 0)
    vao.render(moderngl.TRIANGLES)
    pos = np.frombuffer(tp.read(), np.float32).reshape(res, res, 4)
    nrm = np.frombuffer(tn.read(), np.float32).reshape(res, res, 4)
    for o in (vao, vbo, prog, tp, tn, fbo):
        o.release()
    return pos[..., :3], pos[..., 3] > 0, nrm[..., :3], nrm[..., 3]


def bake(model: str, it: int, res: int, sharp: float, paint_code: str | None = None, cams=None):
    out = ROOT / "data" / "3d" / "cars" / "candidates" / f"iter{it}"
    rec = json.loads((out / f"{model}_fit.json").read_text())
    SF.K = rec["knots"]
    car = SF.Car(model)
    V, F, kind = car.mesh(np.array(rec["shape"]))
    if MESH_HOOK is not None:                      # e.g. package_photo_cars.py: simplified body for the fleet
        V, F, kind = MESH_HOOK(car, V, F, kind)
    cams = [np.array(p) for p in (cams if cams is not None else rec["cameras"])]   # per-paint cameras (fit_paints.py)
    centre = np.array([0.0, car.H / 2, 0.0])
    code = paint_code or PROFILE_VIEW[model][0].split("_")[1]
    photos = [np.asarray(Image.open(REF / model / f"paint_{code}{suf}.jpg").convert("RGB")) for _, suf, _, _ in SF.VIEWS]
    masks = [car_mask(ph) for ph in photos]
    filled = [fill_background(ph, m).astype(np.float32) for ph, m in zip(photos, masks)]
    vmap, idx, uvs = xatlas.parametrize(V.astype(np.float32), F.astype(np.uint32))
    Va = V[vmap]
    ka = kind
    # which photo colours a point is decided by the normal of a smoothed copy of the surface: small wobbles
    # along the loft would otherwise tilt strips of the door towards a 3/4 camera (vertical bands)
    sm = trimesh.Trimesh(V.copy(), F.copy(), process=False)
    if SMOOTH:
        trimesh.smoothing.filter_taubin(sm, iterations=SMOOTH)
    vn = np.asarray(sm.vertex_normals, np.float64)[vmap]
    pos, cov, nrm, kd = uv_raster(Va, F, ka, uvs, idx, res, vnorm=vn)
    nl = np.linalg.norm(nrm, axis=-1, keepdims=True); nrm = nrm / np.maximum(nl, 1e-9)
    pts, ns = pos[cov], nrm[cov]
    acc = np.zeros((len(pts), 3)); wsum = np.zeros(len(pts))
    accm = np.zeros((len(pts), 3)); wsm = np.zeros(len(pts))
    mir = np.array([-1.0, 1.0, 1.0], np.float32)
    on_car = [cv2.erode(m.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0 for m in masks]
    for j, p in enumerate(cams):
        h, w = photos[j].shape[:2]
        depth = SF.depth_map(V, F, p, centre, (h, w))
        eye = SF.cam(p, centre)[0]
        boost = BOOST if SF.VIEWS[j][0] == "side" else 1.0
        for P_, N_, A, Ws in ((pts, ns, acc, wsum), (pts * mir, ns * mir, accm, wsm)):
            d = eye - P_; d /= np.linalg.norm(d, axis=1, keepdims=True)
            facing = (N_ * d).sum(1)
            uv, z = SF.project(P_, p, centre)
            ui = np.clip(np.round(uv).astype(int), 0, [w - 1, h - 1])
            inside = (uv[:, 0] >= 0) & (uv[:, 0] < w - 1) & (uv[:, 1] >= 0) & (uv[:, 1] < h - 1)
            # only real car pixels give colour: a point the mesh shows but the photo's (slightly eroded) car mask
            # does not would take the streaked background fill (vertical bands at the pillars)
            vis = inside & (z <= depth[ui[:, 1], ui[:, 0]] + 0.03) & (facing > 0.05) & on_car[j][ui[:, 1], ui[:, 0]]
            # float64 and a floor on facing: at high sharpness a grazing view must still count as "seen"
            wgt = np.where(vis, boost * np.clip(facing, 1e-3, 1).astype(np.float64) ** sharp, 0.0)
            col = bilinear(filled[j], uv)
            A += wgt[:, None] * col; Ws += wgt
    # door paint for anything unseen
    m0 = masks[0]; ys, xs = np.where(m0)
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    door = photos[0][int(y0 + 0.50 * (y1 - y0)): int(y0 + 0.62 * (y1 - y0)), int(x0 + 0.40 * (x1 - x0)): int(x0 + 0.60 * (x1 - x0))]
    paint = np.median(door.reshape(-1, 3), 0)
    colour = np.where((wsum > 0)[:, None], acc / np.where(wsum > 0, wsum, 1)[:, None],
                      np.where((wsm > 0)[:, None], accm / np.where(wsm > 0, wsm, 1)[:, None], paint))
    tyre = kd[cov] > 1.5
    colour[tyre] = (18, 18, 19)
    tex = np.zeros((res, res, 3), np.float32); tex[cov] = colour
    # dilate into gutters
    tex8 = np.clip(tex, 0, 255).astype(np.uint8)
    hole = (~cov).astype(np.uint8)
    from scipy.ndimage import distance_transform_edt
    _, (iy, ix) = distance_transform_edt(hole, return_indices=True)
    tex8 = tex8[iy, ix]
    img = Image.fromarray(tex8[::-1])                       # GL rows bottom-up -> image rows top-down
    mat = trimesh.visual.material.PBRMaterial(baseColorTexture=img, metallicFactor=0.1, roughnessFactor=0.5)
    tm = trimesh.Trimesh(Va, idx, visual=trimesh.visual.TextureVisuals(uv=uvs, material=mat), process=False)
    name = f"{model}_{paint_code}" if paint_code else model
    tm.export(out / f"{name}.glb")
    info = dict(res=res, sharp=sharp, seen_direct=round(float((wsum > 0).mean()), 3),
                seen_mirror_only=round(float(((wsum <= 0) & (wsm > 0)).mean()), 3),
                unseen=round(float(((wsum <= 0) & (wsm <= 0)).mean()), 3))
    (out / f"{name}_bake.json").write_text(json.dumps(info, indent=1))
    return info


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*", default=list(PROFILE_VIEW))
    ap.add_argument("--iter", type=int, required=True)
    ap.add_argument("--res", type=int, default=2048)
    ap.add_argument("--sharp", type=float, default=4.0)
    ap.add_argument("--paints", action="store_true", help="also bake one GLB per configurator paint")
    ap.add_argument("--boost", type=float, default=1.5, help="weight multiplier for the side render")
    a = ap.parse_args()
    global BOOST
    BOOST = a.boost
    for m in a.models:
        print(m, bake(m, a.iter, a.res, a.sharp), flush=True)
        if a.paints:
            pj = json.loads((REF / m / "paints.json").read_text())
            for code in [c for c in pj if not c.startswith("_")]:
                if all((REF / m / f"paint_{code}{suf}.jpg").exists() for _, suf, _, _ in SF.VIEWS):
                    print(" ", code, pj[code]["name"], bake(m, a.iter, a.res, a.sharp, code)["seen_direct"], flush=True)
                else:
                    print(" ", code, pj[code]["name"], "skipped: a configurator view is missing", flush=True)


if __name__ == "__main__":
    main()
