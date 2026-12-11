"""Vehicle data files match section 3 of the prompt exactly, and the availability rules hold.

SPEC below is a literal copy of section 3. A value added, changed or dropped in data/*.csv fails here.
"""
import pytest

from twin.catalog import NOT_CONFIRMED, Catalog, display

# ---------------------------------------------------------------- section 3.1
MODELS = {
    "Kwid": ("Hatchback", 3731, 1579, 1474, 2422, 11869),
    "Kiger": ("Compact SUV", 3990, 1750, 1605, 2500, 14479),
    "Triber": ("7-seat MPV", 3990, 1739, 1643, 2636, 27864),
    "Duster": ("Midsize SUV", 4343, 1813, 1659, 2657, None),
}
# ---------------------------------------------------------------- section 3.2 (₹ lakh)
PRICES = {
    "Kwid": {"Evolution MT": 4.53, "Evolution AMT": 4.90, "Climber MT": 5.15, "Climber AMT": 5.61},
    "Kiger": {"Authentic 1.0 MT": 6.35, "Evolution 1.0 MT": 7.39, "Evolution 1.0 AMT": 7.88, "Evolution+ 1.0 AMT": 8.40,
              "Evolution+ 1.0 MT": 8.89, "Evolution+ 1.0 Turbo MT": 8.89, "Techno 1.0 MT": 8.52, "Techno 1.0 AMT": 9.08,
              "Techno 1.0 Turbo MT": 9.52, "Techno 1.0 Turbo CVT": 10.53, "Emotion 1.0 MT": 9.52,
              "Emotion 1.0 Turbo MT": 10.53, "Emotion 1.0 Turbo CVT": 12.11},
    "Triber": {v: None for v in ["Authentic", "Evolution", "Techno", "Emotion", "Evolution Turbo", "Techno Turbo", "Emotion Turbo"]},
    "Duster": {"Authentic 1.0T MT": 10.49, "Evolution 1.0T MT": 11.69, "Evolution 1.3T MT": 12.99, "Evolution 1.3T DCT": 14.49,
               "Evolution 1.8 Hybrid AT": 16.99, "Adventure 1.0T MT": 12.99, "Adventure 1.3T MT": 13.99,
               "Adventure 1.3T DCT": 15.39, "Techno 1.8 Hybrid AT": 18.99, "Techno+ 1.3T MT": 15.29,
               "Techno+ 1.3T DCT": 16.69, "Iconic 1.3T MT": 16.99, "Iconic 1.3T DCT": 18.49,
               "Emotion 1.8 Hybrid AT": 19.49, "Iconic Launch Edition": None},
}
BASIS = {"Kwid": "ex-showroom", "Kiger": "on-road Delhi", "Triber": None, "Duster": "ex-showroom"}
# ---------------------------------------------------------------- section 3.3
HEX = {   # sampled from the Renault India configurator paint renders (2026-12-10); see data/colours.csv notes
    "Kwid": {"Ice Cool White": "#d1d4d4", "Fiery Red": "#7b302f", "Moonlight Silver": "#b1b6ba", "Zanskar Blue": "#21566e", "Outback Bronze": "#4c4c42"},
    "Kiger": {"Oasis Yellow": "#e7c03b", "Shadow Grey": "#616161", "Caspian Blue": "#2f7fc6", "Ice Cool White": "#ececec", "Moonlight Silver": "#b6b6b6", "Stealth Black": "#2e312f", "Radiant Red": "#b72f32"},
    "Triber": {"Amber Terracotta": "#9b553f", "Shadow Grey": "#6e6e6e", "Zanskar Blue": "#3f95b0", "Ice Cool White": "#d0d0d0", "Moonlight Silver": "#b7b6b4", "Stealth Black": "#3e3e3e"},
    "Duster": {"Pearl White": "#ecece8", "Moonlight Silver": "#b6b6b5", "Stealth Black": "#050505", "River Blue": "#1e3459", "Sunset Red": "#a80a0e", "Mountain Jade Green": "#2b421c"},
}
DUAL = {
    "Kwid": {"Ice Cool White", "Fiery Red", "Moonlight Silver", "Zanskar Blue"},
    "Kiger": {"Oasis Yellow", "Shadow Grey", "Ice Cool White", "Radiant Red"},
    "Triber": {"Ice Cool White", "Shadow Grey", "Amber Terracotta"},
    "Duster": {"Pearl White", "River Blue", "Sunset Red", "Mountain Jade Green"},
}
ROOF = {"Kwid": "Mystery Black", "Kiger": "Mystery Black", "Triber": "Stealth Black", "Duster": None}
DUSTER_TRIMS = ["Authentic", "Evolution", "Adventure", "Techno", "Techno+", "Iconic", "Emotion"]
DUSTER_MATRIX = {   # (colour, tone) -> ticks per trim, in DUSTER_TRIMS order
    ("Pearl White", "single"): "1111111", ("Pearl White", "dual"): "0011111",
    ("Moonlight Silver", "single"): "1111111", ("Stealth Black", "single"): "1111111",
    ("River Blue", "single"): "0011111", ("River Blue", "dual"): "0011111",
    ("Sunset Red", "single"): "0011111", ("Sunset Red", "dual"): "0011101",
    ("Mountain Jade Green", "single"): "0011111", ("Mountain Jade Green", "dual"): "0011101",
}


@pytest.fixture(scope="module")
def cat():
    return Catalog()


def test_models_exact(cat):
    assert set(cat.models) == set(MODELS)
    for k, (body, L, W, H, wb, prod) in MODELS.items():
        m = cat.models[k]
        assert (m.body, m.length_mm, m.width_mm, m.height_mm, m.wheelbase_mm, m.production_2025) == (body, L, W, H, wb, prod)


def test_variants_and_prices_exact(cat):
    got = {}
    for v in cat.variants:
        got.setdefault(v.model, {})[v.variant] = v.price_lakh
    assert got == PRICES
    for v in cat.variants:
        expect = None if v.price_lakh is None else BASIS[v.model]
        assert v.price_basis == expect, v


def test_hybrid_prices_marked_introductory(cat):
    for v in cat.variants_of("Duster"):
        if "Hybrid" in v.variant:
            assert "introductory" in (v.price_note or "")


def test_colours_exact(cat):
    for m in MODELS:
        singles = {c.colour: c.hex for c in cat.colours_for(m) if c.tone == "single"}
        duals = {c.colour for c in cat.colours_for(m) if c.tone == "dual"}
        assert singles == HEX[m], m
        assert duals == DUAL[m], m
        for c in cat.colours_for(m):
            assert c.hex == HEX[m][c.colour]
            assert c.finish is None                       # finish not confirmed for any colour
            if c.tone == "dual":
                assert c.roof_colour == ROOF[m]


def test_colour_counts(cat):
    # Kiger "11 colours total" = 7 single + 4 dual
    assert len(cat.colours_for("Kiger")) == 11
    assert len(cat.colours_for("Kwid")) == 9 and len(cat.colours_for("Triber")) == 9 and len(cat.colours_for("Duster")) == 10


@pytest.mark.parametrize("key,ticks", DUSTER_MATRIX.items())
def test_duster_matrix(cat, key, ticks):
    colour, tone = key
    for trim, t in zip(DUSTER_TRIMS, ticks):
        variant = next(v.variant for v in cat.variants_of("Duster") if v.trim == trim)
        assert cat.check("Duster", variant, colour, tone).ok == (t == "1"), (colour, tone, trim)


def test_duster_hybrid_evolution_same_as_petrol(cat):
    for c in cat.colours_for("Duster"):
        assert cat.check("Duster", "Evolution 1.8 Hybrid AT", c.colour, c.tone).ok == cat.check("Duster", "Evolution 1.0T MT", c.colour, c.tone).ok


def test_kwid_rules(cat):
    for c in HEX["Kwid"]:
        assert cat.check("Kwid", "Evolution MT", c, "single").ok
        assert not cat.check("Kwid", "Evolution AMT", c, "dual").ok
    for c in DUAL["Kwid"]:
        assert cat.check("Kwid", "Climber AMT", c, "dual").ok
        assert not cat.check("Kwid", "Climber MT", c, "single").ok
    r = cat.check("Kwid", "Climber MT", "Outback Bronze", "dual")
    assert not r.ok and "Outback Bronze" in r.reason


def test_kiger_rules_flagged(cat):
    for v in cat.variants_of("Kiger"):
        for c in HEX["Kiger"]:
            r = cat.check("Kiger", v.variant, c, "single")
            assert r.ok and any("to confirm" in f for f in r.flags)
        for c in DUAL["Kiger"]:
            r = cat.check("Kiger", v.variant, c, "dual")
            assert r.ok == (v.trim in ("Techno", "Emotion"))
            if not r.ok:
                assert "to confirm" in r.reason


def test_triber_dual_only_emotion_turbo(cat):
    for v in cat.variants_of("Triber"):
        for c in DUAL["Triber"]:
            assert cat.check("Triber", v.variant, c, "dual").ok == (v.variant == "Emotion Turbo")
        r = cat.check("Triber", v.variant, "Stealth Black", "single")
        assert r.ok and "price not confirmed" in r.flags


def test_refusals_explain(cat):
    assert "not in data/models.csv" in cat.check("Magnite", "XE", "White").reason
    assert "no variant" in cat.check("Kwid", "RXT", "Fiery Red").reason
    assert "not offered in" in cat.check("Kwid", "Evolution MT", "Pearl White").reason
    assert "only on" in cat.check("Duster", "Authentic 1.0T MT", "River Blue").reason
    assert "only as single-tone" in cat.check("Kwid", "Climber MT", "Outback Bronze", "dual").reason
    assert "not offered on Kwid Climber" in cat.check("Kwid", "Climber MT", "Fiery Red", "single").reason


def test_duster_roof_flagged(cat):
    r = cat.check("Duster", "Adventure 1.3T MT", "River Blue", "dual")
    assert r.ok and any("roof colour name not confirmed" in f for f in r.flags)


def test_nulls_display_not_confirmed(cat):
    assert display(cat.models["Duster"].production_2025) == NOT_CONFIRMED
    assert display(cat.variant("Triber", "Emotion").price_lakh) == NOT_CONFIRMED
    assert display(cat.variant("Duster", "Iconic Launch Edition").price_lakh) == NOT_CONFIRMED


def test_export_roundtrip(cat):
    d = cat.to_dict()
    assert len(d["models"]) == 4 and len(d["variants"]) == sum(len(v) for v in PRICES.values())
    assert len(d["colours"]) == sum(len(HEX[m]) + len(DUAL[m]) for m in MODELS)


def test_bad_file_fails_loudly(tmp_path):
    import shutil
    from twin.geo import DATA
    for f in ("models.csv", "variants.csv", "colours.csv"):
        shutil.copy(DATA / f, tmp_path / f)
    p = tmp_path / "colours.csv"
    p.write_text(p.read_text(encoding="utf-8") + "Kwid,Neon Pink,#ff00ff,single,,,Turbo,confirmed,,\n", encoding="utf-8")
    with pytest.raises(ValueError, match="trim 'Turbo' has no variant"):
        Catalog(tmp_path)
