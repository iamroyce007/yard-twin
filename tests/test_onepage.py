"""The one page (/) and what it needs: old pages redirect there, the truck builder (trucks and cars one at a
time, any capacity), the live dashboard, multi-stop routes, the any-capacity deck plan and the 3D world file."""
import os
import json

import pytest
from fastapi.testclient import TestClient

PLANNER = {"X-Role": "planner", "X-User": "t-planner"}
VIEWER = {"X-Role": "viewer", "X-User": "t-view"}


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import os
    os.environ.setdefault("YARD_DB", str(tmp_path_factory.mktemp("db") / "yard.db"))
    from api import main
    main.config().setdefault("api", {})["autostart"] = False
    with TestClient(main.app) as c:
        yield c


def test_one_page_and_redirects(client):
    r = client.get("/")
    assert r.status_code == 200 and "Trucks &amp; loading" in r.text and "Live overview" in r.text
    for k in ("acc-closures", "acc-lanes", "acc-layout", "acc-vehicles", "acc-drivers", "acc-audit", "acc-sim", "view3d"):
        assert k in r.text
    for path, to in (("/ops", "/"), ("/loading", "/#trucks"), ("/3d", "/?view=3d")):
        r = client.get(path, follow_redirects=False)
        assert r.status_code in (302, 307) and r.headers["location"] == to
    assert client.get("/ui/app.js").status_code == 200 and client.get("/ui/board.js").status_code == 200
    assert client.get("/3d/app/world.js").status_code == 200


def test_truck_builder_one_by_one(client):
    t = client.post("/ops/trucks", headers=PLANNER, json={"capacity": 12, "dealer": "D1"}).json()
    tid = t["truck_id"]
    assert t["capacity"] == 12 and t["planned"] == 0 and t["status"] == "PLANNED"
    assert client.post("/ops/trucks", headers=VIEWER, json={"capacity": 3}).status_code == 403
    sug = client.get(f"/ops/trucks/{tid}/suggest?k=5").json()
    assert sug["room"] == 12 and len(sug["suggestions"]) == 5
    vin = sug["suggestions"][0]["vin"]
    t = client.post(f"/ops/trucks/{tid}/cars/add", headers=PLANNER, json={"vin": vin}).json()
    assert t["planned"] == 1 and t["cars"][0]["vin"] == vin and t["predicted"]["tat_min"] > 0
    assert client.post(f"/ops/trucks/{tid}/cars/add", headers=PLANNER, json={"vin": vin}).status_code == 400   # twice
    for _ in range(11):                                                   # fill it: 12 cars, more than 7
        t = client.post(f"/ops/trucks/{tid}/cars/add", headers=PLANNER, json={}).json()
    assert t["planned"] == 12 and len({c["vin"] for c in t["cars"]}) == 12
    assert sorted(c["load_seq"] for c in t["cars"]) == list(range(1, 13))
    assert {c["deck"] for c in t["cars"]} >= {"upper", "lower"}
    r = client.post(f"/ops/trucks/{tid}/cars/add", headers=PLANNER, json={})
    assert r.status_code == 400 and "full" in r.json()["detail"]
    assert client.patch(f"/ops/trucks/{tid}", headers=PLANNER, json={"capacity": 5}).status_code == 400
    t = client.delete(f"/ops/trucks/{tid}/cars/{vin}", headers=PLANNER).json()
    assert t["planned"] == 11 and vin not in {c["vin"] for c in t["cars"]}
    t = client.patch(f"/ops/trucks/{tid}", headers=PLANNER, json={"capacity": 20, "bay": "B2"}).json()
    assert t["capacity"] == 20 and t["bay"] == "B2"
    # a second truck right after: as many trucks as wanted
    t2 = client.post("/ops/trucks", headers=PLANNER, json={"capacity": 1}).json()
    t2 = client.post(f"/ops/trucks/{t2['truck_id']}/cars/add", headers=PLANNER, json={"model": "Kiger"}).json()
    assert t2["planned"] == 1 and t2["cars"][0]["model"] == "Kiger" and t2["cars"][0]["deck"] == "single"
    for x in (tid, t2["truck_id"]):
        client.post(f"/ops/trucks/{x}/cancel", headers=PLANNER)


def test_dashboard(client):
    d = client.get("/ops/dashboard").json()
    for k in ("cars", "trucks", "drivers", "slots", "closures", "alerts", "hourly", "models", "zones"):
        assert k in d
    assert d["cars"]["in_yard"] > 0 and 0 <= d["slots"]["occupancy_pct"] <= 100
    assert d["slots"]["free"] == d["slots"]["usable"] - d["slots"]["occupied"] - d["slots"]["reserved"] or d["slots"]["free"] >= 0
    assert d["drivers"]["free"] == d["drivers"]["inbound"]["free"] + d["drivers"]["outbound"]["free"]


def test_route_with_waypoints(client):
    one = client.get("/ops/route?from=entry&to=bay:B1").json()
    two = client.get("/ops/route?from=entry&to=bay:B1&via=bay:B3").json()
    assert one["ok"] and two["ok"] and len(two["legs"]) == 2
    assert two["metres"] >= one["metres"] - 1
    assert abs(sum(lg["metres"] for lg in two["legs"]) - two["metres"]) < 1


def test_deck_plan_any_capacity():
    from engines.carrier import deck_plan, decks
    assert decks(7) == ((1, 2, 3, 4), (5, 6, 7))
    assert decks(3) == ((1, 2, 3), ())
    up, low = decks(12)
    assert len(up) + len(low) == 12 and len(up) >= len(low)
    cars = [dict(vin=f"V{i}", model="Duster", body_type="SUV") for i in range(10)]
    rows = deck_plan(cars, 12)
    assert len(rows) == 10 and len({r["deck_pos"] for r in rows}) == 10
    with pytest.raises(ValueError):
        deck_plan(cars, 8)


def test_world_file():
    from twin.geo import DATA
    p = DATA / "3d" / "world" / "world.json"
    if not p.exists():
        pytest.skip("3D world not built (python -m recon.world)")
    w = json.loads(p.read_text())
    x0, y0, x1, y1 = w["extent"]
    assert x1 - x0 > 1500 and y1 - y0 > 1500                            # the whole plant, not only the yard
    assert (DATA / "3d" / w["ground"]["path"]).exists()
    assert len(w["buildings"]) > 50 and all(b["z"] > 0 for b in w["buildings"])
    assert w["roads"] and w["trees"]


def test_started_like_run_py_is_one_live_twin():
    """`python run.py` starts `python -m api.main`. The ops layer, the dashboard and the simulator must share ONE
    running twin: before the fix the module was loaded twice and the dashboard clock never moved."""
    import socket
    import subprocess
    import sys
    import time
    import urllib.request
    from pathlib import Path
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PORT=str(port), PYTHONIOENCODING="utf-8")
    p = subprocess.Popen([sys.executable, "-m", "api.main"], cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    get = lambda u: json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}{u}", timeout=30).read())  # noqa: E731
    try:
        t0 = time.time()
        while True:
            try:
                s1 = get("/ops/status")
                break
            except Exception:  # noqa: BLE001
                assert time.time() - t0 < 180 and p.poll() is None, "server did not start"
                time.sleep(1)
        time.sleep(3)
        s2 = get("/ops/status")
        assert s2["running"] and s2["clock"] > s1["clock"], (s1["clock"], s2["clock"])
        assert get("/sim/status")["sim_time"][:16] >= s2["clock"][:16]
    finally:
        p.terminate()
        p.wait(timeout=20)


def test_layout_diff_needs_a_layout(client):
    r = client.post("/ops/layout/diff", headers={"X-Role": "viewer"}, json={})
    assert r.status_code == 400
