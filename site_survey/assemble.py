"""Assemble data/yard_annotations.geojson (single source of truth for yard geometry).

Feature kinds: yard_boundary, parking_zone, slot, lane, obstruction, entry_gate, exit_gate,
obl_bay, inspection_point, stop_1, gate_candidate.

Re-run policy ("reruns use my corrections"):
- every feature the editor creates or changes carries `edited: true` (and `source: user`)
- on re-assembly, all edited features are kept verbatim; untouched draft features are replaced
  by the fresh drafts, except where a user edit already covers them:
    * yard_boundary / entry_gate / exit_gate / obl_bay / inspection_point / stop_1: if any
      feature of that kind was edited, no draft of that kind is added
    * parking_zone: drafts overlapping an edited zone are skipped
    * slot / lane: drafts inside an edited zone are skipped (the editor regenerates those)
    * deleted drafts are remembered in `properties.deleted_drafts` (by fid) and not re-added
`--force` discards everything and starts from the drafts.

Usage: python -m site_survey.assemble [--force]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time

from shapely.geometry import shape
from shapely.ops import unary_union
from shapely.strtree import STRtree

from .common import DATA

OUT = DATA / "yard_annotations.geojson"
SINGLETON_KINDS = {"yard_boundary", "entry_gate", "exit_gate", "obl_bay", "inspection_point", "stop_1"}


def _fid(kind: str, geom: dict, extra: str = "") -> str:
    h = hashlib.sha1((kind + json.dumps(geom, sort_keys=True)[:4000] + extra).encode()).hexdigest()[:10]
    return f"{kind}:{h}"


def draft_features() -> list[dict]:
    d = DATA / "drafts"
    feats = []

    def add(fn, kind_override=None, keep=lambda p: True, prop_map=lambda p: p):
        p = d / fn
        if not p.exists():
            return
        for f in json.loads(p.read_text())["features"]:
            pr = f["properties"]
            if not keep(pr):
                continue
            pr = dict(prop_map(dict(pr)))
            pr["kind"] = kind_override or pr.get("kind")
            pr.setdefault("source", "draft")
            pr["edited"] = False
            pr["fid"] = pr.get("fid") or _fid(pr["kind"], f["geometry"], str(pr.get("slot_id", pr.get("lane_id", ""))))
            feats.append(dict(type="Feature", geometry=f["geometry"], properties=pr))

    add("yard_boundary_draft.geojson", "yard_boundary")
    add("zones_draft.geojson", "parking_zone", keep=lambda p: p.get("role") == "primary",
        prop_map=lambda p: dict(zone_id=p["zone_id"], zone_name=p["zone_id"], slot_type="MIXED",
                                slot_type_draft=p.get("slot_type_draft"), cars_detected=p["cars"],
                                area_m2=p["area_m2"], row_bearing_deg=p.get("row_bearing_deg"),
                                pitch_m=p.get("pitch_m"), pitch_source=p.get("pitch_source"),
                                rows=p.get("rows"), slots=p.get("slots"), source="draft:dbscan"))
    add("slots_draft.geojson", "slot")
    add("lanes_draft.geojson", "lane")
    add("obstructions_draft.geojson", "obstruction")
    add("gates_draft.geojson")
    add("obl_bays_draft.geojson", "obl_bay")
    return feats


def assemble(force: bool = False) -> dict:
    drafts = draft_features()
    if OUT.exists() and not force:
        cur = json.loads(OUT.read_text())
        edited = [f for f in cur["features"] if f["properties"].get("edited")]
        deleted = set(cur.get("properties", {}).get("deleted_drafts", []))
        meta = cur.get("properties", {})
    else:
        edited, deleted, meta = [], set(), {}

    edited_kinds = {f["properties"]["kind"] for f in edited}
    edited_fids = {f["properties"].get("fid") for f in edited}
    ez = [shape(f["geometry"]) for f in edited if f["properties"]["kind"] == "parking_zone"]
    tree = STRtree(ez) if ez else None
    ez_union = unary_union(ez).buffer(3 / 111_320) if ez else None   # ~3 m (geometry is lon/lat)

    def covered(g, pred="intersects"):
        return tree is not None and len(tree.query(g, predicate=pred)) > 0

    out = list(edited)
    skipped = 0
    for f in drafts:
        k, fid = f["properties"]["kind"], f["properties"]["fid"]
        if fid in deleted or fid in edited_fids:
            skipped += 1
            continue
        if k in SINGLETON_KINDS and k in edited_kinds:
            skipped += 1
            continue
        g = shape(f["geometry"])
        if k == "parking_zone" and covered(g):
            skipped += 1
            continue
        if k == "slot" and covered(g.centroid, "within"):
            skipped += 1
            continue
        if k == "lane" and ez_union is not None and g.within(ez_union):
            skipped += 1
            continue
        out.append(f)
    meta.update(dict(updated=time.strftime("%Y-%m-%dT%H:%M:%S"), crs="EPSG:4326",
                     note="single source of truth for yard geometry; edit with annotator/",
                     deleted_drafts=sorted(deleted)))
    fc = dict(type="FeatureCollection", properties=meta, features=out)
    OUT.write_text(json.dumps(fc))
    from collections import Counter
    cnt = Counter(f["properties"]["kind"] for f in out)
    print(f"[assemble] {OUT.name}: {dict(cnt)} (kept {len(edited)} edited, skipped {skipped} drafts)")
    return fc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="discard edits and rebuild from drafts")
    assemble(ap.parse_args().force)


if __name__ == "__main__":
    main()
