# Route estimate: distance, time to reach, arrival time

`GET /route?from=slot:<id>&to=bay:B1&model=Duster` returns the shortest driveable trajectory (twin/drive.py) and an
`estimate` block (twin/eta.py). The 3D app shows it in **Simulate a drive** and **Route planner**; while a planned
drive runs, the HUD shows the distance to go and the time left.

## What is estimated

| Part | How |
|---|---|
| Route | A* on the lane graph for the fastest path (turns, reversing and three-point turns cost time), smoothed to the car's turning circle, kept to the middle of the aisle |
| Drive time | Speed profile along the route: each lane's limit (aisles 10 km/h, lanes 15 km/h, slot access 5 km/h, reverse ≤ 8 km/h), cornering ≤ 1.6 m/s² lateral, accelerating 1.6 m/s², braking 2.2 m/s² |
| Getting going | `sim.unpark_manoeuvre_s` (30 s) when starting from a slot: in, start, release |
| Finish | `sim.handover_s` (30 s) at an OBL bay, `sim.park_manoeuvre_s` (30 s) into a slot |
| Gear changes | 1.5–4 s per change between forward and reverse |
| Traffic | cars moving in the yard now (tracking): following one on the route costs 5–20 s (60 % of drives); at each lane junction the car gives way with probability 8 % + 18 % per car within 40 m, waiting 2–10 s |
| Driver pace | lognormal, median 0.95 of the profile speed (10–90 %: ~0.82–1.10), lower when the route is busy |

The **time to reach** is the median (P50) of 500 simulated drives that vary pace, waits, manoeuvres and gear
changes; **likely between** is P10–P90. **Arrives** is the yard (simulation) clock plus those times.

## Research behind the numbers

There is no single standard for speeds and accelerations inside vehicle yards; the planner's values sit inside the
ranges the literature reports:

- Car park speed limits are typically low: e.g. Mississauga's traffic by-law sets 20 km/h for parking lots
  ([Halifax parking-lot speed policy review](https://cdn.halifax.ca/media/86996)). The yard uses 10 km/h in aisles
  and 15 km/h on lanes (config `lanes`).
- Comfortable longitudinal acceleration / braking for passenger cars is roughly 1–2 m/s²; one test-track study
  found ~3 m/s² lateral rated most balanced, 2 m/s² often "too slow", while rail-based work puts a 50 % lateral
  comfort threshold near 1.2 m/s²
  ([Leeds test-track study](https://eprints.whiterose.ac.uk/id/eprint/216873/3/User%20evaluation%20of%20comfortable%20deceleration%20profiles%20for%20highly%20automated%20driving%20Findings%20from%20a%20test%20track%20study.pdf),
  [motion comfort review](https://arxiv.org/pdf/2501.17664),
  [Ergonomics 2024](https://eprints.whiterose.ac.uk/id/eprint/218440/7/1-s2.0-S0003687024001741-main.pdf)).
  The planner uses 1.6 m/s² accelerating and in corners, 2.2 m/s² braking (config `drive`).
- Busy car parks are slower: a University of Canterbury study is reported to find mean speeds ~10 km/h lower with
  full on-street parking than empty (secondary source:
  [parking-industry summary](https://www.parksy.com/blog/how-traffic-flow-affects-perceived-speeding)); manoeuvre
  times grow sharply in narrow aisles ([Catania car-park study](https://www.iris.unict.it/retrieve/f5e5253d-1f6b-4eba-875c-0ec7ef35d089/sensors-26-01911.pdf)).
  Hence the pace drop and the waits when cars are moving near the route.

These are assumptions until real drive times are logged: once yard drivers' start / finish times exist (the
`moves` table has `started_ts`, `done_ts`, `route_m`), the pace distribution and the fixed times should be fitted
to them.

## Validation

Every estimate runs these checks (shown in the app under "distance and drive validated"):

1. distance re-measured from the drawn path matches the planner's (≤ 1 %);
2. not shorter than the straight line between the two ends;
3. close to the distance-shortest path on the same lanes and rules (Dijkstra on metres; ≤ 25 % + 30 m longer:
   the fastest route may be a little longer to avoid sharp turns and reversing);
4. speed within every lane's limit; 5. reversing within the reverse limit; 6. cornering within comfort;
7. time consistent with distance and top speed;
8. the car's footprint never over another bay once out of its own row (twin/route_check.py geometry). Brushing a
   bay corner (< 1 m²) or a bay painted on the lane itself is a note, more is a failure.

Batch: `python -m twin.eta --n 300` (data/twin/eta_validation.json), 300 random slot → bay drives, all models:

| Check | ok | note | fail |
|---|---|---|---|
| distance re-measured, straight line, shortest on lanes | 300 | 0 | 0 |
| speed, reverse, cornering, time vs distance | 300 | 0 | 0 |
| never over another bay | 209 | 81 | 10 |

- Route length 70 m – 2.6 km (median 1.26 km); re-measure error ≤ 0.2 m; detour vs distance-shortest −13 % to
  +11 % (median +0.1 %; negative where smoothing cuts a corner the graph does not).
- Average driving speed 8–12 km/h (median 10.5), time to reach (P50) 1 min 38 s – 17 min 29 s (median 8 min 49 s),
  likely range (P90 − P10) median 2 min 10 s.

### Found and fixed while validating

- **Drives were planned at 5 km/h all the way.** Keeping a forward run to the middle of the aisle gave the whole run
  the slowest limit on it: the 5 km/h slot access. Every drive averaged exactly 5.0 km/h; now each part keeps its
  own lane's limit (median 10.5 km/h; a typical drive 341 s instead of 746 s). The simulation drives on the same
  trajectories, so its drive times are now realistic too.

### Open: lanes drawn through bays

630 of 9,324 painted bays have a drive lane through them or within 0.5 m (146 with the lane line inside the bay):
data/twin/lane_conflicts.json. Any car on those lanes crosses them, so routes past them show a note, and the 10
failures above are close to such bays. This is a layout decision (close those bays, or redraw the lanes), not a
routing error.
