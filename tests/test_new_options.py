"""Options that are off by default: spare capacity, bar sizes per element, embodied carbon."""

import pytest
from pydantic import ValidationError
from test_slabs import deck_workbook

from triton import fresh
from triton.costing import embodied_carbon
from triton.design.runner import run_section
from triton.project import CarbonFactors, DesignSettings, PileInput, Project, Section, SlabInput


def _design(slab=None, pile=None):
    els = {
        "Deck": SlabInput(
            thickness=800,
            crack_width_limit=0.3,
            crack_width_limit_bottom=0.3,
            peaks="peak",
            **(slab or {}),
        ),
        "Pile(1)": PileInput(head_level=2.7, **(pile or {})),
    }
    return run_section(DesignSettings(), Section(elements=els, end_trim=0.0), deck_workbook())


def _worst(slab):
    rows = slab["strip_design"]["rows"]
    return max(max(r["ratio"] or 0, (r["wk_mm"] or 0) / r["wk_limit_mm"]) for r in rows)


def test_spare_capacity_is_kept_in_the_main_bars():
    base, spare = _design(), _design({"target_utilisation": 0.8}, {"target_utilisation": 0.8})
    a, b = base["slabs"][0], spare["slabs"][0]
    assert _worst(a) > 0.8 >= _worst(b) - 5e-3
    assert b["steel"]["kg_per_m3"] >= a["steel"]["kg_per_m3"]
    p = spare["piles"][0]
    assert p["utilisation"] <= 0.8 and any("at most 0.8" in n for n in p["notes"])
    assert not any("utilisation of" in n for n in base["piles"][0]["notes"] + a["notes"])


def test_an_element_uses_only_its_own_bar_sizes():
    out = _design({"main_bars": [16, 20]}, {"main_bars": [25]})
    used = {
        b["diameter_mm"]
        for r in out["slabs"][0]["strip_design"]["rows"]
        for lay in r["bar_layers"]
        for b in lay["bars"]
    }
    assert used and used <= {16, 20}
    cages = [r["cage"] for r in out["piles"][0]["curtailment"]["runs"]]
    assert cages and all("Ø25" in str(c) and "Ø32" not in str(c) for c in cages)
    with pytest.raises(ValidationError):
        PileInput(main_bars=[17])


def test_the_defaults_leave_saved_designs_up_to_date():
    def prints(**k):
        s = Section(elements={"Deck": SlabInput(**k), "Pile(1)": PileInput(**k)})
        return fresh.fingerprint(Project(sections=[s]), s, None)

    now = prints()
    for k in ({"target_utilisation": 0.9}, {"main_bars": [25]}):
        other = prints(**k)
        assert other["Deck"] != now["Deck"] and other["Pile(1)"] != now["Pile(1)"]
    s = Section(elements={"Deck": SlabInput()})
    own = s.elements["Deck"].model_dump(mode="json")
    assert own["target_utilisation"] == 1.0 and own["main_bars"] == []


def test_embodied_carbon_needs_a_factor_and_names_what_is_missing():
    totals = {"concrete_m3": 100.0, "rebar_t": 20.0, "steel_t": 5.0}
    assert embodied_carbon(CarbonFactors(), totals) is None
    got = embodied_carbon(CarbonFactors(concrete=300, rebar=1000), totals)
    assert got == {
        "parts": {"concrete": 30.0, "reinforcement": 20.0},
        "total_t": 50.0,
        "missing": ["structural steel"],
    }
