"""Section 6 acceptance: geometry changes only with the user's OK (baseline in docs/CURRENT_STATE.md).
2026-12-10: annotations + markings re-baselined after the user asked for cars handed over at the lorry
(OBL bays B1-B3 moved onto truck loading area LA1; backup in data/annotations_history/)."""
import hashlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BASELINE = {
    "data/yard_annotations.geojson": "12cec5c7d72cfcf0c4a8cc238dec938f",
    "data/3d/markings.json": "bd50b6c1e49a4efee39ddb7df27a965a",
    "data/3d/structures.json": "1f3ca54a74a8b1deb304e294e7038c8e",
    "data/3d/terrain.json": "d624cdbe7cf7f7f29d8bfd99f7f2353b",
    "data/3d/tiles/scene.glb": "29987d4423c205b1726539017692a62f",
}


@pytest.mark.parametrize("rel,md5", BASELINE.items())
def test_geometry_file_unchanged(rel, md5):
    p = ROOT / rel
    if not p.exists():
        pytest.skip(f"{rel} not built")
    assert hashlib.md5(p.read_bytes()).hexdigest() == md5, f"{rel} changed: geometry edits need the user's OK"
