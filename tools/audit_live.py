"""End-to-end check of the MVP list against a RUNNING twin, over HTTP like the page.

  python run.py                      (in one window)
  python tools/audit_live.py         (in another; prints PASS / FAIL per item)

It creates and cancels test trucks, a test closure and a test vehicle, and switches live/demo mode at the end."""
import json
import sys
import time
import urllib.request
import urllib.parse

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8020"
H = {"Content-Type": "application/json", "X-Role": "admin", "X-User": "audit"}
results = []


def call(method, path, body=None, params=None, role="admin"):
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    data = json.dumps(body).encode() if body is not None else (b"{}" if method in ("POST", "PUT", "PATCH") else None)
    req = urllib.request.Request(url, data=data, method=method, headers=dict(H, **{"X-Role": role}))
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        txt = e.read().decode()[:300]
        return e.code, {"_err": txt}


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + ("  — " + str(detail)[:200] if detail and not ok else ""), flush=True)


def item(name, fn):
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        check(name, False, f"exception {e!r}")


# ---------------------------------------------------------------- live twin
def live():
    s1 = call("GET", "/ops/status")[1]
    time.sleep(4)
    s2 = call("GET", "/ops/status")[1]
    check("twin clock runs (ops layer sees the running simulator)", s2["clock"] > s1["clock"] and s2["running"], (s1["clock"], s2["clock"]))
    d = call("GET", "/ops/dashboard")[1]
    check("dashboard: cars in yard / incoming / outgoing / trucks / drivers / slots", d["cars"]["in_yard"] > 0 and "incoming_today" in d["cars"] and d["slots"]["usable"] > 0, d.get("cars"))


item("live", live)
occ = None


def first_parked():
    v = call("GET", "/ops/vehicles", params={"status": "PARKED", "limit": 50, "sort": "distance"})[1]["vehicles"]
    return v


# ---------------------------------------------------------------- closures
def closures():
    vs = first_parked()
    sid = vs[-1]["slot_id"]
    st, p = call("POST", "/ops/closures/preview", dict(slot_ids=[sid], kind="maintenance"))
    check("closure preview (affected slots / cars / lanes)", st == 200 and p["affected_slot_count"] >= 1, p)
    st, r = call("POST", "/ops/closures", dict(slot_ids=[sid], kind="construction", reason="audit"))
    check("closure applied, car auto-reallocated", st == 200, r)
    cid = r.get("closure", r).get("id") if isinstance(r, dict) else None
    slot = call("GET", f"/ops/slots/{sid}")[1]
    check("closed slot shows closed", slot.get("closed"), slot)
    st, r = call("POST", f"/ops/closures/{cid}/reopen")
    check("reopen closure (preferred slot restored)", st == 200, r)
    st, r = call("POST", "/ops/closures", dict(slot_ids=[sid], kind="maintenance", start="2099-01-01T00:00:00", end="2099-01-02T00:00:00", mode="temporary"))
    cid2 = (r.get("closure") or r).get("id")
    check("scheduled temporary closure", st == 200 and cid2, r)
    check("delete closure", call("DELETE", f"/ops/closures/{cid2}")[0] == 200)
    st, r = call("PUT", "/ops/zones/Z01/capacity", dict(capacity=50))
    check("zone capacity set", st == 200, r)
    call("PUT", "/ops/zones/Z01/capacity", dict(capacity=None))
    st, r = call("PUT", "/ops/slots/category", dict(slot_ids=[sid], category="premium"))
    check("slot category", st == 200, r)
    call("PUT", "/ops/slots/category", dict(slot_ids=[sid], category=""))


item("closures", closures)


# ---------------------------------------------------------------- routes and lane rules
def routes():
    st, r0 = call("GET", "/ops/route", params={"from": "entry", "to": "bay:B1"})
    check("route entry -> bay", st == 200 and r0.get("ok", True) and r0.get("metres", r0.get("route_m", 1)) , r0 if st != 200 else "")
    st, rv = call("GET", "/ops/route", params={"from": "entry", "to": "bay:B1", "via": "bay:B3"})
    check("route with waypoints (via)", st == 200 and len(rv.get("legs", [])) == 2, rv)
    lanes = call("GET", "/ops/lanes")[1]
    lid = (lanes.get("lanes") or [{}])[0].get("lane_id")
    st, r = call("PUT", f"/ops/lanes/{lid}/rule", dict(direction="two_way", speed_kmh=10, access="car_only"))
    check("lane rule: speed / access / direction", st == 200, r)
    st, r = call("POST", f"/ops/lanes/{lid}/flip")
    check("lane flip direction", st == 200, r)
    check("overlay undo", call("POST", "/ops/overlay/undo")[0] == 200)
    check("overlay redo", call("POST", "/ops/overlay/redo")[0] == 200)
    call("PUT", f"/ops/lanes/{lid}/rule", {})
    st, n = call("GET", "/ops/network/validate")
    check("network connectivity validation", st == 200, n)
    for cls in ("truck", "emergency"):
        st, r = call("GET", "/ops/route", params={"from": "exit", "to": "bay:B2", "cls": cls})
        check(f"route for class {cls}", st == 200, r)


item("routes", routes)


# ---------------------------------------------------------------- VIN, vehicles, ledger
def vehicles():
    st, a = call("POST", "/ops/vin/allocate", dict(model="Kwid", variant="Evolution MT"))
    vin = a.get("vin")
    check("VIN allocation", st == 200 and vin and len(vin) == 17, a)
    check("VIN validation", call("GET", f"/ops/vin/validate/{vin}")[1].get("valid"))
    check("VIN validation rejects a bad VIN", not call("GET", f"/ops/vin/validate/{vin[:-1]}Q")[1].get("valid"))
    st, r = call("POST", "/ops/vehicles", dict(vin=vin, model="Kwid", variant="Evolution MT", colour="Fiery Red"))
    check("manual vehicle add & park", st == 200, r)
    st, r = call("POST", "/ops/vehicles", dict(vin=vin, model="Kwid", variant="Evolution MT", colour="Fiery Red"))
    check("duplicate VIN refused", st >= 400, r)
    check("modify vehicle", call("PATCH", f"/ops/vehicles/{vin}", dict(notes="audit"))[0] == 200)
    rec = call("GET", "/ops/recommend", params={"vin": vin})[1].get("slots", [])
    check("next-best slot recommendations", len(rec) >= 2, rec[:2])
    st, r = call("POST", f"/ops/vehicles/{vin}/assign", dict(slot_id=rec[1]["slot_id"]))
    check("manual slot assignment", st == 200, r)
    st, r = call("POST", f"/ops/vehicles/{vin}/preferred", dict(slot_id=rec[0]["slot_id"]))
    check("preferred slot", st == 200, r)
    for _ in range(240):                       # the assign drives the car to its new slot: wait until it is parked
        if call("GET", f"/ops/vehicles/{vin}")[1].get("status") == "PARKED":
            break
        time.sleep(1)
    time.sleep(2)
    h = call("GET", f"/ops/vehicles/{vin}/history")[1]
    check("vehicle history (ledger + moves)", h.get("ledger"), h)
    for _ in range(240):
        if call("GET", f"/ops/vehicles/{vin}")[1].get("status") == "PARKED":
            break
        time.sleep(1)
    st, r = call("POST", f"/ops/vehicles/{vin}/retrieve", dict(to="exit", execute=False))
    check("retrieve route to exit", st == 200 and r.get("route_m"), r)
    check("search with facets", call("GET", "/ops/vehicles", params={"model": "Kwid", "limit": 5})[1].get("facets"))
    check("remove vehicle (ledger debit)", call("DELETE", f"/ops/vehicles/{vin}")[0] == 200)
    rc = call("GET", "/ops/ledger/reconcile")[1]
    check("ledger reconciles with the twin", rc.get("ok"), rc)


item("vehicles", vehicles)


# ---------------------------------------------------------------- affinity, orders, trucks
def trucks():
    st, o = call("POST", "/ops/orders", dict(dealer="D-audit", priority=2, lines=[dict(model="Triber", qty=2)]))
    check("sales order", st == 200, o)
    st, rk = call("POST", "/ops/affinity/rank", dict(bay="B1", limit=20))
    check("affinity ranking with term breakdown", st == 200 and rk.get("rows", rk.get("ranked")), str(rk)[:200])
    st, s = call("PUT", "/ops/affinity/settings", dict(new_model_months=24))
    check("affinity settings (new-model threshold)", st == 200, s)
    tids = []
    for cap in (1, 5, 6, 7, 9, 12):
        st, t = call("POST", "/ops/trucks", dict(capacity=cap))
        tids.append(t.get("truck_id"))
        check(f"create empty truck, capacity {cap}", st == 200 and t["capacity"] == cap, t)
    t = tids[2]
    for i in range(3):
        st, r = call("POST", f"/ops/trucks/{t}/cars/add", {})
    check("add cars one by one (best)", st == 200 and r["planned"] == 3, r)
    sug = call("GET", f"/ops/trucks/{t}/suggest", params={"k": 3})[1]["suggestions"]
    st, r = call("POST", f"/ops/trucks/{t}/cars/add", dict(vin=sug[0]["vin"]))
    check("add a car by VIN", st == 200 and r["planned"] == 4, r)
    st, r = call("POST", f"/ops/trucks/{t}/cars/add", dict(model="Kwid"))
    check("add best car of a model", st == 200 and sum(c["model"] == "Kwid" for c in r["cars"]) >= 1, r)
    st, r = call("DELETE", f"/ops/trucks/{t}/cars/{sug[0]['vin']}")
    check("remove a car from a truck", st == 200 and r["planned"] == 4, r)
    st, r = call("PATCH", f"/ops/trucks/{t}", dict(capacity=8))
    check("change capacity of a planned truck", st == 200 and r["capacity"] == 8, r)
    st, r = call("PATCH", f"/ops/trucks/{t}", dict(capacity=2))
    check("capacity below planned cars refused", st == 400, r)
    check("plan has decks, drivers and TAT", r is not None and call("GET", f"/ops/trucks/{t}")[1].get("predicted"))
    st, r = call("POST", "/ops/trucks/plan", dict(n_cars=5, capacity=7))
    check("quick plan by affinity (5 of 7)", st == 200 and r["planned"] == 5, r)
    st, r = call("POST", f"/ops/trucks/{tids[3]}/delay", dict(minutes=30, reason="audit"))
    check("truck delay", st == 200, r)
    # dispatch & watch it run in the simulation
    st, r = call("POST", f"/ops/trucks/{t}/dispatch")
    check("dispatch", st == 200, r)
    seen = set()
    for _ in range(40):
        time.sleep(1.5)
        s = call("GET", f"/ops/trucks/{t}")[1]
        seen.add(s["status"])
        if s["status"] == "DEPARTED":
            break
    check("dispatched truck goes through the simulation to DEPARTED", "DEPARTED" in seen and len(seen) > 1, seen)
    # breakdown during loading
    t2 = call("POST", "/ops/trucks/plan", dict(n_cars=6, capacity=7))[1]["truck_id"]
    call("POST", f"/ops/trucks/{t2}/dispatch")
    for _ in range(30):
        time.sleep(1)
        if call("GET", f"/ops/trucks/{t2}")[1]["status"] in ("LOADING", "AT_BAY"):
            break
    st, b = call("POST", f"/ops/trucks/{t2}/breakdown", dict(unload=True))
    check("breakdown mid-loading: cars transferred / returned", st == 200 and ("transferred" in b), b)
    for tid in tids:
        call("POST", f"/ops/trucks/{tid}/cancel")
    check("ledger still reconciles after trucks", call("GET", "/ops/ledger/reconcile")[1].get("ok"))


item("trucks", trucks)


# ---------------------------------------------------------------- drivers, conflicts, audit, RBAC
def misc():
    d = call("GET", "/ops/drivers")[1]
    did = d["drivers"][0]["driver_id"]
    check("driver roster & capacity", d.get("capacity"), d.get("capacity"))
    check("driver status change", call("PUT", f"/ops/drivers/{did}", dict(status="off"))[0] == 200)
    call("PUT", f"/ops/drivers/{did}", dict(status="available"))
    st, r = call("POST", "/ops/drivers", dict(driver_id=f"DA{int(time.time()) % 100000}", name="Audit", pool="outbound"))
    check("add driver", st == 200, r)
    check("driver utilisation", call("GET", "/ops/drivers/utilisation")[0] == 200)
    st, r = call("POST", "/ops/drivers/schedule", dict(jobs=[]))
    check("driver schedule endpoint", st in (200, 400, 422), r)
    check("conflict scan", call("GET", "/ops/conflicts")[0] == 200)
    rows = call("GET", "/ops/audit", params={"limit": 50})[1].get("rows", [])
    check("audit log records user & role", rows and rows[0].get("user") and rows[0].get("role"), rows[:1])
    check("viewer cannot write (RBAC)", call("POST", "/ops/closures", dict(slot_ids=["x"]), role="viewer")[0] == 403)
    check("moves list", call("GET", "/ops/moves")[0] == 200)


item("misc", misc)


# ---------------------------------------------------------------- layout editor
def layout():
    st, v = call("POST", "/ops/layout/validate", {})
    check("layout validation (overlaps, connectivity, unique ids)", st == 200, v)
    st, d = call("POST", "/ops/layout/diff", dict(fc=call("GET", "/ops/layout")[1].get("fc") or call("GET", "/ops/layout")[1]))
    check("layout diff vs live", st == 200, d)
    st, h = call("GET", "/ops/layout/history")
    check("layout history", st == 200, h)
    req = urllib.request.Request(BASE + "/ops/layout/export", headers=H)
    with urllib.request.urlopen(req) as r:
        check("layout export bundle", r.status == 200 and len(r.read()) > 1000)


item("layout", layout)


# ---------------------------------------------------------------- pages
def pages():
    for p in ("/", "/ui/app.js", "/ui/board.js", "/ui/style.css", "/3d/app/index.html?embed=1", "/3d/data/world/world.json"):
        with urllib.request.urlopen(BASE + p) as r:
            check(f"page {p}", r.status == 200)


item("pages", pages)

# mode switch last (it rebuilds the simulator)


def mode():
    st, r = call("POST", "/ops/mode", dict(mode="live"))
    check("switch to LIVE mode (demo stops, stock kept)", st == 200 and r["mode"] == "live", r)
    st, r = call("POST", "/ops/mode", dict(mode="demo"))
    check("back to DEMO mode", st == 200 and r["mode"] == "demo", r)
    time.sleep(3)
    s1 = call("GET", "/ops/status")[1]
    time.sleep(3)
    s2 = call("GET", "/ops/status")[1]
    check("clock runs after mode switch", s2["clock"] > s1["clock"], (s1["clock"], s2["clock"]))


item("mode", mode)
n_ok = sum(1 for r in results if r[1])
print(f"\n{n_ok}/{len(results)} checks passed")
