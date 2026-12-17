# Operations layer and GIS editor (`ops/`)

The operations layer turns the twin from a simulation into a yard you can run. It sits on top of the
existing engines (allocation, FIFO pick, routing, deck plan, tracking) and adds:

- a runtime **overlay**: closures, lane rules and zone caps
- **rule-aware routing**
- **parking control**: reallocation, restore and manual moves
- the **VIN ledger and inventory**
- **affinity-based truck loading**
- the **driver roster**
- **truck failure fallback**
- **conflict checks**
- **roles and audit**
- a **GIS editor** for the plant layout

Everything is reachable from one page, **http://127.0.0.1:8020/ops**, and from the REST API under `/ops/*`.
The 2D live map and the 3D view draw the same closures and lane rules and update when they change.

The checklist against the MVP to-do list is in [MVP_CHECKLIST.md](MVP_CHECKLIST.md).

## Run

```bash
python run.py              # or: python -m uvicorn api.main:app --port 8020
```

| Page | What |
|---|---|
| `/ops` | Operations console and GIS editor. Tabs: closures, routes, layout editor, vehicles, loading, drivers, audit. |
| `/` | 2D live map. "closures" toggle; link to `/ops`. |
| `/3d` | 3D view. "Closures & lane rules" layer. |

The role selector in the console header sends `X-Role` and `X-User` with each call. Without tokens configured
that header is trusted, which is fine for a prototype only (see Roles).

## The one page

Everything runs on one server and one page at `/` (ui/index.html, ui/app.js, ui/board.js). The old `/ops`, `/loading`
and `/3d` redirect there. The 3D world is the same app as `/3d/app`, embedded with `?embed=1` and driven by
`postMessage` (`select`, `fly`, `view`, `look`, `layer`, `route`, `home`). It sends back `ready` and `select`.

### Truck builder

| Call | What it does |
|---|---|
| `POST /ops/trucks` `{capacity 1–40, truck_id?, bay?, eta?, carrier?, dealer?, notes?}` | empty truck (PLANNED) |
| `GET /ops/trucks/{id}/suggest?k&model` | best next cars by affinity at its bay (every bay while it has none) |
| `POST /ops/trucks/{id}/cars/add` `{vin?}` or `{model?}` | one car: a checked VIN, or the best (of a model) |
| `DELETE /ops/trucks/{id}/cars/{vin}` | take a car off |
| `PATCH /ops/trucks/{id}` `{capacity, bay, eta, carrier, dealer, notes}` | edit before arrival; capacity ≥ cars on it |

Every change re-plans the truck:
- the deck order, for any capacity;
- the bay with the shortest picking time, unless the user fixed the bay;
- the driver VRP and the start and finish time of each car;
- the predicted TAT.

Dispatch, delay, breakdown and cancel are unchanged.

### Live dashboard

`GET /ops/dashboard` returns one JSON document for the KPI strip:
- cars: in the yard, parked, to their slot, being picked, promised, held, and incoming, outgoing and shipped today;
- trucks by state, departed today, and TAT mean and P90;
- drivers free, busy and off per pool;
- slots and occupancy;
- closures;
- alerts in the last hour;
- in and out per hour today;
- stock by model;
- the largest lots.

## Modes: demo and live

- `ops.mode: demo` (default): the simulator generates arrivals and trucks, as before.
- `POST /ops/mode {"mode": "live"}` (admin), or the **Mode…** button: stops all synthetic processes.
  - The cars in the yard are kept.
  - The twin runs at 1× on the wall clock.
  - Only API and sensor input moves cars:
    - `POST /vin/arrive` or `POST /ops/vehicles`: new cars
    - `POST /events`: tracking reads
    - `POST /truck/checkin` and `/ops/trucks/*`: trucks
    - `/ops/vehicles/{vin}/assign|retrieve`: moves
- Switching back to demo resumes the synthetic generator from the current state.

## Architecture

```
 annotations GeoJSON ──► twin.yard_model (slots, graph, bays)      data/ops/overlay.json (versioned, undo/redo)
          ▲                       │                                         │
   GIS editor (save,              ▼                                         ▼
   publish → rebuild)    engines.state.YardState ◄── ops.parking ◄── ops.overlay.resolve(now) → Rules
                                  │      ▲             │                    │
                                  │      │             ▼                    ▼
                         sim.simulate.Sim│       ops.context.move    ops.network.RoadNetwork
                          (SimPy clock)  │       (instant or animated  (both directions of every lane,
                                  │      │        with a roster driver)  rule-aware CSR per vehicle class)
                                  ▼      │             │
                         tracking.ingest ◄─────────────┘──► WebSocket /live ──► /ops, 2D map, 3D view
                                  │
              twin DB (events, vin_ledger, moves)   ops DB (vehicle extras, assets, orders, drivers, audit)
```

- **Overlay** (`ops/overlay.py`): closures, lane rules, zone capacities and slot categories, kept apart from
  the plant layout. Every change is one versioned mutation, with undo/redo of the last 100 changes.
  - A closure has a target (`slot_ids`, `lane_ids` or a polygon `geometry`), a kind, and a mode.
  - Kinds: construction, maintenance, event, hazard, reserved, other.
  - Modes: `temporary` with an end, or `permanent`. An optional `start` makes it scheduled.
  - It can carry `diversion` lane rules, which apply only while it is active.
  - `status` is scheduled, active, expired or lifted. Expiry and scheduled starts are handled by the twin
    tick, so a slot reopens by itself at its end time.
- **Road network** (`ops/network.py`):
  - It keeps every lane segment in both directions. The reverse of a one-way segment is stored but off,
    so a lane can be flipped or made two-way at run time without rebuilding the yard.
  - Rules per lane:
    - direction: `as_built`, `two_way`, `forward` (the digitised direction) or `reverse`
    - `speed_kmh`
    - access: `all`, `car_only`, `truck_only`, `no_entry`, `emergency_only`, or `restricted` with an `allow` list
  - On top of those come closed lanes, closed polygons (an STRtree on the edge lines) and closed slots.
  - It builds one sparse matrix per vehicle class (car, truck, emergency) for each rule signature, and caches
    it, so a change re-routes at once.
  - The simulator's car and truck paths and the animated ops moves all go through it.
  - `validate()` reports:
    - slots cut off from the entry or the bays
    - truck in and out per bay
    - car access to each bay
    - one-way dead ends
    - weak components
- **Parking control** (`ops/parking.py`):
  - The usable mask is: base usable, minus closed, minus cut off, minus zones at capacity.
  - When a slot closes, its car moves to the next-best slot from the existing allocation score (same type,
    then compatible types), and the twin remembers the car's preferred slot. When the slot reopens, the car
    goes back if the slot is still free.
  - Cars in a cut-off area that cannot be driven out are reported as *stranded* and stay put.
  - `preview()` shows a closure's effect before it is confirmed:
    - affected slots, lanes and cars, with each car's proposed slot
    - slots cut off
    - network validation
    - entry→bay and exit→bay trip lengths, before and after
- **Moves** (`ops/context.py: move`):
  - Every relocation, manual move, restore, retrieval and loading pick uses one primitive.
  - It updates the state at once, so no slot is promised twice, and records a row in `moves` and in the audit
    log.
  - It reserves the target in tracking.
  - Then it either finishes at once (twin paused or not running) or drives the car along a
    `twin.drive` trajectory on the rule-aware graph with a roster driver (twin running).
  - A car already moving cannot get a second move (conflict prevention).
- **Inventory** (`ops/inventory.py`):
  - VINs are validated: 17 characters, no I/O/Q, check digit.
  - New VINs are allocated per model/variant (WMI MEX, the plant code, serials from 700001).
  - The credit/debit ledger has a balance of 0 or 1 per VIN. A second credit is a duplicate and is rejected
    (`DUPLICATE_VIN` alert). Every VDS entry credits and every loading debits.
  - Also: search with facets, per-VIN history (ledger, moves, sensor events), a reconcile check, extra fields
    (brand, notes, category, defect), and 3D model upload (glb/gltf, assigned to a VIN, a variant or a model).
- **Affinity** (`ops/affinity.py`):
  - For a bay, each loadable car gets a weighted score.
  - Terms:
    - distance to the bay
    - demand (fast movers)
    - newness (a model launched within `new_model_months` counts as new; manual threshold)
    - open sales orders (priority and due date)
    - age in the yard
    - blocking (cars in front of it)
  - Weights live in `config.yaml` and can be changed per session (`PUT /ops/affinity/settings`) or per request.
- **Trucks** (`ops/trucks.py`):
  - **Plan**: pick the bay and the cars by affinity (respecting order lines and a manual car count of
    5, 6, 7 or more), reserve the cars, and build the deck plan and the VRP driver schedule on the
    rule-aware network. The result carries the predicted turnaround and a driver-shortage flag.
  - **Dispatch**: instant, or a SimPy process covering ETA, bay queue, loading, and cars added after a
    transfer.
  - **Delay**: moves the ETA, with an overdue alert past `truck_overdue_min`.
  - **Breakdown**:
    - Cars not yet picked are released.
    - Picked cars are staged.
    - Loaded cars are unloaded and credited back.
    - The cars then transfer to an alternative truck, or to a standby truck when no truck has room, or go
      back to the yard.
  - **Cancel**.
- **Drivers** (`ops/drivers.py`):
  - The roster is seeded from `data/synthetic/drivers.csv`. Each driver has a pool (inbound or outbound), a
    shift and a status (available, busy, break, off).
  - Assignment goes to the least-utilised driver, falling back to the other pool. Utilisation is tracked per
    driver.
  - Max simultaneous moves = free drivers. That is the roster's available drivers, capped by the twin's own
    busy seats. The twin's driver resources follow the roster.
  - A shortage turns the job list into priority waves.
- **Conflicts** (`ops/conflicts.py`): checks for
  - state inconsistencies (double occupancy or reservation)
  - sensor/twin disagreements
  - one car promised to two trucks, or a defect-held car promised to a truck
  - cars still parked in closed slots, or with no route out
  - moves that clash: same target, head-on on a lane, or a route crossing a closure
- **Roles and audit** (`ops/auth.py`, `ops/store.py`): every write is checked and logged (who, role, action,
  target, detail, wall time and twin time).

  | Role | Adds |
  |---|---|
  | viewer | read everything |
  | operator | vehicles, manual moves with override, drivers, truck operations (dispatch, car count, delay, breakdown, cancel) |
  | planner | closures and lane rules, layout drafts, loading plans, affinity weights, sales orders |
  | admin | layout publish and import, demo/live mode |

  Set `ops.auth.tokens` in `config.yaml` to require `Authorization: Bearer <token>` instead of trusting
  `X-Role`.
- **Layout editor** (`ops/layout.py` and the console's *Layout editor* tab):
  - It edits a draft of `data/yard_annotations.geojson` on the map. Tools:
    - draw slot, lot (slots and aisles generated by `site_survey.slots.zone_grid`), lane with waypoints,
      direction and speed, obstruction, boundary, crop, gates, OBL bays and the truck loading area
    - vertex edit, drag, rotate, duplicate, delete and properties, all with snapping
    - undo/redo of every command (Ctrl+Z / Ctrl+Y)
  - **Validate** reports errors and warnings with markers on the map:
    - schema and geometry
    - unique slot and zone ids
    - slot types and capacities
    - lane direction and speed
    - slots outside the boundary
    - overlaps
    - obstructions
    - lane islands
  - **Save** keeps the previous file in `data/annotations_history/`. **Publish** (admin) rebuilds the yard
    model and moves the running twin onto it on the same clock:
    - cars keep their slot by id
    - cars whose slot was removed are reallocated
    - the 3D markings are rebuilt
    - every page reloads
  - **Import/export** moves a bundle of layout and overlay.

## Data and persistence

| What | Where |
|---|---|
| Overlay (closures, lane rules, caps, categories) | `data/ops/overlay.json` (`YARD_OPS_DIR` overrides the folder) |
| Vehicle extras, assets, sales orders, drivers, audit | `data/ops/ops.db` (`YARD_OPS_DB` overrides) |
| VIN ledger and moves | the twin DB (`data/twin/yard.db`, `YARD_DB` overrides), next to the sensor events. Rebuilt with an opening balance when the twin starts. |
| Uploaded 3D models | `data/ops/assets/` |
| Layout versions | `data/annotations_history/` |

`data/ops/ops.db*` and `data/ops/assets/` are gitignored.

## Real data: what plugs in where

The MVP runs on synthetic data. Each feed replaces a synthetic source without changing the engines:

| Feed | Endpoint today | Replaces |
|---|---|---|
| VDS / gate scan of a new car | `POST /vin/arrive` (or `POST /ops/vehicles`) | `sim.generate` arrivals |
| UWB / GPS / RFID / camera reads | `POST /events` (source, ts, vin?, x/y or lat/lon, slot_id?) | mock sensors in `tracking.sources` |
| Truck gate in/out | `POST /truck/checkin`, `POST /truck/{id}/checkout`, `/ops/trucks/*` | synthetic truck schedule |
| Dealer sales orders | `POST /ops/orders` | none (new) |
| Driver roster / shifts / attendance | `POST /ops/drivers`, `PUT /ops/drivers/{id}` | `data/synthetic/drivers.csv` |
| Planned works | `POST /ops/closures` with `start`/`end` | none (new) |
| Survey / CAD layout | `POST /ops/layout/import`, then publish | imagery-derived annotations |

Still needed for production:

- authentication against the company identity provider (the token table is a stand-in)
- a message bus or adapter per feed (the endpoints are synchronous REST)
- Postgres in place of SQLite if several app servers run
- a surveyed layout (docs/DRONE_SURVEY.md)

## Tests

- `tests/test_ops_units.py`:
  - network direction, access, speed, closures and validation
  - overlay timing, undo/redo, diversions and persistence
  - VIN check digit and ledger duplicates
  - driver waves
  - layout validate, crop and new lot
  - tracking re-park
- `tests/test_ops_api.py`:
  - roles
  - closure preview, apply, reallocation and restore
  - lane rule routing and undo
  - VIN lifecycle and ledger reconcile
  - manual assignment with override
  - sales order and affinity
  - truck plan, car count, breakdown and dispatch
  - drivers, conflicts, audit roles
  - scheduled closures

All tests use temporary databases and a temporary ops folder (`tests/conftest.py`).
