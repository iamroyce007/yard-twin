"""Deck plan for a car carrier: the 7-car layout (user, 2026-12-11), generalised to any size (2026-12-17).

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


def decks(capacity: int) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Positions on the upper and lower deck for a carrier of any size. The 7-car layout stays
    (1 head-rack + 2-4 upper, 5-7 lower); other sizes split the same way: the upper deck takes the
    larger half, front to rear, then the lower deck. A carrier of 3 or fewer has one deck."""
    c = max(1, int(capacity))
    if c <= 3:
        return tuple(range(1, c + 1)), ()
    up = c - c // 2
    return tuple(range(1, up + 1)), tuple(range(up + 1, c + 1))


def deck_plan(cars: list[dict], capacity: int | None = None) -> list[dict]:
    """cars: in typed order, each with body_type. Returns the same dicts in LOADING order, each given
    deck_pos (1..capacity), deck ('head'|'upper'|'lower'|'single') and load_seq (1..n).
    capacity defaults to 7 (the standard carrier) or the number of cars when there are more."""
    n = len(cars)
    cap = int(capacity) if capacity else max(7, n)
    upper, lower = decks(cap)
    if n > len(upper) + len(lower):
        raise ValueError(f"a {cap}-car carrier takes at most {cap} cars")
    n_low = max(0, n - len(upper))
    idx = list(range(n))
    low = set(sorted(idx, key=lambda i: (-car_height(cars[i]), -i))[:n_low])
    order = [i for i in idx if i not in low] + [i for i in idx if i in low]
    out = []
    up_pos, lo_pos = iter(upper), iter(lower)
    for seq, i in enumerate(order, 1):
        d = cars[i]
        pos = next(lo_pos) if i in low else next(up_pos)
        deck = ("single" if not lower else "head" if pos == 1 and cap >= 7 else "upper" if pos in upper else "lower")
        d.update(deck_pos=pos, deck=deck, load_seq=seq, height_m=car_height(d) or None)
        out.append(d)
    return out
