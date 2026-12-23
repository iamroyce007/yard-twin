"""Route estimate (twin/eta.py): validated distance, time to reach with a range, arrival time."""
import math

import pytest

from twin import drive, eta


@pytest.fixture(scope="module")
def yard():
    from twin.yard_model import load
    return load()


def _plan(y, k=0, bay="B1", model="Duster"):
    sid = [s for s, ok in zip(y.slot_ids, y.reachable) if ok][k]
    i = y.slot_index()[sid]
    src, dst = ("slot", sid), ("obl_bay", bay)
    return src, dst, drive.plan(y.graph.G, src, dst, model=model, start_heading=float(y.slot_heading[i]))


def test_lane_speed_kept_per_segment(yard):
    # regression: a run starting on the 5 km/h slot access used to be driven at 5 km/h all the way
    _, _, tr = _plan(yard)
    lims = {round(s["lim"] * 3.6) for s in tr.samples}
    assert {10, 15} & lims, lims
    assert tr.length_m / tr.duration_s * 3.6 > 8.0


def test_distance_validated(yard):
    src, dst, tr = _plan(yard, 5, "B2")
    e = eta.estimate(yard, yard.graph.G, tr, src, dst, model="Duster", n=200, seed=1)
    D = e["distance"]
    assert abs(D["route_m"] - D["remeasured_m"]) <= 0.01 * D["route_m"]
    assert D["route_m"] >= 0.98 * D["straight_m"]
    assert D["shortest_on_lanes_m"] is not None and D["route_m"] <= 1.25 * D["shortest_on_lanes_m"] + 30
    names = {c["name"]: c["level"] for c in e["checks"]}
    for k in ("distance re-measured from the path", "not shorter than the straight line", "speed within every lane's limit",
              "reversing within the reverse limit", "cornering within comfort", "time consistent with distance"):
        assert names[k] == "ok", (k, e["checks"])


def test_time_range_and_traffic(yard):
    src, dst, tr = _plan(yard, 7, "B1")
    G = yard.graph.G
    e0 = eta.estimate(yard, G, tr, src, dst, model="Duster", n=400, seed=2, now_iso="2026-11-02T08:00:00")
    T = e0["time"]
    assert T["p10_s"] <= T["p50_s"] <= T["p90_s"]
    assert T["no_traffic_s"] == pytest.approx(T["drive_s"] + T["start_s"] + T["end_s"] + T["gear_changes_s"], abs=0.2)
    assert T["end"] == "handover" and T["start_s"] > 0
    assert 0.7 * T["no_traffic_s"] < T["p50_s"] < 1.6 * T["no_traffic_s"]
    assert e0["eta"]["p10"] <= e0["eta"]["p50"] <= e0["eta"]["p90"] and e0["eta"]["p50"].startswith("2026-11-02T08:")
    busy = [(s["x"], s["y"]) for s in tr.samples[50::120]][:5]
    e1 = eta.estimate(yard, G, tr, src, dst, model="Duster", n=400, seed=2, moving_xy=busy)
    assert e1["traffic"]["on_route"] >= 3
    assert e1["time"]["p50_s"] > T["p50_s"] + 30          # cars on the route make it later


def test_shortest_distance_le_route(yard):
    src, dst, tr = _plan(yard, 11, "B3")
    d = eta.shortest_distance(yard.graph.G, src, dst)
    assert math.isfinite(d) and d <= tr.length_m * 1.15


def test_route_api_has_estimate():
    import os, tempfile
    os.environ.setdefault("YARD_DB", tempfile.mktemp(suffix=".db"))
    from fastapi.testclient import TestClient
    from api import main
    main.config().setdefault("api", {})["autostart"] = False
    with TestClient(main.app) as c:
        sid = next(s for s, ok in zip(main.live().yard.slot_ids, main.live().yard.reachable) if ok)
        d = c.get("/route", params={"from": f"slot:{sid}", "to": "bay:B1", "model": "Duster", "every": 4}).json()
        e = d["estimate"]
        assert e["valid"] and e["time"]["p50_s"] > d["duration_s"]
        assert "eta" in e and e["eta"]["p50"] > e["eta"]["now"]
        assert "estimate" not in c.get("/route", params={"from": f"slot:{sid}", "to": "bay:B1", "estimate": "false"}).json()
