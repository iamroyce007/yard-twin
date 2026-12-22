# 3D assets

| Asset | Source | Licence |
|---|---|---|
| Car proxies (hatchback, sedan, SUV) | procedural boxes in `web3d/app.js`; sizes from `config.yaml slots.sizes_m`, minus clearance (`recon/assets.py`) | original |
| Kwid, Kiger, Triber, Duster | `data/3d/cars/models/*.bin`, made by `tools/car_assets/neat/` from the configurator pictures ([CAR_MODELS.md](CAR_MODELS.md)) | original geometry; the pictures are manufacturer imagery, internal reference only |
| Car-carrier truck | procedural (cab + 2 decks) | original |
| Paint colours | synthetic colour names → sRGB table in `recon/assets.py` | original |
| Building footprints | OpenStreetMap | ODbL, © OpenStreetMap contributors |
| Building heights | **assumed**: 9 m sheds, 4 m small structures (OSM has no height tags here). Recorded per building as `height_assumed` | — |
| Ground texture | Esri World Imagery z18, resampled to ENU | Esri terms (internal use) |
| Terrain | Copernicus GLO-30 | free, © DLR/Airbus, provided under COPERNICUS |
| Three.js 0.160 | unpkg CDN | MIT |

## Swapping in real models

Drop CC0 or CC-BY glTF files into `web3d/assets/` and list them under `gltf` in `assets.json`, for example `{"SUV": "assets/suv.glb"}`. Record each model's licence in this file. The viewer scales models to the type sizes.
