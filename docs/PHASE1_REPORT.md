# Phase 1: site discovery and annotation (checkpoint)

Reproduce: `make phase1` (≈2.5 min from cache). Numbers below are from `data/qa/site_report.json`.

## What was found

| | |
|---|---|
| Imagery | Esri World Imagery **z18, 0.58 m/px**, 3584 × 3840 px mosaic covering 2 × 2 km (z19 is placeholder-only here) |
| Detections | 42,574 car points (classical detector, whole box) · 14 large vehicles (YOLOv8-OBB, after NMS) |
| Clusters | 323 DBSCAN clusters (eps 12 m, min 15) → **21 primary yard zones**, 10 "other site", 86 rejected (sparse, unaligned or on roofs) |
| **Yard boundary** | **28.3 ha**, one irregular polygon around the seed point. No growth needed: no yard zone touches the box edge |
| Vehicles parked (estimate) | **≈6,700** cars inside the 21 zones; ≈8,000 detections inside the boundary (incl. loosely parked cars and some false positives) |
| **Draft slots** | **9,136** (SEDAN 8,828 · HATCHBACK 308 · SUV 0). Types inferred from pitch only, all flagged for review |
| Lanes | 458 polylines, 19.2 km (aisles from row gaps, open-area skeleton, connectors) |
| Gates | 1 detected crossing (G1, south edge) + entry/exit placed by fallback (nearest the plant / nearest the highway junction) |
| OBL bays | 4 candidates on the widest open hardstand (B1 nearest the exit). **No car carriers in the yard** in this image |
| Trucks | 14, all 340–1,000 m away: on the highway east of the yard and at the plant to the north-east |

Zone detail (largest first): Z01 west block 7.9 ha, 3,024 cars, 4,453 slots, 39 rows, pitch 2.46 m ·
Z02 L-lot 3.2 ha, 1,204 cars, 1,596 slots · Z03 seed lot (west half) 1.7 ha, 681 cars, 857 slots · Z04–Z21 small blocks of 45–221 cars.
Rows run E–W (bearing ≈ 89°) in most lots and N–S in the north lot and a few small blocks.

## Images

| File | Shows |
|---|---|
| `data/qa/qa_detections_overview.jpg` | every detection over the 2 km mosaic |
| `data/qa/qa_detections_zoom.jpg` | 3× zoom on the seed lot: one dot per detected car |
| `data/qa/qa_zones.jpg` | zones by role (primary / other site / rejected), boundary, trucks |
| `data/qa/qa_layout.jpg` | current annotation file: slots by type, lanes, obstructions, gates, bays |
| `docs/img/annotator_overview.png`, `annotator_zone_selected.png` | the editor |

## Known errors in the draft (please fix in the editor)

1. **Packed white-car block at the seed point is marked as an obstruction (roof).** Delete that obstruction, draw a `parking_zone` over it and press *Regenerate*. It fills with a synthetic grid: 7 E–W rows, ≈180 slots.
2. Thin boundary strip along the plant's **west wall** to the north (pavement leak): trim it.
3. "South annex" below the south access road (blue slots): possibly a ribbed shed roof, not parking.
4. Sparse parking on the **east half of the seed lot** and the empty marked bays are inside the boundary but have no slots. Draw zones there if they are slot areas.
5. Some lanes are skeleton artefacts in open hardstand (diagonals). Fine for routing drafts; correct them if you know the circulation.

## Questions for you

1. **East strip** (cars beside the east warehouse, ≈12.833, 79.950): same yard or another operator?
2. **Slot types**: which zones hold SUVs / sedans / hatchbacks? (Not measurable at 0.58 m.)
3. **Gates**: where are the VDS entry gate and the truck exit gate? Where are Stop 1 and the inspection point?
4. **OBL loading**: where do car carriers load, and how many bays operate in parallel?
5. **Circulation**: any one-way lanes or speed limits?
6. Higher-resolution imagery (drone orthophoto, or a Google Earth / KML export) would let the YOLO path measure car length and heading, which would draft slot types properly.

When you have corrected the layout, save it in the editor. Phase 2 (graph, reachability, capacity) reads only `data/yard_annotations.geojson`.
