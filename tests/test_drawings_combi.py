"""The combi wall's king pile elevation: tube, infill cage to its bottom, front beam, levels, corrosion zones
and the sheet piles between the king piles."""

from __future__ import annotations

import pytest
from test_combi import combi_sheets

from triton.design.combi import design_combi_wall
from triton.design.export import pile_cages
from triton.drawings import drawings, from_cages
from triton.dxf import to_dxf
from triton.project import CombiWallInput, DesignSettings, DrawingSettings

R, RI = 813.0, 795.0  # the ø1626 x 18 tube's outside and inside


def tube(**over) -> dict:
    return {
        "diameter_mm": 1626.0,
        "thickness_mm": 18.0,
        "grade": "S355",
        "corroded_through": False,
        "top_level_set": False,
        "infill_bottom_m": -25.0,
        "toe_m": -39.0,
        "toe_from": "results",
        "zones": [
            {"name": "Splash", "top_m": None, "bottom_m": -0.5, "outside_mm": 4.5, "inside_mm": 0.0},
            {"name": "Submerged", "top_m": -0.5, "bottom_m": -14.5, "outside_mm": 2.5, "inside_mm": 0.0},
            {"name": "Soil", "top_m": -14.5, "bottom_m": -25.0, "outside_mm": 1.75, "inside_mm": 0.0},
            {
                "name": "Soil (steel only)",
                "top_m": -25.0,
                "bottom_m": -39.0,
                "outside_mm": 1.75,
                "inside_mm": 1.75,
            },
        ],
        "spacing_m": 3.2,
        "sheet_piles": {
            "element": "SPW",
            "section": "AZ 18-700",
            "width_mm": 700.0,
            "top_m": 2.0,
            "toe_m": -18.0,
        },
    } | over


def row(d: float, top: float, bottom: float, length: float, r: float = 694.0) -> dict:
    return {
        "count": 34,
        "diameter_mm": d,
        "radius_mm": r,
        "first_bar_angle_deg": 0.0,
        "bar_top_m": top,
        "bar_bottom_m": bottom,
        "bar_length_m": length,
    }


def infill(connected: bool = True, bottom: float = -25.0, **over) -> dict:
    conn = {
        "host": "Front Beam",
        "host_kind": "beam",
        "host_top_m": 3.5,
        "host_soffit_m": 1.9,
        "shape": "straight",
        "rows": [{"count": 34, "diameter_mm": 32, "bar_top_m": 3.17, "bar_length_m": 14.62, "leg_m": 0.0}],
    }
    return {
        "element": "Combi Wall",
        "part": "infill",
        "count": 3,
        "diameter_mm": 1590.0,
        "cover_mm": 75.0,
        "link_diameter_mm": 10.0,
        "head_level_m": 2.7,
        "toe_level_m": bottom,
        "positions": [
            {"x": 0.0, "y": y, **({"connection": conn} if connected else {})} for y in (-3.2, 0, 3.2)
        ],
        "splice": "lap",
        "construction_joints": [],
        "link_zones": [{"top_m": 2.7, "bottom_m": bottom, "spacing_mm": 150.0, "label": "ø10 @ 150"}],
        "user_set": False,
        "runs": [
            {
                "top_m": 2.7,
                "bottom_m": -10.0,
                "label": "34ø32",
                "inner_link_hoops_mm": [],
                "rows": [row(32, 4.15, -11.45, 15.6)],
            },
            {
                "top_m": -10.0,
                "bottom_m": bottom,
                "label": "34ø25",
                "inner_link_hoops_mm": [],
                "rows": [row(25, -10.0, bottom, round(-10.0 - bottom, 2), 697.5)],
            },
        ],
        "connections": [
            {
                "host": "Front Beam",
                "shape": "straight",
                "count": 3,
                "positions": [0, 1, 2],
                "rows": conn["rows"],
            }
        ]
        if connected
        else [],
        "tube": tube(**over),
    }


def cages(*piles: dict) -> dict:
    return {"project": "P", "section": "S", "run_at": None, "piles": list(piles), "beams": [], "slabs": []}


def elevation(data: dict) -> dict:
    return next(v for v in data["views"] if v["name"] == "Combi Wall - elevation")


def flat(items: list[dict]) -> list[dict]:
    out = []
    for i in items:
        out += flat(i["fallback"]) if "fallback" in i else [i]
    return out


def texts(v: dict) -> list[str]:
    return [i["text"] for i in flat(v["items"]) if i["type"] == "text"]


def verticals(v: dict, layer: str, x: float) -> list[dict]:
    return [
        i
        for i in v["items"]
        if i["type"] == "line" and i["layer"] == layer and i["a"][0] == x and i["b"][0] == x
    ]


def test_the_king_pile_elevation_of_a_designed_combi_wall():
    d = from_cages(cages(infill()), DrawingSettings())
    names = [v["name"] for v in d["views"]]
    # On the piles sheets, right after the infill's own elevation and cage sections.
    at = names.index("Combi Wall - elevation")
    assert names.index("Combi Wall infill - elevation") < at
    assert names[at - 1].startswith("Combi Wall infill - section")
    v = elevation(d)
    assert v["group"] == "piles" and v["scale"] == 50 and v["element"] == "Combi Wall"
    assert v["title"] == "Combi Wall - king pile elevation"
    # The tube: both faces of its wall each side, from the front beam soffit (+1.90) down.
    for x in (-R, -RI, RI, R):
        lines = verticals(v, "concrete", x)
        assert lines and max(max(i["a"][1], i["b"][1]) for i in lines) == pytest.approx(1900)
    # The infill bars to -25, the top bars straight up into the front beam (soffit 1.90, top 3.50).
    b25 = [i for i in v["items"] if i["type"] == "line" and i["layer"] == "bar-25"]
    b32 = [i for i in v["items"] if i["type"] == "line" and i["layer"] == "bar-32"]
    assert min(min(i["a"][1], i["b"][1]) for i in b25) == pytest.approx(-25000)
    assert max(max(i["a"][1], i["b"][1]) for i in b32) == pytest.approx(3170)
    rot = {i["text"] for i in v["items"] if i["type"] == "text" and i.get("rot") == 90}
    assert {"34ø32", "L= 14620", "34ø25", "L= 15000"} <= rot
    words = texts(v)
    assert {"+3.50 CD", "+1.90 CD", "-18.00 CD", "-25.00 CD", "-39.00 CD"} <= set(words)
    assert {"TOP OF TUBE", "BOTTOM OF CONCRETE INFILL", "TOE OF TUBE", "TOE OF SHEET PILES"} <= set(words)
    assert {
        "STEEL TUBE ø1626 x 18 S355",
        "CONCRETE INFILL TO -25.00",
        "WELD E70XX 16 mm FILLET (BARS TO TUBE)",
        "SPIRAL ø10 PITCH 150",
    } <= set(words)
    # The corrosion zones beside it, with their losses and levels.
    assert {
        "SPLASH ZONE 4.5 mm",
        "+1.90 TO -0.50 CD",
        "SUBMERGED ZONE 2.5 mm",
        "SOIL ZONE (STEEL ONLY) 1.75 mm + 1.75 mm INSIDE",
        "-25.00 TO -39.00 CD",
    } <= set(words)
    zone_rects = [i for i in v["items"] if i["type"] == "rect" and i["layer"] == "zones" and "role" not in i]
    assert len(zone_rects) >= 4
    # The sheet piles dashed at mid-way to the next king pile, down to their toe.
    dashes = [
        i for i in verticals(v, "concrete", -1600.0) if max(i["a"][1], i["b"][1]) <= 1900
    ]  # under the beam
    assert len(dashes) > 10 and all(abs(i["a"][1] - i["b"][1]) <= 150.1 for i in dashes)
    assert min(min(i["a"][1], i["b"][1]) for i in dashes) == pytest.approx(-18000)
    assert any("AZ 18-700 SHEET PILES" in w for w in words)
    assert "Note:" not in " ".join(v["caption"])
    assert "SECTION" in to_dxf(d)


def test_the_king_pile_bar_marks_are_2_5_mm_with_their_columns_a_text_apart():
    # Two bar sizes in one cage: their marks stand side by side right of the tube, each its count left of
    # its line and its length right of it, the next a text height clear. All the words at 2.5 mm on paper.
    p = infill(connected=False)
    p["runs"][0]["rows"].append(row(25, 4.15, -11.45, 15.5, 650.0))
    v = elevation(from_cages(cages(p), DrawingSettings()))
    h = 2.5 * v["scale"]
    assert all(t["h"] >= h - 1e-6 for t in flat(v["items"]) if t["type"] == "text")
    turned = {t["text"]: t for t in v["items"] if t["type"] == "text" and t.get("rot") == 90}
    count32, l32, l25 = turned["34ø32"], turned["L= 15600"], turned["L= 15500"]
    count25 = max(
        (t for t in v["items"] if t["type"] == "text" and t["text"] == "34ø25"), key=lambda t: t["at"][1]
    )  # this cage's, not the lower one's

    def across(t: dict) -> tuple[float, float]:  # turned a quarter: the letters left of the point
        return t["at"][0] - t["h"], t["at"][0]

    assert all(t["h"] == pytest.approx(h) for t in (count32, l32, count25, l25))
    assert across(count32)[1] < across(l32)[0] and across(count25)[1] < across(l25)[0]
    assert across(count25)[0] - across(l32)[1] >= h  # the next column a text height clear
    assert count25["at"][1] < l32["at"][1] + 0.8 * h * len(l32["text"])  # and they are side by side


def test_a_long_steel_only_length_is_broken_with_its_true_length():
    v = elevation(from_cages(cages(infill()), DrawingSettings()))
    # -25 to -39: 3 m drawn under the infill, 2 m over the toe, the 9 m between taken out for 1 m of break.
    tube_lines = verticals(v, "concrete", R)
    assert len(tube_lines) == 2
    assert min(min(i["a"][1], i["b"][1]) for i in tube_lines) == pytest.approx((-39 + 9 - 1) * 1000)
    dims = [i for i in v["items"] if i["type"] == "dim"]
    assert {"26900", "14000", "ø 1626"} <= {i["text"] for i in dims}


def test_no_combi_wall_no_elevation():
    plain = {k: val for k, val in infill().items() if k != "tube"}
    assert not [
        v
        for v in from_cages(cages(plain), DrawingSettings())["views"]
        if v["name"] == "Combi Wall - elevation"
    ]
    pile = {**infill(), "part": "pile", "element": "Pile(1)"}
    assert not [
        v
        for v in from_cages(cages(pile), DrawingSettings())["views"]
        if v["name"] == "Combi Wall - elevation"
    ]
    assert drawings("P", {"piles": [], "beams": [], "slabs": []}, DrawingSettings())["views"] == []


def test_values_missing_from_the_results_are_said_not_invented():
    p = infill(
        connected=False,
        toe_m=None,
        toe_from="",
        grade=None,
        zones=[],
        spacing_m=None,
        sheet_piles={"element": "SPW", "section": "AZ 18-700", "top_m": None, "toe_m": None},
    )
    v = elevation(from_cages(cages(p), DrawingSettings()))
    words = texts(v)
    caption = " ".join(v["caption"])
    assert "Note: Tube toe level not in the results" in caption
    assert "Note: Sheet pile toe not in the results" in caption
    assert "Note: Front beam soffit not in the results" in caption
    assert "TUBE TOE: NOT IN THE RESULTS" in words and "TOE OF TUBE" not in words
    assert "TOE OF SHEET PILES" not in words and not any("ZONE" in w for w in words)
    assert "STEEL TUBE ø1626 x 18" in words  # no grade given: none written
    # Up to the pile head with nothing better; broken off 3 m under the infill.
    lines = verticals(v, "concrete", R)
    assert max(max(i["a"][1], i["b"][1]) for i in lines) == pytest.approx(2700)
    assert min(min(i["a"][1], i["b"][1]) for i in lines) == pytest.approx(-28000)


def test_a_very_long_king_pile_is_drawn_at_1_to_100():
    v = elevation(
        from_cages(cages(infill(bottom=-45.0, infill_bottom_m=-45.0, toe_m=-46.0)), DrawingSettings())
    )
    assert v["scale"] == 100


def test_the_export_carries_the_tube_of_a_designed_wall_and_draws_it():
    wall = CombiWallInput(top_level_to_ignore=0.0)
    w = design_combi_wall("Combi Wall", wall, DesignSettings(), combi_sheets().elements()["Combi Wall"])
    spw = {
        "element": "SPW",
        "kind": "sheet_pile_wall",
        "design": {
            "section": "AZ 18-700",
            "properties": {"width": 700.0},
            "top": 0.0,
            "toe": -18.0,
            "left_out_king_piles": 1,
        },
    }
    results = {"combi_walls": [w], "sheet_pile_walls": [spw]}
    (p,) = pile_cages("Berth", results)["piles"]
    t = p["tube"]
    assert (t["diameter_mm"], t["thickness_mm"], t["grade"]) == (1626, 18, "S355")
    assert t["toe_m"] == -34.0 and t["toe_from"] == "results"  # the lowest tube result
    assert t["infill_bottom_m"] == -25.0 and t["top_level_set"]
    assert [z["name"] for z in t["zones"]] == [
        "Splash",
        "Submerged",
        "Submerged & soil",
        "Soil",
        "Soil (steel only)",
    ]
    assert (t["zones"][0]["outside_mm"], t["zones"][-1]["inside_mm"]) == (4.5, 1.75)
    assert t["sheet_piles"] == {
        "element": "SPW",
        "section": "AZ 18-700",
        "width_mm": 700.0,
        "top_m": 0.0,
        "toe_m": -18.0,
    }
    v = elevation(drawings("Berth", results, DrawingSettings()))
    words = texts(v)
    assert {"+0.00 CD", "-25.00 CD", "-34.00 CD", "-18.00 CD", "SPLASH ZONE 4.5 mm"} <= set(words)
    assert v["group"] == "piles"


def test_without_the_office_sheet_the_toe_comes_from_the_tube_profile_and_says_so():
    wall = CombiWallInput(top_level_to_ignore=0.0, tube_check="ec3")
    w = design_combi_wall("Combi Wall", wall, DesignSettings(), combi_sheets().elements()["Combi Wall"])
    (p,) = pile_cages("Berth", {"combi_walls": [w]})["piles"]
    assert p["tube"]["toe_m"] == -34.0 and "0.5 m" in p["tube"]["toe_from"]
    assert p["tube"]["sheet_piles"] is None and p["tube"]["spacing_m"] is None
    v = elevation(from_cages(cages(p), DrawingSettings()))
    assert "Note: Tube toe -34.00 from the tube's results in 0.5 m bands" in v["caption"]
    assert not any("SHEET PILES" in x for x in texts(v))
