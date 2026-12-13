"""Defect reporting through the API (user, 2026-12-11): defective VIN held, same-spec fallback promised."""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import os
    os.environ["YARD_DB"] = str(tmp_path_factory.mktemp("db") / "yard.db")
    from api import main
    main.config().setdefault("api", {})["autostart"] = False
    with TestClient(main.app) as c:
        yield c


def test_plan_defect_fallback(client):
    ex = client.get("/loading/example").json()
    assert len(ex) == 7 and all(len(t["vins"]) == 7 for t in ex)
    p = client.post("/loading/plan", json={"trucks": ex[:2]}).json()
    car = p["trucks"][0]["cars"][0]
    assert car["ok"] and car["slot_id"] and car["model"] and car["variant"] and car["colour"] and car["slot_lonlat"]
    assert p["trucks"][0]["bay"] in ("B1", "B2", "B3")
    d = client.post("/loading/dispatch", json={"trucks": ex[:1]}).json()
    tid = d["dispatched"][0]
    vin = ex[0]["vins"][0]
    r = client.post("/loading/defect", json={"vin": vin, "defect": "scratch on rear door"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["held"] and res["truck_id"] == tid
    if res["replacement"]:
        rep = client.get(f"/loading/vin/{res['replacement']['vin']}").json()
        assert (rep["model"], rep["variant"], rep["colour"]) == (car["model"], car["variant"], car["colour"])
    assert client.post("/loading/defect", json={"vin": vin}).status_code == 409
    assert any(x["vin"] == vin for x in client.get("/loading/defects").json())
    again = client.post("/loading/plan", json={"trucks": [{"truck_id": "X", "vins": [vin]}]}).json()["trucks"][0]["cars"][0]
    assert again["vin"] != vin and (again.get("substituted_for") or {}).get("vin") == vin or not again["ok"]
    assert client.post("/loading/defect/clear", json={"vin": vin}).status_code == 200
