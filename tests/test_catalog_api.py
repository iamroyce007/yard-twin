"""The API refuses model/variant/colour combinations not in data/colours.csv, and stores dual-tones with their roof."""
import pytest
from fastapi.testclient import TestClient

from twin.db import make_vin


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import os
    os.environ["YARD_DB"] = str(tmp_path_factory.mktemp("db") / "yard.db")
    import api.main as M
    M.config().setdefault("api", {})["autostart"] = False
    with TestClient(M.app) as c:
        yield c


def test_catalog_endpoint(client):
    d = client.get("/catalog").json()
    assert {m["model"] for m in d["models"]} == {"Kwid", "Kiger", "Triber", "Duster"}
    assert d["slot_class"] == {"Kwid": "HATCHBACK", "Kiger": "HATCHBACK", "Triber": "HATCHBACK", "Duster": "SEDAN"}


@pytest.mark.parametrize("body,reason", [
    (dict(model="Kwid", variant="Climber MT", colour="Outback Bronze", tone="dual"), "only as single-tone"),
    (dict(model="Kwid", variant="Climber MT", colour="Fiery Red"), "not offered on Kwid Climber"),
    (dict(model="Duster", variant="Authentic 1.0T MT", colour="River Blue"), "not offered on Duster Authentic"),
    (dict(model="Magnite", variant="XE", colour="White"), "not in data/models.csv"),
    (dict(model="Kwid", variant="Evolution MT", colour="Fiery Red", body_type="SUV"), "slot class HATCHBACK"),
])
def test_arrive_refuses(client, body, reason):
    r = client.post("/vin/arrive", json=dict(body, vin=make_vin("MEX", "TESTR", "T", "C", 990001)))
    assert r.status_code in (400, 422)
    assert reason in r.json()["detail"]


def test_arrive_accepts_dual_tone(client):
    vin = make_vin("MEX", "TESTA", "T", "C", 990002)
    r = client.post("/vin/arrive", json=dict(vin=vin, model="Kiger", variant="Techno 1.0 MT", colour="Radiant Red", tone="dual"))
    assert r.status_code == 200, r.text
    v = client.get(f"/vin/{vin}").json()
    assert v["colour"] == "Radiant Red dual-tone" and v["roof_colour"] == "Mystery Black" and v["body_type"] == "HATCHBACK"
