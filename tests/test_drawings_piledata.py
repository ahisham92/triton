"""What the pile sheets take from the design: bar ends at the toe, rings inside the chosen links, the casing,
designs that did not pass, twin positions and inner rings' L legs (small synthetic designs)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from triton.design.export import pile_cages
from triton.drawings import from_cages
from triton.project import DrawingSettings

SAMPLE = json.loads((Path(__file__).parent / "data" / "sample_cages.json").read_text("utf-8"))


def data() -> dict:
    return json.loads(json.dumps(SAMPLE))


def views(d: dict, element: str = "Pile(1)") -> list[dict]:
    return [v for v in from_cages(d, DrawingSettings())["views"] if v["element"] == element]


def texts(v: dict) -> list[str]:
    out = []
    for i in v["items"]:
        for j in [i] + (i.get("fallback") or []):
            if j["type"] == "text":
                out.append(j["text"])
    return out


def ring(count: int, phi: float, radius: float) -> dict:
    return {"count": count, "diameter": phi, "radius": radius}


def pile_result(
    runs: list[dict] | None = None,
    link: float = 10.0,
    chosen: float | None = None,
    toe: float = -20.0,
    head: float = 2.0,
    **extra,
) -> dict:
    """A pile's design result as the runner keeps it: a 1200 pile, cover 75, its rings placed for ``link``,
    the shear design's link ``chosen``; one run from the head to the toe unless ``runs`` are given."""
    rings = [ring(20, 32, 600 - 75 - link - 16), ring(20, 25, 600 - 75 - link - 32 - 40 - 12.5)]
    cage = {"label": "20ø32+20ø25", "rings": rings}
    p = {
        "element": "Pile(1)",
        "arrangement": cage,
        "passed": True,
        "utilisation": 0.9,
        "section": {
            "diameter_mm": 1200.0,
            "cover_mm": 75.0,
            "link_diameter_mm": link,
            "head_level_m": head,
            "toe_level_m": toe,
        },
        "positions": [[0.0, 0.0], [0.0, 4.0]],
        "count": 2,
        "shear": {
            "link_diameter_mm": chosen or link,
            "zones": [{"top": head, "bottom": toe - 0.04, "spacing_mm": 150.0, "link": "Ø12 @ 150"}],
        },
    }
    if runs is not None:
        p["curtailment"] = {"splice": "lap", "runs": runs}
    p.update(extra)
    return p


def run(top: float, bottom: float, lap: float, length: float, rings: list[dict] | None = None) -> dict:
    rs = rings or [ring(20, 32, 499.0)]
    return {
        "top": top,
        "bottom": bottom,
        "cage": {"label": "", "rings": rs},
        "lap_below_m": [lap] * len(rs),
        "bar_lengths_m": [length] * len(rs),
    }


# --- PILE-07: the bars stop the cover short of the toe -------------------------------------------------


def test_the_lowest_bars_stop_the_cover_above_the_toe():
    # The design's runs are on a 50 mm grid from the head: the last one may end up to 50 mm below the toe.
    runs = [run(2.056, -4.694, 1.45, 8.2), run(-4.694, -20.044, 0.0, 15.35)]
    (p,) = pile_cages("x", {"piles": [pile_result(runs)]})["piles"]
    last = p["runs"][-1]
    (row,) = last["rows"]
    assert last["bottom_m"] == -20.0  # the run (and its section's caption) to the toe, not below it
    assert row["bar_bottom_m"] == pytest.approx(-20.0 + 0.075)
    assert row["bar_length_m"] == 15.23  # 15.231, to the cm below
    assert p["link_zones"][0]["bottom_m"] == pytest.approx(-19.925)  # the spiral stops with the bars
    first = p["runs"][0]["rows"][0]
    assert first["bar_bottom_m"] == pytest.approx(-4.694 - 1.45) and first["bar_length_m"] == 8.2
    # Drawn so: no bar line below the cover over the toe, and section B's caption to the toe.
    v = from_cages(pile_cages("x", {"piles": [pile_result(runs)]}), DrawingSettings())["views"]
    el = next(x for x in v if x["name"] == "Pile(1) - elevation")
    bars = [i for i in el["items"] if i["type"] == "line" and i["layer"].startswith("bar-")]
    assert min(min(i["a"][1], i["b"][1]) for i in bars) >= -19925 - 1
    sec = next(x for x in v if x["name"] == "Pile(1) - section B")
    assert any("to -20.00" in c for c in sec["caption"]) and not any("-20.04" in c for c in sec["caption"])


def test_a_pile_in_one_run_keeps_its_end_cover_and_real_length_into_its_host():
    p = pile_result()  # not curtailed: one run, head to toe
    conn = {
        "host": "Deck",
        "host_kind": "slab",
        "host_top_m": 3.0,
        "host_soffit_m": 2.0,
        "shape": "straight",
        "rows": [
            {"count": r["count"], "diameter_mm": r["diameter"], "bar_top_m": 2.9, "anchor_top_m": 2.0}
            | {"up_m": 0.9, "leg_m": 0.0, "short_m": 0.1, "bar_length_m": 21.9}
            for r in p["arrangement"]["rings"]
        ],
    }
    p["connections"] = [conn, conn]
    (out,) = pile_cages("x", {"piles": [p]})["piles"]
    rows = out["runs"][0]["rows"]
    assert all(r["bar_bottom_m"] == pytest.approx(-19.925) for r in rows)
    assert all(r["bar_length_m"] == 21.92 for r in rows)  # 22.0 - 0.075, to the cm below
    # The connection kept with the design took the toe to the toe: its L= follows the bar file.
    got = out["positions"][0]["connection"]["rows"]
    assert all(r["bar_length_m"] == pytest.approx(21.92 - 0.1) for r in got)
    assert out["connections"][0]["rows"][0]["bar_length_m"] == pytest.approx(21.82)


# --- PILE-08: the rings inside the links the shear design chose -----------------------------------------


@pytest.mark.parametrize("chosen", [10.0, 12.0, 16.0])
def test_the_rings_sit_inside_the_chosen_links_with_the_cover(chosen):
    (p,) = pile_cages("x", {"piles": [pile_result(chosen=chosen)]})["piles"]
    assert p["link_diameter_mm"] == chosen
    outer, inner = p["runs"][0]["rows"]
    # The outer bars touch the links' inside face: 600 - cover 75 - link - ø32/2.
    assert outer["radius_mm"] == pytest.approx(600 - 75 - chosen - 16)
    assert outer["radius_mm"] - inner["radius_mm"] == pytest.approx(16 + 40 + 12.5)  # the row gap kept
    hoop = p["runs"][0]["inner_link_hoops_mm"][0]
    assert hoop / 2 == pytest.approx(inner["radius_mm"] + 12.5 + chosen / 2)
    cages = pile_cages("x", {"piles": [pile_result(chosen=chosen)]})
    (sec,) = [v for v in views(cages) if "section" in v["name"]]
    fam = next(i for i in sec["items"] if i["type"] == "family")
    # The bars drawn are where the Round Col family puts them from its cover and stirrup size.
    params = {q["names"]: q for q in fam["params"]}
    assert params["DAR_STIRRUP DIAMETER"]["mm"] == chosen and params["DAR_COVER"]["mm"] == 75
    bars = [i for i in fam["fallback"] if i["type"] == "bar" and i["d"] == 32]
    spiral = next(i for i in fam["fallback"] if i["type"] == "circle" and i["layer"] == f"bar-{chosen:g}")
    r_bar = max(abs(complex(*b["c"])) for b in bars)
    assert r_bar + 16 == pytest.approx(spiral["r"] - chosen / 2, abs=0.2)  # bar on the links, no overlap


# --- PILE-04: the steel casing ---------------------------------------------------------------------------


def cased(structural: bool = True) -> dict:
    p = pile_result([run(2.0, -2.0, 1.0, 5.0), run(-2.0, -20.0, 0.0, 18.0)])
    p["section"]["casing_m"] = [-1.2, 2.0]
    if structural:
        tube = {"passed": True, "section": {"diameter_mm": 1200.0, "thickness_mm": 16.0, "grade": "S355"}}
        p["casing"] = {"top": 2.0, "bottom": -1.2, "tube": tube, "note": ""}
    return p


def test_the_casing_is_in_the_bar_file_with_its_wall_where_the_design_gives_it():
    (p,) = pile_cages("x", {"piles": [cased()]})["piles"]
    assert p["casing"] == {
        "bottom_m": -1.2,
        "top_m": 2.0,
        "thickness_mm": 16.0,
        "grade": "S355",
        "structural": True,
    }
    (q,) = pile_cages("x", {"piles": [cased(structural=False)]})["piles"]
    assert q["casing"]["thickness_mm"] is None and not q["casing"]["structural"]
    assert "casing" not in pile_cages("x", {"piles": [pile_result()]})["piles"][0]


def test_the_casing_is_drawn_marked_and_named_on_the_elevation_and_the_sections_it_cuts():
    vs = views(pile_cages("x", {"piles": [cased()]}))
    el = next(v for v in vs if v["name"] == "Pile(1) - elevation")
    words = texts(el)
    assert "TOP OF STEEL CASING" in words and "BOTTOM OF STEEL CASING" in words
    assert "STEEL CASING" in words and "t= 16 S355" in words
    # Its wall each side of the pile, from its bottom to its top (0.5 mm on paper at the least).
    walls = [
        i
        for i in el["items"]
        if i["type"] == "line"
        and i["layer"] == "concrete"
        and i["a"][0] == i["b"][0]
        and abs(i["a"][0]) > 600
    ]
    assert {round(abs(i["a"][0])) for i in walls} >= {625}
    tall = [i for i in walls if abs(i["a"][0]) == 625]
    assert min(min(i["a"][1], i["b"][1]) for i in tall) == pytest.approx(-1200)
    assert max(max(i["a"][1], i["b"][1]) for i in tall) == pytest.approx(2000)
    assert "steel casing from -1.20 to +2.00, t= 16 mm S355" in " ".join(el["caption"])
    sec = next(v for v in vs if v["name"] == "Pile(1) - section A")  # cut inside the casing
    assert any(i["type"] == "circle" and i["r"] == pytest.approx(616) for i in sec["items"])
    assert "STEEL CASING t= 16 S355" in texts(sec)
    # Every word on the sheet at least 2.5 mm high.
    assert all(
        i["h"] >= 2.5 * v["scale"] - 0.1
        for v in (el, sec)
        for i in v["items"]
        if i["type"] == "text" and "CASING" in i["text"]
    )


def test_a_casing_without_its_wall_in_the_design_is_flagged_to_check():
    vs = views(pile_cages("x", {"piles": [cased(structural=False)]}))
    el = next(v for v in vs if v["name"] == "Pile(1) - elevation")
    assert "t: CHECK" in texts(el)
    assert "CHECK its wall thickness" in " ".join(el["caption"])


def test_a_section_below_the_casing_has_none():
    vs = views(pile_cages("x", {"piles": [cased()]}))
    a, b = (next(v for v in vs if v["name"] == f"Pile(1) - section {k}") for k in "AB")
    assert "STEEL CASING t= 16 S355" in texts(a) and not any("CASING" in t for t in texts(b))
