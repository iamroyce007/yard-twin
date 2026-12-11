"""Original parametric car meshes, sized from data/models.csv (section 3) only.

No downloaded, scraped or traced geometry: each model is a loft of rounded cross-sections whose
stations are chosen per body style (hatch, compact SUV, MPV, midsize SUV). Overall length, width,
height and wheelbase come from data/models.csv and are checked to +-20 mm (tests/test_cars.py).
Shape details that the data does not give (overhang split, wheel radius, glass line, roof line) are
visual choices, listed in docs/ASSUMPTIONS.md G1 and drawn the same for every car of a model.

Local frame (three.js, metres): x = right, y = up, z = forward is -z (front bumper at z = -L/2),
origin = centre of the footprint on the ground. Parts:
  body  (instance colour = paint)       glass (fixed dark)       roof (instance colour = roof paint)
  wheel (one wheel at the origin, axis along x; instanced 4x per car with spin)
LOD0/1/2 differ in cross-section resolution (16 / 12 / 8 points per ring).

Writes data/3d/cars.json.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from twin.catalog import load as load_catalog

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "3d" / "cars.json"

# Per style: front-overhang share of (L - WB), wheel radius (m), ground clearance (m),
# body stations (u from front 0..1, bottom z/H, top z/H, half-width factor),
# cabin stations (u, top z/H, half-width factor at top) - cabin bottom is the body top (belt line).
STYLES = {
    "Hatchback": dict(
        front=0.56, wheel_r=0.29, roof_u=(0.42, 0.86),
        body=[(0.00, 0.20, 0.42, 0.80), (0.03, 0.15, 0.53, 0.92), (0.14, 0.13, 0.57, 0.98), (0.30, 0.13, 0.62, 1.0),
              (0.62, 0.13, 0.64, 1.0), (0.90, 0.13, 0.64, 0.98), (0.97, 0.16, 0.60, 0.92), (1.00, 0.22, 0.52, 0.84)],
        cabin=[(0.30, 0.64, 0.94), (0.44, 1.00, 0.80), (0.84, 1.00, 0.80), (0.95, 0.70, 0.88)]),
    "Compact SUV": dict(
        front=0.55, wheel_r=0.32, roof_u=(0.43, 0.85),
        body=[(0.00, 0.22, 0.44, 0.80), (0.03, 0.15, 0.56, 0.93), (0.15, 0.14, 0.60, 0.99), (0.31, 0.14, 0.63, 1.0),
              (0.62, 0.14, 0.64, 1.0), (0.90, 0.14, 0.64, 0.98), (0.97, 0.18, 0.60, 0.92), (1.00, 0.24, 0.50, 0.84)],
        cabin=[(0.31, 0.64, 0.94), (0.45, 1.00, 0.80), (0.84, 0.97, 0.79), (0.95, 0.70, 0.86)]),
    "7-seat MPV": dict(
        front=0.52, wheel_r=0.30, roof_u=(0.40, 0.92),
        body=[(0.00, 0.20, 0.42, 0.80), (0.03, 0.14, 0.52, 0.93), (0.13, 0.12, 0.56, 0.99), (0.28, 0.12, 0.58, 1.0),
              (0.62, 0.12, 0.59, 1.0), (0.92, 0.12, 0.59, 0.98), (0.98, 0.15, 0.56, 0.93), (1.00, 0.22, 0.50, 0.86)],
        cabin=[(0.28, 0.59, 0.95), (0.41, 1.00, 0.82), (0.91, 0.99, 0.82), (0.985, 0.66, 0.90)]),
    "Midsize SUV": dict(
        front=0.54, wheel_r=0.34, roof_u=(0.46, 0.88),
        body=[(0.00, 0.24, 0.48, 0.82), (0.03, 0.16, 0.60, 0.94), (0.16, 0.15, 0.63, 0.99), (0.33, 0.15, 0.65, 1.0),
              (0.62, 0.15, 0.66, 1.0), (0.90, 0.15, 0.66, 0.98), (0.97, 0.19, 0.62, 0.93), (1.00, 0.25, 0.54, 0.86)],
        cabin=[(0.33, 0.66, 0.94), (0.47, 1.00, 0.82), (0.88, 1.00, 0.82), (0.96, 0.72, 0.88)]),
}
LODS = {"lod0": 16, "lod1": 12, "lod2": 8}      # multiples of 4 so the ring hits full width and height
ROOF_T = 0.035            # roof panel thickness (m)


def _ring(n: int, w: float, b: float, t: float, top_w: float | None = None):
    """Rounded cross-section, n points, going round from the bottom centre. top_w narrows the top."""
    top_w = w if top_w is None else top_w
    pts = []
    for k in range(n):
        a = 2 * math.pi * k / n
        s, c = math.sin(a), -math.cos(a)               # c = -1 bottom, +1 top
        f = (c + 1) / 2                                 # 0 bottom .. 1 top
        hw = w + (top_w - w) * f
        # superellipse for a boxy-but-rounded section
        e = 0.45
        x = hw * math.copysign(abs(s) ** e, s)
        y = b + (t - b) * (0.5 + 0.5 * math.copysign(abs(c) ** e, c))
        pts.append((x, y))
    return pts


def _loft(stations, n):
    """stations: list of (z, ring points). Returns flat position list and index list (closed ends)."""
    pos, idx = [], []
    for z, ring in stations:
        for x, y in ring:
            pos += [round(x, 4), round(y, 4), round(z, 4)]
    S = len(stations)
    for i in range(S - 1):
        for k in range(n):
            a, b = i * n + k, i * n + (k + 1) % n
            c, d = a + n, b + n
            idx += [a, c, b, b, c, d]
    for i, flip in ((0, True), (S - 1, False)):        # end caps (fan around a centre vertex)
        z, ring = stations[i]
        cx = 0.0
        cy = sum(p[1] for p in ring) / n
        ci = len(pos) // 3
        pos += [cx, round(cy, 4), round(z, 4)]
        for k in range(n):
            a, b = i * n + k, i * n + (k + 1) % n
            idx += [ci, a, b] if flip else [ci, b, a]
    return pos, idx


def _interp(stations, u):
    for (u0, *a), (u1, *b) in zip(stations, stations[1:]):
        if u0 <= u <= u1:
            f = 0 if u1 == u0 else (u - u0) / (u1 - u0)
            return [x + (y - x) * f for x, y in zip(a, b)]
    return list(stations[-1][1:])


PROFILES = ROOT / "data" / "3d" / "cars" / "reference"


def _profile(name: str):
    f = PROFILES / name / "profile.json"
    return json.loads(f.read_text()) if f.exists() else None


def _belt_smooth(P: dict):
    """Belt line over the glass span: pillar gaps filled, then a running median (door frames make it jumpy)."""
    import numpy as np
    u, top = np.array(P["u"]), np.array(P["top"])
    raw = np.array([np.nan if b is None else b for b in P["belt"]], float)
    ok = ~np.isnan(raw) & (top - np.nan_to_num(raw) > 0.05)
    g0, g1 = u[ok].min(), u[ok].max()
    span = (u >= g0) & (u <= g1)
    b = np.interp(u, u[ok], raw[ok])
    k = 9
    pad = np.pad(b, k // 2, mode="edge")
    med = np.array([np.median(pad[i:i + k]) for i in range(len(b))])
    med = np.clip(med, 0.50, 0.80)
    return u, top, med, span, (float(g0), float(g1))


def profile_mesh(m, n: int, P: dict) -> dict:
    """Mesh from a traced side profile (recon/car_profile.py): the roof/hood/tailgate line and the glass
    belt line follow the real car; plan-view tumblehome (half-width factors) still comes from the body style."""
    import numpy as np
    st = STYLES[m.body]
    L, W, H, WB = m.length_mm / 1000, m.width_mm / 1000, m.height_mm / 1000, m.wheelbase_mm / 1000
    u, top, belt, span, (g0, g1) = _belt_smooth(P)
    hw = W / 2
    z = lambda q: -L / 2 + q * L                          # noqa: E731
    idx = sorted(set([0, 1, len(u) - 2, len(u) - 1] + list(range(0, len(u), 3))
                     + [int(np.argmin(np.abs(u - q))) for q, *_ in st["body"]]))
    # the widest style station must land exactly: snap those u values onto the grid
    body, glass, roof = [], [], []
    for i in idx:
        q = float(u[i])
        b, _, f = _interp(st["body"], q)
        near = [sf for su, _, _, sf in st["body"] if abs(su - q) < 0.5 / len(u)]
        f = max([f] + near)
        b = b * H + (0.05 if i in (0, len(u) - 1) else 0.0)
        t = float(top[i]) * H
        has_glass = bool(span[i]) and t - belt[i] * H > 0.04
        bt = belt[i] * H if has_glass else t
        bt = max(bt, b + 0.15)
        body.append((z(q), _ring(n, hw * f / 0.97, b, bt, hw * f * 0.94 / 0.97)))   # side point = hw*f
        if has_glass:
            glass.append((z(q), _ring(n, hw * f * 0.94, bt - 0.03, max(bt + 0.02, t - ROOF_T), hw * f * 0.80)))
            if t >= 0.93 * H:
                roof.append((z(q), _ring(n, hw * f * 0.81, t - ROOF_T - 0.015, t)))
    empty = [(0.0, _ring(n, 0.001, 0, 0.001))] * 2
    out_body, out_glass, out_roof = _loft(body, n), _loft(glass if len(glass) > 1 else empty, n), _loft(roof if len(roof) > 1 else empty, n)
    r = P.get("tyre_r_m") or st["wheel_r"]
    wu = [w["u"] for w in P["wheels"]]
    mid = (wu[0] + wu[1]) / 2 * L - L / 2                # traced axle pair, spaced at the data wheelbase
    wheels = [[round(sx * (hw - 0.13), 4), r, round(az, 4)] for az in (mid - WB / 2, mid + WB / 2) for sx in (-1, 1)]
    return dict(body=dict(position=out_body[0], index=out_body[1]), glass=dict(position=out_glass[0], index=out_glass[1]),
                roof=dict(position=out_roof[0], index=out_roof[1]), wheels=wheels, wheel_r=r, wheel_w=0.19,
                profile_source=P.get("source"))


def plan(m) -> dict:
    """Top-view (plan) layout along the length, u = 0 front .. 1 rear: half-width factor per station and the
    glass / roof zones from the traced side profile (or the body style when there is no profile)."""
    st = STYLES[m.body]
    P = _profile(m.model)
    us = [round(k / 40, 4) for k in range(41)]
    half = [round(_interp(st["body"], u)[2], 3) for u in us]
    if P:
        import numpy as np
        u, top = np.array(P["u"]), np.array(P["top"])
        gl = np.array([b is not None and t - b > 0.05 for b, t in zip(P["belt"], P["top"])])
        g0, g1 = float(u[gl].min()), float(u[gl].max())
        roof = gl & (top >= 0.95)
        r0, r1 = (float(u[roof].min()), float(u[roof].max())) if roof.any() else (g0 + 0.1, g1 - 0.05)
        wheels = [w["u"] for w in P["wheels"]]
    else:
        g0, g1 = st["cabin"][0][0], st["cabin"][-1][0]
        r0, r1 = st["roof_u"]
        fo = (m.length_mm - m.wheelbase_mm) * st["front"] / m.length_mm
        wheels = [fo, fo + m.wheelbase_mm / m.length_mm]
    return dict(u=us, half=half, glass=[round(g0, 3), round(g1, 3)], roof=[round(r0, 3), round(r1, 3)],
                wheels=[round(w, 3) for w in wheels], traced=bool(P))


def model_mesh(m, n: int) -> dict:
    P = _profile(m.model)
    if P:
        return profile_mesh(m, n, P)
    st = STYLES[m.body]
    L, W, H, WB = m.length_mm / 1000, m.width_mm / 1000, m.height_mm / 1000, m.wheelbase_mm / 1000
    z = lambda u: -L / 2 + u * L                           # noqa: E731  front at -L/2
    hw = W / 2
    body = _loft([(z(u), _ring(n, hw * f, b * H, t * H)) for u, b, t, f in st["body"]], n)
    # cabin (glass): bottom follows the body top at that station
    cab = []
    for u, t, f in st["cabin"]:
        _, bt, bf = _interp(st["body"], u)
        top = min(t * H, H - ROOF_T)
        cab.append((z(u), _ring(n, hw * bf * 0.97, bt * H - 0.02, top, hw * f)))
    glass = _loft(cab, n)
    # roof panel: flat-ish slab over the roof span, top exactly at H
    r0, r1 = st["roof_u"]
    roof_st = []
    for u in (r0, (r0 + r1) / 2, r1):
        _, f = _interp(st["cabin"], u)
        roof_st.append((z(u), _ring(n, hw * f * 0.96, H - ROOF_T - 0.01, H)))
    roof = _loft(roof_st, n)
    front_ovh = (L - WB) * st["front"]
    r = st["wheel_r"]
    axle_f = -L / 2 + front_ovh
    wheels = [[round(sx * (hw - 0.13), 4), r, round(az, 4)] for az in (axle_f, axle_f + WB) for sx in (-1, 1)]
    return dict(body=dict(position=body[0], index=body[1]), glass=dict(position=glass[0], index=glass[1]),
                roof=dict(position=roof[0], index=roof[1]), wheels=wheels, wheel_r=r, wheel_w=0.19)


def build() -> dict:
    cat = load_catalog()
    out = dict(note="Original parametric shapes sized from data/models.csv; not copies of any maker's model.",
               frame="x right, y up, front at -z; origin = footprint centre on ground", models={})
    for name, m in cat.models.items():
        out["models"][name] = dict(
            body=m.body, dims_m=dict(length=m.length_mm / 1000, width=m.width_mm / 1000, height=m.height_mm / 1000,
                                     wheelbase=m.wheelbase_mm / 1000),
            slot_class=cat.slot_class(name), plan=plan(m), lods={k: model_mesh(m, n) for k, n in LODS.items()})
    return out


def bbox(mesh: dict) -> tuple[list, list]:
    xs, ys, zs = [], [], []
    for part in ("body", "glass", "roof"):
        p = mesh[part]["position"]
        xs += p[0::3]; ys += p[1::3]; zs += p[2::3]
    ys += [w[1] - mesh["wheel_r"] for w in mesh["wheels"]]          # tyres touch the ground
    return [min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)]


def main():
    data = build()
    OUT.write_text(json.dumps(data, separators=(",", ":")))
    for k, v in data["models"].items():
        lo, hi = bbox(v["lods"]["lod0"])
        print(f"{k:7s} L {hi[2]-lo[2]:.3f}  W {hi[0]-lo[0]:.3f}  H {hi[1]-lo[1]:.3f}  ({v['body']})")
    print("wrote", OUT, f"{OUT.stat().st_size/1e3:.0f} kB")


if __name__ == "__main__":
    main()
