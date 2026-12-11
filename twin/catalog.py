"""Vehicle catalogue: models, variants, colours and which combinations are offered.

The only source is data/models.csv, data/variants.csv and data/colours.csv (transcribed from the
user's section 3; see data/SOURCES.md). Empty cells load as None and are shown as "not confirmed".
Nothing here fills a gap.

  from twin.catalog import load
  cat = load()
  cat.check("Kwid", "Climber MT", "Outback Bronze", "single")   # -> Check(ok=False, reason=...)
"""
from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

from twin.geo import DATA

NOT_CONFIRMED = "not confirmed"
TONES = ("single", "dual")


@dataclass(frozen=True)
class Model:
    model: str
    body: str
    length_mm: int
    width_mm: int
    height_mm: int
    wheelbase_mm: int
    production_2025: int | None
    plant: str
    note: str | None


@dataclass(frozen=True)
class Variant:
    model: str
    variant: str
    trim: str
    price_lakh: float | None
    price_basis: str | None
    price_note: str | None


@dataclass(frozen=True)
class Colour:
    model: str
    colour: str
    hex: str
    tone: str                      # single | dual
    roof_colour: str | None        # None on a dual-tone = roof name not confirmed (render black, flag)
    roof_hex: str | None
    trims: tuple[str, ...]         # ("*",) = every trim
    availability_status: str       # confirmed | to confirm
    finish: str | None
    note: str | None

    def offered_on(self, trim: str) -> bool:
        return "*" in self.trims or trim in self.trims

    @property
    def paint(self) -> str:
        """The value stored in vehicles.colour / orders.colour: the colour name, or "<name> dual-tone"
        (wording of the Duster matrix). Unique per model, so FIFO matching on colour separates tones."""
        return self.colour if self.tone == "single" else f"{self.colour} dual-tone"

    @property
    def label(self) -> str:
        if self.tone == "single":
            return self.colour
        return f"{self.colour} / {self.roof_colour or 'black'} roof"


@dataclass(frozen=True)
class Check:
    ok: bool
    reason: str
    flags: tuple[str, ...] = field(default_factory=tuple)


def _none(v: str):
    v = (v or "").strip()
    return v or None


def _int(v):
    v = _none(v)
    return int(v) if v is not None else None


def _float(v):
    v = _none(v)
    return float(v) if v is not None else None


def _rows(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class Catalog:
    def __init__(self, root: Path = DATA):
        self.models = {r["model"]: Model(r["model"], r["body"], int(r["length_mm"]), int(r["width_mm"]), int(r["height_mm"]),
                                         int(r["wheelbase_mm"]), _int(r["production_2025"]), r["plant"], _none(r["note"]))
                       for r in _rows(root / "models.csv")}
        self.variants = [Variant(r["model"], r["variant"], r["trim"], _float(r["price_lakh"]), _none(r["price_basis"]),
                                 _none(r["price_note"])) for r in _rows(root / "variants.csv")]
        self.colours = [Colour(r["model"], r["colour"], r["hex"].lower(), r["tone"], _none(r["roof_colour"]), _none(r["roof_hex"]),
                               tuple(t.strip() for t in r["trims"].split("|")), r["availability_status"], _none(r["finish"]),
                               _none(r["note"])) for r in _rows(root / "colours.csv")]
        self._validate()

    # ------------------------------------------------------------------ integrity
    def _validate(self):
        errs = []
        seen = set()
        for v in self.variants:
            if v.model not in self.models:
                errs.append(f"variant {v.variant}: unknown model {v.model}")
            if (v.model, v.variant) in seen:
                errs.append(f"duplicate variant {v.model} {v.variant}")
            seen.add((v.model, v.variant))
            if (v.price_lakh is None) != (v.price_basis is None):
                errs.append(f"{v.model} {v.variant}: price and price_basis must both be set or both empty")
        trims = {m: {v.trim for v in self.variants if v.model == m} for m in self.models}
        seen = set()
        for c in self.colours:
            if c.model not in self.models:
                errs.append(f"colour {c.colour}: unknown model {c.model}")
                continue
            if c.tone not in TONES:
                errs.append(f"{c.model} {c.colour}: tone {c.tone!r}")
            if not (len(c.hex) == 7 and c.hex.startswith("#")):
                errs.append(f"{c.model} {c.colour}: bad hex {c.hex}")
            if c.tone == "single" and (c.roof_colour or c.roof_hex):
                errs.append(f"{c.model} {c.colour}: single-tone with a roof colour")
            for t in c.trims:
                if t != "*" and t not in trims[c.model]:
                    errs.append(f"{c.model} {c.colour}: trim {t!r} has no variant")
            if c.availability_status not in ("confirmed", "to confirm"):
                errs.append(f"{c.model} {c.colour}: availability_status {c.availability_status!r}")
            if (c.model, c.colour, c.tone) in seen:
                errs.append(f"duplicate colour {c.model} {c.colour} {c.tone}")
            seen.add((c.model, c.colour, c.tone))
        if errs:
            raise ValueError("vehicle data files are inconsistent:\n  " + "\n  ".join(errs))

    # ------------------------------------------------------------------ queries
    def variant(self, model: str, variant: str) -> Variant | None:
        return next((v for v in self.variants if v.model == model and v.variant == variant), None)

    def variants_of(self, model: str) -> list[Variant]:
        return [v for v in self.variants if v.model == model]

    def colours_for(self, model: str, variant: str | None = None) -> list[Colour]:
        """Colours offered on a model, or on one variant of it."""
        cs = [c for c in self.colours if c.model == model]
        if variant is None:
            return cs
        v = self.variant(model, variant)
        return [c for c in cs if v and c.offered_on(v.trim)]

    def colour(self, model: str, colour: str, tone: str = "single") -> Colour | None:
        return next((c for c in self.colours if c.model == model and c.colour == colour and c.tone == tone), None)

    def by_paint(self, model: str, paint: str) -> Colour | None:
        """Inverse of Colour.paint."""
        if paint.endswith(" dual-tone"):
            return self.colour(model, paint[: -len(" dual-tone")], "dual")
        return self.colour(model, paint, "single")

    def slot_class(self, model: str) -> str:
        """Yard slot class (slots.slot_type) for a model, from its length and the repo's slot-class length
        thresholds (config.yaml slots.length_thresholds_m). Not a body style. See ASSUMPTIONS F2: a
        width-and-length fit rule would put Kiger/Triber in SEDAN slots, which the drafted zone types (D2)
        cannot hold."""
        from twin.geo import config
        th = config()["slots"]["length_thresholds_m"]
        L = self.models[model].length_mm / 1000
        return "HATCHBACK" if L <= th["HATCHBACK_max"] else ("SEDAN" if L <= th["SEDAN_max"] else "SUV")

    def check_paint(self, model: str, variant: str, paint: str) -> Check:
        tone = "dual" if paint.endswith(" dual-tone") else "single"
        return self.check(model, variant, paint[: -len(" dual-tone")] if tone == "dual" else paint, tone)

    def check(self, model: str, variant: str, colour: str, tone: str = "single") -> Check:
        """Is this model / variant / colour / tone offered? Refusals say why."""
        if model not in self.models:
            return Check(False, f"{model} is not in data/models.csv (in scope: {', '.join(self.models)})")
        v = self.variant(model, variant)
        if v is None:
            return Check(False, f"{model} has no variant {variant!r} in data/variants.csv")
        if tone not in TONES:
            return Check(False, f"tone must be single or dual, not {tone!r}")
        c = self.colour(model, colour, tone)
        if c is None:
            other = self.colour(model, colour, "dual" if tone == "single" else "single")
            if other:
                return Check(False, f"{model} {colour} is offered only as {other.tone}-tone")
            return Check(False, f"{model} is not offered in {colour}")
        if not c.offered_on(v.trim):
            on = ", ".join(c.trims)
            return Check(False, f"{c.label} is not offered on {model} {v.trim} (only on {on})"
                                + (" (rule to confirm)" if c.availability_status == "to confirm" else ""))
        flags = []
        if c.availability_status == "to confirm":
            flags.append(f"availability rule to confirm: {c.note or ''}".strip())
        if tone == "dual" and c.roof_colour is None:
            flags.append("roof colour name not confirmed; rendered black")
        if tone == "dual" and c.roof_hex is None:
            flags.append(f"roof paint hex not given ({c.roof_colour or 'name not confirmed'}); rendered black")
        if v.price_lakh is None:
            flags.append("price not confirmed")
        return Check(True, "offered", tuple(flags))

    # ------------------------------------------------------------------ export
    def to_dict(self) -> dict:
        """Everything as plain data (for the UI's "Copy data as JSON")."""
        return dict(models=[asdict(m) for m in self.models.values()],
                    variants=[asdict(v) for v in self.variants],
                    colours=[dict(asdict(c), trims=list(c.trims), paint=c.paint, label=c.label) for c in self.colours],
                    slot_class={m: self.slot_class(m) for m in self.models},
                    not_confirmed_label=NOT_CONFIRMED,
                    sources="data/SOURCES.md")


@lru_cache(maxsize=1)
def load() -> Catalog:
    return Catalog()


def display(v) -> str:
    """Value for the UI: None -> 'not confirmed'."""
    return NOT_CONFIRMED if v is None else str(v)
