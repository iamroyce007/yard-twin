"""Phase 5: heading-state A*, smoothing, driving model, reservations, one-way proposal."""
import math

import networkx as nx
import pytest

from twin import drive, oneway

V = 15 / 3.6


def add(G, a, b, kind="lane", two_way=True, speed=V):
    m = math.dist(a, b)
    for u, v in ((a, b), (b, a)) if two_way else ((a, b),):
        G.add_edge(u, v, m=m, s=m / speed, kind=kind, coords=[u, v])


def grid(n=4, step=30.0):
    G = nx.DiGraph()
    for i in range(n):
        for j in range(n):
            G.add_node((i * step, j * step), xy=(i * step, j * step), kind="lane")
    for i in range(n):
        for j in range(n):
            if i + 1 < n:
                add(G, (i * step, j * step), ((i + 1) * step, j * step))
            if j + 1 < n:
                add(G, (i * step, j * step), (i * step, (j + 1) * step))
    return G


def slot(G, key, xy, lane_xy):
    G.add_node(key, xy=xy, kind="slot")
    m = math.dist(xy, lane_xy)
    G.add_edge(key, lane_xy, m=m, s=m / (5 / 3.6), kind="access", coords=[xy, lane_xy])
    G.add_edge(lane_xy, key, m=m, s=m / (5 / 3.6), kind="access", coords=[lane_xy, xy])


@pytest.fixture
def P():
    p = drive.params("Duster")
    return p


def test_shortest_without_penalties_matches_dijkstra(P):
    G = grid()
    P = dict(P, turn_penalty_s_per_rad=0.0)
    leg = drive.search(G, (0.0, 0.0), (90.0, 60.0), P)
    assert leg.cost_s == pytest.approx(nx.shortest_path_length(G, (0.0, 0.0), (90.0, 60.0), weight="s"))


def test_turn_penalty_prefers_fewer_turns(P):
    G = grid()
    leg = drive.search(G, (0.0, 0.0), (90.0, 90.0), P)
    hd = [math.atan2(b[1] - a[1], b[0] - a[0]) for a, b in zip(leg.nodes, leg.nodes[1:])]
    turns = sum(1 for a, b in zip(hd, hd[1:]) if abs(a - b) > 1e-6)
    assert turns == 1                                  # an L, not a staircase


def test_one_way_respected():
    G = nx.DiGraph()
    a, b, c, d = (0.0, 0.0), (60.0, 0.0), (60.0, 60.0), (0.0, 60.0)
    for p in (a, b, c, d):
        G.add_node(p, xy=p, kind="lane")
    add(G, b, a, two_way=False)                        # a -> b only possible the long way round
    add(G, a, d); add(G, d, c); add(G, c, b)
    leg = drive.search(G, a, b, drive.params("Duster"))
    assert leg.nodes == [a, d, c, b]


def test_no_u_turn_on_lane_reverse_only_on_access(P):
    G = nx.DiGraph()
    a, b = (0.0, 0.0), (50.0, 0.0)
    G.add_node(a, xy=a, kind="lane"); G.add_node(b, xy=b, kind="lane")
    add(G, a, b)
    G.add_node(("slot", "far"), xy=(-5.0, 0.0), kind="slot")
    G.add_edge(("slot", "far"), a, m=5.0, s=3.6, kind="access", coords=[(-5.0, 0.0), a])
    G.add_edge(a, ("slot", "far"), m=5.0, s=3.6, kind="access", coords=[a, (-5.0, 0.0)])
    strict = dict(P, turnaround_penalty_s=None)
    with pytest.raises(ValueError):                    # facing east at a dead end: no U-turn on a lane ...
        drive.search(G, b, ("slot", "far"), strict, start_heading=90.0)
    leg = drive.search(G, b, ("slot", "far"), P, start_heading=90.0)   # ... unless as a costly three-point turn
    assert leg.cost_s >= P.get("turnaround_penalty_s", 60.0)
    G = grid()
    slot(G, ("slot", "S1"), (30.0, 35.5), (30.0, 30.0))
    # parked nose-in (facing north, away from the lane): leaving must start in reverse
    tr = drive.trajectory(G, drive.search(G, ("slot", "S1"), (90.0, 30.0), P, start_heading=0.0), P)
    gears = [s["gear"] for s in tr.samples]
    assert gears[0] == "R" and "F" in gears and tr.cusps == 1
    leg = drive.search(G, ("slot", "S1"), (90.0, 30.0), P, start_heading=0.0)
    for (u, v), g in zip(zip(leg.nodes, leg.nodes[1:]), leg.gears):
        if g == "R":
            assert G[u][v]["kind"] == "access"


def test_driving_model_limits(P):
    G = grid()
    slot(G, ("slot", "S1"), (30.0, 35.5), (30.0, 30.0))
    tr = drive.plan(G, (0.0, 0.0), ("slot", "S1"), model="Duster")
    s = tr.samples
    assert s[0]["v"] == 0 and s[-1]["v"] == 0
    for a, b in zip(s, s[1:]):
        assert abs(b["v"]) <= b["lim"] + 1e-6
        assert abs(b["a_lat"]) <= P["a_lat"] + 0.05
        ds = math.dist((a["x"], a["y"]), (b["x"], b["y"]))
        if ds > 1e-6 and a["gear"] == b["gear"]:
            dv2 = b["v"] ** 2 - a["v"] ** 2
            assert dv2 <= 2 * P["accel"] * ds + 0.1          # v and x, y are rounded to 0.01
            assert -dv2 <= 2 * P["brake"] * ds + 0.1
        if b["gear"] == "R":
            assert abs(b["v"]) <= 8 / 3.6 + 1e-6
    assert all(b["t"] >= a["t"] for a, b in zip(s, s[1:]))


def test_corner_radius_at_least_turning_radius(P):
    G = nx.DiGraph()
    a, b, c = (0.0, 0.0), (60.0, 0.0), (60.0, 60.0)
    for p in (a, b, c):
        G.add_node(p, xy=p, kind="lane")
    add(G, a, b); add(G, b, c)
    tr = drive.plan(G, a, c, model="Duster")
    assert tr.radius_limited == 0
    kmax = max(abs(math.tan(math.radians(s["steer"]))) / P["wheelbase"] for s in tr.samples)
    assert kmax <= 1.01 / P["r_min"]                    # steer is rounded to 0.1 deg
    assert "not confirmed" not in " ".join(tr.flags)            # Duster turning circle is data
    assert any("not confirmed" in f for f in drive.plan(G, a, c, model="Kwid").flags)


def test_reservations_make_second_car_wait():
    G = grid()
    R = drive.Reservations(clearance_s=2.0)
    t1 = drive.plan(G, (0.0, 30.0), (90.0, 30.0), model="Duster", reservations=R, car="A")
    t2 = drive.plan(G, (30.0, 0.0), (30.0, 90.0), model="Duster", reservations=R, car="B")
    assert t1.wait_s == 0 and t2.wait_s > 0
    # at the shared node (30, 30) the time windows no longer overlap
    def win(tr):
        ts = [s["t"] for s in tr.samples if math.dist((s["x"], s["y"]), (30, 30)) <= 3.0]
        return min(ts), max(ts)
    (a0, a1), (b0, b1) = win(t1), win(t2)
    assert b0 >= a1 or a0 >= b1


def test_one_way_proposal_keeps_grid_strongly_connected():
    G = grid(5)
    one, two = oneway.orient(G, start=(0.0, 0.0))
    D = nx.DiGraph()
    D.add_edges_from(one)
    for e in two:
        u, v = tuple(e); D.add_edges_from([(u, v), (v, u)])
    assert nx.is_strongly_connected(D)
    assert len(one) == G.number_of_edges() // 2            # a grid has no bridges: all one-way
