"""VIN inventory: allocation of new VINs, validation, credit / debit ledger, manual add / remove / modify,
search and filters, movement history, 3D model assets.

Ledger rule: every VIN has balance 0 (not in the yard) or 1 (in the yard).
  CREDIT  0 -> 1   the car enters the yard (VDS entry, manual entry, opening balance, return from a truck)
  DEBIT   1 -> 0   the car leaves the yard (loaded on a truck, retrieved out of the gate, removed)
  ADJUST           correction with a reason (balance set explicitly), always audited
A credit of a VIN already in the yard and a debit of a VIN not in the yard are rejected: this is what
stops duplicate entries. The yard inventory = number of VINs with balance 1 = the sum of all ledger
quantities; `reconcile` compares it with the live state.
"""
from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

import numpy as np

from engines.state import V_ARRIVED, V_ASSIGNED, V_LOADED, V_NAMES, V_PARKED, V_PICKED, V_SHIPPED
from twin.db import VIN_CHARS, make_vin, vin_check_digit, vin_valid
from twin.geo import DATA, config

from .store import now_iso, q, x, xm

def _assets_dir() -> Path:
    from .store import ops_dir
    return ops_dir() / "assets"


MAX_ASSET_BYTES = 60 * 1024 * 1024


class VinError(ValueError):
    pass


def validate_vin(vin: str) -> tuple[bool, str]:
    v = (vin or "").strip().upper()
    if len(v) != 17:
        return False, f"{v!r}: a VIN has 17 characters, not {len(v)}"
    bad = sorted({c for c in v if c not in VIN_CHARS})
    if bad:
        return False, f"{v}: characters {''.join(bad)} are not allowed (no I, O or Q)"
    if v[8] != vin_check_digit(v):
        return False, f"{v}: check digit (position 9) should be {vin_check_digit(v)}, not {v[8]}"
    return True, v


class Ledger:
    def __init__(self, con):
        self.con = con
        self.balance: dict[str, int] = {}
        for r in q(con, "SELECT vin, balance_after FROM vin_ledger WHERE txn_id IN (SELECT MAX(txn_id) FROM vin_ledger GROUP BY vin)"):
            self.balance[r["vin"]] = int(r["balance_after"])

    def credit(self, vin: str, ts: str, reason: str, ref: str | None = None, user: str = "system"):
        if self.balance.get(vin, 0) == 1:
            raise VinError(f"{vin} is already in the yard inventory (duplicate entry rejected)")
        self._row(vin, ts, "CREDIT", 1, 1, reason, ref, user)

    def debit(self, vin: str, ts: str, reason: str, ref: str | None = None, user: str = "system"):
        if self.balance.get(vin, 0) != 1:
            raise VinError(f"{vin} is not in the yard inventory (debit rejected)")
        self._row(vin, ts, "DEBIT", -1, 0, reason, ref, user)

    def adjust(self, vin: str, balance: int, ts: str, reason: str, user: str):
        if balance not in (0, 1):
            raise VinError("balance must be 0 or 1")
        if not reason:
            raise VinError("an adjustment needs a reason")
        self._row(vin, ts, "ADJUST", balance - self.balance.get(vin, 0), balance, reason, None, user)

    def _row(self, vin, ts, txn, qty, bal, reason, ref, user):
        x(self.con, "INSERT INTO vin_ledger (ts, vin, txn, qty, balance_after, reason, ref, user) VALUES (?,?,?,?,?,?,?,?)",
          (ts, vin, txn, qty, bal, reason, ref, user))
        self.balance[vin] = bal

    def opening(self, vins: list[str], ts: str):
        rows = [(ts, v, "CREDIT", 1, 1, "opening balance", None, "system") for v in vins if self.balance.get(v, 0) == 0]
        if rows:
            xm(self.con, "INSERT INTO vin_ledger (ts, vin, txn, qty, balance_after, reason, ref, user) VALUES (?,?,?,?,?,?,?,?)", rows)
            for r in rows:
                self.balance[r[1]] = 1

    def in_yard(self) -> int:
        return sum(self.balance.values())

    def seen(self, vin: str) -> bool:
        return vin in self.balance

    def history(self, vin: str) -> list[dict]:
        return q(self.con, "SELECT txn_id, ts, txn, qty, balance_after, reason, ref, user FROM vin_ledger WHERE vin=? ORDER BY txn_id", (vin,))

    def recent(self, limit: int = 100, txn: str | None = None) -> list[dict]:
        if txn:
            return q(self.con, "SELECT * FROM vin_ledger WHERE txn=? ORDER BY txn_id DESC LIMIT ?", (txn, limit))
        return q(self.con, "SELECT * FROM vin_ledger ORDER BY txn_id DESC LIMIT ?", (limit,))

    def totals(self) -> dict:
        r = q(self.con, "SELECT txn, COUNT(*) n, SUM(qty) s FROM vin_ledger GROUP BY txn")
        return {x["txn"]: dict(count=x["n"], qty=x["s"]) for x in r} | dict(in_yard=self.in_yard())


# ---------------------------------------------------------------------------- VIN allocation
def model_vds(model: str, variant: str) -> str:
    vds = (model[:3] + "".join(w[0] for w in variant.split())[:2]).upper().ljust(5, "X")
    return "".join(c if c in VIN_CHARS else "X" for c in vds)


def next_vin(ctx, model: str, variant: str) -> str:
    """A new, valid, never-used VIN for a car built for the yard (WMI and plant code from config)."""
    sc = config()["sim"]
    ops = ctx.cfg
    serial = int(ops.get("vin_serial_start", 700000)) + ctx.vin_counter
    for _ in range(100000):
        serial += 1
        vin = make_vin(sc["vin_wmi"], model_vds(model, variant), ops.get("vin_year_code", "T"), sc["vin_plant"], serial % 1000000)
        if vin not in ctx.st.vidx and not ctx.ledger.seen(vin) and vin not in ctx.reserved_vins:
            ctx.vin_counter = serial - int(ops.get("vin_serial_start", 700000))
            ctx.reserved_vins.add(vin)
            return vin
    raise VinError("VIN serial range exhausted")


def check_new_vin(ctx, vin: str) -> str:
    ok, v = validate_vin(vin)
    if not ok:
        raise VinError(v)
    if v in ctx.st.vidx and ctx.st.v_status[ctx.st.vidx[v]] < V_LOADED:
        raise VinError(f"{v} is already in the yard")
    if ctx.ledger.balance.get(v, 0) == 1:
        raise VinError(f"{v} is already in the yard inventory")
    if v in ctx.st.vidx:
        raise VinError(f"{v} already passed through this yard (status {V_NAMES[int(ctx.st.v_status[ctx.st.vidx[v]])]}); "
                       f"use an ADJUST with a reason to bring it back")
    return v


# ---------------------------------------------------------------------------- vehicle records
def vehicle_dict(ctx, v: int) -> dict:
    st, y = ctx.st, ctx.yard
    vin = st.vin[v]
    s = int(st.v_slot[v])
    ex = ctx.extra.get(vin, {})
    tv = (ctx.tracking.vehicles.get(vin) if ctx.tracking else None) or {}
    return dict(vin=vin, brand=ex.get("brand") or ctx.cfg.get("default_brand", "Renault"), model=st.v_model[v],
                variant=st.v_variant[v], colour=st.v_colour[v], body_type=st.v_body[v], category=st.v_cat.get(v, ""),
                status=V_NAMES[int(st.v_status[v])], live_status=tv.get("status"),
                slot_id=y.slot_ids[s] if s >= 0 else None, zone_id=str(y.slot_zone[s]) if s >= 0 else None,
                preferred_slot=y.slot_ids[st.preferred[v]] if v in st.preferred else None,
                truck_id=st.v_reserved_for.get(v), defect=(st.v_defect.get(v) or {}).get("defect"),
                age_days=round((ctx.now_s() - float(st.v_entry[v])) / 86400, 2), entry_ts=ctx.iso(float(st.v_entry[v])),
                asset=asset_for(ctx, vin, st.v_model[v], st.v_variant[v]), notes=ex.get("notes"),
                lonlat=[float(c) for c in y.slot_ll[s]] if s >= 0 else ([tv["lon"], tv["lat"]] if tv.get("lon") else None))


def search(ctx, vin: str = "", brand: str = "", model: str = "", variant: str = "", colour: str = "", status: str = "",
           zone: str = "", slot_type: str = "", category: str = "", min_age: float | None = None, max_age: float | None = None,
           truck: str = "", include_gone: bool = False, sort: str = "age", offset: int = 0, limit: int = 100) -> dict:
    st, y = ctx.st, ctx.yard
    n = st.n_vehicles
    stat = st.v_status[:n]
    keep = np.ones(n, bool) if include_gone else stat <= V_PICKED
    if status:
        want = {V_NAMES.index(s) for s in status.upper().split(",") if s in V_NAMES}
        keep &= np.isin(stat, list(want))
    age = (ctx.now_s() - st.v_entry[:n]) / 86400
    if min_age is not None:
        keep &= age >= float(min_age)
    if max_age is not None:
        keep &= age <= float(max_age)
    slots = st.v_slot[:n]
    vin = vin.strip().upper()
    idx = []
    for v in np.where(keep)[0]:
        if vin and vin not in st.vin[v]:
            continue
        if model and st.v_model[v].lower() != model.lower():
            continue
        if variant and variant.lower() not in st.v_variant[v].lower():
            continue
        if colour and colour.lower() not in st.v_colour[v].lower():
            continue
        s = int(slots[v])
        if zone and (s < 0 or str(y.slot_zone[s]) != zone):
            continue
        if slot_type and (s < 0 or str(y.slot_type[s]) != slot_type.upper()):
            continue
        if category and st.v_cat.get(int(v), "") != category:
            continue
        if truck and st.v_reserved_for.get(int(v)) != truck:
            continue
        if brand and (ctx.extra.get(st.vin[v], {}).get("brand") or ctx.cfg.get("default_brand", "Renault")).lower() != brand.lower():
            continue
        idx.append(int(v))
    if sort == "age":
        idx.sort(key=lambda v: st.v_entry[v])
    elif sort == "vin":
        idx.sort(key=lambda v: st.vin[v])
    elif sort == "distance":
        idx.sort(key=lambda v: float(y.dist_to_obl_m[st.v_slot[v]]) if st.v_slot[v] >= 0 else 1e9)
    page = idx[offset:offset + limit]
    facets = {}
    for k, arr in (("model", st.v_model), ("status", None)):
        from collections import Counter
        if arr is None:
            facets[k] = dict(Counter(V_NAMES[int(stat[v])] for v in idx))
        else:
            facets[k] = dict(Counter(arr[v] for v in idx))
    return dict(total=len(idx), offset=offset, vehicles=[vehicle_dict(ctx, v) for v in page], facets=facets)


def set_extra(ctx, vin: str, **kw):
    ex = ctx.extra.setdefault(vin, {})
    ex.update({k: v for k, v in kw.items() if v is not None})
    x(ctx.pcon, "INSERT OR REPLACE INTO vehicle_extra (vin, brand, category, asset_id, notes, updated_ts) VALUES (?,?,?,?,?,?)",
      (vin, ex.get("brand"), ex.get("category"), ex.get("asset_id"), ex.get("notes"), now_iso()))


def respec(st, v: int, model: str, variant: str, colour: str):
    """Change model / variant / colour of a vehicle in the state (keeps FIFO lists and slot codes right)."""
    import bisect
    parked = st.v_status[v] == V_PARKED
    if parked:
        lst = st.parked[int(st.v_mvc[v])]
        k = bisect.bisect_left(lst, (float(st.v_entry[v]), v))
        if k < len(lst) and lst[k][1] == v:
            lst.pop(k)
    st.v_model[v], st.v_variant[v], st.v_colour[v] = model, variant, colour
    mv = st._code(st.mv_codes, (model, variant))
    mvc = st._code(st.mvc_codes, (model, variant, colour))
    if mv not in st.demand_norm:
        st.demand_norm[mv] = st._dn(model, variant)
    st.v_mv[v], st.v_mvc[v] = mv, mvc
    s = int(st.v_slot[v])
    if s >= 0 and (st.slot_occ[s] == v or st.slot_res[s] == v):
        st.slot_mv[s], st.slot_mvc[s] = mv, mvc
    if parked:
        bisect.insort(st.parked[mvc], (float(st.v_entry[v]), v))


def catalog_check(model: str, variant: str, colour: str, tone: str | None = None) -> tuple[str, str]:
    """Validate against data/colours.csv; returns (paint name, slot class)."""
    from twin.catalog import load as load_catalog
    cat = load_catalog()
    paint = colour + (" dual-tone" if tone == "dual" and not colour.endswith(" dual-tone") else "")
    chk = cat.check_paint(model, variant, paint)
    if not chk.ok:
        raise VinError(chk.reason)
    return paint, cat.slot_class(model)


def history(ctx, vin: str) -> dict:
    """Ledger + moves + sensor events for one VIN, newest first."""
    from twin.db import LOCK
    with LOCK:
        ev = [dict(r) for r in ctx.con.execute(
            "SELECT ts, source, event_type, slot_id, payload_json FROM events WHERE vin=? AND event_type != 'MOVE' "
            "ORDER BY event_id DESC LIMIT 200", (vin,)).fetchall()]
    for e in ev:
        e["payload"] = json.loads(e.pop("payload_json") or "null")
    mv = q(ctx.con, "SELECT * FROM moves WHERE vin=? ORDER BY created_ts DESC", (vin,))
    return dict(vin=vin, ledger=ctx.ledger.history(vin), moves=mv, events=ev,
                in_yard=ctx.ledger.balance.get(vin, 0) == 1)


def reconcile(ctx) -> dict:
    st = ctx.st
    live = {st.vin[v] for v in range(st.n_vehicles) if st.v_status[v] <= V_PICKED and not ctx.removed.get(st.vin[v])}
    led = {v for v, b in ctx.ledger.balance.items() if b == 1}
    return dict(ok=live == led, in_state=len(live), in_ledger=len(led), missing_in_ledger=sorted(live - led)[:100],
                ledger_only=sorted(led - live)[:100])


# ---------------------------------------------------------------------------- 3D model assets
def save_asset(ctx, data: bytes, filename: str, scope: str, target: str, user: str) -> dict:
    if scope not in ("vin", "model", "variant"):
        raise VinError("scope must be vin, model or variant")
    if not target:
        raise VinError("target required (the VIN, model, or 'model|variant')")
    if len(data) > MAX_ASSET_BYTES:
        raise VinError(f"file too large (max {MAX_ASSET_BYTES // 2**20} MB)")
    name = re.sub(r"[^A-Za-z0-9._-]", "_", filename or "model.glb")
    if data[:4] == b"glTF":
        ext = "glb"
    else:
        try:
            doc = json.loads(data.decode("utf-8"))
            if "asset" not in doc:
                raise ValueError
            ext = "gltf"
        except Exception:  # noqa: BLE001
            raise VinError("not a glTF 2.0 file (.glb binary or .gltf JSON with embedded buffers)")
    if scope == "vin":
        ok, v = validate_vin(target)
        if not ok:
            raise VinError(v)
        target = v
    aid = f"M{uuid.uuid4().hex[:8].upper()}"
    _assets_dir().mkdir(parents=True, exist_ok=True)
    (_assets_dir() / f"{aid}.{ext}").write_bytes(data)
    x(ctx.pcon, "INSERT INTO assets (asset_id, filename, scope, target, bytes, uploaded_ts, user) VALUES (?,?,?,?,?,?,?)",
      (aid, name, scope, target, len(data), now_iso(), user))
    ctx.assets[(scope, target)] = aid
    return dict(asset_id=aid, filename=name, scope=scope, target=target, bytes=len(data), url=f"/ops/assets/{aid}")


def asset_path(aid: str) -> Path | None:
    for ext in ("glb", "gltf"):
        p = _assets_dir() / f"{aid}.{ext}"
        if p.exists():
            return p
    return None


def asset_for(ctx, vin: str, model: str, variant: str) -> dict | None:
    for key in (("vin", vin), ("variant", f"{model}|{variant}"), ("model", model)):
        aid = ctx.assets.get(key)
        if aid:
            return dict(asset_id=aid, scope=key[0], url=f"/ops/assets/{aid}")
    return None


def load_assets(ctx):
    ctx.assets = {(r["scope"], r["target"]): r["asset_id"]
                  for r in q(ctx.pcon, "SELECT * FROM assets ORDER BY uploaded_ts")}
