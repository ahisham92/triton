"""A corner berth's drawings: each part's deck and beams in the part's own axes, the piles turned into
them, and the layout plan with each part drawn where it stands (a synthetic corner on the sample file)."""

from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path

from triton.design.export import _frame
from triton.drawings import (
    TEXT_MM,
    _part_slabs,
    _past,
    _side,
    clip_polygon,
    clip_segment,
    corner_planes,
    from_cages,
    piles_in,
    plan_pt,
    turn,
)
from triton.project import DrawingSettings

SAMPLE = json.loads((Path(__file__).parent / "data" / "sample_cages.json").read_text("utf-8"))

# Part 1 runs in plan at 60° from X up to the corner at the origin, Part 2 on along X: each turned onto
# the quay's axis (Y) about the corner, the sea to the right of the way the berth runs.
F1 = {"part": "Part 1", "rotation_deg": 30.0, "pivot_m": [0.0, 0.0], "run_m": [[-10.0, -17.32], [0.0, 0.0]]}
F2 = {"part": "Part 2", "rotation_deg": 90.0, "pivot_m": [0.0, 0.0], "run_m": [[0.0, 0.0], [20.0, 0.0]]}
ALONG = {"Part 1": [-18.0, -14.0, -10.0, -6.0, -2.0], "Part 2": [2.0, 6.0, 10.0, 14.0, 18.0]}
MARK = re.compile(r"^[BT][XY]\d{2}$")  # a bar set's mark, as the bar marks table writes it


def corner() -> dict:
    """Two parts, each with a front beam on king piles (X 0 in its axes), a rear beam on the second row of
    piles (X -15) and the deck between; the boxes run past the corner, as a corner's designed parts do."""
    data = copy.deepcopy(SAMPLE)
    pile = data["piles"][0]
    beam = data["beams"][0]
    slab = data["slabs"][0]
    piles, beams, slabs = [], [], []
    rows = {"Pile(1)": -7.5, "Pile(2)": -15.0}
    for name, x in rows.items():
        p = copy.deepcopy(pile)
        p["element"] = name
        p["positions"] = []
        for fr in (F1, F2):
            for y in ALONG[fr["part"]]:
                gx, gy = turn(fr, x, y, back=True)
                p["positions"].append({"x": round(gx, 4), "y": round(gy, 4)})
        piles.append(p)
    kp = copy.deepcopy(pile)
    kp.update(element="Combi Wall", part="infill", diameter_mm=1590.0, head_level_m=2.7, toe_level_m=-25.0)
    kp["positions"] = []
    for fr in (F1, F2):
        for y in ALONG[fr["part"]]:
            gx, gy = turn(fr, 0.0, y, back=True)
            kp["positions"].append({"x": round(gx, 4), "y": round(gy, 4)})
    piles.append(kp)
    for fr, (y0, y1) in ((F1, (-20.0, 0.0)), (F2, (0.0, 20.0))):
        n = fr["part"]
        front = copy.deepcopy(beam)
        front.update(element=f"Front Beam · {n}", start_m=y0, end_m=y1, centre_m=0.0, frame=fr)
        rear = copy.deepcopy(beam)
        rear.update(
            element=f"Rear Beam · {n}", kind="rear_beam", start_m=y0, end_m=y1, centre_m=-15.0, frame=fr
        )
        beams += [front, rear]
        deck = copy.deepcopy(slab)
        deck.update(element=f"Deck · {n}", frame=fr)
        deck["box_m"] = {"X": [-16.0, -1.0], "Y": [y0 - 6.0, y1] if n == "Part 2" else [y0, y1 + 6.0]}
        slabs.append(deck)
    data.update(piles=piles, beams=beams, slabs=slabs)
    return data


def views(data: dict | None = None) -> dict[str, dict]:
    return {v["name"]: v for v in from_cages(data or corner(), DrawingSettings())["views"]}


def flat(items: list[dict]) -> list[dict]:
    out = []
    for i in items:
        out += flat(i["fallback"]) if "fallback" in i else [i]
    return out


def test_turn_there_and_back():
    for fr in (F1, F2, None):
        x, y = turn(fr, 3.0, -7.0)
        assert all(
            math.isclose(a, b, abs_tol=1e-9)
            for a, b in zip(turn(fr, x, y, back=True), (3.0, -7.0), strict=True)
        )
    # Part 2 runs along X in plan: turned a quarter turn, the plan's +X is the part's +Y (along the quay).
    assert all(math.isclose(a, b, abs_tol=1e-9) for a, b in zip(turn(F2, 5.0, 0.0), (0.0, 5.0), strict=True))


def test_only_a_corner_part_carries_its_frame():
    part = {
        "index": 1,
        "name": "Part 2",
        "rotation_deg": 90.0,
        "pivot": [0.0, 0.0],
        "start": [0, 0],
        "end": [9, 0],
    }
    assert _frame({"element": "Deck"}) == {}
    assert _frame({"element": "Deck", "part": part, "parts": 1}) == {}
    fr = _frame({"element": "Deck", "part": part, "parts": 2})["frame"]
    assert fr == {"part": "Part 2", "rotation_deg": 90.0, "pivot_m": [0.0, 0.0], "run_m": [[0, 0], [9, 0]]}


def test_piles_turned_into_a_part():
    data = corner()
    moved = piles_in(data["piles"], F2)
    assert piles_in(data["piles"], None) is data["piles"]
    own = [(round(q["x"], 3), round(q["y"], 3)) for q in moved[0]["positions"]]
    assert {(-7.5, y) for y in ALONG["Part 2"]} <= set(own)
    assert data["piles"][0]["positions"][0] != moved[0]["positions"][0]  # the bar file is left as it was


def test_part_deck_plan_has_its_piles_where_they_stand_under_it():
    vs = views()
    v = vs["Deck · Part 2 - bottom plan M11"]
    circles = [i for i in v["items"] if i["type"] == "circle" and i["layer"] == "concrete"]
    for x in (-7.5, -15.0):
        for y in ALONG["Part 2"]:
            c = plan_pt(x * 1000, y * 1000)
            assert any(math.dist(i["c"], c) < 1.0 for i in circles), (x, y)
    assert any("Part 2's own axes" in c and "+90.0°" in c for c in v["caption"])
    # Grid lines only through the rows of the part's own piles: two rows across, five along.
    zones = [i for i in v["items"] if i["type"] == "line" and i["layer"] == "zones"]
    across = {round(i["a"][1]) for i in zones if round(i["a"][1]) == round(i["b"][1])}
    assert {7500, 15000} <= across


def test_part_beam_elevation_stands_on_its_piles_with_the_layout_plans_marks():
    vs = views()
    layout = vs["Pile layout plan"]
    elev = vs["Front Beam · Part 2 - elevation"]
    words = {t["text"] for t in flat(elev["items"]) if t["type"] == "text"}
    kings = [t for t in words if t.startswith("KP-")]
    assert len(kings) == 5
    plan_words = {t["text"].rstrip("*") for t in flat(layout["items"]) if t["type"] == "text"}
    assert set(kings) <= plan_words
    # Numbered along the berth part by part: Part 1's five king piles first, then Part 2's.
    assert sorted(kings) == [f"KP-{i:02d}" for i in range(6, 11)]


def test_corner_layout_plan_draws_each_part_where_it_stands():
    data = corner()
    v = views(data)["Pile layout plan"]
    assert not any(i["layer"] == "hidden" for i in v["items"])  # every pile under a part's deck or beam
    lines = [i for i in v["items"] if i["type"] == "line" and i["layer"] == "concrete"]
    # Part 2's front beam: its sea face (X +1 m in its axes) runs along the plan's Y = -1 m from the
    # corner's mitre on to its end at X 20 m.
    a = plan_pt(*(v * 1000 for v in turn(F2, 1.0, 20.0, back=True)))
    assert any(math.dist(i["a"], a) < 1.0 or math.dist(i["b"], a) < 1.0 for i in lines)
    # Part 1's front beam is drawn turned (no outline square to the sheet runs its whole length).
    end = plan_pt(*(v * 1000 for v in turn(F1, 1.0, -20.0, back=True)))
    assert any(math.dist(i["a"], end) < 1.0 or math.dist(i["b"], end) < 1.0 for i in lines)
    # Each part's grid square to it, lettered and numbered on from one part to the next, and noted.
    notes = " ".join(t["text"].strip() for t in v["items"] if t["type"] == "text")  # wrapped lines joined
    assert "THE GRID OF EACH PART OF THE CORNER IS SQUARE TO THAT PART" in notes
    assert "IN PART 1" in notes and "IN PART 2" in notes
    assert any("each part of the corner drawn where it stands" in c for c in v["caption"])


def test_corner_parts_stop_at_the_line_halving_the_turn():
    planes = corner_planes({1: F1, 2: F2})
    # The corner turns 60°: the line halving it runs at 120° through the corner (at 30° from the sea face).
    on_1 = turn(F1, -5.0, -1.0, back=True)  # just before the corner in Part 1
    on_2 = turn(F2, -5.0, 1.0, back=True)  # just after it in Part 2
    seg = clip_segment((on_1[0] * 1000, on_1[1] * 1000), (on_2[0] * 1000, on_2[1] * 1000), planes[1])
    assert seg is not None and math.dist(seg[0], (on_1[0] * 1000, on_1[1] * 1000)) < 1e-6
    assert (
        clip_segment((on_2[0] * 1000, on_2[1] * 1000), (on_2[0] * 1000 + 1, on_2[1] * 1000), planes[1])
        is None
    )
    square = [(0.0, 0.0), (1000.0, 0.0), (1000.0, 1000.0), (0.0, 1000.0)]
    half = clip_polygon(square, [((500.0, 0.0), (1.0, 0.0), -1.0)])  # keep X <= 500
    assert max(p[0] for p in half) == 500.0 and len(half) == 4
    assert corner_planes({0: None}) == {}


def test_a_straight_berth_draws_as_before():
    data = copy.deepcopy(SAMPLE)
    v = from_cages(data, DrawingSettings())["views"]
    assert not any("own axes" in c for x in v for c in x.get("caption") or [])


def test_a_corner_parts_slab_plans_stop_at_the_corner_line():
    data = corner()
    st = DrawingSettings()
    part2 = next(d for d in _part_slabs(data, st) if d["element"] == "Deck · Part 2")
    (c,) = part2["corner"]
    assert c["beyond"] == "Part 1"

    def past(p: list[float]) -> float:  # how far (mm) a point on the sheet lies past the corner's line
        return _past((-p[1], p[0]), [c["plane"]])  # the sheet (u, w) is the part's (X, Y) = (-w, u)

    vs = views(data)
    for name in ("bottom plan M11", "top plan M11", "bottom plan M22", "top plan M22"):
        v = vs[f"Deck · Part 2 - {name}"]
        items = flat(v["items"])
        # The slab's outline stops at the line, dash-dot there, and named: the slab goes on into Part 1.
        edges = [i for i in items if i["type"] in ("line", "rect") and i["layer"] == "concrete"]
        assert edges and all(past(p) < 1.0 for i in edges for p in (i["a"], i["b"])), name
        assert any(
            i["type"] == "line"
            and i["layer"] == "zones"
            and max(abs(_side((-p[1], p[0]), c["plane"])) for p in (i["a"], i["b"])) < 2.0
            for i in items
        ), name
        (t,) = [t for t in items if t["type"] == "text" and t["text"] == "CORNER: PART 1 PAST THIS LINE"]
        assert t["h"] >= TEXT_MM * 1.0 * v["scale"] - 1e-6  # 2.5 mm on paper
        # The bars that cross it run 45ø past it, no further; none left wholly past it.
        for i in items:
            if i["type"] == "line" and i["layer"].startswith("bar-"):
                lap = 45 * float(i["layer"][4:])
                assert min(past(i["a"]), past(i["b"])) < 1.0, (name, i)
                assert max(past(i["a"]), past(i["b"])) <= lap + 100 + 300, (name, i)  # (+ half a spacing)
        assert any("stops at the line halving the turn to Part 1" in x for x in v["caption"])
    # The corner end is no free edge: the bars in Y direction stop at the cover at Part 2's far end only.
    for name in ("bottom plan M22", "top plan M22"):
        caption = " ".join(vs[f"Deck · Part 2 - {name}"]["caption"])
        assert "free edge (Y +20.00 m)" in caption
        caption = " ".join(vs[f"Deck · Part 1 - {name}"]["caption"])
        assert "free edge (Y -20.00 m)" in caption


def test_bar_marks_number_on_from_one_part_to_the_next():
    vs = views()
    marks = {}
    for part in ("Part 1", "Part 2"):
        table = vs[f"Deck · {part} - bar marks"]
        marks[part] = {
            t["text"] for t in flat(table["items"]) if t["type"] == "text" and MARK.match(t["text"])
        }
        assert marks[part]
        for name in ("bottom plan M11", "top plan M11", "bottom plan M22", "top plan M22"):
            v = vs[f"Deck · {part} - {name}"]
            for f in [i for i in v["items"] if i["type"] == "family"]:
                comments = next(p["text"] for p in f["params"] if p["names"].startswith("Comments"))
                assert comments[:4] in marks[part], (part, name, comments)
    assert not marks["Part 1"] & marks["Part 2"]
    for key in ("BX", "BY", "TX", "TY"):
        one = [int(m[2:]) for m in marks["Part 1"] if m.startswith(key)]
        two = [int(m[2:]) for m in marks["Part 2"] if m.startswith(key)]
        if one and two:
            assert min(two) == max(one) + 1, key


def test_a_corner_parts_cuts_are_on_its_own_pile_lines():
    data = corner()
    # A pile of Part 1 near the corner, under Part 2's box (which runs past the corner) but past its line;
    # Part 2 short, so that pile's line would be the nearest the middle of the box.
    gx, gy = turn(F1, -4.0, -1.0, back=True)
    data["piles"][0]["positions"].append({"x": round(gx, 4), "y": round(gy, 4)})
    data["slabs"][1]["box_m"]["Y"] = [-6.0, 4.0]
    v = views(data)["Deck · Part 2 - slab reinforcement at piles strip"]
    assert v["caption"][0].startswith("Cut in X direction on the pile line Y +2.00 m")
