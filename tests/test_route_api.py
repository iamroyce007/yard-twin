"""Phase 5 API: /route, /route/demo, /routing/graph."""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import os
    os.environ["YARD_DB"] = str(tmp_path_factory.mktemp("db") / "yard.db")   # never touch a running server's DB
    from api import main
    main.config().setdefault("api", {})["autostart"] = False
    with TestClient(main.app) as c:
        yield c


def test_route_slot_to_bay(client):
    from api.main import live
    sid = next(s for s, ok in zip(live().yard.slot_ids, live().yard.reachable) if ok)
    r = client.get("/route", params={"from": f"slot:{sid}", "to": "bay:B1", "model": "Duster", "every": 4})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["fields"][0] == "t" and d["samples"][0][d["fields"].index("v")] == 0
    assert d["length_m"] > 0 and d["duration_s"] > 0
    gi = d["fields"].index("gear")
    rev = [s for s in d["samples"] if s[gi] == "R"]
    assert all(abs(s[d["fields"].index("v")]) <= 8 / 3.6 + 1e-6 for s in rev)


def test_route_rejects_unknown(client):
    assert client.get("/route", params={"from": "nowhere", "to": "bay:B1"}).status_code == 400
    assert client.get("/route", params={"from": "entry", "to": "bay:B1", "model": "Model T"}).status_code == 422


def test_route_demo_and_graph(client):
    d = client.get("/route/demo", params={"n": 3}).json()
    assert len(d["trips"]) >= 1
    g = client.get("/routing/graph").json()
    assert len(g["segments"]) > 1000 and g["fields"][-1] == "two_way"
