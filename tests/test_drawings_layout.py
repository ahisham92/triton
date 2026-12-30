"""The pile layout plan and the beam elevations (synthetic sections built on the sample cage file)."""

from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path

from triton.drawings import from_cages, plan_pt
from triton.dxf import to_dxf
from triton.project import DrawingSettings

SAMPLE = json.loads((Path(__file__).parent / "data" / "sample_cages.json").read_text("utf-8"))
MARK = re.compile(r"^(P\d+|KP)-\d{2}\*?$")


def section() -> dict:
    """A berth: two rows of piles, a combi wall's king piles under the front beam (33.6 m long), a rear
    beam (12 m) on the second row of piles, the deck between."""
    data = copy.deepcopy(SAMPLE)
    p1 = data["piles"][0]
    p1["positions"] = [{"x": -7.5, "y": y} for y in (-12.6, -8.4, -4.2, 0.0, 4.2, 8.4, 12.6)]
    p2 = copy.deepcopy(p1)
    p2["element"] = "Pile(2)"
    p2["positions"] = [{"x": -15.0, "y": y} for y in (-12.6, -8.4, -4.2, 0.0, 4.2, 8.4, 12.6)]
    kp = copy.deepcopy(p1)
    kp.update(element="Combi Wall", part="infill", diameter_mm=1590.0, head_level_m=2.7, toe_level_m=-25.0)
    kp["positions"] = [{"x": 0.0, "y": -12.8 + 3.2 * i} for i in range(9)]
    data["piles"] = [p1, p2, kp]
    rear = copy.deepcopy(data["beams"][0])
    rear.update(element="Rear Beam", kind="rear_beam", centre_m=-15.0, start_m=-6.0, end_m=6.0)
    data["beams"].append(rear)
    data["slabs"][0]["box_m"] = {"X": [-16.0, -1.0], "Y": [-16.8, 16.8]}
    return data


def views(data: dict | None = None) -> dict[str, dict]:
    return {v["name"]: v for v in from_cages(data or section(), DrawingSettings())["views"]}


def texts(v: dict) -> list[dict]:
    return [i for i in v["items"] if i["type"] == "text"]


def flat(items: list[dict]) -> list[dict]:
    out = []
    for i in items:
        out += flat(i["fallback"]) if "fallback" in i else [i]
    return out


def test_layout_plan_has_every_pile_with_its_mark():
    data = section()
    v = views(data)["Pile layout plan"]
    assert v["group"] == "layout" and v["scale"] == 200 and v["title"].endswith("pile layout plan")
    circles = [i for i in v["items"] if i["type"] == "circle" and i["layer"] == "concrete"]
    assert not any(i["layer"] == "hidden" for i in v["items"])  # no pile outside the deck and beams
    marks = [t for t in texts(v) if MARK.match(t["text"])]
    near: list[str] = []
    for p in data["piles"]:
        for q in p["positions"]:
            c = list(plan_pt(q["x"] * 1000, q["y"] * 1000))
            at = [i for i in circles if math.dist(i["c"], c) < 1.0]
            assert len(at) == 1 and at[0]["r"] == p["diameter_mm"] / 2
            mine = min(marks, key=lambda t: math.dist(t["at"], c))  # its mark, next to it
            assert math.dist(mine["at"], c) < 3500
            near.append(mine["text"])
    assert len(near) == len(set(near)) == 23  # one mark each, none twice
    assert {m for m in near if m.startswith("KP")} == {f"KP-{i:02d}" for i in range(1, 10)}
    assert {"P1-01", "P1-07", "P2-01", "P2-07"} <= set(near)
    # Numbered along the berth: P1-01 is the pile with the smallest Y.
    p101 = next(t for t in marks if t["text"] == "P1-01" and t["at"][0] < 0)
    assert p101["at"][0] < next(t for t in marks if t["text"] == "P1-02" and t["at"][0] < 0)["at"][0]


def test_layout_plan_orientation_berth_left_to_right_sea_at_the_bottom():
    data = section()
    v = views(data)["Pile layout plan"]
    circles = {tuple(i["c"]): i for i in v["items"] if i["type"] == "circle" and i["layer"] == "concrete"}
    king = plan_pt(0.0, 0.0)  # at the sea (largest X)
    back = plan_pt(-15000.0, 0.0)
    assert tuple(round(c, 1) for c in king) in circles and tuple(round(c, 1) for c in back) in circles
    assert king[1] < back[1]  # the pile with the larger X is lower on the sheet
    assert plan_pt(-7500.0, 12600.0)[0] > plan_pt(-7500.0, -12600.0)[0]  # Y to the right
    sea = next(t for t in texts(v) if t["text"] == "SEA")
    assert sea["at"][1] < king[1]
    assert any(t["text"] == "X (TO THE SEA)" for t in texts(v))
    assert any(t["text"] == "Y (ALONG THE BERTH)" for t in texts(v))


def test_layout_plan_grid_dimensions_and_tables():
    d = from_cages(section(), DrawingSettings())
    v = next(x for x in d["views"] if x["name"] == "Pile layout plan")
    grid = [i for i in v["items"] if i["layer"] == "grid"]
    assert grid and d["layers"]["grid"]["cad_layer"] == "TRITON-GRID"
    assert d["layers"]["grid"]["revit_line_pattern"].startswith("Center")
    assert "TRITON-GRID" in to_dxf(d)
    words = [t["text"] for t in texts(v)]
    # One chain line per grid line (the layer draws the pattern), the bubbles solid on the dimensions.
    assert len(grid) == 3 + 7 and all(i["type"] == "line" for i in grid)
    bubbles = [i for i in v["items"] if i["type"] == "circle" and i["layer"] == "dims"]
    assert len(bubbles) == 3 + 7
    # Rows lettered from the sea (A at the king piles), columns numbered along the berth.
    label = {t["text"]: t for t in texts(v) if t["text"] in {"A", "B", "C", "1", "7"}}
    assert label["A"]["at"][1] < label["B"]["at"][1] < label["C"]["at"][1]
    assert label["1"]["at"][0] < label["7"]["at"][0]
    dims = [i["text"] for i in v["items"] if i["type"] == "dim"]
    assert dims.count("7500") == 2 and dims.count("4200") == 6 and dims.count("3200") == 8
    assert "25200" in dims  # the columns overall
    # The tables beside the plan, not over it.
    assert {"PILE TYPES", "SETTING OUT", "TYPE", "TOE (m)", "CAGE", "X (m)", "Y (m)"} <= set(words)
    assert {"COMBI WALL (KING PILES)", "PILE(1) SHEET", "COMBI WALL INFILL SHEET", "ø1590", "-25.00"} <= set(
        words
    )
    assert {"-12.800", "+12.600", "-15.000", "+2.70"} <= set(words)
    # The setting-out's axes on the sheet: each grid line's coordinate at its bubble, and a note.
    assert {"X = +0.000", "X = -7.500", "X = -15.000", "Y = -12.600", "Y = +12.600"} <= set(words)
    assert "NOTES" in words and "AS WRITTEN AT THE GRID" in " ".join(w.strip() for w in words)
    title = next(t for t in texts(v) if t["text"] == "PILE TYPES")
    plan_right = max(
        i["c"][0] + i["r"] for i in v["items"] if i["type"] == "circle" and i["layer"] == "concrete"
    )
    assert title["at"][0] > plan_right
    for t in texts(v):
        assert t["h"] >= 2.5 * v["scale"]  # readable: 2.5 mm on paper or more
    assert {"FRONT BEAM", "REAR BEAM", "DECK", "COMBI WALL"} <= set(words)


def test_layout_plan_small_section_and_none_for_a_wall_alone():
    data = section()
    data["piles"] = data["piles"][:1]
    data["piles"][0]["positions"] = [{"x": -7.5, "y": y} for y in (-4.2, 0.0, 4.2)]
    data["beams"] = []
    data["slabs"][0]["box_m"] = {"X": [-12.0, -1.0], "Y": [-8.0, 8.0]}
    assert views(data)["Pile layout plan"]["scale"] == 100
    wall = section()
    wall["piles"] = wall["piles"][2:]
    wall["beams"], wall["slabs"] = [], []
    assert "Pile layout plan" not in views(wall)
    # Picking elements leaves the plan out.
    assert "Pile layout plan" not in {
        v["name"] for v in from_cages(section(), DrawingSettings(), "Front Beam")["views"]
    }


def test_beam_elevations_for_each_beam_in_parts_past_30_m():
    vs = views()
    names = list(vs)
    assert names.index("Front Beam - elevation part 1") < names.index("Front Beam - section")
    one, two = vs["Front Beam - elevation part 1"], vs["Front Beam - elevation part 2"]
    rear = vs["Rear Beam - elevation"]
    for v in (one, two, rear, vs["Front Beam - section"], vs["Rear Beam - section"]):
        assert v["group"] == "beams"
    assert (one["stack"], two["stack"], vs["Front Beam - section"]["stack"]) == (False, True, True)
    assert one["scale"] == two["scale"] == rear["scale"] == 50
    w1 = [t["text"] for t in texts(one)]
    w2 = [t["text"] for t in texts(two)]
    assert "FRONT BEAM - ELEVATION (PART 1/2)" in w1 and "FRONT BEAM - ELEVATION (PART 2/2)" in w2
    assert "MATCH LINE - SEE PART 2/2" in w1 and "MATCH LINE - SEE PART 1/2" in w2
    assert "REAR BEAM - ELEVATION" in [t["text"] for t in texts(rear)]
    # The parts meet at the match line, moved off the king pile at the middle (16800) to the middle of the
    # gap before it.
    assert [i["text"] for i in one["items"] if i["type"] == "dim"][-1] == "15200 (OF 33600)"
    assert [i["text"] for i in two["items"] if i["type"] == "dim"][-1] == "18400 (OF 33600)"
    # Leaders as the office writes them (the laps under), the levels and the section mark A (on the first
    # part only).
    assert {
        "19ø25 (TOP)",
        "48ø25 (BOTTOM, 2 LAYERS)",
        "2 x 11ø32 (SIDES)",
        "LINKS ø16 @175 (5 LEGS)",
        "THROUGHOUT",
        "LAPS 1125",
        "LAPS 1440",
        "+3.50",
        "+1.90",
    } <= set(w1)
    assert w1.count("A") == 2 and "A" not in w2
    assert "FRONT BEAM - SECTION A-A" in [t["text"] for t in texts(vs["Front Beam - section"])]


def _bar_runs(v: dict, layer: str) -> list[tuple[float, float, float]]:
    """Horizontal lines on a bar layer: (from, to, level)."""
    return [
        (min(i["a"][0], i["b"][0]), max(i["a"][0], i["b"][0]), i["a"][1])
        for i in v["items"]
        if i["type"] == "line" and i["layer"] == layer and abs(i["a"][1] - i["b"][1]) < 0.5
    ]


def test_laps_where_the_beam_is_longer_than_the_stock_bar():
    vs = views()
    runs = _bar_runs(vs["Front Beam - elevation part 1"], "bar-25") + _bar_runs(
        vs["Front Beam - elevation part 2"], "bar-25"
    )
    laps = [(a, b) for a, b, _ in runs if abs(b - a - 1125) < 0.5]  # 45 x 25
    ends = {round(b) for _, b in laps}
    # Staggered: half the bars lap past a 12 m bar, the other half past a 6 m one (both from 50 mm in).
    assert {12050, 6050} <= ends and len(ends) >= 4
    assert "staggered" in " ".join(vs["Front Beam - elevation part 1"]["caption"])
    # The rear beam (12 m) has one bar a layer, no lap.
    rear = vs["Rear Beam - elevation"]
    assert {round(b - a) for a, b, _ in _bar_runs(rear, "bar-25")} == {11900}
    assert not any("LAPS" in t["text"] for t in texts(rear))


def test_piles_under_the_beam_drawn_as_stubs_with_their_marks():
    vs = views()
    front = [t["text"] for n in ("part 1", "part 2") for t in texts(vs[f"Front Beam - elevation {n}"])]
    assert {f"KP-{i:02d}" for i in range(1, 10)} <= set(front)
    assert not any(t.startswith("P1-") or t.startswith("P2-") for t in front)
    rear = vs["Rear Beam - elevation"]
    assert {t["text"] for t in texts(rear) if MARK.match(t["text"])} == {"P2-03", "P2-04", "P2-05"}
    # Each stub: its two sides under the soffit at the pile's place along the beam.
    soffit = -SAMPLE["beams"][0]["depth_mm"] / 2
    sides = {
        round(i["a"][0])
        for i in rear["items"]
        if i["type"] == "line"
        and i["layer"] == "concrete"
        and i["a"][0] == i["b"][0]
        and i["a"][1] == soffit
        and i["b"][1] < soffit
    }
    for y in (-4.2, 0.0, 4.2):
        u = (y + 6.0) * 1000
        assert {round(u - 600), round(u + 600)} <= sides
    # Distances between the piles along the beam under the marks.
    assert [i["text"] for i in rear["items"] if i["type"] == "dim"][:4] == ["1800", "4200", "4200", "1800"]


def test_construction_joints_on_the_elevation():
    data = section()
    data["beams"][1]["construction_joints"] = [
        {"where": "at Y = 2 m", "at_m": 2.0, "additional": []},
        {"where": "level +2.30", "height_above_soffit_mm": 400.0, "additional": [{"label": "4ø16"}]},
    ]
    v = views(data)["Rear Beam - elevation"]
    assert [t["text"] for t in texts(v)].count("C.J.") == 2
    assert any("Construction joint, level +2.30: 4ø16" in c for c in v["caption"])
    stop = [
        i
        for i in v["items"]
        if i["type"] == "line" and i["layer"] == "zones" and i["a"][0] == i["b"][0] == 8000
    ]
    assert stop


def test_beam_section_office_style_and_the_link_family():
    v = views()["Front Beam - section"]
    words = {t["text"] for t in texts(v)}
    assert {
        "FRONT BEAM - SECTION A-A",
        "SCALE: 1 : 25",
        "COVER 50",
        "+3.50",
        "TOP OF BEAM",
        "SOFFIT",
    } <= words
    assert {
        "19ø25 (TOP)",
        "48ø25 (BOTTOM, 2 LAYERS)",
        "2 x 11ø32 (SIDES)",
        "LINKS ø16 @175 (5 LEGS)",
    } <= words
    fams = [i for i in v["items"] if i["type"] == "family"]
    assert len(fams) == 2 and all(f["family"] == "DET_Rebar_51_Dar 1: Rebar_51" for f in fams)
    assert fams[0]["expect_mm"] == [1900.0, 1500.0]
    # The labels stand clear of the concrete, to its right.
    w = SAMPLE["beams"][0]["width_mm"]
    for t in texts(v):
        if t["text"].endswith(("(TOP)", "LAYERS)", "(SIDES)", "LEGS)")):
            assert t["at"][0] > w / 2
    assert all(i["layer"] != "grid" for i in flat(v["items"]))


def test_rooms_on_the_elevation_and_the_section_mark_clear_of_them():
    data = section()
    rear = data["beams"][1]
    rear["rooms"] = [
        {
            "name": "Room 1",
            "start_m": -2.0,
            "end_m": 2.0,
            "void_mm": [-500.0, 500.0, -500.0, 800.0],
            "bars": [],
        }
    ]
    vs = views(data)
    v = vs["Rear Beam - elevation"]
    assert "ROOM 1" in [t["text"] for t in texts(v)]
    a = [t for t in texts(v) if t["text"] == "A"]
    assert a and all(not 4000 <= t["at"][0] <= 8000 for t in a)  # room from 4 to 8 m along the beam
    assert vs["Rear Beam - Room 1"]["group"] == "beams" and vs["Rear Beam - Room 1"]["scale"] == 25


def _boxes(v: dict) -> list[tuple[float, float, float, float, str]]:
    """The text items' boxes (as box() counts them), frame, title and caption left out."""
    out = []
    for t in texts(v):
        if t.get("role"):
            continue
        w, h = 0.8 * t["h"] * len(t["text"]), t["h"]
        x, y = t["at"]
        out.append((x - h, y, x, y + w, t["text"]) if t.get("rot") == 90 else (x, y, x + w, y + h, t["text"]))
    return out


def _clashes(v: dict) -> list[tuple[str, str]]:
    b = _boxes(v)
    tol = 0.1 * v["scale"]
    return [
        (p[4], q[4])
        for i, p in enumerate(b)
        for q in b[i + 1 :]
        if min(p[2], q[2]) - max(p[0], q[0]) > tol and min(p[3], q[3]) - max(p[1], q[1]) > tol
    ]


def test_picked_elements_keep_the_section_around_them():
    """Picking a beam: its elevation still shows the piles under it (from the whole section); the
    section's layout plan is left out of a pick."""
    d = from_cages(section(), DrawingSettings(), ["Front Beam"])
    names = [v["name"] for v in d["views"]]
    assert "Pile layout plan" not in names and names[0] == "Front Beam - elevation part 1"
    marks = {t["text"] for v in d["views"] for t in texts(v) if MARK.match(t["text"])}
    assert marks == {f"KP-{i:02d}" for i in range(1, 10)}
    assert {v["element"] for v in from_cages(section(), DrawingSettings(), ["Pile(2)"])["views"]} == {
        "Pile(2)"
    }


def test_the_drawings_route_draws_a_pick_from_the_whole_section(tmp_path, monkeypatch):
    from conftest import pile_sheet
    from fastapi.testclient import TestClient
    from test_design import xlsx_bytes

    from triton import drawings
    from triton.api import app

    monkeypatch.setenv("TRITON_DATA_DIR", str(tmp_path))
    client = TestClient(app)
    names = ["Pile(1)", "Pile(2)"]
    p = client.post("/api/projects", json={"info": {"name": "Berth 1"}, "element_names": names}).json()
    url = f"/api/projects/{p['id']}/sections/{p['sections'][0]['id']}"
    sheets = {f"{n}-{c}": pile_sheet() for n in names for c in ("PT-B-Apron", "QP")}
    client.post(f"{url}/workbook", files={"file": ("s.xlsx", xlsx_bytes(sheets))})
    assert client.post(f"{url}/design").status_code == 200
    seen = []
    real = drawings.drawings

    def spy(project_name, results, settings, section="", element=None, **kw):
        seen.append(({x["element"] for x in results["piles"]}, element))
        return real(project_name, results, settings, section, element, **kw)

    monkeypatch.setattr(drawings, "drawings", spy)
    views = client.get(f"{url}/design/drawings.json", params={"elements": "Pile(2)"}).json()["views"]
    assert {v["element"] for v in views} == {"Pile(2)"}
    # (The sheets also build the whole set once, to number the picked sheets as the whole set has them.)
    assert ({"Pile(1)", "Pile(2)"}, ["Pile(2)"]) in seen
    every = client.get(f"{url}/design/drawings.json").json()["views"]
    assert seen[-1][1] is None and every[0]["name"] == "Pile layout plan"


def test_beam_elevations_fit_the_office_a1_sheet():
    """Each part of an elevation fits the A1 sheet's drawing area (about 560 mm on paper): a 29.6 m beam
    in two parts, a 60 m one in more."""
    for length, parts in ((29.6, 2), (60.0, 3)):
        data = section()
        data["beams"][0].update(start_m=-length / 2, end_m=length / 2)
        vs = [
            v for v in from_cages(data, DrawingSettings())["views"] if v["name"].startswith("Front Beam - el")
        ]
        assert len(vs) >= parts
        for v in vs:
            x0, _, x1, _ = v["box"]
            assert (x1 - x0) / v["scale"] <= 560
            assert not _clashes(v)
        # The match lines clear of the king piles (3.2 m apart: 1.6 m from each at best).
        kings = [(y + length / 2) * 1000 for y in [-12.8 + 3.2 * i for i in range(9)]]
        for v in vs[:-1]:
            end = max(i["a"][0] for i in v["items"] if i["type"] == "line" and i["layer"] == "grid")
            assert min(abs(end - u) for u in kings) >= 1000


def test_single_lines_for_grid_match_and_hidden_lines():
    d = from_cages(section(), DrawingSettings())
    vs = {v["name"]: v for v in d["views"]}
    one = vs["Front Beam - elevation part 1"]
    assert [i["type"] for i in one["items"] if i["layer"] == "grid"] == ["line"]  # the match line
    # The king piles' heads in the beam: hidden, three lines each (two sides and the head).
    kings = {t["text"] for t in texts(one) if t["text"].startswith("KP-")}
    hidden = [i for i in one["items"] if i["layer"] == "hidden"]
    assert len(hidden) == 3 * len(kings) and all(i["type"] == "line" for i in hidden)
    assert d["layers"]["hidden"] == {
        "cad_layer": "TRITON-HIDDEN",
        "revit_line_style": "TRITON-HIDDEN",
        "revit_line_pattern": "Hidden|Dash|Dashed",
    }


def test_skewed_piles_get_no_grid_lines_and_names_keep_clear():
    data = section()
    arm = copy.deepcopy(data["piles"][0])
    arm["element"] = "Pile(5)"  # a corner arm: piles drifting 0.35 m a pile, no two in line
    arm["positions"] = [{"x": -7.5 - 1.5 * i, "y": 20.0 + 0.35 * i} for i in range(8)]
    data["piles"].append(arm)
    cross = copy.deepcopy(data["beams"][0])  # a beam across the quay on a pile column
    cross.update(element="Cross Beam", along="X", start_m=-16.0, end_m=-1.0, centre_m=0.0, width_mm=1200.0)
    data["beams"].append(cross)
    v = views(data)["Pile layout plan"]
    bubbles = [i for i in v["items"] if i["type"] == "circle" and i["layer"] == "dims"]
    assert len(bubbles) == 3 + 7  # the arm's piles add none
    tight = 1.5 * 7 * v["scale"]
    for i, a in enumerate(bubbles):
        for b in bubbles[i + 1 :]:
            assert math.dist(a["c"], b["c"]) >= tight - 1
    assert "CROSS BEAM" in [t["text"] for t in texts(v)]
    assert not _clashes(v)
    # Where the row is clear, a mark stands up and right of its pile, also off whole millimetres.
    data = section()
    data["piles"][0]["positions"] = [{"x": -7.5123, "y": y + 0.0123} for y in (-12.6, -4.2, 4.2, 12.6)]
    v = views(data)["Pile layout plan"]
    for q in data["piles"][0]["positions"]:
        cx, cy = plan_pt(q["x"] * 1000, q["y"] * 1000)
        m = min(
            (t for t in texts(v) if t["text"].startswith("P1-")), key=lambda t: math.dist(t["at"], (cx, cy))
        )
        assert "rot" not in m and m["at"][0] > cx and m["at"][1] > cy


def test_a_pile_head_below_the_soffit_is_drawn_where_it_is_and_noted():
    data = section()
    p2 = data["piles"][1]
    p2["head_level_m"] = 1.0  # the rear beam's soffit is +1.90 (top +3.50, 1600 deep)
    for q in p2["positions"]:
        q["connection"] = {"host": "Rear Beam", "host_top_m": 3.5, "host_soffit_m": 1.9}
    vs = views(data)
    rear = vs["Rear Beam - elevation"]
    words = [t["text"] for t in texts(rear)]
    assert "+1.00" in words and "PILE HEAD (CHECK GAP)" in words
    assert [i["text"] for i in rear["items"] if i["type"] == "dim"][0] == "900"  # the gap
    head = -800.0 - 900.0  # mm from the beam's mid-depth
    sides = [
        i
        for i in rear["items"]
        if i["type"] == "line" and i["layer"] == "concrete" and i["a"][0] == i["b"][0]
    ]
    assert any(i["a"][1] == head for i in sides) and not any(i["a"][1] == -800.0 for i in sides[4:])
    assert any(
        "Pile heads below the soffit (+1.90)" in c and "P2 +1.00 (900 below)" in c for c in rear["caption"]
    )
    plan = " ".join(" ".join(t["text"] for t in texts(vs["Pile layout plan"])).split())  # notes wrapped
    assert "P2 HEAD +1.00, REAR BEAM SOFFIT +1.90 (900 BELOW)" in plan


def test_piles_far_outside_the_deck_and_beams_are_flagged_and_those_in_the_end_strip_are_not():
    # A design made before the design left out the piles outside the model's deck and beams keeps them.
    data = section()
    data["end_trim_m"] = 2.0
    data["piles"][0]["positions"].append({"x": -7.5, "y": 17.6})  # 0.8 m past the deck's end (16.8)
    data["piles"][2]["positions"].append({"x": 0.0, "y": 16.8 + 5.0})  # 5 m past the deck's end
    vs = views(data)
    v = vs["Pile layout plan"]
    words = [t["text"] for t in texts(v)]
    dashed = [i for i in v["items"] if i["type"] == "circle" and i["layer"] == "hidden"]
    assert [tuple(i["c"]) for i in dashed] == [tuple(plan_pt(0, 21800))]
    assert "P1-08" in words and "P1-08*" not in words  # under the real deck, in the end strip
    assert words.count("KP-10*") == 2 and "10 (1*)" in words  # the mark and its setting-out row
    plan = " ".join(" ".join(words).split())  # notes wrapped
    assert "A NEW DESIGN LEAVES THEM OUT" in plan and "KP-10." in plan
    assert any("1 outside the deck and beams" in c for c in v["caption"])


def test_the_piles_the_design_left_out_are_listed_on_the_layout_plan():
    data = section()
    data["left_off"] = [
        {"element": data["piles"][0]["element"], "part": "pile", "x": -27.5, "y": 3.0},
        {"element": "Pile(9)", "part": "pile", "x": -28.0, "y": 6.0},  # a pile type with none left
    ]
    v = views(data)["Pile layout plan"]
    plan = " ".join(" ".join(t["text"] for t in texts(v)).split())
    assert "PILES LEFT OUT OF THE DESIGN AND NOT DRAWN" in plan
    assert "P1 AT X -27.500 Y +3.000" in plan and "PILE(9) AT X -28.000 Y +6.000" in plan
    assert any("2 left out of the design" in c for c in v["caption"])


def test_the_bar_file_carries_what_the_design_left_out_and_the_end_trim():
    from triton.design.export import pile_cages

    out = pile_cages(
        "P",
        {
            "outside": {"Pile(5)": {"piles": [[-25.7, 21.0]]}, "Combi Wall": {"piles": [[0.0, 30.0]]}},
            "combi_walls": [
                {
                    "element": "Combi Wall",
                    "infill": {"element": "Combi Wall", "section": {"link_diameter_mm": 10}},
                }
            ],
            "end_trim": {"trim_m": 2.0},
        },
    )
    assert out["left_off"] == [
        {"element": "Pile(5)", "part": "pile", "x": -25.7, "y": 21.0},
        {"element": "Combi Wall", "part": "infill", "x": 0.0, "y": 30.0},
    ]
    assert out["end_trim_m"] == 2.0
