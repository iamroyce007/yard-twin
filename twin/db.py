"""SQLite access (PostGIS-ready schema in twin/schema.sql) and VIN rules.

VIN: 17 characters, no I/O/Q, check digit at position 9 (ISO 3779 / FMVSS 115 weights). Model,
variant and colour come from plant master data, not from decoding the VIN.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import numpy as np

from .geo import DATA

SCHEMA = Path(__file__).with_name("schema.sql")
DB_PATH = DATA / "twin" / "yard.db"


def db_path() -> Path:
    """YARD_DB overrides the database file (tests use a temporary one)."""
    import os
    return Path(os.environ.get("YARD_DB") or DB_PATH)

_TRANSLIT = {**{str(d): d for d in range(10)},
             **dict(zip("ABCDEFGH", range(1, 9))), **dict(zip("JKLMNPR", [1, 2, 3, 4, 5, 7, 9])),
             **dict(zip("STUVWXYZ", range(2, 10)))}
_WEIGHTS = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]
VIN_CHARS = "0123456789ABCDEFGHJKLMNPRSTUVWXYZ"


def vin_check_digit(vin: str) -> str:
    s = sum(_TRANSLIT[c] * w for c, w in zip(vin.upper(), _WEIGHTS))
    r = s % 11
    return "X" if r == 10 else str(r)


def vin_valid(vin: str) -> bool:
    if not isinstance(vin, str) or len(vin) != 17:
        return False
    v = vin.upper()
    if any(c not in VIN_CHARS for c in v):
        return False
    return v[8] == vin_check_digit(v)


def make_vin(wmi: str, vds5: str, year_code: str, plant: str, serial: int) -> str:
    """Build a valid VIN: WMI(3) + VDS(5) + check(1) + year(1) + plant(1) + serial(6)."""
    body = f"{wmi}{vds5}0{year_code}{plant}{serial:06d}".upper()
    assert len(body) == 17 and all(c in VIN_CHARS for c in body), body
    return body[:8] + vin_check_digit(body) + body[9:]


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    path = path or db_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA.read_text())
    cols = {r[1] for r in con.execute("PRAGMA table_info(vehicles)")}
    if "roof_colour" not in cols:                       # additive migration of an older database
        con.execute("ALTER TABLE vehicles ADD COLUMN roof_colour TEXT")
    return con


def roof_colour(model: str, paint: str):
    """Roof name for a stored paint (twin.catalog); None for single-tone, unknown model or unconfirmed name."""
    try:
        from .catalog import load
        c = load().by_paint(model, paint) if model in load().models else None
    except Exception:  # noqa: BLE001
        return None
    return c.roof_colour if c is not None and c.tone == "dual" else None


def reset(path: Path | str | None = None) -> sqlite3.Connection:
    p = Path(path or db_path())
    for suffix in ("", "-wal", "-shm"):
        q = Path(str(p) + suffix)
        if q.exists():
            q.unlink()
    return connect(p)


def load_slots(con: sqlite3.Connection, yard) -> int:
    """Write the yard model's slots. Unreachable slots are BLOCKED."""
    from shapely import wkt as _wkt  # noqa: F401
    from .geo import geom_to_ll
    rows = []
    for i, sid in enumerate(yard.slot_ids):
        g = geom_to_ll(yard.slot_polys[i])
        rows.append((sid, str(yard.slot_zone[i]), str(yard.slot_type[i]), g.wkt, float(yard.slot_ll[i, 1]),
                     float(yard.slot_ll[i, 0]), float(yard.dist_to_obl_m[i]) if np.isfinite(yard.dist_to_obl_m[i]) else None,
                     "FREE" if yard.reachable[i] else "BLOCKED", str(yard.slot_status_conf[i])))
    con.execute("BEGIN")
    con.execute("DELETE FROM slots")
    con.executemany("INSERT INTO slots VALUES (?,?,?,?,?,?,?,?,?)", rows)
    con.execute("COMMIT")
    return len(rows)


import threading
LOCK = threading.RLock()        # one connection is shared by the sim thread and the API


def log_events(con: sqlite3.Connection, events: list[dict]):
    rows = [(e["ts"], e["source"], e.get("vin"), e.get("slot_id"), e.get("lat"), e.get("lon"), e["event_type"],
             json.dumps(e.get("payload"), default=str) if e.get("payload") is not None else None) for e in events]
    with LOCK:
        con.executemany(
            "INSERT INTO events (ts, source, vin, slot_id, lat, lon, event_type, payload_json) VALUES (?,?,?,?,?,?,?,?)", rows)
