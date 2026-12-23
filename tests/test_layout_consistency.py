"""The yard is the same in the annotations, the routing / simulation model (2D map), and the 3D layout; and
planned drives keep off parked cars (twin/layout_check.py, twin/route_check.py)."""
import pytest

from twin import layout_check, route_check


@pytest.fixture(scope="module")
def rep():
    return layout_check.check()


def test_slots_identical_everywhere(rep):
    s = rep["slot_ids"]
    assert s["annotations"] == s["model"] == s["markings_3d"] > 9000
    assert s["markings_equal_model"] and s["model_equals_annotations"]
    assert rep["geometry"]["model_vs_annotations_max_m"] < 0.05
    assert rep["geometry"]["markings_3d_vs_model_max_m"] < 0.1


def test_rows_and_zones(rep):
    assert rep["rows"]["zones"] == len(rep["zones"]) >= 40
    assert rep["rows"]["rows"] >= 250
    assert rep["rows"]["rows_off_line_or_overlapping"] <= 5
    assert all(z["rows"] >= 1 and z["slots"] >= 1 for z in rep["zones"].values())


def test_lanes_same_in_routing_and_3d_and_off_the_bays(rep):
    ln = rep["lanes"]
    assert ln["routed_pieces"] == ln["markings_3d"]
    assert ln["deep_in_slots_after_m"] < 0.05 * ln["deep_in_slots_before_m"]
    assert ln["asphalt_3d_on_bays_m2"] < 50


def test_capacity_and_network(rep):
    c = rep["capacity"]
    assert c["unreachable"] == 0 and c["graph_components"] == 1
    assert c["usable"] == c["sim_usable_slots"]


def test_drives_keep_off_parked_cars():
    r = route_check.check(n=25, seed=3)
    assert r["routes"] >= 20
    assert r["share_clean"] >= 0.5
    assert r["driving_over_slots_m_total"] / r["routes"] < 10.0      # was ~240 m per drive before the lane clipping
