"""Pile sheets as the office's (SC-401): an elevation at 1:50 and a section of each cage at 1:25 beside it."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from triton.drawings import TEXT_MM, box, from_cages
from triton.dxf import to_dxf
from triton.project import DrawingSettings

SAMPLE = json.loads((Path(__file__).parent / "data" / "sample_cages.json").read_text("utf-8"))


def data() -> dict:
    return json.loads(json.dumps(SAMPLE))


def views(d: dict, element: str = "Pile(1)") -> list[dict]:
    return [v for v in from_cages(d, DrawingSettings())["views"] if v["element"] == element]


def texts(v: dict) -> list[dict]:
    return [i for i in v["items"] if i["type"] == "text"]


def own(v: dict) -> list[dict]:
    """The drawing's own items: not its frame, base point, title or caption."""
    return [i for i in v["items"] if "role" not in i]


def drawn(v: dict) -> list[dict]:
    """The drawing's own items, with what a family holds drawn with lines."""
    out = []
    for i in own(v):
        out += i["fallback"] if i["type"] == "family" else [i]
    return out


def labels(v: dict) -> list[dict]:
    """The drawing's own text, with what a family holds drawn with lines."""
    return [i for i in drawn(v) if i["type"] == "text"]


def paper_width(v: dict) -> float:
    """How wide a view is on its sheet (mm): without the frame and base point it carries for CAD."""
    kept = [
        i
        for i in v["items"]
        if i.get("role") not in ("frame", "bp")
        and not (i["type"] == "text" and i["text"].startswith("BP = "))
    ]
    b = box(kept)
    return (b[2] - b[0]) / v["scale"]


def connect(p: dict, soffit: float, top: float = 3.05, host: str = "Deck", kind: str = "slab") -> None:
    """The pile's top bars into a host over its head (the Clashes thread's connection), straight."""
    rows = [
        {**r, "anchor_top_m": r["bar_top_m"], "up_m": 1.0, "leg_m": 0.0, "short_m": 0.0}
        for r in p["runs"][0]["rows"]
    ]
    conn = {"host": host, "host_kind": kind, "host_top_m": top, "host_soffit_m": soffit, "shape": "straight"}
    for q in p["positions"]:
        q["connection"] = {**conn, "rows": rows}
    p["connections"] = [
        {**conn, "count": len(p["positions"]), "positions": list(range(len(p["positions"]))), "rows": rows}
    ]


def joint(level: float, dowels: bool = True) -> dict:
    add = [{"count": 12, "diameter_mm": 20, "radius_mm": 330.0, "length_m": 1.8, "label": "12Ø20 dowels"}]
    return {"level_m": level, "additional": add if dowels else []}


def overlaps(a: list[float], b: list[float]) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def crossing(v: dict) -> list[tuple[str, str]]:
    """Texts that meet each other, and level, section and leader lines (horizontal) through a text."""
    words = [t for t in labels(v) if not t.get("rot")]
    out = []
    for i, a in enumerate(words):
        out += [(a["text"], b["text"]) for b in words[i + 1 :] if overlaps(box([a]), box([b]))]
    for ln in drawn(v):
        if ln["type"] != "line" or ln["layer"] != "dims" or abs(ln["a"][1] - ln["b"][1]) > 0.5:
            continue
        y, x0, x1 = ln["a"][1], min(ln["a"][0], ln["b"][0]), max(ln["a"][0], ln["b"][0])
        for t in words:
            b = box([t])
            if b[1] + 1 < y < b[3] - 1 and x0 < b[2] - 1 and x1 > b[0] + 1:
                out.append(("line", t["text"]))
    return out


def test_an_elevation_and_a_section_view_per_cage():
    p = SAMPLE["piles"][0]
    vs = views(data())
    names = [v["name"] for v in vs]
    assert names == ["Pile(1) - elevation"] + [f"Pile(1) - section {c}" for c in "ABCD"[: len(p["runs"])]]
    assert len(set(names)) == len(names)
    elev, *secs = vs
    assert elev["scale"] == 50 and not elev["stack"] and elev["group"] == "piles"
    assert all(s["scale"] == 25 and s["stack"] and s["group"] == "piles" for s in secs)
    titles = [t["text"] for v in vs for t in texts(v) if t.get("role") == "title"]
    assert "PILE(1) - ELEVATION" in titles and "PILE(1) - SECTION A" in titles and "SCALE: 1 : 25" in titles


def test_the_round_col_family_in_every_section():
    p = SAMPLE["piles"][0]
    _, *secs = views(data())
    for v, run in zip(secs, p["runs"], strict=True):
        (fam,) = [i for i in v["items"] if i["type"] == "family"]
        assert fam["family"] == "DET_Round_Col_RFT_Dar: Round Col-RFT" and fam["at"] == [0, 0]
        params = {x["names"].split("|")[0]: x for x in fam["params"]}
        assert params["DAR_WIDTH"]["mm"] == p["diameter_mm"] and params["DAR_COVER"]["mm"] == p["cover_mm"]
        ring = "+".join(f"{r['count']}ø{r['diameter_mm']}" for r in run["rows"][:4])
        assert params["DAR_MAIN RFT"]["text"] == ring
        assert params["DAR_STIRRUPS RFT"]["text"].startswith("SPIRAL ø10 PITCH ")
        # Drawn with lines: the bars on their rings, the labels by leaders (the spiral in two lines, as
        # the office), the diameter along a line across.
        words = [i["text"] for i in fam["fallback"] if i["type"] == "text"]
        pitch = params["DAR_STIRRUPS SPACING"]["mm"]
        assert ring in words and "ø1200" in words and "SPIRAL ø10" in words and f"PITCH {pitch:.0f}" in words
        bars = [i for i in fam["fallback"] if i["type"] == "bar"]
        assert len(bars) == sum(r["count"] for r in run["rows"][:4])
        # One short caption: the bars and where the cage is.
        (cap,) = v["caption"]
        assert cap.startswith(ring) and f"{run['top_m']:+.2f}" in cap and f"{run['bottom_m']:+.2f}" in cap


def test_the_diameter_is_written_along_its_line_not_through_it():
    for v in views(data())[1:]:
        fam = next(i for i in v["items"] if i["type"] == "family")
        (t,) = [i for i in fam["fallback"] if i["type"] == "text" and i["text"] == "ø1200"]
        assert t["h"] == pytest.approx(TEXT_MM * v["scale"]) and t["rot"] == pytest.approx(25)
        a = math.radians(t["rot"])
        u, n = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
        (line,) = [
            i
            for i in fam["fallback"]
            if i["type"] == "line" and math.dist(i["a"], i["b"]) > 1000 and abs(i["a"][0] + i["b"][0]) < 1
        ]
        # The line, in the text's own axes: under the text, and the text over the centre.
        for q in (line["a"], line["b"]):
            dx, dy = q[0] - t["at"][0], q[1] - t["at"][1]
            assert dx * n[0] + dy * n[1] < 0
        w = 0.8 * t["h"] * len(t["text"])
        mid = (t["at"][0] + u[0] * w / 2, t["at"][1] + u[1] * w / 2)
        assert abs(mid[0] * n[1] - mid[1] * n[0]) < 1  # centred along the line


def test_the_spiral_is_fine_lines_on_its_own_layer():
    p = SAMPLE["piles"][0]
    elev = views(data())[0]
    spiral = [i for i in elev["items"] if i["layer"] == "spiral"]
    assert spiral and all(i["type"] == "line" for i in spiral)
    # One line a pitch in each zone (its front half): 2.7 to -4.0 at 100, -4.0 to -20.0 at 200.
    expect = sum(round((z["top_m"] - z["bottom_m"]) * 1000 / z["spacing_mm"]) for z in p["link_zones"])
    assert abs(len(spiral) - expect) <= len(p["link_zones"])
    assert all(i["a"][1] > i["b"][1] for i in spiral)  # down to the right
    link = f"bar-{p['link_diameter_mm']:.0f}"
    assert not [i for i in elev["items"] if i["layer"] == link]  # no zigzag in the link's colour
    words = [t["text"] for t in texts(elev)]
    assert words.count("SPIRAL ø10") == 2 and "PITCH 100" in words and "PITCH 200" in words
    d = from_cages(data(), DrawingSettings())
    assert d["layers"]["spiral"] == {"cad_layer": "SPIRAL", "revit_line_style": "TRITON-SPIRAL"}
    assert "\r\nSPIRAL\r\n" in to_dxf(d)


def test_the_spiral_layer_is_the_same_whatever_is_exported():
    """One layer key serves every pile, whatever its link: a fine line style of its own, never a bar
    size's (which would be wrong for the other piles and could be made thin before the bars use it)."""
    d = data()
    other = json.loads(json.dumps(d["piles"][0]))
    other["element"], other["link_diameter_mm"] = "Pile(2)", 12.0
    d["piles"].append(other)
    alone = from_cages(d, DrawingSettings(), "Pile(2)")["layers"]["spiral"]
    both = from_cages(d, DrawingSettings())["layers"]
    assert alone == both["spiral"]
    bar_styles = {v["revit_line_style"] for k, v in both.items() if k.startswith("bar-")}
    assert alone["revit_line_style"] not in bar_styles | {b.revit_line_style for b in DrawingSettings().bars}


def test_office_level_and_section_marks():
    p = SAMPLE["piles"][0]
    elev = views(data())[0]
    words = [t["text"] for t in texts(elev)]
    assert "+2.70 CD" in words and "-20.00 CD" in words and "PILE HEAD" in words and "PILE TOE" in words
    cuts = [w for w in words if w.startswith("P1-")]
    assert cuts == [f"P1-{c}" for c in "ABCD"[: len(p["runs"])]]
    # Each cut: a heavy short line each side of the pile (close lines), where its cage is alone.
    for c, run in zip(cuts, p["runs"], strict=True):
        t = next(t for t in texts(elev) if t["text"] == c)
        y = t["at"][1] + t["h"] / 2
        assert run["bottom_m"] * 1000 < y < run["top_m"] * 1000
        heavy = [
            i
            for i in elev["items"]
            if i["type"] == "line"
            and i["layer"] == "dims"
            and abs(i["a"][1] - y) < 25
            and i["a"][1] == i["b"][1]
        ]
        right = [i for i in heavy if min(i["a"][0], i["b"][0]) > p["diameter_mm"] / 2]
        left = [i for i in heavy if max(i["a"][0], i["b"][0]) < -p["diameter_mm"] / 2]
        assert len(right) >= 4 and len(left) >= 4


def test_the_bar_runs_marked_on_the_right_clear_of_the_host():
    p = SAMPLE["piles"][0]
    elev = views(data())[0]
    up = {t["text"]: t for t in texts(elev) if t.get("rot") == 90}
    for run in p["runs"]:
        for d in {r["diameter_mm"] for r in run["rows"]}:
            rs = [r for r in run["rows"] if r["diameter_mm"] == d]
            assert f"{sum(r['count'] for r in rs)}ø{d}" in up
            assert f"L= {max(r['bar_length_m'] for r in rs) * 1000:.0f}" in up
    assert all(t["at"][0] > p["diameter_mm"] / 2 for t in up.values())
    # The host (the deck or beam the head is in): its outline; no run line stands in it.
    host = [i for i in elev["items"] if i["type"] == "line" and i["layer"] == "concrete"]
    right = max(max(i["a"][0], i["b"][0]) for i in host)
    soffit = min(i["a"][1] for i in host if i["a"][1] == i["b"][1] and i["a"][0] >= p["diameter_mm"] / 2)
    runs = [
        i
        for i in elev["items"]
        if i["type"] == "line" and i["layer"].startswith("bar-") and i["a"][0] == i["b"][0]
        if i["a"][0] > p["diameter_mm"] / 2
    ]
    assert runs and all(i["a"][0] > right for i in runs if max(i["a"][1], i["b"][1]) > soffit)


@pytest.mark.parametrize(
    "levels",
    [[-2.5], [2.45], [2.6], [-3.0, -3.4], [2.7], [-20.0]],
    ids=["one", "head-0.25", "head-0.1", "two-close", "at-head", "at-toe"],
)
@pytest.mark.parametrize("part", ["pile", "infill"])
def test_labels_are_one_size_and_nothing_meets(part, levels):
    d = data()
    p = d["piles"][0]
    if part == "infill":
        p.update(element="Combi Wall", part="infill", diameter_mm=1590.0)
    p["construction_joints"] = [joint(lv) for lv in levels]
    vs = views(d, p["element"])
    el = "Combi Wall infill" if part == "infill" else "Pile(1)"
    assert vs[0]["name"] == f"{el} - elevation"
    for v in vs:
        words = labels(v)
        assert words and all(t["h"] == pytest.approx(TEXT_MM * v["scale"]) for t in words)
        assert not crossing(v), v["name"]
        # Titles larger than the labels.
        title = next(t for t in texts(v) if t.get("role") == "title")
        assert title["h"] > TEXT_MM * v["scale"]
    words = [t["text"] for t in texts(vs[0])]
    assert "CONSTRUCTION JOINT" in words and "12ø20 DOWELS L= 1800" in words
    assert all(f"{lv:+.2f} CD" in words for lv in levels)
    if part == "infill":
        assert "CWI-A" in words


@pytest.mark.parametrize("level", [2.35, 1.96, 2.2])
def test_a_joint_near_a_short_head(level):
    """The Clashes thread's host soffit 0.29 over the head (marked too): a joint with dowels at the soffit,
    just under the head or between them; every mark's words clear of the others and of their lines."""
    d = data()
    p = d["piles"][0]
    p["head_level_m"] = 2.06
    connect(p, 2.35)
    p["construction_joints"] = [joint(level)]
    elev = views(d)[0]
    assert not crossing(elev)
    words = [t["text"] for t in texts(elev)]
    assert {"+2.35 CD", "SOFFIT", "CONSTRUCTION JOINT", "+2.06 CD", "PILE HEAD", f"{level:+.2f} CD"} <= set(
        words
    )


def test_a_head_below_its_host_is_drawn_short_and_flagged():
    d = data()
    p = d["piles"][0]
    p["head_level_m"] = 0.79
    connect(p, 1.7, 3.7, "Rear Beam", "beam")
    elev = views(d)[0]
    D = p["diameter_mm"]
    faces = [
        i for i in elev["items"] if i["type"] == "line" and i["layer"] == "concrete" and i["a"][0] == -D / 2
    ]
    assert max(max(i["a"][1], i["b"][1]) for i in faces) == pytest.approx(790)  # the pile stops at its head
    words = [t["text"] for t in texts(elev)]
    assert "CHECK: PILE HEAD 910 BELOW SOFFIT" in words and "+1.70 CD" in words and "SOFFIT" in words
    assert "CHECK: the pile head +0.79 is 910 below the Rear Beam soffit +1.70" in " ".join(elev["caption"])
    assert not crossing(elev)


def test_a_head_in_its_host_is_not_flagged():
    d = data()
    p = d["piles"][0]
    connect(p, 2.35)  # the head (+2.70) 350 into the deck
    elev = views(d)[0]
    words = [t["text"] for t in texts(elev)]
    assert not [w for w in words if w.startswith("CHECK")] and "SOFFIT" not in words
    D = p["diameter_mm"]
    faces = [
        i for i in elev["items"] if i["type"] == "line" and i["layer"] == "concrete" and i["a"][0] == -D / 2
    ]
    assert max(max(i["a"][1], i["b"][1]) for i in faces) == pytest.approx(2700)  # into the deck


def test_combi_infill_is_named_as_an_infill():
    d = data()
    p = d["piles"][0]
    p.update(element="Combi Wall", part="infill", diameter_mm=1590.0, count=11)
    elev = views(d, "Combi Wall")[0]
    words = [t["text"] for t in texts(elev)]
    assert "TOP OF INFILL" in words and "BOTTOM OF INFILL" in words
    assert "PILE HEAD" not in words and "PILE TOE" not in words
    assert elev["caption"][0] == "11 No. ø1590 infills, cover 75"


def test_a_long_pile_is_broken_to_fit_its_sheet():
    d = data()
    p = d["piles"][0]
    p["toe_level_m"] = -40.0
    last = p["runs"][-1]
    last["bottom_m"] = -40.0
    for r in last["rows"]:
        r["bar_bottom_m"] = -40.0
    p["link_zones"][-1]["bottom_m"] = -40.0
    elev = views(d)[0]
    b = box(own(elev))
    assert (b[3] - b[1]) / elev["scale"] <= 505  # within an A1 sheet with its title and caption
    words = [t["text"] for t in texts(elev)]
    assert "-40.00 CD" in words and "PILE TOE" in words and "P1-D" in words
    # The two break lines across the pile (a zigzag in each) and nothing written between them.
    edge = -p["diameter_mm"] / 2 - 1.5 * elev["scale"]
    breaks = sorted(i["a"][1] for i in elev["items"] if i["type"] == "line" and i["a"][0] == edge)
    assert len(breaks) == 2 and breaks[1] - breaks[0] == pytest.approx(4 * elev["scale"])
    assert not [t for t in labels(elev) if breaks[0] - 100 < t["at"][1] < breaks[1] + 50]
    zig = [i for i in elev["items"] if i["type"] == "line" and i["a"][1] != i["b"][1] and abs(i["a"][0]) < 50]
    assert len([i for i in zig if i["layer"] == "concrete"]) == 6
    # The toe and the last cage's bars end where they are drawn: moved up with what is under the break.
    toe = next(t for t in texts(elev) if t["text"] == "-40.00 CD")
    assert toe["at"][1] > -40000 + 1000
    assert not crossing(elev)


def test_a_joint_off_the_pile_is_listed_not_drawn():
    d = data()
    plain = box(own(views(d)[0]))
    d["piles"][0]["construction_joints"] = [joint(40.0)]
    elev = views(d)[0]
    assert box(own(elev)) == plain
    caption = " ".join(elev["caption"])
    assert "CONSTRUCTION JOINT +40.00: 12Ø20 dowels (not on the pile: not drawn)" in caption


def test_three_piles_fit_across_an_a1_sheet():
    """The office has three piles with their sections across a sheet: each elevation and its sections
    column well under a third of an A1's drawing width (611 mm, less the gaps between views)."""
    elev, *secs = views(data())
    assert paper_width(elev) + max(paper_width(s) for s in secs) <= 170


def test_sections_stay_round_and_centred():
    p = SAMPLE["piles"][0]
    _, sec_a, *_ = views(data())
    fam = next(i for i in sec_a["items"] if i["type"] == "family")
    circles = [i for i in fam["fallback"] if i["type"] == "circle" and i["layer"] == "concrete"]
    assert circles and circles[0]["c"] == [0, 0] and circles[0]["r"] == p["diameter_mm"] / 2
    bars = [i for i in fam["fallback"] if i["type"] == "bar"]
    assert all(math.hypot(*b["c"]) < p["diameter_mm"] / 2 for b in bars)


def test_the_caption_counts_every_pile_and_says_where_each_group_goes():
    """Two groups of connected piles and one with no deck or beam over it: each line says how many of the
    piles it covers, the second group's top bars with their L legs, and the pile with none is listed."""
    d = data()
    p = d["piles"][0]
    p["positions"] = [{"x": 0.0, "y": float(y)} for y in range(4)]
    p["count"] = 4
    connect(p, 2.35)
    deck = p["connections"][0]
    legs = [{**r, "leg_m": 0.216} for r in deck["rows"]]
    p["connections"] = [
        {**deck, "count": 2, "positions": [0, 1]},
        {**deck, "host": "Deck · Part 2", "shape": "L", "count": 1, "positions": [2], "rows": legs},
    ]
    p["positions"][2]["connection"] = {**p["positions"][2]["connection"], "host": "Deck · Part 2"}
    del p["positions"][3]["connection"]
    caption = " ".join(views(d)[0]["caption"])
    assert "Top bars into the Deck: straight (2 of the 4 piles)" in caption
    assert "1 of the 4 piles into the Deck · Part 2 (L bars): top bars 22ø32 L=" in caption
    assert "leg 216" in caption and "1 piles" not in caption
    assert "1 of the 4 piles: no deck or beam found over the head in the model" in caption
    # All of them into one host: no count to add.
    d = data()
    d["piles"][0]["count"] = len(d["piles"][0]["positions"])
    connect(d["piles"][0], 2.35)
    caption = " ".join(views(d)[0]["caption"])
    assert "Top bars into the Deck: straight" in caption and " of the " not in caption


def test_top_bars_short_of_their_anchorage_are_flagged():
    """Straight bars into a beam stop under its top bars: what they lack of the design's anchorage
    (``short_m``) is written on their run and in the caption, per bar size, with how far up they reach of
    the anchorage asked and what would anchor them: L bars, anchor heads, the beam deeper by the shortfall,
    or the office's bar sizes that anchor straight in the room there is (1000 up: ø16, 45.3ø of 32 is 989,
    1000 as the design rounds it up to 50 mm; ø20 would ask 1250)."""
    d = data()
    p = d["piles"][0]
    connect(p, 1.7, 3.7, "Rear Beam", "beam")
    rows = p["connections"][0]["rows"]
    rows[0]["short_m"] = rows[1]["short_m"] = 0.979
    for q in p["positions"]:
        q["connection"]["rows"] = rows
    elev = views(d)[0]
    words = [t["text"] for t in texts(elev)]
    assert any(w.startswith("L= ") and w.endswith("(979 SHORT OF ANCHORAGE)") for w in words)
    caption = " ".join(elev["caption"])
    assert "CHECK: the top bars stop under the Rear Beam's top bars, short of the anchorage" in caption
    top = p["runs"][0]["rows"][0]["bar_top_m"]
    assert f"44ø32 1000 of 1979 above {top - 1.0:+.2f}, 979 short. To anchor them: L bars" in caption
    assert (
        "turned out under the top bars, anchor heads on the bar ends, a beam 979 deeper, or ø16 bars or"
        " smaller (the cage designed again)" in caption
    )
    assert "hooks" not in caption and "couplers" not in caption
    assert not crossing(elev)
