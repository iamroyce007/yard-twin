"""Map matching: noisy x,y -> nearest lane-graph edge; point-in-polygon slot lookup."""
from __future__ import annotations

import numpy as np
from shapely.geometry import LineString, Point
from shapely.strtree import STRtree


class MapMatcher:
    def __init__(self, yard, max_snap_m: float = 8.0):
        G = yard.graph.G
        self.segs, self.edges = [], []
        seen = set()
        for u, v, a in G.edges(data=True):
            if a.get("kind") not in ("lane", "snap", "bridge"):
                continue
            k = tuple(sorted((str(u), str(v))))
            if k in seen:
                continue
            seen.add(k)
            self.segs.append(LineString(a["coords"]))
            self.edges.append((u, v))
        self.tree = STRtree(self.segs)
        self.slot_tree = STRtree(yard.slot_polys)
        self.max_snap = max_snap_m

    def snap(self, x: float, y: float) -> tuple[float, float, float]:
        """(x', y', offset_m) on the nearest lane segment; the input if nothing is within max_snap_m."""
        p = Point(x, y)
        i = self.tree.nearest(p)
        seg = self.segs[int(i)]
        d = seg.distance(p)
        if d > self.max_snap:
            return x, y, d
        q = seg.interpolate(seg.project(p))
        return q.x, q.y, d

    def slot_at(self, x: float, y: float) -> int | None:
        hit = self.slot_tree.query(Point(x, y), predicate="within")
        return int(hit[0]) if len(hit) else None

    def heading(self, x0, y0, x1, y1) -> float:
        return float(np.degrees(np.arctan2(x1 - x0, y1 - y0)) % 360)
