"""Operations API (/ops/*): layout overlay and GIS editing, parking control, VIN inventory, affinity loading,
drivers, trucks, conflicts, audit, mode. Every write checks the caller's role (ops/auth.py) and is audited.
Interactive page: the one page at / (ui/); GET /ops redirects there. Interface summary: docs/OPS.md.
"""
from __future__ import annotations

import json

import numpy as np
from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from shapely.geometry import mapping

from engines.state import V_ARRIVED, V_ASSIGNED, V_NAMES as V_NAMES_, V_PARKED, V_PICKED, V_SHIPPED
from twin.geo import ROOT, geom_to_ll

from . import affinity as AF
from . import conflicts as CF
from . import inventory as INV
from . import layout as LAY
from . import parking as PK
from .auth import ROLES, identify, require
from .drivers import waves
from .inventory import VinError
from .network import Rules
from .overlay import status as closure_status
from .store import q, x

router = APIRouter(prefix="/ops")


def _lv():
    from api.main import live
    return live()


def _ctx():
    lv = _lv()
    if lv.ops is None:
        raise HTTPException(503, "operations layer not attached")
    return lv, lv.ops


def _err(e: Exception):
    if isinstance(e, KeyError):
        raise HTTPException(404, str(e).strip("'\""))
    if isinstance(e, (ValueError, VinError)):
        raise HTTPException(400, str(e))
    raise e


def _vidx(ctx, vin: str) -> int:
    v = ctx.st.vidx.get((vin or "").strip().upper())
    if v is None:
        raise HTTPException(404, f"VIN {vin} not in the twin")
    return v


def _slot(ctx, slot_id: str) -> int:
    s = ctx.yard.slot_index().get(slot_id)
    if s is None:
        raise HTTPException(404, f"slot {slot_id} not found")
    return s


def _key(ctx, k: str):
    y = ctx.yard
    k = (k or "").strip()
    if k in ("entry", "gate:entry"):
        return y.entry
    if k in ("exit", "gate:exit"):
        return y.exit
    if k.startswith("bay:"):
        return ("obl_bay", k[4:])
    if k.startswith("slot:"):
        return ("slot", k[5:])
    if k.startswith("vin:"):
        v = _vidx(ctx, k[4:])
        s = int(ctx.st.v_slot[v])
        if s < 0:
            raise HTTPException(400, f"{k[4:]} has no slot")
        return ("slot", y.slot_ids[s])
    if k in y.bays:
        return ("obl_bay", k)
    if k in y.slot_index():
        return ("slot", k)
    raise HTTPException(400, f"unknown place {k!r}: use entry, exit, bay:B1, slot:<id> or vin:<VIN>")


# ============================================================================ page, identity, status


@router.get("")
def page():
    """The old operations console is now part of the one page at /."""
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/")


@router.get("/whoami")
def whoami(request: Request):
    i = identify(request)
    from .auth import PERMISSIONS
    return dict(user=i.user, role=i.role, roles=list(ROLES), can={p: i.can(p) for p in PERMISSIONS})


@router.get("/status")
def status(request: Request):
    require(request, "view")
    lv, ctx = _ctx()
    st = ctx.st
    with lv.lock:
        now = ctx.now_iso()
        cl = ctx.overlay.closures_at(now)
        return dict(mode=lv.mode, clock=now, running=bool(lv.thread and lv.thread.is_alive()), paused=lv.paused, speed=lv.speed,
                    overlay_version=ctx.overlay.version,
                    closures={s: sum(1 for c in cl if c["status"] == s) for s in ("active", "scheduled", "expired", "lifted")},
                    slots=dict(total=ctx.yard.n_slots, base_usable=int(st.base_usable.sum()), usable=int(st.usable.sum()),
                               closed=int(ctx.closed.sum()) if ctx.closed is not None else 0,
                               cut_off=int(ctx.cut_off.sum()) if ctx.cut_off is not None else 0,
                               occupied=int((st.slot_occ >= 0).sum()), reserved=int((st.slot_res >= 0).sum())),
                    inventory=ctx.ledger.totals(), drivers=ctx.roster.capacity(), active_moves=len(ctx.active),
                    trucks=dict(active=sum(1 for t in ctx.trucks.t.values() if t["status"] not in ("DEPARTED", "CANCELLED")),
                                total=len(ctx.trucks.t)),
                    next_change=ctx.overlay.next_change(now))


@router.post("/mode")
def set_mode(request: Request, body: dict = Body(...)):
    ident = require(request, "mode.switch")
    from .runtime import set_mode as sm
    lv = _lv()
    try:
        res = sm(lv, body.get("mode", ""), user=ident.user)
    except ValueError as e:
        raise HTTPException(400, str(e))
    lv.ops.audit.record(ident.user, ident.role, "mode.switch", res["mode"], reallocated=res["reallocated_count"])
    return res


# ============================================================================ overlay: closures, lane rules
def _apply(ctx, ident, reason):
    res = PK.apply(ctx, reason=reason, user=ident.user)
    ctx._state_key = None
    return res


@router.get("/overlay")
def get_overlay(request: Request):
    require(request, "view")
    _, ctx = _ctx()
    now = ctx.now_iso()
    d = dict(ctx.overlay.doc)
    d["closures"] = ctx.overlay.closures_at(now)
    d["clock"] = now
    d["history"] = ctx.overlay.history()
    return d


@router.get("/overlay/geo")
def overlay_geo(request: Request, enu: bool = False):
    """Closures, lane rules, closed and cut-off slots as GeoJSON (lon/lat, or local ENU metres for 3D)."""
    require(request, "view")
    lv, ctx = _ctx()
    y, net = ctx.yard, ctx.net
    now = ctx.now_iso()
    tf = (lambda g: _enu_geom(lv.enu, g)) if enu else (lambda g: mapping(geom_to_ll(g)))
    feats = []
    with lv.lock:
        for c in ctx.overlay.closures_at(now):
            if c["status"] in ("lifted", "expired"):
                continue
            props = {k: c.get(k) for k in ("id", "kind", "mode", "start", "end", "reason", "status", "target")}
            if c.get("geometry"):
                from .overlay import utm_poly
                feats.append(dict(type="Feature", geometry=tf(utm_poly(c["geometry"])), properties=dict(props, layer="closure_area")))
            for lid in c.get("lane_ids") or []:
                for g in _lane_lines(net, lid):
                    feats.append(dict(type="Feature", geometry=tf(g), properties=dict(props, layer="closure_lane", lane_id=lid)))
        rules = net.rules
        for lid, r in rules.lane.items():
            for g in _lane_lines(net, lid, directed=True, rule=r):
                feats.append(dict(type="Feature", geometry=tf(g), properties=dict(layer="lane_rule", lane_id=lid, **r)))
        for name, mask in (("closed_slot", ctx.closed), ("cut_off_slot", ctx.cut_off)):
            if mask is None:
                continue
            for i in np.where(mask)[0][:4000]:
                feats.append(dict(type="Feature", geometry=tf(y.slot_polys[i]),
                                  properties=dict(layer=name, slot_id=y.slot_ids[i], vin=ctx.st.vin[int(ctx.st.slot_occ[i])] if ctx.st.slot_occ[i] >= 0 else None)))
        for z, cap in (ctx.overlay.doc.get("zone_caps") or {}).items():
            if z in y.zones:
                used = int((((ctx.st.slot_occ >= 0) | (ctx.st.slot_res >= 0)) & (y.slot_zone == z)).sum())
                feats.append(dict(type="Feature", geometry=tf(y.zones[z]["poly"]),
                                  properties=dict(layer="zone_cap", zone_id=z, capacity=cap, used=used)))
    return dict(type="FeatureCollection", features=feats, properties=dict(version=ctx.overlay.version, clock=now, enu=enu))


def _enu_geom(enu, g):
    from shapely.ops import transform
    from twin.geo import utm_to_ll

    def f(xs, ys, zs=None):
        lon, lat = utm_to_ll(np.asarray(xs), np.asarray(ys))
        ex, ey, _ = enu.forward(lon, lat)
        return np.round(ex, 2), np.round(ey, 2)
    return mapping(transform(f, g))


def _lane_lines(net, lid, directed=False, rule=None):
    from shapely.geometry import LineString
    idx = net.lane_edges.get(lid)
    if idx is None:
        return []
    out = []
    if directed and rule and rule.get("direction") in ("forward", "reverse"):
        want = rule["direction"] == "forward"
        idx = [i for i in idx if bool(net.efwd[i]) == want]
    else:
        seen = set()
        keep = []
        for i in idx:
            k = frozenset((int(net.eu[i]), int(net.ev[i])))
            if k not in seen:
                seen.add(k)
                keep.append(i)
        idx = keep
    for i in idx:
        c = net.coords[i]
        if len(c) >= 2:
            out.append(LineString(c))
    return out


@router.post("/closures/preview")
def closure_preview(request: Request, body: dict = Body(...)):
    require(request, "view")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            return PK.preview(ctx, body)
        except (ValueError, KeyError) as e:
            _err(e)


@router.post("/closures")
def closure_add(request: Request, body: dict = Body(...)):
    ident = require(request, "layout.overlay")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            c = ctx.overlay.add_closure(body, ident.user)
        except ValueError as e:
            raise HTTPException(400, str(e))
        ctx.audit.record(ident.user, ident.role, "closure.add", c["id"], closure=c)
        res = _apply(ctx, ident, f"closure {c['id']}")
    return dict(closure=dict(c, status=closure_status(c, ctx.now_iso())), applied=res)


@router.patch("/closures/{cid}")
def closure_edit(cid: str, request: Request, body: dict = Body(...)):
    ident = require(request, "layout.overlay")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            before = dict(ctx.overlay.get(cid))
            c = ctx.overlay.update_closure(cid, body, ident.user)
        except (KeyError, ValueError) as e:
            _err(e)
        ctx.audit.record(ident.user, ident.role, "closure.edit", cid, before=before, after=c)
        return dict(closure=c, applied=_apply(ctx, ident, f"closure {cid} edited"))


@router.post("/closures/{cid}/reopen")
def closure_reopen(cid: str, request: Request):
    ident = require(request, "layout.overlay")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            c = ctx.overlay.lift(cid, ident.user)
        except KeyError as e:
            _err(e)
        ctx.audit.record(ident.user, ident.role, "closure.reopen", cid)
        return dict(closure=c, applied=_apply(ctx, ident, f"closure {cid} reopened"))


@router.delete("/closures/{cid}")
def closure_delete(cid: str, request: Request):
    ident = require(request, "layout.overlay")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            c = ctx.overlay.delete(cid)
        except KeyError as e:
            _err(e)
        ctx.audit.record(ident.user, ident.role, "closure.delete", cid, closure=c)
        return dict(deleted=cid, applied=_apply(ctx, ident, f"closure {cid} deleted"))


@router.get("/lanes")
def lanes(request: Request, ids: str = ""):
    """Lanes with their as-built direction and current rule (for the editor)."""
    require(request, "view")
    _, ctx = _ctx()
    net = ctx.net
    want = set(ids.split(",")) if ids else None
    out = []
    for lid, idx in net.lane_edges.items():
        if want and lid not in want:
            continue
        ab = net.easbuilt[idx]
        fwd = net.efwd[idx]
        built = "two_way" if ab[fwd].any() and ab[~fwd].any() else ("forward" if ab[fwd].any() else "reverse")
        out.append(dict(lane_id=lid, as_built=built, segments=int(len(idx) // (2 if built == "two_way" else 1)),
                        length_m=round(float(net.em[idx][ab].sum()), 1), rule=ctx.overlay.doc["lane_rules"].get(lid)))
    return dict(count=len(out), lanes=out)


@router.put("/lanes/{lane_id}/rule")
def lane_rule(lane_id: str, request: Request, body: dict = Body(default={})):
    ident = require(request, "layout.overlay")
    lv, ctx = _ctx()
    if lane_id not in ctx.net.lane_edges:
        raise HTTPException(404, f"lane {lane_id} not found")
    with lv.lock:
        before = ctx.overlay.doc["lane_rules"].get(lane_id)
        try:
            r = ctx.overlay.set_lane_rule(lane_id, body or None)
        except ValueError as e:
            raise HTTPException(400, str(e))
        ctx.audit.record(ident.user, ident.role, "lane.rule", lane_id, before=before, after=r)
        val = ctx.net.validate(ctx.overlay.resolve(ctx.now_iso()))
        return dict(lane_id=lane_id, rule=r, applied=_apply(ctx, ident, f"lane {lane_id}"),
                    validation=dict(ok=val["ok"], problems=val["problems"]))


@router.post("/lanes/{lane_id}/flip")
def lane_flip(lane_id: str, request: Request):
    """Change direction: as built -> two-way -> forward -> reverse -> as built."""
    require(request, "layout.overlay")
    _, ctx = _ctx()
    cur = (ctx.overlay.doc["lane_rules"].get(lane_id) or {}).get("direction", "as_built")
    order = ["as_built", "two_way", "forward", "reverse"]
    nxt = order[(order.index(cur) + 1) % 4]
    rule = dict(ctx.overlay.doc["lane_rules"].get(lane_id) or {}, direction=nxt)
    return lane_rule(lane_id, request, rule)


@router.put("/zones/{zone_id}/capacity")
def zone_cap(zone_id: str, request: Request, body: dict = Body(...)):
    ident = require(request, "layout.overlay")
    lv, ctx = _ctx()
    if zone_id not in ctx.yard.zones:
        raise HTTPException(404, f"zone {zone_id} not found")
    with lv.lock:
        try:
            ctx.overlay.set_zone_cap(zone_id, body.get("capacity"))
        except ValueError as e:
            raise HTTPException(400, str(e))
        ctx.audit.record(ident.user, ident.role, "zone.capacity", zone_id, capacity=body.get("capacity"))
        return dict(zone_id=zone_id, capacity=body.get("capacity"), slots=int((ctx.yard.slot_zone == zone_id).sum()),
                    applied=_apply(ctx, ident, f"zone {zone_id} capacity"))


@router.put("/slots/category")
def slot_category(request: Request, body: dict = Body(...)):
    ident = require(request, "layout.overlay")
    lv, ctx = _ctx()
    ids = [s for s in body.get("slot_ids") or [] if s in ctx.yard.slot_index()]
    if not ids:
        raise HTTPException(400, "slot_ids required")
    with lv.lock:
        ctx.overlay.set_slot_category(ids, body.get("category"))
        ctx.audit.record(ident.user, ident.role, "slot.category", f"{len(ids)} slots", category=body.get("category"))
        return dict(slots=len(ids), category=body.get("category"), applied=_apply(ctx, ident, "slot categories"))


@router.post("/overlay/{op}")
def overlay_op(op: str, request: Request):
    ident = require(request, "layout.overlay")
    lv, ctx = _ctx()
    with lv.lock:
        if op == "undo":
            label = ctx.overlay.undo()
        elif op == "redo":
            label = ctx.overlay.redo()
        elif op == "apply":
            label = "re-applied"
        else:
            raise HTTPException(404)
        if label is None:
            raise HTTPException(409, f"nothing to {op}")
        ctx.audit.record(ident.user, ident.role, f"overlay.{op}", label)
        return dict(op=op, label=label, history=ctx.overlay.history(), applied=_apply(ctx, ident, f"{op}: {label}"))


# ============================================================================ routing
@router.post("/pen/resolve")
def pen_resolve(request: Request, body: dict = Body(...)):
    """What a pen stroke on the map covers. body: geometry = GeoJSON Polygon (a circled area) or LineString (drawn
    along roads), lon/lat; width_m = how wide a drawn line reaches (default 8 m).
    Returns the slots inside (with cars), the lanes touched and, for a line, the direction it was drawn along each
    lane (forward = the lane's digitised direction), so a one-way rule can follow the pen."""
    require(request, "view")
    from shapely.geometry import Point, shape
    from twin.geo import geom_to_utm
    from .network import _lane_geoms
    lv, ctx = _ctx()
    try:
        g = geom_to_utm(shape(body["geometry"]))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"geometry: {e}")
    y, st = ctx.yard, ctx.st
    line = g.geom_type == "LineString"
    if line:
        if g.length < 3:
            raise HTTPException(400, "the stroke is too short: draw at least a few metres")
        area = g.buffer(float(body.get("width_m") or 8), cap_style=2)
    else:
        area = g if g.is_valid else g.buffer(0)
        if area.is_empty or area.area < 4:
            raise HTTPException(400, "the circled area is too small")
    from shapely import contains_xy
    inside = np.where(contains_xy(area, y.slot_xy[:, 0], y.slot_xy[:, 1]))[0] if not line else np.array([], int)
    slot_ids = [y.slot_ids[i] for i in inside]
    occupied = [st.vin[int(st.slot_occ[i])] for i in inside if st.slot_occ[i] >= 0]
    lanes = ctx.net.lanes_in(area)
    dirs = {}
    if line and lanes:
        geoms = _lane_geoms()
        pts = [Point(c) for c in g.coords]
        for lid in lanes:
            lg = geoms.get(lid)
            if not lg:
                continue
            near = [p for p in pts if min(x.distance(p) for x in lg) <= 12]
            if len(near) < 2:
                continue
            lane = min(lg, key=lambda x: x.distance(near[len(near) // 2]))
            a, b = lane.project(near[0]), lane.project(near[-1])
            if abs(b - a) >= 2:
                dirs[lid] = "forward" if b > a else "reverse"
    rules = ctx.overlay.doc.get("lane_rules", {})
    return dict(kind="line" if line else "area", slot_ids=slot_ids, n_slots=len(slot_ids), cars=occupied[:500],
                n_cars=len(occupied), lane_ids=lanes, n_lanes=len(lanes), lane_dirs=dirs,
                lane_rules={k: rules[k] for k in lanes if k in rules},
                size_m=round(g.length if line else area.area, 1), geometry=mapping(geom_to_ll(area)) if not line else None)


@router.get("/route")
def route(request: Request, from_: str = Query(..., alias="from"), to: str = Query(...), cls: str = "car",
          ignore_rules: bool = False, via: str = ""):
    """Shortest legal route; `via` = comma-separated waypoints (same key forms as from/to), visited in order."""
    require(request, "view")
    lv, ctx = _ctx()
    if cls not in ("car", "truck", "emergency"):
        raise HTTPException(400, "cls must be car, truck or emergency")
    stops = [from_] + [v.strip() for v in via.split(",") if v.strip()] + [to]
    keys = [_key(ctx, k) for k in stops]
    legs, xy, lanes_, metres, seconds, base_m = [], [], [], 0.0, 0.0, 0.0
    with lv.lock:
        for i in range(len(keys) - 1):
            a, b = keys[i], keys[i + 1]
            r = ctx.net.route(a, b, cls, rules=Rules() if ignore_rules else None)
            base = ctx.net.route(a, b, cls, rules=Rules())
            if not r["ok"]:
                return dict(r, leg=i + 1, leg_from=stops[i], leg_to=stops[i + 1], baseline_m=base.get("metres"))
            metres += r["metres"]
            seconds += r["seconds"]
            base_m += base["metres"] if base["ok"] else r["metres"]
            pts = list(r["xy"])
            xy += pts if not xy else pts[1:]
            lanes_ += [ln for ln in r["lanes"] if not lanes_ or ln != lanes_[-1]]
            legs.append(dict(frm=stops[i], to=stops[i + 1], metres=round(r["metres"], 1), seconds=round(r["seconds"], 1)))
    return dict(ok=True, metres=round(metres, 1), seconds=round(seconds, 1), lanes=lanes_, path=ctx.yard.path_ll(xy),
                legs=legs, baseline_m=round(base_m, 1), detour_m=round(metres - base_m, 1))


@router.get("/network/validate")
def network_validate(request: Request):
    require(request, "view")
    lv, ctx = _ctx()
    with lv.lock:
        v = ctx.net.validate()
    v["one_way_traps"] = [list(map(float, geom_to_ll(__import__("shapely").geometry.Point(p)).coords[0])) for p in v["one_way_traps"]]
    return v


# ============================================================================ parking control
@router.get("/slots/{slot_id}")
def slot_info(slot_id: str, request: Request):
    require(request, "view")
    lv, ctx = _ctx()
    s = _slot(ctx, slot_id)
    st, y = ctx.st, ctx.yard
    now = ctx.now_iso()
    cl = [dict(id=c["id"], kind=c["kind"], status=c["status"], end=c.get("end")) for c in ctx.overlay.closures_at(now)
          if slot_id in (c.get("slot_ids") or [])]
    return dict(slot_id=slot_id, zone_id=str(y.slot_zone[s]), slot_type=str(y.slot_type[s]),
                category=str(st.slot_cat[s]) or None, usable=bool(st.usable[s]), base_usable=bool(st.base_usable[s]),
                closed=bool(ctx.closed[s]) if ctx.closed is not None else False,
                cut_off=bool(ctx.cut_off[s]) if ctx.cut_off is not None else False, closures=cl,
                occupant=st.vin[int(st.slot_occ[s])] if st.slot_occ[s] >= 0 else None,
                reserved_for=st.vin[int(st.slot_res[s])] if st.slot_res[s] >= 0 else None,
                preferred_by=[st.vin[v] for v, p in st.preferred.items() if p == s],
                dist_to_obl_m=round(float(y.dist_to_obl_m[s]), 1) if np.isfinite(y.dist_to_obl_m[s]) else None,
                lonlat=[float(c) for c in y.slot_ll[s]])


@router.get("/recommend")
def recommend(request: Request, vin: str, k: int = 5, near: str | None = None):
    require(request, "view")
    lv, ctx = _ctx()
    v = _vidx(ctx, vin)
    with lv.lock:
        return dict(vin=vin.upper(), near=near, slots=PK.recommend(ctx, v, max(1, min(k, 50)), _slot(ctx, near) if near else None))


@router.post("/vehicles/{vin}/assign")
def assign(vin: str, request: Request, body: dict = Body(...)):
    """Manual override: move a VIN to a chosen slot (checked for conflicts; `force` waives type / zone cap / category)."""
    ident = require(request, "vehicle.override")
    lv, ctx = _ctx()
    v = _vidx(ctx, vin)
    s = _slot(ctx, body.get("slot_id") or "")
    with lv.lock:
        errs = CF.check_move(ctx, v, s)
        if errs and not (body.get("force") and errs == [e for e in errs if "promised" in e]):
            raise HTTPException(409, "; ".join(errs))
        try:
            mv = PK.assign(ctx, v, s, bool(body.get("force")), body.get("reason") or "manual override", ident.user,
                           prefer=bool(body.get("prefer")))
        except ValueError as e:
            raise HTTPException(409, str(e))
        ctx.audit.record(ident.user, ident.role, "vehicle.assign", vin.upper(), slot_id=body.get("slot_id"), force=bool(body.get("force")))
        return mv


@router.post("/vehicles/{vin}/preferred")
def preferred(vin: str, request: Request, body: dict = Body(default={})):
    """Set (or clear) a VIN's preferred slot: it moves there automatically when the slot is free and usable."""
    ident = require(request, "vehicle.override")
    lv, ctx = _ctx()
    v = _vidx(ctx, vin)
    with lv.lock:
        if body.get("slot_id"):
            s = _slot(ctx, body["slot_id"])
            ctx.st.preferred[v] = s
            out = dict(vin=vin.upper(), preferred=body["slot_id"])
            if ctx.st.usable[s] and ctx.st.slot_occ[s] == -1 and ctx.st.slot_res[s] == -1:
                out["restored"] = PK.restore_preferred(ctx, ident.user)
            else:
                out["alternatives"] = PK.recommend(ctx, v, 5, near_slot=s)
                out["note"] = "preferred slot not available now; the car moves there when it frees up"
        else:
            ctx.st.preferred.pop(v, None)
            out = dict(vin=vin.upper(), preferred=None)
        ctx.audit.record(ident.user, ident.role, "vehicle.preferred", vin.upper(), slot_id=body.get("slot_id"))
        return out


@router.get("/moves")
def moves(request: Request, active: bool = False, vin: str = "", limit: int = 200):
    require(request, "view")
    lv, ctx = _ctx()
    if active:
        return dict(moves=[{k: m[k] for k in m if k != "route_nodes"} for m in ctx.active.values()])
    if vin:
        return dict(moves=q(ctx.con, "SELECT * FROM moves WHERE vin=? ORDER BY created_ts DESC LIMIT ?", (vin.upper(), limit)))
    return dict(moves=q(ctx.con, "SELECT * FROM moves ORDER BY rowid DESC LIMIT ?", (limit,)))


# ============================================================================ vehicles / VIN inventory
@router.get("/vehicles")
def vehicles(request: Request, vin: str = "", brand: str = "", model: str = "", variant: str = "", colour: str = "",
             status: str = "", zone: str = "", slot_type: str = "", category: str = "", min_age: float | None = None,
             max_age: float | None = None, truck: str = "", include_gone: bool = False, sort: str = "age",
             offset: int = 0, limit: int = 100):
    require(request, "view")
    lv, ctx = _ctx()
    with lv.lock:
        return INV.search(ctx, vin, brand, model, variant, colour, status, zone, slot_type, category, min_age, max_age,
                          truck, include_gone, sort, max(0, offset), max(1, min(limit, 1000)))


_VIN_FIX = str.maketrans({"O": "0", "I": "1", "Q": "0"})        # letters a VIN never contains: the usual slips


@router.get("/vin/suggest")
def vin_suggest(request: Request, q: str = "", limit: int = 10, scope: str = "all"):
    """VINs matching what is being typed, best first: exact, starts with, ends with (people type the last digits),
    contains, then close matches (1-2 wrong characters). Lower case, spaces, dashes and O/I/Q typos are tolerated.
    scope: all | yard (in the yard) | loadable (parked, free to put on a truck)."""
    require(request, "view")
    import re
    lv, ctx = _ctx()
    st = ctx.st
    s = re.sub(r"[^A-Z0-9]", "", (q or "").upper()).translate(_VIN_FIX)[:17]
    limit = max(1, min(int(limit), 50))
    with lv.lock:
        n = st.n_vehicles
        vins = st.vin[:n]
        status = np.asarray(st.v_status[:n])
        in_yard = status <= V_PICKED
        ok = np.ones(n, bool) if scope == "all" else in_yard.copy()
        loadable = np.zeros(n, bool)
        cand = AF.candidates(ctx)
        loadable[np.asarray(cand, np.int64)] = True
        if scope == "loadable":
            ok &= loadable
        idx = np.where(ok)[0]
        out = []
        if not s:
            return dict(q=q, norm=s, matches=[])
        L = len(s)
        exact, pre, suf, sub, rest = [], [], [], [], []
        for v in idx:
            vin = vins[v]
            if vin == s:
                exact.append((v, 0, 0))
            elif vin.startswith(s):
                pre.append((v, 0, 0))
            elif vin.endswith(s):
                suf.append((v, 17 - L, 0))
            else:
                k = vin.find(s)
                (sub if k >= 0 else rest).append((v, k, 0))
        ranked = exact + pre + suf + sub
        if len(ranked) < limit and L >= 4 and rest:           # close matches: fewest wrong characters in any window
            rv = np.array([v for v, _, _ in rest])
            arr = np.frombuffer("".join(vins[v] for v in rv).encode(), np.uint8).reshape(-1, 17)
            qq = np.frombuffer(s.encode(), np.uint8)
            win = np.lib.stride_tricks.sliding_window_view(arr, L, axis=1)          # (m, 17-L+1, L)
            miss = (win != qq).sum(axis=2)
            best, at = miss.min(axis=1), miss.argmin(axis=1)
            tol = 1 if L < 8 else 2
            order = np.argsort(best, kind="stable")
            ranked += [(int(rv[i]), int(at[i]), int(best[i])) for i in order if best[i] <= tol]
        for v, k, miss in ranked[:limit]:
            v = int(v)
            sl = int(st.v_slot[v])
            out.append(dict(vin=vins[v], model=st.v_model[v], variant=st.v_variant[v], colour=st.v_colour[v],
                            status=V_NAMES_[int(status[v])] if int(status[v]) < len(V_NAMES_) else str(int(status[v])),
                            slot_id=ctx.yard.slot_ids[sl] if sl >= 0 else None, truck=st.v_reserved_for.get(v),
                            loadable=bool(loadable[v]), at=k, len=L, wrong=miss,
                            match="exact" if miss == 0 and k == 0 and L == 17 else "close" if miss else "ends" if k == 17 - L and k > 0 else "starts" if k == 0 else "contains"))
    return dict(q=q, norm=s, matches=out)


@router.get("/vehicles/{vin}")
def vehicle(vin: str, request: Request):
    require(request, "view")
    lv, ctx = _ctx()
    v = _vidx(ctx, vin)
    with lv.lock:
        return INV.vehicle_dict(ctx, v) | dict(recommendations=PK.recommend(ctx, v, 3) if ctx.st.v_status[v] <= V_PARKED else [])


@router.get("/vehicles/{vin}/history")
def vehicle_history(vin: str, request: Request):
    require(request, "view")
    _, ctx = _ctx()
    return INV.history(ctx, vin.strip().upper())


@router.get("/vin/validate/{vin}")
def vin_validate(vin: str, request: Request):
    require(request, "view")
    _, ctx = _ctx()
    ok, msg = INV.validate_vin(vin)
    out = dict(vin=vin.strip().upper(), valid=ok, reason=None if ok else msg)
    if ok:
        try:
            INV.check_new_vin(ctx, vin)
            out["can_enter"] = True
        except VinError as e:
            out.update(can_enter=False, reason=str(e))
    return out


@router.post("/vin/allocate")
def vin_allocate(request: Request, body: dict = Body(...)):
    """A new valid, unused VIN for a model / variant (the plant's WMI and plant code)."""
    require(request, "vehicle.write")
    lv, ctx = _ctx()
    if not body.get("model") or not body.get("variant"):
        raise HTTPException(400, "model and variant required")
    with lv.lock:
        return dict(vin=INV.next_vin(ctx, body["model"], body["variant"]))


@router.post("/vehicles")
def vehicle_add(request: Request, body: dict = Body(...)):
    """Manual vehicle entry: {vin | "auto", model, variant, colour, tone?, brand?, category?, slot_id?, force?, drive?}.
    Credits the ledger, then parks the car in slot_id (manual) or the best slot (automatic)."""
    ident = require(request, "vehicle.write")
    lv, ctx = _ctx()
    st, y = ctx.st, ctx.yard
    for k in ("model", "variant", "colour"):
        if not body.get(k):
            raise HTTPException(400, f"{k} required")
    with lv.lock:
        try:
            paint, sc = INV.catalog_check(body["model"], body["variant"], body["colour"], body.get("tone"))
            vin = INV.next_vin(ctx, body["model"], body["variant"]) if (body.get("vin") or "auto").lower() == "auto" \
                else INV.check_new_vin(ctx, body["vin"])
        except VinError as e:
            raise HTTPException(409 if "already" in str(e) else 400, str(e))
        s = _slot(ctx, body["slot_id"]) if body.get("slot_id") else None
        now = ctx.now_s()
        v = st.add_vehicle(vin, body["model"], body["variant"], paint, sc, now)
        if body.get("category"):
            st.v_cat[v] = body["category"]
        if s is not None:
            errs = PK.check_slot(ctx, v, s, bool(body.get("force")))
            if errs:
                st.v_status[v] = V_SHIPPED                      # roll back: never entered
                st.vidx.pop(vin, None)
                raise HTTPException(409, "; ".join(errs))
        ctx.ledger.credit(vin, ctx.now_iso(), "manual entry", ref=body.get("ref"), user=ident.user)
        INV.set_extra(ctx, vin, brand=body.get("brand"), category=body.get("category"), notes=body.get("notes"))
        if ctx.tracking is not None:
            ex, ey = y.points[y.entry]
            from twin.geo import utm_to_ll
            lon, lat = utm_to_ll(ex, ey)
            ctx.tracking.ingest(dict(ts=ctx.now_iso(), t=now, source="SCAN", event_type="VDS_ENTRY", vin=vin,
                                     lon=float(lon), lat=float(lat), payload=dict(model=body["model"], variant=body["variant"],
                                                                                    colour=paint, body_type=sc, manual=True)))
        if s is None:
            a = __import__("engines.allocation", fromlist=["allocate"]).allocate(st, v)
            if a.slot is None:
                ctx.audit.record(ident.user, ident.role, "vehicle.add", vin, slot=None)
                return dict(vin=vin, slot_id=None, status="ARRIVED", note=a.reason)
            s = a.slot
        if not body.get("drive"):
            ctx.instant_override = True
        try:
            mv = ctx.move(v, s, kind="entry", reason="manual entry", user=ident.user)
        finally:
            ctx.instant_override = None
        ctx.audit.record(ident.user, ident.role, "vehicle.add", vin, slot_id=y.slot_ids[s], model=body["model"],
                         variant=body["variant"], colour=paint, manual_slot=bool(body.get("slot_id")))
        return INV.vehicle_dict(ctx, v) | dict(move=mv)


@router.patch("/vehicles/{vin}")
def vehicle_modify(vin: str, request: Request, body: dict = Body(...)):
    ident = require(request, "vehicle.write")
    lv, ctx = _ctx()
    v = _vidx(ctx, vin)
    st = ctx.st
    with lv.lock:
        before = INV.vehicle_dict(ctx, v)
        if any(body.get(k) for k in ("model", "variant", "colour")):
            m, var, col = body.get("model") or st.v_model[v], body.get("variant") or st.v_variant[v], body.get("colour") or st.v_colour[v]
            try:
                paint, sc = INV.catalog_check(m, var, col, body.get("tone"))
            except VinError as e:
                raise HTTPException(400, str(e))
            if sc != st.v_body[v] and st.v_slot[v] >= 0 and ctx.yard.slot_type[st.v_slot[v]] not in st.compatible_types(sc):
                raise HTTPException(409, f"{m} needs a {sc} slot; move the car first")
            INV.respec(st, v, m, var, paint)
            st.v_body[v] = sc
            tv = ctx.tracking.vehicles.get(st.vin[v]) if ctx.tracking else None
            if tv:
                tv.update(model=m, variant=var, colour=paint, body_type=sc)
        if "category" in body:
            if body["category"]:
                st.v_cat[v] = body["category"]
            else:
                st.v_cat.pop(v, None)
        INV.set_extra(ctx, st.vin[v], brand=body.get("brand"), category=body.get("category"), notes=body.get("notes"))
        after = INV.vehicle_dict(ctx, v)
        ctx.audit.record(ident.user, ident.role, "vehicle.modify", st.vin[v],
                         changed={k: [before[k], after[k]] for k in ("brand", "model", "variant", "colour", "category", "notes") if before[k] != after[k]})
        return after


@router.delete("/vehicles/{vin}")
def vehicle_remove(vin: str, request: Request, reason: str = "removed by operator", force: bool = False):
    """Remove a vehicle from the yard (debit). Promised cars need force; moving cars cannot be removed."""
    ident = require(request, "vehicle.write")
    lv, ctx = _ctx()
    v = _vidx(ctx, vin)
    with lv.lock:
        return _remove(ctx, v, reason, ident, force)


def _remove(ctx, v, reason, ident, force=False):
    st = ctx.st
    vin = st.vin[v]
    if v in ctx.busy:
        raise HTTPException(409, f"{vin} is being moved")
    if v in st.v_reserved_for and not force:
        raise HTTPException(409, f"{vin} is promised to truck {st.v_reserved_for[v]} (force to remove anyway)")
    status = int(st.v_status[v])
    if status > V_PICKED:
        raise HTTPException(409, f"{vin} already left the yard")
    s = int(st.v_slot[v])
    if status == V_PARKED:
        st.unpark(v)
    elif status == V_ASSIGNED and s >= 0:
        st.slot_res[s] = -1
        st.slot_mv[s] = st.slot_mvc[s] = -1
    st.v_status[v] = V_SHIPPED
    st.v_reserved_for.pop(v, None)
    st.preferred.pop(v, None)
    try:
        ctx.ledger.debit(vin, ctx.now_iso(), reason, user=ident.user)
    except VinError as e:
        raise HTTPException(409, str(e))
    ctx.removed[vin] = reason
    if s >= 0:
        ctx._tr_slot(s, "FREE", None)
    if ctx.tracking is not None:
        with ctx.tracking.lock:
            tv = ctx.tracking.vehicles.get(vin)
            if tv:
                tv.update(status="SHIPPED", slot_id=None, moving=False)
        ctx.publish(dict(k="loaded", vin=vin, truck_id=None, removed=True))
    ctx.audit.record(ident.user, ident.role, "vehicle.remove", vin, reason=reason, slot_id=ctx.yard.slot_ids[s] if s >= 0 else None)
    return dict(vin=vin, removed=True, reason=reason, freed_slot=ctx.yard.slot_ids[s] if s >= 0 else None,
                in_yard=ctx.ledger.in_yard())


@router.post("/vehicles/{vin}/retrieve")
def vehicle_retrieve(vin: str, request: Request, body: dict = Body(default={})):
    """Locate a VIN and plan its retrieval to a place (exit gate or a bay). execute=true with to=exit takes it out
    of the yard (ledger debit); to a bay it is staged there (status PICKED) for a truck."""
    ident = require(request, "view")
    lv, ctx = _ctx()
    v = _vidx(ctx, vin)
    st, y = ctx.st, ctx.yard
    to = body.get("to") or "exit"
    dest = _key(ctx, to)
    with lv.lock:
        s = int(st.v_slot[v])
        if st.v_status[v] != V_PARKED or s < 0:
            raise HTTPException(409, f"{vin} is not parked")
        r = ctx.net.route(("slot", y.slot_ids[s]), dest, "car")
        reloc = [y.slot_ids[b] for b in y.blockers[s] if st.slot_occ[b] >= 0]
        out = dict(vin=st.vin[v], slot_id=y.slot_ids[s], lonlat=[float(c) for c in y.slot_ll[s]], to=to, route_ok=r["ok"],
                   route_m=r.get("metres"), route_s=r.get("seconds"), path=y.path_ll(r["xy"]) if r["ok"] else None,
                   blocking_cars_in=reloc, drivers_available=len(ctx.roster.available()))
        if not body.get("execute"):
            return out
        require(request, "vehicle.write")
        if not r["ok"]:
            raise HTTPException(409, r["reason"])
        if dest[0] == "exit_gate":
            out["result"] = _remove(ctx, v, f"retrieved to {to}", ident, force=bool(body.get("force")))
        elif dest[0] == "obl_bay":
            if v in st.v_reserved_for and not body.get("force"):
                raise HTTPException(409, f"{vin} is promised to {st.v_reserved_for[v]}")
            st.unpark(v)
            ctx._tr_slot(s, "FREE", None)
            out["result"] = dict(staged_at=dest[1], status="PICKED")
            ctx.audit.record(ident.user, ident.role, "vehicle.retrieve", st.vin[v], to=to)
        else:
            raise HTTPException(400, "execute supports to=exit or to=bay:<id>")
        return out


@router.get("/ledger")
def ledger(request: Request, limit: int = 100, txn: str | None = None):
    require(request, "view")
    _, ctx = _ctx()
    return dict(totals=ctx.ledger.totals(), rows=ctx.ledger.recent(min(limit, 2000), txn))


@router.get("/ledger/reconcile")
def ledger_reconcile(request: Request):
    require(request, "view")
    lv, ctx = _ctx()
    with lv.lock:
        return INV.reconcile(ctx)


@router.post("/ledger/adjust")
def ledger_adjust(request: Request, body: dict = Body(...)):
    ident = require(request, "layout.publish")
    _, ctx = _ctx()
    ok, vin = INV.validate_vin(body.get("vin", ""))
    if not ok:
        raise HTTPException(400, vin)
    try:
        ctx.ledger.adjust(vin, int(body.get("balance", 0)), ctx.now_iso(), body.get("reason", ""), ident.user)
    except VinError as e:
        raise HTTPException(400, str(e))
    ctx.audit.record(ident.user, ident.role, "ledger.adjust", vin, balance=body.get("balance"), reason=body.get("reason"))
    return dict(vin=vin, history=ctx.ledger.history(vin))


# ---------------------------------------------------------------------------- 3D model assets
@router.post("/assets")
async def asset_upload(request: Request, scope: str, target: str, filename: str = "model.glb"):
    """Upload a glTF 2.0 model as the raw request body; scope vin | model | variant (target 'Model|Variant')."""
    ident = require(request, "vehicle.write")
    _, ctx = _ctx()
    data = await request.body()
    try:
        a = INV.save_asset(ctx, data, filename, scope, target, ident.user)
    except VinError as e:
        raise HTTPException(400, str(e))
    if scope == "vin" and a["target"] in ctx.st.vidx:
        INV.set_extra(ctx, a["target"], asset_id=a["asset_id"])
    ctx.audit.record(ident.user, ident.role, "asset.upload", a["asset_id"], scope=scope, target=a["target"], bytes=a["bytes"])
    ctx.publish(dict(k="asset", **a))
    return a


@router.get("/assets")
def asset_list(request: Request):
    require(request, "view")
    _, ctx = _ctx()
    return dict(assets=q(ctx.pcon, "SELECT * FROM assets ORDER BY uploaded_ts DESC"))


@router.get("/assets/{aid}")
def asset_get(aid: str):
    p = INV.asset_path(aid)
    if p is None:
        raise HTTPException(404)
    return FileResponse(p, media_type="model/gltf-binary" if p.suffix == ".glb" else "model/gltf+json")


# ============================================================================ sales orders and affinity
@router.get("/orders")
def orders(request: Request, status: str = "OPEN"):
    require(request, "view")
    _, ctx = _ctx()
    return dict(orders=q(ctx.pcon, "SELECT * FROM sales_orders WHERE status=? ORDER BY priority DESC, due_ts", (status,)))


@router.post("/orders")
def order_add(request: Request, body: dict = Body(...)):
    """{order_id, dealer, priority 1-3, due_ts, lines:[{model, variant?, colour?, qty}]} (real-time sales orders)."""
    ident = require(request, "orders.write")
    _, ctx = _ctx()
    oid = body.get("order_id") or f"SO{__import__('uuid').uuid4().hex[:6].upper()}"
    lines = body.get("lines") or []
    if not lines:
        raise HTTPException(400, "lines required")
    from twin.catalog import load as load_catalog
    cat = load_catalog()
    for i, ln in enumerate(lines, 1):
        if ln.get("model") not in cat.models:
            raise HTTPException(400, f"line {i}: unknown model {ln.get('model')!r}")
        if int(ln.get("qty", 0)) < 1:
            raise HTTPException(400, f"line {i}: qty must be >= 1")
        x(ctx.pcon, "INSERT OR REPLACE INTO sales_orders (order_id, line_no, dealer, model, variant, colour, qty, allocated, priority, due_ts, status) "
                    "VALUES (?,?,?,?,?,?,?,0,?,?,'OPEN')",
          (oid, i, body.get("dealer"), ln["model"], ln.get("variant"), ln.get("colour"), int(ln["qty"]),
           int(body.get("priority", 1)), body.get("due_ts")))
    ctx.audit.record(ident.user, ident.role, "order.add", oid, lines=len(lines))
    return dict(order_id=oid, lines=len(lines))


@router.delete("/orders/{oid}")
def order_cancel(oid: str, request: Request):
    ident = require(request, "orders.write")
    _, ctx = _ctx()
    x(ctx.pcon, "UPDATE sales_orders SET status='CANCELLED' WHERE order_id=?", (oid,))
    ctx.audit.record(ident.user, ident.role, "order.cancel", oid)
    return dict(order_id=oid, status="CANCELLED")


@router.get("/affinity/settings")
def affinity_settings(request: Request):
    require(request, "view")
    _, ctx = _ctx()
    return AF.settings(ctx) | dict(terms=list(AF.TERMS))


@router.put("/affinity/settings")
def affinity_settings_set(request: Request, body: dict = Body(...)):
    """Override weights, the newer-model threshold (months) and model launch dates for this session."""
    ident = require(request, "loading.plan")
    _, ctx = _ctx()
    w = body.get("weights") or {}
    for k, val in w.items():
        if k not in AF.TERMS or float(val) < 0:
            raise HTTPException(400, f"weight {k}={val}: terms {AF.TERMS}, weights >= 0")
    if "new_model_months" in body and not 0 <= float(body["new_model_months"]) <= 240:
        raise HTTPException(400, "new_model_months must be 0-240")
    ctx.affinity_override = {k: body[k] for k in ("weights", "new_model_months", "model_launch") if k in body}
    ctx.audit.record(ident.user, ident.role, "affinity.settings", "session", **ctx.affinity_override)
    return AF.settings(ctx)


@router.post("/affinity/rank")
def affinity_rank(request: Request, body: dict = Body(default={})):
    require(request, "view")
    lv, ctx = _ctx()
    bay = body.get("bay") or ctx.yard.bays[0]
    if bay not in ctx.yard.bays:
        raise HTTPException(400, f"bay must be one of {ctx.yard.bays}")
    with lv.lock:
        sc = AF.score(ctx, bay, body.get("weights"), model=body.get("model"))
        return dict(bay=bay, candidates=int(len(sc["vidx"])), weights=sc["weights"],
                    ranked=AF.ranked_rows(ctx, sc, int(body.get("limit", 50))))


# ============================================================================ drivers
@router.get("/drivers")
def drivers(request: Request):
    require(request, "view")
    lv, ctx = _ctx()
    with lv.lock:
        return dict(drivers=ctx.roster.table(), capacity=ctx.roster.capacity())


@router.post("/drivers")
def driver_add(request: Request, body: dict = Body(...)):
    ident = require(request, "driver.write")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            d = ctx.roster.add(body.get("driver_id", "").strip().upper(), body.get("name", ""), body.get("pool", "outbound"),
                               body.get("shift", "all"))
        except ValueError as e:
            raise HTTPException(400, str(e))
        ctx.audit.record(ident.user, ident.role, "driver.add", d["driver_id"], pool=d["pool"])
        return dict(driver_id=d["driver_id"], capacity=ctx.roster.capacity())


@router.put("/drivers/{driver_id}")
def driver_set(driver_id: str, request: Request, body: dict = Body(...)):
    ident = require(request, "driver.write")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            ctx.roster.set_status(driver_id, body.get("status", ""))
        except (KeyError, ValueError) as e:
            _err(e)
        ctx.audit.record(ident.user, ident.role, "driver.status", driver_id, status=body.get("status"))
        return dict(driver_id=driver_id, status=body.get("status"), capacity=ctx.roster.capacity())


@router.get("/drivers/utilisation")
def driver_util(request: Request):
    require(request, "view")
    _, ctx = _ctx()
    return dict(samples=ctx.roster.samples[-288:], drivers=ctx.roster.table())


@router.post("/drivers/schedule")
def driver_schedule(request: Request, body: dict = Body(...)):
    """Shortage-aware schedule of pending jobs over the available drivers: [{vin, priority?, load_seq?}]."""
    require(request, "view")
    lv, ctx = _ctx()
    jobs = body.get("jobs") or []
    pool = body.get("pool", "outbound")
    if pool not in ("inbound", "outbound"):
        raise HTTPException(400, "pool must be inbound or outbound")
    with lv.lock:
        n = ctx.roster.capacity()[pool]["free"]
    ws = waves(jobs, n)
    return dict(drivers_available=n, jobs=len(jobs), waves=ws, shortage=n < len(jobs),
                max_simultaneous_moves=min(n, len(jobs)))


# ============================================================================ trucks
# ============================================================================ live dashboard
@router.get("/dashboard")
def dashboard(request: Request):
    """Every headline number for the control room in one call (cars, trucks, drivers, slots, alerts, hourly flow)."""
    require(request, "view")
    lv, ctx = _ctx()
    from . import dashboard as DB
    with lv.lock:
        return DB.build(ctx)


# ============================================================================ truck builder (one truck, one car at a time)
@router.post("/trucks")
def truck_create(request: Request, body: dict = Body(default={})):
    """{truck_id?, capacity (any, default 7), bay?, eta?, carrier?, dealer?, notes?}: an empty truck."""
    ident = require(request, "truck.event")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            return ctx.trucks.create(body, ident.user)
        except (KeyError, ValueError) as e:
            _err(e)


@router.get("/trucks/{tid}")
def truck_get(tid: str, request: Request):
    require(request, "view")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            return ctx.trucks.public(ctx.trucks.get(tid))
        except KeyError as e:
            raise HTTPException(404, str(e))


@router.patch("/trucks/{tid}")
def truck_patch(tid: str, request: Request, body: dict = Body(...)):
    ident = require(request, "truck.event")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            return ctx.trucks.update(tid, body, ident.user)
        except (KeyError, ValueError) as e:
            _err(e)


@router.get("/trucks/{tid}/suggest")
def truck_suggest(tid: str, request: Request, k: int = 10, model: str = ""):
    require(request, "view")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            return ctx.trucks.suggest(tid, k, model or None)
        except KeyError as e:
            raise HTTPException(404, str(e))


@router.post("/trucks/{tid}/cars/add")
def truck_add_car(tid: str, request: Request, body: dict = Body(default={})):
    """{vin?: a named VIN, model?: best car of that model}; neither = the best car by affinity."""
    ident = require(request, "truck.event")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            return ctx.trucks.add_car(tid, body.get("vin") or None, body.get("model") or None, ident.user)
        except (KeyError, ValueError) as e:
            _err(e)


@router.delete("/trucks/{tid}/cars/{vin}")
def truck_remove_car(tid: str, vin: str, request: Request):
    ident = require(request, "truck.event")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            return ctx.trucks.remove_car(tid, vin, ident.user)
        except (KeyError, ValueError) as e:
            _err(e)


@router.get("/trucks")
def trucks(request: Request, active: bool = False):
    require(request, "view")
    lv, ctx = _ctx()
    with lv.lock:
        return dict(trucks=ctx.trucks.list(active))


@router.post("/trucks/plan")
def truck_plan(request: Request, body: dict = Body(...)):
    """{truck_id?, carrier?, capacity (7), n_cars (manual: 5, 6, 7...), bay?, eta?, lines?, weights?, dispatch?}"""
    ident = require(request, "loading.plan")
    lv, ctx = _ctx()
    with lv.lock:
        try:
            t = ctx.trucks.plan(body, ident.user)
            if body.get("dispatch"):
                t = ctx.trucks.dispatch(t["truck_id"], ident.user)
        except (KeyError, ValueError) as e:
            _err(e)
        return t


@router.post("/trucks/{tid}/{op}")
def truck_op(tid: str, op: str, request: Request, body: dict = Body(default={})):
    ident = require(request, "truck.event")        # floor operations: dispatch, car count, delay, breakdown, cancel
    lv, ctx = _ctx()
    tb = ctx.trucks
    with lv.lock:
        try:
            if op == "dispatch":
                return tb.dispatch(tid, ident.user)
            if op == "delay":
                return tb.delay(tid, float(body.get("minutes", 15)), body.get("reason", ""), ident.user)
            if op == "breakdown":
                return tb.breakdown(tid, body.get("alternative"), bool(body.get("unload", True)),
                                    body.get("reason") or "mechanical failure", ident.user)
            if op == "cancel":
                return tb.cancel(tid, ident.user)
            if op == "cars":
                return tb.set_n_cars(tid, int(body.get("n_cars", 0)), ident.user)
        except (KeyError, ValueError) as e:
            _err(e)
    raise HTTPException(404, f"unknown truck operation {op}")


# ============================================================================ conflicts, audit
@router.get("/conflicts")
def conflicts(request: Request):
    require(request, "view")
    lv, ctx = _ctx()
    with lv.lock:
        return CF.scan(ctx)


@router.get("/audit")
def audit(request: Request, action: str = "", target: str = "", user: str = "", limit: int = 200):
    require(request, "view")
    _, ctx = _ctx()
    return dict(rows=ctx.audit.list(action or None, target or None, user or None, min(limit, 2000)))


# ============================================================================ GIS layout (static geometry)
@router.get("/layout")
def layout_get(request: Request):
    require(request, "view")
    return JSONResponse(LAY.load())


@router.post("/layout/validate")
def layout_validate(request: Request, body: dict = Body(default={})):
    require(request, "view")
    try:
        return LAY.validate(body.get("fc") or LAY.load())
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/layout/diff")
def layout_diff(request: Request, body: dict = Body(...)):
    require(request, "view")
    if not isinstance(body.get("fc"), dict):
        raise HTTPException(400, "send the edited layout as {\"fc\": FeatureCollection}")
    return LAY.diff(LAY.load(), body["fc"])


@router.put("/layout")
def layout_save(request: Request, body: dict = Body(...)):
    """Save an edited layout (the editor's draft). Blocking errors are refused; publish makes it live."""
    ident = require(request, "layout.overlay")
    fc = body.get("fc")
    if not fc:
        raise HTTPException(400, "fc required")
    try:
        val = LAY.validate(fc)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not val["ok"] and not body.get("allow_errors"):
        raise HTTPException(422, dict(message=f"{val['errors']} blocking errors", issues=[i for i in val["issues"] if i["severity"] == "error"][:50]))
    d = LAY.diff(LAY.load(), fc)
    stamp = LAY.save(fc, body.get("label") or "")
    _, ctx = _ctx()
    ctx.audit.record(ident.user, ident.role, "layout.save", stamp, diff=d, label=body.get("label"),
                     override_errors=val["errors"] if not val["ok"] else 0)
    return dict(saved=True, previous=stamp, diff=d, validation=dict(ok=val["ok"], errors=val["errors"], warnings=val["warnings"]),
                published=False, note="POST /ops/layout/publish rebuilds the twin with this layout")


@router.post("/layout/publish")
def layout_publish(request: Request):
    ident = require(request, "layout.publish")
    from .runtime import publish_layout
    lv = _lv()
    res = publish_layout(lv, ident.user)
    lv.ops.audit.record(ident.user, ident.role, "layout.publish", f"{res['slots']} slots", reallocated=res["reallocated_count"],
                        unplaced=len(res["unplaced"]))
    return res


@router.post("/layout/new_lot")
def layout_new_lot(request: Request, body: dict = Body(...)):
    require(request, "layout.overlay")
    try:
        return LAY.new_lot(body.get("fc") or LAY.load(), body["zone"], body.get("zone_id"), body.get("slot_type"),
                           body.get("capacity"), body.get("name"))
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))


@router.post("/layout/crop")
def layout_crop(request: Request, body: dict = Body(...)):
    require(request, "layout.overlay")
    try:
        fc, dropped = LAY.crop(body.get("fc") or LAY.load(), body["polygon"])
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))
    return dict(fc=fc, dropped=dropped)


@router.get("/layout/export")
def layout_export(request: Request):
    require(request, "view")
    _, ctx = _ctx()
    doc = LAY.bundle(LAY.load(), ctx.overlay.doc)
    return Response(json.dumps(doc), media_type="application/json",
                    headers={"Content-Disposition": "attachment; filename=yard_layout_bundle.json"})


@router.post("/layout/import")
def layout_import(request: Request, body: dict = Body(...)):
    """Import a layout bundle (or a bare FeatureCollection): validated, saved, overlay replaced; publish=true rebuilds."""
    ident = require(request, "layout.import")
    lv, ctx = _ctx()
    try:
        fc, ov = LAY.unbundle(body.get("bundle") or body)
        val = LAY.validate(fc) if fc else None
    except ValueError as e:
        raise HTTPException(400, str(e))
    if val and not val["ok"] and not body.get("allow_errors"):
        raise HTTPException(422, dict(message=f"{val['errors']} blocking errors", issues=[i for i in val["issues"] if i["severity"] == "error"][:50]))
    out = dict(validation=dict(ok=val["ok"], errors=val["errors"], warnings=val["warnings"]) if val else None)
    if fc:
        out["diff"] = LAY.diff(LAY.load(), fc)
        out["previous"] = LAY.save(fc, "import")
    if ov:
        try:
            ctx.overlay.replace(ov)
        except ValueError as e:
            raise HTTPException(400, f"overlay: {e}")
        out["overlay_version"] = ctx.overlay.version
    ctx.audit.record(ident.user, ident.role, "layout.import", "bundle", layout=bool(fc), overlay=bool(ov))
    if body.get("publish") and fc:
        from .runtime import publish_layout
        out["published"] = publish_layout(lv, ident.user)
    elif ov:
        with lv.lock:
            out["applied"] = _apply(ctx, ident, "import")
    return out


@router.get("/layout/history")
def layout_history(request: Request):
    require(request, "view")
    return dict(versions=LAY.history())


@router.get("/layout/history/{name}")
def layout_history_get(name: str, request: Request):
    require(request, "view")
    try:
        return JSONResponse(LAY.restore(name))
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(404, str(e))
