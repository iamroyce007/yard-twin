# Datasets (detector training and validation)

| Dataset | GSD | Content | Licence | Status here |
|---|---|---|---|---|
| CARPK | ~0.05 m (drone) | 89k cars in parking lots | research use | not downloaded: resolution far finer than z18; useful after a drone survey |
| COWC | 0.15 m | cars, 6 cities | AGPL-3.0 | candidate for fine-tuning at degraded (0.6 m) resolution |
| VEDAI | 0.125 m | vehicles | research use | not used |
| DOTA v1.5 | 0.1–4.5 m | 15 classes incl. small/large vehicle | research use | pretrained YOLOv8m-OBB (Ultralytics) used as-is |
| xView | 0.3 m | 60 classes | CC BY-NC-SA 4.0 | candidate, closest to 0.3–0.6 m |

## Site ground truth

`data/groundtruth/` holds:

- `tiles.geojson`: 18 stratified 64 m tiles, at least 100 m apart
- `labels_draft.geojson`: 2,057 draft labels copied from the detector
- 4× crops for review
- `active_round1.geojson`: 50 most-uncertain detections, as the first active-learning batch

**Labels are drafts until a person reviews them.** The add-on target is ≥ 20 tiles or 1,500 cars. To meet it, review these tiles and add 2 more.

## Fine-tuning

`site_survey/finetune.py` builds a YOLO dataset from the reviewed labels plus degraded COWC/xView chips and trains it. It has not been run, because without reviewed labels it would train on the detector's own output.
