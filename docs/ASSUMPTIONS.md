# Assumptions and open questions

Every place where the twin guesses about the real yard is listed here. Items marked **ASK** need
your answer; they are also listed at the end of `docs/PHASE1_REPORT.md`.

## Data sources and environment

| # | Assumption / deviation | Why | Impact |
|---|---|---|---|
| A1 | Imagery is **Esri World Imagery z18 (≈0.58 m/px)**, not z19. | Esri serves only a "Map data not yet available" placeholder tile at z19 for this area (all 784 tiles identical, 2521 bytes). The downloader now detects placeholders by hash and refuses to stitch them. | Cars are ~4×8 px. Individual car length/heading cannot be measured. |
| A2 | **YOLOv8m-OBB (DOTA) is kept but finds no cars at z18** (0 detections even at conf 0.05 and 2–5× upsampling). It still detects long vehicles (14 trucks after NMS). Cars come from a **classical blob detector** (difference of Gaussians + saturation, with vegetation/roof masks), one point per car. | DOTA training imagery is mostly 0.1–0.3 m GSD. | Car heading/length are not measured (`size_measured: false`, nominal 4.5 × 1.8 m). If you supply ≤0.3 m imagery (drone orthophoto, Google Earth export), the YOLO path takes over automatically. |
| A3 | ~~OpenStreetMap is not used yet.~~ **Resolved:** OSM was fetched later (data/osm/, 141 buildings) and is used for obstacles and 3D. Original note: `overpass-api.de` is allowed by the network policy, but every request is cut mid-response at the proxy ("tunnel closed mid-exchange"), even a tiny query. | Network/proxy issue, not a code issue. | Buildings come from an imagery-based roof mask instead of OSM. Every OSM consumer (detection mask, obstacles, lanes, editor layers) picks up `data/osm/*.geojson` automatically once it exists: run `python -m site_survey.osm`. |
| A4 | The Python package is `site_survey/`, not `site/`. | A top-level package called `site` shadows Python's built-in `site` module and cannot be imported. | Naming only. |
| A5 | Torch is installed from PyPI (the CUDA build, which runs on CPU). | `download.pytorch.org` is not allowed by the network policy. | None (inference is cached per window). |

## Yard extent

| # | Assumption | Status |
|---|---|---|
| B1 | The yard is the set of dense, aligned car clusters **chained to the seed point** (zone gaps ≤ 150 m, which bridges the tree belts and internal roads). | Draft |
| B2 | Other car-park clusters are reported as `other_site`, not merged: the separate plant **north-east, across the highway** (~400 m away) and the **east strip next to the east warehouse** (~12.833, 79.950). | **ASK**: is the east strip part of this yard? |
| B3 | No primary zone touches the 2 km box edge, so the box was not grown. The growth loop is implemented and runs (`site.grow_m`, `max_grow_steps`). | Verified |
| B4 | The boundary is grown over contiguous paved hardstand from the car zones. Access roads narrower than 12 m are cut. The boundary never extends more than 50 m from a car zone. | Draft. Known errors: a thin strip along the plant's west wall (north), and the small "south annex" below the access road, which may be a ribbed shed roof rather than parking. |

## Layout

| # | Assumption | Status |
|---|---|---|
| C1 | **Slot types cannot be read from z18 imagery.** Types are drafted from the measured slot pitch (≥2.75 m → SUV, ≤2.40 m → HATCHBACK, else SEDAN). Every slot is flagged `review: true`. | **ASK**: SUV / sedan / hatchback split per zone, or a rule (e.g. "west block = SUVs"). |
| C2 | Slot sizes are your defaults: SUV 2.7×5.2, SEDAN 2.5×5.0, HATCHBACK 2.4×4.5 m. The along-row pitch is measured per zone (2.2–2.9 m observed). | Draft |
| C3 | Row direction comes from the image lattice. The across-row axis is the one whose car-position histogram shows aisle gaps. Rows run E–W in most lots and N–S in the north lot and a few small zones. | Visually checked |
| C4 | Slots exist only inside detected car zones. Empty marked bays (e.g. the open SE hardstand of the seed lot) have no slots. | Draw a zone in the editor and press *Regenerate*. Empty zones get a synthetic grid (double rows + 6 m aisle). |
| C5 | Lanes = row gaps ≥ 4 m (aisles) + the skeleton of free pavement ≥ 5 m wide + connectors. All lanes are drafted **two-way at 15 km/h (aisles 10 km/h)**. | **ASK**: one-way circulation rules, speed limits. |
| C6 | **Gates:** only one paved route crossing the boundary was found (G1, south edge, next to a small building). Entry and exit are fallbacks: entry = boundary point nearest the plant, exit = boundary point nearest the highway junction. | **ASK**: where are the VDS entry gate and the truck exit gate? |
| C7 | **OBL bays:** no car carriers were detected inside the yard (14 trucks were found, all ≥340 m away on the highway or at the other plant). Bay candidates B1–B4 are the widest open hardstand areas, ranked by size and closeness to the exit. | **ASK**: where do car carriers load, and how many bays work in parallel? |
| C8 | Obstructions = imagery roof mask inside the yard. **One false positive:** a packed block of white cars right at the seed point is labelled as a roof (fix: delete the obstruction, draw a zone, regenerate). Pillars, poles and drains cannot be seen at this resolution. | **ASK**: list of fixed obstructions if available |
| C9 | Inspection point and Stop 1 are not placed; they cannot be identified from imagery. | **ASK** |

## Corrections applied after Phase 1 review (data/corrections.geojson)

| # | Correction | Status |
|---|---|---|
| D1 | The seed block north of lat 12.831372 is parking, not a roof (packed white cars). It is a clear area; the shed stays an obstruction. | Applied |
| D2 | Slot type per zone: Z01 hatchback (smallest measured pitch, 2.46 m), Z02/Z03/Z22 SUV, others sedan (`config.yaml slots.zone_types`). | **ASK**: confirm |
| D3 | 3 OBL bays (B1–B3, from draft candidates), **4 loading positions each**. | **ASK**: real count |
| D4 | Entry gate G1 (VDS side), exit/truck gate G2. Trucks enter and leave by G2. Stop 1 and the inspection point are placed just inside G1. | **ASK** |
| D5 | 871 slots that overlap a better slot by > 20 % are unusable (reports/iterations.md E1). Usable slots: 8,387. | Applied |
| D6 | 73 slots are unreachable from the lane graph (59 in Z12, possibly a roof). They are BLOCKED. | **ASK**: is Z12 parking? |

## Simulation and engines (all synthetic until real data is supplied in data/real/)

| # | Assumption | Value |
|---|---|---|
| E1 | Arrivals per day | 600–900; model mix from 2025 production (F1), not a slot mix |
| E2 | Dwell | fast movers ~4 days, slow ~15 days; mean 7.2 days |
| E3 | **Allocation score deviates from the spec's literal formula:** the distance term is a *demand band* `|dist_norm − (1 − demand_norm)|`, so fast movers go near the OBL and slow movers further out, instead of every car going as near as possible. The literal formula fills the near zone with slow movers within days. | design choice |
| E4 | Baseline: random slot, **FIFO** pick, first free bay, round-robin drivers (like-for-like). The spec's nearest-VIN baseline is reported as a secondary comparison: it is faster but breaks FIFO (25k violations in 30 days). | reports/kpi_comparison.md |
| E5 | Drivers: 8 inbound, 12 outbound, up to 4 per truck. Walk 1.4 m/s; shuttle above 250 m (4 m/s + 60 s wait). | **ASK** |
| E6 | Times: park/unpark 30 s, relocation 90 s, handover 30 s, load 240 s per car, truck check-in/out 600 s each, truck 10 km/h in the yard | **ASK** |
| E7 | Car carriers hold 6–8 cars (20 % / 50 % / 30 %) | **ASK** |
| E8 | Re-striping assumes 6 % of stalls are lost to cross-aisles and access (capacity/layout_optimizer.py) | estimate |
| E9 | Effective capacity rule: TAT P90 within +10 % of the 70 % fill run, relocations < 0.25 per pick, no car waiting for a slot | reports/capacity.md |
| E10 | Sensor mocks: scan 2 % dropout; UWB 0.3 m noise, 5 % dropout; GPS 3 m, 10 %; RFID zone reads, 5 %; camera occupancy without VIN, 3 % | tracking/sources.py |

## Vehicle data and model mix (Phase 2, 2026-12-10; decided by Claude at the user's request "find the apt answer")

Vehicle facts come only from data/models.csv, variants.csv and colours.csv (data/SOURCES.md). The rows below are simulation inputs or interpretations, not vehicle data.

| # | Assumption | Status |
|---|---|---|
| F1 | Model share of arrivals and orders = 2025 production (Kwid 11,869, Kiger 14,479, Triber 27,864). Duster has no 2025 figure; it is given Kwid's figure, the smallest known (`config.yaml sim.duster_share_production`). Shares: Kwid 18 %, Kiger 22 %, Triber 42 %, Duster 18 %. | **Flagged**: replace with real dispatch data |
| F2 | Slot class per model from length and the repo's thresholds (`slots.length_thresholds_m`): Kwid, Kiger, Triber → HATCHBACK (≤ 4.1 m); Duster → SEDAN (≤ 4.55 m). A width+length fit rule (car = slot − 0.75 m × 0.5 m) would put Kiger/Triber in SEDAN slots, but then the drafted zone types (D2) cannot hold the stock (about 750 cars without a slot). A 1.75 m-wide car in the measured 2.46 m pitch of the hatchback rows leaves 0.71 m. | **Flagged**: depends on D2 zone types |
| F3 | Variant share is equal within a model; paint share is equal over the paints offered on a variant. | **Flagged**: no data |
| F4 | Dual-tone paints are stored as `"<colour> dual-tone"` in `vehicles.colour` and `orders.colour`, with the roof name in the new nullable `vehicles.roof_colour` and the VDS_ENTRY payload key `roof_colour`. The Duster roof name is not confirmed (NULL); it renders black (`#111214`, `recon/assets.py ROOF_FALLBACK`). The Mystery Black hex is not given and also renders black. | Applied |
| F5 | VINs are synthetic (valid check digit, WMI "MEX"); they encode no real Renault data. | Synthetic |
| F6 | Gates: G1 and G2 stay where drafted and are used by cars and trucks ("same gates"). | Applied (no geometry change) |
| F7 | The 3 `truck_staging` features from the imagery inspection were rejected ("nothing in shed"). They stay in the file but are hidden in the 2D and 3D views and unused. | Applied |
| F8 | The 124 × 12 m rectangle at 12.83132, 79.94524 (OSM building w1053244069) is the truck loading area (user correction). It is now `kind = truck_loading_area` (LA1): not an obstruction, not extruded in 3D. The OBL bays B1–B3 were not moved. | Applied; bay positions **ASK** |
| F9 | For Phase 5 routing: cars park forward-in and reverse out on slot access edges only; turning circle 10.86 m (the Duster figure) for every car, and the other models' routes say "turning circle not confirmed". | Applied (`config.yaml drive:`) |

## Phases 3–8 (2026-12-10; the user said "no need license … continue all phases, don't ask permission")

| # | Assumption | Status |
|---|---|---|
| G1 | Car shapes are original parametric lofts sized from data/models.csv. The data does not give the front/rear overhang split (52–56 % of L − WB at the front), wheel radius (0.29–0.34 m), belt, glass or roof lines, so these are visual choices, the same for every car of a model. They are not look-alikes of the real cars. Licensed models can replace them later. | Visual only |
| G2 | Unidentified cars (imagery detections) are drawn with Kiger proportions in grey and labelled "unidentified". | Visual only |
| G3 | Routing costs: 2 s per radian of turn and 6 s per gear change. No forward turn sharper than 135° at a lane node. | Tunable (`drive:`) |
| G4 | Where the gap between two lane nodes is shorter than the turning circle needs (mostly the turn into or out of a slot), the path keeps the lane geometry, steering is shown at full lock (about 26°) and the route is flagged. A real car swings wide across the aisle there. | Flagged per route |
| G5 | Body roll 0.9° per m/s² of lateral acceleration, pitch 0.6° per m/s² of longitudinal acceleration, and wheel radius 0.31 m for spin, all visual only. | Visual only |
| G6 | One-way proposal: Robbins orientation (DFS, straight-ahead first). Bridges, snap links and inferred links stay two-way. It is not applied; switch it on with `drive.use_one_way_proposal` or the "one-way proposal" box. | **Needs review** |
| G7 | The 6-car demo uses random slots, models and paints. It shows routing and reservations, not real orders. | Synthetic |


## H. FIFO ship-time parking, one-way, configurator-derived shapes and paint (2026-12-10)
- H1 Ship ETA:
  - Each truck's order lines are due at `truck_in_ts`. The order book is assumed known 3 days ahead; beyond that, the average daily rate per model-variant-colour over the order period applies.
  - FIFO within a model-variant-colour is by VDS entry time.
  - 14 days maps to the farthest distance band. These are config values, not data.
- H2 The one-way orientation is a proposal derived from the lane graph (Robbins), not a surveyed traffic plan. It is applied because the user asked.
- H3 Bays B1–B3 are placed evenly on LA1's centreline. Their exact handover points are not surveyed.
- H4 Shape profiles are traced from one near-orthographic side render per model:
  - Error is about ±10 mm per pixel plus perspective, checked by the wheelbase error (≤ 54 mm).
  - The plan-view taper and the bottom line still come from the body-style table (G1).
  - Wheel radius comes from the published tyre size, not the image.
- H5 Paint hex values are base colours from configurator renders after a per-model exposure match. Screens and real paint (metallic flake, lighting) will differ.
  - Dual-tone body colours reuse the matching single-tone paint.
  - Roof colours use the model's Stealth Black.


## O. Operations layer and GIS editor (2026-12-17, docs/OPS.md)

| # | Assumption | Status |
|---|---|---|
| O1 | "New model" for affinity: a model whose India launch is within `ops.affinity.new_model_months` (12). Launch dates come from public sources: Kwid 2015-09, Triber 2019-08, Kiger 2021-02, and Duster 2026-03 (the data/models.csv note). The affinity weights (distance 0.30, orders 0.25, demand 0.15, age 0.15, newness 0.10, blocking 0.05) are starting values, not tuned on real loading data. | **ASK** (dates and weights) |
| O2 | Without `ops.auth.tokens` the `X-Role` / `X-User` headers are trusted. This is a prototype stand-in for the company identity provider. | Prototype only |
| O3 | The driver roster comes from data/synthetic/drivers.csv (8 inbound, 12 outbound). A driver needs 60 s to reach a car for a relocation (`walk_to_car_s`). A standby truck is assumed available 30 min after a breakdown (`standby_eta_min`). | **ASK** |
| O4 | A closed slot cannot be entered or left. Cars in slots cut off by a closure (no drivable route out) stay where they are and are reported as stranded, rather than being moved through the closure. | Rule; change in `ops/parking.py` |
| O5 | The reverse direction of a one-way lane has the same length and geometry as the forward one. "forward" means the direction the lane was digitised in. | Applied |
| O6 | When the twin runs, evacuation moves queue for inbound drivers at priority 1. A large closure therefore empties over time (about 1.5 h for 210 cars with 8 drivers), and until a car has physically left, its slot shows OCCUPIED. | Applied |
| O7 | Uploaded 3D models are stored and assigned, but the 3D view still draws the catalogue model for each car. | Partial |

## W. Whole-plant 3D world and the one page (2026-12-17)

- W1. Building heights: no OSM height tags exist here, so heights are assumed from footprint area: over 30,000 m² → 18 m,
  over 8,000 m² → 14 m, over 2,000 m² → 10 m, over 400 m² → 7 m, otherwise 4.5 m. Roof colour is the median imagery colour inside the footprint.
- W2. Land cover from the 0.6 m imagery, using thresholds read off sampled pixels of known features:
  - canopy: textured (7 m brightness std > 7.5) green or olive;
  - grass: smooth and green (excess green > 22);
  - bare soil: reddish, mid-bright, untextured, at least 80 m²;
  - water: dark and very smooth ponds of at least 1,500 m².
  
  Everything else is built-up ground. Tree positions are one tree per 7 m of canopy, capped at 30,000.
- W3. Footprints that OSM lacks (the assembly halls north of the yard, and the neighbours) come from the imagery. They are
  bright, smooth built-up blobs of at least 600 m² outside the yard, roads and known footprints. A blob is squared to its rotated
  rectangle when it fills at least 82 % of it. Adjacent halls with the same roof can merge into one block.
- W4. The plant extent (data/plant_bbox.json) runs from the highway in the north to the yard's southern edge. It covers the
  test track in the west and reaches Daimler's site in the east. Imagery is Esri World Imagery z18 (data/imagery/plant_z18.tif).
  The OSM roads and buildings cached in data/osm cover only the yard survey box (Overpass was unreachable from the build
  machine). North of it, roads show as built-up ground in the land cover, not as asphalt meshes.
- W5. Truck capacity in the builder runs from 1 to 40. The deck split puts ceil(c/2) positions upper and the rest lower, and
  trucks of 3 or fewer carry one row. The 7-car upper/lower layout (positions 1–4 / 5–7) is unchanged.
