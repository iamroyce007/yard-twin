"""Rule-aware road network on top of the yard graph (twin/graph.py).

The yard graph is the as-built network: lane edges in their allowed direction(s) (the one-way plan may
have removed one direction), slot / point access edges, snap and inferred bridge edges. This module keeps
every lane segment in BOTH directions, flags which directions exist as built, and rebuilds the routing
matrices from the overlay rules in a few milliseconds:

  lane rule (per lane_id)   direction  as_built | two_way | forward | reverse   (forward = digitised order)
                            speed_kmh  speed limit (edge time = length / speed)
                            access     all | car_only | truck_only | no_entry | emergency_only | restricted
                            allow      classes let onto a restricted lane (default: emergency)
  closures                  lane ids, slot ids or a polygon (construction / restricted zone): every edge
                            crossing the polygon and every slot touching it is closed

Vehicle classes: car (yard drivers), truck (car carriers), emergency. A closure (physical) stops every
class; access rules stop the classes they name; direction rules apply to everyone.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

import networkx as nx
import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components, dijkstra
from shapely.geometry import LineString, shape
from shapely.strtree import STRtree

from twin.geo import DATA, geom_to_utm

CLASSES = ("car", "truck", "emergency")
DIRECTIONS = ("as_built", "two_way", "forward", "reverse")
ACCESS = ("all", "car_only", "truck_only", "no_entry", "emergency_only", "restricted")


def access_ok(access: str, cls: str, allow=None) -> bool:
    if access in (None, "", "all"):
        return True
    if access == "car_only":
        return cls in ("car", "emergency")
    if access == "truck_only":
        return cls in ("truck", "emergency")
    if access == "no_entry":
        return False
    if access == "emergency_only":
        return cls == "emergency"
    if access == "restricted":
        return cls in (allow or ["emergency"])
    raise ValueError(f"unknown access rule {access!r}")


@dataclass
class Rules:
    """Effective rules at one moment (overlay.resolve)."""
    lane: dict = field(default_factory=dict)          # lane_id -> dict(direction, speed_kmh, access, allow)
    closed_lanes: set = field(default_factory=set)
    closed_polys: list = field(default_factory=list)  # UTM polygons
    closed_slots: set = field(default_factory=set)    # slot ids

    def signature(self) -> str:
        d = dict(lane=self.lane, cl=sorted(self.closed_lanes), cs=sorted(self.closed_slots),
                 cp=[p.wkt for p in self.closed_polys])
        return hashlib.sha1(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()[:16]


class RoadNetwork:
    def __init__(self, yard):
        self.yard = yard
        yg = yard.graph
        self.yg = yg
        G = yg.G
        self.N = len(yg.node_ids)
        lane_geoms = _lane_geoms()
        U, V, M, S, K, LID, AB, FWD, COORDS = [], [], [], [], [], [], [], [], []
        seen = set()
        for u, v, a in G.edges(data=True):
            seen.add((u, v))
        for u, v, a in G.edges(data=True):
            kind = a.get("kind", "lane")
            coords = a.get("coords") or [G.nodes[u]["xy"], G.nodes[v]["xy"]]
            fwd = None
            if kind == "lane":
                fwd = _forward(lane_geoms.get(a.get("lane_id")), coords)
            U.append(yg.index[u]); V.append(yg.index[v]); M.append(a["m"]); S.append(a["s"]); K.append(kind)
            LID.append(a.get("lane_id")); AB.append(True); FWD.append(fwd); COORDS.append(coords)
            if kind == "lane" and (v, u) not in seen:          # direction removed by the one-way plan: keep it, disabled
                U.append(yg.index[v]); V.append(yg.index[u]); M.append(a["m"]); S.append(a["s"]); K.append(kind)
                LID.append(a.get("lane_id")); AB.append(False); FWD.append(None if fwd is None else not fwd)
                COORDS.append(list(coords)[::-1])
                seen.add((v, u))
        self.eu = np.array(U, np.int64)
        self.ev = np.array(V, np.int64)
        self.em = np.array(M, float)
        self.es = np.array(S, float)
        self.ekind = np.array(K)
        self.elane = np.array([x or "" for x in LID], dtype=object)
        self.easbuilt = np.array(AB, bool)
        self.efwd = np.array([bool(x) if x is not None else True for x in FWD], bool)
        self.coords = COORDS
        self.is_lane = self.ekind == "lane"
        self.edge_of = {(int(a), int(b)): i for i, (a, b) in enumerate(zip(self.eu, self.ev))}
        self.lane_edges: dict[str, np.ndarray] = {}
        for i in np.where(self.is_lane)[0]:
            self.lane_edges.setdefault(self.elane[i], []).append(i)
        self.lane_edges = {k: np.array(v) for k, v in self.lane_edges.items()}
        self._lines = None
        self._etree = None
        self._cache: dict = {}
        self.rules = Rules()

    # ------------------------------------------------------------------ geometry helpers
    def edge_lines(self) -> list:
        if self._lines is None:
            self._lines = [LineString(c) if len(c) >= 2 and c[0] != c[-1] else LineString([c[0], (c[0][0] + 0.01, c[0][1])])
                           for c in self.coords]
            self._etree = STRtree(self._lines)
        return self._lines

    def edges_in(self, poly) -> np.ndarray:
        self.edge_lines()
        return np.asarray(self._etree.query(poly, predicate="intersects"), np.int64)

    def lanes_in(self, poly) -> list[str]:
        e = self.edges_in(poly)
        return sorted({self.elane[i] for i in e if self.is_lane[i] and self.elane[i]})

    # ------------------------------------------------------------------ rules -> edge mask / times
    def set_rules(self, rules: Rules):
        self.rules = rules

    def edge_state(self, cls: str = "car", rules: Rules | None = None):
        """(enabled mask, seconds per edge) for a vehicle class under the rules."""
        r = rules or self.rules
        key = ("state", r.signature(), cls)
        if key in self._cache:
            return self._cache[key]
        on = self.easbuilt.copy()
        sec = self.es.copy()
        for lid, rule in r.lane.items():
            idx = self.lane_edges.get(lid)
            if idx is None:
                continue
            d = rule.get("direction") or "as_built"
            if d == "two_way":
                on[idx] = True
            elif d == "forward":
                on[idx] = self.efwd[idx]
            elif d == "reverse":
                on[idx] = ~self.efwd[idx]
            elif d != "as_built":
                raise ValueError(f"unknown direction {d!r}")
            if rule.get("speed_kmh"):
                sec[idx] = self.em[idx] / (float(rule["speed_kmh"]) / 3.6)
            if not access_ok(rule.get("access") or "all", cls, rule.get("allow")):
                on[idx] = False
        for lid in r.closed_lanes:
            idx = self.lane_edges.get(lid)
            if idx is not None:
                on[idx] = False
        for poly in r.closed_polys:
            on[self.edges_in(poly)] = False
        if r.closed_slots:                                   # a closed slot cannot be entered or left
            for sid in r.closed_slots:
                n = self.yg.index.get(("slot", sid))
                if n is not None:
                    on[(self.eu == n) | (self.ev == n)] = False
        self._cache[key] = (on, sec)
        return on, sec

    def matrices(self, cls: str = "car", rules: Rules | None = None):
        r = rules or self.rules
        key = ("mat", r.signature(), cls)
        if key not in self._cache:
            on, sec = self.edge_state(cls, r)
            N = self.N
            dm = csr_matrix((self.em[on], (self.eu[on], self.ev[on])), shape=(N, N))
            ds = csr_matrix((sec[on], (self.eu[on], self.ev[on])), shape=(N, N))
            self._cache[key] = (dm, ds)
            if len(self._cache) > 64:
                self._cache.pop(next(iter(self._cache)))
        return self._cache[key]

    def sssp(self, sources, cls: str = "car", mode: str = "m", reverse: bool = False, pred: bool = False,
             rules: Rules | None = None):
        dm, ds = self.matrices(cls, rules)
        M = dm if mode == "m" else ds
        if reverse:
            M = M.T.tocsr()
        return dijkstra(M, directed=True, indices=sources, return_predecessors=pred)

    def route(self, src_key, dst_key, cls: str = "car", rules: Rules | None = None) -> dict:
        """Shortest route under the rules: metres, seconds, node path (UTM), lane ids used."""
        g = self.yg
        a, b = g.idx(src_key), g.idx(dst_key)
        dist, pred = self.sssp([a], cls, "s", pred=True, rules=rules)
        if not np.isfinite(dist[0, b]):
            return dict(ok=False, reason=f"no {cls} route from {src_key} to {dst_key} under the current rules")
        nodes, j = [], b
        while j != a and j >= 0:
            nodes.append(int(j))
            j = pred[0, j]
        nodes.append(a)
        nodes.reverse()
        on, sec = self.edge_state(cls, rules)
        metres, lanes, xy = 0.0, [], []
        for p, q in zip(nodes, nodes[1:]):
            e = self.edge_of[(p, q)]
            metres += self.em[e]
            if self.elane[e] and (not lanes or lanes[-1] != self.elane[e]):
                lanes.append(self.elane[e])
            c = self.coords[e]
            xy.extend(c if not xy else c[1:])
        return dict(ok=True, metres=round(float(metres), 1), seconds=round(float(dist[0, b]), 1), nodes=nodes,
                    lanes=lanes, xy=[(float(x), float(y)) for x, y in xy])

    def path_xy(self, src_key, dst_key, cls: str = "car") -> list:
        r = self.route(src_key, dst_key, cls)
        return r["xy"] if r["ok"] else []

    def digraph(self, cls: str = "car", rules: Rules | None = None) -> nx.DiGraph:
        """networkx view of the network under the rules (for twin.drive trajectories)."""
        r = rules or self.rules
        key = ("G", r.signature(), cls)
        if key in self._cache:
            return self._cache[key]
        on, sec = self.edge_state(cls, r)
        G0 = self.yg.G
        H = nx.DiGraph()
        H.add_nodes_from(G0.nodes(data=True))
        ids = self.yg.node_ids
        for i in np.where(on)[0]:
            u, v = ids[self.eu[i]], ids[self.ev[i]]
            a = dict(G0[u][v]) if G0.has_edge(u, v) else dict(m=float(self.em[i]), kind="lane", lane_id=self.elane[i],
                                                               coords=self.coords[i])
            a["s"] = float(sec[i])
            H.add_edge(u, v, **a)
        self._cache[key] = H
        return H

    # ------------------------------------------------------------------ reachability / validation
    def slot_reachability(self, cls: str = "car", rules: Rules | None = None) -> np.ndarray:
        """Slot can be reached from the entry gate AND can reach at least one bay."""
        y = self.yard
        e = self.yg.idx(y.entry)
        d_in = self.sssp([e], cls, rules=rules)[0]
        bays = [self.yg.idx(("obl_bay", b)) for b in y.bays]
        d_out = self.sssp(bays, cls, reverse=True, rules=rules)
        sn = y.slot_node
        return np.isfinite(d_in[sn]) & np.isfinite(d_out[:, sn]).any(0)

    def bay_distances(self, bay: str, cls: str = "car", rules: Rules | None = None) -> tuple[np.ndarray, np.ndarray]:
        """Drive metres and seconds from every slot to a bay under the rules."""
        b = self.yg.idx(("obl_bay", bay))
        dm = self.sssp([b], cls, "m", reverse=True, rules=rules)[0]
        ds = self.sssp([b], cls, "s", reverse=True, rules=rules)[0]
        sn = self.yard.slot_node
        return dm[sn], ds[sn]

    def validate(self, rules: Rules | None = None) -> dict:
        """Connectivity report under the rules: unreachable slots, gates and bays, lane dead ends."""
        y = self.yard
        r = rules or self.rules
        base = Rules()
        reach_now = self.slot_reachability("car", r)
        reach_base = self.slot_reachability("car", base)
        from .parking import closed_mask                 # closed slots are closed, not "cut off"
        lost = np.where(reach_base & ~reach_now & y.reachable & ~closed_mask(y, r))[0]
        trucks = {}
        gate = self.yg.idx(y.exit)
        d_t = self.sssp([gate], "truck", rules=r)[0]
        d_tb = self.sssp([gate], "truck", reverse=True, rules=r)[0]
        for b in y.bays:
            bi = self.yg.idx(("obl_bay", b))
            trucks[b] = dict(in_ok=bool(np.isfinite(d_t[bi])), out_ok=bool(np.isfinite(d_tb[bi])),
                             in_m=round(float(d_t[bi]), 1) if np.isfinite(d_t[bi]) else None)
        e = self.yg.idx(y.entry)
        d_c = self.sssp([e], "car", rules=r)[0]
        car_bays = {b: bool(np.isfinite(d_c[self.yg.idx(("obl_bay", b))])) for b in y.bays}
        on, _ = self.edge_state("car", r)
        lane_on = on & self.is_lane
        outdeg = np.bincount(self.eu[lane_on], minlength=self.N)
        indeg = np.bincount(self.ev[lane_on], minlength=self.N)
        lane_nodes = np.unique(np.concatenate([self.eu[self.is_lane], self.ev[self.is_lane]]))
        traps = [int(n) for n in lane_nodes if indeg[n] > 0 and outdeg[n] == 0 and not _two_way_end(self, n, on)]
        sources = [int(n) for n in lane_nodes if outdeg[n] > 0 and indeg[n] == 0 and not _two_way_end(self, n, on)]
        dm, _ = self.matrices("car", r)
        nweak, _ = connected_components(dm, directed=True, connection="weak")
        nstrong, lab = connected_components(dm, directed=True, connection="strong")
        big = int(np.bincount(lab).max()) if len(lab) else 0
        problems = []
        if len(lost):
            problems.append(f"{len(lost)} slots cut off from the entry gate or every bay")
        for b, t in trucks.items():
            if not (t["in_ok"] and t["out_ok"]):
                problems.append(f"trucks cannot {'reach' if not t['in_ok'] else 'leave'} bay {b}")
        for b, ok in car_bays.items():
            if not ok:
                problems.append(f"cars cannot reach bay {b} from the entry gate")
        if traps:
            problems.append(f"{len(traps)} one-way dead ends (a car can drive in but not out)")
        xy = self.yg.node_xy
        return dict(ok=not problems, problems=problems, slots_cut_off=[y.slot_ids[i] for i in lost[:500]],
                    slots_cut_off_count=int(len(lost)), usable_slots=int((reach_now & y.reachable).sum()),
                    trucks=trucks, car_bays=car_bays, one_way_traps=[list(map(float, xy[n])) for n in traps[:200]],
                    one_way_sources=len(sources), weak_components=int(nweak),
                    largest_strong_component_nodes=big, nodes=self.N)


def _two_way_end(net: RoadNetwork, n: int, on) -> bool:
    """A lane end that is also a slot / point access or bridge node is not a trap."""
    m = ((net.eu == n) | (net.ev == n)) & on & ~net.is_lane
    return bool(m.any())


def _lane_geoms() -> dict:
    p = DATA / "yard_annotations.geojson"
    out = {}
    for f in json.loads(p.read_text())["features"]:
        pr = f["properties"]
        if pr.get("kind") == "lane":
            try:
                out.setdefault(pr.get("lane_id"), []).append(geom_to_utm(shape(f["geometry"])))
            except Exception:  # noqa: BLE001
                continue
    return out


def _forward(geoms, coords) -> bool | None:
    if not geoms:
        return None
    a, b = coords[0], coords[-1]
    mid = LineString([a, b]).interpolate(0.5, normalized=True)
    g = min(geoms, key=lambda x: x.distance(mid))
    from shapely.geometry import Point
    return g.project(Point(b)) >= g.project(Point(a))
