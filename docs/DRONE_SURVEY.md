# Drone survey (level L2)

This is the single step that removes most of the open accuracy items: slot confidence, car type and heading, building heights, and registration.

## Flight plan

- **Area:** yard boundary + 50 m, about 0.45 km² (plus the east strip if it is part of the yard, ASSUMPTIONS B2).
- **Altitude:** 80–100 m AGL. A 1-inch sensor gives a GSD of about 2–3 cm.
- **Overlap:** 80 % front, 70 % side. Add one oblique pass (45°) around the sheds for façades and heights.
- **Ground control:** 6–8 GCPs measured with RTK GNSS (WGS84 / UTM 44N), plus 3 check points that are not used in processing.
- **Timing:** fly when the yard is at its emptiest (painted lines visible) and around midday (short shadows). A second flight when the yard is full gives car-detection ground truth.
- **Permissions:** DGCA Digital Sky registration, a green/yellow zone check (an airport is near the SIPCOT area), and the site owner's permission.

## Processing

```bash
python -m recon.odm --images D:/flight1     # prints the OpenDroneMap docker command
```

Copy `odm_orthophoto.tif`, `dsm.tif` and the textured model into `data/drone/`, then run
`python -m recon.build --level L2`. Then re-run slot detection on the orthophoto:
`site_survey.slots_lines` works at any GSD, and YOLOv8-OBB finds cars at ≤ 0.3 m.

## Expected gains

| Item | Now (z18) | With drone |
|---|---|---|
| Confirmed + probable slots | 53 % | > 95 % expected (lines visible everywhere) |
| Car heading / length | not measurable | measured, so slot types come from real cars |
| Building heights | assumed | from the DSM |
| Absolute position | ~1–2 m (Esri) | < 5 cm with GCPs |
