# Changelog

## 2026-12-22: the real cars: Kwid, Kiger, Triber and Duster

- The 3D cars are now detailed models of the four catalogue cars, measured on Renault India's configurator pictures and scaled to the catalogue size (docs/CAR_MODELS.md). Same model at every distance and when selected.
- Outline overlap with the pictures is 96 to 99 % in the side, front 3/4 and rear 3/4 views.
- New: `web3d/carmodels.js`, `data/3d/cars/models/*.bin` (8 MB in all), `tools/car_assets/neat/`, tests/test_car_models.py.
- Triangles in the same views: 30 m 0.96M (was 0.74M), 60 m 1.17M (0.93M), 250 m 1.59M (1.3M), 500 m 4.13M (3.7M).
- `?oldcars` now shows the previous generated cars.

## 2026-12-21 (6): route estimate: validated distance, time to reach, arrival time

- `/route` returns an `estimate` (twin/eta.py): distance validated three ways (re-measured path, straight line, distance-shortest on the lanes), 8 checks on the drive, time to reach as P50 with a P10-P90 range from 500 simulated drives (driver pace, giving way at junctions, live cars on the route, gear changes, getting going, handover / parking), and the arrival time on the yard clock. Shown in Simulate a drive and Route planner; the chase HUD counts down distance and time to go.
- Fixed: drives were planned at 5 km/h all the way (a centred run took the slot-access limit for its whole length). Each part now keeps its own lane limit: typical drives ~2.2x faster, also in the simulation.
- `python -m twin.eta --n 300`: 300/300 routes pass every distance and speed check; 10 cross another bay along the lanes. 630 bays have a lane drawn through or within 0.5 m of them (data/twin/lane_conflicts.json), a layout decision. Method, sources and results: docs/ETA.md.

## 2026-12-21 (5): sharp and smooth 3D (no blur, no lag)

- Cause: since (4) every one of ~6,300 cars was drawn at full detail (~24M triangles), plus ~50,000 trees drawn twice (view + shadows) in one batch. Frames were so slow that the governor dropped the resolution to as low as 0.35x: the blur and grain.
- Each car now gets its detail from its own distance to the camera: full car within 80 m, the mid build to 300 m, a new `far` build (~850 triangles, still body, glass, lamps, grille, plates, wheels) beyond. Cars outside the view are not drawn; only near cars cast shadows. The selected car is still the full hero model.
- Trees are split into 160 m tiles so the ones outside the view and the shadow box are skipped. Every tree is still there.
- The resolution never drops below the screen's own (1x): a slow computer gets shorter full-detail distances and a smaller shadow map instead.
- Result (same views): 30 m 0.74M triangles (was 24M), 250 m 1.3M, 500 m 3.7M.

## 2026-12-21 (4): rendered cars at every distance

- The 3D view no longer swaps parked cars for grey boxes when zoomed out or on a slow computer: every car is the rendered model (body, glass, lamps, grille, wheels) at all distances.
- Further than 140 m the fleet draws a lighter build of the same car (carbuild `mid`, about 1,200 triangles instead of 3,200; same paint and position), which halves the triangles in overview views (24 M to 11.6 M for 6,300 cars).
- Box stand-ins remain only on request with `?boxes` for very weak computers.

## 2026-12-21 (3): Simulate a drive moved into the right sidebar

- The "▶ Simulate a drive" panel no longer floats over the 3D view: it is the **Simulate** tab in the page's right
  sidebar (choose a car by VIN, 🎲 or a click on the map / in 3D; destination; speed; Simulate; 6-car demo; Stop;
  whole yard; camera). Pressing a button from the map view opens the 3D view, where the drive plays. Choosing a car
  keeps you on the Simulate tab. The standalone 3D page (/3d/app) keeps its own floating panel.

## 2026-12-21 (2): crisp cars, real loading onto car carriers, richer 3D world

- **Cars** are now built procedurally in the browser (`web3d/carbuild.js`) from each model's catalogue size, its
  traced plan outline and a side profile measured on the configurator side views (`tools/car_assets/side_profile.py`
  -> `side` in `data/3d/cars.json`: roofline, beltline, wheel centres). Lofted body with wheel arches, glass
  house with A/B/C pillars, headlamp and tail-lamp clusters, grille, intake, plates, black cladding and arch
  flares (SUVs), door seams, handles, mirrors, roof rails, five-spoke alloys; clear-coat paint, dual-tone roofs.
  No photo textures, nothing smudged. Two detail levels (yard fleet / selected car). `?oldcars` restores the old
  meshes, `?photo` the photo-fitted ones.
- **Loading like a real car carrier** (`web3d/carrier.js`): trucks are tractor + two-deck trailer (open upper deck,
  head position over the cab) with rear ramps lowered at the bay. A loaded car no longer vanishes into the truck:
  it lines up behind the truck, drives up the ramps and parks in its deck position (head first, then upper deck,
  then lower deck, front to back), stays on the truck and leaves with it. Cars sent to where a truck stands wait
  behind it. Cars loaded before the page opened are shown as stand-ins on the deck.
- **Selected car in 3D**: pulsing ring and a pin above it, drawn through buildings and trees so you always see it.
- **World**: lobed tree crowns with branches and colour variation, asphalt and concrete textures with slab joints,
  factory walls with plinth, window band and coping, rooftop plant on the large sheds, street lights along roads.

## 2026-12-21: routes keep off parked cars; 2D map steady; one layout everywhere

- **Cars drove over other cars.** 61 of the 573 annotated lanes (mostly OpenStreetMap service ways traced at a slant)
  ran straight through parking rows, and the router used them. Fixed in `twin/graph.py`:
  - `clip_lanes` cuts every lane out of the parking slots where it runs more than 1 m deep inside them
    (3.3 km removed); gaps between parked cars inside a block are not roads;
  - a road along a building is no longer cut by the building's traced outline (only over 3 m inside counts):
    this reopened the real road below zone Z03, which had been reachable only over parked cars;
  - inferred links between road pieces avoid slots; cut lane ends never snap across a parked car;
  - drives keep to the middle of the aisle (`twin/drive.py`: the path is shifted sideways to clear parked cars,
    probing across the car's whole length), and a three-point turn is allowed as a last resort at a dead end.
  - Result (`python -m twin.route_check`, 300 random drives slot to bay): length over other slots 71.8 km to 0.68 km;
    drives that never touch another slot 29 to 202. All 8,453 de-duplicated slots are reachable (was 8,387; 73
    unreachable before), the network is one piece (was 58).
  - The cached yard model rebuilds itself when the graph code or settings change (`GRAPH_VERSION`).
- **2D map:** every shape now draws on one canvas (zones, boundary, lanes and closures used to redraw separately and
  slide against each other after a pan or zoom), zoom snaps to quarter steps, slots have no outline (half the
  drawing work). Selecting a car no longer moves the map (the slot popup does not pan; a car off screen is panned
  to, no zoom jump), and the selected car gets a **pulsing ring** that follows it when it moves.
  The map shows the lanes as routed (the cut-out parts are gone).
- **Same layout everywhere** (`python -m twin.layout_check` -> `reports/layout_check.md`): annotations, the routing /
  simulation model (2D map), and the 3D layout all have the same 9,324 slots, same ids and order, outlines within
  6 mm; 45 zones, 300 rows with slots per row; the 3D lanes are the routed lanes (697 pieces) and the 3D asphalt no
  longer covers parking bays. Found and listed for review: 11 slots whose centre lies outside the yard boundary and
  10 outside their own zone polygon (edge rows in Z27 / Z35 / Z39 / Z44), 2 short rows in Z35 with overlapping slots.

## 2026-12-20: 3D is "choose and simulate" again

- The 3D view's own controls (find a car, plan a route, Drive it, 6-car demo) were hidden inside the one-page app,
  so 3D could only be watched. A **"▶ Simulate a drive" panel** now sits on the 3D view (also on `/3d/app`):
  1. choose a car: click it in 3D, type any part of its VIN (suggestions, close matches), or 🎲 Any car;
  2. choose where it drives: Bay B1, B2, B3 or the exit gate;
  3. ▶ Simulate: plans the route, draws it, drives the car there and follows it with the camera (1×, 3×, 10×).
  The result says the distance, the time at real speed and the top speed; route notes fold away.
  Also: 🚗 6-car demo (cars giving way to each other), ■ Stop, ⌂ Whole yard, and Camera: Orbit, Follow, Top, Driver.
- The page's duplicate 3D camera bar that covered the panel is gone (Clean / Photo moved to the top right).
- Messages from the 3D view (for example "Choose a car first") now show in the page's message bar.

## 2026-12-18: "unable to create truck, frozen" fixed

- **The page froze in Split and 3D view** on computers without fast 3D graphics: all ~6,400 parked cars were drawn
  as full models every frame (11.7 million triangles), about 2 s per frame, and the 3D shares the page's main
  thread, so every button (Create truck included) waited. Fixed:
  - low-detail stand-ins for the cars at overview distances (2.4 million triangles in total; full models up close);
  - a performance governor measures the real frame time and steps down (resolution, shadows, frame rate, stand-ins
    everywhere) and always leaves the page at least half of the time; one very slow frame is enough to step down;
  - the 3D stops rendering while Map view is shown or the browser tab is hidden;
  - a 3D view that was slow is not reopened automatically on the next page load (the page starts in Map view);
  - a notice tells you when 3D is in low-power mode.
- **Create truck clicked while the page was still loading reloaded the page** (the form was not wired yet). No form
  on the page can reload it any more, the truck form is ready as soon as the map is (about 2 s), an early click says
  "The yard is still loading", and the button shows "Creating…" and ignores double clicks.
- Measured with software graphics: Create truck 73 ms in Map, 69 ms in Split, 39 ms in 3D (before: no response).

## 2026-12-17 (night): project renamed, VIN suggestions as you type, select and copy cars

- The project is now called **Digital Twin of RNAIPL OBL Yard** (page title, header, 3D view, API, `run.py`, README).
- **VIN suggestions as you type** in every VIN field: the search box, the truck's "Add VIN" field, the Cars tab,
  defects and the route fields (`vin:` prefix). New endpoint `GET /ops/vin/suggest?q=&scope=all|yard|loadable`
  ranks exact, then starts with, then ends with (the last digits), then contains, then close matches (one wrong
  character for short input, two for 8 or more; O/I/Q typed for 0/1/0 is accepted). About 5 to 10 ms per keystroke.
  The dropdown shows the colour swatch, model, colour, state and slot, highlights the matched part (amber when it is
  a close match, with "1 different"), warns when a car cannot be loaded, and has "Pick the car on the map".
- **Select and copy cars**: 📋 next to every VIN (map popup, car detail, Cars table, truck car list, suggestions,
  dropdown). The last car you clicked becomes the selected car: a chip under the search box with copy and
  "＋ load on the open truck", and it is the first suggestion in any empty VIN field, followed by recent VINs.
- The truck "Add VIN" accepts VINs pasted with spaces or dashes.
- Tests: `test_vin_suggest_prefix_suffix_and_close_matches`, `test_project_title_and_vin_picker_on_the_page`.


## 2026-12-17 (evening): no more 500 errors after a fresh clone, pen drawing for closures and road rules

- **The 500 errors on a fresh clone**: `requirements.txt` was missing `simpy`, `ortools`, `python-multipart` and `trimesh`.
  Without `ortools` every truck and car action failed with "500 Internal Server Error". Fixed four ways:
  - the requirements are complete (torch and ultralytics moved to `requirements-detect.txt`, they are only for Phase 1);
  - `python run.py` checks the packages first and installs what is missing;
  - the driver planner falls back to a simple balance if OR-Tools cannot be loaded;
  - any unexpected error now says what failed and where (file and line) on the page, and the full trace goes to
    `data/logs/errors.log`.
- **One error no longer breaks everything**: a truck edit that failed half-way left a car without a load position, and the
  simulation thread then crashed on it and stopped for good. Truck edits now undo themselves on error, and a failing step
  in the simulation is logged and skipped.
- **Live mode clock**: with nothing scheduled (live mode) the simulation loop ended and the clock stopped; switching back
  to the demo did not restart it. The clock now always runs; back to demo restarts at the demo speed.
- **Pen** (Closures tab, and two buttons on the map): circle an area or draw along a road by hand (mouse, finger or
  stylus), then decide:
  - area: construction zone, close the parking only, close the roads only, cars only, trucks only, slow zone 10 km/h;
  - road: close, one-way in the direction you drew, two-way, cars only, trucks only, emergency only, slow 10 km/h;
  - for 1 hour, 4 hours, 8 hours, a day, a week or permanently, with a reason;
  - the impact appears at once (slots closed, cars to move, roads changed, slots cut off, detours, network check), with
    a red warning and "Apply anyway" when cars would be stuck. Apply: parking, routes, trucks and the simulation follow.
  Time-limited road rules are closures with rules only (`target: rules`), listed and reopened like any closure.
  API: `POST /ops/pen/resolve`. The precise polygon, slot and lane tools are still there under "Precise tools".
- Checked from a clean environment built only from `requirements.txt`: 77 end-to-end checks
  (`tools/audit_live.py`) and the browser flows (trucks, cars, pen, all tabs), with no errors. 151 tests.


## 2026-12-17 (later)
: fixes from testing with `python run.py`, simpler and bigger page

- **The simulator and the page now share one twin.** `python run.py` starts `python -m api.main`, which loaded the server
  code twice: the simulator ran in one copy, while the dashboard, trucks and every control talked to a second copy that
  never started. Symptoms: the clock and KPIs froze, 0 incoming and 0 outgoing, Dispatch jumped straight to "departed",
  and requests failed. Fixed in `api/main.py`. A test now starts the server the same way and checks that the clock moves.
- **Adding cars works.** The slot popup's "Add to truck" button never appeared (it checked `window.B`, which a `const` is
  not). The truck editor was rebuilt every 4 s and wiped a VIN being typed; it now redraws only when the truck changes.
  "Pick on map" stays on: every click on a parked car adds it, until Done or Esc. The Cars tab has "Add to truck" too.
- **The +/− capacity buttons work.** They sat inside a `<label>`, so clicking the label pressed "−". Two quick clicks
  counted once because the second one reused the old value.
- **Simpler, bigger page.** The sidebar is now 7 big tabs (Overview, Trucks, Cars, Closures, Routes, Layout, More) that show
  one section at a time, instead of nested accordions. The header has a large Start/Pause button, one-click speed buttons
  and the simulated clock. The KPI numbers, text and buttons are larger, and the sidebar is wider. The truck builder is
  3 steps: create (capacity stepper and dealer), add cars (Add best car, Pick on map, Fill all, model or VIN), dispatch.
  It shows a cell per car position in its paint, and the life cycle from planned to departed.
- The plan board collapses to a slim bar when you leave the Trucks tab or change view, so it no longer covers the 3D view.
  The map opens framed on the yard. The bay labels no longer overlap.
- Errors are explained: a refused action says which role is needed and where to change it (More tab). The default role
  is admin, for one-person use. A request without a layout to `POST /ops/layout/diff` returns 400, not 500.
- Checked end to end against a running `python run.py`: 77 checks over the MVP list (closures, routes, lane rules, VIN,
  ledger, vehicles, trucks one by one, dispatch through the simulation to DEPARTED, breakdown mid-loading, drivers,
  conflicts, audit, RBAC, layout editor, live/demo mode switch). All pass.


## 2026-12-17
: one page, truck builder, whole-plant 3D world

- **One server, one page** at `/` (ui/). It replaces the five separate pages: the 2D map, `/3d`, `/loading`, `/ops` and the
  annotator on 8010, which is now optional with `run.py --annotator`. The page has a live KPI strip, Map/Split/3D views, and
  a sidebar of collapsible sections that holds every manual control. The old addresses redirect to it.
- **Truck builder**: add trucks one at a time, with any capacity from 1 to 40, a bay (fixed, or the best bay for its cars), ETA,
  carrier and dealer. Then add cars one at a time: suggested by affinity, the best car of a model, a typed VIN, or a slot clicked
  on the map. Cars can be removed again. Each change re-plans the decks, the bay, the drivers and the predicted TAT.
  API: `POST /ops/trucks`, `GET|PATCH /ops/trucks/{id}`, `GET /ops/trucks/{id}/suggest`, `POST /ops/trucks/{id}/cars/add`,
  `DELETE /ops/trucks/{id}/cars/{vin}`.
- **Plan board** for the selected truck:
  - a carrier side view with each car in its paint;
  - a per-driver pick timeline;
  - the load sequence;
  - the cars' slots numbered on the map, with lines to the bay;
  - a 3D fly-to of the bay.
- **No 7-car limit.** The deck plan takes any capacity (upper deck first). The manual loading limits now default to 0, meaning no limit.
- **Live dashboard** endpoint `GET /ops/dashboard`. It returns:
  - cars in the yard, incoming and outgoing today, and the hourly flow;
  - trucks by state and TAT;
  - drivers free and busy per pool;
  - slots and occupancy, closures and alerts;
  - stock by model and the largest lots.
- **Whole-plant 3D world** (`python -m recon.world`, data/3d/world/). The extent now runs from the highway in the north to the
  yard in the south, and includes the test track:
  - land cover classified from the imagery and drawn as clean flat colours;
  - asphalt roads with edge lines, centre dashes and arrows;
  - OSM, yard and imagery-detected buildings, extruded with sampled roof colours;
  - about 30,000 instanced trees;
  - sun shadows that follow the camera, and ACES tone mapping.
  
  "Clean" is the default look; "Photo" keeps the imagery drape.
- Routes through waypoints: `GET /ops/route?...&via=a,b`, and the route planner has a Via field.
- An uploaded .glb is drawn for the selected car in 3D (for its VIN, its variant or its model).
- 6 new tests (145 in all).


## 2026-12-17: operations layer and GIS editor (MVP to-do list)

- New `/ops` console, `ops/` package and `/ops/*` API. Design in docs/OPS.md; item-by-item status in docs/MVP_CHECKLIST.md.
  - Closures (slots, lanes, drawn areas; temporary with auto reopen, or permanent, optionally scheduled) with an impact preview, automatic reallocation to the next-best slot and restore on reopen.
  - Lane rules at run time (direction, speed, car/truck/emergency/no-entry/restricted access) and diversions; all routing is rule-aware.
  - VIN allocation and validation, a credit/debit ledger with duplicate rejection, manual vehicle add/modify/remove, 3D model upload, manual moves with override.
  - Affinity loading (proximity, demand, newness, sales orders, age, blocking), manual car count, truck delay/breakdown/transfer/standby fallback.
  - Driver roster with utilisation, max simultaneous moves and shortage waves; conflict scan; roles and audit log; demo/live mode switch.
  - Layout editor: draw/edit lots, slots, lanes, boundary, gates and bays with snapping and undo/redo; validate, save with history, publish (rebuilds the twin on the same clock), import/export.
- The 2D map and the 3D view draw closures, closed and cut-off slots, lane rules and zone caps, and refresh on every change.
- Tracking fix: a car re-parked after a slot was inferred mid-manoeuvre releases that slot (no phantom occupants after an evacuation).
- 24 new tests (139 in all).

## Car models: hull models from renault_cars.zip, tinted per car

- The yard and 3D-model view now draw the third-party silhouette-hull models (renault_cars.zip, user-supplied):
  one model per car line with separate paint / roof / trim parts, so every car takes its catalogue paint and roof colour.
- On our scorer and our Renault renders their outline overlap is 91.2-96.2 % (side), 92.9-94.7 % (front 3/4),
  94.0-96.0 % (rear 3/4); per-car numbers in data/3d/cars/external/renault_cars_zip/our_scores.json (not committed).
- The photo-textured cars stay available with `?photo=1`.

## 2026-12-11 (latest): photo-fitted cars replace the traced shapes in the yard viewer

- The attempt-10 cars (`tools/car_assets/shape_fit.py` + `bake.py`) are now the car models in `/3d`. Each is fitted to the Renault India configurator renders.
  - Outline overlap with the renders is side 96.5–97.1 %, front 3/4 92.7–95.5 % and rear 3/4 94.2–95.2 %. Outline × colour match is 85.4–86.6 %.
  - The error estimate is ±0.2–0.3 %. It is the gap between two independent renderers.
- `tools/car_assets/package_photo_cars.py --iter 10` writes `data/3d/cars/photo/`. For each model and paint it writes:
  - a full model (2048 px texture), used for the selected car and the 3D-model view;
  - a fleet model: the same fitted shape re-lofted to about 1,770 triangles and re-baked at 512 px.
  - It also writes `manifest.json`, which maps catalogue colour names to paint files.
- Every car is drawn in its own paint's photo texture: 29 of the 39 catalogue colours.
  - Ten colours have no fitted model: Duster dual-tones ×4, Kwid dual-tones ×4, Kiger Moonlight Silver and Kiger Radiant Red (single tone).
  - Cars in those colours keep the traced shape in the exact catalogue paint, rather than a fitted car in the wrong colour. The 3D-model view lists them.
- Viewer (`web3d/app.js`):
  - The fleet has one instanced set per model + paint. These sets are created when first needed and grow as needed.
  - A car that changes colour moves to the matching set and keeps its motion.
  - The photo cars are drawn unlit and without tone mapping. The renders already carry Renault's studio light, so scene lighting would light them twice.
  - FSD view now restores each set's own material. Before, the vertex-coloured model files were reset to plain paint.

## 2026-12-11 (later): VIN pick rules, defect fallback, 7-car carrier and loading simulation

- **Pick rule** (`engines/loading.py`). A car for a truck must match the exact model, variant and colour from its VIN record. It must also be parked, not promised to another truck, and not reported defective.
  - Among those cars, the oldest by production time wins. `production_ts` now comes from the VIN record into `YardState.v_prod`; yard entry time is used if it is unknown.
  - Cars built within `fifo_window_h` (24 h, `config.yaml`) of the oldest count as equally old. Among them, the car with the shortest drive to the truck's bay wins.
  - Every choice reports its candidates, its hours newer than the oldest, and its drive to the bay.
- **Automatic substitution** in `POST /loading/plan` and `/loading/dispatch` (`manual_loading.auto_substitute`). An entered VIN that is defective, not parked, promised elsewhere or entered twice is replaced (↻) by the best free car of the same spec. Each replacement records the VIN it replaces and why.
- **Defects.**
  - `POST /loading/defect {vin, defect}` holds the car, so it is never picked again. If the car was promised to a truck, the replacement is promised to that truck. A dispatched truck that has not started picking gets the replacement in its VIN list.
  - `POST /loading/defect/clear` releases a held car. `GET /loading/defects` lists held cars. A `DEFECT` event is logged.
  - The loading page has a Defect button on every row, and the page re-plans after a report.
- **Car identification.** Each car now carries its slot id, slot lon/lat, days since production and its deck position.
- **7-car carrier deck plan** (`engines/carrier.py`).
  - Positions: head-rack over the cab (1), upper deck (2–4), lower deck (5–7).
  - The upper deck loads first. The tallest cars ride on the lower deck, using catalogue heights from `data/models.csv`; otherwise cars keep the typed order.
  - Dispatch sends the cars in this loading order.
- **3D loading simulation** (`/3d/app/carrier.html`, opened from "▶ Simulate loading" on each planned truck).
  - A long carrier: cab-over tractor, head-rack, two-deck trailer and ramps. The geometry is illustrative, not a measured vehicle.
  - Car proxies use the catalogue size and colour. They drive in on the planner's ETAs, queue, climb the ramp to their deck position and are secured, taking `load_per_car_s` each.
  - A mini-map shows the pick drives from slot to bay. Defects can be reported mid-simulation and the truck is re-planned.
- Tests: `tests/test_vin_loading_rules.py` (oldest vs nearest, FIFO window, exact variant, defect fallback, no spare, deck plan) and `tests/test_defect_api.py`.

## 2026-12-11: manual truck loading by VIN

- **New page `/loading`** (linked from the operations map and the 3D viewer). It has 7 trucks × 7 cars (`manual_loading` in `config.yaml`), and the user types each VIN. Each VIN shows its model, variant, colour swatch, body type, slot and days in the yard. Problems are flagged on entry: the VIN is unknown, not parked, already promised to a truck, or entered twice. "N older same-spec" marks a FIFO skip, meaning older cars of the same model, variant and colour are still parked.
- **Plan** (`POST /loading/plan`, `engines/manual.py`):
  - The typed order is the loading order.
  - Trucks are handled in the order listed. Each goes to the bay (B1–B3) that gets it out soonest, sharing the 12 outbound drivers (at most 4 per truck) and the 4 truck positions per bay.
  - Pick routes are the optimised multi-driver routes on the one-way graph.
  - Times are shown as bias-corrected predictions with a 90th-percentile error band, both measured on the 3,295 simulated trucks.
- **Dispatch** (`POST /loading/dispatch`) promises the VINs to their trucks and sends the trucks into the running twin. The simulation now loads exactly the entered VINs, in the entered order (`Sim.fixed`), instead of re-picking by spec.
- Other endpoints: `GET /loading/vin/{vin}`, `GET /vins/parked?q=` (typing help), `GET /loading/example` (oldest cars, mixed by model).
- Tests: `tests/test_manual_loading.py` (VIN info, duplicates, limits, load order, shared driver pool). Full suite: 108 passed.

## 2026-12-10 (later): bays at the lorry, one-way by default, FIFO ship-time parking, real car profiles and paint, zoom

- **OBL bays moved onto truck loading area LA1** at the user's request (cars are handed over at the lorry). B1–B3 now sit at 1/6, 1/2 and 5/6 along LA1's centreline. The old coordinates are kept in each feature's `previous_coordinates`, with a backup in `data/annotations_history/`. The geometry MD5 baseline for annotations and markings was re-recorded in `tests/test_geometry_unchanged.py`. This was a deliberate change.
- **One-way circulation applied by default** (`drive.use_one_way_proposal: true`). `twin/oneway.apply` removes lane directions that go against the Robbins orientation, rooted at the entry, inside the yard model. Allocation distances, simulation travel times and `/route` all use the one-way graph:
  - 8,387 slots usable (73 unreachable)
  - 23.93 km one-way and 5.6 km two-way lanes
  - mean detour +24.3% (sampled before the bays moved)

  The model rebuilds if the flag changes. `/routing/one_way_proposal` now exports the plan as applied.
- **Parking by FIFO order time** (`allocation.position: fifo_order_eta`). Each arriving car gets a ship-time estimate:
  - Cars of the same model, variant and colour already in the yard leave first (FIFO by entry).
  - Truck orders known within 3 days give exact due times. Beyond that, the average order rate for that model, variant and colour is used.

  The w1 term targets a distance-to-bay of ETA/14 days, so the car that ships next parks nearest the lorry. Cars with no orders park far away. Allocation terms now include `ship_eta_h` and `target_dist_norm`; `demand_band` was renamed `position_band`. The old sales-rate band remains as `position: demand`. Tests: `tests/test_fifo_position.py`.
- **Real car shapes and paint from the Renault India configurators** (user's request; images are © Renault, stored for internal reference in `data/3d/cars/reference/<Model>/`):
  - 6 fixed views per model. The service has no 360° spin or top camera; probing for other camera sets returned HTTP 400.
  - One side and one 3/4 render per paint: 30 paints across 4 models.
  - Paint close-up swatches.
  - `recon/car_profile.py` traces the roof, hood and tailgate line, the glass belt line and the axle positions from a side render. Traced wheelbase vs spec: Duster −15 mm, Kwid +54 mm, Kiger +22 mm, Triber +7 mm. `recon/cars.py` lofts the body along that profile, still within ±20 mm of the published dimensions.
  - The 2D view draws a **top-view sprite** per model and paint, built from the traced zones and the real width: hood, windscreen, roof in the roof colour, rear glass, mirrors and lamps.
  - `data/colours.csv` hex values are now sampled from the paint swatches and exposure-matched across models on Moonlight Silver. The old values are kept in each row's note, with a backup in `data/annotations_history/colours_pre_configurator.csv`. The viewer looks colours up by model.
  - `tools/car_assets/import_glb.py` plus a viewer loader let a real `.glb` per model replace the shape when one is available. No freely licensed GLB of these four cars was found.
- **Zoom**: trackpad and wheel zoom is now proportional to scroll and pinch distance and anchored at the cursor, in the 3D, 2D and model views. The Leaflet maps use fractional zoom.

## 2026-12-10: Phases 3–8 (run back to back at the user's request: "continue all phases, don't ask permission")
Yard geometry is unchanged: all five baseline MD5s match, enforced by `tests/test_geometry_unchanged.py`. 103 tests pass.

- **Phase 3 – car models.** The user waived the licensed-file requirement. Nothing was downloaded or traced. Instead, `recon/cars.py` builds original parametric meshes for Kwid, Kiger, Triber and Duster from `data/models.csv`:
  - one loft per body style
  - parts: body, glass, roof (for dual-tone), and wheels with steer and spin
  - LOD0/1/2
  - written to `data/3d/cars.json` by `recon.build`

  `tests/test_cars.py` checks length, width, height and wheelbase to ±20 mm on every LOD. Shape details the data does not give are listed in ASSUMPTIONS G1.
- **Phase 4 – UI.** `web3d/` was rewritten in the section 2 dark theme (Inter, #07090c / #0f1318 / #1e252e / #3ea6ff / #ffb340):
  - header pills
  - stage with views Orbit · Chase · Top · 2D · 3D model · FSD view
  - 340 px rail: selected vehicle, route planner, source, layers, fleet by model, catalogue
  - data band with "Copy data as JSON"
  - responsive below 900 px (checked at 390 px)

  The 2D view is a canvas map that shares the same vehicle store and selection. The Leaflet operations map (`/`) got the same dark theme. Selection is shared across tabs through a BroadcastChannel. Values missing from the data read "not confirmed", for example most prices.
- **Phase 5 – routing.** `twin/drive.py`:
  - A* on (previous node, node, gear) states with turn and gear-change penalties; no U-turns on lanes; reverse gear only on slot/point access edges
  - fillet smoothing at the turning radius
  - driving model: a_lat 1.6, accel 1.6, brake 2.2, reverse ≤ 8 km/h
  - steer, roll, pitch and wheel spin on each sample
  - multi-car reservations

  API: `GET /route`, `/route/demo`, `/routing/graph`, `/routing/one_way_proposal`. Simulated cars now drive these trajectories (`sim.drive_to`). One-way proposal (`twin/oneway.py`, `data/routing/one_way_proposal.geojson`, not applied): Robbins orientation, straight-ahead first. Result: 23.9 km one-way, 5.6 km two-way, every lane node except 48 strongly connected, mean detour +24 % on 24 sample trips.
- **Phase 6 – live sync and replay.** Live `pos` messages now carry model, roof, speed, gear and steer. The viewers interpolate between messages, and spin, steer, roll and pitch come from the motion. Replay uses the same path.
- **Phase 7 – performance.** Each model has one dense InstancedMesh per part, with swap-remove so only live cars are drawn. Matrices are written directly. Hover and click use a spatial grid instead of raycasts. Wheels are hidden when the camera is far away. The logarithmic depth buffer was dropped, and resolution adapts to frame rate.

  Measured with the synchronous `twin.bench()` on an Intel Iris Xe at 1100×760:

  | Scene | Median frame time |
  |---|---|
  | Overview, 6,363 cars | 2.4 ms |
  | 11,368 cars, 5,003 of them moving every frame | 16 ms (about 63 fps) |
  | Close-up (every wheel in the yard drawn) | 22 ms (about 46 fps) |

- **Phase 8 – FSD-style view and VIN cards.** The FSD view is a dark scene: other cars in neutral grey, lanes highlighted, the planned path as a blue ribbon, and a HUD for speed, gear and steering. Hovering a car shows its card (VIN, model, variant, paint swatch, roof, status, slot, age, price or "not confirmed", and live speed). Clicking selects it. No Tesla names, logos, fonts or assets are used. "FSD view" is the label from the prompt.

## 2026-12-10: Phase 2 (vehicle data, loader, tests) and fixes from review
- **Data:**
  - `data/models.csv`, `variants.csv`, `colours.csv` and `SOURCES.md`, transcribed from section 3 only. Empty cells mean "not confirmed".
  - `twin/catalog.py`: loader with integrity checks and `check()`, which says whether a model/variant/colour/tone is offered and why not.
- **API:**
  - `GET /catalog` and `GET /catalog/check`.
  - `POST /vin/arrive` refuses combinations that are not offered (HTTP 422, with the reason) and sets the slot class from the model.
  - `/vin/{vin}` returns `roof_colour`.
- **Database:** nullable `vehicles.roof_colour`, with a migration for existing databases. The VDS_ENTRY payload has an optional `roof_colour`. The event table schema is unchanged.
- **Synthetic data:** regenerated from the catalogue (Kwid, Kiger, Triber, Duster). The 8 invented models are gone. Shares follow ASSUMPTIONS F1–F3.
- **Policy comparison re-run:** optimised vs FIFO baseline gives TAT −12.6 %, P90 −14.1 %, pick distance −13.0 %. The relocation advantage fell from −74 % to −4 %, and shortage lines rose (65 → 175), because there are far more variant/paint combinations.
- **3D colours:** from `data/colours.csv` (`recon/assets.py`).
- **Tests:** `tests/test_catalog.py` (every section 3 value, the Duster matrix, the Kwid/Kiger/Triber rules) and `tests/test_catalog_api.py`. 81 tests pass.
- **Zoom:**
  - 2D map and annotator: zoomSnap 0.25, zoomDelta 0.5, 180 px per zoom level.
  - 3D: zoomSpeed 0.35, zoom to cursor, distance limits 4–2,500 m.
- **No stale files:** the API sends `Cache-Control: no-cache` for app files and scene data, so edits show without a hard refresh.
- **Geometry (user correction):** the long rectangle is the truck loading area. It is reclassified as `truck_loading_area` LA1 with its outline unchanged. OSM building w1053244069 is no longer extruded in 3D, and the area is drawn flat amber in 2D, 3D and the annotator. A backup is in data/annotations_history/. The rejected `truck_staging` guesses are hidden in the views.

## 2026-12-10: Phase 1 (inspection only)
- Added `docs/CURRENT_STATE.md`: repo inspection, gaps and questions, and the geometry MD5 baseline.
- No code, data or geometry changed in this phase.
- Earlier the same day (imagery inspection add-on, before this prompt), `data/yard_annotations.geojson` gained `source`/`confidence` attributes and 3 `truck_staging` features. See question 9 in CURRENT_STATE.md.
