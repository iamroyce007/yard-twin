"""Best photo-fitted car per configurator paint.

  python tools/car_assets/fit_paints.py --base 10 --iter 13 [Model ...]

The shapes stay those fitted in candidates/iter<base> (shape_fit.py). For every paint with all three
configurator views (side, front 3/4, rear 3/4):
  1. cameras: the saved cameras, and the same cameras refined on this paint's own car masks (Nelder-Mead on
     GPU silhouettes, 3/4 azimuths held within +-2 deg). Renders from other trims (dual-tone paints come
     from higher trims) sit a few pixels differently in the frame;
  2. texture: bake.py with each blend setting in SETTINGS, with each camera set;
  3. score: match_score.py's outline IoU x colour against this paint's own renders, mean over the views.
The best version (the base iteration's own bake counts as a candidate too) is kept as
candidates/iter<iter>/<Model>_<CODE>.glb; every trial goes to iter<iter>/trials.json.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from scipy.optimize import minimize

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bake as BK  # noqa: E402
import match_score as MS  # noqa: E402
import shape_fit as SF  # noqa: E402
from photo_car2 import REF, car_mask  # noqa: E402

CARS = ROOT / "data" / "3d" / "cars" / "candidates"
# (sharp, side boost). Strong side priority: softer or side-equal blends ghost (doubled wheels on the side) even when
# they score a little higher overall; Kwid BIYWP: 8/1e3 0.877 clean side 0.940, 4/1.5 0.882 ghosted side 0.903
SETTINGS = [(8.0, 1e3), (12.0, 1e3), (16.0, 1e4)]
NAMES = ("side", "front34", "rear34")


def refine(V, F, centre, msk, p0, az_rng):
    small = cv2.resize(msk.astype(np.uint8), (msk.shape[1] // SF.DS, msk.shape[0] // SF.DS), interpolation=cv2.INTER_AREA) > 0

    def loss(p):
        if not az_rng[0] <= p[0] <= az_rng[1]:
            return 2.0
        s = SF.sil(V, F, p, centre, small.shape)
        return 1 - (s & small).sum() / max((s | small).sum(), 1)
    l0 = loss(p0)
    r = minimize(loss, p0, method="Nelder-Mead", options=dict(maxiter=600, xatol=1e-4, fatol=1e-5))
    return (r.x, 1 - r.fun) if r.fun < l0 else (p0, 1 - l0)


def score(glb, model, code, cams):
    V, F, UV, tex = MS.load(glb)
    out = {}
    for i, v in enumerate(NAMES):
        s = MS.score_view(V, F, UV, tex, model, code, v, cam_saved=cams[i])
        out[v] = {k: round(x, 4) for k, x in s.items()}
    out["overall"] = round(float(np.mean([out[v]["match"] for v in NAMES])), 4)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*", default=["Duster", "Kiger", "Kwid", "Triber"])
    ap.add_argument("--base", type=int, default=10)
    ap.add_argument("--iter", type=int, required=True)
    ap.add_argument("--codes", default="", help="comma list: only these paint codes")
    ap.add_argument("--skip-done", action="store_true", help="skip paints already in trials.json")
    ap.add_argument("--refine", action="store_true", help="also try cameras refined on this paint's masks")
    a = ap.parse_args()
    src, dst = CARS / f"iter{a.base}", CARS / f"iter{a.iter}"
    work = CARS / f"iter{a.iter}work"            # trials are baked here, so dst only ever holds finished bests
    dst.mkdir(parents=True, exist_ok=True); work.mkdir(parents=True, exist_ok=True)
    tp = dst / "trials.json"
    trials = json.loads(tp.read_text()) if tp.exists() else {}
    only = set(filter(None, a.codes.split(",")))
    for m in a.models:
        rec = json.loads((src / f"{m}_fit.json").read_text())
        shutil.copy(src / f"{m}_fit.json", dst / f"{m}_fit.json")
        shutil.copy(src / f"{m}_fit.json", work / f"{m}_fit.json")
        SF.K = rec["knots"]
        car = SF.Car(m)
        V, F, _ = car.mesh(np.array(rec["shape"]))
        centre = np.array([0.0, car.H / 2, 0.0])
        saved = [np.array(p) for p in rec["cameras"]]
        pj = json.loads((REF / m / "paints.json").read_text())
        codes = sorted({p.name.split("_")[1] for p in (REF / m).glob("paint_*_side.jpg")})
        for code in codes:
            if only and code not in only:
                continue
            if a.skip_done and code in trials.get(m, {}) and (dst / f"{m}_{code}.glb").exists():
                continue
            if not all((REF / m / f"paint_{code}{suf}.jpg").exists() for _, suf, _, _ in SF.VIEWS):
                print(m, code, "skipped: a view is missing", flush=True); continue
            masks = [car_mask(np.asarray(Image.open(REF / m / f"paint_{code}{suf}.jpg").convert("RGB"))) for _, suf, _, _ in SF.VIEWS]
            ref_cams = []
            for j, (name, _, az, _) in enumerate(SF.VIEWS if a.refine else []):
                rng = (np.radians(84), np.radians(96)) if name == "side" else (np.radians(az - 2), np.radians(az + 2))
                ref_cams.append(refine(V, F, centre, masks[j], saved[j], rng)[0])
            cand = []
            base_glb = src / f"{m}_{code}.glb"
            if base_glb.exists():
                cand.append((dict(source=f"iter{a.base}", cams="saved"), base_glb, saved))
            best = None
            for cams_name, cams in ((("saved", saved), ("refined", ref_cams)) if a.refine else (("saved", saved),)):
                for sharp, boost in SETTINGS:
                    BK.BOOST = boost
                    BK.bake(m, f"{a.iter}work", 2048, sharp, code, cams=cams)
                    t = work / f"_trial_{m}_{code}_{len(cand)}.glb"
                    shutil.move(work / f"{m}_{code}.glb", t)
                    cand.append((dict(sharp=sharp, boost=boost, cams=cams_name), t, cams))
                    sc = score(t, m, code, cams)
                    cand[-1][0]["score"] = sc
                    if best is None or sc["overall"] > best[0]["score"]["overall"]:
                        best = cand[-1]
                        best = (best[0], t, best[2])
            for c in cand:
                if "score" not in c[0]:
                    c[0]["score"] = score(c[1], m, code, c[2])
                    if c[0]["score"]["overall"] > best[0]["score"]["overall"]:
                        best = (c[0], c[1], c[2])
            shutil.copy(best[1], work / f"_final_{m}_{code}.glb")
            for t in work.glob(f"_trial_{m}_{code}_*.glb"):
                t.unlink()
            (work / f"{m}_{code}_bake.json").unlink(missing_ok=True)
            shutil.move(work / f"_final_{m}_{code}.glb", dst / f"{m}_{code}.glb")
            trials.setdefault(m, {})[code] = dict(name=pj.get(code, {}).get("name"), best=best[0],
                                                  cameras=[list(map(float, p)) for p in best[2]],
                                                  trials=[c[0] for c in cand])
            tp.write_text(json.dumps(trials, indent=1))
            b = best[0]
            print(f"{m} {code}: best {b['score']['overall']:.4f} ({b.get('source') or str(b['sharp'])+'/'+str(b['boost'])}, cams {b['cams']}) "
                  f"of {len(cand)}; base {cand[0][0]['score']['overall'] if base_glb.exists() else '-'}", flush=True)


if __name__ == "__main__":
    main()
