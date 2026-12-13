"""Render a car candidate with TripoSR for review (does not touch the yard viewer).

  python tools/triposr/candidate.py --iter 1 [--res 320] [--tex 2048] [--view 34] [Model ...]

Writes data/3d/cars/candidates/iter<N>/<Model>.glb: textured (baked UV texture, original render colours),
y-up, front at -z, scaled to data/models.csv. View them at /3d/app/preview.html?iter=<N>.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
import trimesh
from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE / "src"))
sys.path.insert(0, str(ROOT))
from tsr.bake_texture import bake_texture  # noqa: E402
from tsr.system import TSR  # noqa: E402
from tools.triposr.postprocess import top_profile  # noqa: E402
from twin.catalog import load as catalog  # noqa: E402

REF = ROOT / "data" / "3d" / "cars" / "reference"


def orient(v: np.ndarray, model: str) -> tuple[np.ndarray, dict]:
    """z-up TripoSR -> y-up, length on z, front at -z (matched to the traced profile), sized to the spec."""
    v = np.c_[v[:, 0], v[:, 2], -v[:, 1]]                                  # z-up -> y-up (y_new = z, z_new = -y)
    if np.ptp(v[:, 0]) > np.ptp(v[:, 2]):
        v = v[:, [2, 1, 0]] * [1, 1, -1]
    v = v - [(v[:, 0].max() + v[:, 0].min()) / 2, v[:, 1].min(), (v[:, 2].max() + v[:, 2].min()) / 2]
    P = json.loads((REF / model / "profile.json").read_text())
    ref = np.interp(np.linspace(0, 1, 60), P["u"], P["top"])
    prof = top_profile(v)
    e0, e1 = np.abs(prof - ref).mean(), np.abs(prof[::-1] - ref).mean()
    if e1 < e0:
        v = v * [-1, 1, -1]
    c = catalog().models[model]
    raw = np.ptp(v, axis=0)
    v = v * [c.width_mm / 1000 / raw[0], c.height_mm / 1000 / raw[1], c.length_mm / 1000 / raw[2]]
    return v, dict(profile_err=round(float(min(e0, e1)), 3), raw_W_over_L=round(float(raw[0] / raw[2]), 3))


def export(out: Path, m: str, verts, indices, uvs, colors) -> dict:
    v, info = orient(verts, m)
    tex = Image.fromarray((np.clip(colors, 0, 1) * 255).astype(np.uint8)).transpose(Image.FLIP_TOP_BOTTOM)
    tm = trimesh.Trimesh(v, indices, visual=trimesh.visual.TextureVisuals(uv=uvs, image=tex), process=False)
    tm.fix_normals()
    tm.export(out / f"{m}.glb")
    info["faces"] = len(tm.faces)
    return info


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*", default=["Duster", "Kiger", "Kwid", "Triber"])
    ap.add_argument("--iter", type=int, required=True)
    ap.add_argument("--res", type=int, default=320)
    ap.add_argument("--tex", type=int, default=2048)
    ap.add_argument("--view", default="34")
    a = ap.parse_args()
    out = ROOT / "data" / "3d" / "cars" / "candidates" / f"iter{a.iter}"
    out.mkdir(parents=True, exist_ok=True)
    model = TSR.from_pretrained(str(HERE / "weights"), "config.yaml", "model.ckpt")
    model.renderer.set_chunk_size(8192)
    notes = {}
    for m in a.models:
        t0 = time.time()
        img = Image.open(HERE / "work" / f"{m}_{a.view}.png").convert("RGB")
        with torch.no_grad():
            codes = model([img], device="cpu")
        mesh = model.extract_mesh(codes, False, resolution=a.res)[0]
        b = bake_texture(mesh, model, codes[0], a.tex)
        verts = mesh.vertices[b["vmapping"]]
        np.savez_compressed(out / f"{m}_raw.npz", verts=verts, indices=b["indices"], uvs=b["uvs"], colors=b["colors"])
        info = export(out, m, verts, b["indices"], b["uvs"], b["colors"])
        info.update(seconds=round(time.time() - t0), res=a.res, tex=a.tex, view=a.view)
        notes[m] = info
        print(m, info, flush=True)
    (out / "notes.json").write_text(json.dumps(notes, indent=1))


if __name__ == "__main__":
    main()
