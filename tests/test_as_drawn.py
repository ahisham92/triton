"""Reinforcement entered exactly as a drawing shows it: checked, never changed."""

import pytest
from pydantic import ValidationError
from test_beams import beam_rows, uniform
from test_curtailment import LOADS
from test_design import pile_sheets

from triton.design.beams import design_beam
from triton.design.drawn_beams import check_beam
from triton.design.piles import design_pile
from triton.drawn_from import beam_from, pile_from
from triton.drawn_inputs import DrawnBeam, DrawnPile
from triton.project import BeamInput, DesignSettings, PileInput
from triton.validation import import_sheets

SETTINGS = DesignSettings()


def pile(drawn=None, **kw):
    return design_pile(
        "Pile(1)", PileInput(head_level=0.0, **kw), SETTINGS, pile_sheets(LOADS), drawn=drawn
    ).to_dict()


def drawn_pile(bars, links=({"diameter": 12, "spacing": 150},), **kw):
    return DrawnPile(bars=bars, links=list(links), **kw)


def fails(d, check):
    return [f for f in d["drawn"]["findings"] if f["check"] == check and f["fails"]]


def test_tritons_own_design_entered_as_a_drawing_gives_the_same_checks():
    own = pile()
    again = pile(pile_from(own))
    assert again["utilisation"] == pytest.approx(own["utilisation"], abs=2e-3)
    assert again["cracks"]["wk_mm"] == pytest.approx(own["cracks"]["wk_mm"], abs=2e-3)
    assert again["shear"]["utilisation"] == pytest.approx(own["shear"]["utilisation"], abs=2e-3)
    assert again["steel"]["total_kg"] == pytest.approx(own["steel"]["total_kg"], rel=0.01)
    assert again["passed"] and not again["drawn"]["fails"], again["drawn"]["findings"]
    assert [r["cage"]["label"] for r in again["curtailment"]["runs"]] == [
        r["cage"]["label"] for r in own["curtailment"]["runs"]
    ]


def test_odd_counts_and_unlisted_spacings_are_kept_as_typed():
    d = pile(drawn_pile([{"count": 27, "diameter": 32}], [{"diameter": 13, "spacing": 137}]))
    assert d["arrangement"]["label"] == "27Ø32"
    assert [z["link"] for z in d["shear"]["zones"]] == ["Ø13 @ 137"]
    assert d["user_set"] and d["alternatives"] == []


def test_a_light_cage_says_where_it_fails_and_by_how_much():
    d = pile(drawn_pile([{"count": 12, "diameter": 16}]))
    assert not d["passed"]
    (f,) = fails(d, "Bending with axial force")
    assert f["by_pct"] == pytest.approx(100 * (d["utilisation"] - 1), abs=0.1) or f["by_pct"] is None
    assert "12Ø16" in f["where"] and "kNm" in f["text"]
    assert d["failure"][0]


def test_each_row_has_its_own_ends_and_short_laps_are_found():
    toe = pile()["section"]["toe_level_m"]
    d = pile(
        drawn_pile(
            [
                {"count": 26, "diameter": 32, "bottom": -6.0},
                {"count": 26, "diameter": 25, "top": -5.2},
                {"row": 2, "count": 13, "diameter": 25, "bottom": -4.0},
            ]
        )
    )
    runs = d["curtailment"]["runs"]
    # The second row works to an anchorage length (45 x 25 mm) above its end; the lower bars take over
    # from their own top.
    assert [r["bottom"] for r in runs] == [pytest.approx(-2.875), pytest.approx(-5.2), pytest.approx(toe)]
    assert [r["cage"]["label"] for r in runs] == ["26Ø32 + 13Ø25", "26Ø32", "26Ø25"]
    (lap,) = fails(d, "Lap length")
    assert lap["has"] == pytest.approx(800) and lap["limit"] == pytest.approx(1440)
    assert lap["by_pct"] == pytest.approx(44.4, abs=0.1)
    assert not fails(
        pile(
            drawn_pile(
                [{"count": 26, "diameter": 32, "bottom": -6.0}, {"count": 26, "diameter": 25, "top": -6.0}],
                couplers=True,
            )
        ),
        "Lap length",
    )


def test_a_gap_in_the_bars_or_links_fails():
    d = pile(
        drawn_pile(
            [{"count": 26, "diameter": 32, "bottom": -6.0}, {"count": 26, "diameter": 25, "top": -9.0}],
            [{"spacing": 150, "bottom": -10.0}, {"spacing": 450, "top": -11.0}],
        )
    )
    assert fails(d, "Bars") and fails(d, "Links") and fails(d, "Link spacing")
    assert not d["passed"]


def test_the_entry_itself_is_checked():
    with pytest.raises(ValidationError, match="top above bottom"):
        DrawnPile(bars=[{"top": -5, "bottom": -2}], links=[{}])
    with pytest.raises(ValidationError):
        DrawnPile(bars=[], links=[{}])


# --- Beams ------------------------------------------------------------------------------------------

BEAM = BeamInput(kind="front_beam", width=2000, depth=1600)


def beam_args(m=400.0, m_across=150.0):
    raw = {
        "Front Beam-PT-B-Apron": beam_rows(uniform(m22=m, q23=30.0, m11=m_across)),
        "Front Beam-QP": beam_rows(uniform(m22=0.7 * m, m11=0.6 * m_across)),
    }
    sheets = import_sheets(raw).elements()["Front Beam"]
    return "Front Beam", BEAM, SETTINGS, sheets, [], {}, None


def zone(**kw):
    base = {
        "top": [{"count": 14, "diameter": 25}],
        "bottom": [{"count": 14, "diameter": 32}, {"layer": 2, "count": 7, "diameter": 20}],
        "side": {"count": 7, "diameter": 25},
        "links": {"diameter": 16, "legs": 4, "spacing": 150},
        "across_top": {"diameter": 25, "spacing": 150},
        "across_bottom": {"diameter": 25, "spacing": 150},
    }
    return {**base, **kw}


def test_tritons_own_beam_entered_as_a_drawing_gives_the_same_checks():
    own = design_beam(*beam_args())
    again = check_beam(beam_from(own), *beam_args())
    assert again["bending"]["utilisation"] == pytest.approx(own["bending"]["utilisation"], abs=2e-3)
    for face, c in own["cracks"].items():
        assert again["cracks"][face]["wk"] == pytest.approx(c["wk"], abs=2e-3)
    assert again["shear"]["utilisation"] == pytest.approx(own["shear"]["utilisation"], abs=2e-3)
    assert again["transverse"]["utilisation"] == pytest.approx(own["transverse"]["utilisation"], abs=2e-3)
    assert again["steel"]["total_kg"] == pytest.approx(own["steel"]["total_kg"], rel=1e-3)
    assert own["passed"] and again["passed"], again["drawn"]["findings"]


def test_a_beams_layers_keep_their_own_bars_at_their_own_depth():
    bottom = [{"count": 13, "diameter": 32}, {"layer": 2, "count": 6, "diameter": 20}]
    d = check_beam(DrawnBeam(zones=[zone(bottom=bottom)]), *beam_args())
    assert d["cage"]["bottom"]["count"] == 19
    assert d["cage"]["label"].split(" · ")[1] == "Bottom 13Ø32 + 6Ø20"
    low = sorted({(v, phi) for _, v, phi in d["cage"]["bars"] if v < -600})
    first = -(800 - 50 - 16 - 16)
    assert low == [(first, 32), (first + 16 + 32 + 10, 20)]
    assert d["shear"]["link"]["label"] == "Ø16 links, 4 legs @ 150 mm"


def test_a_beam_that_fails_says_where_and_by_how_much():
    weak = zone(
        bottom=[{"count": 6, "diameter": 16}],
        side={"count": 0, "diameter": 16},
        links={"diameter": 8, "legs": 2, "spacing": 700},
        across_bottom=None,
    )
    d = check_beam(DrawnBeam(zones=[weak]), *beam_args(m=700.0))
    assert not d["passed"]
    (f,) = fails(d, "Minimum steel, bottom")
    assert f["has"] == pytest.approx(6 * 201.06, abs=1) and 0 < f["by_pct"] < 100
    (f,) = fails(d, "Link spacing")
    assert f["has"] == 700 and f["limit"] == 600
    assert fails(d, "Bending with axial force") and fails(d, "Restraint cracking")
    assert "links' own leg" in fails(d, "Minimum steel across the beam, bottom")[0]["where"]


def test_each_length_of_a_beam_is_checked_with_its_own_bars():
    good = zone()
    light = {**good, "start": 6.0, "end": 11.0, "bottom": [{"count": 14, "diameter": 12}]}
    d = check_beam(DrawnBeam(zones=[{**good, "end": 6.0}, light]), *beam_args())
    a, b = d["lengths"]
    assert a["utilisation"] < b["utilisation"] == d["utilisation"]
    assert d["cage"]["bottom"]["phi"] == 12  # the length that governs is shown
    (gap,) = fails(d, "Bars")
    assert gap["where"] == "11.0 to 12.0 m"
    assert all("6.0 to 11.0 m" in f["where"] for f in fails(d, "Bending with axial force"))
