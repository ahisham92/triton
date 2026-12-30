"""Slab drawings as the office's SC-201: plans with the berth left to right and the sea at the bottom, the
additional bars by the RFT_ADD families (HL / VL by their direction on the sheet), zones of a strip with
the same bars merged into longer bars, labels that never overlap, and the long sections at a piles strip
and between piles strips."""

from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path

import pytest

from triton.drawings import (
    FAMILY_WORDS,
    LABEL,
    TEXT_MM,
    _bar_sets,
    from_cages,
    layer_names,
    plan_pt,
    text_boxes,
    text_overlaps,
)
from triton.project import DrawingSettings

SAMPLE = json.loads((Path(__file__).parent / "data" / "sample_cages.json").read_text("utf-8"))

COLUMN = [(-5.3, -3.1), (-1.1, 1.1), (3.1, 5.3)]  # column strips on the pile lines Y -4.2, 0, 4.2
FIELD = [(-3.1, -1.1), (1.1, 3.1)]


def layer(n: int, phi: int, sp: float, z: float, kind: str = "added") -> dict:
    return {
        "layer": n,
        "text": f"Ø{phi} @ {sp:g}",
        "from_face_mm": z,
        "as_mm2_per_m": 1000,
        "bars": [{"diameter_mm": phi, "spacing_mm": float(sp), "kind": kind}],
        "above_soffit_mm": z,
    }


def zone(x: tuple, y: tuple, layers: list[dict], strip: str | None = None) -> dict:
    z = {"x_m": list(x), "y_m": list(y), "label": "", "layers": layers}
    if strip:
        z["strip"] = strip
    return z


def deck() -> dict:
    """A cages file with one deck, X -20 (the rear beam) to 0 (the front beam), Y -8.4 to 8.4, piles on the
    lines Y -4.2, 0 and 4.2 at X -5, -10 and -15, column and field strips, up to four layers stacked."""
    bx, by = layer(1, 20, 150, 60, "mesh"), layer(1, 16, 150, 80, "mesh")
    tx, ty = layer(1, 16, 150, 540, "mesh"), layer(1, 16, 150, 524, "mesh")
    bottom_x = []
    for y in COLUMN:
        for x in ((-12, -8), (-8, -4)):  # the same L1 bars in two rows: one bar
            extra = [layer(n, 25, 150, 105 + 50 * (n - 2)) for n in (3, 4, 5)] if x == (-8, -4) else []
            bottom_x.append(zone(x, y, [bx, layer(2, 25, 150, 105), *extra], "column"))
        bottom_x.append(zone((-4, 0), y, [bx, layer(2, 16, 150, 105)], "column"))
    for y in FIELD:
        bottom_x.append(zone((-12, -8), y, [bx, layer(2, 16, 300, 105)], "field"))
        bottom_x.append(zone((-8, -4), y, [bx, layer(2, 16, 300, 105), layer(3, 20, 150, 155)], "field"))
    top_x = [
        zone((-4, 0), y, [tx, *(layer(n, 25, 150, 495 - 50 * (n - 2)) for n in (2, 3, 4))], strip)
        for strip, ys in (("column", COLUMN), ("field", FIELD))
        for y in ys
    ]
    faces = [
        {"face": "bottom", "bars_along": "X", "cover_mm": 50, "mesh": mesh(bx), "zones": bottom_x},
        {
            "face": "bottom",
            "bars_along": "Y",
            "cover_mm": 50,
            "mesh": mesh(by),
            "zones": [zone((-12, -4), (-8.4, 0), [by, layer(2, 12, 150, 110)])],
        },
        {"face": "top", "bars_along": "X", "cover_mm": 50, "mesh": mesh(tx), "zones": top_x},
        {
            "face": "top",
            "bars_along": "Y",
            "cover_mm": 50,
            "mesh": mesh(ty),
            "zones": [zone((-3, 0), (-8.4, 8.4), [ty, layer(2, 16, 150, 480)])],
        },
    ]
    pile = copy.deepcopy(SAMPLE["piles"][0])
    pile.update(
        diameter_mm=1000.0, positions=[{"x": x, "y": y} for x in (-5, -10, -15) for y in (-4.2, 0, 4.2)]
    )
    front = copy.deepcopy(SAMPLE["beams"][0])
    front.update(start_m=-8.4, end_m=8.4, centre_m=1.0, level_m=2.5, width_mm=2000.0, depth_mm=1600.0)
    rear = copy.deepcopy(front)
    rear.update(element="Rear Beam", kind="rear_beam", centre_m=-21.0, depth_mm=2000.0)
    slab = {
        "element": "Deck",
        "thickness_mm": 600.0,
        "level_m": 2.5,
        "box_m": {"X": [-20.0, 0.0], "Y": [-8.4, 8.4]},
        "voids": None,
        "construction_joints": [],
        "faces": faces,
        "links": [
            {"x_m": [-20, -10], "y_m": [-8.4, 8.4], "diameter_mm": 12, "sx_mm": 300.0, "sy_mm": 300.0},
            {"x_m": [-10, 0], "y_m": [-8.4, 8.4], "diameter_mm": 16, "sx_mm": 150.0, "sy_mm": 300.0},
        ],
        "manholes": [],
        "channels": [],
    }
    return {
        **{k: SAMPLE[k] for k in ("format", "project", "section", "run_at")},
        "piles": [pile],
        "beams": [front, rear],
        "slabs": [slab],
    }


def mesh(lay: dict) -> dict:
    b = lay["bars"][0]
    return {"diameter_mm": b["diameter_mm"], "spacing_mm": b["spacing_mm"], "layers": [lay]}


def draw(data: dict | None = None, settings: DrawingSettings | None = None) -> dict:
    return from_cages(data or deck(), settings or DrawingSettings())


def view(out: dict, name: str) -> dict:
    return next(v for v in out["views"] if v["name"] == name)


def families(v: dict) -> list[dict]:
    return [i for i in v["items"] if i["type"] == "family"]


def params(f: dict) -> dict:
    return {p["names"].split("|")[0]: p for p in f["params"]}


def bar_line(f: dict) -> dict:
    (line,) = [i for i in f["fallback"] if i["type"] == "line" and i["layer"].startswith("bar-")]
    return line


def texts(v: dict) -> list[dict]:
    out = []

    def walk(items: list[dict]) -> None:
        for i in items:
            if "fallback" in i:
                walk(i["fallback"])
            elif i["type"] == "text":
                out.append(i)

    walk(v["items"])
    return out


MARK = re.compile(r"^[BT][XY]\d{2} ")  # an additional bar set's mark at the start of its label


def words(v: dict) -> list[str]:
    """The view's words, the bar marks taken off the labels (their own test checks them)."""
    return [MARK.sub("", t["text"]) for t in texts(v)]


def test_plans_are_drawn_with_the_berth_left_to_right_and_the_sea_at_the_bottom():
    out = draw()
    v = view(out, "Deck - bottom plan M11")
    outline = next(i for i in v["items"] if i["type"] == "rect" and i["layer"] == "concrete")
    assert {tuple(outline["a"]), tuple(outline["b"])} == {plan_pt(-20000, -8400), plan_pt(0, 8400)}
    # Bars in X direction run up the sheet, their length L up it.
    fams = families(v)
    assert fams
    for f in fams:
        line = bar_line(f)
        assert line["a"][0] == pytest.approx(line["b"][0])
        assert abs(line["b"][1] - line["a"][1]) == pytest.approx(params(f)["L"]["mm"])
    # Bars in Y direction run across it.
    for f in families(view(out, "Deck - bottom plan M22")):
        line = bar_line(f)
        assert line["a"][1] == pytest.approx(line["b"][1])
    # The sea side at the bottom: the front beam under the rear beam, "SEA SIDE" under the slab.
    at = {t["text"]: t["at"] for t in texts(v)}
    assert at["FRONT BEAM"][1] < at["REAR BEAM"][1]
    assert at["SEA SIDE"][1] < min(outline["a"][1], outline["b"][1])
    assert at["X (SEA)"][1] < at["Y"][1]  # the axes key: X down the sheet, towards the sea
    # A family sits at its zone's centre as the plan draws it.
    f = next(f for f in fams if params(f)["Diameter"]["mm"] == 16 and params(f)["Spacing"]["mm"] == 150)
    assert f["at"] in [list(plan_pt(-2000, (a + b) * 500)) for a, b in COLUMN]
    assert v["group"] == "slab"


def test_the_family_follows_the_bars_direction_on_the_sheet():
    st = DrawingSettings(additional_bars_x_family="ADD: H", additional_bars_y_family="ADD: V")
    out = draw(settings=st)
    for name, fam in (
        ("bottom plan M11", "ADD: V"),
        ("top plan M11", "ADD: V"),
        ("bottom plan M22", "ADD: H"),
    ):
        fams = families(view(out, f"Deck - {name}"))
        assert fams and {f["family"] for f in fams} == {fam}
        for f in fams:
            p = params(f)
            L, dist = p["L"]["mm"], p["Distribution"]["mm"]
            assert f["expect_mm"] == ([dist, L] if fam == "ADD: V" else [L, dist])
    # The office's names by default: HL horizontal on the plan, VL vertical.
    out = draw()
    assert {f["family"] for f in families(view(out, "Deck - top plan M11"))} == {
        "RFT_ADD_MODIFIED: RFT_ADD_TOP VL"
    }
    assert {f["family"] for f in families(view(out, "Deck - top plan M22"))} == {
        "RFT_ADD_MODIFIED: RFT_ADD_TOP HL"
    }
    fields = DrawingSettings.model_fields
    assert "horizontal on the plan" in fields["additional_bars_x_family"].title
    assert "vertical on the plan" in fields["additional_bars_y_family"].title


def test_zones_of_a_strip_with_the_same_bars_are_one_longer_bar():
    v = view(draw(), "Deck - bottom plan M11")
    middle = [f for f in families(v) if f["at"][0] == pytest.approx(0.0, abs=1200)]  # column strip on Y 0
    l1 = [f for f in middle if params(f)["Top No."]["n"] == 2 and params(f)["Diameter"]["mm"] == 25]
    (f1,) = l1  # rows X -12..-8 and -8..-4 merged
    p = params(f1)
    assert p["L"]["mm"] == math.ceil((8000 + 2 * 45 * 25) / 100) * 100
    assert p["Distribution"]["mm"] == pytest.approx(2200)
    assert "C.S." in p["Comments"]["text"]
    # The bars of X -4..0 are a family of their own. The further layers of X -8..-4 stay their own sets,
    # drawn beside the family (it draws its bar in the middle of its distribution line, so one a zone).
    others = [params(f) for f in middle if f is not f1]
    assert [(q["Top No."]["n"], q["Diameter"]["mm"], q["L"]["mm"]) for q in others] == [(2, 16, 5500.0)]
    beside = [
        i
        for i in v["items"]
        if i["type"] == "line"
        and i["layer"] == "bar-25"
        and i["a"][0] == i["b"][0]
        and -1100 < i["a"][0] < 1100
    ]
    assert sorted(abs(i["b"][1] - i["a"][1]) for i in beside) == [6300.0] * 3
    # The 2.2 m strip (22 mm on paper) has no room beside the family's 2.5 mm words for theirs: on its bar,
    # by leaders. In a 2.6 m strip one each side of the family's bar; no room for the third: on it.
    assert [i["a"][0] for i in beside] == [0.0] * 3
    wide = deck()
    face = wide["slabs"][0]["faces"][0]
    face["zones"] = [{**z, "y_m": [-1.3, 1.3]} for z in face["zones"] if z["y_m"] == [-1.1, 1.1]]
    w = view(draw(wide), "Deck - bottom plan M11")
    a, b, c = sorted(
        i["a"][0]
        for i in w["items"]
        if i["type"] == "line" and i["layer"] == "bar-25" and i["a"][0] == i["b"][0]
    )
    assert a < 0.0 == b < c
    labels = [w for w in words(v) if w.startswith("ø25 @150")]
    assert all(sum(w.endswith(f" L{n}") for w in labels) == 3 for n in (2, 3, 4))  # in the three strips
    # Never past the longest stock bar: three 5 m zones give a 10 m bar and a 5 m one.
    lay = layer(2, 20, 150, 105)
    zones = [zone((x, x + 5), (0, 2), [lay], "column") for x in (-20, -15, -10)]
    sets = _bar_sets(zones, "X", DrawingSettings())
    assert [(s["span"], s["L"]) for s in sets] == [([-20000, -10000], 11800.0), ([-10000, -5000], 6800.0)]


def test_labels_of_stacked_layers_never_overlap():
    out = draw()
    for v in out["views"]:
        if v["element"] == "Deck":
            assert text_overlaps(v["items"]) == [], v["name"]
            # Every word 2.5 mm on paper or more: the labels, notes, tags and the scale line alike.
            assert min(t["h"] for t in texts(v)) >= TEXT_MM * v["scale"] - 1e-6, v["name"]
    v = view(out, "Deck - top plan M11")
    labels = [w for w in words(v) if w.startswith("ø25 @150")]  # "ø25 @150 L2" and "L = 6300 (ADD.)"
    assert any(w.endswith(" L2") for w in labels) and any(w.endswith(" L3") for w in labels)
    assert not any(w.endswith(" L1") for w in labels)  # the first layer is not named
    assert any("L = 6300 (ADD.)" in w for w in words(v))  # as the office writes it
    # So narrow a strip that its three layers cannot stand side by side: leaders to clear spots.
    data = deck()
    face = data["slabs"][0]["faces"][2]
    face["zones"] = [
        zone(
            (-4, 0),
            (0, 0.3),
            [face["mesh"]["layers"][0], *(layer(n, 25, 150, 495) for n in (2, 3, 4))],
            "column",
        )
    ]
    v = view(draw(data), "Deck - top plan M11")
    assert text_overlaps(v["items"]) == []
    (f,) = families(v)  # the first layer; the other two drawn as it lies, on its bar
    assert f["at"][0] == 150.0
    lines = [i for i in f["fallback"] if i["type"] == "line" and i["layer"] == "dims"]
    # Its distribution line and the ticks at the strip's edges; the leader: under the words and on to the bar.
    assert len(lines) == 5
    tip = lines[-1]["b"]
    assert tip[0] == 150.0 and bar_line(f)["a"][1] < tip[1] < bar_line(f)["b"][1]
    labels = [w for w in words(v) if w.startswith("ø25 @150")]
    assert sorted(labels) == [f"ø25 @150 L = 6300 (ADD.){n}" for n in ("", " L2", " L3")]
    # Each set by its own mark, numbered by layer.
    marked = sorted(t["text"] for t in texts(v) if MARK.match(t["text"]))
    assert [m[:4] for m in marked] == ["TX01", "TX02", "TX03"]
    # The check finds words that do overlap.
    a = {"type": "text", "at": [0, 0], "text": "ø25 @150", "h": 175}
    assert text_overlaps([a, {**a, "at": [300, 50]}]) == [("ø25 @150", "ø25 @150")]
    assert text_overlaps([a, {**a, "at": [0, 400]}]) == []


def test_strip_widths_along_the_top_and_the_mesh_symbol():
    v = view(draw(), "Deck - bottom plan M11")
    dims = [i for i in v["items"] if i["type"] == "dim" and i["a"][1] == i["b"][1] and i["a"][1] > 20000]
    assert sorted(i["text"] for i in dims) == ["2000", "2000", "2200", "2200", "2200"]
    w = words(v)
    assert w.count("C.S.") == 3 and w.count("F.S.") == 2
    assert "ø20 mm @ 150 (BOT)" in w and "IN X DIRECTION" in w
    assert "ø16 mm @ 150 (TOP)" in words(view(draw(), "Deck - top plan M22"))
    assert "IN Y DIRECTION" in words(view(draw(), "Deck - top plan M22"))


def test_long_sections_at_a_piles_strip_and_between_piles_strips():
    out = draw()
    at = view(out, "Deck - slab reinforcement at piles strip")
    between = view(out, "Deck - slab reinforcement between piles strips")
    assert at["group"] == between["group"] == "slab" and at["scale"] == 50
    assert between["stack"] and not at["stack"]
    w = words(at)
    assert "DECK - SLAB REINFORCEMENT AT PILES STRIP" in w
    assert "DECK - SLAB REINFORCEMENT BETWEEN PILES STRIPS" in words(between)
    # The front beam on the left (x = -X), the piles on the line Y 0 cut under the slab.
    lines = [i for i in at["items"] if i["type"] == "line"]
    for x in (5000, 10000, 15000):
        assert any(i["layer"] == "concrete" and i["a"][0] == i["b"][0] == x - 500 for i in lines)
    # A top bar of the column strip at its layer, its length and its place: Ø25 L1 over X -4..0.
    L = math.ceil((4000 + 2 * 45 * 25) / 100) * 100
    assert any(
        i["layer"] == "bar-25" and i["a"] == [2000 - L / 2, 495] and i["b"] == [2000 + L / 2, 495]
        for i in lines
    )
    # The bottom mesh in Y direction cut: dots at its height (raised over the pile heads).
    dots = [i for i in at["items"] if i["type"] == "bar" and i["d"] == 16]
    assert dots and min(i["c"][1] for i in dots) == 80
    # Every bar named by a leader in the office's words; the links by their spread.
    assert {"ø25 mm @150", f"L={L}mm", "ø25 mm @150 L2", "ø20 mm @150", "ø16 mm @150"} <= set(w)
    assert {"ø12 @300", "ø16 @150 @300", "DISTRIBUTION = 10000mm"} <= set(w)
    assert {"FOR FRONT BEAM DETAILS", "FOR REAR BEAM DETAILS", "SEE THE BEAMS SHEETS"} <= set(w)
    links = [i for i in lines if i["layer"] == "bar-12" and i["a"][0] == i["b"][0]]
    assert links and all(10000 <= i["a"][0] <= 20000 for i in links)
    # Between the strips: the field strip's bars, no piles cut.
    wb = words(between)
    assert "ø20 mm @150 L2" in wb and "ø16 mm @300" in wb
    assert not any(
        i["type"] == "line" and i["layer"] == "concrete" and i["a"][0] == 4500 for i in between["items"]
    )
    assert text_overlaps(at["items"]) == [] and text_overlaps(between["items"]) == []


def test_connection_between_slab_and_piles_as_the_office_details_it():
    v = view(draw(), "Deck - section at Pile(1)")
    w = words(v)
    assert "DECK - TYPICAL CONNECTION BETWEEN SLAB AND PILES" in w and v["scale"] == 25
    assert {"SLOPE 1:6 MAX", "SLAB TOP REINFORCEMENT", "SLAB BOTTOM REINFORCEMENT"} <= set(w)
    assert text_overlaps(v["items"]) == []


def test_every_slab_view_is_on_the_slab_sheets_and_says_in_x_direction():
    data = deck()
    s = data["slabs"][0]
    s["manholes"] = [
        {
            "name": "Manhole 1",
            "x_m": -6.0,
            "y_m": 2.0,
            "size_x_mm": 1000.0,
            "size_y_mm": 1200.0,
            "through": True,
            "trimmers": {
                d: {
                    f: {"count": 2, "phi": 16, "length_mm": 2400.0, "strip_mm": 300.0}
                    for f in ("top", "bottom")
                }
                for d in ("X", "Y")
            },
            "diagonals": {"phi": 12, "length_mm": 1200.0, "diagonals": "2ø12 diagonals each corner"},
        }
    ]
    s["channels"] = [
        {
            "name": "Channel 1",
            "strip_mm": 1000.0,
            "depth_mm": 600.0,
            "cover_mm": 50.0,
            "void_mm": [-200.0, 200.0, -100.0, 300.0],
            "start_m": -4.0,
            "end_m": 4.0,
            "bars": [],
        }
    ]
    out = draw(data)
    deck_views = [v for v in out["views"] if v["element"] == "Deck"]
    assert {v["name"] for v in deck_views} >= {"Deck - Manhole 1", "Deck - Channel 1", "Deck - shear links"}
    assert all(v["group"] == "slab" for v in deck_views)
    manhole = view(out, "Deck - Manhole 1")
    assert any(w.startswith("IN X DIRECTION") for w in manhole["caption"])
    for v in deck_views:
        if v["name"] == "Deck - Channel 1":
            continue
        for t in words(v) + v["caption"]:
            assert " along " not in f" {t.lower()} " and " across " not in f" {t.lower()} ", (v["name"], t)


def strips_of(name: str) -> list[tuple[float, float]]:
    """The strips (mm across the bars on the sheet) of the deck's zones a plan draws."""
    if "M11" in name:
        return [(a * 1000, b * 1000) for a, b in COLUMN + FIELD]
    return [(4000.0, 12000.0)] if "bottom" in name else [(0.0, 3000.0)]  # sheet y = -X


def test_every_family_is_centred_on_its_strip_and_spread_over_it():
    """In Revit the RFT_ADD family draws its own bar, words and distribution line round its centre: each
    family stands at its strip's middle and spreads over the strip, no further."""
    out = draw()
    for name in ("bottom plan M11", "top plan M11", "bottom plan M22", "top plan M22"):
        v = view(out, f"Deck - {name}")
        vertical = "M11" in name
        k = 0 if vertical else 1  # across the bars on the sheet
        fams = families(v)
        assert fams
        for f in fams:
            p = params(f)
            D = p["Distribution"]["mm"]
            c = f["at"][k]
            assert f["align"] == "center"
            assert (c - D / 2, c + D / 2) in strips_of(name), (name, f["at"], D)
            assert f["expect_mm"][k] == D  # the size across the bars Revit is told to expect
            line = bar_line(f)
            assert line["a"][k] == line["b"][k] == c  # its bar in the middle of its distribution line
            assert f["at"][1 - k] == (line["a"][1 - k] + line["b"][1 - k]) / 2
            (dist,) = [
                i
                for i in f["fallback"]
                if i["type"] == "line" and i["layer"] == "dims" and abs(i["b"][k] - i["a"][k]) == D
            ]
            assert sorted((dist["a"][k], dist["b"][k])) == [c - D / 2, c + D / 2]
    # The further layers sharing a zone keep their words clear of the family's own words (in Revit) beside
    # its bar: the family's words are FAMILY_WORDS x 2.5 mm high on paper.
    v = view(out, "Deck - bottom plan M11")
    s = v["scale"]
    band = FAMILY_WORDS * TEXT_MM * s
    for f in families(v):
        x, (u0, u1) = f["at"][0], sorted((bar_line(f)["a"][1], bar_line(f)["b"][1]))
        for (x0, y0, x1, y1), t in text_boxes([i for i in v["items"] if i["type"] == "text"], char=0.9):
            if MARK.sub("", t).startswith("ø") and y0 < u1 and u0 < y1:
                assert x1 <= x - band or x0 >= x + band, (f["at"], t)


def test_distribution_lines_of_a_strip_have_places_of_their_own_black_and_tied_to_their_bars():
    v = view(draw(), "Deck - bottom plan M11")
    h = TEXT_MM * LABEL * v["scale"]
    items = [i for i in v["items"] if i["type"] != "family"] + [i for f in families(v) for i in f["fallback"]]
    lines = [i for i in items if i["type"] == "line"]
    rings = [i for i in items if i["type"] == "circle" and i["layer"] == "dims"]
    bars = [i for i in lines if i["layer"].startswith("bar-") and i["a"][0] == i["b"][0]]
    for w0, w1 in strips_of("M11"):
        spread = [i for i in lines if sorted((i["a"][0], i["b"][0])) == [w0, w1] and i["a"][1] == i["b"][1]]
        assert spread and all(i["layer"] == "dims" for i in spread)  # black (the text layer), not grey
        n = len([b for b in bars if w0 < b["a"][0] < w1 and abs(b["b"][1] - b["a"][1]) > 2000])
        assert len(spread) == n  # one a set
        us = sorted(i["a"][1] for i in spread)
        assert all(b - a >= 1.2 * h - 1e-6 for a, b in zip(us[:-1], us[1:], strict=True))  # apart
        for i in spread:
            # Ticks at the strip's edges, a ring where its own bar crosses it.
            u = i["a"][1]
            for w in (w0, w1):
                assert any(t["a"][0] == t["b"][0] == w and t["a"][1] < u < t["b"][1] for t in lines)
            (ring,) = [r for r in rings if r["c"][1] == u and w0 < r["c"][0] < w1]
            assert any(
                b["a"][0] == ring["c"][0] and min(b["a"][1], b["b"][1]) < u < max(b["a"][1], b["b"][1])
                for b in bars
            )
    assert layer_names(DrawingSettings(), {"dims"})["dims"]["cad_layer"] == DrawingSettings().text_cad_layer


def test_bars_past_the_longest_stock_bar_are_lapped_and_stop_at_a_free_edge():
    st = DrawingSettings()
    lay = layer(2, 16, 150, 105)
    lap = 45 * 16
    # A 30 m zone: stock bars, none past 12 m, each lapped 45ø with the next, the zone shared between them.
    sets = _bar_sets([zone((-30, 0), (0, 2), [lay], "column")], "X", st)
    assert [(x["piece"], x["pieces"]) for x in sets] == [(0, 3), (1, 3), (2, 3)]
    assert all(x["L"] <= 12000 for x in sets) and len({x["run"] for x in sets}) == 1
    for a, b in zip(sets[:-1], sets[1:], strict=True):
        assert a["bar"][1] - b["bar"][0] >= lap and a["span"][1] == b["span"][0]
    assert sets[0]["span"][0] == -30000 and sets[-1]["span"][1] == 0
    assert sets[0]["bar"][0] <= -30000 - lap and sets[-1]["bar"][1] >= lap
    # Nothing to lap into at a free edge of the slab: the bar stops at the cover; the other end laps on.
    (x,) = _bar_sets([zone((0, 2), (-8.4, 0), [lay])], "Y", st, free=(-8400.0, 8400.0), cover=50.0)
    assert x["bar"][0] == -8350 and x["bar"][1] >= lap and x["L"] % 100 == 0
    sets = _bar_sets([zone((0, 2), (-8.4, 8.4), [lay])], "Y", st, free=(-8400.0, 8400.0), cover=50.0)
    assert len(sets) == 2 and sets[0]["bar"][0] == -8350 and sets[1]["bar"][1] == 8350
    assert sets[0]["bar"][1] - sets[1]["bar"][0] >= lap and all(x["L"] <= 12000 for x in sets)
    # On the plans: no family past a stock bar; bars in Y direction (no beam along the deck's sides) end
    # at the cover, and the 16.8 m bars of the top are two, lapped, their ends marked.
    out = draw()
    for v in out["views"]:
        for f in families(v) if v["element"] == "Deck" else []:
            assert params(f)["L"]["mm"] <= 12000, v["name"]
    for name in ("bottom plan M22", "top plan M22"):
        v = view(out, f"Deck - {name}")
        lines = [bar_line(f) for f in families(v)] + [
            i for i in v["items"] if i["type"] == "line" and i["layer"].startswith("bar-")
        ]
        assert all(-8350 <= i["a"][0] <= 8350 and -8350 <= i["b"][0] <= 8350 for i in lines)
        assert any("free edge (Y -8.40, +8.40 m) the bars stop at the cover" in c for c in v["caption"])
    v = view(out, "Deck - top plan M22")
    comments = sorted(params(f)["Comments"]["text"] for f in families(v))
    assert comments == ["TY01, 20 bars, L1, bar 1 of 2", "TY02, 20 bars, L1, bar 2 of 2"]
    ticks = [
        i for i in v["items"] if i["type"] == "line" and i["layer"] == "bar-16" and i["a"][0] == i["b"][0]
    ]
    assert sorted(i["a"][0] for i in ticks if i["a"][1] < 1500 < i["b"][1]) == [-450.0, 450.0]


def bottom_bars_at(v: dict, x: float, h: float = 300.0) -> dict[float, set[float]]:
    """The heights of the bottom bars along a long section where they pass x on the sheet, by Ø."""
    out: dict[float, set[float]] = {}
    for i in v["items"]:
        if i["type"] == "line" and i["layer"].startswith("bar-") and i["a"][0] != i["b"][0]:
            (xa, ya), (xb, yb) = sorted((i["a"], i["b"]))
            if xa <= x <= xb and max(ya, yb) < h:
                out.setdefault(float(i["layer"][4:]), set()).add(
                    round(ya + (yb - ya) * (x - xa) / (xb - xa), 1)
                )
    return out


def test_bottom_bars_are_cranked_over_a_pile_head_only_where_they_would_meet_it():
    # Over the pile heads at X -5 and -10 the column strip's bottom has five layers (60 to 255): cranked
    # clear of the head (100 into the slab, 25 clear) the lowest two would run into the third. No room:
    # drawn as they are, the congestion noted. At X -15 only the mesh is in the way: cranked over the head.
    v = view(draw(), "Deck - slab reinforcement at piles strip")
    tops = {395.0, 445.0, 495.0, 540.0}
    for i in v["items"]:
        if i["type"] == "line" and i["layer"].startswith("bar-") and i["a"][0] != i["b"][0]:
            for y in (i["a"][1], i["b"][1]):
                assert y < 300 or y in tops, i  # never a bottom bar in the top bars
    assert {"CONGESTED: BOTTOM BARS NOT", "CRANKED OVER THE PILE HEAD"} <= set(words(v))
    for x in ("-5.00", "-10.00"):
        assert any(c.startswith(f"CONGESTION at the pile head at X {x} m") for c in v["caption"])
    assert not any("X -15.00" in c for c in v["caption"])
    assert bottom_bars_at(v, 5000)[20] == {60.0} and bottom_bars_at(v, 15000)[20] == {135.0}
    assert {
        i["c"][1]
        for i in v["items"]
        if i["type"] == "bar" and i["d"] == 16 and abs(i["c"][0] - 15000) < 500 and i["c"][1] < 300
    } == {155.0}
    # With the third layer higher up (255) there is room: the mesh both ways and the first layer cranked,
    # each keeping its spacing over the one under it; the layer that clears the head stays where it is.
    data = deck()
    for z in data["slabs"][0]["faces"][0]["zones"]:
        z["layers"] = [lay for lay in z["layers"] if lay["layer"] < 4]
        for lay in z["layers"]:
            if lay["layer"] == 3 and lay["bars"][0]["diameter_mm"] == 25:
                lay["above_soffit_mm"] = 255.0
    v = view(draw(data), "Deck - slab reinforcement at piles strip")
    assert "CONGESTED: BOTTOM BARS NOT" not in words(v)
    assert any("the layers that clear it stay" in c for c in v["caption"])
    for px, l3 in ((5000, {255.0}), (10000, set())):  # the third layer: X -8..-4, past the head at -10
        at = bottom_bars_at(v, px)
        assert at[20] == {135.0} and at[25] == {180.0} | l3  # 75 up: 25 over the head; L3 at its height
        dots = {
            i["c"][1]
            for i in v["items"]
            if i["type"] == "bar" and i["d"] == 16 and abs(i["c"][0] - px) < 500 and i["c"][1] < 300
        }
        assert dots == {155.0}  # the mesh in Y direction between them, its 2 mm over the first kept
    # Every bottom bar over a head clears it.
    for i in v["items"]:
        if i["type"] == "line" and i["layer"].startswith("bar-") and i["a"][0] != i["b"][0]:
            (xa, ya), (xb, yb) = sorted((i["a"], i["b"]))
            for px in (5000, 10000, 15000):
                if xa < px + 500 and px - 500 < xb and max(ya, yb) < 300:
                    assert min(ya, yb) - float(i["layer"][4:]) / 2 >= 125 - 1e-6, i


def test_the_typical_connection_shows_the_links_of_the_zone_at_the_pile():
    data = deck()
    # The first zone (rear) has lighter links; the pile's heads are mostly in the second.
    data["slabs"][0]["links"] = [
        {"x_m": [-20, -12], "y_m": [-8.4, 8.4], "diameter_mm": 12, "sx_mm": 300.0, "sy_mm": 300.0},
        {"x_m": [-12, 0], "y_m": [-8.4, 8.4], "diameter_mm": 20, "sx_mm": 150.0, "sy_mm": 150.0},
    ]
    v = view(draw(data), "Deck - section at Pile(1)")
    assert "SHEAR LINKS ø20 @150" in words(v)
    assert any(
        c.startswith("Shear links ø20 @ 150 (X) x 150 (Y), the zone at Pile(1)'s heads") for c in v["caption"]
    )
    links = [
        i
        for i in v["items"]
        if i["type"] == "line" and i["a"][0] == i["b"][0] and i["layer"].startswith("bar-")
    ]
    assert any(i["layer"] == "bar-20" for i in links) and not any(i["layer"] == "bar-12" for i in links)
    assert text_overlaps(v["items"]) == []


def test_each_set_of_additional_bars_has_its_mark_on_the_plan_the_long_section_and_the_table():
    out = draw()
    plan = view(out, "Deck - top plan M11")
    marks = {t["text"][:4] for t in texts(plan) if MARK.match(t["text"])}
    comments = {params(f)["Comments"]["text"][:4] for f in families(plan)}
    assert marks and comments <= marks and all(m.startswith("TX") for m in marks)
    table = view(out, "Deck - bar marks")
    assert table["group"] == "slab"
    cells = [t["text"] for t in texts(table)]
    assert "TOP BARS IN X DIRECTION (M11)" in cells and "BOTTOM BARS IN X DIRECTION (M11)" in cells
    assert marks <= set(cells)  # every mark on the plan is in the table
    # The long section at the piles strip names the bars it cuts by the plans' marks.
    cut = view(out, "Deck - slab reinforcement at piles strip")
    in_cut = {t["text"][:4] for t in texts(cut) if MARK.match(t["text"])}
    assert in_cut and in_cut <= set(cells)
    assert {m for m in in_cut if m.startswith("TX")} <= marks


def test_a_wide_edge_beam_is_drawn_on_the_slab_plans():
    data = deck()
    data["beams"][0].update(width_mm=4500.0, centre_m=2.25)  # the front beam X 0 to 4.5, wider than 3 m
    out = draw(data)
    for name in ("bottom plan M11", "top plan M11", "bottom plan M22", "top plan M22"):
        v = view(out, f"Deck - {name}")
        rects = [i for i in v["items"] if i["type"] == "rect" and i["layer"] == "concrete"]
        corners = {tuple(plan_pt(0, -8400)), tuple(plan_pt(4500, 8400))}
        assert any({tuple(i["a"]), tuple(i["b"])} == corners for i in rects), name
        assert {"FRONT BEAM", "REAR BEAM"} <= set(words(v)), name


def test_no_words_on_a_plan_are_written_over_a_pile_head():
    out = draw()
    for name in ("bottom plan M11", "top plan M11", "bottom plan M22", "top plan M22"):
        v = view(out, f"Deck - {name}")
        piles = [i for i in v["items"] if i["type"] == "circle" and i["layer"] == "concrete"]
        assert len(piles) == 9
        for (x0, y0, x1, y1), t in text_boxes(v["items"], char=0.9):
            for p in piles:
                (cx, cy), r = p["c"], p["r"]
                nx, ny = min(max(cx, x0), x1), min(max(cy, y0), y1)  # the box's point nearest the centre
                assert math.hypot(nx - cx, ny - cy) >= r, (name, t, p["c"])


def test_a_leaders_words_stay_in_their_own_strip():
    # Three strips of 1.2 m side by side, each with three further layers that find no room by their bar.
    data = deck()
    face = data["slabs"][0]["faces"][2]
    ys = (-1.2, 0.0, 1.2)
    face["zones"] = [
        zone(
            (-4, 0),
            (y, y + 1.2),
            [face["mesh"]["layers"][0], *(layer(n, 25, 150, 495 - 50 * (n - 2)) for n in (2, 3, 4))],
            "column",
        )
        for y in ys
    ]
    v = view(draw(data), "Deck - top plan M11")
    assert text_overlaps(v["items"]) == []
    # Each strip's sets numbered on from its family's (the strip's first layer), the strip at its middle.
    strips = sorted((int(params(f)["Comments"]["text"][2:4]), f["at"][0]) for f in families(v))
    assert [c for _, c in strips] == pytest.approx([(y + 0.6) * 1000 for y in ys])
    labelled = 0
    for (x0, _, x1, _), t in text_boxes(v["items"], char=0.9):
        if MARK.match(t):
            n = int(t[2:4])
            c = max((m, c) for m, c in strips if m <= n)[1]
            assert c - 600 - 1 <= x0 and x1 <= c + 600 + 1, t  # in the strip across the bars
            labelled += 1
    assert labelled == 9


def test_the_cuts_and_the_typical_connection_are_at_the_slabs_own_piles():
    data = deck()
    rows = [{**r, "bar_top_m": 3.0, "leg_m": 0.5} for r in data["piles"][0]["runs"][0]["rows"]]
    conn = {"host": "Deck", "host_kind": "slab", "host_top_m": 3.1, "host_soffit_m": 2.5, "shape": "L"}
    for q in data["piles"][0]["positions"]:
        q["connection"] = {**conn, "rows": rows}
    # A larger pile under the rear beam, off the slab's pile lines (a beam's, not the slab's), and one under
    # the slab with no connection to it in the results.
    beam_piles = copy.deepcopy(data["piles"][0])
    beam_piles.update(element="Pile(2)", diameter_mm=1500.0, positions=[{"x": -21.0, "y": 2.1}])
    beam_piles["positions"][0]["connection"] = {**conn, "host": "Rear Beam", "rows": rows}
    loose = copy.deepcopy(data["piles"][0])
    loose.update(element="Pile(3)", diameter_mm=1200.0, positions=[{"x": -12.5, "y": 6.3}])
    data["piles"] += [beam_piles, loose]
    out = draw(data)
    at = view(out, "Deck - slab reinforcement at piles strip")
    between = view(out, "Deck - slab reinforcement between piles strips")
    assert at["caption"][0].startswith(
        "Cut in X direction through the column strip on the pile line Y +0.00 m"
    )
    assert between["caption"][0].startswith(
        "Cut in X direction through the field strip at Y -2.10 m, between the pile lines Y -4.20 and +0.00 m"
    )
    # The typical connection at the pile joined to the slab: its bars up into it, to their top.
    names = [v["name"] for v in out["views"] if " - section at " in v["name"]]
    assert names == ["Deck - section at Pile(1)"]
    v = view(out, "Deck - section at Pile(1)")
    ups = [i for i in v["items"] if i["type"] == "line" and i["layer"] == "bar-32" and i["a"][0] == i["b"][0]]
    assert ups and max(i["b"][1] for i in ups) == pytest.approx(500.0)
    assert not any("CHECK" in w for w in words(v) + v["caption"])
    # No pile of the slab joined to it: the largest of its own drawn, its bars not, and said so.
    for p in data["piles"]:
        for q in p["positions"]:
            q.pop("connection", None)
    v = view(draw(data), "Deck - section at Pile(3)")
    assert not any(i["type"] == "line" and i["layer"] == "bar-32" for i in v["items"])
    note = [t for t in texts(v) if t["text"] == "CHECK: NO CONNECTION OF THE PILES TO"]
    assert note and note[0]["h"] >= TEXT_MM * 1.0 * v["scale"] - 1e-6
    assert any(c.startswith("CHECK: no pile under Deck has its connection to it") for c in v["caption"])


def test_strips_that_overlap_have_their_widths_on_rows_of_their_own():
    # An older bar file: column strips of close pile lines overlapping, a field strip over them.
    data = deck()
    face = data["slabs"][0]["faces"][2]
    m = face["mesh"]["layers"][0]
    face["zones"] = [
        zone((-4, 0), (-3.3, -1.1), [m, layer(2, 25, 150, 495)], "field"),
        zone((-4, 0), (-1.1, 1.1), [m, layer(2, 25, 150, 495)], "column"),
        zone((-4, 0), (0.5, 2.7), [m, layer(2, 20, 150, 495)], "column"),
        zone((-4, 0), (-0.3, 1.7), [m, layer(2, 16, 300, 495)], "field"),
    ]
    v = view(draw(data), "Deck - top plan M11")
    dims = [i for i in v["items"] if i["type"] == "dim" and i["a"][1] == i["b"][1] and i["a"][1] > 20000]
    rows: dict[float, list[tuple[float, float]]] = {}
    for i in dims:
        rows.setdefault(i["a"][1], []).append(tuple(sorted((i["a"][0], i["b"][0]))))
    assert len(rows) == 3 and sorted(len(r) for r in rows.values()) == [1, 1, 2]
    for r in rows.values():  # none overlapping another on its row
        r.sort()
        assert all(a[1] <= b[0] + 1 for a, b in zip(r[:-1], r[1:], strict=True))
    assert text_overlaps(v["items"]) == []


def test_bars_in_x_and_y_direction_at_overlapping_depths_are_flagged_for_checking():
    # The deck's bottom bars in Y direction (ø12 at 110) sit in its bars in X direction (ø25 and ø16 at
    # 105), as do its top ones: the design's depths, not the drawing's, but the drawing says so.
    v = view(draw(), "Deck - slab reinforcement at piles strip")
    notes = [t for t in texts(v) if t["text"] == "CHECK: BARS IN X AND Y DIRECTION"]
    assert len(notes) == 2 and all(t["h"] >= TEXT_MM * 1.0 * v["scale"] - 1e-6 for t in notes)  # top, bottom
    assert "bottom: in X direction ø25 at 105 and in Y direction ø12 at 110, 12 mm overlap" in " ".join(
        v["caption"]
    )
    # Layers clear of each other: nothing to check.
    data = deck()
    data["slabs"][0]["faces"][1]["zones"][0]["layers"][1]["above_soffit_mm"] = 130.0
    data["slabs"][0]["faces"][3]["zones"][0]["layers"][1]["above_soffit_mm"] = 466.0
    out = draw(data)
    for name in ("at piles strip", "between piles strips"):
        v = view(out, f"Deck - slab reinforcement {name}")
        assert not any("CHECK" in w for w in words(v) + v["caption"]), name


def test_a_shear_link_zones_words_stay_off_the_piles():
    # The fixture's two zones each have a pile at their middle (X -15 and X -5, Y 0).
    v = view(draw(deck()), "Deck - shear links")
    piles = [i for i in v["items"] if i["type"] == "circle"]
    labels = [t for t in texts(v) if t["text"].startswith("SHEAR LINKS")]
    assert len(labels) == 2 and piles
    for t in labels:
        x0, y0, x1, y1 = text_boxes([t], char=0.9)[0][0]
        for c in piles:
            (cx, cy), r = c["c"], c["r"]
            nx, ny = min(max(cx, x0), x1), min(max(cy, y0), y1)
            assert (nx - cx) ** 2 + (ny - cy) ** 2 >= r * r, (t["text"], c["c"])
    assert text_overlaps(v["items"]) == []
