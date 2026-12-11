# Current state of the yard twin (Phase 1 inspection, 2026-12-10)

Read-only inspection before any change for the "exact car models, new UI/UX, shortest-path driving" prompt.
Nothing below has been changed yet. Paths are relative to `yard-twin/`.

## 1. Folder structure

| Folder | What it holds |
|---|---|
| `site_survey/` | Imagery download (`tiles.py`, `wayback.py`), detection (`detect.py`, YOLOv8-OBB), clustering, slot extraction (`slots*.py`), lanes (`lanes.py`), draft assembly (`assemble.py`), multi-source inspection (`inspection/`) |
| `annotator/` | Leaflet + Geoman editor for `data/yard_annotations.geojson` (`server.py`, `index.html`), port 8010 |
| `twin/` | Geometry and graph: `geo.py` (CRS helpers, ENU), `yard_model.py` (`build()`, `load()`), `graph.py` (`build()` → `YardGraph`), `db.py` + `schema.sql` (SQLite) |
| `engines/` | Allocation (`allocation.py`), FIFO pick (`pick.py`), driver VRP (`routing.py`, OR-Tools), baselines, KPIs, state |
| `sim/` | `generate.py` (synthetic plant data), `simulate.py` (SimPy `Sim`) |
| `tracking/` | Sensor sources, map matching, alerts, `ingest.py` (`TrackingService`, the live pub/sub) |
| `api/main.py` | FastAPI: REST, WebSocket `/live`, static mounts for the 2D and 3D apps, port 8020 |
| `web/` | 2D live map (Leaflet): `index.html`, `app.js`, `style.css` |
| `web3d/` | 3D viewer (Three.js 0.160): `index.html`, `app.js` |
| `recon/` | Builds the static 3D scene into `data/3d/` (`build.py` and helpers) |
| `capacity/` | Layout optimiser, effective-capacity sweep |
| `tests/` | 50 pytest tests (all passing) |
| `docs/`, `reports/`, `analysis/` | Documentation, KPI reports, notebooks |
| `run.py` | Starts the API (8020) and the annotator (8010) |

Not present: `assets/`, `public/`, `tools/`, `docs/reference_ui.html`, `docs/CHANGELOG.md`.

## 2. Yard geometry: source of truth

- **Master file:** `data/yard_annotations.geojson` (WGS84 lon/lat). Kinds:
  - `yard_boundary` (MultiPolygon, 8 parts)
  - 45 `parking_zone`
  - 9,324 `slot`
  - 573 `lane` (LineString with `direction`, `speed_kmh`, `width_m`)
  - 23 `obstruction`
  - `entry_gate` G1 and `exit_gate` G2
  - 3 `obl_bay` (B1–B3)
  - `stop_1` and `inspection_point`
  - 3 `truck_staging` (added by the imagery inspection on 2026-12-10)
- `twin/yard_model.py::build()` reads it, projects to UTM 44N (EPSG:32644) and builds `YardModel`, cached in `data/twin/`. It holds slot arrays, reachability, the graph and distance matrices.
- **Usable slots:** 8,387 of 9,324. 871 were dropped by `overlap_drop()` because they overlap a higher-confidence slot by more than 20%; the rest are unreachable.
- **Slot types** in geometry and DB: `SUV`, `SEDAN`, `HATCHBACK` only.

## 3. Coordinate system and origin

- Storage is WGS84 lon/lat (GeoJSON, DB). Analysis uses UTM 44N metres (`twin/geo.py`: `ll_to_utm`, `utm_to_ll`, `geom_to_utm`).
- **3D frame:** local ENU via ECEF (`twin/geo.py::ENU`, `recon/enu.py`). Origin in `data/3d/scene_origin.json`:
  - lon0 79.9409116, lat0 12.8330636, h0 54.48 m (DEM, EGM2008)
  - x east, y north, z up, metres
- **Three.js mapping** (`web3d/app.js`, `V()`): ENU (x, y, z) → three (x, z, −y). Heading is a compass bearing in degrees; it becomes a rotation about the Y axis of −heading.
- **Extent:** [−598, −413, 635, 506] m (`data/3d/manifest.json`).

## 4. How the 3D scene is built and loaded

- **Build:** `python -m recon.build` (`recon/build.py`) writes `data/3d/`:

  | File | Contents | Made by |
  |---|---|---|
  | `ground.jpg` | 0.30 m/px imagery in ENU | `recon/ground.py` |
  | `terrain.json` + `dem_crop.tif` | 65×65 GLO-30 grid | `recon/terrain.py` |
  | `structures.json` | 55 extruded footprints, heights assumed 9 / 4 m | `recon/structures.py` |
  | `markings.json` | slots `[id, type, confidence, usable, ring]`, lanes, zones, boundary, bays, points, `alt_layout` | `recon/markings.py` |
  | `assets.json` | procedural car sizes per body type and a colour-name → hex table | `recon/assets.py` |
  | `snapshot_detections.json` | 7,775 imagery cars | `recon/snapshot.py` |
  | `tiles/scene.glb` + `tileset.json` | 3D Tiles 1.1, 9,831 triangles | `recon/tiles3d.py` |
  | `manifest.json` | index of all the above | |

- **Serve:** `api/main.py` mounts `/3d/data` (static `data/3d/`) and `/3d/app` (`web3d/`). `GET /3d/manifest`, `GET /3d/snapshot` (live vehicles in ENU).
- **Viewer** (`web3d/app.js`):
  - `loadScene()` draws the ground plane textured with imagery, slot outlines coloured by confidence, lanes and boundary as lines, bays, and extruded buildings. It does not use the glb; that is only for 3D Tiles clients.
  - Cars: `class Fleet` holds one `InstancedMesh` per body type, using box proxies from `carGeometry()` and `truckGeometry()`. Colour is set per instance.
  - Modes: live (WS), detections (imagery cars), replay (`GET /events`). Cameras: orbit, top and follow. A split view compares the alternative layout.
  - Picking is a double-click raycast: instanceId → key via `Fleet.byInst`.
  - No post-processing, no LOD, no wheels, no path ribbon; cars jump between position updates.
  - Three.js comes from a unpkg CDN import map.

## 5. Lanes and routing data

- Lanes were drafted by `site_survey/lanes.py`: 118 skeleton, 138 row-gap, 244 connector and 73 OSM segments. **Every lane has `direction = "two_way"`.** None is one-way (OSM had no oneway tags here) and the imagery cannot show direction ([IMAGERY_INSPECTION.md](IMAGERY_INSPECTION.md) item 4). `speed_kmh` is the config default.
- `twin/graph.py::build()` makes a `YardGraph` (UTM):
  - **Nodes:** 19,696 (lane vertices and junctions, slot nodes, gates, bays, Stop 1, inspection point).
  - **Edges:** 40,903 directed:
    - 20,242 lane
    - 18,662 slot/point access
    - 1,415 snap
    - 584 inferred bridge (292 pairs)
  - **Connectivity:** 58 weak components. 97 lane edges were removed as passing through obstructions.
  - **Queries:** scipy CSR matrices `drive_s`, `drive_m`, `walk_m`; Dijkstra via `YardGraph.sssp()` and `path_xy()`; `YardModel.route()`.
  - **Not modelled:** heading, turn limits, reversing, vehicle class (car vs car carrier) and slot entry direction. Slot access edges join the slot centroid to the nearest lane point with no forward/reverse distinction.
- The simulator (`sim/simulate.py::Sim.path()`, `move_along()`) moves cars along Dijkstra node polylines at constant speed and emits MOVE every ~4 sim-seconds.

## 6. Database (`data/twin/yard.db`, SQLite, schema `twin/schema.sql`)

| Table | Key columns |
|---|---|
| `slots` | slot_id, zone_id, slot_type (SUV/SEDAN/HATCHBACK), geom WKT, centroid, dist_to_obl_m, status (FREE/RESERVED/OCCUPIED/BLOCKED), confidence_status |
| `vehicles` | vin (17), model, variant, colour (one text field), body_type (SUV/SEDAN/HATCHBACK), production_ts, vds_entry_ts, status (ARRIVED…SHIPPED), slot_id |
| `model_demand` | model, variant, avg_daily_dispatch, frequency_rank |
| `trucks` | truck_id, carrier, capacity, truck_in_ts, bay_id, loading start/end, truck_out_ts |
| `orders` | order_id, truck_id, dealer, line_no, model, variant, colour, qty, load_seq |
| `assignments` | truck_id, vin, slot_id, pick_seq, driver_id |
| `events` | event_id, ts, source (SCAN/RFID/UWB/GPS/CAMERA/SIM), vin, slot_id, lat, lon, event_type, payload_json |

- `twin/db.py`: `db_path()` honours the `YARD_DB` environment variable; `LOCK` is a process-wide RLock.
- **Current content is synthetic** (`sim/generate.py` → `data/synthetic/*.csv`): 8 invented models (ARVO, KESTREL, NOVA, TERRA, …) with RXE/RXL/RXT/RXZ variants and invented colours, and 6,302 vehicles. Real exports dropped into `data/real/` override them file by file; that folder is empty.

## 7. Live event feed

- **Events table types:** VDS_ENTRY, SLOT_ASSIGNED, PARKED, MOVE, PICKED, LOADED, TRUCK_IN, TRUCK_OUT, ALERT. TRUCK_IN/OUT carry `truck_id` in the payload. The schema matches the list in your prompt.
- **Payload fields today:**

  | Event | Payload |
  |---|---|
  | VDS_ENTRY | model, variant, colour, body_type |
  | SLOT_ASSIGNED | score, fallback, overflow, path (lon/lat list) |
  | MOVE | zone/read or kind, plus heading |
  | LOADED | truck_id, bay, deck_pos |
  | TRUCK_IN | truck_id, carrier, capacity |
  | TRUCK_OUT | truck_id, tat_s, loaded, pred_tat_s |
  | ALERT | type, severity, text |

- **Producers:**
  - the simulator, `Sim.emit()`, live via `api/main.py` `Live` (paced at N× speed)
  - `POST /events` for real sensors (`tracking/sources.py`: RFID, UWB, GPS, camera)
- `tracking/ingest.py::TrackingService` updates state and publishes WS messages. Kinds: `pos` (vin, lon/lat, ENU x/y, h, body, colour, st, slot), `slot`, `assign` (with path), `loaded`, `truck`, `alert`, `camera`.
- `WS /live` sends batches `{t, msgs:[…]}` every 250 ms, with positions coalesced.
- `GET /events?from&to&types` returns stored events with ENU x/y for replay.

## 8. 2D map (`web/`)

- Leaflet canvas over Esri imagery (served through the `/tiles` proxy). Static layers come from `GET /yard/static` and `/yard/slots`.
- Slot polygons are coloured by status. Unverified slots are dashed.
- Moving cars are circle markers sized by body type. Assignment paths are dashed polylines.
- Side panel: KPI tiles, slots by type, VIN/slot search, truck table, alerts and a what-if form.
- No selection sharing with 3D; light imagery theme.

## 9. Gaps and questions (answers needed before Phases 2–5)

**Vehicle data / DB**
1. **Synthetic data must be replaced.** The 8 invented models conflict with "only section 3 data". Should I regenerate the synthetic stock and arrivals from Kwid, Kiger, Triber and Duster only? Volume shares would come from the 2025 production figures. Duster has no 2025 figure: what share should it get? Model shares are the only invented part, and I'd flag them in ASSUMPTIONS.
2. **Body types vs slot types.** Slots and the DB allow only SUV/SEDAN/HATCHBACK. My proposed mapping:
   - Kwid → HATCHBACK
   - Kiger → SUV
   - Duster → SUV
   - Triber (7-seat MPV) → ?

   Note that Triber (3,990 mm) and Kiger (3,990 mm) are both well under the 4.7 m SUV slot. Is slot sizing by type still wanted, or one slot type for all four models?
3. **Two-tone colour** is not in the schema (`colour` is one text field). Can I add a nullable `roof_colour` column? It is additive and doesn't change the event schema, though VDS_ENTRY would need a new optional payload key `roof_colour`.
4. **Prices:** Kiger prices are on-road Delhi; the others are ex-showroom. I'll store a `price_basis` per row. Confirm.

**Car models**

5. No licensed car model files exist yet (`assets/cars/source/` is missing). All four models will stay labelled placeholders until you provide them. The current proxies are two boxes per body type.

**UI**

6. `docs/reference_ui.html` is not in the repo. Please add it before Phase 4. Inter is loaded from Google Fonts at runtime; is a network font OK, or should I self-host it?

**Routing (geometry gaps: I won't invent these)**

7. **Lane direction.** All 573 lanes are two-way. You asked for "a one way route", and the imagery shows no direction. I can *propose* a one-way circulation loop: VDS gate → main spine → aisles → OBL → back to the shared gate. It would be a separate overlay layer (`data/routing/one_way_proposal.geojson`), leaving the geometry untouched, for you to approve in Phase 5. OK?
8. **Gates.** You said trucks and cars use the same gates. Do cars enter at G1 and trucks use G1 too, or is G2 the single gate for both? Please also confirm whether the draft G1/G2 positions stand.
9. **Truck staging.** You said "nothing in shed". Should I delete the 3 `truck_staging` features I added on 2026-12-10 (geometry edit), or keep them as low-confidence?
10. **Slot entry direction** (forward-in or reverse-in) is unknown. Which does the yard use? I'll assume one rule for every slot, and only after you choose.
11. **Turning areas** for U-turns: none are marked. Where are they, or should U-turns be forbidden everywhere?
12. **Turning circle:** only the Duster figure (10.86 m) is given. What default for Kwid, Kiger and Triber? Car-carrier turning radius and swept width: none given.
13. **Graph quality:** 58 disconnected pieces, joined by 292 inferred bridges, and 463 lane dead-ends. Phase 5 will show you the graph with these marked before routing uses it.

**Events**

14. The VDS_ENTRY payload has no `variant` validation and no roof colour. Hover "FIFO rank" and "days in yard" can be derived from the DB, so no schema change is needed for those.

## 10. Geometry baseline (for the "geometry unchanged" check)

MD5 on 2026-12-10, before any change:

| File | MD5 |
|---|---|
| data/yard_annotations.geojson | 95357e5564d7295e294a21a0782f0aef |
| data/3d/markings.json | ee761663cc16f708cd0160b9aef52679 |
| data/3d/structures.json | d4c24d78ffb5c7892fcf274250bbdf3e |
| data/3d/terrain.json | d624cdbe7cf7f7f29d8bfd99f7f2353b |
| data/3d/tiles/scene.glb | aa18c1add039fedd5a4d8c37410cc120 |

### Baseline after the user's loading-area correction (2026-12-10, Phase 2)

| File | MD5 |
|---|---|
| data/yard_annotations.geojson | fe0fc5b033cf508c12374e12ef983238 |
| data/3d/markings.json | 44121aa174c1132c44d85d0031f58af3 |
| data/3d/structures.json | 1f3ca54a74a8b1deb304e294e7038c8e |
| data/3d/terrain.json | d624cdbe7cf7f7f29d8bfd99f7f2353b (unchanged) |
| data/3d/tiles/scene.glb | 29987d4423c205b1726539017692a62f |

Only one attribute changed: the kind of one feature, to `truck_loading_area`. Slots, lanes, gates, bays and all coordinates are unchanged, and the routing graph is identical: 19,696 nodes, 40,903 edges, 8,387 usable slots.
