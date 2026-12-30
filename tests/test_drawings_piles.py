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


def labels(v: dict) -> list[dict]:
    """The drawing's own text, with what a family holds drawn with lines (its diameter: a dimension's)."""
    out = []
    for i in own(v):
        out += [i] if i["type"] == "text" else []
        if i["type"] == "family":
            out += [x for x in i["fallback"] if x["type"] == "text" and not x["text"].startswith("ø")]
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
        # Drawn with lines: the bars on their rings, the labels by leaders, the diameter across.
        words = [i["text"] for i in fam["fallback"] if i["type"] == "text"]
        assert ring in words and "ø1200" in words
        assert any(w.startswith("SPIRAL ø10 PITCH ") for w in words)
        bars = [i for i in fam["fallback"] if i["type"] == "bar"]
        assert len(bars) == sum(r["count"] for r in run["rows"][:4])
        # One short caption: the bars and where the cage is.
        (cap,) = v["caption"]
        assert cap.startswith(ring.replace("+", "+")) and f"{run['top_m']:+.2f}" in cap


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
    labels = [t["text"] for t in texts(elev)]
    assert "SPIRAL ø10 PITCH 100" in labels and "SPIRAL ø10 PITCH 200" in labels
    d = from_cages(data(), DrawingSettings())
    lay = d["layers"]["spiral"]
    assert lay["cad_layer"] == "SPIRAL" and lay["revit_line_style"] == "T10-Reinforcement Section"
    dxf = to_dxf(d)
    assert "\r\nSPIRAL\r\n 70\r\n0\r\n 62\r\n9\r\n" in dxf  # light grey in AutoCAD


def test_the_spiral_layer_takes_the_link_size_of_the_piles_shown():
    d = data()
    other = json.loads(json.dumps(d["piles"][0]))
    other["element"], other["link_diameter_mm"] = "Pile(2)", 12.0
    d["piles"].append(other)
    lay = from_cages(d, DrawingSettings(), "Pile(2)")["layers"]["spiral"]
    assert lay["revit_line_style"] == "T12-Reinforcement Section" and lay["diameter_mm"] == 12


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


def test_the_bar_runs_marked_on_the_right():
    p = SAMPLE["piles"][0]
    elev = views(data())[0]
    up = {t["text"]: t for t in texts(elev) if t.get("rot") == 90}
    for run in p["runs"]:
        for d in {r["diameter_mm"] for r in run["rows"]}:
            rs = [r for r in run["rows"] if r["diameter_mm"] == d]
            assert f"{sum(r['count'] for r in rs)}ø{d}" in up
            assert f"L= {max(r['bar_length_m'] for r in rs) * 1000:.0f}" in up
    assert all(t["at"][0] > p["diameter_mm"] / 2 for t in up.values())


def overlaps(a: list[float], b: list[float]) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


@pytest.mark.parametrize("part", ["pile", "infill"])
def test_labels_are_one_size_and_do_not_overlap(part):
    d = data()
    p = d["piles"][0]
    if part == "infill":
        p.update(element="Combi Wall", part="infill", diameter_mm=1590.0)
    p["construction_joints"] = [
        {
            "level_m": -2.5,
            "additional": [
                {"count": 12, "diameter_mm": 20, "radius_mm": 330.0, "length_m": 1.8, "label": "12Ø20 dowels"}
            ],
        }
    ]
    vs = views(d, p["element"])
    el = "Combi Wall infill" if part == "infill" else "Pile(1)"
    assert vs[0]["name"] == f"{el} - elevation"
    for v in vs:
        words = labels(v)
        assert words and all(t["h"] == pytest.approx(TEXT_MM * v["scale"]) for t in words)
        for i, a in enumerate(words):
            for b in words[i + 1 :]:
                assert not overlaps(box([a]), box([b])), (v["name"], a["text"], b["text"])
        # Titles larger than the labels.
        title = next(t for t in texts(v) if t.get("role") == "title")
        assert title["h"] > TEXT_MM * v["scale"]
    words = [t["text"] for t in texts(vs[0])]
    assert "CONSTRUCTION JOINT" in words and "12ø20 DOWELS L= 1800" in words and "-2.50 CD" in words
    if part == "infill":
        assert "CWI-A" in words


def test_sections_stay_round_and_centred():
    p = SAMPLE["piles"][0]
    _, sec_a, *_ = views(data())
    fam = next(i for i in sec_a["items"] if i["type"] == "family")
    circles = [i for i in fam["fallback"] if i["type"] == "circle" and i["layer"] == "concrete"]
    assert circles and circles[0]["c"] == [0, 0] and circles[0]["r"] == p["diameter_mm"] / 2
    bars = [i for i in fam["fallback"] if i["type"] == "bar"]
    assert all(math.hypot(*b["c"]) < p["diameter_mm"] / 2 for b in bars)
