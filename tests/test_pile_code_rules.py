"""The shift rule (EN 1992-1-1 9.2.1.3) and the minimum eccentricity (6.1(4)) of the piles: settings, off
by default, with a note where a pile passes only because they are off."""

import math

import numpy as np
import pandas as pd
import pytest
from test_design import pile_sheets

from triton import fresh
from triton.design.piles import (
    Arrangement,
    RingSpec,
    _run_cage,
    _utilisation,
    design_pile,
    passed_on,
    shared_utilisation,
    tension_shift,
    with_min_eccentricity,
)
from triton.project import Casing, DesignSettings, PileInput, Project

# A moment that falls quickly below the head, with a little tension: the bars reduce where it falls.
STEEP = [(i + 1, -0.5 * i, 500.0, 4000.0 * math.exp(-0.5 * i / 1.5), 0.0) for i in range(41)]
# Heavy compression with almost no moment.
AXIAL = [(i + 1, -0.5 * i, -12000.0, 10.0, 0.0) for i in range(41)]
# A casing all the way: no crack width check, so the bars follow N and M alone.
PILE = PileInput(head_level=0.0, casing=Casing(role="crack_only", top_level=1.0, bottom_level=-30.0))


def design(loads, pile=PILE, **piles):
    settings = DesignSettings()
    for k, v in piles.items():
        setattr(settings.piles, k, v)
    return design_pile("Pile(1)", pile, settings, pile_sheets(loads)).to_dict()


def not_applied(d):
    return [n for n in d["notes"] if n.startswith("Not applied")]


def test_the_shift_and_what_the_ending_bars_still_carry():
    cage = Arrangement((RingSpec(26, 32, 500.0, 80.0),), 1, 0.0, 0.0)
    # z cot(theta) / 2 = 0.9 x 0.8 x 1200 x 2.5 / 2
    assert tension_shift(PileInput(diameter=1200), DesignSettings(), cage) == pytest.approx(1.08)
    # Half way down a 1 m lap half is handed on; the row lapped over 0.5 m has handed on all of it.
    assert passed_on([2.0, 1.0], [1.0, 0.5], 0.5) == pytest.approx((2 * 0.5 + 1 * 1.0) / 3)
    assert passed_on([2.0], [1.0], 5.0) == 1.0
    assert passed_on([2.0], [0.0], 0.1) == 1.0  # couplers: nothing past the step
    # Resistances 2 and 1 (loads of 1): half of each is 1.5.
    assert shared_utilisation(np.array([0.5]), np.array([1.0]), 0.5)[0] == pytest.approx(1 / 1.5)


def test_minimum_eccentricity_by_hand():
    f = pd.DataFrame(
        {"N": [3000.0, 3000.0, 3000.0, -3000.0], "M_2": [30.0, 300.0, 0.0, 0.0], "M_3": [40.0, 0.0, 0.0, 0.0]}
    )
    f["M"] = np.hypot(f["M_2"], f["M_3"])
    out = with_min_eccentricity(PileInput(diameter=1200), f)  # e0 = 1200 / 30 = 40 mm
    assert out["M"].tolist() == [120.0, 300.0, 120.0, 0.0]  # tension: none
    assert out.loc[0, ["M_2", "M_3"]].tolist() == [pytest.approx(72.0), pytest.approx(96.0)]
    assert np.allclose(np.hypot(out["M_2"], out["M_3"]), out["M"])
    small = with_min_eccentricity(PileInput(diameter=500), f)
    assert small["M"].tolist()[0] == pytest.approx(60.0)  # at least 20 mm
    assert f["M"].tolist()[0] == 50.0  # the results themselves are not changed


@pytest.mark.parametrize("splice", ["lap", "coupler"])
def test_shift_rule_moves_the_steps_down(splice):
    off = design(STEEP, splice=splice)
    on = design(STEEP, splice=splice, shift_rule=True)
    assert off["code_rules"]["shift_rule"]["applied"] is False
    assert on["code_rules"]["shift_rule"]["applied"] is True and on["passed"]
    assert on["utilisation"] <= 1.0 and not not_applied(on)
    assert on["arrangement"] == off["arrangement"]  # the head cage does not depend on it
    assert on["curtailment"]["weight_kg"] >= off["curtailment"]["weight_kg"]
    if splice == "coupler":  # no lap carries the moment on past the step
        u = off["code_rules"]["shift_rule"]["utilisation"]
        assert off["passed"] and u > 1.0
        assert len(not_applied(off)) == 1 and "9.2.1.3" in not_applied(off)[0]
        assert on["curtailment"]["weight_kg"] > off["curtailment"]["weight_kg"]
        # By hand: below each step the bars that go on carry every result up to 1.08 m above it.
        settings, runs = DesignSettings(), on["curtailment"]["runs"]
        for up, low in zip(runs, runs[1:], strict=False):
            if up["cage"]["area_mm2"] == low["cage"]["area_mm2"]:
                continue
            near = [q for q in STEEP if low["top"] < q[1] < low["top"] + 1.08]
            rows = pd.DataFrame({"N": [-q[2] for q in near], "M": [q[3] for q in near], "category": "ULS"})
            assert (
                _utilisation(
                    PILE.model_copy(update={"concrete": settings.materials.concrete}),
                    _run_cage(low),
                    settings,
                    rows,
                ).max()
                <= 1.0 + 1e-6
            )


def test_minimum_eccentricity_on_an_axially_loaded_pile():
    off, on = design(AXIAL), design(AXIAL, min_eccentricity=True)
    assert off["governing"]["M_kNm"] == pytest.approx(10.0)
    assert on["governing"]["M_kNm"] == pytest.approx(12000 * 0.040)
    assert off["code_rules"]["min_eccentricity"]["utilisation"] == pytest.approx(on["utilisation"], abs=0.02)
    assert max(max(m["M"]) for m in on["actions"]) == pytest.approx(10.0)  # drawn as Plaxis gives it


def test_a_pile_that_only_passes_without_the_minimum_eccentricity_says_so():
    d = design([(i + 1, -0.5 * i, -29500.0, 10.0, 0.0) for i in range(41)])
    assert d["passed"] and d["utilisation"] < 1.0
    assert d["code_rules"]["min_eccentricity"]["utilisation"] > 1.0
    assert ["6.1(4)" in q for q in not_applied(d)] == [True]


def test_off_the_settings_leave_every_design_current():
    def key(**piles):
        p = Project()
        for k, v in piles.items():
            setattr(p.design.piles, k, v)
        return p.design.model_dump(mode="json", exclude=fresh._settings_left_out(p))["piles"]

    assert not {"shift_rule", "min_eccentricity"} & set(key())
    assert key(shift_rule=True)["shift_rule"] is True and "min_eccentricity" not in key(shift_rule=True)
