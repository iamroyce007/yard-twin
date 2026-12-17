"""Operations layer: runtime layout overlay (closures, construction zones, lane rules), rule-aware routing,
dynamic parking control and reallocation, VIN ledger and inventory, affinity-ranked truck loading, driver
roster and scheduling, truck fallback, conflict detection, roles and audit, GIS layout tools.

Everything here works on top of the existing engines (engines/, sim/, tracking/): the yard model stays
the static source of truth built from data/yard_annotations.geojson, the overlay (data/ops/overlay.json)
holds what changes at runtime. See docs/OPS.md.
"""
