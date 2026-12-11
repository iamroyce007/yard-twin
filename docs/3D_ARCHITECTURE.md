# 3D architecture

## Levels

| Level | Inputs | Output |
|---|---|---|
| L0 | z18 imagery, GLO-30 DEM, OSM buildings | textured ground, terrain grid, extruded structures |
| L1 | + annotations, yard model, detections | slot/lane/bay markings, detections snapshot, optimised-layout overlay, glTF + 3D Tiles |
| L2 | + drone survey via ODM (docs/DRONE_SURVEY.md) | drone orthophoto ground, DSM terrain, measured heights |

`python -m recon.build --level L1` writes the following to `data/3d/`:

- `scene_origin.json` and `manifest.json`
- `ground.jpg`, `terrain.json`, `structures.json`, `markings.json`, `assets.json`
- `snapshot_detections.json`
- `tiles/scene.glb` and `tiles/tileset.json` (3D Tiles 1.1, root transform ENU → ECEF, for Cesium or QGIS)

## Frame

ENU metres from the yard-boundary centroid, with h0 taken from the DEM. The transform is exact, and the round trip is within 1 cm (tests/test_enu.py). Three.js is y-up, so ENU (x, y, z) maps to (x, z, −y). Headings are compass bearings; rotation about +y is −heading.

## Viewer (web3d/)

- **Cars:** one `InstancedMesh` per body type plus one for trucks. A scene is about 15–50 draw calls whether it has 100 or 9,000 cars.
- **Car sources:**
  - live: `GET /3d/snapshot`, then `WS /live` `pos` messages that already carry ENU x, y and heading
  - detections: `snapshot_detections.json`
  - replay: `GET /events?from=&to=`, played on sim time with a slider
- **Cameras:** orbit, top-down and follow-VIN. Double-click a car to inspect it.
- **What-if split view:** scissor rendering of the same scene twice. Left: live cars on the current layout. Right: either the optimised layout with imagery cars, or imagery cars against live.

## Endpoints

- `GET /3d/manifest`
- `GET /3d/snapshot?source=live|detections`
- static `/3d/data/*`
- `GET /events?from=&to=&types=`
- `WS /live`
