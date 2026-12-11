"""Capacity models: layout geometry against hand-computed counts, area bound, effective-capacity
rule, days-to-full arithmetic."""
import math

from shapely.geometry import box

from capacity import effective as E
from capacity import layout_optimizer as L


def test_90_degree_module_count():
    # 100 m along the aisle x 22 m across: one module = 2 x 5 m stalls + 6 m aisle = 16 m
    W, Lc = 2.5, 5.0
    n, stalls, _ = L.zone_layout(box(0, 0, 100, 16), W, Lc, 90, 6.0, 0.0)
    assert n == 2 * math.floor(100 / W)           # 40 per side
    assert all(abs(s.area - W * Lc) < 1e-6 for s in stalls)


def test_block_two_deep_holds_twice_per_aisle():
    n1, _, _ = L.zone_layout(box(0, 0, 100, 16), 2.5, 5.0, 90, 6.0, 0.0, 1)
    n2, _, _ = L.zone_layout(box(0, 0, 100, 26), 2.5, 5.0, 90, 6.0, 0.0, 2)     # 4 x 5 + 6
    assert n2 == 2 * n1


def test_angled_stalls_fewer_per_metre():
    a90, _, _ = L.zone_layout(box(0, 0, 100, 60), 2.5, 5.0, 90, 6.0, 0.0)
    a45, _, _ = L.zone_layout(box(0, 0, 100, 60), 2.5, 5.0, 45, 4.0, 0.0)
    assert 0 < a45 < a90


def test_stalls_never_leave_the_zone():
    z = box(0, 0, 37.3, 41.1)
    _, stalls, _ = L.zone_layout(z, 2.4, 4.5, 60, 4.5, 15.0)
    assert stalls and all(z.buffer(1e-6).contains(s) for s in stalls)


def _row(f, p90, reloc=0.05, full=0):
    return dict(fill=f, tat_p90=p90, relocations=reloc, yard_full=full)


def test_effective_rule_stops_at_first_failure():
    rows = [_row(.70, 60), _row(.75, 61), _row(.80, 62), _row(.85, 70), _row(.90, 62)]
    e = E.effective(rows, 1000)
    assert e["fill"] == .80 and e["slots"] == 800 and e["next_failing_fill"] == .85


def test_effective_rule_relocations_and_waits():
    rows = [_row(.70, 60), _row(.75, 60, reloc=0.3), _row(.80, 60)]
    assert E.effective(rows, 1000)["fill"] == .70
    rows = [_row(.70, 60), _row(.75, 60, full=3)]
    assert E.effective(rows, 1000)["fill"] == .70


def test_days_to_full_arithmetic(monkeypatch, tmp_path):
    import json
    meta = dict(days=10, counts=dict(arrivals=10000, initial_stock=6000), cars_ordered=9000)
    (tmp_path / "synthetic").mkdir()
    (tmp_path / "synthetic" / "meta.json").write_text(json.dumps(meta))
    monkeypatch.setattr(E, "DATA", tmp_path)
    out = E.days_to_full(8000, dict(dispatch_limit_cars_day=5000))
    b = out["scenarios"]["base"]
    assert b["net_per_day"] == 100 and b["days_to_full"] == 20.0
    p = out["scenarios"]["arrivals_+20%_dispatch_flat"]
    assert p["net_per_day"] == 300 and abs(p["days_to_full"] - 6.7) < 0.05
