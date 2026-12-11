"""Image-to-3D for the four car models with TripoSR (MIT, VAST-AI/Stability AI), CPU.

  python tools/triposr/generate.py [Model ...] [--res 256]

Input tools/triposr/work/<Model>_34.png (from prep.py). Output assets/cars/source/<Model>/<Model>_triposr.glb with
vertex colours, plus LICENSE.txt. Then run `python -m tools.car_assets.import_glb` to hand them to the viewer.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np
import torch
from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE / "src"))
from tsr.system import TSR  # noqa: E402

LIC = """3D mesh generated locally on {date} with TripoSR (MIT licence, https://github.com/VAST-AI-Research/TripoSR)
from a Renault India configurator render ({src}); see data/3d/cars/reference/{model}/SOURCE.txt.
The input imagery is (c) Renault: internal reference for this yard twin only, do not redistribute the mesh.
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*", default=["Duster", "Kiger", "Kwid", "Triber"])
    ap.add_argument("--res", type=int, default=256)
    ap.add_argument("--view", default="34")
    a = ap.parse_args()
    torch.set_num_threads(max(1, (torch.get_num_threads() or 4)))
    t0 = time.time()
    model = TSR.from_pretrained(str(HERE / "weights"), "config.yaml", "model.ckpt")
    model.renderer.set_chunk_size(8192)
    model.to("cpu")
    print(f"model loaded {time.time() - t0:.0f} s", flush=True)
    for m in a.models:
        t1 = time.time()
        img = Image.open(HERE / "work" / f"{m}_{a.view}.png").convert("RGB")
        with torch.no_grad():
            codes = model([img], device="cpu")
        mesh = model.extract_mesh(codes, True, resolution=a.res)[0]
        out = ROOT / "assets" / "cars" / "source" / m
        out.mkdir(parents=True, exist_ok=True)
        for old in out.glob("*.glb"):
            old.unlink()
        mesh.export(out / f"{m}_triposr.glb")
        (out / "LICENSE.txt").write_text(LIC.format(date=time.strftime("%Y-%m-%d"), src=f"{m}_{a.view}.png", model=m))
        print(f"{m}: {len(mesh.vertices)} verts, {len(mesh.faces)} faces, {time.time() - t1:.0f} s", flush=True)


if __name__ == "__main__":
    main()
