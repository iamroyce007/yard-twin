# Changelog

## 2026-12-10 (later): bays at the lorry, one-way by default, FIFO ship-time parking, real car profiles and paint, zoom

- **OBL bays moved onto truck loading area LA1** at the user's request (cars are handed over at the lorry). B1–B3 now sit at 1/6, 1/2 and 5/6 along LA1's centreline. The old coordinates are kept in each feature's `previous_coordinates`, with a backup in `data/annotations_history/`. The geometry MD5 baseline for annotations and markings was re-recorded in `tests/test_geometry_unchanged.py`. This was a deliberate change.
- **One-way circulation applied by default** (`drive.use_one_way_proposal: true`). `twin/oneway.apply` removes lane directions that go against the Robbins orientation, rooted at the entry, inside the yard model. Allocation distances, simulation travel times and `/route` all use the one-way graph:
  - 8,387 slots usable (73 unreachable)
  - 23.93 km one-way and 5.6 km two-way lanes
  - mean detour +24.3% (sampled before the bays moved)

  The model rebuilds if the flag changes. `/routing/one_way_proposal` now exports the plan as applied.
- **Parking by FIFO order time** (`allocation.position: fifo_order_eta`). Each arriving car gets a ship-time estimate:
  - Cars of the same model, variant and colour already in the yard leave first (FIFO by entry).
  - Truck orders known within 3 days give exact due times. Beyond that, the average order rate for that model, variant and colour is used.

  The w1 term targets a distance-to-bay of ETA/14 days, so the car that ships next parks nearest the lorry. Cars with no orders park far away. Allocation terms now include `ship_eta_h` and `target_dist_norm`; `demand_band` was renamed `position_band`. The old sales-rate band remains as `position: demand`. Tests: `tests/test_fifo_position.py`.
- **Real car shapes and paint from the Renault India configurators** (user's request; images are © Renault, stored for internal reference in `data/3d/cars/reference/<Model>/`):
  - 6 fixed views per model. The service has no 360° spin or top camera; probing for other camera sets returned HTTP 400.
  - One side and one 3/4 render per paint: 30 paints across 4 models.
  - Paint close-up swatches.
  - `recon/car_profile.py` traces the roof, hood and tailgate line, the glass belt line and the axle positions from a side render. Traced wheelbase vs spec: Duster −15 mm, Kwid +54 mm, Kiger +22 mm, Triber +7 mm. `recon/cars.py` lofts the body along that profile, still within ±20 mm of the published dimensions.
  - The 2D view draws a **top-view sprite** per model and paint, built from the traced zones and the real width: hood, windscreen, roof in the roof colour, rear glass, mirrors and lamps.
  - `data/colours.csv` hex values are now sampled from the paint swatches and exposure-matched across models on Moonlight Silver. The old values are kept in each row's note, with a backup in `data/annotations_history/colours_pre_configurator.csv`. The viewer looks colours up by model.
  - `tools/car_assets/import_glb.py` plus a viewer loader let a real `.glb` per model replace the shape when one is available. No freely licensed GLB of these four cars was found.
- **Zoom**: trackpad and wheel zoom is now proportional to scroll and pinch distance and anchored at the cursor, in the 3D, 2D and model views. The Leaflet maps use fractional zoom.

## 2026-12-10: Phases 3–8 (run back to back at the user's request: "continue all phases, don't ask permission")
Yard geometry is unchanged: all five baseline MD5s match, enforced by `tests/test_geometry_unchanged.py`. 103 tests pass.

- **Phase 3 – car models.** The user waived the licensed-file requirement. Nothing was downloaded or traced. Instead, `recon/cars.py` builds original parametric meshes for Kwid, Kiger, Triber and Duster from `data/models.csv`:
  - one loft per body style
  - parts: body, glass, roof (for dual-tone), and wheels with steer and spin
  - LOD0/1/2
  - written to `data/3d/cars.json` by `recon.build`

  `tests/test_cars.py` checks length, width, height and wheelbase to ±20 mm on every LOD. Shape details the data does not give are listed in ASSUMPTIONS G1.
- **Phase 4 – UI.** `web3d/` was rewritten in the section 2 dark theme (Inter, #07090c / #0f1318 / #1e252e / #3ea6ff / #ffb340):
  - header pills
  - stage with views Orbit · Chase · Top · 2D · 3D model · FSD view
  - 340 px rail: selected vehicle, route planner, source, layers, fleet by model, catalogue
  - data band with "Copy data as JSON"
  - responsive below 900 px (checked at 390 px)

  The 2D view is a canvas map that shares the same vehicle store and selection. The Leaflet operations map (`/`) got the same dark theme. Selection is shared across tabs through a BroadcastChannel. Values missing from the data read "not confirmed", for example most prices.
- **Phase 5 – routing.** `twin/drive.py`:
  - A* on (previous node, node, gear) states with turn and gear-change penalties; no U-turns on lanes; reverse gear only on slot/point access edges
  - fillet smoothing at the turning radius
  - driving model: a_lat 1.6, accel 1.6, brake 2.2, reverse ≤ 8 km/h
  - steer, roll, pitch and wheel spin on each sample
  - multi-car reservations

  API: `GET /route`, `/route/demo`, `/routing/graph`, `/routing/one_way_proposal`. Simulated cars now drive these trajectories (`sim.drive_to`). One-way proposal (`twin/oneway.py`, `data/routing/one_way_proposal.geojson`, not applied): Robbins orientation, straight-ahead first. Result: 23.9 km one-way, 5.6 km two-way, every lane node except 48 strongly connected, mean detour +24 % on 24 sample trips.
- **Phase 6 – live sync and replay.** Live `pos` messages now carry model, roof, speed, gear and steer. The viewers interpolate between messages, and spin, steer, roll and pitch come from the motion. Replay uses the same path.
- **Phase 7 – performance.** Each model has one dense InstancedMesh per part, with swap-remove so only live cars are drawn. Matrices are written directly. Hover and click use a spatial grid instead of raycasts. Wheels are hidden when the camera is far away. The logarithmic depth buffer was dropped, and resolution adapts to frame rate.

  Measured with the synchronous `twin.bench()` on an Intel Iris Xe at 1100×760:

  | Scene | Median frame time |
  |---|---|
  | Overview, 6,363 cars | 2.4 ms |
  | 11,368 cars, 5,003 of them moving every frame | 16 ms (about 63 fps) |
  | Close-up (every wheel in the yard drawn) | 22 ms (about 46 fps) |

- **Phase 8 – FSD-style view and VIN cards.** The FSD view is a dark scene: other cars in neutral grey, lanes highlighted, the planned path as a blue ribbon, and a HUD for speed, gear and steering. Hovering a car shows its card (VIN, model, variant, paint swatch, roof, status, slot, age, price or "not confirmed", and live speed). Clicking selects it. No Tesla names, logos, fonts or assets are used. "FSD view" is the label from the prompt.

## 2026-12-10: Phase 2 (vehicle data, loader, tests) and fixes from review
- **Data:**
  - `data/models.csv`, `variants.csv`, `colours.csv` and `SOURCES.md`, transcribed from section 3 only. Empty cells mean "not confirmed".
  - `twin/catalog.py`: loader with integrity checks and `check()`, which says whether a model/variant/colour/tone is offered and why not.
- **API:**
  - `GET /catalog` and `GET /catalog/check`.
  - `POST /vin/arrive` refuses combinations that are not offered (HTTP 422, with the reason) and sets the slot class from the model.
  - `/vin/{vin}` returns `roof_colour`.
- **Database:** nullable `vehicles.roof_colour`, with a migration for existing databases. The VDS_ENTRY payload has an optional `roof_colour`. The event table schema is unchanged.
- **Synthetic data:** regenerated from the catalogue (Kwid, Kiger, Triber, Duster). The 8 invented models are gone. Shares follow ASSUMPTIONS F1–F3.
- **Policy comparison re-run:** optimised vs FIFO baseline gives TAT −12.6 %, P90 −14.1 %, pick distance −13.0 %. The relocation advantage fell from −74 % to −4 %, and shortage lines rose (65 → 175), because there are far more variant/paint combinations.
- **3D colours:** from `data/colours.csv` (`recon/assets.py`).
- **Tests:** `tests/test_catalog.py` (every section 3 value, the Duster matrix, the Kwid/Kiger/Triber rules) and `tests/test_catalog_api.py`. 81 tests pass.
- **Zoom:**
  - 2D map and annotator: zoomSnap 0.25, zoomDelta 0.5, 180 px per zoom level.
  - 3D: zoomSpeed 0.35, zoom to cursor, distance limits 4–2,500 m.
- **No stale files:** the API sends `Cache-Control: no-cache` for app files and scene data, so edits show without a hard refresh.
- **Geometry (user correction):** the long rectangle is the truck loading area. It is reclassified as `truck_loading_area` LA1 with its outline unchanged. OSM building w1053244069 is no longer extruded in 3D, and the area is drawn flat amber in 2D, 3D and the annotator. A backup is in data/annotations_history/. The rejected `truck_staging` guesses are hidden in the views.

## 2026-12-10: Phase 1 (inspection only)
- Added `docs/CURRENT_STATE.md`: repo inspection, gaps and questions, and the geometry MD5 baseline.
- No code, data or geometry changed in this phase.
- Earlier the same day (imagery inspection add-on, before this prompt), `data/yard_annotations.geojson` gained `source`/`confidence` attributes and 3 `truck_staging` features. See question 9 in CURRENT_STATE.md.
