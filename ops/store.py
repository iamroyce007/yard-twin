"""SQLite tables of the operations layer (additive, no existing table changes).

Twin database (data/twin/yard.db, rebuilt with the live state on every start): vin_ledger, moves.
Operations database (data/ops/ops.db, kept across restarts; YARD_OPS_DB overrides): vehicle_extra, assets,
sales_orders, drivers, audit_log.

  vin_ledger     credit / debit transactions per VIN: the yard inventory is the sum of balances
  vehicle_extra  brand, category, assigned 3D model, notes per VIN
  assets         uploaded 3D models (glb / gltf) and what they are assigned to (vin | model | model+variant)
  sales_orders   open dealer orders used by affinity scoring
  moves          every vehicle movement: entry, relocation, retrieval, loading, with driver and status
  drivers        driver roster (availability, pool, shift)
  audit_log      who changed what (layout, closures, vehicles, overrides), before / after
"""
from __future__ import annotations

import json
import sqlite3
import time

from twin.db import LOCK

SCHEMA_TWIN = """
CREATE TABLE IF NOT EXISTS vin_ledger (
    txn_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            TEXT NOT NULL,
    vin           TEXT NOT NULL,
    txn           TEXT NOT NULL CHECK (txn IN ('CREDIT','DEBIT','ADJUST')),
    qty           INTEGER NOT NULL,
    balance_after INTEGER NOT NULL CHECK (balance_after IN (0, 1)),
    reason        TEXT,
    ref           TEXT,
    user          TEXT
);
CREATE INDEX IF NOT EXISTS ix_ledger_vin ON vin_ledger (vin);
CREATE TABLE IF NOT EXISTS moves (
    move_id      TEXT PRIMARY KEY,
    vin          TEXT NOT NULL,
    kind         TEXT NOT NULL,
    from_slot    TEXT,
    to_slot      TEXT,
    to_point     TEXT,
    driver_id    TEXT,
    truck_id     TEXT,
    status       TEXT NOT NULL,
    reason       TEXT,
    created_ts   TEXT,
    started_ts   TEXT,
    done_ts      TEXT,
    route_m      REAL,
    user         TEXT
);
CREATE INDEX IF NOT EXISTS ix_moves_vin ON moves (vin);
"""

SCHEMA_PERSIST = """
CREATE TABLE IF NOT EXISTS vehicle_extra (
    vin          TEXT PRIMARY KEY,
    brand        TEXT,
    category     TEXT,
    asset_id     TEXT,
    notes        TEXT,
    updated_ts   TEXT
);
CREATE TABLE IF NOT EXISTS assets (
    asset_id     TEXT PRIMARY KEY,
    filename     TEXT NOT NULL,
    scope        TEXT NOT NULL CHECK (scope IN ('vin','model','variant')),
    target       TEXT NOT NULL,
    bytes        INTEGER,
    uploaded_ts  TEXT,
    user         TEXT
);
CREATE TABLE IF NOT EXISTS sales_orders (
    order_id     TEXT NOT NULL,
    line_no      INTEGER NOT NULL,
    dealer       TEXT,
    model        TEXT NOT NULL,
    variant      TEXT,
    colour       TEXT,
    qty          INTEGER NOT NULL CHECK (qty > 0),
    allocated    INTEGER NOT NULL DEFAULT 0,
    priority     INTEGER NOT NULL DEFAULT 1,
    due_ts       TEXT,
    status       TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','CLOSED','CANCELLED')),
    PRIMARY KEY (order_id, line_no)
);
CREATE TABLE IF NOT EXISTS drivers (
    driver_id    TEXT PRIMARY KEY,
    name         TEXT,
    pool         TEXT NOT NULL DEFAULT 'outbound',
    shift        TEXT,
    status       TEXT NOT NULL DEFAULT 'available'
);
CREATE TABLE IF NOT EXISTS audit_log (
    audit_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT NOT NULL,
    twin_ts      TEXT,
    user         TEXT,
    role         TEXT,
    action       TEXT NOT NULL,
    target       TEXT,
    detail_json  TEXT
);
CREATE INDEX IF NOT EXISTS ix_audit_action ON audit_log (action);
"""


def init(con: sqlite3.Connection, pcon: sqlite3.Connection | None = None):
    with LOCK:
        con.executescript(SCHEMA_TWIN)
        (pcon or con).executescript(SCHEMA_PERSIST)


def ops_dir():
    """data/ops, or YARD_OPS_DIR (tests use a temporary folder)."""
    import os
    from pathlib import Path
    from twin.geo import DATA
    return Path(os.environ.get("YARD_OPS_DIR") or DATA / "ops")


def connect_persistent(path=None) -> sqlite3.Connection:
    import os
    from pathlib import Path
    p = Path(path or os.environ.get("YARD_OPS_DB") or ops_dir() / "ops.db")
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode = WAL")
    return c


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def q(con, sql: str, args=()) -> list[dict]:
    with LOCK:
        return [dict(r) for r in con.execute(sql, args).fetchall()]


def x(con, sql: str, args=()):
    with LOCK:
        return con.execute(sql, args)


def xm(con, sql: str, rows):
    with LOCK:
        con.execute("BEGIN")
        try:
            con.executemany(sql, rows)
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise


class Audit:
    def __init__(self, con, clock=lambda: None):
        self.con = con
        self.clock = clock

    def record(self, user: str, role: str, action: str, target: str | None = None, **detail):
        if role == "-":
            from ops.auth import current_role
            role = (current_role() or "-") if user != "system" else "system"
        x(self.con, "INSERT INTO audit_log (ts, twin_ts, user, role, action, target, detail_json) VALUES (?,?,?,?,?,?,?)",
          (now_iso(), self.clock(), user, role, action, target, json.dumps(detail, default=str) if detail else None))

    def list(self, action: str | None = None, target: str | None = None, user: str | None = None, limit: int = 200) -> list[dict]:
        sql, args = "SELECT * FROM audit_log WHERE 1=1", []
        for col, val in (("action", action), ("target", target), ("user", user)):
            if val:
                sql += f" AND {col} LIKE ?"
                args.append(f"%{val}%")
        sql += " ORDER BY audit_id DESC LIMIT ?"
        args.append(int(limit))
        out = q(self.con, sql, args)
        for r in out:
            r["detail"] = json.loads(r.pop("detail_json") or "null")
        return out
