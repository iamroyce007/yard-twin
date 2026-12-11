"""Import real car models (GLB) for the viewer.

Put one .glb per model in assets/cars/source/<Model>/ (Kwid, Kiger, Triber, Duster) together with a
LICENSE.txt or a note of where it came from, then run:

    python -m tools.car_assets.import_glb [--rotate Kwid=180 ...]

Each file is copied to data/3d/cars/<Model>.glb and listed in data/3d/cars/manifest.json. The viewer
loads it in place of the parametric shape, scales it uniformly to the length in data/models.csv, sets
it on the ground, paints the largest painted material (or one named *paint*/*body*) with the car's
colour, and paints the top 10 % of that material with the roof colour for dual-tones. Width and height
errors versus the CSV are shown in the 3D-model view. Use --rotate <Model>=<deg> if the car faces the
wrong way (the viewer expects the front along -Z after its own longest-axis check).
Only .glb (binary glTF) is accepted; convert .fbx/.obj/.blend to .glb first (e.g. Blender: File > Export > glTF).
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "assets" / "cars" / "source"
OUT = ROOT / "data" / "3d" / "cars"
MODELS = ("Kwid", "Kiger", "Triber", "Duster")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rotate", nargs="*", default=[], help="Model=degrees about the vertical axis")
    a = ap.parse_args()
    rot = {k: float(v) for k, v in (r.split("=") for r in a.rotate)}
    OUT.mkdir(parents=True, exist_ok=True)
    man_p = OUT / "manifest.json"
    man = json.loads(man_p.read_text()) if man_p.exists() else {}
    for m in MODELS:
        parts = SRC / m / f"{m}_triposr_parts.glb"
        files = [parts] if parts.exists() else sorted(p for p in (SRC / m).glob("*.glb") if not p.stem.endswith(("_lod", "_raw_oriented", "_triposr")))
        if not files:
            print(f"{m}: no .glb in {SRC / m} - parametric shape stays")
            man.pop(m, None)
            continue
        f = files[0]
        head = f.read_bytes()[:4]
        if head != b"glTF":
            print(f"{m}: {f.name} is not a binary glTF file; skipped")
            continue
        lic = next((p.read_text(errors="ignore").strip()[:500] for p in (SRC / m).glob("LICEN*")), None)
        shutil.copyfile(f, OUT / f"{m}.glb")
        lod = f.with_name(f.stem + "_lod.glb")   # <name>_parts_lod.glb for TripoSR meshes
        if lod.exists():
            shutil.copyfile(lod, OUT / f"{m}_lod.glb")
        man[m] = dict(file=f"cars/{m}.glb", file_lod=f"cars/{m}_lod.glb" if lod.exists() else None, source_file=f.name, rotate_y_deg=rot.get(m, man.get(m, {}).get("rotate_y_deg", 0)),
                      license=lic or "NOT RECORDED - add LICENSE.txt next to the .glb", size_kb=round(f.stat().st_size / 1024))
        print(f"{m}: {f.name} ({man[m]['size_kb']} kB) -> data/3d/cars/{m}.glb; licence: {'recorded' if lic else 'missing'}")
    man_p.write_text(json.dumps(man, indent=1))


if __name__ == "__main__":
    main()
