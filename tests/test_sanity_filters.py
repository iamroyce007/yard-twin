"""Detection sanity filters flag (never silently drop) size, duplicate, row-heading and persistent
detections; keep() drops only size and duplicates."""
import numpy as np

from site_survey.sanity_filters import apply, axial_diff, keep


def _car(x, y, h=0.0, L=4.4, W=1.8, conf=0.9, measured=True):
    return dict(x=x, y=y, cls="car", confidence=conf, heading_deg=h, length_m=L, width_m=W, size_measured=measured)


def test_size_flag():
    d, c = apply([_car(0, 0, L=9.0), _car(50, 0)])
    assert "size" in d[0]["flags"] and not d[1]["flags"]


def test_duplicate_flags_lower_confidence():
    d, _ = apply([_car(0, 0, conf=0.9), _car(0.3, 0, conf=0.5), _car(20, 0)])
    assert "overlap" in d[1]["flags"] and "overlap" not in d[0]["flags"]
    assert len(keep(d)) == 2


def test_unmeasured_duplicates_use_min_separation():
    d, _ = apply([_car(0, 0, conf=0.6, measured=False), _car(1.0, 0, conf=0.7, measured=False),
                  _car(5, 0, measured=False)], min_sep_m=1.6)
    assert "overlap" in d[0]["flags"] and not d[2]["flags"]


def test_row_heading_outlier():
    row = [_car(2.6 * k, 0, h=90.0) for k in range(9)]
    row[4]["heading_deg"] = 30.0
    d, _ = apply(row)
    assert "row_heading" in d[4]["flags"]
    assert sum("row_heading" in x["flags"] for x in d) == 1


def test_persistent_objects_flagged_not_dropped():
    d, _ = apply([_car(0, 0), _car(30, 0)], persistent_xy=np.array([[0.2, 0.1]]))
    assert d[0]["flags"] == ["persistent"]
    assert len(keep(d)) == 2


def test_axial_diff():
    assert np.allclose(axial_diff(np.array([10.0, 170.0, 90.0]), np.array([190.0, 10.0, 0.0])), [0, 20, 90])
