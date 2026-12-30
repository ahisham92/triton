"""A deck's mesh, additional bars and links entered exactly as a drawing shows them."""

import math

import pytest
from test_slabs import deck_rows, piles_at

from triton.design.runner import run_section
from triton.drawn_from import slab_from
from triton.drawn_inputs import DrawnSlab
from triton.project import DesignSettings, PileInput, Section, SlabInput
from triton.validation import import_sheets

DECK = {"thickness": 800, "crack_width_limit": 0.3, "crack_width_limit_bottom": 0.3, "peaks": "design"}
MESH = {k: {"diameter": 16, "spacing": 150} for k in ("bottom_x", "bottom_y", "top_x", "top_y")}


def workbook(hog=-600.0, v=30.0, pile=1500.0, n=0.0):
    def forces(x, y):
        mx = hog if math.hypot(x + 4, y) < 1.5 else 150.0
        my = 600.0 if x > -2 else 80.0
        return [n, 0.0, 0.0, 20.0, v, mx, my, 0.0]

    return import_sheets(
        {
            "Deck-PT-B-Apron": deck_rows(forces),
            "Deck-QP": deck_rows(lambda x, y: [0.0] * 5 + [100.0, 50.0, 0.0]),
            "Pile(1)-PT-B-Apron": piles_at([(-4.0, 0.0)], pile),
            "Pile(1)-QP": piles_at([(-4.0, 0.0)], 1000.0),
        }
    )


def deck(drawn=None, wb=None, **kw):
    els = {"Deck": SlabInput(**(DECK | kw)), "Pile(1)": PileInput(head_level=2.7)}
    sec = Section(elements=els, end_trim=0.0, drawn={"Deck": drawn} if drawn else {})
    return run_section(DesignSettings(), sec, wb or workbook())["slabs"][0]


def drawn(bars=(), links=(), punching=(), mesh=None, **kw):
    return DrawnSlab(
        mesh=MESH | (mesh or {}), bars=list(bars), links=list(links), punching=list(punching), **kw
    )


def found(d, check, fails=True):
    return [f for f in d["drawn"]["findings"] if f["check"] == check and f["fails"] == fails]


@pytest.mark.parametrize("load", [{}, {"v": 500.0, "pile": 6000.0}])
@pytest.mark.parametrize("strips", ["column_and_field", "uniform"])
def test_tritons_own_deck_entered_as_a_drawing_gives_the_same_checks(load, strips):
    wb = workbook(**load)
    own = deck(wb=wb, strips=strips, punching_fix="report")
    d = deck(slab_from(own), wb=wb, strips=strips)
    assert own["passed"] == d["passed"], d["drawn"]["findings"]
    # Its bars run an anchorage length past where they are needed, so a little more steel.
    more = d["steel"]["kg_per_m3"] / own["steel"]["kg_per_m3"]
    assert 0.98 <= more <= 1.2
    if strips == "uniform":
        return
    for r in own["strip_design"]["rows"]:
        if r["strip"] == "all":
            continue
        a, b = r["station"]
        there = [
            q
            for q in d["strip_design"]["rows"]
            if (q["layer"], q["strip"]) == (r["layer"], r["strip"])
            and a - 0.01 <= q["station"][0]
            and q["station"][1] <= b + 0.01
        ]
        assert max(q["ratio"] for q in there) == pytest.approx(r["ratio"], abs=2e-3), r["key"]
        assert min(q["as_mm2_per_m"] for q in there) == r["as_mm2_per_m"]


def test_the_mesh_alone_fails_over_the_pile_and_says_by_how_much():
    d = deck(drawn())
    assert not d["passed"] and d["user_set"]
    f = found(d, "Bending")[0]
    row = max((r for r in d["strip_design"]["rows"] if r["layer"] == "top_x"), key=lambda r: r["ratio"])
    assert "column strips, 2 to 6 m" in f["where"] and f["by_pct"] == pytest.approx(
        100 * (row["ratio"] - 1), abs=0.1
    )
    assert row["bars"] == "Ø16 @ 150" and d["failure"]


def bars_at(d, s):
    return next(
        r["bars"]
        for r in d["strip_design"]["rows"]
        if r["layer"] == "top_x" and r["strip"] == "column" and r["station"][0] <= s < r["station"][1]
    )


def test_bars_count_over_their_length_and_their_ends_are_checked_on_their_own():
    over = {"layer": "top_x", "diameter": 25, "spacing": 150, "strip": "column"}
    # The hogging runs 2.5 to 5.5 m from the edge: 3 m of bar covers it but is not anchored there.
    short = deck(drawn([over | {"from_sea": 2.5, "to_sea": 5.5}]))
    assert "Ø25" in bars_at(short, 2.6) and "Ø25" not in bars_at(short, 1.0)
    ends = found(short, "Bars not anchored yet")
    assert {f["where"].split(" at ")[-1] for f in ends} == {"2.5 m", "5.5 m"} and not short["passed"]
    assert not found(
        deck(drawn([over | {"from_sea": 2.5, "to_sea": 5.5}], check_ends=False)), ends[0]["check"]
    )
    long = deck(drawn([over | {"from_sea": 1.0, "to_sea": 7.0}]))
    assert not found(long, "Bars not anchored yet")
    # Two lengths lapped over the pile by a full lap are one bar; butted there they are not.
    lapped = deck(drawn([over | {"to_sea": 5.0}, over | {"from_sea": 3.3}]))
    assert not found(lapped, "Bars not anchored yet") and bars_at(lapped, 4.0) == bars_at(lapped, 1.0)
    butted = deck(drawn([over | {"to_sea": 4.0}, over | {"from_sea": 4.0}]))
    assert found(butted, "Bars not anchored yet")


def test_odd_bars_between_the_mesh_bars_stay_as_drawn():
    d = deck(drawn([{"layer": "top_x", "diameter": 28, "spacing": 175, "level": 0}]))
    r = next(r for r in d["strip_design"]["rows"] if r["layer"] == "top_x")
    assert "Ø28 @ 175 between the mesh bars" in r["bars"]
    assert r["as_mm2_per_m"] == round(1000 * math.pi / 4 * (16**2 / 150 + 28**2 / 175))
    assert len(r["bar_layers"]) == 1
    close = deck(drawn([{"layer": "top_x", "diameter": 32, "spacing": 60, "level": 0}]))
    assert found(close, "Clear spacing of the bars")


def test_shear_links_are_the_drawings():
    wb = workbook(v=500.0)
    none = deck(drawn(), wb)
    assert not none["shear"]["passed"] and found(none, "Shear, no links drawn")
    light = deck(drawn(links=[{"diameter": 8, "spacing_x": 300, "spacing_y": 300}]), wb)
    f = found(light, "Shear links")[0]
    assert f["least"] and f["has"] == pytest.approx(math.pi * 64 / 4 / 0.09, abs=0.1)
    good = deck(drawn(links=[{"diameter": 12, "spacing_x": 150, "spacing_y": 150}]), wb)
    assert good["shear"]["passed"] and good["shear"]["links"][0]["label"] == "Ø12 @ 150 × 150"
    assert good["shear"]["links"][0]["stations"] == [0.0, 8.0]


def test_tension_without_links_only_breaks_the_decks_own_setting():
    d = deck(drawn(), workbook(n=100.0, v=60.0))
    assert found(d, "Shear in tension, no links drawn", False)
    assert not found(d, "Shear, no links drawn")


def test_punching_links_as_drawn():
    wb = workbook(pile=5500.0)
    none = deck(drawn(), wb)
    assert found(none, "Punching, no links drawn")
    ring = {"pile": "Pile(1)", "diameter": 16, "legs": 40, "perimeters": 5, "first": 350, "spacing": 500}
    few = deck(drawn(punching=[ring | {"perimeters": 1, "legs": 4}]), wb)
    assert found(few, "Punching links, perimeters") and found(few, "Punching links, how far out")
    good = deck(drawn(punching=[ring]), wb)
    assert good["punching"][0]["passed"], good["drawn"]["findings"]
    assert good["punching"][0]["link_radii_mm"][0] == 950
