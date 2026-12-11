# Detection metrics

**Not measured: no reviewed ground truth yet.**

`data/groundtruth/` holds 18 stratified validation tiles (64 m, >= 100 m apart) with 2057 *draft* labels copied from the detector, plus 4x crops in `crops/`. Scoring the detector against its own output would be circular, so no precision / recall / F1 is reported.

To measure: correct the drafts and save them as `data/groundtruth/labels.geojson` (`status: reviewed`), then run `python -m site_survey.groundtruth metrics`.

Proxy indicators (not accuracy): see `reports/iterations.md` (multi-date stability, slot-lattice fit).
