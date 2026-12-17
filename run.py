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


# import name -> pip package (requirements.txt pins the versions)
NEEDED = dict(numpy="numpy", scipy="scipy", yaml="pyyaml", PIL="pillow", matplotlib="matplotlib", pyproj="pyproj",
              shapely="shapely", rasterio="rasterio", networkx="networkx", fastapi="fastapi", uvicorn="uvicorn",
              multipart="python-multipart", simpy="simpy", ortools="ortools", trimesh="trimesh")


def check_packages(install: bool = True):
    """A missing package used to surface as "500 Internal Server Error" on the first truck or car action.
    Check them all before starting, and install what is missing (python -m pip install -r requirements.txt)."""
    import importlib.util
    missing = sorted({pkg for mod, pkg in NEEDED.items() if importlib.util.find_spec(mod) is None})
    if not missing:
        return
    print(f"[run] missing Python packages: {', '.join(missing)}", flush=True)
    if not install:
        sys.exit(f"[run] install them first:  {PY} -m pip install -r requirements.txt")
    print(f"[run] installing them:  {PY} -m pip install -r requirements.txt", flush=True)
    r = subprocess.run([PY, "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")], cwd=ROOT)
    if r.returncode != 0:                      # pinned versions unavailable for this Python: take the latest ones
        r = subprocess.run([PY, "-m", "pip", "install", *missing], cwd=ROOT)
    importlib.invalidate_caches()
    still = [pkg for mod, pkg in NEEDED.items() if importlib.util.find_spec(mod) is None]
    if still:
        sys.exit(f"[run] could not install: {', '.join(still)}. Run:  {PY} -m pip install {' '.join(still)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true", help="build missing artefacts first")
    ap.add_argument("--rebuild", action="store_true", help="rebuild everything first")
    ap.add_argument("--annotator", action="store_true", help="also start the annotation editor on :8010")
    ap.add_argument("--no-annotator", action="store_true", help=argparse.SUPPRESS)   # old flag: now the default
    ap.add_argument("--no-install", action="store_true", help="do not install missing packages, only report them")
    a = ap.parse_args()
    check_packages(install=not a.no_install)
    if not (ROOT / "data" / "yard_annotations.geojson").exists():
        sys.exit("data/yard_annotations.geojson missing: run `python -m site_survey.discover` (Phase 1) first")
    if a.build or a.rebuild:
        build(a.rebuild)
    procs = [subprocess.Popen([PY, "-m", "api.main"], cwd=ROOT, env=_env())]
    if a.annotator:
        procs.append(subprocess.Popen([PY, "-m", "annotator.server"], cwd=ROOT, env=_env()))
    print("[run] Digital Twin of RNAIPL OBL yard:  http://127.0.0.1:8020   (everything on this one page)")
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
