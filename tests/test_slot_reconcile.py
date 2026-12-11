"""Slot reconciliation: agreement test (0.5 m / 10°), snapping of grid slots onto parked cars,
slot geometry helpers, and overlap de-duplication in the yard model."""
import numpy as np
from shapely.geometry import box

from site_survey.slots_reconcile import AGREE_DEG, AGREE_M, _agree, slot_heading, slot_poly, snap
from twin.yard_model import overlap_drop


def test_agree_within_tolerances():
    base = np.array([[0.0, 0.0], [10.0, 0.0], [20.0, 0.0]])
    hd = np.array([0.0, 0.0, 0.0])
    other = np.array([[0.3, 0.0], [10.0, 0.0], [20.9, 0.0]])
    ohd = np.array([5.0, 45.0, 0.0])
    ok = _agree(base, hd, other, ohd)
    assert ok.tolist() == [True, False, False]       # heading off / centre off
    assert AGREE_M == 0.5 and AGREE_DEG == 10.0


def test_agree_is_axial():
    ok = _agree(np.array([[0.0, 0.0]]), np.array([2.0]), np.array([[0.0, 0.0]]), np.array([181.0]))
    assert ok[0]


def test_slot_poly_and_heading():
    p = slot_poly(100.0, 200.0, 30.0, 2.5, 5.0)
    assert abs(p.area - 12.5) < 1e-6
    assert abs(slot_heading(p) % 180 - 30.0) < 0.5


def test_snap_moves_slot_onto_car():
    s = [dict(geom=slot_poly(0.0, 0.0, 0.0, 2.5, 5.0))]  # length along north, row along east
    moved = snap(s, np.array([[0.8, 0.2]]), pitch=2.5)
    assert moved == 1
    c = s[0]["geom"].centroid
    assert abs(c.x - 0.8) < 1e-6 and abs(c.y) < 1e-6   # moved along the row only


def test_snap_ignores_far_cars():
    s = [dict(geom=slot_poly(0.0, 0.0, 0.0, 2.5, 5.0))]
    assert snap(s, np.array([[2.0, 0.0]]), pitch=2.5) == 0   # > 0.45 pitch along the row


def test_overlap_drop_keeps_better_slot():
    polys = [box(0, 0, 2.5, 5), box(0.5, 0, 3.0, 5), box(10, 0, 12.5, 5)]
    conf = np.array(["unverified", "confirmed", "probable"])
    drop = overlap_drop(polys, conf)
    assert drop.tolist() == [True, False, False]


def test_overlap_drop_ignores_touching_slots():
    polys = [box(0, 0, 2.5, 5), box(2.5, 0, 5.0, 5), box(4.9, 0, 7.4, 5)]   # last overlaps 0.1 m = 4 %
    assert not overlap_drop(polys, np.array(["probable"] * 3)).any()
