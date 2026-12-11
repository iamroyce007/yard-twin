"""Vehicle assets. MVP: procedural low-poly proxies built in the viewer (body + cabin boxes) from the
dimensions below, one InstancedMesh per type. To use real models, drop CC0/CC-BY glTF files in
web3d/assets/ and list them under "gltf" (docs/ASSETS.md); the viewer scales them to these sizes.
"""
from __future__ import annotations

from twin.geo import config

ROOF_FALLBACK = "#111214"   # dual-tone roof with no hex / no confirmed name: rendered black and flagged


def colours() -> tuple[dict, dict, dict, dict]:
    """paint (vehicles.colour) -> body hex and dual-tone paint -> roof hex, from data/colours.csv; keyed by model
    too (the same paint name is measured separately on each model's configurator render)."""
    from twin.catalog import load
    body, roof, bm, rm = {}, {}, {}, {}
    for c in load().colours:
        body.setdefault(c.paint, c.hex)
        bm.setdefault(c.model, {})[c.paint] = c.hex
        if c.tone == "dual":
            roof.setdefault(c.paint, c.roof_hex or ROOF_FALLBACK)
            rm.setdefault(c.model, {})[c.paint] = c.roof_hex or ROOF_FALLBACK
    return body, roof, bm, rm


def build() -> dict:
    sz = config()["slots"]["sizes_m"]
    # slot sizes include clearance; car bodies are ~0.75 m narrower and ~0.5 m shorter
    dims = {t: dict(w=round(w - 0.75, 2), l=round(l - 0.5, 2), h={"SUV": 1.70, "SEDAN": 1.48, "HATCHBACK": 1.52}[t])
            for t, (w, l) in sz.items()}
    dims["TRUCK"] = dict(w=2.6, l=18.0, h=3.8)
    body, roof, bm, rm = colours()
    return dict(types=dims, colours=body, roof_colours=roof, colours_by_model=bm, roof_by_model=rm, roof_fallback=ROOF_FALLBACK, default_colour="#9aa0a6", gltf={},
                note="procedural proxies; see docs/ASSETS.md to swap in glTF models")
