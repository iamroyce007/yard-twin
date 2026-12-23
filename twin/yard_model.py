"""Yard model: the twin's static layer, built from data/yard_annotations.geojson only.

  python -m twin.yard_model          build + validate + capacity summary -> data/twin/

Holds slots (UTM polygons, centroids, type, zone, confidence status), lanes, obstructions, gates,
bays, Stop 1 / inspection; the routing graph (twin.graph); precomputed distance tables; the
blocking model; capacity and validation reports. Cached as data/twin/yard_model.pkl keyed by the
annotation file's hash, so engines and the simulator load it in well under a second.
"""
from __future__ import annotations

import hashlib
import json
import pickle
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import LineString, Point, shape
from shapely.ops import unary_union
from shapely.strtree import STRtree

from . import graph as G_
from .geo import DATA, config, geom_to_utm, utm_to_ll

OUT = DATA / "twin"
ANN = DATA / "yard_annotations.geojson"
TYPES = ("SUV", "SEDAN", "HATCHBACK")
# a car may go into a slot of its own type or, flagged, a larger one
COMPATIBLE = {"HATCHBACK": ["HATCHBACK", "SEDAN", "SUV"], "SEDAN": ["SEDAN", "SUV"], "SUV": ["SUV"]}


@dataclass
class YardModel:
    slot_ids: list
    slot_zone: np.ndarray
    slot_type: np.ndarray
    slot_status_conf: np.ndarray
    slot_xy: np.ndarray            # UTM centroids
    slot_ll: np.ndarray            # lon, lat
    slot_polys: list               # UTM polygons
    slot_heading: np.ndarray       # bearing of the car axis
    zones: dict                    # zone_id -> dict(name, slot_type, poly)
    points: dict                   # ('obl_bay','B1') -> (x, y) ...
    bays: list                     # bay ids
    entry: tuple                   # key
    exit: tuple
    graph: G_.YardGraph
    slot_node: np.ndarray          # graph index per slot
    # distance tables (rows = bays)
    drive_slot_to_bay_m: np.ndarray
    drive_slot_to_bay_s: np.ndarray
    walk_bay_to_slot_m: np.ndarray
    drive_entry_to_slot_m: np.ndarray
    drive_entry_to_slot_s: np.ndarray
    dist_to_obl_m: np.ndarray      # min over bays
    blockers: list                 # slot index -> list of slot indices blocking its exit
    blocks: list                   # slot index -> list of slot indices it blocks
    neighbours: np.ndarray         # (S, k) adjacent slots (same row first), -1 padded
    reachable: np.ndarray
    report: dict = field(default_factory=dict)
    ann_hash: str = ""
    walk_entry_to_slot_m: np.ndarray | None = None
    overlap_dropped: np.ndarray | None = None                   # slot overlaps a better slot by > 20 %: not usable
    truck_gate_to_bay_m: dict = field(default_factory=dict)     # trucks use the exit gate both ways
    bay_to_truck_gate_m: dict = field(default_factory=dict)

    # ------------------------------------------------------------ helpers
    @property
    def n_slots(self) -> int:
        return len(self.slot_ids)

    def slot_index(self) -> dict:
        if not hasattr(self, "_si"):
            self._si = {s: i for i, s in enumerate(self.slot_ids)}
        return self._si

    def bay_index(self, bay_id: str) -> int:
        return self.bays.index(bay_id)

    def route(self, src_key, dst_key, mode: str = "drive_m") -> tuple[float, list]:
        g = self.graph
        a, b = g.idx(src_key), g.idx(dst_key)
        dist, pred = g.sssp([a], mode, pred=True)
        return float(dist[0, b]), g.path_xy(pred[0], a, b)

    def path_ll(self, xy: list) -> list:
        if not xy:
            return []
        lon, lat = utm_to_ll(np.array([p[0] for p in xy]), np.array([p[1] for p in xy]))
        return [[round(float(a), 7), round(float(b), 7)] for a, b in zip(lon, lat)]


GRAPH_VERSION = 2       # bump when twin/graph.py changes how the network is built (2: lanes clipped out of slots)


def _hash() -> str:
    # the cached model (data/twin/yard_model.pkl) is rebuilt when the annotations, the graph settings or the
    # graph code version change
    extra = json.dumps([GRAPH_VERSION, config().get("graph", {})], sort_keys=True).encode()
    return hashlib.sha1(ANN.read_bytes() + extra).hexdigest()[:12]


def _heading(poly) -> float:
    cs = np.array(poly.exterior.coords)[:4]
    e1, e2 = cs[1] - cs[0], cs[2] - cs[1]
    e = e1 if np.hypot(*e1) >= np.hypot(*e2) else e2
    return float(np.degrees(np.arctan2(e[0], e[1])) % 180)


def one_way_on() -> bool:
    return bool(config().get("drive", {}).get("use_one_way_proposal", False))


def build() -> YardModel:
    t0 = time.time()
    cfg = config()
    fc = json.loads(ANN.read_text())
    by = defaultdict(list)
    for f in fc["features"]:
        by[f["properties"]["kind"]].append(f)
    boundary = unary_union([geom_to_utm(shape(f["geometry"])) for f in by["yard_boundary"]])
    obstructions = unary_union([geom_to_utm(shape(f["geometry"])) for f in by["obstruction"]]) if by["obstruction"] else None
    zones = {}
    for f in by["parking_zone"]:
        p = f["properties"]
        zones[p["zone_id"]] = dict(name=p.get("zone_name", p["zone_id"]), slot_type=p.get("slot_type_plan", p.get("slot_type")),
                                   poly=geom_to_utm(shape(f["geometry"])))
    slots = []
    for f in by["slot"]:
        p = f["properties"]
        g = geom_to_utm(shape(f["geometry"]))
        st = p.get("slot_type", "SEDAN")
        if st not in TYPES:
            st = "SEDAN"
        conf = "manual" if p.get("edited") else p.get("confidence_status", "unverified")
        slots.append(dict(slot_id=p["slot_id"], zone_id=p.get("zone_id", "ZU"), slot_type=st, conf=conf, poly=g,
                          centroid=g.centroid.coords[0], ll=shape(f["geometry"]).centroid.coords[0], row=p.get("row")))
    # unique ids
    seen = Counter()
    for s in slots:
        seen[s["slot_id"]] += 1
        if seen[s["slot_id"]] > 1:
            s["slot_id"] = f"{s['slot_id']}~{seen[s['slot_id']]}"
    lanes = []
    for f in by["lane"]:
        p = f["properties"]
        g = geom_to_utm(shape(f["geometry"]))
        if g.geom_type != "LineString" or g.length < 0.5:
            continue
        lanes.append(dict(geom=g, direction=p.get("direction", "two_way"),
                          speed_kmh=float(p.get("speed_kmh") or cfg["lanes"]["default_speed_kmh"]), lane_id=p.get("lane_id", "L?")))
    pts = []
    for kind in ("entry_gate", "exit_gate", "obl_bay", "inspection_point", "stop_1"):
        for i, f in enumerate(by[kind]):
            p = f["properties"]
            ident = p.get("bay_id") or p.get("gate_id") or f"{kind}{i + 1}"
            xy = geom_to_utm(shape(f["geometry"])).coords[0]
            pts.append(dict(key=(kind, ident), xy=xy))
    gcfg = cfg.get("graph", {})
    yg = G_.build(lanes, slots, pts, obstructions, gcfg)
    if one_way_on():                      # one-way circulation plan (twin/oneway.py), default since 2026-12-10
        from twin.oneway import apply
        yg = apply(yg, next(p["key"] for p in pts if p["key"][0] == "entry_gate"))
    # parked-car footprints for twin/drive.py (trajectories keep to the middle of the aisle)
    yg.G.graph["slot_obs"] = [s["poly"].buffer(-0.4) for s in slots]
    S = len(slots)
    slot_node = np.array([yg.idx(("slot", s["slot_id"])) for s in slots])
    bays = sorted(p["key"][1] for p in pts if p["key"][0] == "obl_bay")
    entry = next(p["key"] for p in pts if p["key"][0] == "entry_gate")
    exit_ = next(p["key"] for p in pts if p["key"][0] == "exit_gate")
    bay_nodes = [yg.idx(("obl_bay", b)) for b in bays]
    # slot -> bay (drive): reverse Dijkstra from each bay
    d_rev_m = yg.sssp(bay_nodes, "drive_m", reverse=True)
    d_rev_s = yg.sssp(bay_nodes, "drive_s", reverse=True)
    d_walk = yg.sssp(bay_nodes, "walk_m")
    e_idx = yg.idx(entry)
    d_e_m = yg.sssp([e_idx], "drive_m")[0]
    d_e_s = yg.sssp([e_idx], "drive_s")[0]
    x_idx = yg.idx(exit_)
    drive_slot_to_bay_m = d_rev_m[:, slot_node]
    reachable = np.isfinite(d_e_m[slot_node]) & np.isfinite(drive_slot_to_bay_m).any(0)
    dist_to_obl = np.where(np.isfinite(drive_slot_to_bay_m), drive_slot_to_bay_m, np.inf).min(0)

    # ---------------- blocking model: slots crossed by the straight exit path (centroid -> access point)
    polys = [s["poly"] for s in slots]
    shrunk = [p.buffer(-0.35) for p in polys]
    tree = STRtree(shrunk)
    blockers = [[] for _ in range(S)]
    blocks = [[] for _ in range(S)]
    for i, s in enumerate(slots):
        node = ("slot", s["slot_id"])
        nb = [v for v in yg.G.successors(node) if yg.G[node][v]["kind"] == "access"]
        if not nb:
            continue
        ap = yg.G.nodes[nb[0]]["xy"]
        line = LineString([s["centroid"], ap])
        if line.length < 0.5:
            continue
        for j in tree.query(line, predicate="intersects"):
            if j != i:
                blockers[i].append(int(j))
                blocks[int(j)].append(i)
    # ---------------- neighbours (for zone-mixing): 6 nearest within 6 m
    from scipy.spatial import cKDTree
    xy = np.array([s["centroid"] for s in slots])
    dd, kk = cKDTree(xy).query(xy, k=7, distance_upper_bound=6.0)
    neigh = np.where(np.isfinite(dd[:, 1:]), kk[:, 1:], -1)
    neigh[neigh >= S] = -1

    m = YardModel(
        slot_ids=[s["slot_id"] for s in slots], slot_zone=np.array([s["zone_id"] for s in slots]),
        slot_type=np.array([s["slot_type"] for s in slots]), slot_status_conf=np.array([s["conf"] for s in slots]),
        slot_xy=xy, slot_ll=np.array([s["ll"] for s in slots]), slot_polys=polys,
        slot_heading=np.array([_heading(p) for p in polys]), zones=zones,
        points={p["key"]: p["xy"] for p in pts}, bays=bays, entry=entry, exit=exit_, graph=yg, slot_node=slot_node,
        drive_slot_to_bay_m=drive_slot_to_bay_m, drive_slot_to_bay_s=d_rev_s[:, slot_node],
        walk_bay_to_slot_m=d_walk[:, slot_node], drive_entry_to_slot_m=d_e_m[slot_node],
        drive_entry_to_slot_s=d_e_s[slot_node], dist_to_obl_m=dist_to_obl, blockers=blockers, blocks=blocks,
        neighbours=neigh, reachable=reachable, ann_hash=_hash())
    # overlapping slots (imagery layouts from different methods/dates can overlap): keep the better one
    m.overlap_dropped = overlap_drop(polys, m.slot_status_conf)
    m.reachable = reachable & ~m.overlap_dropped
    # bay <-> exit / entry
    bay_exit = {b: float(yg.sssp([yg.idx(("obl_bay", b))], "drive_m")[0, x_idx]) for b in bays}
    m.walk_entry_to_slot_m = yg.sssp([e_idx], "walk_m")[0][slot_node]
    d_x = yg.sssp([x_idx], "drive_m")[0]
    m.truck_gate_to_bay_m = {b: float(d_x[yg.idx(("obl_bay", b))]) for b in bays}
    m.bay_to_truck_gate_m = bay_exit
    entry_bay = {b: float(d_e_m[yg.idx(("obl_bay", b))]) for b in bays}
    m.report = dict(
        built=time.strftime("%Y-%m-%dT%H:%M:%S"), seconds=round(time.time() - t0, 1), annotations=m.ann_hash,
        graph=yg.report, slots=S, reachable=int(m.reachable.sum()), overlap_dropped=int(m.overlap_dropped.sum()), unreachable=[m.slot_ids[i] for i in np.where(~reachable)[0]],
        boundary_area_m2=round(boundary.area), bays=bays, entry=list(entry), exit=list(exit_),
        bay_to_exit_m=bay_exit, entry_to_bay_m=entry_bay,
        blocked_slots=int(sum(1 for b in blockers if b)), max_blockers=int(max((len(b) for b in blockers), default=0)),
        capacity=capacity(m))
    return m


CONF_RANK = {"manual": 3, "confirmed": 2, "probable": 1, "unverified": 0}


def overlap_drop(polys, conf, min_frac: float = 0.2) -> np.ndarray:
    """Greedy: for every pair of slots overlapping by more than `min_frac` of the smaller one, drop the
    lower-confidence slot (ties: the one with more overlaps, then the later id)."""
    import shapely
    P = np.array(polys, dtype=object)
    a, b = shapely.STRtree(P).query(P, predicate="intersects")
    k = a < b
    a, b = a[k], b[k]
    ar = shapely.area(P)
    frac = shapely.area(shapely.intersection(P[a], P[b])) / np.minimum(ar[a], ar[b])
    a, b = a[frac > min_frac], b[frac > min_frac]
    deg = np.bincount(np.concatenate([a, b]), minlength=len(P))
    rank = np.array([CONF_RANK.get(str(c), 0) for c in conf])
    drop = np.zeros(len(P), bool)
    for i, j in sorted(zip(a.tolist(), b.tolist()), key=lambda ij: -max(deg[ij[0]], deg[ij[1]])):
        if drop[i] or drop[j]:
            continue
        key = lambda x: (rank[x], -deg[x], -x)  # noqa: E731
        drop[min((i, j), key=key)] = True
    return drop


def capacity(m: YardModel) -> dict:
    by_type = Counter(m.slot_type.tolist())
    by_zone = defaultdict(Counter)
    by_conf = defaultdict(Counter)
    for z, t, c in zip(m.slot_zone, m.slot_type, m.slot_status_conf):
        by_zone[z][t] += 1
        by_conf[c][t] += 1
    ok = np.isin(m.slot_status_conf, ["confirmed", "probable", "manual"])
    return dict(total=m.n_slots, by_type=dict(by_type),
                by_zone={z: dict(c, total=sum(c.values())) for z, c in sorted(by_zone.items())},
                by_confidence={k: dict(v, total=sum(v.values())) for k, v in by_conf.items()},
                confirmed_or_probable=int(ok.sum()),
                confirmed_or_probable_by_type=dict(Counter(m.slot_type[ok].tolist())),
                reachable_by_type=dict(Counter(m.slot_type[m.reachable].tolist())),
                usable=int(m.reachable.sum()),
                overlap_dropped=int(m.overlap_dropped.sum()) if m.overlap_dropped is not None else 0,
                overlap_dropped_by_type=dict(Counter(m.slot_type[m.overlap_dropped].tolist())) if m.overlap_dropped is not None else {})


def load(rebuild: bool = False) -> YardModel:
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / "yard_model.pkl"
    if p.exists() and not rebuild:
        with open(p, "rb") as f:
            m = pickle.load(f)
        if m.ann_hash == _hash() and bool(m.graph.report.get("one_way")) == one_way_on():
            return m
    m = build()
    with open(p, "wb") as f:
        pickle.dump(m, f, protocol=pickle.HIGHEST_PROTOCOL)
    (OUT / "validation.json").write_text(json.dumps(m.report, indent=2, default=str))
    return m


def main():
    import twin.yard_model as ym          # pickle the class under its module path, not __main__
    m = ym.load(rebuild=True)
    r = m.report
    print(f"[yard] {r['slots']} slots, {r['reachable']} reachable, {len(r['unreachable'])} unreachable; "
          f"graph {r['graph']['nodes']} nodes / {r['graph']['edges']} edges, {r['graph']['bridges_inferred']} bridges, "
          f"{r['graph']['weak_components']} components ({r['seconds']} s)")
    print(f"[yard] capacity by type {r['capacity']['by_type']}; confirmed/probable {r['capacity']['confirmed_or_probable']}")
    print(f"[yard] blocked slots {r['blocked_slots']} (max blockers {r['max_blockers']}); bays {m.bays}; "
          f"bay->exit {r['bay_to_exit_m']}")


if __name__ == "__main__":
    main()
