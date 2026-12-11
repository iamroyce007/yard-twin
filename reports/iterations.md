# Iteration log: slots, cars and registration

Each line is one change, what it was meant to fix, and what it did. Numbers are from the runs at the time
(`data/qa/slot_refine.json`, `data/detections/multidate/summary.json`). No number here is an accuracy figure:
ground truth has not been reviewed yet (reports/detection_metrics.md), so these are consistency measures only.

Stop rules from the add-on: at most 6 iterations per method, or stop when an iteration improves the target
metric by less than 0.5 points. Both triggered as noted.

## A. Imagery and registration

| # | Change | Result | Kept |
|---|---|---|---|
| A1 | Esri live z19–z21 | only placeholder tiles at this site; z18 (0.58 m) is the finest real level | — |
| A2 | Wayback stack: 7 distinct captures 2020-02 … 2025-08 (Maxar / Vantor, source GSD 0.31–0.50 m, all served at z18) | reference = 2025-08-24 (newest, fullest) | yes |
| A3 | Translation by phase correlation on 384 px windows (4×4 grid) | residual 0.53 m (2023 captures), 1.6–2.2 m (2020, 2022) | yes |
| A4 | Affine fit on the same windows | residual not lower than A3 (window shifts are noisy, not a smooth field) | no |
| A5 | Gradient-magnitude images instead of RGB | no improvement | no |
| A6 | Ridge (painted-line) maps as the correlation input | no improvement; too few lines on full dates | no |
| A7 | Point-set matching of painted-line slots between dates | too few slots visible on both dates to constrain it | no |
| — | **Stop**: 4 iterations with < 0.5 m gain. Older dates stay at ~2 m; they are used for occupancy counts and only where residual ≤ 1 m for "car seen" evidence | | |

## B. Painted-line slot detection (method 1)

| # | Change | Effect |
|---|---|---|
| B1 | White top-hat ridges + one orientation per zone | most rows missed (curved / mixed-angle zones) |
| B2 | Per-window orientation, Rayleigh test for periodicity | more rows, many false periods |
| B3 | Threshold sweep (ridge 5–9, min power 0.2–0.4) | best at ridge 7.0, power 0.3 |
| B4 | Per-row-band phase (2 m bands) instead of one phase per window | slot boundaries line up with lines across the zone |
| B5 | Bridge gaps of ≤ 2 missing dividers | rows no longer split at worn lines |
| B6 | Reject the 2.5 m harmonic of 5 m row-end lines (`pw2 > 0.6 pw`) | fixed a 90° heading error in Z01 |
| — | Line dates = reference + 2 emptiest (2022-03-22: 713 cars) → 6,972 line slots | stop: 6 iterations |

## C. Car-pattern slots (method 2)

| # | Change | Effect |
|---|---|---|
| C1 | Pitch from cars pooled over all dates | pitch smeared by misregistration |
| C2 | Pitch from the reference date only | measured pitch e.g. 2.46 m in Z01 |
| C3 | Snap grid slots along the row onto parked cars (≤ 0.45 pitch, ≤ 1.5 m across) | grid follows irregular rows where cars are |

## D. Reconciliation

Rules: confirmed = 2 methods agree (centres ≤ 0.5 m, headings ≤ 10°) or a car was seen in the slot on a
well-registered date (≤ 1.0 m); probable = one method; unverified = rules layout only.

| Run | Confirmed | Probable | Unverified | Total |
|---|---:|---:|---:|---:|
| final | 574 | 4,407 | 4,343 | 9,324 |

Target confirmed + probable ≥ 90 %: **not met (53 %)**. Cause: at 0.58 m the painted lines are visible only in
empty parts of the yard on a few dates, and older dates are ~2 m off.

## E. Post-check (capacity add-on)

| # | Finding | Action |
|---|---|---|
| E1 | 930 slot pairs overlap by > 20 % (1,756 slots), mostly Z01–Z03: rows from different methods/dates offset by misregistration | the lower-confidence slot of each pair is marked unusable (871 slots); usable 8,387 |
| E2 | Re-ran the 30-day comparison and the capacity sweep on the de-duplicated yard | optimised still better than baseline (reports/kpi_comparison.md) |
| E3 | Row-heading sanity filter flagged neighbours of an outlier (median of only 2 neighbours) | radius 4 → 6 m and ≥ 3 neighbours required (tests/test_sanity_filters.py) |
