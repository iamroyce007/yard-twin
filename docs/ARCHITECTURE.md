# Architecture

```
imagery / OSM / DEM ──► site_survey/ ──► data/yard_annotations.geojson ◄── annotator/ (human edits)
                                               │
                                               ▼
                                    twin/yard_model.py  (lane graph, distance matrices, blocking,
                                               │          overlap de-dup, validation)  → data/twin/
                         ┌─────────────────────┼───────────────────────┐
                         ▼                     ▼                       ▼
                 engines/ (state,       sim/ (synthetic data,     capacity/ (layouts, area,
                 allocation, pick,       SimPy simulator)          effective, throughput)
                 routing, kpis)               │ events
                         ▲                     ▼
                         │            tracking/sources.py  (SCAN, RFID, UWB, GPS, CAMERA mocks)
                         │                     ▼
                         └──────────── tracking/ingest.py  (live state, map matching, alerts) ──► SQLite events
                                               │ pub/sub
                                               ▼
                                     api/main.py (FastAPI, WS /live) ──► web/ (Leaflet 2D), web3d/ (Three.js)
                                               ▲
                                     recon/ ──► data/3d/ (ground, terrain, structures, markings, snapshot, glTF)
```

## Key decisions

- **One source of truth for geometry:** `data/yard_annotations.geojson`. The yard model is rebuilt whenever its hash changes.
- **Metric work in UTM 44N:** EPSG:32644. 3D work uses a local ENU frame (`twin.geo.ENU`, exact WGS84 → ECEF → ENU). The API sends ENU x, y with every position.
- **Graph:**
  - lanes are noded at crossings and snap points
  - each slot connects to the lane whose exit line crosses the fewest other slots
  - fragments are joined by inferred bridges
  - SciPy CSR Dijkstra produces drive (m, s) and walk matrices for bays × slots and entry × slots
- **Allocation:** a vectorised score over all free compatible slots, about 1–2 ms per VIN. Its terms are:
  - demand band (fast movers near OBL)
  - FIFO blocking, via a sparse blocking matrix
  - zone mixing
  - entry distance
  - an unverified-slot penalty
- **Picking:** oldest matching VINs, skipping VINs reserved for other trucks. Shortages get substitution suggestions.
- **Routing:** a multi-driver VRP (OR-Tools) minimises makespan. Each job is walk + unpark + relocations + drive to bay + handover. The ramp loads strictly in load-sequence order.
- **Tracking is source-agnostic:** every sensor produces the same event schema. Parking can be inferred from positions alone (UWB/GPS) when no scan arrives.
- **Live sim:** SimPy is stepped by a thread at N× real time. The tracking service publishes diffs, which the WebSocket batches every 250 ms with positions coalesced per vehicle.

## Scaling notes

- Live state is in memory; a Redis hash per VIN would drop into `TrackingService`.
- Events go to SQLite (thinned MOVE). Postgres/Timescale is a schema-compatible swap.
