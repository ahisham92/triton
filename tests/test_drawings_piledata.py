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
        if i["type"] == "text" and "role" not in i and "CASING" in i["text"]
    )


def test_a_casing_set_above_the_pile_head_is_cut_at_the_head():
    """A casing set to run on above the head (to the model's plate, over the pile's design face) is drawn
    and named up to the head only: nothing of the pile is left above it to case."""
    p = cased(structural=False)
    p["section"] |= {"casing_m": [-1.2, 2.6], "casing_thickness_mm": 6.0, "casing_grade": "S355"}
    (q,) = pile_cages("x", {"piles": [p]})["piles"]
    assert q["casing"]["top_m"] == 2.0 and q["casing"]["set_top_m"] == 2.6
    el = next(v for v in views(pile_cages("x", {"piles": [p]})) if v["name"] == "Pile(1) - elevation")
    assert "steel casing from -1.20 to +2.00 (cut at the pile head)" in " ".join(el["caption"])
    assert "+2.60 CD" not in texts(el)
    lines = [i for i in el["items"] if i["type"] == "line" and i["layer"] == "concrete"]
    walls = [i for i in lines if i["a"][0] == i["b"][0] and abs(i["a"][0]) == 625]  # its wall, 0.5 mm out
    assert max(max(i["a"][1], i["b"][1]) for i in walls) == pytest.approx(2000)


def test_a_casing_without_its_wall_in_the_design_is_flagged_to_check():
    vs = views(pile_cages("x", {"piles": [cased(structural=False)]}))
    el = next(v for v in vs if v["name"] == "Pile(1) - elevation")
    assert "t: CHECK" in texts(el)
    assert "CHECK its wall thickness" in " ".join(el["caption"])


def test_a_crack_only_casing_is_drawn_with_its_wall_from_the_pile_input():
    """A casing that only takes away the crack width check: its wall and grade come from the pile's input
    kept with the design, and it is named for what it does. Nothing to check."""
    p = cased(structural=False)
    p["section"] |= {"casing_thickness_mm": 16.0, "casing_grade": "S355"}
    (q,) = pile_cages("x", {"piles": [p]})["piles"]
    assert q["casing"] == {
        "bottom_m": -1.2,
        "top_m": 2.0,
        "thickness_mm": 16.0,
        "grade": "S355",
        "structural": False,
    }
    vs = views(pile_cages("x", {"piles": [p]}))
    el = next(v for v in vs if v["name"] == "Pile(1) - elevation")
    words = texts(el)
    assert ["STEEL CASING", "t= 16 S355", "(CRACK WIDTH ONLY)"] == [
        w for w in words if w in ("STEEL CASING", "t= 16 S355", "(CRACK WIDTH ONLY)")
    ]
    at = {i["text"]: i["at"] for i in el["items"] if i["type"] == "text" and "role" not in i}
    assert at["STEEL CASING"][1] > at["t= 16 S355"][1] > at["(CRACK WIDTH ONLY)"][1]  # read down
    assert not any("CHECK" in w for w in words) and "CHECK" not in " ".join(el["caption"])
    cap = " ".join(el["caption"])
    assert "steel casing from -1.20 to +2.00, t= 16 mm S355: no crack width check inside it" in cap
    sec = next(v for v in vs if v["name"] == "Pile(1) - section A")
    assert {"STEEL CASING t= 16 S355", "(CRACK WIDTH ONLY)"} <= set(texts(sec))
    assert "CHECK" not in " ".join(texts(sec) + sec["caption"])
    assert all(
        i["h"] >= 2.5 * v["scale"] - 0.1
        for v in (el, sec)
        for i in v["items"]
        if i["type"] == "text" and "role" not in i and ("CASING" in i["text"] or "CRACK" in i["text"])
    )


def test_a_section_below_the_casing_has_none():
    vs = views(pile_cages("x", {"piles": [cased()]}))
    a, b = (next(v for v in vs if v["name"] == f"Pile(1) - section {k}") for k in "AB")
    assert "STEEL CASING t= 16 S355" in texts(a) and not any("CASING" in t for t in texts(b))


# --- PILE-05 / PB-03: a design that did not pass, or lacks bars, is flagged -------------------------------


def checks(v: dict) -> list[dict]:
    """The lines of the CHECK note drawn on a view (not its caption)."""
    items = v["items"]
    at = next(
        (k for k, i in enumerate(items) if "role" not in i and str(i.get("text")).startswith("CHECK")), None
    )
    if at is None:
        return []
    out = [items[at]]
    for i in items[at + 1 :]:
        if i["type"] != "text" or "role" in i or i["at"][0] != items[at]["at"][0]:
            break
        out.append(i)
    return out


def test_a_pile_that_did_not_pass_is_drawn_with_a_check_note_and_why():
    why = [
        "No cage within the 4% steel limit carries the loads: the strongest one reaches 1.05.",
        "QP crack.",
    ]
    p = pile_result([run(2.0, -2.0, 1.0, 5.0), run(-2.0, -20.0, 0.0, 18.0)], passed=False)
    p |= {"utilisation": 1.049, "failure": why}
    (c,) = pile_cages("x", {"piles": [p]})["piles"]
    assert c["passed"] is False and c["utilisation"] == 1.049 and c["failing"] == why
    vs = views(pile_cages("x", {"piles": [p]}))
    el, a, b = vs
    for v in vs:
        (note, *more) = checks(v)
        words = " ".join(t["text"] for t in [note, *more])
        assert "DESIGN NOT PASSED, UTILISATION 1.05" in words
        assert all(t["h"] >= 2.5 * v["scale"] - 0.1 for t in [note, *more])  # 2.5 mm on paper at least
        # Over the drawing, inside its frame.
        frame = next(i for i in v["items"] if i.get("role") == "frame")
        assert frame["a"][1] < note["at"][1] < frame["b"][1] or frame["b"][1] < note["at"][1] < frame["a"][1]
    cap = " ".join(el["caption"])
    assert "CHECK: design not passed, utilisation 1.05" in cap and "strongest one reaches 1.05" in cap
    assert "QP crack" in cap
    assert "SEE NOTE BELOW" in " ".join(t["text"] for t in checks(el))
    for v in (a, b):  # the sections point to the elevation's note, with nothing more in their captions
        assert "SEE NOTE UNDER PILE(1) - ELEVATION" in " ".join(t["text"] for t in checks(v))
        assert not any("CHECK" in c for c in v["caption"])


def test_a_pile_that_passed_has_no_check():
    (c,) = pile_cages("x", {"piles": [pile_result()]})["piles"]
    assert c["passed"] is True and c["failing"] == []
    assert not any(checks(v) for v in views(pile_cages("x", {"piles": [pile_result()]})))


def test_a_king_pile_tube_that_did_not_pass_is_flagged_on_the_combi_elevation_only():
    from test_drawings_combi import cages, infill

    p = infill()
    gov = "N/Aeff + M/Weff ≤ fy/γM0"
    p["tube"] |= {"passed": False, "utilisation": 1.128, "failing": [f"governing: {gov} at -27.37 m"]}
    p |= {"passed": True, "utilisation": 0.99, "failing": []}
    out = from_cages(cages(p), DrawingSettings())["views"]
    combi = next(v for v in out if v["name"] == "Combi Wall - elevation")

    def flags(v: dict) -> str:
        return " ".join(t["text"] for t in v["items"] if t["type"] == "text" and "role" not in t)

    assert "STEEL TUBE DESIGN NOT PASSED" in flags(combi)
    assert gov in " ".join(combi["caption"])
    assert not any("DESIGN NOT PASSED" in flags(v) for v in out if v["name"] != "Combi Wall - elevation")
    # The bar file takes the tube's own check from the wall's result.
    from triton.design.export import _check

    tube = {"passed": False, "utilisation": 1.128, "governing": {"check": gov, "z": -27.37}}
    assert _check(tube)["failing"] == [f"governing: {gov} at -27.37 m"]


def test_a_beam_with_no_links_designed_says_so_where_they_go():
    shear = {"passed": False, "utilisation": None, "notes": ["Ø12 links would be closer than 75 mm."]}
    beam = {
        "element": "Front Beam",
        "kind": "front_beam",
        "along": "Y",
        "start_m": 0.0,
        "end_m": 8.0,
        "centre_m": 0.0,
        "width_mm": 2000.0,
        "depth_mm": 1500.0,
        "cover_mm": 75.0,
        "cage": {"label": "", "bars": [[y, z, 25] for y in (-900, 900) for z in (-650, 650)]},
        "shear": shear,
        "passed": False,
        "utilisation": 1.0,
    }
    (b,) = pile_cages("x", {"beams": [beam]})["beams"]
    assert b["links"] is None and b["passed"] is False
    assert b["failing"] == [
        "shear check not passed: Ø12 links would be closer than 75 mm.",
        "no links in the design results, none drawn",
    ]
    d = data()
    d["beams"][0] |= {"links": None, "passed": False, "utilisation": 1.0, "failing": b["failing"]}
    out = [v for v in from_cages(d, DrawingSettings())["views"] if v["element"] == "Front Beam"]
    for v in out:
        words = texts(v)
        assert "NO LINKS DESIGNED: CHECK" in words and checks(v), v["name"]
        assert not any(w.startswith("LINKS ø") for w in words)
        assert all(
            i["h"] >= 2.5 * v["scale"] - 0.1
            for i in v["items"]
            if i["type"] == "text" and "role" not in i and "NO LINKS" in i["text"]
        )
        assert all(i["h"] >= 2.5 * v["scale"] - 0.1 for i in checks(v))
    first = " ".join(out[0]["caption"])
    assert "CHECK: design not passed: shear check not passed: Ø12 links would be closer than 75 mm" in first
    # A beam that passed with its links: no note.
    assert not any(checks(v) for v in views(data(), "Front Beam"))


# --- PILE-09 / PB-08: twin positions (the model's twin nodes) are one pile --------------------------------


def with_twin_king_piles() -> dict:
    """The sample section with a combi wall's king piles under its front beam, one read twice 10 mm apart."""
    from test_drawings_combi import infill

    d = data()
    p = infill()
    conn = p["positions"][0]["connection"]
    p["positions"] = [{"x": 0.0, "y": y, "connection": conn} for y in (-3.2, 0.0, 0.01, 3.2)]
    p["count"] = 4
    p["connections"][0] |= {"count": 4, "positions": [0, 1, 2, 3]}
    p["tube"]["spacing_m"] = 3.19  # as the bar file works it out with the twin
    d["piles"].append(p)
    return d


def test_twin_positions_are_merged_into_one_pile_and_listed():
    from triton.drawings import without_twins

    d = without_twins(with_twin_king_piles())
    kp = d["piles"][-1]
    assert [(q["x"], q["y"]) for q in kp["positions"]] == [(0.0, -3.2), (0.0, 0.0), (0.0, 3.2)]
    assert kp["count"] == 3 and kp["connections"][0]["positions"] == [0, 1, 2]
    assert kp["connections"][0]["count"] == 3 and "connection" in kp["positions"][1]
    assert kp["positions"][1]["twins"] == [{"x": 0.0, "y": 0.01, "gap_mm": 10}]
    assert kp["tube"]["spacing_m"] == 3.2
    assert d["piles"][0] == with_twin_king_piles()["piles"][0]  # no twins: as it was
    # Piles of one type 0.1 m or more apart stay apart.
    far = with_twin_king_piles()
    far["piles"][-1]["positions"][2]["y"] = 0.1
    assert len(without_twins(far)["piles"][-1]["positions"]) == 4


def test_twin_king_piles_are_drawn_and_counted_once_and_noted():
    out = from_cages(with_twin_king_piles(), DrawingSettings())["views"]
    plan = next(v for v in out if v["name"] == "Pile layout plan")
    words = " ".join(" ".join(texts(plan)).split())  # the notes' lines run on
    assert "KP-04" not in words and "KP-03" in words
    assert "TWIN POSITIONS IN THE DESIGN DATA DRAWN AND COUNTED AS ONE PILE" in words
    assert "KP-02 AT X +0.000 Y +0.000 ALSO AT X +0.000 Y +0.010 (10 MM AWAY)" in words
    assert "KP 3" in " ".join(plan["caption"])
    combi = next(v for v in out if v["name"] == "Combi Wall - elevation")
    cap = " ".join(combi["caption"])
    assert "3 No. king piles" in cap and "3.20 m apart" in cap and "KP-02 at X +0.000 Y +0.000" in cap
    infill = next(v for v in out if v["name"] == "Combi Wall infill - elevation")
    assert "3 No. ø1590 infills" in " ".join(infill["caption"]) and "twin" in " ".join(infill["caption"])
    # The front beam's elevation: one stub and one mark there, no 10 mm in the chain of spacings.
    beam = [v for v in out if v["element"] == "Front Beam" and "elevation" in v["name"]]
    marks = [t for v in beam for t in texts(v) if t.startswith("KP-")]
    assert sorted(marks) == ["KP-01", "KP-02", "KP-03"]
    dims = [i["text"] for v in beam for i in v["items"] if i["type"] == "dim"]
    assert "10" not in dims
    assert any("KP-02 (a twin 10 mm away)" in c for v in beam for c in v["caption"])


# --- PILE-11: inner rings' L legs, turned outwards, through the outer bars --------------------------------


def with_legs(leg_m: float = 0.4, shape: str = "L", lower: float = 0.0) -> dict:
    """The bar file of a pile whose two rings go up into the deck, L legs on both rows: the inner row's
    ``lower`` (m) under the outer's (kept with the design: no deck in these results to work it out again)."""
    p = pile_result()
    conn = {
        "host": "Deck",
        "host_kind": "slab",
        "host_top_m": 3.0,
        "host_soffit_m": 2.0,
        "shape": shape,
        "rows": [
            {"count": r["count"], "diameter_mm": r["diameter"], "bar_top_m": 2.9 - k * lower}
            | {"anchor_top_m": 2.0, "up_m": 0.9 - k * lower, "leg_m": leg_m + k * lower if leg_m else 0.0}
            | {"short_m": 0.0, "bar_length_m": 21.9}
            for k, r in enumerate(p["arrangement"]["rings"])
        ],
    }
    p["connections"] = [conn, conn]
    return pile_cages("x", {"piles": [p]})


def test_inner_l_legs_set_lower_under_the_outer_legs_are_drawn_so_and_not_flagged():
    """As clashes.bar_ends sets them: the Ø25 row's legs one bar and the clear gap (32 + 40 mm) under the
    Ø32 row's, longer by as much; drawn at their level and said row by row, nothing to check."""
    el = views(with_legs(lower=0.072))[0]
    assert not any("L LEGS" in t for t in texts(el)) and "CHECK: as detailed" not in " ".join(el["caption"])
    flats = {
        (i["layer"], round(i["a"][1]))
        for i in el["items"]
        if i["type"] == "line" and i["layer"].startswith("bar-") and i["a"][1] == i["b"][1]
    }
    assert {("bar-32", 2900), ("bar-25", 2828)} <= flats and ("bar-25", 2900) not in flats
    cap = " ".join(el["caption"])
    assert (
        "Top bars into the Deck: L bars, legs turned outwards; the rows further in lower, each under the legs"
        " outside it: row 1 20ø32 leg 400 at +2.90, row 2 20ø25 leg 472 at +2.83" in cap
    )
    assert "20ø25" in texts(el) and "L= 21920 (L-BAR, LEG 472)" in texts(el)


def test_inner_l_legs_in_line_with_the_outer_bars_are_flagged_to_check():
    el = views(with_legs())[0]
    assert el["name"] == "Pile(1) - elevation"
    (note,) = [i for i in el["items"] if i["type"] == "text" and i["text"].startswith("CHECK: L LEGS")]
    assert note["text"] == "CHECK: L LEGS RUN THROUGH OUTER BARS - SEE NOTE BELOW"
    assert note["h"] >= 2.5 * el["scale"] - 0.1  # 2.5 mm on paper at least
    frame = next(i for i in el["items"] if i.get("role") == "frame")
    assert min(frame["a"][1], frame["b"][1]) < note["at"][1] < max(frame["a"][1], frame["b"][1])
    cap = " ".join(el["caption"])
    assert "CHECK: as detailed, the L legs of row 2 at +2.90 run through the bars of row 1" in cap
    assert "stagger the rings, or turn those legs inwards, on the shop drawings" in cap
    # Straight bars into the deck: nothing to flag.
    el = views(with_legs(0.0, "straight"))[0]
    assert not any("L LEGS" in t for t in texts(el)) and "L legs" not in " ".join(el["caption"])


def test_inner_legs_lower_staggered_higher_or_short_of_the_outer_bars_are_not_flagged():
    from triton.drawings import _legs_through

    def rows(leg: float = 400.0, angle: float = 0.0, top: float = 2.9, n: int = 20) -> list[dict]:
        outer = {"count": 20, "diameter_mm": 32.0, "radius_mm": 499.0, "bar_top_m": 2.9, "leg_m": 0.4}
        inner = {"count": n, "diameter_mm": 25.0, "radius_mm": 430.5, "bar_top_m": top, "leg_m": leg / 1000}
        return [outer | {"first_bar_angle_deg": 0.0}, inner | {"first_bar_angle_deg": angle}]

    assert _legs_through(rows()) == [(2, 1, 2.9)]  # in line, at the outer bars' top
    assert _legs_through(rows(n=10)) == [(2, 1, 2.9)]  # every other outer bar, still in line
    # Lower by less than one bar and the clear gap (32 + 40 mm here): still in the outer legs' way.
    assert _legs_through(rows(top=2.85)) == [(2, 1, 2.85)]
    assert _legs_through(rows(top=2.828)) == []  # lower by 72 mm: under the outer legs (clashes.bar_ends)
    assert _legs_through(rows(angle=9.0)) == []  # staggered half a bar spacing: between the outer bars
    assert _legs_through(rows(top=3.0)) == []  # over the outer bars and their legs
    assert _legs_through(rows(leg=30.0)) == []  # short of the outer ring
    assert _legs_through(rows(leg=0.0)) == []  # straight
