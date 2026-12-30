"""A corner berth's layout plan and beams at the corner: each part's outline run on to the corner's mitre
so the parts close on it, a pile on the mitre under both parts' beams, each part's axes in the key, the
turned grid's spacings to 10 mm with their words along their lines, and the pile marks clear of the
outlines (the synthetic corner of test_drawings_corner)."""

from __future__ import annotations

import math

from test_drawings_corner import F1, F2, corner
from test_drawings_layout import section

from triton.drawings import (
    View,
    _length_in,
    _part_axes,
    _turned_box,
    from_cages,
    plan_pt,
    turn,
    turn_mm,
)
from triton.project import DrawingSettings

TAN = math.tan(math.radians(30.0))  # the corner turns 60°: its mitre is 30° off square to each part


def views(data: dict) -> dict[str, dict]:
    return {v["name"]: v for v in from_cages(data, DrawingSettings())["views"]}


def mitred() -> dict:
    """The corner with its rear beams (X -15 in each part's axes, 2 m wide) stopping just short of the
    mitre at their land face, as a corner's designed extents do, a pile of the rear row on the mitre and
    one just past it on Part 2's side, under Part 2's rear beam."""
    data = corner()
    for b in data["beams"]:
        if b["element"] == "Rear Beam · Part 1":
            b["end_m"] = 8.3  # the mitre at 8.08 (X -14) to 9.24 (X -16)
        if b["element"] == "Rear Beam · Part 2":
            b["start_m"] = -8.3
    on = turn(F1, -15.0, 15.0 * TAN, back=True)
    past = turn(F1, -15.6, 9.4, back=True)
    data["piles"][1]["positions"] += [
        {"x": round(on[0], 4), "y": round(on[1], 4)},
        {"x": round(past[0], 4), "y": round(past[1], 4)},
    ]
    return data


def concrete(v: dict) -> list[tuple[list[float], list[float]]]:
    return [(i["a"], i["b"]) for i in v["items"] if i["type"] == "line" and i["layer"] == "concrete"]


def on_plan(fr: dict, x: float, y: float) -> tuple[float, float]:
    """A point in a part's own axes (m) on the plan (mm)."""
    gx, gy = turn(fr, x, y, back=True)
    return plan_pt(gx * 1000, gy * 1000)


def test_the_parts_outlines_meet_on_the_mitre():
    v = views(mitred())["Pile layout plan"]
    lines = concrete(v)
    # The rear beams' ends both run on the mitre, from the land face (X -16) to the inner face (X -14).
    land, inner = on_plan(F1, -16.0, 16.0 * TAN), on_plan(F1, -14.0, 14.0 * TAN)
    mitre = [
        (a, b)
        for a, b in lines
        if {tuple(round(c) for c in a), tuple(round(c) for c in b)}
        == {tuple(round(c) for c in land), tuple(round(c) for c in inner)}
    ]
    assert len(mitre) == 2  # one from each part's beam: closed, no notch between them
    # No end line of Part 1's deck (its box stops at Y 6 m, short of the mitre at its land edge) inside
    # the deck: run on to the mitre, its end is cut away.
    for a, b in lines:
        ya = turn_mm(F1, -a[1], a[0])[1]  # the plan's point back in Part 1's axes (plan_pt is (y, -x))
        yb = turn_mm(F1, -b[1], b[0])[1]
        assert not (abs(ya - 6000.0) < 1.0 and abs(yb - 6000.0) < 1.0)
    assert not any("STOPPING SHORT" in t["text"] for t in v["items"] if t["type"] == "text")


def test_a_part_stopping_well_short_of_its_mitre_is_noted():
    # The synthetic corner's rear beams stop at the pivot's line, 8 m short of the mitre at X -15.
    v = views(corner())["Pile layout plan"]
    notes = " ".join(" ".join(t["text"] for t in v["items"] if t["type"] == "text").split())
    assert "STOPPING SHORT OF THE LINE HALVING THE TURN AT THE CORNER (TO BE CHECKED)" in notes
    assert "REAR BEAM · PART 1 BY 8.08 m" in notes and "REAR BEAM · PART 2 BY 8.08 m" in notes
    assert "FRONT BEAM · PART 1 BY" not in notes  # the front beams reach it across their width


def test_a_pile_on_the_mitre_is_under_both_parts_beams_and_the_next_parts_are_not_to_check():
    vs = views(mitred())
    plan = vs["Pile layout plan"]
    table = [t["text"] for t in plan["items"] if t["type"] == "text"]
    on = turn(F1, -15.0, 15.0 * TAN, back=True)
    mark = table[table.index(f"{on[0]:+.3f}") - 1]  # the setting-out table: mark, X, Y
    for part in ("Part 1", "Part 2"):
        elev = [v for n, v in vs.items() if n.startswith(f"Rear Beam · {part} - elevation")]
        assert any(mark in [t["text"] for t in v["items"] if t["type"] == "text"] for v in elev), part
        captions = [c for v in elev for c in v["caption"]]
        # The other part's piles past the mitre are drawn under that part's beam: none to check here.
        assert not any(c.startswith("In line past the beam's ends") for c in captions), part
    part1 = [c for n, v in vs.items() if n.startswith("Rear Beam · Part 1 - elevation") for c in v["caption"]]
    assert any(
        c.startswith("On the corner's mitre past the beam's designed end") and mark in c for c in part1
    )


def test_the_key_gives_the_models_axes_and_each_parts_own():
    v = views(corner())["Pile layout plan"]
    words = [t["text"] for t in v["items"] if t["type"] == "text"]
    assert {"MODEL AXES", "PART 1 AXES", "PART 2 AXES", "Y", "X"} <= set(words)
    assert words.count("Y (ALONG THE BERTH)") == 2 and words.count("X (TO THE SEA)") == 2  # a part each
    # Part 2 runs along the model's +X (down the sheet), its sea towards -Y (to the left).
    k = View("key", "", 200, "key", None)
    _part_axes(k, (0.0, 0.0), F2)
    shafts = [i for i in k.items if i["type"] == "line" and math.dist(i["a"], i["b"]) > 10 * 200 - 1]
    dirs = sorted(
        (round((i["b"][0] - i["a"][0]) / 2400), round((i["b"][1] - i["a"][1]) / 2400)) for i in shafts
    )
    assert dirs == [(-1, 0), (0, -1)]
    tip_y = next(i["b"] for i in shafts if i["b"][1] < i["a"][1])
    label = next(t for t in k.items if t["type"] == "text" and t["text"] == "Y (ALONG THE BERTH)")
    assert label["at"][1] + label["h"] < tip_y[1]  # under the tip of the arrow it names
    # A straight berth keeps its key: the berth left to right, the sea at the bottom.
    plain = [t["text"] for t in views(section())["Pile layout plan"]["items"] if t["type"] == "text"]
    assert "Y (ALONG THE BERTH)" in plain and "MODEL AXES" not in plain


def test_a_turned_parts_grid_spacings_go_to_10_mm():
    data = corner()
    for p in data["piles"]:  # the plan's setting-out to 10 mm, as the model gives it
        for q in p["positions"]:
            q["x"], q["y"] = round(q["x"], 2), round(q["y"], 2)
    v = views(data)["Pile layout plan"]
    dims = [i["text"] for i in v["items"] if i["type"] == "dim"]
    assert dims and set(dims) <= {"4000", "16000", "7500"}, dims
    notes = " ".join(" ".join(t["text"] for t in v["items"] if t["type"] == "text").split())
    assert "IN PART 1 (SPACINGS TO 10 mm, THE SETTING-OUT TABLE GOVERNS)" in notes
    assert "IN PART 2." in notes  # a quarter turn: its coordinates turn exactly


def test_a_parts_grid_dimensions_read_along_their_lines_clear_of_the_next_chain():
    v = views(corner())["Pile layout plan"]
    dims = [i for i in v["items"] if i["type"] == "dim"]
    lines = {id(d): [(x["a"], x["b"]) for x in d["fallback"] if x["type"] == "line"] for d in dims}
    upright = 0
    for d in dims:
        t = next(x for x in d["fallback"] if x["type"] == "text")
        (ax, ay), (bx, by) = d["a"], d["b"]
        ang = math.degrees(math.atan2(by - ay, bx - ax)) % 180.0
        assert abs((t.get("rot", 0.0) % 180.0) - ang) < 0.01 or abs(abs(t.get("rot", 0.0)) - ang) < 0.01
        if abs(t.get("rot", 0.0) - 90.0) > 0.01:
            continue
        upright += 1  # Part 2's lines (down the sheet): the words' box is exact
        box = _turned_box(t)
        shrunk = (box[0] + 1.0, box[1] + 1.0, box[2] - 1.0, box[3] - 1.0)
        for other in dims:
            if other is not d:
                assert not any(_length_in(a, b, shrunk) > 0 for a, b in lines[id(other)])
    assert upright >= 5  # Part 2's four spacings and the overall


def test_pile_marks_keep_off_the_outlines():
    """The second row's piles near the rear beam's land face (X -15.4, the face at -16): each mark where no
    outline runs through it."""
    data = section()
    for q in data["piles"][1]["positions"]:
        q["x"] = -15.4
    v = views(data)["Pile layout plan"]
    edges = concrete(v)
    x1 = max(max(a[0], c[0]) for a, c in edges)  # the plan's right end: the setting-out table is beyond
    marks = [t for t in v["items"] if t["type"] == "text" and t["text"].startswith("P2-") and t["at"][0] < x1]
    assert len(marks) == 7
    for t in marks:
        b = _turned_box(t)
        assert not any(_length_in(a, c, b) > 1.0 for a, c in edges), t["text"]
