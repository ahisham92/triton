"""Spare capacity in the links and punching, and the National Annexes to EN 1992-1-1."""

import numpy as np
import pytest
from test_new_options import _design

from triton import fresh
from triton.design.slabs import _punching, punching
from triton.materials import concrete
from triton.project import DesignSettings, PartialFactors, Project, Section, SlabInput


def _heads(n=6000.0, m=300.0):
    return [{"pile": "P", "x": 0.0, "y": 0.0, "D": 1000.0, "N": n, "M": m, "combination": "C"}]


def _punch(slab, settings=None, fn=punching, **head):
    args = (settings or DesignSettings(), lambda *a: 0.006, concrete("C40/50"), lambda *a: 70.0, [])
    return fn(_heads(**head), slab, *args)[0]


def _annex(name, **k):
    return DesignSettings(partial_factors=PartialFactors(national_annex=name, **k))


def test_the_annex_values_are_the_published_ones():
    """NA to BS EN 1992-1-1 Table NA.1: αcc 0.85 in flexure and axial load and 1.0 for the rest, cot θ
    1.25 with axial tension, vRd,max 0.5νfcd and vEd ≤ 2vRd,c. Ireland keeps the recommended punching."""
    none, uk, ie = (PartialFactors(national_annex=k) for k in ("eurocode", "uk", "ireland"))
    assert (none.acc_bending, none.acc_other, none.punch_face, none.punch_kmax) == (1.0, 1.0, 0.4, 1.5)
    assert (uk.acc_bending, uk.acc_other, uk.punch_face, uk.punch_kmax) == (0.85, 1.0, 0.5, 2.0)
    assert (ie.acc_bending, ie.acc_other, ie.punch_face, ie.punch_kmax) == (0.85, 1.0, 0.4, 1.5)
    assert list(uk.cot_max([-1.0, 0.0, 1.0])) == [1.25, 2.5, 2.5]
    assert np.all(none.cot_max([-1.0, 1.0]) == 2.5)
    assert PartialFactors(national_annex="uk", alpha_cc=0.8).acc_bending == 0.8  # a smaller one is kept


def test_punching_by_annex():
    slab = SlabInput(thickness=800)
    ec, uk, ie = (_punch(slab, _annex(k)) for k in ("eurocode", "uk", "ireland"))
    assert uk["vRd_max_MPa"] == pytest.approx(ec["vRd_max_MPa"] * 1.25, abs=0.02)
    assert uk["kmax_ratio"] == pytest.approx(ec["kmax_ratio"] * 0.75, abs=2e-3)
    assert ie == ec


def test_spare_capacity_in_punching():
    plain = _punch(SlabInput(thickness=800))
    assert plain["needs_reinforcement"] and plain["passed"]
    q = _punch(SlabInput(thickness=800, link_utilisation=0.95))
    assert q["vEd_MPa"] == pytest.approx(plain["vEd_MPa"], abs=2e-3)
    assert q["V_kN"] == plain["V_kN"] and q["asw_mm2_per_perimeter"] >= plain["asw_mm2_per_perimeter"]
    assert q["utilisation"] <= 0.95
    # Where the slab's bars cannot bring it within, the head keeps its design at 1.0.
    tight = SlabInput(thickness=800, link_utilisation=0.5, punching_fix="report")
    r = _punch(tight)
    assert r.pop("spare_not_kept") and r == _punch(tight, fn=_punching)


def test_spare_capacity_in_pile_links():
    base, spare = _design(), _design({"link_utilisation": 0.5}, {"link_utilisation": 0.5})
    a, b = base["piles"][0]["shear"], spare["piles"][0]["shear"]
    assert b["governing"]["V_kN"] == pytest.approx(a["governing"]["V_kN"], abs=0.2)
    assert b["utilisation"] <= 0.5 or any("designed to 1.0" in n for n in b["notes"])
    assert b["passed"] == a["passed"] and b["links_kg"] >= a["links_kg"]


def test_none_and_no_spare_keep_designs_current():
    def prints(annex="eurocode", **own):
        s = Section(elements={"Deck": SlabInput(**own)})
        p = Project(sections=[s])
        p.design.partial_factors.national_annex = annex
        return fresh.fingerprint(p, s, None)

    now = prints()
    assert prints("uk")["design settings"] != now["design settings"]
    assert prints(link_utilisation=0.9)["Deck"] != now["Deck"]
    old = Project().design.model_dump(mode="json", exclude=fresh._settings_left_out(Project()))
    assert "national_annex" not in old["partial_factors"]
