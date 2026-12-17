"""Driver roster: availability, assignments, utilisation, capacity and shortage-aware scheduling.

Pools: inbound (VDS -> slot, relocations inside the yard) and outbound (slot -> loading bay). Status:
available | busy | break | off. The live twin's SimPy driver resources follow the roster: their capacity is
the number of drivers available (or busy) in each pool, so taking drivers off shift slows the twin down
exactly as it would the yard.

Utilisation = busy seconds / on-shift seconds since the roster started (twin clock).
Max simultaneous moves = drivers available now (each move needs one driver; walking back is part of the
job). When there are fewer drivers than jobs, jobs are taken in priority order (evacuations of closed
slots, then truck loading by load sequence and due time, then restores) in waves of `available` jobs.
"""
from __future__ import annotations

import csv

from twin.geo import DATA

from .store import q, x, xm

STATUSES = ("available", "busy", "break", "off")
POOLS = ("inbound", "outbound")


class Roster:
    def __init__(self, ctx):
        self.ctx = ctx
        self.d: dict[str, dict] = {}
        rows = q(ctx.pcon, "SELECT * FROM drivers")
        if not rows:
            rows = _seed()
            xm(ctx.pcon, "INSERT OR REPLACE INTO drivers (driver_id, name, pool, shift, status) VALUES (?,?,?,?,?)",
               [(r["driver_id"], r["name"], r["pool"], r["shift"], r["status"]) for r in rows])
        t = ctx.now_s()
        for r in rows:
            self.d[r["driver_id"]] = dict(r, status=r["status"] if r["status"] != "busy" else "available", task=None,
                                          busy_s=0.0, shift_s=0.0, moves=0, metres=0.0, since=t, t_mark=t)
        self.samples: list[dict] = []

    # ------------------------------------------------------------------ bookkeeping
    def _accrue(self, dr: dict):
        t = self.ctx.now_s()
        dt = max(0.0, t - dr["t_mark"])
        if dr["status"] in ("available", "busy"):
            dr["shift_s"] += dt
        if dr["status"] == "busy":
            dr["busy_s"] += dt
        dr["t_mark"] = t

    def set_status(self, driver_id: str, status: str):
        if status not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}")
        dr = self.d.get(driver_id)
        if dr is None:
            raise KeyError(f"driver {driver_id} not found")
        if dr["status"] == "busy" and status != "busy":
            raise ValueError(f"{driver_id} is on a job ({dr['task']}); set status after it finishes")
        self._accrue(dr)
        dr["status"] = status
        x(self.ctx.pcon, "UPDATE drivers SET status=? WHERE driver_id=?", (status, driver_id))
        self.sync_sim()

    def add(self, driver_id: str, name: str = "", pool: str = "outbound", shift: str = "all") -> dict:
        if pool not in POOLS:
            raise ValueError(f"pool must be one of {POOLS}")
        if driver_id in self.d:
            raise ValueError(f"{driver_id} already exists")
        t = self.ctx.now_s()
        self.d[driver_id] = dict(driver_id=driver_id, name=name or driver_id, pool=pool, shift=shift, status="available",
                                 task=None, busy_s=0.0, shift_s=0.0, moves=0, metres=0.0, since=t, t_mark=t)
        x(self.ctx.pcon, "INSERT OR REPLACE INTO drivers (driver_id, name, pool, shift, status) VALUES (?,?,?,?,?)",
          (driver_id, name or driver_id, pool, shift, "available"))
        self.sync_sim()
        return self.d[driver_id]

    def take(self, pool: str, task: str, prefer: str | None = None) -> str | None:
        """Assign a free driver of the pool (least utilised first); falls back to the other pool."""
        for p in (pool, *[o for o in POOLS if o != pool]):
            free = [d for d in self.d.values() if d["pool"] == p and d["status"] == "available"]
            if prefer and any(d["driver_id"] == prefer for d in free):
                free = [d for d in free if d["driver_id"] == prefer]
            if free:
                dr = min(free, key=lambda d: (d["busy_s"] / max(d["shift_s"], 1.0), d["moves"]))
                self._accrue(dr)
                dr.update(status="busy", task=task)
                return dr["driver_id"]
        return None

    def release(self, driver_id: str | None, metres: float = 0.0, est_s: float = 0.0):
        dr = self.d.get(driver_id or "")
        if dr is None:
            return
        self._accrue(dr)
        if self.ctx.instant and est_s:              # instant (not animated) moves: book the estimated job time
            dr["busy_s"] += est_s
            dr["shift_s"] += est_s
        dr.update(status="available" if dr["status"] == "busy" else dr["status"], task=None)
        dr["moves"] += 1
        dr["metres"] += metres

    # ------------------------------------------------------------------ queries
    def available(self, pool: str | None = None) -> list[str]:
        return [k for k, d in self.d.items() if d["status"] == "available" and (pool is None or d["pool"] == pool)]

    def on_shift(self, pool: str | None = None) -> list[str]:
        return [k for k, d in self.d.items() if d["status"] in ("available", "busy") and (pool is None or d["pool"] == pool)]

    def capacity(self) -> dict:
        out = {}
        for p in POOLS:
            out[p] = dict(on_shift=len(self.on_shift(p)), available=len(self.available(p)),
                          busy=sum(1 for d in self.d.values() if d["pool"] == p and d["status"] == "busy"),
                          off=sum(1 for d in self.d.values() if d["pool"] == p and d["status"] in ("off", "break")))
        sim = self.ctx.sim
        if sim is not None:
            out["inbound"]["sim_busy"] = sim.in_drivers.count
            out["outbound"]["sim_busy"] = sim.out_drivers.count
            out["inbound"]["sim_queue"] = len(sim.in_drivers.queue)
            out["outbound"]["sim_queue"] = len(sim.out_drivers.queue)
            # the twin's own (synthetic) moves also hold drivers: free = roster available, capped by the twin's free seats
            for p, res in (("inbound", sim.in_drivers), ("outbound", sim.out_drivers)):
                out[p]["free"] = max(0, min(out[p]["available"], res.capacity - res.count))
        else:
            for p in POOLS:
                out[p]["free"] = out[p]["available"]
        out["max_simultaneous_moves"] = sum(out[p]["free"] for p in POOLS)
        out["max_simultaneous_loading_moves"] = out["outbound"]["free"]
        return out

    def table(self) -> list[dict]:
        rows = []
        for d in self.d.values():
            self._accrue(d)
            rows.append(dict(driver_id=d["driver_id"], name=d["name"], pool=d["pool"], shift=d["shift"], status=d["status"],
                             task=d["task"], moves=d["moves"], metres=round(d["metres"]),
                             busy_h=round(d["busy_s"] / 3600, 2), shift_h=round(d["shift_s"] / 3600, 2),
                             utilisation=round(d["busy_s"] / d["shift_s"], 3) if d["shift_s"] > 60 else None))
        return sorted(rows, key=lambda r: r["driver_id"])

    def sample(self):
        """Pool utilisation sample (called by the twin tick): roster + the simulator's anonymous drivers."""
        sim = self.ctx.sim
        s = dict(ts=self.ctx.now_iso())
        for p in POOLS:
            res = None if sim is None else (sim.in_drivers if p == "inbound" else sim.out_drivers)
            n = len(self.on_shift(p))
            busy = res.count if res is not None else sum(1 for d in self.d.values() if d["pool"] == p and d["status"] == "busy")
            s[p] = dict(on_shift=n, busy=busy, utilisation=round(busy / n, 3) if n else None)
        self.samples.append(s)
        del self.samples[:-720]
        return s

    def sync_sim(self):
        """Simulator driver resources follow the roster (drivers on break / off shift are not available)."""
        sim = self.ctx.sim
        if sim is None:
            return
        for p, res in (("inbound", sim.in_drivers), ("outbound", sim.out_drivers)):
            n = max(1, len(self.on_shift(p)))
            if n != res._capacity:
                res._capacity = n
                if n > res.count:
                    res._trigger_put(None)          # let queued requests take the new drivers


def _seed() -> list[dict]:
    p = DATA / "synthetic" / "drivers.csv"
    rows = []
    if p.exists():
        with open(p, newline="") as f:
            for r in csv.DictReader(f):
                rows.append(dict(driver_id=r["driver_id"], name=r["driver_id"], pool=r.get("pool") or "outbound",
                                 shift=r.get("shift") or "all", status="available"))
    if not rows:
        rows = [dict(driver_id=f"DO{i:02d}", name=f"DO{i:02d}", pool="outbound", shift="all", status="available") for i in range(1, 13)]
    return rows


def waves(jobs: list[dict], n_drivers: int) -> list[list[dict]]:
    """Driver shortage: jobs sorted by priority (lower number first), then in waves of n_drivers."""
    js = sorted(jobs, key=lambda j: (j.get("priority", 5), j.get("load_seq", 0), j.get("eta_s", 0)))
    n = max(1, n_drivers)
    return [js[i:i + n] for i in range(0, len(js), n)]
