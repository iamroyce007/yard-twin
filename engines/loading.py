"""VIN loading rules: choosing a car for a truck, and replacing a defective one.

A car for a truck must be the exact spec (model + variant + colour), PARKED, not promised to another truck
and not reported defective. Among those:
  1. oldest production first (FIFO by manufacture; production_ts from the VIN record, yard entry if unknown),
  2. cars produced within `fifo_window_h` hours of the oldest candidate count as equally old, and among them
     the one with the shortest drive to the truck's loading bay is chosen (so FIFO is never broken by more
     than that window, and the driver walks/drives the least).
Every choice reports why: production time, age gap to the oldest, drive distance to the bay.

Defects: report_defect() holds the VIN (never picked again until cleared) and, if it was on a truck,
swaps in the best replacement by the same rule for that truck's bay.
"""
from __future__ import annotations

from .state import V_PARKED, YardState

FIFO_WINDOW_H = 24.0


def available(st: YardState, mvc: int, exclude: set | None = None) -> list[int]:
    exclude = exclude or set()
    return [v for _, v in st.parked.get(mvc, []) if st.v_status[v] == V_PARKED and v not in st.v_reserved_for
            and v not in st.v_defect and v not in exclude]


def bay_distance(st: YardState, v: int, bay: str | None) -> float | None:
    """Drive distance (m) from the car's slot to the bay on the routing graph."""
    if bay is None or st.v_slot[v] < 0:
        return None
    row = st.yard.bay_index(bay)
    return float(st.yard.drive_slot_to_bay_m[row][int(st.v_slot[v])])


def choose(st: YardState, mvc: int, bay: str | None, exclude: set | None = None,
           window_h: float = FIFO_WINDOW_H) -> tuple[int | None, dict]:
    """Best car of spec `mvc` for a truck at `bay`: oldest production, nearest within the FIFO window."""
    cand = available(st, mvc, exclude)
    if not cand:
        return None, dict(rule="no car of this exact spec is free", candidates=0)
    oldest = min(float(st.v_prod[v]) for v in cand)
    window = [v for v in cand if float(st.v_prod[v]) - oldest <= window_h * 3600]
    if bay is not None:
        window.sort(key=lambda v: (bay_distance(st, v, bay), float(st.v_prod[v])))
    else:
        window.sort(key=lambda v: float(st.v_prod[v]))
    v = window[0]
    return v, dict(rule=f"exact spec; oldest production (within {window_h:g} h of the oldest); nearest to bay {bay}",
                   candidates=len(cand), in_fifo_window=len(window),
                   hours_newer_than_oldest=round((float(st.v_prod[v]) - oldest) / 3600, 1),
                   drive_to_bay_m=None if bay is None else round(bay_distance(st, v, bay), 1))


def nearest_bay(st: YardState, vidx: list[int]) -> str | None:
    """Bay with the shortest total drive from these cars' slots (used before the full schedule exists)."""
    bays = list(st.yard.bays)
    if not bays:
        return None
    vs = [v for v in vidx if st.v_slot[v] >= 0]
    if not vs:
        return bays[0]
    return min(bays, key=lambda b: sum(bay_distance(st, v, b) for v in vs))


def report_defect(st: YardState, vin: str, defect: str, now: float, bay: str | None = None,
                  window_h: float = FIFO_WINDOW_H) -> dict:
    """Hold a defective VIN; if it was promised to a truck, promise the best replacement to that truck."""
    vin = vin.strip().upper()
    v = st.vidx.get(vin)
    if v is None:
        raise KeyError(f"VIN {vin} not in the yard")
    truck = st.v_reserved_for.pop(v, None)
    st.v_defect[v] = dict(defect=defect, reported_ts=now, truck_id=truck)
    out = dict(vin=vin, defect=defect, held=True, truck_id=truck, replacement=None)
    if truck is None:
        return out
    if bay is None:
        others = [u for u, t in st.v_reserved_for.items() if t == truck]
        bay = nearest_bay(st, others + [v])
    r, why = choose(st, int(st.v_mvc[v]), bay, window_h=window_h)
    if r is not None:
        st.v_reserved_for[r] = truck
        out["replacement"] = dict(vin=st.vin[r], slot_id=st.yard.slot_ids[int(st.v_slot[r])], vidx=int(r), **why)
    else:
        out["replacement_problem"] = why["rule"]
    return out


def clear_defect(st: YardState, vin: str) -> dict:
    v = st.vidx.get(vin.strip().upper())
    if v is None or v not in st.v_defect:
        raise KeyError(f"VIN {vin} has no open defect")
    d = st.v_defect.pop(v)
    return dict(vin=st.vin[v], cleared=True, was=d)
