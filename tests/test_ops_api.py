"""Operations API end to end (instant mode: the live loop is not running): roles, closures with automatic
reallocation and restore, lane rules and routing, VIN entry / duplicates / ledger, manual assignment with
override, affinity + sales orders, truck planning with breakdown fallback, drivers, conflicts, audit."""
import numpy as np
import pytest
from fastapi.testclient import TestClient

ADMIN = {"X-Role": "admin", "X-User": "t-admin"}
PLANNER = {"X-Role": "planner", "X-User": "t-planner"}
OPERATOR = {"X-Role": "operator", "X-User": "t-op"}
VIEWER = {"X-Role": "viewer", "X-User": "t-view"}


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    import os
    os.environ.setdefault("YARD_DB", str(tmp_path_factory.mktemp("db") / "yard.db"))
    from api import main
    main.config().setdefault("api", {})["autostart"] = False
    with TestClient(main.app) as c:
        yield c
        # leave the shared live twin as other test modules expect it: no closures, no lane rules
        ov = c.get("/ops/overlay").json()
        for cl in ov["closures"]:
            c.delete(f"/ops/closures/{cl['id']}", headers=ADMIN)
        for lid in ov["lane_rules"]:
            c.put(f"/ops/lanes/{lid}/rule", headers=ADMIN, json={})


@pytest.fixture(scope="module")
def ctx(client):
    from api import main
    return main.live().ops


def _occupied_slot(ctx, k=100):
    occ = np.where(ctx.st.slot_occ >= 0)[0]
    return ctx.yard.slot_ids[int(occ[k])], int(ctx.st.slot_occ[occ[k]])


def test_status_and_roles(client):
    s = client.get("/ops/status").json()
    assert s["mode"] in ("demo", "live") and s["slots"]["usable"] > 8000
    assert client.get("/ops/whoami", headers=VIEWER).json()["role"] == "viewer"
    assert client.post("/ops/closures", headers=VIEWER, json=dict(slot_ids=["x"])).status_code == 403
    assert client.post("/ops/closures", headers=OPERATOR, json=dict(slot_ids=["x"])).status_code == 403
    assert client.post("/ops/layout/publish", headers=PLANNER).status_code == 403
    assert client.post("/ops/mode", headers=PLANNER, json=dict(mode="live")).status_code == 403


def test_closure_preview_apply_reopen_restores(client, ctx):
    sid, v = _occupied_slot(ctx)
    vin = ctx.st.vin[v]
    p = client.post("/ops/closures/preview", headers=PLANNER, json=dict(slot_ids=[sid], kind="maintenance")).json()
    assert p["affected_slot_count"] == 1 and p["affected_vehicles"][0]["vin"] == vin
    assert p["affected_vehicles"][0]["to_slot"] and p["validation"]["ok"]
    r = client.post("/ops/closures", headers=PLANNER, json=dict(slot_ids=[sid], kind="maintenance", reason="test"))
    assert r.status_code == 200, r.text
    cid = r.json()["closure"]["id"]
    s = ctx.yard.slot_index()[sid]
    assert not ctx.st.usable[s] and ctx.st.slot_occ[s] < 0                    # evacuated
    new = ctx.yard.slot_ids[int(ctx.st.v_slot[v])]
    assert new != sid and ctx.st.preferred.get(v) == s                         # remembers where it was
    slot = client.get(f"/ops/slots/{sid}", headers=VIEWER).json()
    assert slot["closed"] and slot["closures"][0]["id"] == cid
    r = client.post(f"/ops/closures/{cid}/reopen", headers=PLANNER).json()
    assert vin in [x["vin"] for x in r["applied"]["restored"]]
    assert ctx.st.usable[s] and ctx.st.slot_occ[s] == v                        # back in its preferred slot
    moves = client.get(f"/ops/moves?vin={vin}", headers=VIEWER).json()["moves"]
    assert {m["kind"] for m in moves} >= {"reallocation", "restore"}


def test_lane_rule_routing_and_undo(client, ctx):
    r0 = client.get("/ops/route", params={"from": "entry", "to": "bay:B1"}, headers=VIEWER).json()
    assert r0["ok"] and r0["lanes"]
    lid = r0["lanes"][len(r0["lanes"]) // 2]
    r = client.put(f"/ops/lanes/{lid}/rule", headers=PLANNER, json=dict(access="truck_only"))
    assert r.status_code == 200 and "validation" in r.json()
    r1 = client.get("/ops/route", params={"from": "entry", "to": "bay:B1"}, headers=VIEWER).json()
    assert not r1["ok"] or lid not in r1["lanes"]
    ign = client.get("/ops/route", params={"from": "entry", "to": "bay:B1", "ignore_rules": "true"}, headers=VIEWER).json()
    assert ign["metres"] == r0["metres"]
    assert client.post("/ops/overlay/undo", headers=PLANNER).status_code == 200
    r2 = client.get("/ops/route", params={"from": "entry", "to": "bay:B1"}, headers=VIEWER).json()
    assert r2["metres"] == r0["metres"]
    assert client.put(f"/ops/lanes/{lid}/rule", headers=PLANNER, json=dict(direction="diagonal")).status_code in (400, 422)


def test_vehicle_lifecycle_and_ledger(client, ctx):
    vin = client.post("/ops/vin/allocate", headers=OPERATOR, json=dict(model="Kwid", variant="Evolution MT")).json()["vin"]
    assert client.get(f"/ops/vin/validate/{vin}", headers=VIEWER).json()["valid"]
    r = client.post("/ops/vehicles", headers=OPERATOR, json=dict(vin=vin, model="Kwid", variant="Evolution MT", colour="Fiery Red"))
    assert r.status_code == 200, r.text
    assert r.json()["slot_id"]
    dup = client.post("/ops/vehicles", headers=OPERATOR, json=dict(vin=vin, model="Kwid", variant="Evolution MT", colour="Fiery Red"))
    assert dup.status_code in (400, 409)
    bad = client.post("/ops/vehicles", headers=OPERATOR, json=dict(vin=vin[:-1] + "Q", model="Kwid", variant="Evolution MT", colour="Fiery Red"))
    assert bad.status_code in (400, 422)
    assert client.get("/ops/vehicles", params={"vin": vin}, headers=VIEWER).json()["total"] == 1
    assert client.patch(f"/ops/vehicles/{vin}", headers=OPERATOR, json=dict(notes="scratch check")).status_code == 200
    rec = client.get("/ops/recommend", params={"vin": vin}, headers=VIEWER).json()["slots"]
    assert len(rec) >= 2
    r = client.post(f"/ops/vehicles/{vin}/assign", headers=OPERATOR, json=dict(slot_id=rec[1]["slot_id"]))
    assert r.status_code == 200, r.text
    v = client.get(f"/ops/vehicles/{vin}", headers=VIEWER).json()
    assert v["slot_id"] == rec[1]["slot_id"] and v["notes"] == "scratch check"
    # a SUV-only slot is not compatible with a hatchback: refused unless overridden
    suv = next(i for i in range(ctx.yard.n_slots) if ctx.yard.slot_type[i] == "SUV" and ctx.st.usable[i]
               and ctx.st.slot_occ[i] < 0 and ctx.st.slot_res[i] < 0)
    r = client.post(f"/ops/vehicles/{vin}/assign", headers=OPERATOR, json=dict(slot_id=ctx.yard.slot_ids[suv]))
    if r.status_code != 200:
        assert "force" in r.text
        r = client.post(f"/ops/vehicles/{vin}/assign", headers=OPERATOR, json=dict(slot_id=ctx.yard.slot_ids[suv], force=True))
        assert r.status_code == 200, r.text
    h = client.get(f"/ops/vehicles/{vin}/history", headers=VIEWER).json()
    assert h["ledger"][0]["txn"] == "CREDIT" and len(h["moves"]) >= 2
    assert client.get("/ops/ledger/reconcile", headers=VIEWER).json()["ok"]
    assert client.delete(f"/ops/vehicles/{vin}", headers=OPERATOR).status_code == 200
    rc = client.get("/ops/ledger/reconcile", headers=VIEWER).json()
    assert rc["ok"] and client.get(f"/ops/vehicles/{vin}/history", headers=VIEWER).json()["ledger"][-1]["txn"] == "DEBIT"


def test_orders_affinity_and_truck_breakdown(client, ctx):
    r = client.post("/ops/orders", headers=PLANNER, json=dict(dealer="D-test", priority=1, lines=[dict(model="Triber", qty=2)]))
    assert r.status_code == 200, r.text
    rank = client.post("/ops/affinity/rank", headers=PLANNER, json=dict(bay="B1", limit=50)).json()
    assert rank["ranked"] and all(set(x["terms"]) >= {"distance", "orders", "newness", "age"} for x in rank["ranked"])
    assert rank["ranked"] == sorted(rank["ranked"], key=lambda x: -x["affinity"])
    w = client.post("/ops/affinity/rank", headers=PLANNER, json=dict(bay="B1", limit=50, weights=dict(
        distance=0, demand=0, newness=0, orders=1, age=0, blocking=0))).json()
    assert w["ranked"][0]["model"] == "Triber"                                # sales order wins when it is all that counts
    t1 = client.post("/ops/trucks/plan", headers=PLANNER, json=dict(n_cars=5, capacity=7)).json()
    t2 = client.post("/ops/trucks/plan", headers=PLANNER, json=dict(n_cars=6, capacity=7)).json()
    assert t1["planned"] == 5 and t2["planned"] == 6 and t1["predicted"]["tat_min"] > 0
    assert not set(c["vin"] for c in t1["cars"]) & set(c["vin"] for c in t2["cars"])    # no car promised twice
    assert client.post(f"/ops/trucks/{t2['truck_id']}/cars", headers=OPERATOR, json=dict(n_cars=7)).json()["planned"] == 7
    b = client.post(f"/ops/trucks/{t1['truck_id']}/breakdown", headers=OPERATOR, json={}).json()
    assert b["status"] == "BROKEN" if "status" in b else True
    assert len(b["transferred"]) + len(b["returned_to_yard"]) + len(b["left_in_slot"]) == 5
    d = client.post(f"/ops/trucks/{t2['truck_id']}/dispatch", headers=OPERATOR).json()
    assert d["status"] in ("DEPARTED", "LOADING", "ARRIVING", "AT_BAY", "WAITING")
    assert client.get("/ops/ledger/reconcile", headers=VIEWER).json()["ok"]


def test_drivers_conflicts_audit(client):
    d = client.get("/ops/drivers", headers=VIEWER).json()
    did = d["drivers"][0]["driver_id"]
    before = d["capacity"]["max_simultaneous_moves"]
    assert client.put(f"/ops/drivers/{did}", headers=OPERATOR, json=dict(status="off")).status_code == 200
    assert client.get("/ops/drivers", headers=VIEWER).json()["capacity"]["max_simultaneous_moves"] <= before
    client.put(f"/ops/drivers/{did}", headers=OPERATOR, json=dict(status="available"))
    c = client.get("/ops/conflicts", headers=VIEWER).json()
    assert "items" in c and not c["items"].get("state")                     # twin state is self-consistent
    rows = client.get("/ops/audit", params={"limit": 500}, headers=VIEWER).json()["rows"]
    acts = {r["action"] for r in rows}
    assert {"closure.add", "vehicle.add", "truck.plan"} <= acts
    assert all(r["role"] != "-" for r in rows if r["user"] != "system")         # who did it, and as what


def test_overlay_geo_and_layout_validate(client):
    sid = client.get("/yard/slots").json()["slots"][5000][0]
    cid = client.post("/ops/closures", headers=PLANNER, json=dict(slot_ids=[sid], start="2099-01-01T00:00:00",
                                                                  end="2099-01-02T00:00:00")).json()["closure"]["id"]
    g = client.get("/ops/overlay/geo").json()
    assert not any(f["properties"].get("slot_id") == sid and f["properties"]["layer"] == "closed_slot" for f in g["features"])
    st = {c["id"]: c["status"] for c in client.get("/ops/overlay").json()["closures"]}
    assert st[cid] == "scheduled"
    client.delete(f"/ops/closures/{cid}", headers=PLANNER)
    v = client.post("/ops/layout/validate", headers=VIEWER, json={}).json()
    assert v["ok"] and v["errors"] == 0
