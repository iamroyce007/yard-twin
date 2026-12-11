"""Phase 3: generated car meshes match data/models.csv within +-20 mm, wheels match the wheelbase."""
import pytest

from recon.cars import bbox, build
from twin.catalog import load

TOL = 0.020


@pytest.fixture(scope="module")
def cars():
    return build()


def test_all_catalogue_models_have_meshes(cars):
    assert set(cars["models"]) == set(load().models)


@pytest.mark.parametrize("lod", ["lod0", "lod1", "lod2"])
def test_dimensions_within_20mm(cars, lod):
    for name, m in cars["models"].items():
        d = m["dims_m"]
        lo, hi = bbox(m["lods"][lod])
        assert abs((hi[2] - lo[2]) - d["length"]) <= TOL, name
        assert abs((hi[0] - lo[0]) - d["width"]) <= TOL, name
        assert abs((hi[1] - lo[1]) - d["height"]) <= TOL, name
        assert abs(lo[1]) <= TOL, name                      # stands on the ground


def test_wheelbase_and_front_at_minus_z(cars):
    for name, m in cars["models"].items():
        w = m["lods"]["lod0"]["wheels"]
        zs = sorted({round(p[2], 4) for p in w})
        assert len(zs) == 2 and abs((zs[1] - zs[0]) - m["dims_m"]["wheelbase"]) <= TOL, name
        lo, hi = bbox(m["lods"]["lod0"])
        assert abs(lo[2] + m["dims_m"]["length"] / 2) <= TOL      # front bumper at -L/2


def test_valid_indices(cars):
    for m in cars["models"].values():
        for part in ("body", "glass", "roof"):
            g = m["lods"]["lod1"][part]
            n = len(g["position"]) // 3
            assert len(g["index"]) % 3 == 0 and max(g["index"]) < n
