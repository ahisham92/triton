"""Reinforcement entered exactly as a drawing shows it: checked, never changed."""

import pytest
from pydantic import ValidationError
from test_curtailment import LOADS
from test_design import pile_sheets

from triton.design.piles import design_pile
from triton.drawn_from import pile_from
from triton.drawn_inputs import DrawnPile
from triton.project import DesignSettings, PileInput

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
