"""Sensor abstraction (spec 2.5). Every source turns ground-truth simulator events into the same
event schema (twin/schema.sql `events`), with its own coverage, noise and dropout, so the tracking
service never knows which hardware produced an event.

  ScanSource    driver app: VIN barcode + slot QR at VDS entry, parking, pick and loading (MVP default)
  RFIDSource    zone-level reads: a read when a car passes a gate or enters a zone (reader position)
  UWBSource     x,y every update, ~0.3 m noise
  GPSSource     x,y every update, ~3 m noise, more dropout
  CameraSource  slot occupancy changes (no VIN), short latency

Schema: dict(ts, source, vin, slot_id, lat, lon, event_type, payload)
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from shapely.geometry import Point
from shapely.strtree import STRtree

from twin.geo import utm_to_ll

LIFECYCLE = {"VDS_ENTRY", "SLOT_ASSIGNED", "PARKED", "PICKED", "LOADED", "TRUCK_IN", "TRUCK_OUT", "ALERT"}


@dataclass
class SourceConfig:
    dropout: float = 0.0
    noise_m: float = 0.0
    latency_s: float = 0.0


class SensorSource:
    name = "SIM"

    def __init__(self, cfg: SourceConfig | None = None, seed: int = 0):
        self.cfg = cfg or SourceConfig()
        self.rng = np.random.default_rng(seed)

    def observe(self, e: dict) -> list[dict]:
        raise NotImplementedError

    def _drop(self) -> bool:
        return self.rng.random() < self.cfg.dropout

    def _out(self, e: dict, **kw) -> dict:
        o = dict(ts=e["ts"], t=e.get("t"), source=self.name, vin=e.get("vin"), slot_id=e.get("slot_id"),
                 lat=e.get("lat"), lon=e.get("lon"), event_type=e["event_type"], payload=e.get("payload"))
        o.update(kw)
        return o

    def _noisy(self, e: dict) -> dict:
        if e.get("x") is None:
            return {}
        x = e["x"] + self.rng.normal(0, self.cfg.noise_m)
        y = e["y"] + self.rng.normal(0, self.cfg.noise_m)
        lon, lat = utm_to_ll(x, y)
        return dict(lat=float(lat), lon=float(lon), x=float(x), y=float(y))


class ScanSource(SensorSource):
    """Driver app scans. Lifecycle events only; a missed scan (dropout) is what the tracking service
    has to cope with (it falls back on the plan / other sources)."""
    name = "SCAN"

    def observe(self, e):
        if e["event_type"] not in LIFECYCLE:
            return []
        if e["event_type"] in ("PARKED", "PICKED", "LOADED") and self._drop():
            return []
        return [self._out(e)]


class RFIDSource(SensorSource):
    name = "RFID"

    def __init__(self, yard, cfg=None, seed=1):
        super().__init__(cfg, seed)
        self.zone_ids = list(yard.zones)
        self.zone_polys = [yard.zones[z]["poly"] for z in self.zone_ids]
        self.tree = STRtree(self.zone_polys)
        self.last_zone: dict[str, str] = {}
        self.reader_xy = {z: yard.zones[z]["poly"].centroid.coords[0] for z in self.zone_ids}
        self.gates = {f"{k[0]}:{k[1]}": xy for k, xy in yard.points.items() if k[0] in ("entry_gate", "exit_gate", "obl_bay")}

    def observe(self, e):
        out = []
        if e["event_type"] in ("VDS_ENTRY", "TRUCK_IN", "TRUCK_OUT", "LOADED") and not self._drop():
            out.append(self._out(e))
        if e["event_type"] == "MOVE" and e.get("x") is not None:
            hit = self.tree.query(Point(e["x"], e["y"]), predicate="within")
            z = self.zone_ids[int(hit[0])] if len(hit) else None
            key = e.get("vin")
            if z and self.last_zone.get(key) != z:
                self.last_zone[key] = z
                if not self._drop():
                    rx, ry = self.reader_xy[z]
                    lon, lat = utm_to_ll(rx, ry)
                    out.append(self._out(e, lat=float(lat), lon=float(lon), payload=dict(zone=z, read="zone_entry")))
        return out


class UWBSource(SensorSource):
    name = "UWB"

    def observe(self, e):
        if e["event_type"] in ("MOVE", "PARKED", "PICKED") and e.get("x") is not None and not self._drop():
            return [self._out(e, **self._noisy(e), event_type="MOVE",
                              payload=dict((e.get("payload") or {}), heading=e.get("heading"), truth=e["event_type"]))]
        return []


class GPSSource(UWBSource):
    name = "GPS"


class CameraSource(SensorSource):
    """Slot occupancy from vision: knows the slot, not the VIN."""
    name = "CAMERA"

    def observe(self, e):
        if e["event_type"] in ("PARKED", "PICKED") and e.get("slot_id") and not self._drop():
            return [self._out(e, vin=None, payload=dict(occupied=e["event_type"] == "PARKED"))]
        return []


def default_sources(yard, names: list[str] | None = None, seed: int = 0) -> list[SensorSource]:
    names = names or ["SCAN", "UWB"]
    mk = {
        "SCAN": lambda: ScanSource(SourceConfig(dropout=0.02), seed),
        "RFID": lambda: RFIDSource(yard, SourceConfig(dropout=0.05), seed + 1),
        "UWB": lambda: UWBSource(SourceConfig(dropout=0.05, noise_m=0.3), seed + 2),
        "GPS": lambda: GPSSource(SourceConfig(dropout=0.10, noise_m=3.0), seed + 3),
        "CAMERA": lambda: CameraSource(SourceConfig(dropout=0.03, latency_s=2), seed + 4),
    }
    return [mk[n]() for n in names]
