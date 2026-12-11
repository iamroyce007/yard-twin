"""Alert rules: wrong slot, car idle too long, ageing threshold, yard type nearly full, wrong VIN at
loading, shortage. Each returns alert dicts; the tracking service deduplicates and publishes them."""
from __future__ import annotations

from twin.geo import config


def wrong_slot(vin: str, planned: str | None, actual: str) -> dict | None:
    if planned and actual and planned != actual:
        return dict(type="WRONG_SLOT", vin=vin, slot_id=actual, planned=planned, severity="high",
                    text=f"{vin} parked in {actual}, assigned {planned}")
    return None


def idle(vin: str, idle_s: float, where: str) -> dict | None:
    lim = config()["alerts"]["idle_minutes"] * 60
    if idle_s > lim:
        return dict(type="IDLE", vin=vin, severity="medium", text=f"{vin} idle {idle_s / 60:.0f} min at {where}")
    return None


def ageing(vin: str, age_days: float, slot_id: str) -> dict | None:
    lim = config()["alerts"]["ageing_days"]
    if age_days > lim:
        return dict(type="AGEING", vin=vin, slot_id=slot_id, severity="low",
                    text=f"{vin} in {slot_id} for {age_days:.1f} days (> {lim})")
    return None


def type_full(slot_type: str, utilisation: float, last_level: float | None) -> tuple[dict | None, float | None]:
    levels = sorted(config()["alerts"]["type_full_warn"])
    lvl = max([l for l in levels if utilisation >= l], default=None)
    if lvl is not None and (last_level is None or lvl > last_level):
        return dict(type="TYPE_NEARLY_FULL", slot_type=slot_type, severity="high" if lvl >= 0.95 else "medium",
                    text=f"{slot_type} slots {utilisation:.0%} used (>= {lvl:.0%})"), lvl
    return None, lvl


def wrong_vin_loading(vin: str, truck_id: str, expected: set) -> dict | None:
    if expected and vin not in expected:
        return dict(type="WRONG_VIN_AT_LOADING", vin=vin, truck_id=truck_id, severity="high",
                    text=f"{vin} loaded on {truck_id} but not on its pick list")
    return None
