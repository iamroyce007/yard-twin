"""Orient, clean and size TripoSR meshes for the viewer.

TripoSR writes z-up meshes in an arbitrary heading. For each model: y-up, longest horizontal axis -> z, small
floating fragments dropped, front placed at -z (the end whose roof/hood silhouette matches the traced side
profile, data/3d/cars/reference/<Model>/profile.json), then scaled per axis to length/width/height from
data/models.csv. Overwrites assets/cars/source/<Model>/<Model>_triposr.glb and prints the shape fit.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from twin.catalog import load as catalog  # noqa: E402

SRC = ROOT / "assets" / "cars" / "source"
REF = ROOT / "data" / "3d" / "cars" / "reference"


def top_profile(v: np.ndarray, n: int = 60) -> np.ndarray:
    """Max height per length bin, u = 0 at min z."""
    z = (v[:, 2] - v[:, 2].min()) / np.ptp(v[:, 2])
    b = np.minimum((z * n).astype(int), n - 1)
    h = np.zeros(n)
    np.maximum.at(h, b, v[:, 1])
    return h / v[:, 1].max()


def split_parts(mesh: trimesh.Trimesh, H: float) -> trimesh.Scene:
    """Paint / roof / trim parts. Paint = vertices near the dominant paint hue, mask smoothed over the mesh so
    panels stay whole; paint vertices store a grey shading factor (the viewer multiplies it by the car's paint)."""
    import colorsys
    from scipy.sparse import coo_matrix, diags
    rgb = mesh.visual.vertex_colors[:, :3].astype(float) / 255
    hsv = np.array([colorsys.rgb_to_hsv(*c) for c in rgb])
    h, sat, val = hsv[:, 0], hsv[:, 1], hsv[:, 2]
    strong = (sat > 0.45) & (val > 0.2)
    hue = (np.angle(np.exp(2j * np.pi * h[strong]).mean()) / (2 * np.pi)) % 1
    dh = np.minimum(np.abs(h - hue), 1 - np.abs(h - hue))
    # paint = everything except dark parts (tyres, glass, black cladding/grille) and bright neutral parts
    # (chrome, lamps); TripoSR washes the paint out to a grey-ish tint on the hidden side, so hue alone misses it
    dark = val < 0.15
    bright_neutral = (sat < 0.12) & (val > 0.80)
    score = (~dark & ~bright_neutral).astype(float)
    e = mesh.edges_unique
    A = coo_matrix((np.ones(len(e) * 2), (np.r_[e[:, 0], e[:, 1]], np.r_[e[:, 1], e[:, 0]])), shape=(len(rgb),) * 2).tocsr()
    Dinv = diags(1 / np.maximum(np.asarray(A.sum(1)).ravel(), 1))
    for _ in range(6):
        score = 0.5 * score + 0.5 * (Dinv @ (A @ score))
    paint_v = score > 0.5
    face_paint = paint_v[mesh.faces].sum(1) >= 2
    vmed = np.median(val[paint_v]) if paint_v.any() else 0.5
    shade = np.clip(0.7 + 0.3 * val / max(vmed, 1e-3), 0.45, 1.25)
    top = mesh.vertices[mesh.faces][:, :, 1].min(1) > 0.92 * H
    scene = trimesh.Scene()
    for name, sel in (("paint", face_paint & ~top), ("roof", face_paint & top), ("trim", ~face_paint)):
        if not sel.any():
            continue
        sub = mesh.submesh([np.where(sel)[0]], append=True)
        if name != "trim":                    # trim keeps the render's own colours
            idx = cKDTree_q(mesh.vertices, sub.vertices)

            g = (shade[idx] * 255).astype(np.uint8)
            sub.visual.vertex_colors = np.c_[g, g, g, np.full_like(g, 255)]
        scene.add_geometry(sub, node_name=name, geom_name=name)
    return scene, float(face_paint.mean())


def cKDTree_q(a, b):
    from scipy.spatial import cKDTree
    return cKDTree(a).query(b)[1]


def process(model: str) -> dict:
    f = SRC / model / f"{model}_triposr.glb"
    m = trimesh.load(f, force="mesh")          # raw TripoSR output (left untouched)
    # z-up -> y-up (same transform TripoSR's own viewer applies)
    m.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
    # drop floaters
    parts = m.split(only_watertight=False)
    if len(parts) > 1:
        keep = [p for p in parts if len(p.faces) > 0.02 * len(m.faces)]
        m = trimesh.util.concatenate(keep)
    v = m.vertices
    # longest horizontal axis -> z
    if np.ptp(v[:, 0]) > np.ptp(v[:, 2]):
        m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [0, 1, 0]))
    v = m.vertices
    v -= [(v[:, 0].max() + v[:, 0].min()) / 2, v[:, 1].min(), (v[:, 2].max() + v[:, 2].min()) / 2]
    # front at -z: compare with the traced side profile (u = 0 at the front)
    P = json.loads((REF / model / "profile.json").read_text())
    ref = np.interp(np.linspace(0, 1, 60), P["u"], P["top"])
    prof = top_profile(v)
    e_keep, e_flip = np.abs(prof - ref).mean(), np.abs(prof[::-1] - ref).mean()
    if e_flip < e_keep:
        v[:, 2] *= -1
        v[:, 0] *= -1                                     # rotate 180 deg (not mirror)
    c = catalog().models[model]
    L, W, H = c.length_mm / 1000, c.width_mm / 1000, c.height_mm / 1000
    raw = np.ptp(v, axis=0)
    v *= [W / raw[0], H / raw[1], L / raw[2]]
    m.vertices = v
    m.fix_normals()
    m.export(f.with_name(f.stem + "_raw_oriented.glb"))
    scene, paint_share = split_parts(m, H)
    scene.export(f.with_name(f.stem + "_parts.glb"))
    # fleet LOD: ~3,000 triangles (thousands of cars are instanced); colours re-sampled from the full mesh
    import fast_simplification
    from scipy.spatial import cKDTree
    target = 3000
    vl, fl = fast_simplification.simplify(m.vertices.astype(np.float32), m.faces.astype(np.int32),
                                          target_reduction=max(0.0, 1 - target / len(m.faces)))
    col = m.visual.vertex_colors
    _, nn = cKDTree(m.vertices).query(vl)
    lod = trimesh.Trimesh(vl, fl, vertex_colors=col[nn], process=False)
    split_parts(lod, H)[0].export(f.with_name(f.stem + "_parts_lod.glb"))
    fit = float(min(e_keep, e_flip))
    out = dict(model=model, faces=len(m.faces), raw_proportions_LWH=[round(raw[2] / raw[2], 3), round(raw[0] / raw[2], 3), round(raw[1] / raw[2], 3)],
               spec_proportions_LWH=[1.0, round(W / L, 3), round(H / L, 3)], profile_mean_abs_err=round(fit, 3), flipped=bool(e_flip < e_keep), paint_share=round(paint_share, 3))
    print(out)
    return out


if __name__ == "__main__":
    for mdl in sys.argv[1:] or [p.name for p in SRC.iterdir() if p.is_dir() and list(p.glob("*_triposr.glb"))]:
        process(mdl)
