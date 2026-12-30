"""Slab drawings as the office's SC-201: plans with the berth left to right and the sea at the bottom, the
additional bars by the RFT_ADD families (HL / VL by their direction on the sheet), zones of a strip with
the same bars merged into longer bars, labels that never overlap, and the long sections at a piles strip
and between piles strips."""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import pytest

from triton.drawings import _bar_sets, from_cages, plan_pt, text_overlaps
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


def words(v: dict) -> list[str]:
    return [t["text"] for t in texts(v)]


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
    l1 = [params(f) for f in middle if params(f)["Top No."]["n"] == 2 and params(f)["Diameter"]["mm"] == 25]
    (p,) = l1  # rows X -12..-8 and -8..-4 merged
    assert p["L"]["mm"] == math.ceil((8000 + 2 * 45 * 25) / 100) * 100
    assert p["Distribution"]["mm"] == pytest.approx(2200)
    assert "C.S." in p["Comments"]["text"]
    # Its other layers (only in X -8..-4) and the other bars (X -4..0) stay their own sets.
    others = sorted((params(f)["Top No."]["n"], params(f)["L"]["mm"]) for f in middle if params(f) is not p)
    assert (3, 6300.0) in others and (4, 6300.0) in others and (5, 6300.0) in others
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
    for f in families(v):
        lines = [i for i in f["fallback"] if i["type"] == "line" and i["layer"] == "dims"]
        assert len(lines) == 2  # the leader: under the words and on to the bar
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
