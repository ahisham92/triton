"""A section's "Drawings raised by": the structure as issued drawn higher than the Plaxis model, the design
left in the model's levels (small synthetic designs, unrelated numbers)."""

from __future__ import annotations

import copy
import json

import pytest
from test_beams import beam_rows, pile_line, uniform
from test_drawings_combi import cages as combi_file
from test_drawings_combi import infill
from test_drawings_piledata import pile_result, run
from test_dwall import _design as dwall_design

from triton import api, fresh, sheets
from triton import clashes as C
from triton.design import export
from triton.design.export import pile_cages
from triton.design.runner import run_section
from triton.drawings import drawings, from_cages, raised_note
from triton.dxf import to_dxf
from triton.project import (
    BeamInput,
    DesignSettings,
    DrawingSettings,
    PileInput,
    Project,
    Section,
)
from triton.validation import import_sheets

UP = 0.35  # the raise in these tests (m)
PLATE = 1.8  # the beam's Plaxis plate level (its top of concrete)
DEPTH = 1200.0  # the beam's depth (mm)


def _texts(v: dict) -> list[str]:
    out = []
    for i in v["items"]:
        for j in [i] + (i.get("fallback") or []):
            if j["type"] == "text":
                out.append(j["text"])
    return out


@pytest.fixture(scope="module")
def designed():
    """A front beam on a line of piles, designed: the piles meet it at its soffit, with connections."""
    book = import_sheets(
        {
            "Front Beam-PT-B-Apron": beam_rows(uniform(m22=120.0, q23=300.0, m11=250.0), z=PLATE),
            "Front Beam-QP": beam_rows(uniform(m22=80.0, m11=150.0), z=PLATE),
            "Pile(1)-PT-B-Apron": pile_line([0.0, 6.0, 12.0], z_top=PLATE),
            "Pile(1)-QP": pile_line([0.0, 6.0, 12.0], z_top=PLATE),
        }
    )
    section = Section(name="S", elements={"Front Beam": BeamInput(depth=DEPTH), "Pile(1)": PileInput()})
    results = run_section(DesignSettings(), section, book)
    results["run_at"] = "2026-12-30T10:00"
    C.apply_connections(results, section.clashes)
    return section, results


def _pile(**extra) -> dict:
    """A curtailed pile: head +1.50, toe -18.00, runs cut at -4.00, a casing from -6.00 up to the head, a
    joint at the head and a pour break lower down, closer links in its top 1.2 m."""
    runs = [run(1.5, -4.0, 1.2, 11.2), run(-4.0, -18.0, 0.0, 13.9)]
    runs[0]["above_head_m"] = [1.3]
    p = pile_result(runs, head=1.5, toe=-18.0, **extra)
    p["element"] = "Pile(2)"
    p["section"]["casing_m"] = [-6.0, 1.5]
    p["shear"]["zones"] = [
        {"top": 1.5, "bottom": 0.3, "spacing_mm": 100.0, "link": "Ø12 @ 100"},
        {"top": 0.3, "bottom": -18.04, "spacing_mm": 200.0, "link": "Ø12 @ 200"},
    ]
    p["construction_joints"] = [
        {"where": "Level 1.5 m", "level_m": 1.5, "note": "Pile to beam"},
        {"where": "Level -9 m", "level_m": -9.0, "note": "Pour break"},
    ]
    return p


def _combi_results() -> dict:
    """A combi wall's results: its infill (top +1.20 set on the element) and tube, and the sheet piles."""
    p = pile_result([run(1.2, -12.0, 0.0, 13.2)], head=1.2, toe=-12.0)
    p["element"] = "Combi Wall"
    wall = {
        "element": "Combi Wall",
        "infill": p,
        "top_level_set": True,
        "infill_bottom_level": -12.0,
        "positions": [[0.0, 0.0], [0.0, 2.5]],
        "tube": {
            "section": {"diameter_mm": 1420.0, "thickness_mm": 16.0, "grade": "S355"},
            "profile": [{"z": -30.0}, {"z": 1.2}],
            "zones": [
                {"top": None, "bottom": -1.0, "outside_mm": 3.0, "inside_mm": 0.0},
                {"top": -1.0, "bottom": -30.0, "outside_mm": 1.5, "inside_mm": 0.0},
            ],
        },
    }
    spw = {"element": "SPW", "design": {"section": "AZ 12-770", "top": 1.0, "toe": -14.0, "properties": {}}}
    return {"combi_walls": [wall], "sheet_pile_walls": [spw]}


def _slab() -> dict:
    return {
        "element": "Deck",
        "thickness_mm": 600.0,
        "level_m": 1.8,
        "box": {"X": [0.0, 8.0], "Y": [0.0, 12.0]},
        "construction_joints": [
            {"where": "At X 4", "line": "at X", "at_m": 4.0, "height_above_soffit_mm": None}
        ],
        "layers": {"bottom_x": {"cover_mm": 50.0, "basic": {"phi": 16, "spacing_mm": 200}, "zones": []}},
    }


# --- Empty: as before ------------------------------------------------------------------------------------


@pytest.mark.parametrize("empty", [None, 0, 0.0])
def test_an_empty_raise_keeps_the_bar_file_and_the_drawings_as_they_were(designed, empty):
    section, results = designed
    every = {**results, "piles": results["piles"] + [_pile()], **_combi_results()}
    before = pile_cages("P", every, "S", section.clashes)
    assert json.dumps(pile_cages("P", every, "S", section.clashes, raise_m=empty)) == json.dumps(before)
    assert "raised_m" not in before and all("raised_m" not in p for p in before["piles"])
    st = DrawingSettings()
    plain = drawings("P", results, st, "S", clashes=section.clashes)
    same = drawings("P", results, st, "S", clashes=section.clashes, raise_m=empty)
    assert json.dumps(same) == json.dumps(plain) and "raised_m" not in plain
    a = sheets.compose(plain, None, st, "S", [("MHWS", 0.9)])
    b = sheets.compose(same, None, st, "S", [("MHWS", 0.9)])
    assert a == b and a[0]["block"]["notes"] == list(st.sheet_notes)
    plain["sheets"], same["sheets"] = a, b
    assert to_dxf(same) == to_dxf(plain)
    assert not any("LONGER AT THE TOP" in t for v in plain["views"] for t in _texts(v))


# --- The bar file: tops up, toes kept --------------------------------------------------------------------


def test_a_raise_moves_the_tops_and_keeps_the_toes_and_what_the_design_set_lower_down():
    results = {"piles": [_pile()], **_combi_results()}
    kept = copy.deepcopy(results)
    flat, up = pile_cages("P", results), pile_cages("P", results, raise_m=UP)
    assert results == kept  # the results are not changed
    assert up["raised_m"] == UP
    a, b = flat["piles"][0], up["piles"][0]
    assert b["raised_m"] == UP and b["head_level_m"] == pytest.approx(1.5 + UP)
    assert b["toe_level_m"] == a["toe_level_m"] == -18.0
    # The top run runs on up to the raised head: its bars as much longer, their bottoms kept.
    assert b["runs"][0]["top_m"] == pytest.approx(1.5 + UP)
    assert b["runs"][0]["bottom_m"] == a["runs"][0]["bottom_m"] == -4.0
    for ra, rb in zip(a["runs"][0]["rows"], b["runs"][0]["rows"], strict=True):
        assert rb["bar_top_m"] == pytest.approx(ra["bar_top_m"] + UP)
        assert rb["bar_length_m"] == pytest.approx(ra["bar_length_m"] + UP)
        assert rb["bar_bottom_m"] == ra["bar_bottom_m"]
    assert b["runs"][1:] == a["runs"][1:]  # the curtailment below as designed
    # The top link zone (closer links under the head) runs on up; its bottom and the zone below stay.
    (za, za2), (zb, zb2) = a["link_zones"], b["link_zones"]
    assert zb["top_m"] == pytest.approx(1.5 + UP) and zb["bottom_m"] == za["bottom_m"] == 0.3
    assert zb2 == za2
    # The casing's top goes up with the head, its bottom stays; the joint at the head moves, the pour
    # break lower down does not.
    assert b["casing"]["top_m"] == pytest.approx(1.5 + UP) and b["casing"]["bottom_m"] == -6.0
    assert b["casing"]["raised"] and "raised" not in a["casing"]
    assert [j["level_m"] for j in b["construction_joints"]] == [pytest.approx(1.5 + UP), -9.0]
    # The combi wall: the infill's top and the sheet piles' top up; toes, infill bottom and corrosion
    # zones as designed.
    ia, ib = flat["piles"][1], up["piles"][1]
    assert ib["head_level_m"] == pytest.approx(1.2 + UP) and ib["toe_level_m"] == -12.0
    ta, tb = ia["tube"], ib["tube"]
    assert tb["sheet_piles"]["top_m"] == pytest.approx(1.0 + UP)
    assert tb["sheet_piles"]["toe_m"] == ta["sheet_piles"]["toe_m"] == -14.0
    assert tb["zones"] == ta["zones"] and tb["toe_m"] == ta["toe_m"] == -30.0
    assert tb["infill_bottom_m"] == ta["infill_bottom_m"] == -12.0


def _elevation(data: dict, name: str) -> tuple[list[str], str]:
    """The words drawn on a pile's elevation and its caption (one string), from a bar file."""
    v = next(v for v in from_cages(data, DrawingSettings())["views"] if v["name"] == f"{name} - elevation")
    return _texts(v), " ".join(v["caption"])


def test_a_casing_up_to_the_head_runs_on_up_with_it():
    words, caption = _elevation(pile_cages("P", {"piles": [_pile()]}, raise_m=UP), "Pile(2)")
    assert "Permanent steel casing from -6.00 to +1.85" in caption
    assert "the top cage, its links and the casing top run up to the raised head" in caption
    assert "+1.85 CD" in words


def test_a_casing_that_stops_below_the_head_stays_where_the_design_set_it():
    p = _pile()
    p["section"]["casing_m"] = [-6.0, -0.5]  # Casing.top_level below the head: an absolute level
    data = pile_cages("P", {"piles": [p]}, raise_m=UP)
    (b,) = data["piles"]
    assert b["head_level_m"] == pytest.approx(1.5 + UP)
    assert b["casing"]["top_m"] == -0.5 and b["casing"]["bottom_m"] == -6.0 and "raised" not in b["casing"]
    words, caption = _elevation(data, "Pile(2)")
    assert "Permanent steel casing from -6.00 to -0.50" in caption
    assert "CHECK: drawn 350 longer at its top than analysed" in caption
    assert "the top cage and its links run up to the raised head" in caption
    assert "casing top" not in caption
    assert "-0.50 CD" in words and "-0.15 CD" not in words


def test_a_diaphragm_wall_goes_up_at_its_top_and_keeps_its_toe_and_lower_zones():
    res = {"diaphragm_walls": [{"element": "D-Wall", "design": dwall_design()}]}
    flat, up = pile_cages("P", res, "S"), pile_cages("P", res, "S", raise_m=UP)
    (wa,), (wb,) = flat["diaphragm_walls"], up["diaphragm_walls"]
    assert len(wa["zones"]) > 1 and "raised_m" not in wa
    assert wb["raised_m"] == UP and wb["top_level_m"] == pytest.approx(wa["top_level_m"] + UP)
    assert wb["toe_level_m"] == wa["toe_level_m"]
    (za, *lower_a), (zb, *lower_b) = wa["zones"], wb["zones"]
    assert zb["top_m"] == pytest.approx(za["top_m"] + UP) and zb["bottom_m"] == za["bottom_m"]
    assert lower_b == lower_a
    st = DrawingSettings()
    plain, data = from_cages(flat, st), from_cages(up, st)
    assert "raised_walls" not in plain and data["raised_walls"]
    views = {v["name"]: v for v in data["views"]}
    sec = views["D-Wall - section"]
    top = f"{wa['top_level_m'] + UP:+.2f}"
    assert top in _texts(sec) and f"{wa['toe_level_m']:+.2f}" in _texts(sec)
    assert "CHECK: DRAWN 350 LONGER AT THE TOP THAN ANALYSED - SEE NOTE BELOW" in _texts(sec)
    caption = " ".join(sec["caption"])
    assert f"top {top} m" in caption and "CHECK: drawn 350 longer at its top than analysed" in caption
    assert "not covered by the design" in caption
    assert " ".join(views["D-Wall - zone 1 plan"]["caption"]).startswith(f"Zone 1, {top} to ")
    before = next(v for v in plain["views"] if v["name"] == "D-Wall - section")
    assert not any("LONGER AT THE TOP" in t for t in _texts(before) + before["caption"])
    for v in data["views"]:  # every word 2.5 mm on paper or more
        hs = [it["h"] for it in v["items"] if it["type"] == "text"]
        assert min(hs) >= 2.5 * v["scale"] - 1e-6, v["name"]
    # The sheets' note names them.
    (first, *_) = sheets.compose(data, None, st, "S")
    assert first["block"]["notes"][-1] == raised_note(UP, walls=True)
    assert "SHEET PILES AND DIAPHRAGM WALLS ARE DRAWN +0.35 ABOVE" in raised_note(UP, walls=True)
    assert "DIAPHRAGM" not in raised_note(UP)


def test_the_layout_plan_gives_a_top_set_on_an_element_in_the_model_and_as_drawn(designed):
    section, results = designed
    flat = pile_cages("P", results, "S", section.clashes)
    flat["beams"][0]["top_level_m"] = 2.05  # as if set on the element (its top of concrete)
    up = copy.deepcopy(flat)
    export._raised(up, UP)

    def notes(data: dict) -> str:
        plan = next(
            v for v in from_cages(data, DrawingSettings())["views"] if v["name"] == "Pile layout plan"
        )
        return " ".join(" ".join(_texts(plan)).split())

    assert "TOP OF CONCRETE SET ON THE ELEMENT: FRONT BEAM +2.05." in notes(flat)
    raised = notes(up)
    assert "TOP OF CONCRETE SET ON THE ELEMENT: FRONT BEAM +2.05 IN THE MODEL, DRAWN +2.40." in raised
    assert "HIGHER" not in raised


def test_the_deck_and_the_beams_go_up_whole(designed):
    section, results = designed
    every = {**results, "slabs": [_slab()]}
    flat = pile_cages("P", every, "S", section.clashes)
    up = pile_cages("P", every, "S", section.clashes, raise_m=UP)
    (ba,), (bb,) = flat["beams"], up["beams"]
    for key in ("level_m", "top_m"):
        assert bb[key] == pytest.approx(ba[key] + UP)
    assert "top_level_m" not in bb  # only when it is set on the element, as before
    (da,), (db,) = flat["slabs"], up["slabs"]
    assert db["level_m"] == pytest.approx(1.8 + UP) and db["top_m"] == pytest.approx(da["top_m"] + UP)
    assert db["construction_joints"] == da["construction_joints"]  # a line in plan: no level


def test_the_connections_follow_the_raised_element_over_the_head(designed):
    section, results = designed
    kept = copy.deepcopy(results)
    flat = pile_cages("P", results, "S", section.clashes)
    up = pile_cages("P", results, "S", section.clashes, raise_m=UP)
    assert results == kept  # the connections kept with the design are not changed
    (pa,), (pb,) = flat["piles"], up["piles"]
    pairs = [
        (qa["connection"], qb["connection"]) for qa, qb in zip(pa["positions"], pb["positions"], strict=True)
    ]
    assert pairs
    for ca, cb in pairs:
        assert cb["host_top_m"] == pytest.approx(ca["host_top_m"] + UP)
        assert cb["host_soffit_m"] == pytest.approx(ca["host_soffit_m"] + UP)
        for ra, rb in zip(ca["rows"], cb["rows"], strict=True):
            for key in ("bar_top_m", "anchor_top_m", "bar_length_m"):
                assert rb[key] == pytest.approx(ra[key] + UP)
            for key in ("up_m", "leg_m", "short_m", "cut_m"):  # where the bars end, as the model has it
                assert rb[key] == ra[key]
    for ga, gb in zip(pa["connections"], pb["connections"], strict=True):
        assert [r["bar_length_m"] for r in gb["rows"]] == pytest.approx(
            [r["bar_length_m"] + UP for r in ga["rows"]]
        )


# --- The drawings and the sheets -------------------------------------------------------------------------


def test_the_drawings_show_the_raised_levels_with_their_notes(designed):
    section, results = designed
    st = DrawingSettings()
    plain = {v["name"]: v for v in drawings("P", results, st, "S", clashes=section.clashes)["views"]}
    data = drawings("P", results, st, "S", clashes=section.clashes, raise_m=UP)
    assert data["raised_m"] == UP
    views = {v["name"]: v for v in data["views"]}
    top, soffit = PLATE + UP, PLATE - DEPTH / 1000 + UP
    assert {f"{top:+.2f}", f"{soffit:+.2f}"} <= set(_texts(views["Front Beam - section"]))
    assert f"{PLATE:+.2f}" not in _texts(views["Front Beam - section"])
    pile = views["Pile(1) - elevation"]
    words = _texts(pile)
    toe = next(t for t in _texts(plain["Pile(1) - elevation"]) if t.endswith(" CD") and t.startswith("-"))
    assert toe in words  # the toe where it was
    assert f"{soffit:+.2f} CD" in words  # the head at the raised soffit
    assert "CHECK: DRAWN 350 LONGER AT THE TOP THAN ANALYSED - SEE NOTE BELOW" in words
    caption = " ".join(pile["caption"])
    assert "CHECK: drawn 350 longer at its top than analysed" in caption
    assert "not covered by the design" in caption
    plan = views["Pile layout plan"]
    assert any("levels (m) as issued, +0.35 above the model's" in c for c in plan["caption"])
    # The sheets' note, once, upper case, only when raised.
    (first, *_) = sheets.compose(data, None, st, "S", [("MHWS", 0.9)])
    notes = first["block"]["notes"]
    assert notes[-1] == raised_note(UP) and notes[-1] == notes[-1].upper()
    assert sum("ANALYSIS MODEL" in n for n in notes) == 1
    assert "DRAWN +0.35 ABOVE" in notes[-1] and "TOES, THE TIDE LEVELS" in notes[-1]
    assert first["block"]["legend"] == [["MHWS", 0.9]]  # the tidal levels as they are


def test_a_pile_drawn_past_the_stock_bar_says_so():
    p = pile_result([run(1.5, -10.0, 0.0, 11.8)], head=1.5, toe=-10.0)  # 11.72 m: the cover off at the toe
    data = pile_cages("P", {"piles": [p]}, raise_m=0.5)
    (el,) = [v for v in from_cages(data, DrawingSettings())["views"] if v["name"] == "Pile(1) - elevation"]
    caption = " ".join(el["caption"])
    assert "L= 12220, are then longer than the 12 m stock bar" in caption
    data = pile_cages("P", {"piles": [p]}, raise_m=0.1)  # 11.82 m: still one stock bar
    (el,) = [v for v in from_cages(data, DrawingSettings())["views"] if v["name"] == "Pile(1) - elevation"]
    assert "stock bar" not in " ".join(el["caption"])


def test_the_king_pile_note_asks_for_the_model_level():
    data = combi_file(infill(top_level_set=False))  # designed up into the beam: its top level to set
    plain = from_cages(copy.deepcopy(data), DrawingSettings())
    export._raised(data, UP)
    up = from_cages(data, DrawingSettings())
    el = next(v for v in up["views"] if v["name"] == "Combi Wall - elevation")
    words = _texts(el)
    assert "ENTER +1.90 (MODEL LEVEL) ON THE COMBI WALL ELEMENT" in words  # the soffit in the model
    assert f"{1.9 + UP:+.2f} CD" in words  # drawn raised
    assert "CHECK: DRAWN 350 LONGER AT THE TOP THAN ANALYSED - SEE NOTE BELOW" in words
    caption = " ".join(el["caption"])
    assert "enter +1.90 (the soffit in the model, drawn at +2.25)" in caption
    assert "the tube, the infill's top cage and its spiral run up to the raised top" in caption
    assert "-39.00 CD" in words and "TOE OF SHEET PILES" in " ".join(words)  # the toes kept
    before = next(v for v in plain["views"] if v["name"] == "Combi Wall - elevation")
    assert "ENTER +1.90 ON THE COMBI WALL ELEMENT" in _texts(before)


# --- Never a design input --------------------------------------------------------------------------------


def _project() -> Project:
    return Project.model_validate(
        {
            "id": "a1b2c3d4e5f6",
            "info": {"name": "Q"},
            "sections": [
                {
                    "id": "5e1c7a02",
                    "name": "S",
                    "elements": {
                        "Front Beam": {"kind": "front_beam", "depth": 1500},
                        "Pile(1)": {"kind": "pile", "diameter": 1000},
                    },
                }
            ],
        }
    )


@pytest.mark.parametrize("value", [0.0, 0.3, 1.25, 5.0])
def test_the_raise_never_puts_a_design_out_of_date(value, tmp_path, monkeypatch):
    monkeypatch.setenv("TRITON_DATA_DIR", str(tmp_path))
    p = _project()
    s = p.sections[0]
    before, model, kept = fresh.fingerprint(p, s, None), api._model(p), api._view_parts(p, s)
    s.drawings_raise = value
    assert fresh.fingerprint(p, s, None) == before
    assert api._model(p) == model  # open to edit while the section is locked
    assert api._view_parts(p, s) == kept  # the tabs' kept data (Clashes, geometry...) still good
    assert Section.model_validate(s.model_dump()).drawings_raise == value


def test_the_raise_is_in_metres_and_not_below_the_model():
    with pytest.raises(ValueError):
        Section(drawings_raise=300)  # mm by mistake
    with pytest.raises(ValueError):
        Section(drawings_raise=-0.3)
    assert Section().drawings_raise is None


def test_the_api_draws_a_locked_section_raised(tmp_path, monkeypatch):
    from conftest import pile_sheet
    from fastapi.testclient import TestClient
    from test_design import xlsx_bytes

    monkeypatch.setenv("TRITON_DATA_DIR", str(tmp_path))
    client = TestClient(api.app)
    p = client.post("/api/projects", json={"info": {"name": "Q"}, "element_names": ["Pile(1)"]}).json()
    url = f"/api/projects/{p['id']}/sections/{p['sections'][0]['id']}"
    data = xlsx_bytes({"Pile(1)-PT-B-Apron": pile_sheet(), "Pile(1)-QP": pile_sheet()})
    client.post(f"{url}/workbook", files={"file": ("s.xlsx", data)})
    client.post(f"{url}/design")
    flat = client.get(f"{url}/design/cages.json").json()
    project = client.get(f"/api/projects/{p['id']}").json()
    assert project["sections"][0]["locked"]
    project["sections"][0]["drawings_raise"] = UP
    r = client.put(f"/api/projects/{p['id']}", json=project)
    assert r.status_code == 200, r.text  # a locked section takes it
    status = client.get(f"{url}/design").json()
    assert not status["stale"] and not status["changed"]
    up = client.get(f"{url}/design/cages.json").json()
    assert up["raised_m"] == UP
    assert up["piles"][0]["head_level_m"] == pytest.approx(flat["piles"][0]["head_level_m"] + UP)
    assert up["piles"][0]["toe_level_m"] == flat["piles"][0]["toe_level_m"]
    crm = client.get(f"{url}/design/drawings.crm").json()
    assert crm["raised_m"] == UP
    assert all(raised_note(UP) in s["block"]["notes"] for s in crm["sheets"])
    # Picked elements too (drawn from the whole section, and their sheets as the whole set has them).
    picked = client.get(f"{url}/design/drawings.crm?elements=Pile(1)").json()
    assert picked["raised_m"] == UP and picked["sheets"]
    assert all(raised_note(UP) in s["block"]["notes"] for s in picked["sheets"])
    one = client.get(f"{url}/design/cages.json?elements=Pile(1)").json()
    assert one["raised_m"] == UP and one["piles"][0]["head_level_m"] == up["piles"][0]["head_level_m"]
    assert client.get(f"{url}/design/drawings.pdf").status_code == 200
    assert client.get(f"{url}/design/drawings.dxf").status_code == 200
