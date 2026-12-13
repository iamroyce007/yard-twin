"""Package the photo-fitted cars (shape_fit.py + bake.py output) for the yard viewer.

  python tools/car_assets/package_photo_cars.py --iter 10

For every model and every configurator paint that has a fitted bake in candidates/iter<N>/:
  - data/3d/cars/photo/<Model>_<CODE>.glb      full detail (as fitted, 2048 px texture): selected car, 3D-model view
  - data/3d/cars/photo/<Model>_<CODE>_lod.glb  fleet detail: the same fitted shape re-lofted coarser
                                               (~1,500 triangles) and re-baked from the photos at 512 px
and data/3d/cars/photo/manifest.json mapping catalogue colour names (data/colours.csv) to paint files.
Catalogue colours with no fitted paint are listed under "missing"; the viewer keeps the traced shape
in the exact catalogue paint for those, rather than show a car in the wrong colour.
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys

import numpy as np
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bake as BK  # noqa: E402
import shape_fit as SF  # noqa: E402

CARS = ROOT / "data" / "3d" / "cars"
# Paints the configurator does not render. Built from a rendered paint by repainting the roof area: texels
# that are dark in the dual-tone version of another paint and not in its single-tone version get the
# single-tone texel recoloured by the ratio of the two body paints. Marked "derived" in the manifest.
DERIVED = {"Kiger": {"BIXYV1T": dict(name="radiant red", src="BIXYV", single="TEKAD", dual="BIYZK")}}
OUT = CARS / "photo"
MODELS = ["Duster", "Kiger", "Kwid", "Triber"]


def colour_map(model: str, codes: dict[str, str]) -> tuple[dict, list]:
    """catalogue colour name -> paint code. 'X dual-tone' -> the 'X ... black roof' paint."""
    rows = [r for r in csv.DictReader(open(ROOT / "data" / "colours.csv", encoding="utf-8")) if r["model"] == model]
    out, missing = {}, []
    for r in rows:
        name = r["colour"]
        dual = r.get("tone") == "dual" or name.lower().endswith("dual-tone")
        base = name.lower().replace(" dual-tone", "").strip()
        hit = None
        for code, pname in codes.items():
            p = pname.lower()
            if dual and p.startswith(base) and "roof" in p:
                hit = code
            if not dual and p == base:
                hit = code
        label = name if not dual or name.lower().endswith("dual-tone") else f"{name} dual-tone"
        if hit:
            out[label] = hit
        elif label not in missing:
            missing.append(label)
    return out, missing


def _tex(glb):
    import trimesh
    sc = trimesh.load(glb); g = list(sc.geometry.values())[0]
    return g, np.asarray(g.visual.material.baseColorTexture.convert("RGB"), np.float32)


def derive(m: str, code: str, d: dict, folder: Path, suffix: str = "") -> float:
    """Write <m>_<code><suffix>.glb in folder; returns the share of texels repainted."""
    import trimesh
    from PIL import Image
    from scipy.ndimage import binary_closing, binary_opening
    gs, ts = _tex(folder / f"{m}_{d['src']}{suffix}.glb")
    g1, t1 = _tex(folder / f"{m}_{d['single']}{suffix}.glb")
    g2, t2 = _tex(folder / f"{m}_{d['dual']}{suffix}.glb")
    assert np.allclose(gs.visual.uv, g1.visual.uv) and np.allclose(gs.visual.uv, g2.visual.uv), "UV layouts differ"
    lum = lambda t: t @ np.array([0.299, 0.587, 0.114], np.float32)
    roof = (lum(t2) < 0.6 * lum(t1)) & (lum(t1) > 45)
    roof = binary_closing(binary_opening(roof, iterations=1), iterations=2)
    pj = json.loads((CARS / "reference" / m / "paints.json").read_text())
    hx = lambda h: np.array([int(h[i:i + 2], 16) for i in (1, 3, 5)], np.float32)
    k = hx(pj[d["src"]]["hex"]) / np.maximum(hx(pj[d["single"]]["hex"]), 1)
    out = ts.copy(); out[roof] = np.clip(t1[roof] * k, 0, 255)
    mat = trimesh.visual.material.PBRMaterial(baseColorTexture=Image.fromarray(out.astype(np.uint8)), metallicFactor=0.1, roughnessFactor=0.5)
    tm = trimesh.Trimesh(gs.vertices, gs.faces, visual=trimesh.visual.TextureVisuals(uv=gs.visual.uv, material=mat), process=False)
    tm.export(folder / f"{m}_{code}{suffix}.glb")
    return float(roof.mean())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--iter", type=int, required=True)
    ap.add_argument("--lod-stations", type=int, default=40)
    ap.add_argument("--lod-ring", type=int, default=20)
    ap.add_argument("--lod-res", type=int, default=512)
    ap.add_argument("--lod-body-tris", type=int, default=1400)
    ap.add_argument("--sharp", type=float, default=12.0)
    ap.add_argument("--base", type=int, default=None, help="take paints not (yet) in --iter from this iteration")
    a = ap.parse_args()
    src = CARS / "candidates" / f"iter{a.iter}"
    lod_it = f"{a.iter}lod"
    lod_dir = CARS / "candidates" / f"iter{lod_it}"
    lod_dir.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    # coarser loft and wheels for the fleet
    SF.S, SF.N = a.lod_stations, a.lod_ring       # loft-only shapes: coarser loft
    SF.Car._wheels.__defaults__ = (14,)

    def simplify(car, V, F, kind):                 # free-form shapes fix their own grid: decimate the body instead
        import fast_simplification
        nw = len(car.Fw)
        Fb = F[:len(F) - nw]
        if len(Fb) <= a.lod_body_tris * 1.2:
            return V, F, kind
        used = np.unique(Fb); remap = -np.ones(len(V), int); remap[used] = np.arange(len(used))
        Vb, Fb2 = fast_simplification.simplify(V[used].astype(np.float32), remap[Fb].astype(np.int32),
                                               target_reduction=1 - a.lod_body_tris / len(Fb))
        Vw, Fw = V, F[len(F) - nw:]
        usedw = np.unique(Fw); rw = -np.ones(len(V), int); rw[usedw] = np.arange(len(usedw)) + len(Vb)
        V2 = np.vstack([Vb, V[usedw]]); F2 = np.vstack([Fb2, rw[Fw]])
        return V2, F2, np.concatenate([np.zeros(len(Fb2), int), kind[len(F) - nw:]])
    BK.MESH_HOOK = None
    BK.BOOST = 1.5
    man = dict(source=f"candidates/iter{a.iter} (shape_fit.py + bake.py, Renault configurator renders: internal use only)",
               models={})
    for m in MODELS:
        fit = src / f"{m}_fit.json"
        if not fit.exists():
            continue
        shutil.copy(fit, lod_dir / fit.name)
        pj = json.loads((CARS / "reference" / m / "paints.json").read_text())
        names = {c: p["name"] for c, p in pj.items() if not c.startswith("_")}
        base = CARS / "candidates" / f"iter{a.base}" if a.base else None
        where = {c: (src if (src / f"{m}_{c}.glb").exists() else base) for c in names}
        have = {c: n for c, n in names.items() if where[c] and (where[c] / f"{m}_{c}.glb").exists()}
        tr = json.loads((src / "trials.json").read_text()).get(m, {}) if (src / "trials.json").exists() else {}
        files = {}
        for code in have:
            shutil.copy(where[code] / f"{m}_{code}.glb", OUT / f"{m}_{code}.glb")
            best = tr.get(code, {}).get("best", {}) if where[code] == src else {}
            BK.BOOST = best.get("boost", 1.5)              # the base iteration's own bake: sharp 12, boost 1.5
            cams = tr[code]["cameras"] if code in tr and where[code] == src else None
            BK.MESH_HOOK = simplify
            BK.bake(m, lod_it, a.lod_res, best.get("sharp", a.sharp), code, cams=cams)
            BK.MESH_HOOK = None
            shutil.copy(lod_dir / f"{m}_{code}.glb", OUT / f"{m}_{code}_lod.glb")
            files[code] = dict(file=f"photo/{m}_{code}.glb", file_lod=f"photo/{m}_{code}_lod.glb", name=have[code],
                               score=best.get("score"))
            print(m, code, have[code], (best.get("score") or {}).get("overall"), flush=True)
        for code, d in DERIVED.get(m, {}).items():
            if not all(c in files and where.get(c) == src for c in (d["src"], d["single"], d["dual"])):
                continue
            share = derive(m, code, d, src)
            derive(m, code, d, lod_dir)
            shutil.copy(src / f"{m}_{code}.glb", OUT / f"{m}_{code}.glb")
            shutil.copy(lod_dir / f"{m}_{code}.glb", OUT / f"{m}_{code}_lod.glb")
            files[code] = dict(file=f"photo/{m}_{code}.glb", file_lod=f"photo/{m}_{code}_lod.glb", name=d["name"], score=None,
                               derived=f"no configurator render: {have[d['src']]} with the roof repainted ({share * 100:.1f} % of "
                                       f"the texture), roof area from the {have[d['single']]} single / dual-tone pair")
            have[code] = d["name"]
            print(m, code, "derived", flush=True)
        cmap, missing = colour_map(m, have)
        fj = json.loads(fit.read_text())
        man["models"][m] = dict(paints=files, colours=cmap, missing=missing, fit_iou=fj.get("fit_iou"))
    scores = src / "scores.json"
    sc = json.loads(scores.read_text()) if scores.exists() else {}
    from recon.car_profile import PROFILE_VIEW
    for m, v in man["models"].items():          # fit_paints.py output: the reference paint's best score
        ref = PROFILE_VIEW[m][0].split("_")[1]
        if (v["paints"].get(ref) or {}).get("score"):
            sc[m] = v["paints"][ref]["score"]
        real = [p["score"]["overall"] for p in v["paints"].values() if p.get("score")]
        v["paint_match_range"] = [min(real), max(real)] if real else None
    if sc:
        for m, v in man["models"].items():
            s_ = sc.get(m, {})
            v["photo_match"] = s_.get("overall")
            v["score_iou"] = {k: s_[k]["iou"] for k in ("side", "front34", "rear34") if k in s_}
            # error estimate: the same outline overlap measured twice by independent renderers (the fit's
            # GPU silhouette and match_score.py's offscreen render); the largest gap over the three views
            gaps = [abs(v["fit_iou"][k] - v["score_iou"][k]) for k in v["score_iou"] if v.get("fit_iou") and k in v["fit_iou"]]
            v["iou_err"] = round(max(gaps), 4) if gaps else None
    (OUT / "manifest.json").write_text(json.dumps(man, indent=1))
    print(json.dumps({m: dict(colours=len(v["colours"]), missing=v["missing"]) for m, v in man["models"].items()}, indent=1))


if __name__ == "__main__":
    main()
