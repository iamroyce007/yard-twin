# Slot metrics

Generated 2026-12-10 18:21 by `python -m site_survey.refine`.

## Ground-truth metrics (spec 3.3)

**Not measured yet.** Slot recall / precision / centre error need your reviewed slot labels on the
validation zones (`data/groundtruth/`, see `reports/detection_metrics.md`). Until then the table
below gives the method-agreement statistics, which are *not* accuracy numbers.

## Confidence status

| Status | Slots | Share |
|---|---:|---:|
| confirmed | 574 | 6.2% |
| probable | 4407 | 47.3% |
| unverified | 4343 | 46.6% |
| manual | 0 | 0.0% |
| **total** | **9324** | |

Confirmed + probable: **53.4%** (target >= 90%).

By type: {'HATCHBACK': 4339, 'SUV': 2434, 'SEDAN': 2551}

## Painted-line evidence

| Date | Cars in zones | New line slots | Locally registered |
|---|---:|---:|---:|
| 2025-08-24 (v8) | 6662 | 363 | 0 |
| 2022-03-22 (v4) | 713 | 6464 | 0 |
| 2020-05-23 (v3) | 4843 | 145 | 0 |

## Per zone

| Zone | Type | Base | Slots | Confirmed | Probable | Unverified | Line slots in zone | Pitch (m) |
|---|---|---|---:|---:|---:|---:|---:|---:|
| Z01 | HATCHBACK | pattern | 4339 | 319 | 1812 | 2208 | 2521 | 2.46 (measured) |
| Z02 | SUV | pattern | 1577 | 106 | 824 | 647 | 1155 | 2.6 (default) |
| Z03 | SUV | pattern | 791 | 10 | 476 | 305 | 346 | 2.6 (default) |
| Z04 | SEDAN | pattern | 143 | 1 | 77 | 65 | 45 | 2.58 (measured) |
| Z05 | SEDAN | pattern | 112 | 0 | 49 | 63 | 10 | 2.64 (measured) |
| Z06 | SEDAN | pattern | 193 | 20 | 123 | 50 | 8 | 2.5 (measured) |
| Z07 | SEDAN | pattern | 179 | 0 | 117 | 62 | 5 | 2.48 (measured) |
| Z08 | SEDAN | pattern | 110 | 2 | 71 | 37 | 82 | 2.58 (measured) |
| Z09 | SEDAN | pattern | 113 | 4 | 68 | 41 | 31 | 2.74 (measured) |
| Z10 | SEDAN | pattern | 168 | 10 | 106 | 52 | 41 | 2.46 (measured) |
| Z11 | SEDAN | pattern | 109 | 9 | 70 | 30 | 0 | 2.52 (measured) |
| Z12 | SEDAN | pattern | 60 | 0 | 22 | 38 | 40 | 2.22 (measured) |
| Z13 | SEDAN | pattern | 142 | 8 | 85 | 49 | 174 | 2.4 (measured) |
| Z14 | SEDAN | pattern | 118 | 0 | 55 | 63 | 21 | 2.5 (measured) |
| Z15 | SEDAN | pattern | 151 | 31 | 73 | 47 | 153 | 2.26 (measured) |
| Z16 | SEDAN | pattern | 131 | 7 | 70 | 54 | 89 | 2.42 (measured) |
| Z17 | SEDAN | pattern | 100 | 14 | 41 | 45 | 49 | 2.48 (measured) |
| Z18 | SEDAN | pattern | 102 | 3 | 41 | 58 | 42 | 2.48 (measured) |
| Z19 | SEDAN | pattern | 71 | 11 | 44 | 16 | 98 | 2.7 (measured) |
| Z20 | SEDAN | pattern | 69 | 8 | 38 | 23 | 98 | 2.6 (default) |
| Z21 | SEDAN | pattern | 62 | 10 | 38 | 14 | 62 | 2.54 (measured) |
| Z22 | SUV | rules | 66 | 0 | 15 | 51 | 11 | 2.6 (synthetic) |
| Z23 | SEDAN | lines | 30 | 0 | 0 | 30 | 30 | 2.6 (synthetic) |
| Z24 | SEDAN | lines | 31 | 0 | 14 | 17 | 31 | 2.6 (synthetic) |
| Z25 | SEDAN | rules | 9 | 0 | 1 | 8 | 15 | 2.6 (synthetic) |
| Z26 | SEDAN | lines | 23 | 0 | 5 | 18 | 23 | 2.6 (synthetic) |
| Z27 | SEDAN | lines | 26 | 0 | 4 | 22 | 26 | 2.6 (synthetic) |
| Z28 | SEDAN | lines | 21 | 0 | 3 | 18 | 21 | 2.6 (synthetic) |
| Z29 | SEDAN | lines | 24 | 0 | 4 | 20 | 24 | 2.6 (synthetic) |
| Z30 | SEDAN | rules | 8 | 0 | 1 | 7 | 12 | 2.6 (synthetic) |
| Z31 | SEDAN | pattern | 14 | 1 | 7 | 6 | 56 | 3.2 (measured) |
| Z32 | SEDAN | lines | 25 | 0 | 4 | 21 | 25 | 2.6 (synthetic) |
| Z33 | SEDAN | rules | 6 | 0 | 1 | 5 | 14 | 2.6 (synthetic) |
| Z34 | SEDAN | pattern | 6 | 0 | 2 | 4 | 136 | 3.14 (measured) |
| Z35 | SEDAN | lines | 21 | 0 | 8 | 13 | 21 | 2.6 (synthetic) |
| Z36 | SEDAN | pattern | 9 | 0 | 5 | 4 | 50 | 2.2 (measured) |
| Z37 | SEDAN | lines | 29 | 0 | 8 | 21 | 29 | 2.6 (synthetic) |
| Z38 | SEDAN | lines | 28 | 0 | 8 | 20 | 28 | 2.6 (synthetic) |
| Z39 | SEDAN | lines | 36 | 0 | 10 | 26 | 36 | 2.6 (synthetic) |
| Z40 | SEDAN | rules | 8 | 0 | 0 | 8 | 16 | 2.6 (synthetic) |
| Z41 | SEDAN | rules | 9 | 0 | 0 | 9 | 18 | 2.6 (synthetic) |
| Z42 | SEDAN | rules | 9 | 0 | 2 | 7 | 19 | 2.6 (synthetic) |
| Z43 | SEDAN | lines | 20 | 0 | 4 | 16 | 20 | 2.6 (synthetic) |
| Z44 | SEDAN | lines | 20 | 0 | 1 | 19 | 20 | 2.6 (synthetic) |
| Z45 | SEDAN | rules | 6 | 0 | 0 | 6 | 12 | 2.6 (synthetic) |
