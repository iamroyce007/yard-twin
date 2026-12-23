# Digital Twin of RNAIPL OBL Yard

MVP digital twin of the finished-vehicle OBL (outbound logistics) yard of RNAIPL (Renault Nissan Automotive India Pvt Ltd), at Sennakuppam, SIPCOT Oragadam (seed 12.831496, 79.944616). It covers:

- VIN-based slot allocation
- FIFO picking
- optimised OBL truck loading
- live tracking from mock sensors
- a 2D map and a 3D view
- capacity prediction
- yard operations and a GIS editor: closures with automatic reallocation, lane rules and diversions,
  a VIN ledger, manual moves, affinity loading, drivers, truck breakdown fallback, roles and audit
  ([docs/OPS.md](docs/OPS.md); status against the MVP to-do list in [docs/MVP_CHECKLIST.md](docs/MVP_CHECKLIST.md))


## Demo

![Yard twin demo preview](docs/demo/yard-twin-demo-preview.gif)

**[Watch the full demo video (2 min 50 s, MP4)](docs/demo/yard-twin-demo.mp4)**: live operations map, 3D twin (orbit, chase, top, 2D plan, 3D model, FSD views), car selection, shortest-route planning on the one-way graph, "Drive it", the 6-car reservation demo, and the routing and one-way layers.

Re-record with `python tools/demo/record_demo.py` while the API runs on port 8020.

## Run

```bash
python -m pip install -r requirements.txt     # Python 3.11 to 3.13 (run.py also installs anything missing)
python run.py --build      # builds what is missing, then starts everything
```

`requirements-detect.txt` (torch, ultralytics) is only for re-running the Phase 1 slot detection; the twin does not need it.
If anything fails, the page shows the reason and the file and line, and the full trace is in `data/logs/errors.log`.

**One server, one page: http://127.0.0.1:8020**

- Top: a big **Start / Pause** button, speed buttons (1× to 600×), the simulated plant clock, the demo/live badge,
  the view switch (**Map**, **Split**, **3D**), undo and redo.
- Live KPI strip: cars in the yard, incoming and outgoing today, trucks in the yard, trucks loading, free drivers,
  free slots and occupancy, truck turnaround, closures and alerts. It refreshes every 2 s.
- Stage: the 2D map (slots coloured live, moving cars, trucks, paths, closures) and the reconstructed 3D world of
  the whole plant (assembly halls, test track, yard, roads, trees, shadows), side by side in Split. The plan board
  for the selected truck sits at the bottom: carrier decks, driver timeline and load sequence (▴ opens it).
- Sidebar, 7 tabs: **Overview** · **Trucks** (1 create a truck of any capacity, 2 add its cars one by one: Add best car,
  Pick on map, a model or a VIN, 3 Dispatch and watch it load) · **Cars** · **Closures** · **Routes** · **Layout** (GIS
  editor) · **More** (simulation, mode, user and role, drivers, conflicts and audit).
- 3D view: **▶ Simulate a drive** panel on the left: 1 choose a car (click it, type part of its VIN, or 🎲 Any car),
  2 choose Bay B1 / B2 / B3 / Exit gate, 3 press ▶ Simulate and watch it drive (camera follows). Also a 6-car demo.
- VIN fields everywhere (search, truck "Add VIN", Cars tab, defects, routes with `vin:`) suggest cars as you type:
  any part of the VIN works (the last 4 to 6 digits are enough), and close matches are shown when a character is
  wrong or O was typed for 0. Click, or use ↑ ↓ Enter, to fill the field; 📋 copies a VIN. A car you click on the map,
  in a popup or in a list becomes the **selected car** (chip under the search box: copy it, or ＋ load it on the open
  truck), and it is offered first the next time you click into any VIN field. The dropdown can also pick the car on the map.

The old addresses `/ops`, `/loading` and `/3d` open the same page. The raw annotation editor is optional:
`python run.py --annotator` (port 8010). `make run` does the same; Windows needs no make. `python -m pytest` runs the 147 tests.
With the server running, `python tools/audit_live.py` checks the MVP list end to end over HTTP (PASS / FAIL per item).

## Results (synthetic demand, 30 days; details in reports/)

| | Optimised | Baseline (FIFO) | Δ |
|---|---:|---:|---:|
| Truck TAT mean | 54.6 min | 62.3 min | −12.4 % |
| Truck TAT P90 | 64.5 min | 76.1 min | −15.2 % |
| Pickup distance per car | 1,728 m | 1,998 m | −13.5 % |
| Relocations per pick | 0.043 | 0.165 | −74 % |
| FIFO violations | 0 | 0 | |
| Allocation time per VIN | ~1.4 ms (max ~40 ms) | | target < 1 s |

Capacity (reports/capacity.md):

- 9,324 imagery slots, of which 8,453 are usable after de-duplication (all reachable since the 2026-12-21 lane clipping; 8,387 before)
- effective capacity: 7,548 slots (90 %)
- optimised re-striping: about 9,300 slots
- dispatch throughput: about 1,830 cars/day (limited by drivers)

## Targets not met (honest list)

- **Car detection F1 ≥ 0.95:** not measured. Ground-truth tiles are sampled (data/groundtruth) but need human review.
- **Confirmed + probable slots ≥ 90 %:** reached 53 %, because of 0.58 m imagery and ~2 m cross-date misregistration (reports/iterations.md).
- **Co-registration < 1 m:** met for the 2023 dates (0.53 m), not for 2020/2022 (1.6–2.2 m).
- **Everything that depends on real operations is synthetic:** demand, dwell, driver counts, bay count (docs/ASSUMPTIONS.md, items marked ASK).

A drone survey (docs/DRONE_SURVEY.md) fixes the first three.

## Layout

```
config.yaml      every tunable; capacity.* is written by capacity/effective.py
site_survey/     Phase 1 + accuracy add-on: tiles, Wayback, co-registration, detection, sanity filters,
                 slot methods (lines, pattern, rules) + reconcile, corrections, ground truth
annotator/       Leaflet editor for data/yard_annotations.geojson (the single source of truth)
twin/            geo (UTM, ENU), lane graph, yard model (distances, blocking, de-dup), SQLite schema
engines/         state, allocation, FIFO pick, VRP routing, baseline, KPIs
sim/             synthetic data generator, SimPy simulator (headless, live, what-if)
tracking/        sensor sources (SCAN/RFID/UWB/GPS/CAMERA), ingest + map matching + alerts
capacity/        observed, layout optimiser, area check, effective capacity / throughput / days-to-full
api/             FastAPI + WebSocket
web/  web3d/     2D Leaflet live map; Three.js 3D viewer
recon/           3D scene build (ground, DEM terrain, structures, markings, snapshot, glTF/3D Tiles, ODM)
analysis/        yard_analysis.ipynb, accuracy_and_capacity.ipynb (make_notebooks.py rebuilds them)
reports/         kpi_comparison, capacity, slot_metrics, detection_metrics, iterations
docs/            ARCHITECTURE, 3D_ARCHITECTURE, ASSUMPTIONS, IMAGERY, DATASETS, ASSETS, DRONE_SURVEY, PHASE1_REPORT
tests/           50 tests (allocation, FIFO, routing, tracking, ENU, snapshot, event→3D, filters, reconcile, capacity)
```

## Rebuild steps

```bash
python -m twin.yard_model          # after editing annotations
python -m twin.layout_check        # same slots / rows / lanes in annotations, 2D map, routing and 3D -> reports/layout_check.md
python -m twin.route_check         # do planned drives run over parked cars? -> data/twin/route_check.json
python -m twin.eta --n 300          # route estimate: distance checks, time to reach, ETA (docs/ETA.md)
python -m sim.generate             # synthetic data
python -m sim.simulate --compare   # 30-day comparison
python -m capacity.layout_optimizer && python -m capacity.effective
python -m recon.build --level L1
python analysis/make_notebooks.py
```

## Data sources and terms

- **Imagery:** Esri World Imagery and Wayback (Esri, Maxar, Vantor), z18, internal prototyping only. Do not redistribute.
- **Map data:** OpenStreetMap (ODbL).
- **Terrain:** Copernicus GLO-30 DEM.
- **Detector:** YOLOv8m-OBB (AGPL-3.0).
- **3D viewer:** Three.js (MIT).

No paid APIs are used. Downloads are cached under data/.
