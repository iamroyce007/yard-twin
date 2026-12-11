"""Static scene as glTF (scene.glb) + a 3D Tiles 1.1 tileset.json, for viewers other than ours
(CesiumJS, QGIS 3D, Blender). Terrain grid + extruded buildings, in ENU metres; the tileset's root
transform places the ENU frame on the globe (ENU -> ECEF, column-major 4x4).
"""
from __future__ import annotations

import json

import numpy as np
import shapely
import trimesh
from shapely.geometry import Polygon

from twin.geo import DATA


def _extrude(st: dict):
    poly = Polygon(st["outer"], st["holes"])
    if not poly.is_valid:
        poly = poly.buffer(0)
    if poly.is_empty or poly.geom_type != "Polygon":
        return None
    tris = shapely.constrained_delaunay_triangles(poly)
    tri = [np.array(t.exterior.coords)[:3] for t in tris.geoms]
    if not tri:
        return None
    h = st["h"]
    V, F = [], []
    for t in tri:                                   # roof
        b = len(V)
        V += [[p[0], p[1], h] for p in t]
        F.append([b, b + 1, b + 2])
    for ring in [poly.exterior] + list(poly.interiors):   # walls
        c = np.array(ring.coords)
        for a, bb in zip(c[:-1], c[1:]):
            k = len(V)
            V += [[a[0], a[1], 0], [bb[0], bb[1], 0], [bb[0], bb[1], h], [a[0], a[1], h]]
            F += [[k, k + 1, k + 2], [k, k + 2, k + 3]]
    m = trimesh.Trimesh(np.array(V), np.array(F), process=False)
    m.fix_normals()
    return m


def build(enu, structures: list, terrain: dict) -> dict:
    parts = []
    n = terrain["n"]
    x0, y0, x1, y1 = terrain["extent"]
    xs, ys = np.linspace(x0, x1, n), np.linspace(y0, y1, n)
    X, Y = np.meshgrid(xs, ys)
    Z = np.array(terrain["z"])
    V = np.c_[X.ravel(), Y.ravel(), Z.ravel()]
    F = []
    for r in range(n - 1):
        for c in range(n - 1):
            i = r * n + c
            F += [[i, i + 1, i + n + 1], [i, i + n + 1, i + n]]
    g = trimesh.Trimesh(V, np.array(F), process=False)
    g.visual.face_colors = [120, 120, 110, 255]
    parts.append(g)
    for st in structures:
        m = _extrude(st)
        if m is not None:
            m.visual.face_colors = [200, 200, 205, 255]
            parts.append(m)
    scene = trimesh.util.concatenate(parts)
    # glTF is y-up: rotate ENU (z-up) -> y-up
    rot = trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0])
    scene.apply_transform(rot)
    out = DATA / "3d" / "tiles"
    out.mkdir(parents=True, exist_ok=True)
    scene.export(out / "scene.glb")
    R = enu.R                                           # rows: e, n, u in ECEF
    T = np.eye(4)
    T[:3, 0], T[:3, 1], T[:3, 2], T[:3, 3] = R[0], R[1], R[2], enu.o
    ts = dict(asset=dict(version="1.1", generator="yard-twin recon.tiles3d"), geometricError=200,
              root=dict(transform=T.T.ravel().tolist(), refine="REPLACE", geometricError=0,
                        boundingVolume=dict(box=[(x0 + x1) / 2, (y0 + y1) / 2, 10, (x1 - x0) / 2, 0, 0, 0, (y1 - y0) / 2, 0, 0, 0, 40]),
                        content=dict(uri="scene.glb")))
    (out / "tileset.json").write_text(json.dumps(ts, indent=1))
    return dict(glb="tiles/scene.glb", tileset="tiles/tileset.json", triangles=int(len(scene.faces)),
                size_kb=round((out / "scene.glb").stat().st_size / 1024))
