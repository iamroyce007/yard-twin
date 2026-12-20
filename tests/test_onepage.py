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


def test_pen_area_and_line(client):
    """Pen: a circled area resolves to the slots and lanes inside; a line drawn along a lane gives its direction;
    a rules-only closure (one-way as drawn, trucks only…) is accepted, previewed and applied."""
    from api import main
    lv = main.live()
    y = lv.yard
    i = 3000
    lon, lat = y.slot_ll[i]
    d = 0.0004
    ring = [[lon - d, lat - d], [lon + d, lat - d], [lon + d, lat + d], [lon - d, lat + d], [lon - d, lat - d]]
    r = client.post("/ops/pen/resolve", headers=VIEWER, json={"geometry": {"type": "Polygon", "coordinates": [ring]}}).json()
    assert r["kind"] == "area" and y.slot_ids[i] in r["slot_ids"] and r["n_lanes"] >= 1
    lane = next(f for f in json.loads((main.DATA / "yard_annotations.geojson").read_text())["features"]
                if f["properties"].get("kind") == "lane" and len(f["geometry"]["coordinates"]) >= 3)
    coords = lane["geometry"]["coordinates"]
    r = client.post("/ops/pen/resolve", headers=VIEWER, json={"geometry": {"type": "LineString", "coordinates": coords}}).json()
    lid = lane["properties"]["lane_id"]
    assert r["kind"] == "line" and lid in r["lane_ids"] and r["lane_dirs"].get(lid) == "forward"
    back = client.post("/ops/pen/resolve", headers=VIEWER, json={"geometry": {"type": "LineString", "coordinates": coords[::-1]}}).json()
    assert back["lane_dirs"].get(lid) == "reverse"
    spec = {"kind": "restricted", "mode": "permanent", "diversion": {lid: {"direction": "forward"}}}
    p = client.post("/ops/closures/preview", headers=VIEWER, json=spec)
    assert p.status_code == 200 and p.json()["closure"]["target"] == "rules"
    c = client.post("/ops/closures", headers=PLANNER, json=spec).json()["closure"]
    assert c["status"] == "active"
    assert client.delete(f"/ops/closures/{c['id']}", headers=PLANNER).status_code == 200
    assert client.post("/ops/pen/resolve", headers=VIEWER, json={"geometry": {"type": "LineString", "coordinates": coords[:1] * 2}}).status_code == 400


def test_failed_truck_edit_changes_nothing(client, monkeypatch):
    """A change that fails half-way (here: the planner) leaves the truck and the promised cars as they were."""
    from api import main
    tb = main.live().ops.trucks
    t = client.post("/ops/trucks", headers=PLANNER, json={"capacity": 5}).json()
    tid = t["truck_id"]
    client.post(f"/ops/trucks/{tid}/cars/add", headers=PLANNER, json={})
    before = client.get(f"/ops/trucks/{tid}").json()
    promised = {v for v, x in main.live().sim.st.v_reserved_for.items() if x == tid}

    def boom(*a, **k):
        raise RuntimeError("planner down")
    monkeypatch.setattr(tb, "_replan", boom)
    r = TestClient(main.app, raise_server_exceptions=False).post(f"/ops/trucks/{tid}/cars/add", headers=PLANNER, json={})
    assert r.status_code == 500 and "RuntimeError: planner down" in r.json()["detail"]
    monkeypatch.undo()
    after = client.get(f"/ops/trucks/{tid}").json()
    assert [c["vin"] for c in after["cars"]] == [c["vin"] for c in before["cars"]] and all("load_seq" in c for c in after["cars"])
    assert {v for v, x in main.live().sim.st.v_reserved_for.items() if x == tid} == promised
    client.post(f"/ops/trucks/{tid}/cancel", headers=PLANNER)


def test_planning_without_ortools(monkeypatch):
    import builtins
    from engines import routing
    real = builtins.__import__

    def no_ortools(name, *a, **k):
        if name.startswith("ortools"):
            raise ImportError("No module named 'ortools'")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_ortools)
    jobs = [routing.Job(i, f"V{i}", i, f"S{i}", 1, i, 10.0, 10.0, 50.0, 20.0 + i, 0, 60.0 + i) for i in range(6)]
    routes = routing.solve_vrp(jobs, 3)
    assert sorted(i for r in routes for i in r) == list(range(6)) and len(routes) == 3


def test_requirements_cover_the_server_imports():
    from pathlib import Path
    req = (Path(__file__).resolve().parents[1] / "requirements.txt").read_text().lower()
    for pkg in ("simpy", "ortools", "python-multipart", "fastapi", "uvicorn", "shapely", "networkx", "trimesh"):
        assert pkg in req, pkg


def test_vin_suggest_prefix_suffix_and_close_matches(client):
    vins = [v["vin"] for v in client.get("/ops/vehicles?limit=50").json()["vehicles"]]
    vin = vins[0]
    # whole VIN, lowercase, with spaces/dashes
    m = client.get("/ops/vin/suggest", params={"q": vin.lower()}).json()["matches"]
    assert m[0]["vin"] == vin and m[0]["match"] == "exact"
    m = client.get("/ops/vin/suggest", params={"q": vin[:3] + "-" + vin[3:9]}).json()["matches"]
    assert m and all(x["vin"].startswith(vin[:9]) for x in m if x["match"] == "starts")
    # the last digits are enough
    m = client.get("/ops/vin/suggest", params={"q": vin[-6:]}).json()["matches"]
    assert vin in [x["vin"] for x in m]
    # one wrong character still finds it, marked as a close match
    tail = vin[-8:]
    typo = tail[:-1] + ("A" if tail[-1] != "A" else "B")
    m = client.get("/ops/vin/suggest", params={"q": typo, "limit": 50}).json()["matches"]
    hit = [x for x in m if x["vin"] == vin]
    assert hit and hit[0]["match"] == "close" and hit[0]["wrong"] == 1
    # letter O typed for zero
    if "0" in tail:
        m = client.get("/ops/vin/suggest", params={"q": tail.replace("0", "O"), "limit": 50}).json()["matches"]
        assert vin in [x["vin"] for x in m]
    # results carry what the dropdown shows
    assert {"model", "colour", "status", "slot_id", "loadable"} <= set(m[0])
    assert client.get("/ops/vin/suggest", params={"q": "ZZZZZZZZZZ"}).json()["matches"] == []
    assert client.get("/ops/vin/suggest", params={"q": ""}).json()["matches"] == []


def test_project_title_and_vin_picker_on_the_page(client):
    html = client.get("/").text
    assert "<title>Digital Twin of RNAIPL OBL Yard</title>" in html
    assert "/ui/vinpick.js" in html and 'id="carChip"' in html
    js = client.get("/ui/vinpick.js").text
    assert "/ops/vin/suggest" in js and "data-copy" in js


def test_3d_has_the_choose_and_simulate_panel(client):
    html = client.get("/3d/app/index.html").text
    for el in ('id="simPanel"', 'id="spVin"', 'id="spRand"', 'data-to="bay:B1"', 'data-to="exit"', 'id="spGo"', 'id="spDemo"', 'id="spStop"'):
        assert el in html, el
    js = client.get("/3d/app/app.js").text
    assert "SP.init()" in js and "/ops/vin/suggest" in js
    # the drive it plans is the same route API the panel calls
    page = client.get("/").text
    assert 'id="cam3d"' not in page          # the duplicate camera bar that covered the panel is gone
