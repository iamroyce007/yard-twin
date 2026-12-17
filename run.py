"""Start everything with one command (works on Windows, macOS, Linux).

  python run.py                 ONE server, ONE page: http://127.0.0.1:8020
                                (live dashboard, 2D map, 3D world, loading planner, editor, all in one)
  python run.py --build         first rebuild what is missing: yard model, synthetic data, 3D scene, 3D world
  python run.py --annotator     also start the raw annotation editor on :8010 (optional, for site survey work)

Ctrl+C stops the server.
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
    if force or not (d / "3d" / "world" / "world.json").exists():
        step("recon.world")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true", help="build missing artefacts first")
    ap.add_argument("--rebuild", action="store_true", help="rebuild everything first")
    ap.add_argument("--annotator", action="store_true", help="also start the annotation editor on :8010")
    ap.add_argument("--no-annotator", action="store_true", help=argparse.SUPPRESS)   # old flag: now the default
    a = ap.parse_args()
    if not (ROOT / "data" / "yard_annotations.geojson").exists():
        sys.exit("data/yard_annotations.geojson missing: run `python -m site_survey.discover` (Phase 1) first")
    if a.build or a.rebuild:
        build(a.rebuild)
    procs = [subprocess.Popen([PY, "-m", "api.main"], cwd=ROOT, env=_env())]
    if a.annotator:
        procs.append(subprocess.Popen([PY, "-m", "annotator.server"], cwd=ROOT, env=_env()))
    print("[run] Yard Twin:  http://127.0.0.1:8020   (everything on this one page)")
    if a.annotator:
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
