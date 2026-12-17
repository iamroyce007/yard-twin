"""Tracking service: consumes sensor events (any source), keeps the live state of every VIN, slot and
truck, map-matches positions, infers PARKED from position + dwell inside a slot polygon when no scan
arrives, raises alerts, persists to SQLite and publishes compact diffs to subscribers (WS /live).

Live state is in memory (a Redis hash per VIN would drop in here); SQLite is the system of record.
Every published position also carries local ENU metres (x, y) so the 3D viewer does no geodesy.
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque

import numpy as np

from twin.db import log_events
from twin.geo import ENU, ll_to_utm

from . import alerts as A
from .mapmatch import MapMatcher

PARK_READS = 2          # consecutive positions inside the same slot (and slow) -> PARKED


class TrackingService:
    def __init__(self, yard, con=None, enu: ENU | None = None):
        self.yard = yard
        self.con = con
        self.mm = MapMatcher(yard)
        self.enu = enu or ENU.default()
        self.si = yard.slot_index()
        self.vehicles: dict[str, dict] = {}
        self.slot_status = np.where(yard.reachable, "FREE", "BLOCKED").astype(object)
        self.slot_vin = np.full(yard.n_slots, None, dtype=object)
        self.slot_history: dict[str, deque] = {}
        self.trucks: dict[str, dict] = {}
        self.alerts: deque = deque(maxlen=500)
        self.subs: list = []
        self.buf_events: list = []
        self.lock = threading.RLock()
        self.type_level: dict = {}
        self.clock_ts = None
        self.clock_t = 0.0
        self.counts = dict(events=0, by_source={})

    # ------------------------------------------------------------ pub / sub
    def subscribe(self, fn):
        self.subs.append(fn)

    def unsubscribe(self, fn):
        if fn in self.subs:
            self.subs.remove(fn)

    def publish(self, msg: dict):
        for fn in list(self.subs):
            try:
                fn(msg)
            except Exception:
                self.unsubscribe(fn)

    def _enu(self, lon, lat):
        x, y, _ = self.enu.forward(lon, lat)
        return round(float(x), 2), round(float(y), 2)

    # ------------------------------------------------------------ helpers
    def _veh(self, vin: str) -> dict:
        v = self.vehicles.get(vin)
        if v is None:
            v = self.vehicles[vin] = dict(vin=vin, status="ARRIVED", slot_id=None, planned_slot=None, lat=None, lon=None,
                                          heading=0.0, moving=False, t_last=self.clock_t, in_slot_reads=0, in_slot=None,
                                          history=deque(maxlen=50), kind="car")
        return v

    def _set_slot(self, slot_id: str, status: str, vin: str | None):
        i = self.si.get(slot_id)
        if i is None:
            return
        if self.slot_status[i] == status and self.slot_vin[i] == vin:
            return
        self.slot_status[i] = status
        self.slot_vin[i] = vin
        if status == "OCCUPIED" and vin:
            self.slot_history.setdefault(slot_id, deque(maxlen=10)).appendleft(dict(vin=vin, ts=self.clock_ts))
        self.publish(dict(k="slot", id=slot_id, i=int(i), status=status, vin=vin))

    def _alert(self, a: dict | None):
        if not a:
            return
        a = dict(a, ts=self.clock_ts, t=self.clock_t, id=f"A{len(self.alerts) + 1:06d}-{int(self.clock_t)}")
        if a.get("slot_id") in self.si:
            i = self.si[a["slot_id"]]
            a["lon"], a["lat"] = float(self.yard.slot_ll[i, 0]), float(self.yard.slot_ll[i, 1])
        v = self.vehicles.get(a.get("vin") or "")
        if v and v.get("lon") is not None and "lon" not in a:
            a["lon"], a["lat"] = v["lon"], v["lat"]
        if a.get("lon") is not None:
            a["ex"], a["ey"] = self._enu(a["lon"], a["lat"])
        self.alerts.appendleft(a)
        self.publish(dict(k="alert", **a))
        self.buf_events.append(dict(ts=self.clock_ts, source="SIM", vin=a.get("vin"), slot_id=a.get("slot_id"),
                                    lat=a.get("lat"), lon=a.get("lon"), event_type="ALERT", payload=a))

    # ------------------------------------------------------------ ingest
    def ingest(self, e: dict):
        with self.lock:
            self._ingest(e)

    def _ingest(self, e: dict):
        self.clock_ts = e.get("ts", self.clock_ts)
        self.clock_t = e.get("t", self.clock_t) or self.clock_t
        self.counts["events"] += 1
        self.counts["by_source"][e["source"]] = self.counts["by_source"].get(e["source"], 0) + 1
        et = e["event_type"]
        pl = e.get("payload") or {}
        vin = e.get("vin")
        if et != "MOVE" or self.counts["events"] % 3 == 0:          # thin MOVE persistence (replay keeps 1/3)
            self.buf_events.append(e)
        if et == "ALERT":
            if pl.get("alert") in ("WRONG_SLOT",):                  # the tracking service raises its own
                return
            self._alert(dict(type=pl.get("alert", "ALERT"), vin=vin, slot_id=e.get("slot_id"),
                             text=_alert_text(pl), **{k: v for k, v in pl.items() if k in ("truck_id", "slot_type", "missing")}))
            return
        if et in ("TRUCK_IN", "TRUCK_OUT", "LOADED") or (et == "MOVE" and pl.get("kind") == "truck" and vin and vin.startswith("T")):
            self._truck(e)
            if et != "LOADED":
                return
        if not vin:
            if et in ("PARKED", "PICKED") and e.get("slot_id") and e["source"] == "CAMERA":
                i = self.si.get(e["slot_id"])
                if i is not None and (self.slot_status[i] == "OCCUPIED") != pl.get("occupied"):
                    self.publish(dict(k="camera", id=e["slot_id"], occupied=pl.get("occupied")))
            return
        v = self._veh(vin)
        if et == "VDS_ENTRY":
            v.update(status="ARRIVED", model=pl.get("model"), variant=pl.get("variant"), colour=pl.get("colour"),
                     roof_colour=pl.get("roof_colour"), body_type=pl.get("body_type"), entry_ts=e["ts"], t_entry=self.clock_t)
            self._pos(v, e)
        elif et == "SLOT_ASSIGNED":
            v.update(status="ASSIGNED", planned_slot=e.get("slot_id"))
            self._set_slot(e["slot_id"], "RESERVED", vin)
            self.publish(dict(k="assign", vin=vin, slot=e.get("slot_id"), path=pl.get("path")))
        elif et == "PARKED":
            self._parked(v, e.get("slot_id"), via=e["source"])
        elif et == "PICKED":
            if v.get("slot_id"):
                self._set_slot(v["slot_id"], "FREE", None)
            v.update(status="PICKED", slot_id=None, moving=True, truck_id=pl.get("truck_id"))
            self._pos(v, e)
        elif et == "LOADED":
            t = self.trucks.get(pl.get("truck_id") or "", {})
            self._alert(A.wrong_vin_loading(vin, pl.get("truck_id"), t.get("expected", set())))
            v.update(status="LOADED", moving=False, truck_id=pl.get("truck_id"), deck_pos=pl.get("deck_pos"))
            self.publish(dict(k="loaded", vin=vin, truck_id=pl.get("truck_id"), deck_pos=pl.get("deck_pos")))
        elif et == "MOVE":
            self._move(v, e)
        v["history"].append(dict(ts=e["ts"], ev=et, src=e["source"], slot=e.get("slot_id")))

    def _pos(self, v, e, snap=True):
        if e.get("lat") is None:
            return
        lon, lat = e["lon"], e["lat"]
        if snap and v["status"] not in ("PARKED",):
            x, y = (e["x"], e["y"]) if e.get("x") is not None else ll_to_utm(lon, lat)
            sx, sy, off = self.mm.snap(x, y)
            if off <= self.mm.max_snap:
                from twin.geo import utm_to_ll
                lon, lat = (float(a) for a in utm_to_ll(sx, sy))
        pl = e.get("payload") or {}
        h = pl.get("heading", e.get("heading"))
        if h is None and v.get("lon") is not None:
            h = self.mm.heading(*ll_to_utm(v["lon"], v["lat"]), *ll_to_utm(lon, lat))
        v.update(lon=lon, lat=lat, heading=h if h is not None else v.get("heading", 0.0), t_last=self.clock_t)
        ex, ey = self._enu(lon, lat)
        self.publish(dict(k="pos", vin=v["vin"], lon=round(lon, 7), lat=round(lat, 7), x=ex, y=ey,
                          h=round(float(v["heading"] or 0), 1), kind=v.get("kind", "car"), st=v["status"],
                          body=v.get("body_type"), colour=v.get("colour"), model=v.get("model"), roof=v.get("roof_colour"),
                          **{k: pl[k] for k in ("v", "gear", "steer") if k in pl}))

    def _move(self, v, e):
        if v["status"] in ("PARKED", "LOADED", "SHIPPED"):
            return
        v["moving"] = True
        self._pos(v, e, snap=not (e.get("payload") or {}).get("exact"))
        # position-based parking inference (UWB / GPS / any x,y source)
        x, y = (e["x"], e["y"]) if e.get("x") is not None else ll_to_utm(e["lon"], e["lat"])
        s = self.mm.slot_at(x, y)
        if s is not None and v["status"] == "ASSIGNED":
            sid = self.yard.slot_ids[s]
            v["in_slot_reads"] = v["in_slot_reads"] + 1 if v.get("in_slot") == sid else 1
            v["in_slot"] = sid
            if (e.get("payload") or {}).get("truth") == "PARKED" and v["in_slot_reads"] >= 1:
                v["in_slot_reads"] = PARK_READS
            if v["in_slot_reads"] >= PARK_READS:
                self._parked(v, sid, via=e["source"] + "-position")
        else:
            v["in_slot_reads"] = 0
            v["in_slot"] = None

    def _parked(self, v, slot_id, via: str):
        if not slot_id or (v["status"] == "PARKED" and v.get("slot_id") == slot_id):
            return
        self._alert(A.wrong_slot(v["vin"], v.get("planned_slot"), slot_id))
        if v.get("planned_slot") and v["planned_slot"] != slot_id:
            self._set_slot(v["planned_slot"], "FREE", None)
        prev = v.get("slot_id")                    # re-park (e.g. a slot inferred mid-manoeuvre): release the old slot
        if prev and prev != slot_id:
            j = self.si.get(prev)
            if j is not None and self.slot_vin[j] == v["vin"]:
                self._set_slot(prev, "FREE", None)
        v.update(status="PARKED", slot_id=slot_id, moving=False, parked_via=via, t_last=self.clock_t)
        self._set_slot(slot_id, "OCCUPIED", v["vin"])
        i = self.si.get(slot_id)
        if i is not None:
            lon, lat = float(self.yard.slot_ll[i, 0]), float(self.yard.slot_ll[i, 1])
            v.update(lon=lon, lat=lat, heading=float(self.yard.slot_heading[i]))
            ex, ey = self._enu(lon, lat)
            self.publish(dict(k="pos", vin=v["vin"], lon=lon, lat=lat, x=ex, y=ey, h=float(self.yard.slot_heading[i]),
                              kind="car", st="PARKED", body=v.get("body_type"), colour=v.get("colour"), slot=slot_id, model=v.get("model"), roof=v.get("roof_colour")))

    def _truck(self, e):
        pl = e.get("payload") or {}
        tid = pl.get("truck_id") or e.get("vin")
        if not tid:
            return
        t = self.trucks.setdefault(tid, dict(truck_id=tid, status="GATE", t_in=self.clock_t, ts_in=e["ts"], loaded=0,
                                             expected=set(), carrier=pl.get("carrier"), capacity=pl.get("capacity")))
        et = e["event_type"]
        if et == "TRUCK_IN" and pl.get("stage") == "at_bay":
            t.update(status="AT_BAY", bay=pl.get("bay"), routes=pl.get("routes"), pred_tat_s=pl.get("pred_tat_s"))
            t["expected"] = {v for r in (pl.get("routes") or []) for v in r}
        elif et == "TRUCK_IN":
            t.update(status="WAITING")
        elif et == "LOADED":
            lv = t.setdefault("loaded_vins", set())
            if e.get("vin"):
                lv.add(e["vin"])                 # several sources report the same loading
            t["loaded"] = len(lv)
            t["status"] = "LOADING"
        elif et == "TRUCK_OUT":
            t.update(status="OUT", tat_s=pl.get("tat_s"), t_out=self.clock_t)
        if e.get("lat") is not None:
            t.update(lon=e["lon"], lat=e["lat"], heading=e.get("heading") or (e.get("payload") or {}).get("heading") or t.get("heading", 0))
            ex, ey = self._enu(e["lon"], e["lat"])
            t.update(x=ex, y=ey)
        msg = {k: v for k, v in t.items() if k not in ("expected", "loaded_vins")}
        msg["elapsed_s"] = round(self.clock_t - t["t_in"], 1)
        self.publish(dict(k="truck", **msg))

    # ------------------------------------------------------------ periodic
    def tick(self, occupancy: dict | None = None):
        with self.lock:
            aged = []
            for v in list(self.vehicles.values()):
                if v["status"] in ("ASSIGNED", "PICKED") and self.clock_t - v["t_last"] > 0:
                    a = A.idle(v["vin"], self.clock_t - v["t_last"], v.get("planned_slot") or "lane")
                    if a and not v.get("idle_alerted"):
                        v["idle_alerted"] = True
                        self._alert(a)
                if v["status"] == "PARKED" and not v.get("age_alerted") and v.get("t_entry") is not None:
                    a = A.ageing(v["vin"], (self.clock_t - v["t_entry"]) / 86400, v.get("slot_id"))
                    if a:
                        v["age_alerted"] = True
                        aged.append(a)
            if len(aged) <= 3:
                for a in aged:
                    self._alert(a)
            else:                                   # many cars cross the threshold together: one alert
                self._alert(dict(type="AGEING", severity="low", vins=[a["vin"] for a in aged[:50]],
                                 text=f"{len(aged)} cars passed {A.config()['alerts']['ageing_days']} days in the yard "
                                      f"(e.g. {aged[0]['vin']} in {aged[0]['slot_id']})", vin=None, slot_id=aged[0]["slot_id"]))
            if occupancy:
                for t, o in occupancy.items():
                    a, lvl = A.type_full(t, o["utilisation"], self.type_level.get(t))
                    self.type_level[t] = lvl
                    self._alert(a)
            for tid in [k for k, t in self.trucks.items() if t["status"] == "OUT" and self.clock_t - t.get("t_out", 0) > 900]:
                self.trucks.pop(tid)

    def flush(self):
        with self.lock:
            buf, self.buf_events = self.buf_events, []
        if self.con is not None and buf:
            log_events(self.con, buf)

    # ------------------------------------------------------------ queries
    def slots_summary(self) -> dict:
        out = {}
        for t in ("SUV", "SEDAN", "HATCHBACK"):
            m = self.yard.slot_type == t
            st = self.slot_status[m]
            out[t] = dict(total=int(m.sum()), free=int((st == "FREE").sum()), reserved=int((st == "RESERVED").sum()),
                          occupied=int((st == "OCCUPIED").sum()), blocked=int((st == "BLOCKED").sum()))
        return out


def _alert_text(pl: dict) -> str:
    a = pl.get("alert", "ALERT")
    if a == "SHORTAGE":
        s = pl.get("suggestions") or []
        alt = f"; try {s[0]['variant']} {s[0]['colour']} ({s[0]['available']})" if s else ""
        return f"Shortage on {pl.get('truck_id')}: {pl.get('missing')} x {pl.get('model')} {pl.get('variant')} {pl.get('colour')}{alt}"
    if a == "YARD_FULL":
        return f"No free {pl.get('body_type')} slot"
    if a == "TYPE_NEARLY_FULL":
        return f"{pl.get('slot_type')} slots {pl.get('utilisation', 0):.0%} used"
    return json.dumps(pl)[:120]
