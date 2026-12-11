# Imagery

## Sources used

| Source | Capture | Served GSD | Native GSD | Use | Terms |
|---|---|---|---|---|---|
| Esri World Imagery (live) | 2025-08-24 (Vantor) | 0.58 m (z18) | 0.34 m | base map, detection, 3D ground | Esri terms; internal prototyping, no redistribution |
| Esri Wayback v2 | 2020-02-14 (Maxar) | 0.58 m | 0.50 m | occupancy history | as above |
| Esri Wayback v3 | 2020-05-23 (Maxar) | 0.58 m | 0.46 m | occupancy history | as above |
| Esri Wayback v4 | 2022-03-22 (Maxar) | 0.58 m | 0.31 m | **emptiest date (713 cars)**: painted lines | as above |
| Esri Wayback v5–v7 | 2023-05-19 (Maxar/Vantor) | 0.58 m | 0.31 m | occupancy, "car seen" evidence | as above |
| Copernicus GLO-30 DEM | 2011–2015 | 30 m | — | 3D terrain (glTF export only) | free, attribution |
| OpenStreetMap | current | — | — | buildings, roads | ODbL |

Esri serves only placeholder tiles above z18 here, so every date is resampled to 0.58 m even where the
capture was 0.31 m. A car is about 4 × 8 pixels.

## Comparison (data/qa/imagery_compare.json)

Sharpness (Laplacian variance, high-frequency energy) was measured on the same 4 test tiles per source and
zoom. Upsampling (super-resolution) was used for display only. Upsampled pixels are never used as evidence
for a car or a slot.

## Co-registration

Every Wayback date is registered to the 2025-08-24 reference by phase correlation on a 4 × 4 window grid.

- Residual is 0.53 m for the 2023 captures.
- Residual is 1.6–2.2 m for the 2020 and 2022 captures. The < 1 m target is **not met** for these dates (reports/iterations.md section A).

Consequence: the 2020 and 2022 dates count cars per zone, but they never confirm an individual slot.

## What better imagery would change

At ≤ 0.1 m (drone, docs/DRONE_SURVEY.md):

- painted lines are visible everywhere, so unverified slots can be confirmed or removed
- car length and heading become measurable, so slot types come from real cars
- YOLOv8-OBB works directly (it finds no cars at 0.58 m)
