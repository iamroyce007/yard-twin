"""Slot method 2: car pattern (spec 3.1.2).

Cars from every usable image date (co-registered) are pooled; per zone the row direction comes from
the image lattice, rows from the across-row histogram of car positions, the pitch from the Rayleigh
periodicity of along-row positions, and a slot grid is projected along each row (and over the empty
stretches, since other dates fill them). Implementation: site_survey.slots.zone_grid.
"""
from __future__ import annotations

import json

import numpy as np

from .common import DATA
from .slots import zone_grid  # noqa: F401  (re-exported)


def cars_all_dates(max_resid_m: float | None = None) -> np.ndarray:
    """Pool car points from every multi-date version (optionally only well-registered ones) + the
    reference detections."""
    md = DATA / "detections" / "multidate"
    summ = json.loads((md / "summary.json").read_text())
    pts = []
    for v in summ["versions"]:
        if max_resid_m is not None and v["registration"]["residual_m"] > max_resid_m:
            continue
        fc = json.loads((md / f"v{v['version']}.geojson").read_text())
        pts += [(f["properties"]["x_utm"], f["properties"]["y_utm"]) for f in fc["features"]]
    ref = json.loads((DATA / "detections" / "vehicles.geojson").read_text())
    pts += [(f["properties"]["x_utm"], f["properties"]["y_utm"]) for f in ref["features"] if f["properties"]["cls"] == "car"]
    return np.array(pts)
