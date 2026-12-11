"""Start everything with one command (works on Windows, macOS, Linux).

  python run.py                 API + live simulation + 2D map + 3D view (http://127.0.0.1:8020)
                                and the annotation editor (http://127.0.0.1:8010)
  python run.py --build         first rebuild what is missing: yard model, synthetic data, 3D scene
  python run.py --no-annotator

Ctrl+C stops both servers.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = sys.executable


def step(mod: str, *args):
    print(f"[run] python -m {mod} {' '.join(args)}", flush=True)
    subprocess.run([PY, "-m", mod, *args], cwd=ROOT, check=True, env=_env())


def _env():
    return dict(os.environ, PYTHONIOENCODING="utf-8")


def build(force: bool = False):
    d = ROOT / "data"
    if force or not (d / "twin" / "yard_model.pkl").exists():
        step("twin.yard_model")
    if force or not (d / "synthetic" / "meta.json").exists():
        step("sim.generate")
    if force or not (d / "sim" / "records_optimised.json").exists():
        step("sim.simulate", "--compare")
    if force or not (d / "3d" / "manifest.json").exists():
        step("recon.build", "--level", "L1")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true", help="build missing artefacts first")
    ap.add_argument("--rebuild", action="store_true", help="rebuild everything first")
    ap.add_argument("--no-annotator", action="store_true")
    a = ap.parse_args()
    if not (ROOT / "data" / "yard_annotations.geojson").exists():
        sys.exit("data/yard_annotations.geojson missing: run `python -m site_survey.discover` (Phase 1) first")
    if a.build or a.rebuild:
        build(a.rebuild)
    procs = [subprocess.Popen([PY, "-m", "api.main"], cwd=ROOT, env=_env())]
    if not a.no_annotator:
        procs.append(subprocess.Popen([PY, "-m", "annotator.server"], cwd=ROOT, env=_env()))
    print("[run] live twin:  http://127.0.0.1:8020   (3D: http://127.0.0.1:8020/3d)")
    if not a.no_annotator:
        print("[run] annotator:  http://127.0.0.1:8010")
    print("[run] the API needs ~15 s to load the yard model and seed the stock; Ctrl+C to stop")
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    main()
