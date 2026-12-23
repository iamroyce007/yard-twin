"""Backend (FastAPI): engines, live simulation, tracking, 2D and 3D front ends.

  python -m api.main                      http://127.0.0.1:8020   (2D: /   3D: /3d   annotator: separate, port 8010)

REST
  POST /vin/arrive                 {vin, model, variant, colour, body_type}  -> slot assignment (< 1 s)
  POST /events                     ingest one sensor event (schema: twin/schema.sql events)
  GET  /slots?type=&status=        slot list (id, zone, type, status, confidence, vin)
  GET  /vin/{vin}                  slot, age, history
  POST /truck/checkin              {truck_id, carrier, capacity, lines:[{model,variant,colour,qty,load_seq?}]}
                                   -> FIFO pick list + per-driver routes (paths) + predicted TAT
  POST /truck/{id}/checkout
  GET  /kpis?from=&to=             KPIs of the running simulation (ISO timestamps)
  GET  /events?from=&to=           event log for replay
  GET  /state                      full live snapshot for a client (slots status, vehicles, trucks, alerts)
  GET  /yard/static, /yard/slots   geometry for the map
  POST /sim/start {speed, policy, sources}   /sim/pause   /sim/resume   /sim/speed {speed}   GET /sim/status
  POST /whatif {weights, drivers_outbound, truck_capacity, days}  -> job;  GET /whatif/{job}
  GET  /3d/manifest, /3d/snapshot, static /3d/data/*
WS   /live                         positions, slot status, alerts, trucks (batched every 250 ms)
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from fastapi import Body, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from engines import kpis as K
from engines import loading as LD
from engines import manual as MAN
from engines import pick as P
from engines import routing as R
from engines.baseline import Baseline, Optimised
from engines.state import V_NAMES, V_PARKED
from sim.simulate import Sim
from tracking.ingest import TrackingService
from tracking.sources import default_sources
from twin import db
from twin.db import vin_valid
from twin.geo import DATA, ENU, ROOT, config, geom_to_ll, ll_to_utm
from twin.yard_model import load as load_yard

app = FastAPI(title="Digital Twin of RNAIPL OBL Yard")
app.add_middleware(GZipMiddleware, minimum_size=2000)
ERROR_LOG = DATA / "logs" / "errors.log"


def log_error(where: str, e: BaseException) -> str:
    """Write the full traceback to data/logs/errors.log and the console; return a one-line reason for the user."""
    import traceback
    tb = traceback.extract_tb(e.__traceback__)
    own = [f for f in tb if "site-packages" not in f.filename and "<frozen" not in f.filename]
    at = own[-1] if own else (tb[-1] if tb else None)
    loc = f" ({Path(at.filename).parent.name}/{Path(at.filename).name}:{at.lineno})" if at else ""
    reason = f"{type(e).__name__}: {e}{loc}"
    if isinstance(e, ModuleNotFoundError):
        reason += f". Install it: python -m pip install {e.name}   (or: python -m pip install -r requirements.txt)"
    try:
        ERROR_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(ERROR_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"\n=== {datetime.now().isoformat(timespec='seconds')} {where}\n{''.join(traceback.format_exception(e))}")
    except OSError:
        pass
    print(f"[error] {where}: {reason}", flush=True)
    return reason


@app.exception_handler(Exception)
async def _unexpected(request, e: Exception):
    """No bare "500 Internal Server Error": the page shows what failed and where (full trace in data/logs/errors.log)."""
    reason = log_error(f"{request.method} {request.url.path}", e)
    return JSONResponse(status_code=500, content=dict(detail=f"{reason}  [full trace: data/logs/errors.log]"))
from ops.api import router as ops_router  # noqa: E402
app.include_router(ops_router)


@app.middleware("http")
async def no_stale_app_files(request, call_next):
    """App code and scene data revalidate on every load, so an edit is never hidden by the browser cache."""
    resp = await call_next(request)
    p = request.url.path
    if p == "/" or p.startswith(("/ui/", "/3d/app", "/3d/data/")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


class Live:
    """Holds the yard, the (optionally running) simulation, and the tracking service."""

    def __init__(self):
        self.yard = load_yard()
        self.con = db.reset()
        db.load_slots(self.con, self.yard)
        self.enu = ENU.default()
        self.lock = threading.RLock()
        self.thread = None
        self.stop = threading.Event()
        self.paused = False
        self.speed = float(config()["sim"]["accel"])
        self.sim: Sim | None = None
        self.tracking: TrackingService | None = None
        self.sources = None
        self.clients: set = set()
        self.loop = None
        self.jobs: dict = {}
        self.policy_name = "optimised"
        self.mode = (config().get("ops") or {}).get("mode", "demo")   # demo: synthetic traffic; live: API / sensors only
        self.ops = None
        self.pcon = None
        self.new_sim()

    # ------------------------------------------------------------ simulation
    def new_sim(self, policy: str = "optimised", sources: list[str] | None = None, days: int | None = None):
        self.policy_name = policy
        pol = Optimised() if policy == "optimised" else Baseline(config()["seed"], nearest=policy == "baseline_nearest")
        self.tracking = TrackingService(self.yard, self.con, self.enu)
        self.tracking.subscribe(self._fanout)
        self.sources = default_sources(self.yard, sources or ["SCAN", "UWB", "RFID", "CAMERA"])
        self.sim = Sim(pol, yard=self.yard, days=days or config()["sim"]["days"], emit=self.on_sim_event, paced=True,
                       realtime=self.speed)
        self.sim.seed_stock()
        self.bootstrap_tracking()
        self.started = False
        from ops.runtime import attach                 # operations layer: overlay, ledger, drivers, trucks
        attach(self)

    def bootstrap_tracking(self):
        st, tr, y = self.sim.st, self.tracking, self.yard
        tr.clock_ts = self.sim.iso(0)
        for v in range(st.n_vehicles):
            if st.v_status[v] != V_PARKED:
                continue
            s = int(st.v_slot[v])
            vin = st.vin[v]
            tr.vehicles[vin] = dict(vin=vin, status="PARKED", slot_id=y.slot_ids[s], planned_slot=y.slot_ids[s],
                                    lon=float(y.slot_ll[s, 0]), lat=float(y.slot_ll[s, 1]), heading=float(y.slot_heading[s]),
                                    moving=False, t_last=0.0, in_slot_reads=0, in_slot=None, kind="car",
                                    model=st.v_model[v], variant=st.v_variant[v], colour=st.v_colour[v],
                                    body_type=st.v_body[v], entry_ts=self.sim.iso(st.v_entry[v]), t_entry=float(st.v_entry[v]),
                                    history=__import__("collections").deque(maxlen=50))
            tr.slot_status[s] = "OCCUPIED"
            tr.slot_vin[s] = vin
        # cars already past the ageing threshold at start: one summary alert, not one per car
        lim = config()["alerts"]["ageing_days"] * 86400
        old = [v for v in tr.vehicles.values() if v.get("t_entry") is not None and -v["t_entry"] > lim]
        for v in old:
            v["age_alerted"] = True
        if old:
            tr._alert(dict(type="AGEING", severity="low",
                           text=f"{len(old)} cars already older than {config()['alerts']['ageing_days']} days at start"))
        # persist initial vehicles
        from twin.db import roof_colour
        rows = [(st.vin[v], st.v_model[v], st.v_variant[v], st.v_colour[v], st.v_body[v], None, self.sim.iso(st.v_entry[v]),
                 V_NAMES[int(st.v_status[v])], y.slot_ids[int(st.v_slot[v])] if st.v_slot[v] >= 0 else None,
                 roof_colour(st.v_model[v], st.v_colour[v]))
                for v in range(st.n_vehicles)]
        self.con.execute("BEGIN")
        self.con.execute("DELETE FROM vehicles")
        self.con.executemany("INSERT OR REPLACE INTO vehicles VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
        self.con.execute("UPDATE slots SET status = CASE WHEN status='BLOCKED' THEN 'BLOCKED' ELSE 'FREE' END")
        self.con.executemany("UPDATE slots SET status='OCCUPIED' WHERE slot_id=?",
                             [(y.slot_ids[int(st.v_slot[v])],) for v in range(st.n_vehicles) if st.v_status[v] == V_PARKED])
        self.con.execute("COMMIT")

    def on_sim_event(self, e: dict):
        if self.ops is not None:
            self.ops.on_event(e)
        for src in self.sources:
            for o in src.observe(e):
                self.tracking.ingest(o)

    def start(self, speed: float | None = None):
        if speed:
            self.speed = float(speed)
        if self.thread and self.thread.is_alive():
            self.paused = False
            return
        if not self.started and self.mode != "demo":
            self.started = True                  # live operations: no synthetic arrivals or trucks
        if not self.started:
            s = self.sim
            for r in s.arrivals:
                if s.sec(r["vds_entry_ts"]) < s.end:
                    s.env.process(s.car(r))
            for r in s.truck_rows:
                if s.sec(r["truck_in_ts"]) < s.end:
                    s.env.process(s.truck(r))
            s.env.process(s.snapshots())
            self.started = True
        if getattr(self.sim, "_heartbeat_env", None) is not self.sim.env:   # the clock runs even with nothing scheduled
            self.sim.env.process(_heartbeat(self.sim.env))                  # (live mode), so the loop never ends
            self.sim._heartbeat_env = self.sim.env
        self.stop.clear()
        self.paused = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        env = self.sim.env
        anchor_wall, anchor_sim = time.time(), env.now
        last_tick = last_flush = time.time()
        while not self.stop.is_set():
            if self.paused:
                time.sleep(0.1)
                anchor_wall, anchor_sim = time.time(), env.now
                continue
            target = anchor_sim + (time.time() - anchor_wall) * self.speed
            n = 0
            with self.lock:
                while env.peek() <= target and n < 20000:
                    try:
                        env.step()
                    except Exception as e:  # noqa: BLE001  one failing process (a truck, a car) must not stop the twin
                        log_error("simulation step", e)
                    n += 1
                if env.peek() == float("inf"):
                    break
            if n >= 20000:                    # cannot keep up: re-anchor instead of spiralling
                anchor_wall, anchor_sim = time.time(), env.now
            now = time.time()
            if now - last_tick > 1.0:
                self.tracking.tick(self.sim.st.occupancy())
                if self.ops is not None:
                    try:
                        with self.lock:
                            self.ops.tick()
                    except Exception as e:  # noqa: BLE001
                        print("[ops] tick failed:", repr(e))
                last_tick = now
            if now - last_flush > 2.0:
                try:
                    self.tracking.flush()
                except Exception:
                    pass
                last_flush = now
            time.sleep(0.03)

    def set_speed(self, speed: float):
        self.speed = max(0.1, min(float(speed), 600.0))

    # ------------------------------------------------------------ websocket fan-out
    def _fanout(self, msg: dict):
        if not self.clients or self.loop is None:
            return
        for q in list(self.clients):
            self.loop.call_soon_threadsafe(_put, q, msg)


def _heartbeat(env):
    while True:
        yield env.timeout(5.0)


def _put(q: asyncio.Queue, msg):
    if q.qsize() < 50000:
        q.put_nowait(msg)


LIVE: Live | None = None


def live() -> Live:
    global LIVE
    if LIVE is None:
        LIVE = Live()
    return LIVE


@app.on_event("startup")
async def _startup():
    lv = live()
    lv.loop = asyncio.get_running_loop()
    if config().get("api", {}).get("autostart", True):
        lv.start()


# ============================================================================ static / pages
WEB3D = ROOT / "web3d"
(DATA / "3d").mkdir(parents=True, exist_ok=True)
UI = ROOT / "ui"                       # the one page: dashboard + map + 3D + every manual control
app.mount("/ui", StaticFiles(directory=UI), name="ui")
app.mount("/3d/app", StaticFiles(directory=WEB3D, html=True), name="web3d")
app.mount("/3d/data", StaticFiles(directory=DATA / "3d"), name="data3d")
app.mount("/ops/vendor", StaticFiles(directory=ROOT / "annotator" / "vendor"), name="ops_vendor")


@app.get("/")
def index():
    return FileResponse(UI / "index.html")


@app.get("/3d")
def index3d():
    return RedirectResponse("/?view=3d")


@app.get("/tiles/{z}/{x}/{y}.jpg")
def tile(z: int, x: int, y: int):
    from site_survey import tiles as T
    p = T.fetch_tile(z, x, y, 0.0)
    if p is None:
        return Response(status_code=404)
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "max-age=604800"})


# ============================================================================ yard geometry
_static_cache: dict = {}


@app.get("/yard/static")
def yard_static():
    if "static" not in _static_cache:
        fc = json.loads((DATA / "yard_annotations.geojson").read_text())
        # truck_staging guesses from the imagery inspection were rejected by the user ("nothing in shed")
        keep = [f for f in fc["features"] if f["properties"]["kind"] not in ("slot", "truck_staging", "lane")]
        # lanes as the router uses them: the parts that ran through parking slots are cut out
        # (twin/graph.py clip_lanes), so the map never shows a road over parked cars
        from shapely.geometry import mapping, shape
        from twin.geo import geom_to_utm
        from twin.graph import clip_lanes
        y = live().yard
        raw = [dict(geom=geom_to_utm(shape(f["geometry"])), f=f) for f in fc["features"] if f["properties"]["kind"] == "lane"]
        tol = config().get("graph", {}).get("slot_tol_m", 1.0)
        kept, _ = clip_lanes(raw, list(y.slot_polys), tol) if tol is not None else (raw, 0.0)
        for ln in kept:
            g = ln["geom"] if not ln.get("clipped") else geom_to_ll(ln["geom"])
            props = dict(ln["f"]["properties"], **({"clipped": True} if ln.get("clipped") else {}))
            keep.append(dict(type="Feature", properties=props, geometry=ln["f"]["geometry"] if not ln.get("clipped") else mapping(g)))
        _static_cache["static"] = dict(type="FeatureCollection", features=keep)
    return _static_cache["static"]


@app.get("/yard/slots")
def yard_slots():
    if "slots" not in _static_cache:
        y = live().yard
        out = []
        for i, sid in enumerate(y.slot_ids):
            g = geom_to_ll(y.slot_polys[i])
            out.append([sid, str(y.slot_zone[i]), str(y.slot_type[i]), str(y.slot_status_conf[i]),
                        [[round(a, 7), round(b, 7)] for a, b in list(g.exterior.coords)[:4]],
                        round(float(y.dist_to_obl_m[i]), 1) if np.isfinite(y.dist_to_obl_m[i]) else None])
        _static_cache["slots"] = dict(fields=["id", "zone", "type", "conf", "ring", "dist_obl_m"], slots=out,
                                      center=[config()["site"]["seed_lat"], config()["site"]["seed_lon"]])
    return _static_cache["slots"]


# ============================================================================ engines
@app.post("/vin/arrive")
def vin_arrive(body: dict = Body(...)):
    lv = live()
    vin = str(body.get("vin", "")).upper()
    if not vin_valid(vin):
        raise HTTPException(400, f"invalid VIN {vin!r}: 17 chars, no I/O/Q, check digit at position 9")
    for k in ("model", "variant", "colour"):
        if not body.get(k):
            raise HTTPException(400, f"missing {k}")
    # only combinations offered in data/colours.csv; colour is a paint name, "<name> dual-tone", or name + tone
    from twin.catalog import load as load_catalog
    cat = load_catalog()
    paint = body["colour"] + (" dual-tone" if body.get("tone") == "dual" and not body["colour"].endswith(" dual-tone") else "")
    chk = cat.check_paint(body["model"], body["variant"], paint)
    if not chk.ok:
        raise HTTPException(422, chk.reason)
    body = dict(body, colour=paint)
    sc = cat.slot_class(body["model"])
    if body.get("body_type") and body["body_type"].upper() != sc:
        raise HTTPException(400, f"{body['model']} uses slot class {sc} (from its length), not {body['body_type']}")
    body["body_type"] = sc
    if vin in lv.sim.st.vidx:
        raise HTTPException(409, f"{vin} already in the yard")
    s = lv.sim
    with lv.lock:
        r = dict(vin=vin, model=body["model"], variant=body["variant"], colour=body["colour"],
                 body_type=body["body_type"].upper(), vds_entry_ts=s.iso(s.env.now))
        t0 = time.perf_counter()
        v, a, ms = s.admit(r)
        if a is None:
            raise HTTPException(409, f"no free slot for {r['body_type']} (or a larger type)")
        s.env.process(s.drive_and_park(r, v, a.slot))
        dt = (time.perf_counter() - t0) * 1000
    return dict(vin=vin, slot_id=a.slot_id, slot_type=a.slot_type, fallback=a.fallback, overflow=a.overflow,
                overflow_zones=a.overflow_zones, score=a.score, terms=a.terms, alloc_ms=round(ms, 2), total_ms=round(dt, 2),
                slot_lonlat=[float(x) for x in s.yard.slot_ll[a.slot]])


@app.post("/events")
def post_event(e: dict = Body(...)):
    for k in ("ts", "source", "event_type"):
        if k not in e:
            raise HTTPException(400, f"missing {k}")
    if e["source"] not in ("SCAN", "RFID", "UWB", "GPS", "CAMERA", "SIM"):
        raise HTTPException(400, "bad source")
    live().tracking.ingest(e)
    return dict(ok=True)


@app.get("/slots")
def slots(type: str | None = None, status: str | None = None, limit: int = 20000):
    lv = live()
    y, tr = lv.yard, lv.tracking
    out = []
    for i, sid in enumerate(y.slot_ids):
        if type and y.slot_type[i] != type.upper():
            continue
        if status and tr.slot_status[i] != status.upper():
            continue
        out.append(dict(slot_id=sid, zone_id=str(y.slot_zone[i]), slot_type=str(y.slot_type[i]), status=tr.slot_status[i],
                        confidence_status=str(y.slot_status_conf[i]), vin=tr.slot_vin[i],
                        lat=float(y.slot_ll[i, 1]), lon=float(y.slot_ll[i, 0]),
                        dist_to_obl_m=round(float(y.dist_to_obl_m[i]), 1) if np.isfinite(y.dist_to_obl_m[i]) else None))
        if len(out) >= limit:
            break
    return dict(count=len(out), summary=tr.slots_summary(), slots=out)


@app.get("/vin/{vin}")
def get_vin(vin: str):
    lv = live()
    vin = vin.upper()
    v = lv.tracking.vehicles.get(vin)
    if v is None:
        raise HTTPException(404, f"{vin} not known")
    st = lv.sim.st
    i = st.vidx.get(vin)
    age_d = (lv.sim.env.now - st.v_entry[i]) / 86400 if i is not None else None
    with db.LOCK:
        rows = lv.con.execute("SELECT ts, source, event_type, slot_id FROM events WHERE vin=? ORDER BY event_id DESC LIMIT 50",
                              (vin,)).fetchall()
    hist = [dict(r) for r in rows] or list(v.get("history", []))
    return dict(vin=vin, status=v["status"], slot_id=v.get("slot_id"), planned_slot=v.get("planned_slot"),
                model=v.get("model"), variant=v.get("variant"), colour=v.get("colour"), body_type=v.get("body_type"),
                roof_colour=db.roof_colour(v.get("model") or "", v.get("colour") or ""),
                vds_entry_ts=v.get("entry_ts"), age_days=round(age_d, 2) if age_d is not None else None,
                lon=v.get("lon"), lat=v.get("lat"), truck_id=v.get("truck_id"), history=hist)


@app.get("/slot/{slot_id}")
def get_slot(slot_id: str):
    lv = live()
    i = lv.yard.slot_index().get(slot_id)
    if i is None:
        raise HTTPException(404)
    y, tr = lv.yard, lv.tracking
    return dict(slot_id=slot_id, zone_id=str(y.slot_zone[i]), slot_type=str(y.slot_type[i]), status=tr.slot_status[i],
                vin=tr.slot_vin[i], confidence_status=str(y.slot_status_conf[i]),
                dist_to_obl_m=round(float(y.dist_to_obl_m[i]), 1), blocked_by=[y.slot_ids[j] for j in y.blockers[i]],
                last_occupants=list(tr.slot_history.get(slot_id, [])))


@app.post("/truck/checkin")
def truck_checkin(body: dict = Body(...)):
    lv = live()
    s = lv.sim
    lines = body.get("lines") or []
    if not lines:
        raise HTTPException(400, "lines required")
    for k, ln in enumerate(lines):
        ln.setdefault("line_no", k + 1)
        ln.setdefault("load_seq", 1)
        ln["qty"] = int(ln["qty"])
    tid = body.get("truck_id") or f"API{uuid.uuid4().hex[:6].upper()}"
    cap = int(body.get("capacity", sum(l["qty"] for l in lines)))
    c = s.c
    with lv.lock:
        free = [b for b, n in s.free_pos.items() if n > 0] or list(s.yard.bays)
        n_dr = max(1, min(c["max_drivers_per_truck"], sum(l["qty"] for l in lines)))
        bay, picks = s.policy.choose_bay(s.st, lines, free, n_dr, c)
        plan = s.policy.routes(s.st, picks, s.yard.bay_index(bay), n_dr, c)
        routes = R.route_output(s.st, ("obl_bay", bay), plan)
        to_bay = s.yard.truck_gate_to_bay_m.get(bay, 300) / (c["truck_speed_kmh"] / 3.6)
        back = s.yard.bay_to_truck_gate_m.get(bay, 300) / (c["truck_speed_kmh"] / 3.6)
        pred = to_bay + plan["pred_bay_to_out_s"] + back
        if body.get("simulate", True) and lv.started:
            # hand the truck to the running simulation (it re-plans with the stock at that moment)
            row = dict(truck_id=tid, carrier=body.get("carrier", "API"), capacity=cap, truck_in_ts=s.iso(s.env.now))
            s.orders[tid] = lines
            s.env.process(s.truck(row))
        else:
            for pl in picks:
                for v in pl.vins:
                    s.st.v_reserved_for[v] = tid
    pick_list = [dict(line_no=pl.line_no, model=pl.model, variant=pl.variant, colour=pl.colour, qty=pl.qty, load_seq=pl.load_seq,
                      vins=[dict(vin=s.st.vin[v], slot_id=s.yard.slot_ids[int(s.st.v_slot[v])],
                                 vds_entry_ts=s.iso(s.st.v_entry[v])) for v in pl.vins],
                      shortage=pl.shortage, suggestions=pl.suggestions) for pl in picks]
    return dict(truck_id=tid, bay=bay, drivers=n_dr, pick_list=pick_list, routes=routes,
                predicted_tat_min=round(pred / 60, 1),
                predicted_split_min=dict(to_bay=round(to_bay / 60, 1), picking=round(plan["makespan_s"] / 60, 1),
                                         loading_end=round(plan["load_end_s"] / 60, 1), exit=round((c["truck_checkout_s"] + back) / 60, 1)),
                pickup_distance_m=round(plan["distance_m"], 1))


@app.post("/truck/{truck_id}/checkout")
def truck_checkout(truck_id: str):
    lv = live()
    t = lv.tracking.trucks.get(truck_id)
    st = lv.sim.st
    released = 0
    with lv.lock:
        for v, tid in list(st.v_reserved_for.items()):
            if tid == truck_id:
                if st.v_status[v] == V_PARKED:
                    st.unpark(v)
                st.v_status[v] = 5
                st.v_reserved_for.pop(v)
                released += 1
    return dict(truck_id=truck_id, status=(t or {}).get("status", "OUT"), shipped=released, tat_s=(t or {}).get("tat_s"))


# ------------------------------------------------------------ manual truck loading (user-entered VINs)
def _ml_limits():
    m = config().get("manual_loading", {})
    return int(m.get("trucks", 0)), int(m.get("cars_per_truck", 0))


def _ml_opts():
    m = config().get("manual_loading", {})
    return dict(auto_substitute=bool(m.get("auto_substitute", True)),
                fifo_window_h=float(m.get("fifo_window_h", LD.FIFO_WINDOW_H)))


@app.get("/loading")
def loading_page():
    return RedirectResponse("/#trucks")


@app.get("/vins/parked")
def vins_parked(q: str = "", model: str | None = None, limit: int = 30):
    """Parked, unpromised VINs (for typing help): VIN, model, variant, colour, slot, days in yard."""
    lv = live()
    st = lv.sim.st
    q = q.strip().upper()
    spec = MAN.spec_of(st)
    now = lv.sim.env.now
    out = []
    with lv.lock:
        for vin, v in st.vidx.items():
            if st.v_status[v] != V_PARKED or v in st.v_reserved_for or (q and q not in vin):
                continue
            m, var, col = spec(v)
            if model and m != model:
                continue
            out.append(dict(vin=vin, model=m, variant=var, colour=col, slot_id=st.yard.slot_ids[int(st.v_slot[v])],
                            days_in_yard=round((now - float(st.v_entry[v])) / 86400, 1)))
            if len(out) >= limit:
                break
    return out


@app.get("/loading/vin/{vin}")
def loading_vin(vin: str):
    lv = live()
    with lv.lock:
        return MAN.describe(lv.sim.st, vin, lv.sim.env.now, lv.tracking.vehicles) | {"vidx": None}


@app.get("/loading/example")
def loading_example():
    """A ready-made 7 x 7 example: the oldest parked cars, grouped by model."""
    lv = live()
    st = lv.sim.st
    nt, nc = _ml_limits()
    nt, nc = nt or 7, nc or 7                            # example size when no limit is set
    spec = MAN.spec_of(st)
    with lv.lock:
        cand = sorted((float(st.v_entry[v]), vin, v) for vin, v in st.vidx.items()
                      if st.v_status[v] == V_PARKED and v not in st.v_reserved_for)
    by_model: dict = {}
    for c in cand:                                       # oldest first within each model
        by_model.setdefault(spec(c[2])[0], []).append(c[1])
    models = sorted(by_model)
    mix, k = [], 0
    while len(mix) < nt * nc and any(by_model.values()):   # round-robin over models
        q = by_model[models[k % len(models)]]
        if q:
            mix.append(q.pop(0))
        k += 1
    return [dict(truck_id=f"T{k + 1}", vins=mix[k * nc:(k + 1) * nc]) for k in range(nt)]


@app.post("/loading/plan")
def loading_plan(body: dict = Body(...)):
    lv = live()
    nt, nc = _ml_limits()
    try:
        with lv.lock:
            return MAN.plan(lv.sim.st, body.get("trucks") or [], lv.sim.c, lv.sim.env.now,
                            lv.tracking.vehicles, nt, nc, **_ml_opts()) | {"limits": dict(trucks=nt, cars_per_truck=nc)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/loading/dispatch")
def loading_dispatch(body: dict = Body(...)):
    """Plan, promise the VINs to their trucks and send the trucks into the running twin."""
    lv = live()
    s = lv.sim
    nt, nc = _ml_limits()
    try:
        with lv.lock:
            res = MAN.plan(s.st, body.get("trucks") or [], s.c, s.env.now, lv.tracking.vehicles, nt, nc, **_ml_opts())
            sent = []
            for t in res["trucks"]:
                good = [c["vin"] for c in sorted((c for c in t["cars"] if c["ok"]), key=lambda c: c["load_seq"])]
                if not good:
                    continue
                tid = f"{t['truck_id']}-{uuid.uuid4().hex[:4].upper()}" if t["truck_id"] in lv.tracking.trucks else t["truck_id"]
                vidx = [s.st.vidx[v] for v in good]
                for v in vidx:
                    s.st.v_reserved_for[v] = tid
                if lv.started:
                    s.fixed[tid] = vidx
                    s.orders[tid] = []
                    s.env.process(s.truck(dict(truck_id=tid, carrier="manual", capacity=nc, truck_in_ts=s.iso(s.env.now))))
                sent.append(tid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return res | {"dispatched": sent, "live": bool(lv.started)}


@app.post("/loading/defect")
def loading_defect(body: dict = Body(...)):
    """Report a defect on a VIN: the car is held (never picked) and, if it was promised to a truck, the best
    free car of the same model+variant+colour (oldest production, nearest to that truck's bay) takes its place.
    Body: {"vin": "...", "defect": "scratch on rear door"}."""
    lv = live()
    s = lv.sim
    vin = (body.get("vin") or "").strip().upper()
    defect = (body.get("defect") or "").strip() or "defect reported"
    with lv.lock:
        v = s.st.vidx.get(vin)
        if v is None:
            raise HTTPException(404, f"VIN {vin} not in the yard")
        if v in s.st.v_defect:
            raise HTTPException(409, f"VIN {vin} is already reported defective")
        tid = s.st.v_reserved_for.get(v)
        bay = None
        res = LD.report_defect(s.st, vin, defect, s.env.now, bay, **{"window_h": _ml_opts()["fifo_window_h"]})
        rep = res.get("replacement")
        # a dispatched truck that has not started picking yet gets the replacement in its fixed VIN list
        if tid and tid in s.fixed:
            lst = s.fixed[tid]
            if v in lst:
                if s.st.v_status[v] == V_PARKED and rep:
                    lst[lst.index(v)] = rep["vidx"]
                    res["truck_list_updated"] = True
                else:
                    res["truck_list_updated"] = False
                    res["note"] = "car already picked: unload it at the bay; the replacement is promised to the truck"
        if rep:
            rep.pop("vidx", None)
        s.emit("DEFECT", vin=vin, xy=None, defect=defect, truck_id=tid,
               replacement=(rep or {}).get("vin"))
    return res


@app.post("/loading/defect/clear")
def loading_defect_clear(body: dict = Body(...)):
    lv = live()
    with lv.lock:
        try:
            return LD.clear_defect(lv.sim.st, body.get("vin") or "")
        except KeyError as e:
            raise HTTPException(404, str(e))


@app.get("/loading/defects")
def loading_defects():
    lv = live()
    st = lv.sim.st
    spec = MAN.spec_of(st)
    with lv.lock:
        return [dict(vin=st.vin[v], model=spec(v)[0], variant=spec(v)[1], colour=spec(v)[2],
                     slot_id=st.yard.slot_ids[int(st.v_slot[v])] if st.v_slot[v] >= 0 else None,
                     **{k: d[k] for k in ("defect", "truck_id")}, reported=lv.sim.iso(d["reported_ts"]))
                for v, d in st.v_defect.items()]


@app.get("/kpis")
def get_kpis(from_: str | None = Query(None, alias="from"), to: str | None = None):
    lv = live()
    s = lv.sim
    f = s.sec(from_) if from_ else None
    t = s.sec(to) if to else None
    k = K.compute(s.rec, f, t)
    k["sim_time"] = s.iso(s.env.now)
    k["occupancy_now"] = s.st.occupancy()
    k["effective_capacity"] = config().get("capacity", {}).get("effective")
    k["days_to_full"] = config().get("capacity", {}).get("days_to_full")
    return k


@app.get("/events")
def get_events(from_: str | None = Query(None, alias="from"), to: str | None = None, limit: int = 100000,
               types: str | None = None):
    lv = live()
    lv.tracking.flush()
    q = "SELECT ts, source, vin, slot_id, lat, lon, event_type, payload_json FROM events WHERE 1=1"
    args = []
    if from_:
        q += " AND ts >= ?"
        args.append(from_)
    if to:
        q += " AND ts <= ?"
        args.append(to)
    if types:
        tl = types.split(",")
        q += f" AND event_type IN ({','.join('?' * len(tl))})"
        args += tl
    q += " ORDER BY event_id LIMIT ?"
    args.append(limit)
    with db.LOCK:
        rows = lv.con.execute(q, args).fetchall()
    enu = lv.enu
    out = []
    for r in rows:
        d = dict(r)
        if d["lon"] is not None:
            x, y, _ = enu.forward(d["lon"], d["lat"])
            d["x"], d["y"] = round(float(x), 2), round(float(y), 2)
        out.append(d)
    return dict(count=len(out), events=out)


@app.get("/state")
def state():
    lv = live()
    tr = lv.tracking
    with tr.lock:
        veh = []
        for v in tr.vehicles.values():
            if v["status"] in ("LOADED", "SHIPPED") or v.get("lon") is None:
                continue
            x, y, _ = lv.enu.forward(v["lon"], v["lat"])
            veh.append([v["vin"], round(v["lon"], 7), round(v["lat"], 7), round(float(x), 2), round(float(y), 2),
                        round(float(v.get("heading") or 0), 1), v["status"], v.get("body_type"), v.get("colour"),
                        v.get("slot_id"), v.get("t_entry"), v.get("model"), v.get("roof_colour"), v.get("variant")])
        trucks = [{k: v for k, v in t.items() if k not in ("expected", "loaded_vins")} for t in tr.trucks.values()]
        return dict(sim_time=tr.clock_ts or lv.sim.iso(lv.sim.env.now), t=lv.sim.env.now, speed=lv.speed, paused=lv.paused,
                    policy=lv.policy_name,
                    vehicle_fields=["vin", "lon", "lat", "x", "y", "h", "status", "body", "colour", "slot", "t_entry", "model", "roof", "variant"],
                    vehicles=veh, slot_status="".join(s[0] for s in tr.slot_status), slot_vin=list(tr.slot_vin),
                    trucks=trucks, alerts=list(tr.alerts)[:100], summary=tr.slots_summary(), counts=tr.counts)


# ============================================================================ simulation control
@app.post("/sim/start")
def sim_start(body: dict = Body(default={})):
    lv = live()
    if body.get("restart") or body.get("policy") and body.get("policy") != lv.policy_name:
        lv.stop.set()
        if lv.thread:
            lv.thread.join(timeout=5)
        lv.new_sim(body.get("policy", "optimised"), body.get("sources"))
    lv.start(body.get("speed"))
    return sim_status()


@app.post("/sim/pause")
def sim_pause():
    live().paused = True
    return sim_status()


@app.post("/sim/resume")
def sim_resume():
    live().paused = False
    return sim_status()


@app.post("/sim/speed")
def sim_speed(body: dict = Body(...)):
    live().set_speed(body["speed"])
    return sim_status()


@app.get("/sim/status")
def sim_status():
    lv = live()
    return dict(running=bool(lv.thread and lv.thread.is_alive()), paused=lv.paused, speed=lv.speed,
                sim_time=lv.sim.iso(lv.sim.env.now), policy=lv.policy_name,
                sources=[s.name for s in lv.sources], events=lv.tracking.counts)


# ============================================================================ what-if
def _whatif_job(jid: str, body: dict):
    lv = live()
    job = lv.jobs[jid]
    try:
        days = int(body.get("days", 1))
        w = dict(config()["allocation"])
        w.update(body.get("weights") or {})
        ov = {}
        if body.get("drivers_outbound"):
            ov["drivers_outbound"] = int(body["drivers_outbound"])
        if body.get("drivers_inbound"):
            ov["drivers_inbound"] = int(body["drivers_inbound"])
        if body.get("truck_capacity"):
            ov["truck_capacity_override"] = int(body["truck_capacity"])
        job["status"] = "running A (current settings)"
        a = Sim(Optimised(), yard=lv.yard, days=days).run()
        job["status"] = "running B (what-if)"
        b = Sim(Optimised(weights=w), yard=lv.yard, days=days, overrides=ov).run()
        snap = lambda rec_sim: None  # noqa: E731
        job.update(status="done", a=a["kpis"], b=b["kpis"], rows=K.compare(b["kpis"], a["kpis"]),
                   labels=dict(optimised="what-if", baseline="current"), params=dict(weights=w, overrides=ov, days=days))
    except Exception as e:  # pragma: no cover
        job.update(status="error", error=repr(e))


@app.post("/whatif")
def whatif(body: dict = Body(default={})):
    lv = live()
    jid = uuid.uuid4().hex[:8]
    lv.jobs[jid] = dict(id=jid, status="queued", started=time.time(), body=body)
    threading.Thread(target=_whatif_job, args=(jid, body), daemon=True).start()
    return dict(job=jid)


@app.get("/whatif/{jid}")
def whatif_get(jid: str):
    j = live().jobs.get(jid)
    if not j:
        raise HTTPException(404)
    return j


# ============================================================================ vehicle catalogue
@app.get("/catalog")
def catalog():
    """Models, variants, colours and availability rules from data/*.csv (read-only)."""
    from twin.catalog import load
    return load().to_dict()


@app.get("/catalog/check")
def catalog_check(model: str, variant: str, colour: str, tone: str = "single"):
    from twin.catalog import load
    c = load().check(model, variant, colour, tone)
    return dict(ok=c.ok, reason=c.reason, flags=list(c.flags))


# ============================================================================ routing (Phase 5)
def _node_key(y, k: str):
    """slot:<id> | gate:G1 | entry | exit | bay:B1 | enu:<e>,<n> (nearest lane node)."""
    G = y.graph.G
    if k.startswith("slot:"):
        return ("slot", k[5:]), float(y.slot_heading[y.slot_index()[k[5:]]])
    if k in ("entry", "gate:G1"):
        return y.entry, None
    if k in ("exit", "gate:G2"):
        return ("exit_gate", "G2"), None
    if k.startswith("bay:"):
        return ("obl_bay", k[4:]), None
    if k.startswith("enu:"):
        e, n = (float(v) for v in k[4:].split(","))
        lon, lat = live().enu.inverse(e, n)[:2]
        from twin.geo import ll_to_utm
        x, yy = ll_to_utm(float(lon), float(lat))
        lane = [q for q in G.nodes if G.nodes[q].get("kind") == "lane"]
        return min(lane, key=lambda q: (q[0] - x) ** 2 + (q[1] - yy) ** 2), None
    raise HTTPException(400, f"unknown place {k!r}: use slot:<id>, entry, exit, bay:B1..B3 or enu:<e>,<n>")


_ALLOWED = {}


def _allowed(y, one_way: bool):
    if not one_way or y.graph.report.get("one_way"):     # graph already carries the one-way plan
        return None
    if "a" not in _ALLOWED:
        from twin.oneway import allowed_edges
        _ALLOWED["a"] = allowed_edges(y.graph.G)
    return _ALLOWED["a"]


def _moving_xy(L) -> list:
    """UTM positions of the cars moving in the yard now (live traffic for the time estimate)."""
    tr = getattr(L, "tracking", None)
    if tr is None:
        return []
    with tr.lock:
        vs = [(v["lon"], v["lat"]) for v in tr.vehicles.values() if v.get("moving") and v.get("lon") is not None]
    return [tuple(float(q) for q in ll_to_utm(lon, lat)) for lon, lat in vs]


def _sim_now(L) -> str | None:
    try:
        return L.sim.iso(L.sim.env.now) if L.sim is not None else None
    except Exception:
        return None


@app.get("/route")
def route(from_: str = Query(..., alias="from"), to: str = Query(...), model: str | None = None,
          one_way: bool | None = None, every: int = 1, estimate: bool = True):
    """Shortest driveable trajectory (twin/drive.py): A* on heading states + smoothing + speed profile; with
    estimate (twin/eta.py): validated distance, predicted time to reach (P10 / P50 / P90) and arrival time."""
    from twin import drive
    y = live().yard
    a, h0 = _node_key(y, from_)
    b, _ = _node_key(y, to)
    if model is not None and model not in __import__("twin.catalog", fromlist=["load"]).load().models:
        raise HTTPException(422, f"{model} not in data/models.csv")
    ow = config().get("drive", {}).get("use_one_way_proposal", False) if one_way is None else one_way
    try:
        tr = drive.plan(y.graph.G, a, b, model=model, start_heading=h0, allowed=_allowed(y, ow))
    except ValueError as e:
        raise HTTPException(404, str(e))
    out = dict(tr.to_dict(every=max(1, every)), one_way_proposal=bool(ow or y.graph.report.get("one_way")), frm=from_, to=to)
    if estimate:
        from twin import eta
        L = live()
        out["estimate"] = eta.estimate(y, y.graph.G, tr, a, b, model=model, allowed=_allowed(y, ow),
                                       moving_xy=_moving_xy(L), now_iso=_sim_now(L))
    return out


@app.get("/route/demo")
def route_demo(n: int = 6, seed: int = 0, one_way: bool = False):
    """n cars from random occupied-or-free slots to the OBL bays at once, with reservations (wait shown)."""
    import random
    from twin import drive
    from twin.catalog import load
    y = live().yard
    rnd = random.Random(seed)
    models = list(load().models)
    ids = [i for i, ok in enumerate(y.reachable) if ok]
    R = drive.Reservations(config().get("drive", {}).get("clearance_s", 2.0))
    out = []
    for k in range(max(1, min(n, 40))):
        i = rnd.choice(ids)
        m = rnd.choice(models)
        try:
            tr = drive.plan(y.graph.G, ("slot", y.slot_ids[i]), ("obl_bay", rnd.choice(["B1", "B2", "B3"])), model=m,
                            start_heading=float(y.slot_heading[i]), reservations=R, car=k, allowed=_allowed(y, one_way))
        except ValueError:
            continue
        out.append(dict(tr.to_dict(every=2), car=k, slot=y.slot_ids[i]))
    return dict(trips=out)


@app.get("/routing/graph")
def routing_graph():
    """Lane network in local ENU for review: [e0, n0, e1, n1, kind, two_way] per undirected segment."""
    y = live().yard
    G = y.graph.G
    enu = live().enu
    from twin.geo import utm_to_ll
    seen, segs = set(), []
    for u, v, a in G.edges(data=True):
        if a["kind"] == "access":
            continue
        k = frozenset((u, v))
        if k in seen:
            continue
        seen.add(k)
        (x0, y0), (x1, y1) = G.nodes[u]["xy"], G.nodes[v]["xy"]
        segs.append((x0, y0, x1, y1, a["kind"], G.has_edge(v, u)))
    import numpy as np
    A = np.array([s[:4] for s in segs], float)
    lo0, la0 = utm_to_ll(A[:, 0], A[:, 1])
    lo1, la1 = utm_to_ll(A[:, 2], A[:, 3])
    e0, n0, _ = enu.forward(lo0, la0)
    e1, n1, _ = enu.forward(lo1, la1)
    rows = [[round(float(a), 2), round(float(b), 2), round(float(c), 2), round(float(d), 2), s[4], s[5]]
            for a, b, c, d, s in zip(e0, n0, e1, n1, segs)]
    return dict(fields=["e0", "n0", "e1", "n1", "kind", "two_way"], segments=rows, report=y.graph.report)


@app.get("/routing/one_way_proposal")
def one_way_proposal(enu: bool = False):
    """The proposal as GeoJSON, or with enu=1 as [[e, n], ...] polylines + direction for the viewers."""
    p = DATA / "routing" / "one_way_proposal.geojson"
    if not p.exists():
        raise HTTPException(404, "run `python -m twin.oneway` first")
    fc = json.loads(p.read_text())
    if not enu:
        return JSONResponse(fc)
    E = live().enu
    out = []
    for f in fc["features"]:
        c = np.array(f["geometry"]["coordinates"], float)
        e, n, _ = E.forward(c[:, 0], c[:, 1])
        out.append(dict(d=f["properties"]["direction"][0], p=[[round(float(a), 2), round(float(b), 2)] for a, b in zip(e, n)]))
    return dict(properties=fc["properties"], lines=out)


# ============================================================================ 3D
@app.get("/3d/manifest")
def manifest3d():
    p = DATA / "3d" / "manifest.json"
    if not p.exists():
        raise HTTPException(404, "run `python -m recon.build --level L0` first")
    return JSONResponse(json.loads(p.read_text()))


@app.get("/3d/snapshot")
def snapshot3d(source: str = "live"):
    """Every vehicle's local ENU x, y, heading, type and colour. source=live | detections."""
    lv = live()
    if source == "detections":
        p = DATA / "3d" / "snapshot_detections.json"
        if not p.exists():
            raise HTTPException(404, "run recon.build first")
        return JSONResponse(json.loads(p.read_text()))
    st = state()
    return dict(fields=["vin", "x", "y", "h", "status", "body", "colour", "slot", "age_days", "model", "roof", "variant"],
                vehicles=[[v[0], v[3], v[4], v[5], v[6], v[7], v[8], v[9],
                           round((lv.sim.env.now - v[10]) / 86400, 1) if v[10] is not None else None, v[11], v[12], v[13]]
                          for v in st["vehicles"]],
                trucks=st["trucks"], sim_time=st["sim_time"])


# ============================================================================ websocket
@app.websocket("/live")
async def ws_live(ws: WebSocket):
    await ws.accept()
    lv = live()
    q: asyncio.Queue = asyncio.Queue()
    lv.clients.add(q)
    try:
        while True:
            batch = [await q.get()]
            await asyncio.sleep(0.25)
            while not q.empty() and len(batch) < 20000:
                batch.append(q.get_nowait())
            # coalesce positions: keep the latest per vehicle
            pos, rest = {}, []
            for m in batch:
                if m.get("k") == "pos":
                    pos[m["vin"]] = m
                elif m.get("k") == "truck":
                    pos["truck:" + m["truck_id"]] = m
                else:
                    rest.append(m)
            await ws.send_text(json.dumps(dict(t=lv.tracking.clock_ts, speed=lv.speed, msgs=rest + list(pos.values())),
                                          default=str))
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        lv.clients.discard(q)


def main():
    import uvicorn
    import os
    port = int(os.environ.get("PORT") or config().get("api", {}).get("port", 8000))
    # by import string, so the server, the ops layer (`from api.main import live`) and the simulator all share ONE
    # module and ONE running twin; `uvicorn.run(app)` under `python -m api.main` would load a second copy
    uvicorn.run("api.main:app", host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    import sys as _sys
    _sys.modules.setdefault("api.main", _sys.modules["__main__"])
    main()
