"""OBL pick selection (Requirement 2, selection).

For each order line: PARKED VINs with the same model + variant + colour, oldest `vds_entry_ts` first,
not already promised to another truck; take `qty`. If stock is short, flag a shortage and suggest the
closest alternatives (same model+variant other colour, then same model other variant same colour),
never substituting automatically.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .state import V_PARKED, YardState


@dataclass
class PickLine:
    line_no: int
    model: str
    variant: str
    colour: str
    qty: int
    load_seq: int
    vins: list = field(default_factory=list)          # vehicle indices, oldest first
    shortage: int = 0
    suggestions: list = field(default_factory=list)


def _available(st: YardState, mvc: int) -> list[int]:
    return [v for _, v in st.parked.get(mvc, []) if st.v_status[v] == V_PARKED and v not in st.v_reserved_for
            and v not in st.v_defect]


def select(st: YardState, lines: list[dict]) -> list[PickLine]:
    out = []
    taken: set[int] = set()
    for ln in lines:
        key = (ln["model"], ln["variant"], ln["colour"])
        mvc = st.mvc_codes.get(key)
        avail = [v for v in _available(st, mvc) if v not in taken] if mvc is not None else []
        q = int(ln["qty"])
        pick = avail[:q]                                   # already sorted oldest first
        taken.update(pick)
        pl = PickLine(int(ln.get("line_no", 0)), *key, q, int(ln.get("load_seq") or 1), pick, q - len(pick))
        if pl.shortage:
            pl.suggestions = suggest(st, *key, pl.shortage, taken)
        out.append(pl)
    return out


def suggest(st: YardState, model: str, variant: str, colour: str, need: int, taken: set) -> list[dict]:
    sug = []
    for (m, v, c), code in st.mvc_codes.items():
        if (m, v, c) == (model, variant, colour) or m != model:
            continue
        n = len([x for x in _available(st, code) if x not in taken])
        if n == 0:
            continue
        rank = 0 if v == variant else (1 if c == colour else 2)
        sug.append(dict(model=m, variant=v, colour=c, available=n, rank=rank,
                        why="same model+variant, other colour" if rank == 0 else
                        ("same model+colour, other variant" if rank == 1 else "same model")))
    sug.sort(key=lambda d: (d["rank"], -d["available"]))
    return sug[:3]


def select_nearest(st: YardState, lines: list[dict], bay_row: int) -> list[PickLine]:
    """Baseline: any matching VIN, nearest to the bay first (no FIFO)."""
    out = []
    taken: set[int] = set()
    d = st.yard.drive_slot_to_bay_m[bay_row]
    for ln in lines:
        key = (ln["model"], ln["variant"], ln["colour"])
        mvc = st.mvc_codes.get(key)
        avail = [v for v in _available(st, mvc) if v not in taken] if mvc is not None else []
        avail.sort(key=lambda v: d[st.v_slot[v]])
        q = int(ln["qty"])
        pick = avail[:q]
        taken.update(pick)
        out.append(PickLine(int(ln.get("line_no", 0)), *key, q, int(ln.get("load_seq") or 1), pick, q - len(pick)))
    return out


def fifo_violations(st: YardState, picked: list[int]) -> int:
    """Picked VINs for which an older PARKED, unpromised VIN of the same spec was left behind."""
    n = 0
    ps = set(picked)
    for v in picked:
        for e, u in st.parked.get(int(st.v_mvc[v]), []):
            if e >= st.v_entry[v]:
                break
            if u not in ps and st.v_status[u] == V_PARKED and u not in st.v_reserved_for:
                n += 1
                break
    return n
