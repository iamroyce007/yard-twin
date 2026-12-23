"""The 3D car files the viewer draws: they parse, match the catalogue size and stand on their wheels."""
import csv, json, struct
from pathlib import Path
import numpy as np, pytest

ROOT = Path(__file__).resolve().parents[1]
SIZE = {}
for r in csv.DictReader(open(ROOT / "data/models.csv", encoding="utf-8-sig")):
    SIZE[r["model"]] = [float(r[k]) / 1000 for k in ("length_mm", "width_mm", "height_mm")]


def load(name):
    b = (ROOT / f"data/3d/cars/models/{name.lower()}.bin").read_bytes(); n = struct.unpack("<I", b[:4])[0]
    return json.loads(b[4:4 + n]), b, 4 + n


@pytest.mark.parametrize("name", ["Kwid", "Kiger", "Triber", "Duster"])
def test_model_file(name):
    h, b, base = load(name); L, W, H = SIZE[name]
    for lod, tol in (("hero", .01), ("fleet", .05), ("mid", .10), ("far", .16)):
        P = []
        for part, q in h["lod"][lod].items():
            v = np.frombuffer(b, "<i2", q["n"] * 3, base + q["p"]).reshape(-1, 3) / 1e4
            ix = np.frombuffer(b, "<u4" if q["big"] else "<u2", q["t"] * 3, base + q["i"])
            assert q["t"] > 0 and ix.max() < q["n"]
            if part in ("body", "roof"): P.append(v)
        P = np.vstack(P)
        assert np.abs(P[:, 0]).max() * 2 <= W + .05                      # paint stays inside the catalogue width
        assert P[:, 1].max() <= H + .02
        assert L - .35 <= np.ptp(P[:, 2]) <= L + tol
    z = sorted({round(w[2], 3) for w in h["wheels"]}); assert len(h["wheels"]) == 4 and len(z) == 2
    assert .55 < (z[1] - z[0]) / L < .70 and all(.25 < w[1] < .40 for w in h["wheels"])
    assert min(h["iou"].values()) > .95                                  # outline overlap with the reference pictures
