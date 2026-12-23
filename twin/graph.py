"""Yard routing graph (UTM metres).

Nodes: lane vertices / junctions, slot nodes, gates, OBL bays, inspection point, Stop 1.
Edges: lane segments (directed when a lane is one_way, in its digitised direction), slot access
edges (slot centroid <-> its access point on the nearest lane), point access edges, and inferred
bridge edges that join disconnected lane pieces (flagged `inferred`).

Lane noding: every lane is split at crossings with other lanes, at points where another lane's end
comes within `snap_m`, and at slot / point access points. Segments running through an obstruction
(more than 3 m inside its outline) for more than `obstruction_tol_m` are removed. Lanes that run through parking slots (a car on them would drive over parked cars; mostly OSM service
ways traced across the rows) are clipped first: when more than `slot_tol_m` of a lane runs deep inside slots (over 1 m from
their edges: a lane that only grazes the end of a row stays whole), the parts inside the slots (grown by 0.3 m)
are cut out; pieces shorter than 2 m, and pieces under 15 m cut at both ends with parked cars on both sides
(gaps inside a block), are dropped. Inferred
bridges and slot access edges avoid slots too.

Fast queries use a scipy CSR matrix (Dijkstra in C); networkx is kept for inspection.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import networkx as nx
import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components, dijkstra
from shapely.geometry import LineString, Point
from shapely.ops import substring
from shapely.strtree import STRtree

ACCESS_SPEED_KMH = 5.0
WALK_MS = 1.4


@dataclass
class YardGraph:
    G: nx.DiGraph
    node_xy: np.ndarray                       # (N,2) UTM
    node_ids: list                            # node key per index
    index: dict                               # key -> index
    drive_s: csr_matrix                       # directed, seconds at lane speed
    drive_m: csr_matrix                       # directed, metres
    walk_m: csr_matrix                        # undirected, metres (pedestrians ignore one-way)
    report: dict = field(default_factory=dict)

    # ---------------------------------------------------------------- queries
    def idx(self, key) -> int:
        return self.index[key]

    def sssp(self, sources, mode: str = "drive_m", reverse: bool = False, pred: bool = False):
        M = getattr(self, mode)
        if reverse:
            M = M.T.tocsr()
        return dijkstra(M, directed=True, indices=sources, return_predecessors=pred)

    def path_xy(self, pred_row: np.ndarray, src: int, dst: int) -> list[tuple[float, float]]:
        out, j = [], dst
        while j != src and j >= 0:
            out.append(j)
            j = pred_row[j]
        if j != src:
            return []
        out.append(src)
        out.reverse()
        return [tuple(self.node_xy[k]) for k in out]


def _key(x: float, y: float) -> tuple[float, float]:
    return (round(x, 1), round(y, 1))


def clip_lanes(lanes: list[dict], slot_polys: list, slot_tol: float = 1.0) -> tuple[list[dict], float]:
    """Cut lanes out of parking slots (any metric frame: UTM for routing, local ENU for the 3D world).
    lanes: dicts with `geom` (LineString) and any other keys, which are copied to every kept piece.
    A lane with more than `slot_tol` m deep inside slots (over 1 m from their edges) loses its parts inside
    the slots grown by 0.3 m; pieces under 2 m, and pieces under 15 m cut at both ends with parked cars on
    both sides, are dropped. Kept pieces carry `cut_ends` (0 / -1: that end stops at a parked car) and
    `clipped` (True if the lane was cut). Returns (lanes, metres removed). Used by the routing graph, the
    2D map (/yard/static) and the 3D world (recon/world.py, recon/markings.py), so all show the same roads."""
    from shapely.ops import unary_union
    from shapely.prepared import prep
    deep = unary_union([p.buffer(-1.0) for p in slot_polys])     # well inside a slot, not grazing its end
    cut = unary_union([p.buffer(0.3) for p in slot_polys])
    deep_prep = prep(deep)
    edge = cut.boundary
    kept, clipped_m = [], 0.0
    for ln in lanes:
        g = ln["geom"]
        if not deep_prep.intersects(g) or g.intersection(deep).length <= slot_tol:
            kept.append(ln)
            continue
        rest = g.difference(cut)
        clipped_m += g.length - rest.length
        for part in getattr(rest, "geoms", [rest]):
            if part.geom_type != "LineString" or part.length < 2.0:
                continue
            ends = {q for q in (0, -1) if Point(part.coords[q]).distance(edge) < 0.05}
            # a short piece cut at both ends lies between parked cars (inside a block): not a road
            if len(ends) == 2 and part.length < 15.0:
                zone = part.buffer(2.5)
                if zone.intersection(cut).area > 0.55 * zone.area:
                    continue
            # ends cut at a parked car are dead ends: they must not snap across the gap (through the car)
            kept.append(dict(ln, geom=part, cut_ends=ends, clipped=True))
    return kept, clipped_m


def build(lanes: list[dict], slots: list[dict], points: list[dict], obstructions, cfg: dict) -> YardGraph:
    """lanes: dict(geom=LineString utm, direction, speed_kmh, lane_id)
    slots:  dict(slot_id, centroid=(x,y), poly)
    points: dict(key=('gate','G2') etc, xy=(x,y))"""
    snap_m = cfg.get("snap_m", 4.0)
    obs_tol = cfg.get("obstruction_tol_m", 2.0)
    max_access = cfg.get("max_access_m", 45.0)
    bridge_max = cfg.get("bridge_max_m", 80.0)
    slot_tol = cfg.get("slot_tol_m", 1.0)
    slot_block, clipped_m = None, 0.0
    if slots and "poly" in slots[0] and slot_tol is not None:
        from shapely.ops import unary_union
        slot_block = unary_union([s["poly"].buffer(-0.35) for s in slots])
        lanes, clipped_m = clip_lanes(lanes, [s["poly"] for s in slots], slot_tol)
    lane_geoms = [l["geom"] for l in lanes]
    tree = STRtree(lane_geoms)
    splits: list[list[float]] = [[0.0, g.length] for g in lane_geoms]
    extra_edges = []        # (keyA, keyB, length, kind, speed)

    # crossings
    for i, g in enumerate(lane_geoms):
        for j in tree.query(g, predicate="intersects"):
            if j <= i:
                continue
            inter = g.intersection(lane_geoms[j])
            for p in getattr(inter, "geoms", [inter]):
                if p.geom_type == "Point":
                    splits[i].append(g.project(p))
                    splits[j].append(lane_geoms[j].project(p))
    # end snapping
    for i, g in enumerate(lane_geoms):
        for q in (0, -1):
            if q in lanes[i].get("cut_ends", ()):
                continue
            end = Point(g.coords[q])
            for j in tree.query(end.buffer(snap_m)):
                if j == i:
                    continue
                h = lane_geoms[j]
                d = h.distance(end)
                if d <= snap_m:
                    s = h.project(end)
                    splits[j].append(s)
                    p = h.interpolate(s)
                    if d > 0.05:
                        extra_edges.append((_key(end.x, end.y), _key(p.x, p.y), d, "snap", lanes[i]["speed_kmh"]))
    # slot and point access
    access = []                   # (kind, id, (x,y), lane_idx, s, dist)
    # a car leaves its slot towards the lane it can reach crossing the fewest other slots
    spolys = [s["poly"].buffer(-0.35) for s in slots] if slots and "poly" in slots[0] else []
    stree = STRtree(spolys) if spolys else None
    for si, s in enumerate(slots):
        c = Point(s["centroid"])
        cand = tree.query(c.buffer(max_access))
        if len(cand) == 0:
            access.append(("slot", s["slot_id"], s["centroid"], None, None, None))
            continue
        cand = sorted(cand, key=lambda k: lane_geoms[k].distance(c))[:6]

        def cost(k):
            g = lane_geoms[k]
            p = g.interpolate(g.project(c))
            d = g.distance(c)
            if stree is None or d < 0.5:
                return (0, d)
            crossed = [q for q in stree.query(LineString([c, p]), predicate="intersects") if q != si]
            return (len(crossed), d)
        j = min(cand, key=cost)
        d = lane_geoms[j].distance(c)
        sp = lane_geoms[j].project(c)
        splits[j].append(sp)
        access.append(("slot", s["slot_id"], s["centroid"], j, sp, d))
    for p in points:
        c = Point(p["xy"])
        j = int(np.argmin([g.distance(c) for g in lane_geoms]))
        sp = lane_geoms[j].project(c)
        splits[j].append(sp)
        access.append(("point", p["key"], p["xy"], j, sp, lane_geoms[j].distance(c)))

    G = nx.DiGraph()
    removed = 0
    obs_prep = obstructions if obstructions is not None and not obstructions.is_empty else None
    if obs_prep is not None:
        # a road along a building's wall (the traced outline is never exact) is not blocked by it: only running
        # well inside (over 3 m from the outline) counts
        inner = obs_prep.buffer(-3.0)
        obs_prep = inner if not inner.is_empty else obs_prep
    for i, g in enumerate(lane_geoms):
        ds = sorted(set(round(v, 2) for v in splits[i]))
        sp = lanes[i]["speed_kmh"]
        one_way = lanes[i]["direction"] == "one_way"
        for a, b in zip(ds, ds[1:]):
            if b - a < 0.05:
                continue
            seg = substring(g, a, b)
            if obs_prep is not None and seg.intersection(obs_prep).length > obs_tol:
                removed += 1
                continue
            pa, pb = seg.coords[0], seg.coords[-1]
            ka, kb = _key(*pa), _key(*pb)
            if ka == kb:
                continue
            attrs = dict(m=seg.length, s=seg.length / (sp / 3.6), kind="lane", lane_id=lanes[i]["lane_id"],
                         coords=[tuple(map(float, c)) for c in seg.coords])
            G.add_edge(ka, kb, **attrs)
            if not one_way:
                G.add_edge(kb, ka, **dict(attrs, coords=attrs["coords"][::-1]))
    for ka, kb, d, kind, sp in extra_edges:
        for u, v in ((ka, kb), (kb, ka)):
            G.add_edge(u, v, m=d, s=d / (sp / 3.6), kind=kind, coords=[u, v])
    unattached = []
    for kind, ident, xy, j, sp_, d in access:
        node = ("slot", ident) if kind == "slot" else ident
        G.add_node(node, xy=tuple(xy), kind=kind if kind == "slot" else ident[0])
        if j is None:
            unattached.append(ident)
            continue
        p = lane_geoms[j].interpolate(sp_)
        k = _key(p.x, p.y)
        dd = max(d, 0.5)
        for u, v in ((node, k), (k, node)):
            G.add_edge(u, v, m=dd, s=dd / (ACCESS_SPEED_KMH / 3.6), kind="access",
                       coords=[tuple(xy), (p.x, p.y)] if u == node else [(p.x, p.y), tuple(xy)])
    for n in G.nodes:
        if "xy" not in G.nodes[n]:
            G.nodes[n]["xy"] = n
            G.nodes[n]["kind"] = "lane"

    # bridge disconnected lane pieces to the main component
    bridges = 0
    for _ in range(60):
        comps = sorted(nx.weakly_connected_components(G), key=len, reverse=True)
        if len(comps) <= 1:
            break
        main = comps[0]
        main_lane = [n for n in main if G.nodes[n]["kind"] == "lane"]
        mxy = np.array([G.nodes[n]["xy"] for n in main_lane])
        from scipy.spatial import cKDTree
        kd = cKDTree(mxy)
        joined = False
        for comp in comps[1:]:
            cl = [n for n in comp if G.nodes[n]["kind"] == "lane"]
            if not cl:
                continue
            cxy = np.array([G.nodes[n]["xy"] for n in cl])
            kk = min(12, len(main_lane))
            d, k = kd.query(cxy, k=kk)
            d, k = d.reshape(len(cl), kk), k.reshape(len(cl), kk)
            ok = None
            order = np.argsort(d, axis=None)
            for flat in order[:400]:
                a, b = divmod(int(flat), kk)
                if d[a, b] > bridge_max:
                    break
                u, v = cl[a], main_lane[k[a, b]]
                ln = LineString([G.nodes[u]["xy"], G.nodes[v]["xy"]])
                if obs_prep is not None and ln.intersection(obs_prep).length > obs_tol:
                    continue
                if slot_block is not None and ln.intersection(slot_block).length > slot_tol:
                    continue
                ok = (u, v, float(d[a, b]))
                break
            if ok is None:
                continue
            u, v, dist = ok
            for p, q in ((u, v), (v, u)):
                G.add_edge(p, q, m=dist, s=dist / (10 / 3.6), kind="bridge", inferred=True,
                           coords=[G.nodes[p]["xy"], G.nodes[q]["xy"]])
            bridges += 1
            joined = True
        if not joined:
            break

    rep = dict(lane_edges_removed_by_obstructions=removed, lane_m_clipped_through_slots=round(clipped_m, 1) if slot_block is not None else 0, bridges_inferred=bridges, slots_without_lane=unattached,
               snap_edges=len(extra_edges))
    return from_digraph(G, rep)


def from_digraph(G: nx.DiGraph, rep: dict | None = None) -> YardGraph:
    """Index a finished DiGraph into CSR matrices (also used after applying a one-way plan)."""
    ids = list(G.nodes)
    index = {n: i for i, n in enumerate(ids)}
    xy = np.array([G.nodes[n]["xy"] for n in ids], float)
    r, c, m, s = [], [], [], []
    for u, v, a in G.edges(data=True):
        r.append(index[u]); c.append(index[v]); m.append(a["m"]); s.append(a["s"])
    N = len(ids)
    drive_m = csr_matrix((m, (r, c)), shape=(N, N))
    drive_s = csr_matrix((s, (r, c)), shape=(N, N))
    walk = drive_m.maximum(drive_m.T).tocsr()
    ncomp, lab = connected_components(drive_m, directed=True, connection="weak")
    rep = dict(rep or {}, nodes=N, edges=G.number_of_edges(), weak_components=int(ncomp))
    return YardGraph(G, xy, ids, index, drive_s, drive_m, walk, rep)
