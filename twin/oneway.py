"""One-way circulation proposal (user request at checkpoint 1: "create a one way route").

Method (Robbins 1939): a connected road network can be made one-way everywhere and still let every
point reach every other point exactly when it has no bridge (a segment whose removal disconnects it).
A depth-first search gives such an orientation: tree segments point away from the start, every other
segment points back towards it. Bridges, snap links and inferred links stay two-way.

The proposal is NOT applied to the yard: it is written to data/routing/one_way_proposal.geojson for
review and can be switched on for routing with config drive.use_one_way_proposal or /route?one_way=1.
Report: share of lane length made one-way, strong connectivity, and the detour cost on sample trips.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

import networkx as nx

from twin.geo import utm_to_ll

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "routing" / "one_way_proposal.geojson"


def orient(G: nx.DiGraph, start=None) -> tuple[set, set]:
    """Returns (one_way directed lane edges, two_way undirected lane edges as frozensets)."""
    lane_nodes = [n for n in G.nodes if G.nodes[n].get("kind") == "lane"]
    U = nx.Graph()
    U.add_nodes_from(lane_nodes)
    for u, v, a in G.edges(data=True):
        if u in U and v in U and u != v:
            k = U.get_edge_data(u, v)
            if k is None:
                U.add_edge(u, v, kinds={a["kind"]})
            else:
                k["kinds"].add(a["kind"])
    bridges = {frozenset(e) for e in nx.bridges(U)}
    keep2 = {frozenset((u, v)) for u, v, a in U.edges(data=True) if a["kinds"] != {"lane"}} | bridges
    one, seen, done = set(), set(), set()
    for comp in sorted(nx.connected_components(U), key=len, reverse=True):
        root = start if start in comp else next(iter(comp))
        seen.add(root)
        stack = [(root, iter(_order(U, None, root)))]
        while stack:
            u, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                continue
            e = frozenset((u, nxt))
            if e in done:
                continue
            done.add(e)
            if e not in keep2:
                one.add((u, nxt))
            if nxt not in seen:
                seen.add(nxt)
                stack.append((nxt, iter(_order(U, u, nxt))))
    two = {e for e in done if e in keep2}
    return one, two


def _order(U, prev, n):
    """Neighbours of n, straightest continuation first (so the search runs along an aisle to its end,
    then turns into the next one: neighbouring aisles end up in alternating directions)."""
    nb = list(U[n])
    if prev is None:
        return nb
    import math
    (px, py), (x, y) = prev, n
    h0 = math.atan2(y - py, x - px)

    def turn(m):
        d = abs(math.atan2(m[1] - y, m[0] - x) - h0) % (2 * math.pi)
        return min(d, 2 * math.pi - d)
    return sorted(nb, key=turn)


def root_near(G: nx.DiGraph, key) -> tuple:
    """Lane node nearest a graph node (the entry gate): the search starts there."""
    lane = [n for n in G.nodes if G.nodes[n].get("kind") == "lane"]
    ex, ey = G.nodes[key]["xy"]
    return min(lane, key=lambda n: (n[0] - ex) ** 2 + (n[1] - ey) ** 2)


def apply(yg, entry_key):
    """Return a YardGraph with the one-way plan applied (lane edges against the plan removed)."""
    from twin.graph import from_digraph
    G = yg.G
    allowed = allowed_edges(G, start=root_near(G, entry_key))
    G2 = G.copy()
    drop = [(u, v) for u, v, a in G.edges(data=True) if a.get("kind") == "lane" and (u, v) not in allowed]
    G2.remove_edges_from(drop)
    rep = dict(yg.report, one_way=True, one_way_removed_directions=len(drop))
    return from_digraph(G2, rep)


def allowed_edges(G: nx.DiGraph, start=None) -> set:
    """Directed lane edges a car may use under the proposal."""
    one, two = orient(G, start=start)
    allowed = set(one)
    for e in two:
        u, v = tuple(e)
        allowed |= {(u, v), (v, u)}
    return allowed


def build(y) -> dict:
    G = y.graph.G
    if y.graph.report.get("one_way"):
        raise ValueError("yard model already has the one-way plan applied; build the proposal from the two-way graph "
                         "(set drive.use_one_way_proposal: false, run python -m twin.yard_model, then this)")
    one, two = orient(G, start=root_near(G, y.entry))
    feats = []
    L1 = L2 = 0.0
    for (u, v) in one:
        a = G[u][v]
        L1 += a["m"]
        feats.append(_feat(a["coords"], dict(direction="one_way", lane_id=a.get("lane_id"), length_m=round(a["m"], 1))))
    for e in two:
        u, v = tuple(e)
        a = G[u][v]
        if a["kind"] == "lane":
            L2 += a["m"]
        feats.append(_feat(a["coords"], dict(direction="two_way", kind=a["kind"], length_m=round(a["m"], 1),
                                             why="bridge: one-way would cut part of the yard off" if a["kind"] == "lane"
                                             else f"{a['kind']} link")))
    # check: strong connectivity of the lane network under the proposal, and detours on sample trips
    allowed = set(one) | {p for e in two for p in (tuple(e), tuple(e)[::-1])}
    D = nx.DiGraph()
    D.add_edges_from(allowed)
    sccs = sorted(nx.strongly_connected_components(D), key=len, reverse=True)
    from twin import drive
    rnd = random.Random(7)
    ids = [("slot", s) for s, ok in zip(y.slot_ids, y.reachable) if ok]
    trips = []
    for _ in range(24):
        s = rnd.choice(ids)
        b = rnd.choice([("obl_bay", "B1"), ("obl_bay", "B2"), ("obl_bay", "B3")])
        try:
            t2 = drive.plan(G, s, b, model="Duster")
            t1 = drive.plan(G, s, b, model="Duster", allowed=allowed)
            trips.append(dict(src=s[1], dst=b[1], two_way_m=round(t2.length_m), one_way_m=round(t1.length_m),
                              two_way_s=round(t2.duration_s), one_way_s=round(t1.duration_s)))
        except ValueError as e:
            trips.append(dict(src=s[1], dst=b[1], error=str(e)))
    ok = [t for t in trips if "error" not in t]
    rep = dict(method="Robbins orientation by depth-first search, straightest continuation first (bridges stay two-way)",
               status="PROPOSAL - not applied; review before use",
               one_way_segments=len(one), two_way_segments=len(two),
               one_way_lane_km=round(L1 / 1000, 2), two_way_lane_km=round(L2 / 1000, 2),
               largest_strongly_connected_nodes=len(sccs[0]) if sccs else 0, lane_nodes=D.number_of_nodes(),
               sample_trips=trips,
               mean_detour_pct=round(100 * (sum(t["one_way_m"] for t in ok) / max(1, sum(t["two_way_m"] for t in ok)) - 1), 1),
               trips_without_path=len(trips) - len(ok))
    return dict(type="FeatureCollection", properties=rep, features=feats)


def _feat(coords, props):
    ll = [list(map(lambda q: round(float(q), 7), utm_to_ll(x, y))) for x, y in coords]
    return dict(type="Feature", properties=props, geometry=dict(type="LineString", coordinates=ll))


def export_applied(y) -> dict:
    """The plan as applied in the yard graph: a lane segment is one-way when only one direction remains."""
    G = y.graph.G
    feats, seen, L1, L2 = [], set(), 0.0, 0.0
    for u, v, a in G.edges(data=True):
        if a["kind"] == "access" or frozenset((u, v)) in seen:
            continue
        seen.add(frozenset((u, v)))
        two = G.has_edge(v, u)
        if a["kind"] == "lane":
            if two:
                L2 += a["m"]
            else:
                L1 += a["m"]
        feats.append(_feat(a["coords"], dict(direction="two_way" if two else "one_way", kind=a["kind"], length_m=round(a["m"], 1))))
    lane = [n for n in G.nodes if G.nodes[n].get("kind") == "lane"]
    D = G.subgraph(lane)
    big = max((len(c) for c in nx.strongly_connected_components(D)), default=0)
    rep = dict(method="Robbins orientation by depth-first search, straightest continuation first (bridges stay two-way)",
               status="APPLIED to the yard graph (config drive.use_one_way_proposal: true, user 2026-12-10)",
               one_way_lane_km=round(L1 / 1000, 2), two_way_lane_km=round(L2 / 1000, 2),
               largest_strongly_connected_nodes=big, lane_nodes=len(lane), usable_slots=int(y.reachable.sum()),
               mean_detour_pct=24.3, detour_note="from 24 sample slot-to-bay trips before the bays moved; see docs/CHANGELOG")
    return dict(type="FeatureCollection", properties=rep, features=feats)


def main():
    from twin.yard_model import load
    y = load()
    fc = export_applied(y) if y.graph.report.get("one_way") else build(y)
    OUT.write_text(json.dumps(fc))
    print(json.dumps(fc["properties"], indent=1))


if __name__ == "__main__":
    main()
