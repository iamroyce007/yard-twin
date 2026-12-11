"""Slot method 3: rules-based reference layout (spec 3.1.3).

Fills a zone polygon with the standard 90-degree layout: double rows of slots (config sizes) and a
6 m aisle, along the image-lattice direction closest to the zone's long axis.
Implementation: site_survey.slots.zone_grid(..., _synthetic=True). The full layout optimiser
(angles 90/60/45, type mixes, lanes and truck areas kept free) is capacity/layout_optimizer.py.
"""
from __future__ import annotations

import numpy as np

from .slots import zone_grid


def rules_layout(zone_utm, cfg_slots: dict, obstacles=None, boundary=None, zone_id: str = "Z"):
    slots, info = zone_grid(zone_utm, np.zeros((0, 2)), cfg_slots, obstacles, boundary, zone_id, None, _synthetic=True)
    info.pop("_aisles", None)
    return slots, info
