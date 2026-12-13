"""Deck plan for a 7-car carrier (user, 2026-12-11).

Layout (front to rear): position 1 sits on the head-rack over the cab; positions 2-4 on the trailer's upper
deck; positions 5-7 on the lower deck. Cars drive up the rear ramp, so the upper deck is filled first,
front to rear (1, 2, 3, 4), then the lower deck front to rear (5, 6, 7).

Rule: the tallest cars ride on the lower deck (lower centre of gravity, more headroom); heights are the
catalogue heights in data/models.csv (by model), else the body-type sizes in data/3d/assets.json. Between equal heights the cars typed later go lower, so a truck of
identical cars keeps exactly the typed loading order. No weights or clearances are invented: if those are
confirmed later they belong in config, not here.
"""
from __future__ import annotations

import csv
import json

from twin.geo import DATA, ROOT

UPPER = (1, 2, 3, 4)
LOWER = (5, 6, 7)
_H = None
_MH = None


def model_height(model: str) -> float | None:
    global _MH
    if _MH is None:
        _MH = {}
        for p in (ROOT / "data" / "models.csv", DATA / "models.csv"):
            try:
                with open(p, newline="", encoding="utf-8") as f:
                    _MH = {r["model"]: float(r["height_mm"]) / 1000 for r in csv.DictReader(f) if r.get("height_mm")}
                break
            except (OSError, KeyError, ValueError):
                continue
    return _MH.get(model)


def car_height(d: dict) -> float:
    return model_height(d.get("model")) or body_height(d.get("body_type")) or 0.0


def body_height(body: str) -> float | None:
    global _H
    if _H is None:
        try:
            _H = {k: v["h"] for k, v in json.loads((DATA / "3d" / "assets.json").read_text())["types"].items()}
        except (OSError, KeyError, ValueError):
            _H = {}
    return _H.get((body or "").upper())


def deck_plan(cars: list[dict]) -> list[dict]:
    """cars: in typed order, each with body_type. Returns the same dicts in LOADING order, each given
    deck_pos (1..7), deck ('head'|'upper'|'lower') and load_seq (1..n)."""
    n = len(cars)
    if n > len(UPPER) + len(LOWER):
        raise ValueError("a 7-car carrier takes at most 7 cars")
    n_low = max(0, n - len(UPPER))
    idx = list(range(n))
    low = set(sorted(idx, key=lambda i: (-car_height(cars[i]), -i))[:n_low])
    order = [i for i in idx if i not in low] + [i for i in idx if i in low]
    out = []
    up_pos, lo_pos = iter(UPPER), iter(LOWER)
    for seq, i in enumerate(order, 1):
        d = cars[i]
        pos = next(lo_pos) if i in low else next(up_pos)
        d.update(deck_pos=pos, deck="head" if pos == 1 else ("upper" if pos in UPPER else "lower"), load_seq=seq,
                 height_m=car_height(d) or None)
        out.append(d)
    return out
