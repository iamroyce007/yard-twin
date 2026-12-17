"""Runtime layout overlay: closures (slots, lanes, construction / restricted zones), lane rules and
temporary diversions, parking-lot (zone) capacities and slot categories. Stored in data/ops/overlay.json,
versioned, with server-side undo / redo; the static geometry (data/yard_annotations.geojson) is untouched.

Closure
  id, target: slots | lanes | area,  slot_ids, lane_ids, geometry (GeoJSON polygon, lon/lat; for area),
  kind: construction | maintenance | restricted | event | other,  mode: temporary | permanent,
  start, end (ISO, twin clock; temporary closures reopen automatically at `end`), reason,
  diversion: {lane_id: rule} applied only while the closure is active (temporary traffic diversion),
  lifted (manual reopen), created_by / created_ts.
Status at time t: lifted | scheduled (t < start) | active | expired (t >= end).
"""
from __future__ import annotations

import copy
import json
import threading
import time
import uuid
from pathlib import Path

from shapely.geometry import shape

from twin.geo import DATA, geom_to_utm

from .network import ACCESS, DIRECTIONS, Rules

OPS = DATA / "ops"
KINDS = ("construction", "maintenance", "restricted", "event", "other")
MAX_UNDO = 100


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def empty() -> dict:
    return dict(version=0, updated=None, closures=[], lane_rules={}, zone_caps={}, slot_categories={})


class Overlay:
    def __init__(self, path: Path | None = None):
        from .store import ops_dir
        self.path = Path(path or ops_dir() / "overlay.json")
        self.lock = threading.RLock()
        self.undo_stack: list[dict] = []
        self.redo_stack: list[dict] = []
        if self.path.exists():
            self.doc = json.loads(self.path.read_text())
            for k, v in empty().items():
                self.doc.setdefault(k, v)
        else:
            self.doc = empty()

    # ------------------------------------------------------------------ persistence / history
    def _commit(self, before: dict, label: str):
        self.undo_stack.append(dict(doc=before, label=label))
        del self.undo_stack[:-MAX_UNDO]
        self.redo_stack.clear()
        self._save()

    def _save(self):
        self.doc["version"] = int(self.doc.get("version", 0)) + 1
        self.doc["updated"] = _now_iso()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.doc, indent=1))
        tmp.replace(self.path)

    def mutate(self, label: str, fn):
        """Apply fn(doc) under the lock and record an undo step. Returns fn's result."""
        with self.lock:
            before = copy.deepcopy(self.doc)
            out = fn(self.doc)
            self._commit(before, label)
            return out

    def undo(self) -> str | None:
        with self.lock:
            if not self.undo_stack:
                return None
            step = self.undo_stack.pop()
            self.redo_stack.append(dict(doc=copy.deepcopy(self.doc), label=step["label"]))
            v = self.doc.get("version", 0)
            self.doc = step["doc"]
            self.doc["version"] = v
            self._save()
            return step["label"]

    def redo(self) -> str | None:
        with self.lock:
            if not self.redo_stack:
                return None
            step = self.redo_stack.pop()
            self.undo_stack.append(dict(doc=copy.deepcopy(self.doc), label=step["label"]))
            v = self.doc.get("version", 0)
            self.doc = step["doc"]
            self.doc["version"] = v
            self._save()
            return step["label"]

    def history(self) -> dict:
        return dict(undo=[s["label"] for s in self.undo_stack][::-1], redo=[s["label"] for s in self.redo_stack][::-1],
                    version=self.doc.get("version"))

    def replace(self, doc: dict, label: str = "import overlay"):
        check_doc(doc)
        self.mutate(label, lambda d: (d.clear(), d.update(copy.deepcopy(doc))))

    @property
    def version(self) -> int:
        return int(self.doc.get("version", 0))

    # ------------------------------------------------------------------ closures
    def add_closure(self, spec: dict, user: str = "system") -> dict:
        c = normalise_closure(spec, user)
        self.mutate(f"add closure {c['id']} ({c['kind']})", lambda d: d["closures"].append(c))
        return c

    def get(self, cid: str) -> dict:
        for c in self.doc["closures"]:
            if c["id"] == cid:
                return c
        raise KeyError(f"closure {cid} not found")

    def update_closure(self, cid: str, patch: dict, user: str = "system") -> dict:
        def fn(d):
            for i, c in enumerate(d["closures"]):
                if c["id"] == cid:
                    merged = dict(c, **{k: v for k, v in patch.items() if k not in ("id", "created_by", "created_ts")})
                    d["closures"][i] = normalise_closure(merged, c.get("created_by", user), keep_id=True)
                    d["closures"][i]["updated_by"] = user
                    return d["closures"][i]
            raise KeyError(f"closure {cid} not found")
        return self.mutate(f"edit closure {cid}", fn)

    def lift(self, cid: str, user: str = "system") -> dict:
        """Reopen a closure now (it stays in the file as lifted, for the audit trail)."""
        def fn(d):
            for c in d["closures"]:
                if c["id"] == cid:
                    c.update(lifted=True, lifted_by=user, lifted_ts=_now_iso())
                    return c
            raise KeyError(f"closure {cid} not found")
        return self.mutate(f"reopen closure {cid}", fn)

    def delete(self, cid: str) -> dict:
        def fn(d):
            for i, c in enumerate(d["closures"]):
                if c["id"] == cid:
                    return d["closures"].pop(i)
            raise KeyError(f"closure {cid} not found")
        return self.mutate(f"delete closure {cid}", fn)

    # ------------------------------------------------------------------ lane rules / zones / slots
    def set_lane_rule(self, lane_id: str, rule: dict | None) -> dict | None:
        if rule:
            rule = check_rule(rule)
        def fn(d):
            if rule:
                d["lane_rules"][lane_id] = rule
            else:
                d["lane_rules"].pop(lane_id, None)
            return rule
        return self.mutate(f"lane {lane_id} rule {rule or 'cleared'}", fn)

    def set_lane_rules(self, rules: dict) -> dict:
        rules = {k: check_rule(v) for k, v in rules.items() if v}
        return self.mutate(f"{len(rules)} lane rules", lambda d: d["lane_rules"].update(rules) or rules)

    def set_zone_cap(self, zone_id: str, cap: int | None):
        def fn(d):
            if cap is None:
                d["zone_caps"].pop(zone_id, None)
            else:
                if int(cap) < 0:
                    raise ValueError("capacity must be >= 0")
                d["zone_caps"][zone_id] = int(cap)
        self.mutate(f"zone {zone_id} capacity {cap}", fn)

    def set_slot_category(self, slot_ids: list[str], category: str | None):
        def fn(d):
            for s in slot_ids:
                if category:
                    d["slot_categories"][s] = category
                else:
                    d["slot_categories"].pop(s, None)
        self.mutate(f"{len(slot_ids)} slots category {category or 'general'}", fn)

    # ------------------------------------------------------------------ evaluation
    def closures_at(self, now_iso: str) -> list[dict]:
        return [dict(c, status=status(c, now_iso)) for c in self.doc["closures"]]

    def resolve(self, now_iso: str, net=None, extra: list[dict] | None = None) -> Rules:
        """Effective rules at `now_iso`. `extra`: closures to evaluate as if active (previews)."""
        r = Rules(lane={k: dict(v) for k, v in self.doc["lane_rules"].items()})
        active = [c for c in self.doc["closures"] if status(c, now_iso) == "active"] + list(extra or [])
        for c in active:
            r.closed_slots |= set(c.get("slot_ids") or [])
            r.closed_lanes |= set(c.get("lane_ids") or [])
            if c.get("geometry"):
                r.closed_polys.append(utm_poly(c["geometry"]))
            for lid, rule in (c.get("diversion") or {}).items():
                r.lane[lid] = dict(r.lane.get(lid, {}), **rule)
        return r

    def next_change(self, now_iso: str) -> str | None:
        """Earliest future start / end of any closure (when the twin must re-evaluate)."""
        ts = []
        for c in self.doc["closures"]:
            if c.get("lifted"):
                continue
            for k in ("start", "end"):
                if c.get(k) and c[k] > now_iso:
                    ts.append(c[k])
        return min(ts) if ts else None


def status(c: dict, now_iso: str) -> str:
    if c.get("lifted"):
        return "lifted"
    if c.get("start") and now_iso < c["start"]:
        return "scheduled"
    if c.get("mode") == "temporary" and c.get("end") and now_iso >= c["end"]:
        return "expired"
    return "active"


def utm_poly(geometry: dict):
    g = geom_to_utm(shape(geometry))
    if g.geom_type not in ("Polygon", "MultiPolygon") or g.is_empty:
        raise ValueError("an area closure needs a polygon")
    return g if g.is_valid else g.buffer(0)


def check_rule(rule: dict) -> dict:
    out = {}
    d = rule.get("direction")
    if d:
        if d not in DIRECTIONS:
            raise ValueError(f"direction must be one of {DIRECTIONS}")
        out["direction"] = d
    if rule.get("speed_kmh") not in (None, ""):
        sp = float(rule["speed_kmh"])
        if not 1 <= sp <= 80:
            raise ValueError("speed limit must be 1-80 km/h")
        out["speed_kmh"] = sp
    a = rule.get("access")
    if a:
        if a not in ACCESS:
            raise ValueError(f"access must be one of {ACCESS}")
        out["access"] = a
    if rule.get("allow"):
        out["allow"] = list(rule["allow"])
    return out


def normalise_closure(spec: dict, user: str, keep_id: bool = False) -> dict:
    c = dict(spec)
    if not keep_id or not c.get("id"):
        c["id"] = c.get("id") or f"C{uuid.uuid4().hex[:6].upper()}"
    c["kind"] = c.get("kind") or "construction"
    if c["kind"] not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    c["mode"] = c.get("mode") or ("temporary" if c.get("end") else "permanent")
    if c["mode"] not in ("temporary", "permanent"):
        raise ValueError("mode must be temporary or permanent")
    c["slot_ids"] = list(c.get("slot_ids") or [])
    c["lane_ids"] = list(c.get("lane_ids") or [])
    if c.get("geometry"):
        utm_poly(c["geometry"])               # validates
    c["target"] = "area" if c.get("geometry") else ("lanes" if c["lane_ids"] and not c["slot_ids"] else "slots")
    if not (c["slot_ids"] or c["lane_ids"] or c.get("geometry") or c.get("diversion")):
        raise ValueError("a closure needs slot_ids, lane_ids, a polygon geometry or lane rules (diversion)")
    if not (c["slot_ids"] or c["lane_ids"] or c.get("geometry")):
        c["target"] = "rules"                 # time-limited lane rules only (e.g. cars only for 4 h): nothing closed
    for k in ("start", "end"):
        if c.get(k):
            c[k] = str(c[k])[:19]
    if c["mode"] == "temporary" and not c.get("end"):
        raise ValueError("a temporary closure needs an end date/time")
    if c.get("start") and c.get("end") and c["end"] <= c["start"]:
        raise ValueError("end must be after start")
    if c["mode"] == "permanent":
        c["end"] = None
    c["diversion"] = {k: check_rule(v) for k, v in (c.get("diversion") or {}).items()}
    c.setdefault("reason", "")
    c.setdefault("lifted", False)
    c.setdefault("created_by", user)
    c.setdefault("created_ts", _now_iso())
    c.pop("status", None)
    return c


def check_doc(doc: dict):
    if not isinstance(doc, dict) or "closures" not in doc:
        raise ValueError("not an overlay document")
    for c in doc["closures"]:
        normalise_closure(dict(c), c.get("created_by", "import"), keep_id=True)
    for v in (doc.get("lane_rules") or {}).values():
        check_rule(v)
