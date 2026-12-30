"""A beam's bars on its drawings: each bar counted with the face the design gives it (a third layer of
additional bars with the bottom bars, however far in it sits), the transverse bars drawn in section A-A
where the design takes them, bars that overlap noted, and the pile head's gap words clear of the stubs
(synthetic beams on the sample file)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from test_drawings_layout import section

from triton.design.export import _beam_bars
from triton.drawings import CHAR_W, from_cages
from triton.project import DrawingSettings

SAMPLE = json.loads((Path(__file__).parent / "data" / "sample_cages.json").read_text("utf-8"))


def views(data: dict) -> dict[str, dict]:
    return {v["name"]: v for v in from_cages(data, DrawingSettings())["views"]}


def words(v: dict) -> list[str]:
    return [t["text"] for t in v["items"] if t["type"] == "text"]


def cage() -> dict:
    """A 2000 x 1600 beam's cage as the design gives it: 19ø25 at the top, 2 x 24ø25 at the bottom and 2
    more ø25 in a third layer 140 mm in from the outermost (70 mm layers), 2 x 11ø20 at the sides (the
    lowest of them 20 mm from the third layer's bars: they overlap)."""
    ys = [-921.5 + i * 1843.0 / 23 for i in range(24)]
    top = [[-921.5 + i * 1843.0 / 18, 721.5, 25] for i in range(19)]
    bottom = (
        [[y, -721.5, 25] for y in ys]
        + [[y, -651.5, 25] for y in ys]
        + [[-921.5, -581.5, 25], [921.5, -581.5, 25]]
    )
    zs = [-601.2 + i * 120.24 for i in range(11)]
    sides = [[924.0, z, 20] for z in zs] + [[-924.0, z, 20] for z in zs]
    return {
        "bars": top + bottom + sides,
        "top": {"count": 19, "phi": 25},
        "bottom": {"count": 50, "phi": 25},
        "side": {"count": 11, "phi": 20},
    }


def with_cage(bars: list[dict]) -> dict:
    data = copy.deepcopy(SAMPLE)
    data["beams"][0]["bars"] = bars
    return data


def test_the_bar_file_gives_each_beam_bar_its_face():
    bars = _beam_bars(cage())
    assert [b["face"] for b in bars] == ["top"] * 19 + ["bottom"] * 50 + ["side"] * 22
    assert bars[0] == {"y_mm": -921.5, "z_mm": 721.5, "diameter_mm": 25, "face": "top"}
    # Counts that do not account for the bars that way: no face (the drawings go by z, as before).
    odd = {**cage(), "side": {"count": 10, "phi": 20}}
    assert not any("face" in b for b in _beam_bars(odd))


def test_a_third_layer_counts_with_its_face_not_as_side_bars():
    vs = views(with_cage(_beam_bars(cage())))
    sec, elev = vs["Front Beam - section"], vs["Front Beam - elevation part 1"]
    for v in (sec, elev):
        assert {"19ø25 (TOP)", "50ø25 (BOTTOM, 3 LAYERS)", "2 x 11ø20 (SIDES)"} <= set(words(v))
    # Three bottom layers drawn on the elevation (and the side bars' laps for ø20, 45ø: 900).
    assert "LAPS 900" in words(elev)
    # The side bar and the third layer's bar that overlap, noted on the section (both sides as one).
    note = next(c for c in sec["caption"] if c.startswith("Bars that overlap"))
    assert "ø25 (y ±922, z -582) and ø20 (y ±924, z -601)" in note
    # A bar file without faces (an older one): by z, as before.
    plain = [{k: v for k, v in b.items() if k != "face"} for b in _beam_bars(cage())]
    assert "48ø25 (BOTTOM, 2 LAYERS)" in words(views(with_cage(plain))["Front Beam - section"])


def test_transverse_bars_drawn_in_section_where_the_design_takes_them():
    data = copy.deepcopy(SAMPLE)
    v = views(data)["Front Beam - section"]
    # Top: ø25 @100 in 2 layers inside the top bars (ø25 at z 721.5): z 696.5, then 50 mm in (25 + max(25,
    # ø)); bottom ø25 @175 inside the bottom bars' first layer.
    lines = [
        i for i in v["items"] if i["type"] == "line" and i["layer"] == "bar-25" and i["a"][1] == i["b"][1]
    ]
    zs = sorted(i["a"][1] for i in lines)
    assert zs == [-696.5, 646.5, 696.5]
    assert all(abs(i["a"][0]) > 900 and abs(i["b"][0]) > 900 for i in lines)  # across inside the links
    assert {"ø25 @100 TRANSVERSE (TOP, 2 LAYERS)", "ø25 @175 TRANSVERSE (BOTTOM)"} <= set(words(v))
    labels = [t for t in v["items"] if t["type"] == "text" and "TRANSVERSE" in t["text"]]
    assert all(t["h"] >= 2.5 * v["scale"] for t in labels)  # at least 2.5 mm on paper
    assert not any("cross other bars" in c for c in v["caption"])
    # ø32 under the bottom bars' first layer reaches into their second (50 mm in): noted, to be checked.
    data["beams"][0]["transverse"]["bottom"]["diameter_mm"] = 32
    v = views(data)["Front Beam - section"]
    note = next(c for c in v["caption"] if "cross other bars" in c)
    assert "bottom layer 1 (z -693) with the longitudinal bars at z -672" in note


def _box(t: dict) -> tuple[float, float, float, float]:
    w = CHAR_W * t["h"] * len(t["text"])
    x, y = t["at"]
    return (x, y, x + w, y + t["h"])


def _hit(a: tuple[float, ...], b: tuple[float, ...]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def test_the_pile_heads_gap_words_keep_clear_of_the_next_stub():
    """Piles 1400 apart under the rear beam, their heads 900 below its soffit: the head's level and the
    gap's dimension go where no stub (or section mark) is in their way, not beside the first pile."""
    data = section()
    p2 = data["piles"][1]
    p2["head_level_m"] = 1.0  # the rear beam's soffit is +1.90 (top +3.50, 1600 deep)
    p2["positions"] = [{"x": -15.0, "y": y} for y in (-1.4, 0.0, 1.4)]
    for q in p2["positions"]:
        q["connection"] = {"host": "Rear Beam", "host_top_m": 3.5, "host_soffit_m": 1.9}
    v = views(data)["Rear Beam - elevation"]
    texts = [t for t in v["items"] if t["type"] == "text"]
    stubs = [(u - 600.0, u + 600.0) for u in (4600.0, 6000.0, 7400.0)]  # mm from the beam's start (-6 m)
    for name in ("PILE HEAD (CHECK GAP)", "+1.00"):
        b = _box(next(t for t in texts if t["text"] == name))
        assert not any(b[0] < x1 and x0 < b[2] for x0, x1 in stubs), name
    gap = next(i for i in v["items"] if i["type"] == "dim" and i["text"] == "900")
    g = _box(next(t for t in gap["fallback"] if t["type"] == "text"))
    assert not any(g[0] < x1 and x0 < g[2] for x0, x1 in stubs)
    assert not any(_hit(g, _box(t)) for t in texts if t["text"] == "A")
