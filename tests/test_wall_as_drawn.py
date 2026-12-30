"""A diaphragm wall's bars and links entered exactly as a drawing shows them."""

import pytest
from test_dwall import _sheets

from triton.design.dwall_design import design_diaphragm_wall
from triton.drawn_from import wall_from
from triton.drawn_inputs import DrawnWall
from triton.project import DesignSettings, DiaphragmWallInput, with_project_grades


def wall(drawn=None, **kw):
    s = DesignSettings()
    w = with_project_grades(DiaphragmWallInput(top_level=2.0), s.materials, s.durability)
    return design_diaphragm_wall("D-Wall", w, s, _sheets(**kw), drawn)


def checks(d):
    return {f["check"] for f in d["drawn"]["findings"] if f["fails"]}


BARS = {"front": {"diameter": 32, "spacing": 150}, "back": {"diameter": 32, "spacing": 150}}


@pytest.mark.parametrize("v", [350.0, 1500.0])
def test_tritons_own_wall_entered_as_a_drawing_gives_the_same_checks(v):
    own = wall(v=v)
    d = wall(wall_from(own), v=v)
    assert d["ok"] == own["ok"], d["drawn"]["findings"]
    for k in ("bending", "crack_front", "crack_back", "horizontal"):
        assert d["utilisation"][k] == pytest.approx(own["utilisation"][k], abs=5e-3)
    assert d["utilisation"]["shear"] <= own["utilisation"]["shear"] + 5e-3  # each level its own N and d
    assert [z["front"]["bars"] for z in d["zones"]] == [z["front"]["bars"] for z in own["zones"]]
    assert d["steel"]["kg_per_m"] == pytest.approx(own["steel"]["kg_per_m"], rel=5e-3)


def test_light_bars_say_where_and_by_how_much():
    d = wall(
        DrawnWall(
            zones=[{"front": {"diameter": 16, "spacing": 173}, "back": {"diameter": 12, "spacing": 450}}]
        )
    )
    assert not d["ok"] and {"Bending with axial force", "Bar spacing", "Minimum vertical steel"} <= checks(d)
    assert d["zones"][0]["front"]["bars"] == "Ø16 @ 173" and len(d["zones"]) == 1
    f = next(f for f in d["drawn"]["findings"] if f["check"] == "Bending with axial force")
    assert "2 to -26 m" in f["where"] and "kNm/m" in f["text"]


def test_shear_and_levels_as_drawn():
    none = wall(DrawnWall(zones=[BARS]), v=1500.0)
    assert "Shear, no links drawn" in checks(none)
    links = {"diameter": 16, "spacing": 150, "leg_spacing": 300}
    good = wall(DrawnWall(zones=[BARS | {"links": links}]), v=1500.0)
    assert not any(c.startswith("Shear") for c in checks(good))
    cut = wall(DrawnWall(zones=[BARS | {"bottom": -7.3}, {"top": -9.0}]))
    assert -7.3 in [z["bottom"] for z in cut["zones"]] and "Bars" in checks(cut)
