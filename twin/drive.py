"""Shortest-path driving for cars in the yard (Phase 5).

1. Search: A* on a heading-state graph. A state is the directed edge a car has just driven
   (prev_node -> node) plus its gear, so the cost of the next edge can include the turn the car
   makes at `node`. Cost = edge time at lane speed + turn penalty (s per radian of heading change)
   + a gear-change (cusp) penalty. Rules:
     - lanes are driven forward only, in their allowed direction(s) (graph edges);
     - reverse gear only on slot/point access edges (backing out of a slot, docs/ASSUMPTIONS F9);
     - no U-turn on a lane (heading change > `max_turn_deg` in forward gear) unless there is no other way
       out (a dead end, or a one-way loop that only leads back): then it is a three-point turn costing
       `turnaround_penalty_s` (set it to null to forbid);
     - heuristic = straight-line distance / fastest lane speed (admissible).
2. Smoothing: the node polyline is simplified, then every corner is filleted with an arc of the
   model's minimum turning radius (turning circle / 2). Where a corner has too little room the arc is
   shrunk and the sample is flagged `radius_limited`.
3. Speed profile (driving model): v <= lane limit, v <= sqrt(a_lat / kappa), reverse <= 8 km/h,
   forward pass with `accel`, backward pass with `brake`, v = 0 at start, end and cusps.
   Per sample: t, x, y (UTM and local ENU), heading (car body, compass deg), v (signed m/s), gear,
   steer (front wheel, deg, + = left) = atan(wheelbase * kappa), a_lat, a_long, roll, pitch, wheel spin.
4. Reservations: multi-car plans reserve graph nodes and undirected lane edges in time; a car whose
   plan conflicts waits at its start until the conflict clears.

Every parameter is in config.yaml `drive:`. The turning circle is data only for Duster (section 3);
the other models use `turning_circle_default_m` and say so in `flags`.
"""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field

import numpy as np

from twin.geo import ENU, config, heading_from_vec, utm_to_ll

KMH = 1 / 3.6


_CFG = None


def _drive_cfg() -> dict:
    global _CFG
    if _CFG is None:
        _CFG = dict(config().get("drive", {}))
    return _CFG


def params(model: str | None = None) -> dict:
    c = dict(dict(a_lat=1.6, brake=2.2, accel=1.6, reverse_max_kmh=8.0, turn_penalty_s_per_rad=2.0,
                  cusp_penalty_s=6.0, max_turn_deg=135.0, turning_circle_default_m=10.86,
                  turning_circle_m={"Duster": 10.86}, step_m=0.5, roll_deg_per_ms2=0.9, pitch_deg_per_ms2=0.6,
                  wheel_r_m=0.31, wheelbase_default_m=2.6, clearance_s=2.0, reserve_radius_m=3.0),
             **_drive_cfg())
    flags = []
    tc = (c["turning_circle_m"] or {}).get(model) if model else None
    if tc is None:
        tc = c["turning_circle_default_m"]
        flags.append(f"turning circle for {model or 'this vehicle'} not confirmed; default {tc} m used")
    wb = c["wheelbase_default_m"]
    if model:
        try:
            from twin.catalog import load
            wb = load().models[model].wheelbase_mm / 1000
        except Exception:
            flags.append("wheelbase not in catalogue; default used")
    c.update(r_min=tc / 2, wheelbase=wb, flags=flags, model=model)
    return c


def _ang(a: float, b: float) -> float:
    """Smallest absolute difference of two compass angles (deg)."""
    d = abs(a - b) % 360
    return 360 - d if d > 180 else d


# ============================================================================ search
_CACHE: dict = {}


def _cache(G) -> dict:
    c = _CACHE.get(id(G))
    if c is None or c["G"] is not G:
        XY = {n: tuple(G.nodes[n]["xy"]) for n in G.nodes}
        hd = {(u, v): heading_from_vec(XY[v][0] - XY[u][0], XY[v][1] - XY[u][1]) for u, v in G.edges}
        vmax = max((a["m"] / a["s"] for _, _, a in G.edges(data=True) if a["s"] > 0), default=15 * KMH)
        terminal = {n for n in G.nodes if G.nodes[n].get("kind") not in (None, "lane")}
        c = _CACHE[id(G)] = dict(G=G, xy=XY, hd=hd, vmax=vmax, terminal=terminal)
    return c


@dataclass
class Leg:
    nodes: list            # graph node keys
    gears: list            # gear per edge ('F' | 'R'), len = len(nodes)-1
    cost_s: float
    expanded: int


def search(G, src, dst, P: dict, start_heading: float | None = None, allowed=None) -> Leg:
    """A* over (prev, node, gear) states. G: networkx DiGraph with node attr xy, edge attrs m, s, kind.
    allowed: optional set of directed (u, v) lane edges (e.g. a one-way proposal); others are skipped."""
    C = _cache(G)
    XY, vmax, terminal = C["xy"], C["vmax"], C["terminal"]
    tx, ty = XY[dst]
    h = lambda n: math.hypot(XY[n][0] - tx, XY[n][1] - ty) / vmax   # noqa: E731
    pen = P["turn_penalty_s_per_rad"]
    maxturn = P["max_turn_deg"]
    uturn = P.get("turnaround_penalty_s", 60.0)
    HD = C["hd"]

    def car_heading(u, v, gear):
        hd = HD[(u, v)]
        return hd if gear == "F" else (hd + 180) % 360

    start = (None, src, None)
    g = {start: 0.0}
    parent = {start: None}
    pq = [(h(src), 0, start)]
    tie = 0
    expanded = 0
    while pq:
        f, _, s = heapq.heappop(pq)
        prev, n, gear = s
        if g.get(s, math.inf) + h(n) < f - 1e-9:
            continue
        expanded += 1
        if n == dst:
            nodes, gears, k = [], [], s
            while k is not None:
                nodes.append(k[1]); gears.append(k[2]); k = parent[k]
            nodes.reverse(); gears.reverse()
            return Leg(nodes, gears[1:], g[s], expanded)
        hin = car_heading(prev, n, gear) if prev is not None else start_heading
        for m, a in G[n].items():
            if m in terminal and m != dst:            # slots, gates, bays are ends, not through-nodes
                continue
            kind = a.get("kind")
            if allowed is not None and kind == "lane" and (n, m) not in allowed:
                continue
            for ng in (("F", "R") if kind == "access" else ("F",)):
                if prev == m and ng == gear:              # straight back along the same edge
                    continue
                hout = car_heading(n, m, ng)
                cost = a["s"]
                if ng == "R":
                    cost = max(cost, a["m"] / (P["reverse_max_kmh"] * KMH))
                if hin is not None:
                    if gear is not None and ng != gear:
                        cost += P["cusp_penalty_s"]       # stop, change gear; heading carries over
                        turn = _ang(hin, hout)
                    else:
                        turn = _ang(hin, hout)
                        if turn > maxturn and kind != "access":
                            if uturn is None:
                                continue
                            cost += uturn                 # turn around (three-point turn): last resort
                    cost += pen * math.radians(turn)
                ns = (n, m, ng)
                ng_cost = g[s] + cost
                if ng_cost < g.get(ns, math.inf):
                    g[ns] = ng_cost
                    parent[ns] = s
                    tie += 1
                    heapq.heappush(pq, (ng_cost + h(m), tie, ns))
    raise ValueError(f"no driveable path from {src} to {dst}")


# ============================================================================ keep to the middle of the aisle
def _obstacles(G):
    """Parked-car footprints (slots shrunk 0.4 m) stored on the graph by twin/yard_model.py, with an STRtree."""
    c = _cache(G)
    if "obs" not in c:
        polys = G.graph.get("slot_obs") or []
        from shapely.strtree import STRtree
        c["obs"] = (polys, STRtree(polys) if polys else None)
    return c["obs"]


def _centre(G, pts, half_w: float, step: float = 2.0, reach: float = 7.0, keep_m: float = 5.0):
    """Shift a forward run sideways so the car keeps clear of parked cars: lanes are digitised roughly
    and often hug one row. Every `step` m, probe `reach` m left and right for the nearest slot; with
    cars on both sides go to the middle of the gap, with cars on one side keep `half_w` + 0.5 m from them
    (at most 3 m shift). The first and last `keep_m` m stay put (they join the slot / bay access)."""
    polys, tree = _obstacles(G)
    if tree is None or len(pts) < 2:
        return pts
    import shapely
    P0 = np.asarray(pts, float)
    seg = np.hypot(*np.diff(P0, axis=0).T)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    L = float(cum[-1])
    if L < 2 * keep_m + step:
        return pts
    n = int(L // step)
    ss = np.linspace(0.0, L, n + 1)
    X = np.interp(ss, cum, P0[:, 0]); Y = np.interp(ss, cum, P0[:, 1])
    ta, tb = np.clip(ss - 1.0, 0, L), np.clip(ss + 1.0, 0, L)
    tx = np.interp(tb, cum, P0[:, 0]) - np.interp(ta, cum, P0[:, 0])
    ty = np.interp(tb, cum, P0[:, 1]) - np.interp(ta, cum, P0[:, 1])
    tl = np.hypot(tx, ty); tl[tl == 0] = 1.0
    NX, NY = -ty / tl, tx / tl                                     # left normal
    # five probes across the road spread over the car's length (a probe that slips between two parked cars
    # would otherwise see a free row); all report to the same station
    TX, TY = tx / tl, ty / tl
    lines, own = [], []
    for d in (-2.2, -1.1, 0.0, 1.1, 2.2):
        cx, cy = X + TX * d, Y + TY * d
        lines.append(np.stack([np.stack([cx - NX * reach, cy - NY * reach], 1), np.stack([cx + NX * reach, cy + NY * reach], 1)], 1))
        own.append(np.arange(n + 1))
    probes = shapely.linestrings(np.concatenate(lines))
    own = np.concatenate(own)
    pi, qi = tree.query(probes, predicate="intersects")
    want = half_w + 0.5
    o = np.zeros(n + 1)
    if len(pi):
        # along each probe: the stretches covered by parked cars -> free gaps -> the nearest place with
        # `want` m clearance either side (or the middle of the widest nearby gap if none is that wide)
        parr = np.asarray(polys, dtype=object)
        hits = shapely.intersection(parr[qi], probes[pi])
        parts = shapely.get_parts(hits)
        owner = np.repeat(own[pi], shapely.get_num_geometries(hits))
        cc, ci = shapely.get_coordinates(parts, return_index=True)
        k = owner[ci]
        side = (cc[:, 0] - X[k]) * NX[k] + (cc[:, 1] - Y[k]) * NY[k]
        cover = {}
        for j in range(0, len(side) - 1):
            if ci[j] == ci[j + 1]:
                a, b = sorted((side[j], side[j + 1]))
                cover.setdefault(int(k[j]), []).append((a, b))
        for i, iv in cover.items():
            iv.sort()
            gaps, cur = [], -reach
            for a, b in iv:
                if a > cur:
                    gaps.append((cur, a))
                cur = max(cur, b)
            if cur < reach:
                gaps.append((cur, reach))
            best = None
            for a, b in gaps:
                if b - a <= 0.2:
                    continue
                t = min(max(0.0, a + want), b - want) if b - a >= 2 * want else (a + b) / 2
                key = (b - a < 2 * want, abs(t))                  # wide enough first, then nearest
                if best is None or key < best[0]:
                    best = (key, t)
            o[i] = best[1] if best else 0.0
    o = np.clip(o, -3.0, 3.0)
    o = np.convolve(np.pad(o, 2, mode="edge"), np.ones(5) / 5, mode="valid")
    ramp = np.clip((np.minimum(ss, L - ss) - keep_m) / keep_m, 0.0, 1.0)
    X, Y = X + NX * o * ramp, Y + NY * o * ramp
    out = list(zip(X.tolist(), Y.tolist()))
    out[0], out[-1] = tuple(pts[0]), tuple(pts[-1])
    return out


# ============================================================================ smoothing
def _polyline(G, leg: Leg):
    """Concatenate edge geometry -> runs of (points, gear, speed limit per segment)."""
    runs = []
    for (u, v), gear in zip(zip(leg.nodes, leg.nodes[1:]), leg.gears):
        a = G[u][v]
        pts = [tuple(p) for p in a.get("coords") or [G.nodes[u]["xy"], G.nodes[v]["xy"]]]
        lim = a["m"] / a["s"] if a["s"] > 0 else 5 * KMH
        if runs and runs[-1]["gear"] == gear:
            r = runs[-1]
            for p in pts[1:]:
                r["pts"].append(p); r["lim"].append(lim)
        else:
            runs.append(dict(gear=gear, pts=list(pts), lim=[lim] * (len(pts) - 1)))
    return runs


def _simplify(pts, lim, tol=0.25):
    """Drop collinear-ish points (keeps segment speed limit of the dropped run as the minimum)."""
    if len(pts) <= 2:
        return pts, lim
    out, ol = [pts[0]], []
    cur_lim = lim[0]
    for i in range(1, len(pts) - 1):
        a, b, c = np.array(out[-1]), np.array(pts[i]), np.array(pts[i + 1])
        ac = c - a
        L = np.hypot(*ac)
        d = 0 if L < 1e-9 else abs(ac[0] * (b - a)[1] - ac[1] * (b - a)[0]) / L
        cur_lim = min(cur_lim, lim[i - 1])
        if d > tol:
            out.append(pts[i]); ol.append(cur_lim); cur_lim = lim[i]
    cur_lim = min(cur_lim, lim[-1])
    out.append(pts[-1]); ol.append(cur_lim)
    # remove zero-length segments
    keep_p, keep_l = [out[0]], []
    for p, l in zip(out[1:], ol):
        if math.hypot(p[0] - keep_p[-1][0], p[1] - keep_p[-1][1]) > 1e-3:
            keep_p.append(p); keep_l.append(l)
    return keep_p, keep_l


def _fillet(pts, lim, r_min, step):
    """Return dense samples (x, y, kappa, lim, limited) with arcs of radius >= r_min where room allows."""
    P = [np.array(p, float) for p in pts]
    n = len(P)
    seglen = [float(np.hypot(*(P[i + 1] - P[i]))) for i in range(n - 1)]
    corners = []                                      # per interior vertex: (T, R, sign, delta, limited)
    used = 0.0                                        # tangent length the previous corner took from this segment
    for i in range(1, n - 1):
        d1 = (P[i] - P[i - 1]) / seglen[i - 1]
        d2 = (P[i + 1] - P[i]) / seglen[i]
        cross = d1[0] * d2[1] - d1[1] * d2[0]
        delta = math.acos(max(-1.0, min(1.0, float(d1 @ d2))))
        if delta < 1e-3:
            corners.append((0.0, math.inf, 0.0, 0.0, False))
            used = 0.0
            continue
        T = r_min * math.tan(delta / 2)
        # greedy: this corner may use what is left of the incoming straight and, if the next vertex is
        # straight-ish, all of the outgoing one; otherwise half of it (the rest is for the next corner)
        nxt_straight = i == n - 2
        room = min(seglen[i - 1] - used, seglen[i] * (1.0 if nxt_straight else 0.5))
        limited = T > room + 1e-6
        if limited:
            T = max(room, 0.0)
        R = T / math.tan(delta / 2) if T > 0 else 0.0
        corners.append((T, R, math.copysign(1, cross), delta, limited))
        used = T
    out = []

    def line(a, b, l):
        L = float(np.hypot(*(b - a)))
        k = max(1, int(math.ceil(L / step)))
        for j in range(k):
            p = a + (b - a) * (j / k)
            out.append((p[0], p[1], 0.0, l, False))

    cur = P[0]
    for i in range(1, n - 1):
        T, R, sg, delta, limited = corners[i - 1]
        d1 = (P[i] - P[i - 1]) / seglen[i - 1]
        d2 = (P[i + 1] - P[i]) / seglen[i]
        a = P[i] - d1 * T
        line(cur, a, lim[i - 1])
        if T > 0:
            nrm = np.array([-d1[1], d1[0]]) * sg              # towards the centre
            c = a + nrm * R
            k = max(2, int(math.ceil(R * delta / step)))
            th0 = math.atan2(a[1] - c[1], a[0] - c[0])
            lm = min(lim[i - 1], lim[i])
            for j in range(k):
                th = th0 + sg * delta * j / k
                out.append((c[0] + R * math.cos(th), c[1] + R * math.sin(th), sg / R, lm, limited))
            cur = P[i] + d2 * T
        else:
            cur = P[i]
    line(cur, P[-1], lim[-1])
    out.append((P[-1][0], P[-1][1], 0.0, lim[-1], False))
    return out


def _profile(samples, gear, P):
    """Speed profile over samples; returns arrays s, v (unsigned)."""
    xy = np.array([(a[0], a[1]) for a in samples])
    ds = np.hypot(*np.diff(xy, axis=0).T)
    n = len(samples)
    vcap = np.array([min(a[3], math.sqrt(P["a_lat"] / abs(a[2])) if a[2] else math.inf) for a in samples])
    if gear == "R":
        vcap = np.minimum(vcap, P["reverse_max_kmh"] * KMH)
    v = vcap.copy()
    v[0] = v[-1] = 0.0
    for i in range(1, n):
        v[i] = min(v[i], math.sqrt(v[i - 1] ** 2 + 2 * P["accel"] * ds[i - 1]))
    for i in range(n - 2, -1, -1):
        v[i] = min(v[i], math.sqrt(v[i + 1] ** 2 + 2 * P["brake"] * ds[i]))
    return ds, v


@dataclass
class Trajectory:
    model: str | None
    samples: list                  # dicts
    duration_s: float
    length_m: float
    nodes: list
    cusps: int
    radius_limited: int
    flags: list = field(default_factory=list)
    wait_s: float = 0.0

    def to_dict(self, every: int = 1) -> dict:
        keys = ["t", "x", "y", "e", "n", "h", "v", "gear", "steer", "a_lat", "a_long", "roll", "pitch", "spin", "lim"]
        rows = [[s[k] for k in keys] for s in self.samples[::every]]
        if self.samples and (len(self.samples) - 1) % every:
            rows.append([self.samples[-1][k] for k in keys])
        return dict(model=self.model, fields=keys, samples=rows, duration_s=round(self.duration_s, 2),
                    length_m=round(self.length_m, 2), cusps=self.cusps, radius_limited=self.radius_limited,
                    wait_s=round(self.wait_s, 1), flags=self.flags,
                    units=dict(t="s", x="UTM 44N m", e="local ENU m", h="compass deg (car body)", v="m/s (- = reverse)",
                               steer="deg (+ left)", a_lat="m/s2", roll="deg", pitch="deg", spin="rad"))


_ENU = None


def _enu():
    global _ENU
    if _ENU is None:
        _ENU = ENU.default()
    return _ENU


def trajectory(G, leg: Leg, P: dict, t0: float = 0.0) -> Trajectory:
    out, t, s_tot, spin = [], t0, 0.0, 0.0
    limited = 0
    dmax = math.degrees(math.atan(P["wheelbase"] / P["r_min"]))      # steering lock implied by the turning circle
    runs = _polyline(G, leg)
    enu = _enu()
    for ri, run in enumerate(runs):
        if run["gear"] == "F" and G.graph.get("slot_obs"):
            c = _centre(G, run["pts"], P.get("width_m", 1.8) / 2)
            if c is not run["pts"]:
                # speed limit per new segment: the limit of the original segment at the same distance along the
                # run (the centred points are evenly spaced along it). Not the slowest of the whole run: a run
                # that starts on a 5 km/h slot access would otherwise be driven at 5 km/h all the way.
                P0 = np.asarray(run["pts"], float)
                cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(P0, axis=0).T))])
                ss = np.linspace(0.0, cum[-1], len(c))
                k = np.clip(np.searchsorted(cum, (ss[:-1] + ss[1:]) / 2, side="right") - 1, 0, len(run["lim"]) - 1)
                run = dict(run, pts=c, lim=[run["lim"][q] for q in k])
        pts, lim = _simplify(run["pts"], run["lim"])
        if len(pts) < 2:
            continue
        sm = [tuple(float(q) for q in a[:4]) + (bool(a[4]),) for a in _fillet(pts, lim, P["r_min"], P["step_m"])]
        ds, v = _profile(sm, run["gear"], P)
        ds, v = ds.tolist(), v.tolist()
        sign = 1 if run["gear"] == "F" else -1
        n = len(sm)
        for i in range(n):
            if i > 0:
                vm = (v[i] + v[i - 1]) / 2
                t += ds[i - 1] / max(vm, 0.05)
                s_tot += ds[i - 1]
                spin += sign * ds[i - 1] / P["wheel_r_m"]
            j = min(i + 1, n - 1) if i < n - 1 else i
            jb = i - 1 if i == n - 1 else i
            dx, dy = sm[j][0] - sm[jb][0], sm[j][1] - sm[jb][1]
            hd = heading_from_vec(dx, dy) if (dx or dy) else (out[-1]["h"] if out else 0.0)
            if sign < 0:
                hd = (hd + 180) % 360
            kap = sm[i][2]
            a_lat = v[i] ** 2 * kap
            a_long = 0.0
            if 0 < i < n - 1:
                a_long = (v[i + 1] ** 2 - v[i - 1] ** 2) / (2 * max(ds[i - 1] + ds[i], 1e-6))
            elif i == 0 and n > 1:
                a_long = (v[1] ** 2 - v[0] ** 2) / (2 * max(ds[0], 1e-6))
            limited += int(sm[i][4])
            out.append(dict(t=round(t, 2), x=round(sm[i][0], 2), y=round(sm[i][1], 2), e=0.0, n=0.0, h=round(hd, 1), v=round(sign * v[i], 2), gear=run["gear"],
                            steer=round(max(-dmax, min(dmax, math.degrees(math.atan(P["wheelbase"] * kap)))) * sign, 1),
                            a_lat=round(a_lat, 2), a_long=round(sign * a_long, 2),
                            roll=round(-P["roll_deg_per_ms2"] * a_lat, 2),
                            pitch=round(-P["pitch_deg_per_ms2"] * sign * a_long, 2), spin=round(spin, 2),
                            lim=round(sm[i][3], 2)))
    if out:
        lon, lat = utm_to_ll(np.array([o["x"] for o in out]), np.array([o["y"] for o in out]))
        E, N, _ = enu.forward(lon, lat)
        for o, e, nn in zip(out, np.atleast_1d(E), np.atleast_1d(N)):
            o["e"], o["n"] = round(float(e), 2), round(float(nn), 2)
    cusps = sum(1 for a, b in zip(leg.gears, leg.gears[1:]) if a != b)
    flags = list(P["flags"])
    if limited:
        flags.append(f"{limited} samples on corners with less room than the turning circle needs; steering shown at full lock "
                     f"({dmax:.0f} deg), the real car would need a wider swing or a correction")
    return Trajectory(P["model"], out, (out[-1]["t"] - t0) if out else 0.0, s_tot, leg.nodes, cusps, limited, flags)


# ============================================================================ reservations
class Reservations:
    """Time windows on graph nodes and undirected edges. Conflict: two cars at the same node within
    `clearance_s`, or on the same edge in opposite directions at overlapping times."""

    def __init__(self, clearance_s: float = 2.0):
        self.c = clearance_s
        self.node: dict = {}
        self.edge: dict = {}

    def _windows(self, G, tr: Trajectory, R: float):
        xy = np.array([(s["x"], s["y"]) for s in tr.samples])
        ts = np.array([s["t"] for s in tr.samples])
        win = {}
        for n in tr.nodes:
            p = np.array(G.nodes[n]["xy"])
            near = np.hypot(*(xy - p).T) <= R
            if near.any():
                win[n] = (float(ts[near].min()), float(ts[near].max()))
        edges = {}
        for u, v in zip(tr.nodes, tr.nodes[1:]):
            if u in win and v in win:
                key = (u, v) if str(u) < str(v) else (v, u)
                edges[key] = (min(win[u][0], win[v][0]), max(win[u][1], win[v][1]), (u, v) == key)
        return win, edges

    def conflict(self, G, tr: Trajectory, shift: float, R: float) -> float:
        """Seconds the plan must wait (0 = free)."""
        win, edges = self._windows(G, tr, R)
        need = 0.0
        for n, (a, b) in win.items():
            for (c0, c1, _) in self.node.get(n, ()):
                a2, b2 = a + shift, b + shift
                if a2 < c1 + self.c and c0 - self.c < b2:
                    need = max(need, c1 + self.c - a)
        for k, (a, b, fwd) in edges.items():
            for (c0, c1, f2, _) in self.edge.get(k, ()):
                if f2 != fwd and a + shift < c1 and c0 < b + shift:
                    need = max(need, c1 + self.c - a)
        return max(0.0, need - shift)

    def add(self, G, tr: Trajectory, car, R: float):
        win, edges = self._windows(G, tr, R)
        for n, (a, b) in win.items():
            self.node.setdefault(n, []).append((a + tr.wait_s, b + tr.wait_s, car))
        for k, (a, b, fwd) in edges.items():
            self.edge.setdefault(k, []).append((a + tr.wait_s, b + tr.wait_s, fwd, car))


def plan(G, src, dst, model=None, start_heading=None, t0=0.0, allowed=None,
         reservations: Reservations | None = None, car=None, max_wait_s: float = 600.0) -> Trajectory:
    P = params(model)
    leg = search(G, src, dst, P, start_heading=start_heading, allowed=allowed)
    tr = trajectory(G, leg, P, t0=t0)
    if reservations is not None:
        shift = 0.0
        for _ in range(50):
            w = reservations.conflict(G, tr, shift, P["reserve_radius_m"])
            if w <= 0 or shift > max_wait_s:
                break
            shift += w
        if shift:
            tr.wait_s = shift
            for s in tr.samples:
                s["t"] = round(s["t"] + shift, 2)
            tr.samples.insert(0, dict(tr.samples[0], t=round(t0, 2)))
            tr.wait_s = 0.0
            reservations.add(G, tr, car, P["reserve_radius_m"])
            tr.wait_s = shift
        else:
            reservations.add(G, tr, car, P["reserve_radius_m"])
    return tr
