# MVP to-do list: status

Status against the "RIPL Digital Twin Project: MVP To-Do List".

| Status | Meaning |
|---|---|
| **Done** | Works in the running twin and is covered by a test or an end-to-end check |
| **Partial** | Works with a stated limit |
| **Not done** | Not built |

The design is described in [OPS.md](OPS.md); the console is at `/ops`.

## Operations

### Yard layout and slots

| Item | Status | Where / note |
|---|---|---|
| Perimeter, slots, vehicle entry/exit, truck entry/exit, loading zones | **Done** | Yard model from the annotations (boundary, 9,324 slots, G1 entry, G2 truck gate, bays B1–B3, loading area LA1). Each one can be drawn and edited in the layout editor. |
| Dynamic slot allocation | **Done** | `engines/allocation.py`. Respects closures, zones at capacity, slot categories and reachability under the current rules. |
| Slot reallocation | **Done** | Automatic when slots close (`ops/parking.py apply`). Manual via `/ops/vehicles/{vin}/assign`. |
| Add / remove / modify slots | **Done** | Layout editor (draw, vertex edit, drag, rotate, duplicate, delete, properties), then save and publish. Cars keep their slot by id; cars whose slot was removed are reallocated. |

### Closures and construction

| Item | Status | Where / note |
|---|---|---|
| Construction zones and closures | **Done** | Polygon, slot or lane closures with a kind (construction, maintenance, event, hazard, reserved…). |
| Auto reallocation | **Done** | Cars in a newly closed slot move to their next-best slot at once (`ops.auto_reallocate`). Cars that cannot be driven out are reported as stranded. |
| Next-best slot recommendations | **Done** | `/ops/recommend`; proposed slot per car in the closure preview. |
| Easy annotation | **Done** | Pen: circle an area or draw along a road by hand, then choose what it means (closure, parking only, roads only, one-way as drawn, cars / trucks / emergency only, slow), how long, see the impact, apply. Precise tools (polygon, slots, lane) remain. |

### Routes

| Item | Status | Where / note |
|---|---|---|
| Route mapping and optimisation | **Done** | Existing time-optimal routing (`twin/graph.py`, `twin/drive.py`) and VRP driver schedule, now on the rule-aware network (`ops/network.py`). |
| Recalculation on closures | **Done** | Every route, simulator path, ops move and truck plan uses the current rules. A rule change takes effect on the next request. A truck whose route is blocked waits and retries (`ROUTE_BLOCKED`). |

### Real-time readiness

| Item | Status | Where / note |
|---|---|---|
| Stop demo simulations | **Done** | `POST /ops/mode {"mode":"live"}` (admin) stops the synthetic generator and keeps the stock; back to demo resumes it. |
| Prepare for real-time operations | **Partial** | The live mode and the ingestion endpoints are in place (`/vin/arrive`, `/events`, `/truck/*`, `/ops/*`). There are no adapters for real feeds yet, no message bus, and no SSO (OPS.md, "Real data"). |

### VINs and inventory

| Item | Status | Where / note |
|---|---|---|
| VIN allocation | **Done** | `POST /ops/vin/allocate`: valid VIN per model/variant, serials from 700001. |
| VIN validation | **Done** | 17 characters, no I/O/Q, check digit. |
| Duplicate prevention | **Done** | Ledger balance 0/1. A second entry is rejected with a `DUPLICATE_VIN` alert, also on the simulator/VDS path. |
| Credit/debit ledger | **Done** | `vin_ledger`: credit on entry or return, debit on loading or removal, audited adjustments, and a reconcile check against the twin. |
| Inventory and history | **Done** | Search with facets; per-VIN history (ledger, moves, sensor events). |

### Vehicles

| Item | Status | Where / note |
|---|---|---|
| Manual vehicle add / remove / modify | **Done** | Vehicles tab; `POST/PATCH/DELETE /ops/vehicles`. |
| Brand / model / variant / colour | **Done** | Checked against the catalogue (models, variants, trims, paints, dual-tone). Brand and notes are free fields. |
| 3D model upload | **Done** | glb/gltf upload is validated, stored and assigned to a VIN, a variant or a model, then served at `/ops/assets/{id}`. The 3D view draws the upload for the selected car, scaled to the catalogue length. The fleet instances keep the catalogue shape. |
| VIN search | **Done** | Console, 2D map and 3D view. |

### Slot assignment

| Item | Status | Where / note |
|---|---|---|
| Manual slot assignment | **Done** | Pick a slot on the map, or move to a recommended slot. |
| Restore preferred slots | **Done** | A car moved out by a closure goes back when its slot reopens. A preferred slot can also be set by hand. |
| Alternatives | **Done** | Ranked recommendations, including compatible-type fallback (⤴). |
| Manual override | **Done** | An incompatible slot type or category is refused with a reason; `force` overrides it. Overrides are audited. |

### Trucks and loading

| Item | Status | Where / note |
|---|---|---|
| Truck failure fallback | **Done** | Breakdown: release, stage or unload the cars, then transfer them to an alternative or standby truck, or return them to the yard. Tested (`test_ops_api`, smoke run during loading). |
| Manual car count (5/6/7) | **Done** | Buttons for 5, 6 and 7 or any number at plan time; `POST /ops/trucks/{id}/cars` before arrival. |
| Loading optimisation | **Done** | Existing deck plan and VRP, now with affinity selection, sales-order lines and a predicted turnaround. |

### Affinity scoring

| Item | Status | Where / note |
|---|---|---|
| Proximity | **Done** | `distance` term (rule-aware distance to the bay). |
| Newer models, with a manual threshold | **Done** | `newness` term; `new_model_months` can be set in the console. Launch dates are an assumption (ASSUMPTIONS O1). |
| Fast movers | **Done** | `demand` term (dispatch rate per model/variant). |
| Sales orders | **Done** | `orders` term from `/ops/orders` (priority, due date). A truck plan can follow order lines. |
| Weighted ranking | **Done** | Weights in config, per session or per request; per-term breakdown in `/ops/affinity/rank`. |

### Drivers

| Item | Status | Where / note |
|---|---|---|
| Driver availability | **Done** | Roster with statuses available, busy, break and off, per pool. |
| Driver assignment | **Done** | Least-utilised driver, with fallback to the other pool. |
| Utilisation | **Done** | Per driver and per pool. |
| Max simultaneous moves | **Done** | Free drivers: the roster's available drivers, capped by the twin's busy seats. |
| Scheduling | **Partial** | Shift field and priority waves (`/ops/drivers/schedule`). No rota or shift planner. |
| Shortage handling | **Done** | The plan flags the shortage and the jobs run in waves. |

### Movement and trucks in progress

| Item | Status | Where / note |
|---|---|---|
| Movement tracking | **Done** | `moves` table plus the existing tracking service (positions, park inference). |
| Occupancy | **Done** | Live slot status. Closed slots show BLOCKED (fixed: no phantom occupants after an evacuation). |
| Conflict prevention | **Done** | A car can have only one move; no slot is promised twice. The conflict scan covers head-on moves, closures and sensors. |
| Truck delays | **Done** | Delay with a new ETA; overdue alert. |
| Truck breakdowns | **Done** | See truck failure fallback above. |
| Reassignment | **Done** | See truck failure fallback above. |
| Transaction logs | **Done** | Audit log (user, role, action, wall time and twin time), ledger, moves. |

### Platform

| Item | Status | Where / note |
|---|---|---|
| Dashboard | **Done** | The one page at `/`: live KPI strip, Overview tab, 2D map and 3D view on one port. |
| Unified platform | **Done** | The one page at `/`: live KPI strip, Overview tab, 2D map and 3D view on one port. |
| 2D/3D sync | **Done** | Closures and lane rules show in 2D and 3D and refresh on every change; publishing a layout reloads both. |
| Real-time updates | **Done** | WebSocket `/live`. |
| APIs | **Done** | `/ops/*` (66 endpoints) plus the existing API. |

### Validation

| Item | Status | Where / note |
|---|---|---|
| Synthetic-data tests | **Done** | 139 tests. The ops layer adds 24 (`tests/test_ops_*.py`). |
| Validation of the algorithms | **Partial** | Unit and API tests, and the existing optimised-versus-baseline reports. Not validated against real operations data (none available). |
| Architecture for real data | **Partial** | Designed and documented (OPS.md); adapters not built. |

## GIS editor

### Annotation and boundaries

| Item | Status | Where / note |
|---|---|---|
| Annotation tools | **Done** | Layout editor tab: slot, lot, lane, obstruction, boundary, gates, bays, loading area. |
| Crop boundaries | **Done** | Crop tool. |
| Resize boundaries | **Done** | Boundary vertex edit. |

### Routes

| Item | Status | Where / note |
|---|---|---|
| Draw / edit / delete routes | **Done** | Lane tool with waypoints; vertex edit, drag, delete. |
| One-way / two-way, direction changes | **Done** | As a layout property, or at run time (lane rule, flip) without republishing. |
| Waypoints | **Done** | Lanes are drawn and edited by waypoints. Routes go through chosen stops: `/ops/route?via=…` and the Via field return each leg plus the total. |
| Temporary / permanent route closures, auto recalculation | **Done** | Lane or area closures with start and end times; rerouted at once. |

### Lots and slots

| Item | Status | Where / note |
|---|---|---|
| Draw new lots | **Done** | The lot tool generates slots and aisles (`zone_grid`). A lot outside the boundary is refused with a reason. |
| Draw new slots | **Done** | Slot tool. |
| Add / delete / resize / reposition / drag | **Done** | Vertex edit, drag, rotate, duplicate, delete. |
| Slot closures, temporary / permanent with dates, auto reopen | **Done** | Expiry is handled by the twin tick (tested). |
| Reallocation and reopening | **Done** | Reopen restores preferred slots. |
| Construction polygons | **Done** | Draw zone. |
| Affected slots / routes detection | **Done** | Preview: slots, lanes, cars, cut-off slots, trip lengths. |
| Unique IDs and capacities | **Done** | Validation enforces unique slot and zone ids. Zone capacity is set in the overlay (cap without redrawing) or in the lot. |
| Slot types | **Done** | SUV / SEDAN / HATCHBACK per slot or lot. Categories (export, premium, hold…) in the overlay. |

### Editing and checks

| Item | Status | Where / note |
|---|---|---|
| Manual override | **Done** | Saving a layout with blocking errors needs an explicit, audited override (`allow_errors`); vehicle moves take `force`. |
| Undo / redo | **Done** | Editor command stack (Ctrl+Z / Ctrl+Y); overlay undo/redo (100 steps). |
| Save / edit / delete | **Done** | Save keeps the previous version (history, load into draft). |
| 2D/3D sync | **Partial** | Overlay changes show live in 2D and 3D. Layout edits reach both views on publish; an unsaved draft is shown only in the editor. |
| Snapping | **Done** | Geoman snapping (15 px). |
| Connectivity validation | **Done** | Lane islands; network check (cut-off slots, truck in/out per bay, one-way dead ends). |
| Overlap detection | **Done** | Slot–slot overlaps and slot–obstruction overlaps. |

### Route rules

| Item | Status | Where / note |
|---|---|---|
| Speed limits | **Done** | Per lane (layout property or run-time rule); used in routing time. |
| No-entry routes | **Done** | Access rule per lane; emergency vehicles are routed on their own class. |
| Restricted routes | **Done** | Access rule per lane, with an allow list. |
| Emergency routes | **Done** | Access rule per lane; emergency vehicles are routed on their own class. |
| Truck-only / car-only routes | **Done** | Access rule per lane. |
| Diversions | **Done** | Lane rules attached to a closure apply only while it is active. |

### Governance

| Item | Status | Where / note |
|---|---|---|
| Previews of affected items before confirming | **Done** | Closure preview; layout diff before save. |
| Audit history | **Done** | Every write, with user and role. |
| Import / export | **Done** | Bundle of layout and overlay. |
| Role-based permissions | **Done** (prototype identity) | viewer < operator < planner < admin, checked on every write. Identity is the `X-Role` header or a static token table, not SSO. |
| All in one GIS editor | **Done** | Layout tab of the one page at `/`. |

## Follow-up request (2026-12-17): one page, any truck size, whole-plant 3D, live dashboard

| Item | Status | Where |
|---|---|---|
| One port, one page, collapsible sections, no separate dashboards | **Done** | `/` (ui/); `/ops`, `/loading` and `/3d` redirect there; run.py starts one server |
| Trucks added one by one, any number, any capacity | **Done** | Trucks & loading → Add truck (capacity 1–40) |
| Cars added one by one per truck (suggested, best of model, VIN, map pick), removable | **Done** | truck editor; `/ops/trucks/{id}/cars/add`, `DELETE …/cars/{vin}` |
| Full picture of the plan | **Done** | plan board (decks, driver timeline, load sequence, TAT, drivers), slots on the map, bay in 3D |
| Live dashboard (trucks, cars in yard, incoming, outgoing, drivers, slots, TAT, alerts) | **Done** | KPI strip + Live overview; `GET /ops/dashboard` |
| Clean 3D reconstruction of the whole plant | **Done** | `python -m recon.world`, Clean look in 3D (ASSUMPTIONS W1–W4) |
| All manual modifications in the sidebar | **Done** | every control from the old console, loading page and 2D page lives in the sidebar, now 7 big tabs |
| Runs correctly when started with `python run.py` | **Done** | one twin shared by the simulator and the page (fixed; `test_started_like_run_py_is_one_live_twin`) |
| Simple to use: big Start/Pause, speed buttons, 3-step truck builder, Pick on map stays on | **Done** | header, Trucks tab |
| Fresh clone works with no 500 errors (complete requirements, run.py installs what is missing, readable errors) | **Done** | `requirements.txt`, `run.py`, `data/logs/errors.log` |
| VIN suggestions and close matches while typing, select a car, copy or enter its VIN anywhere | **Done** | `/ops/vin/suggest`, `ui/vinpick.js`; `test_vin_suggest_prefix_suffix_and_close_matches` |
| Whole list checked end to end on a running server | **Done** | `python tools/audit_live.py`: 77 checks, all pass |
