"""Reinforcement clashes at the pile heads: found, solved and checked again, what-ifs and the calc."""

import io
import zipfile
from dataclasses import replace

import numpy as np
import pytest
from fastapi.testclient import TestClient
from test_slabs import deck_workbook

from triton import clashes as C
from triton.api import app, store
from triton.design.runner import run_section
from triton.project import ClashSettings, DesignSettings, PileInput, Project, Section, SlabInput, WhatIf


@pytest.fixture(scope="module")
def designed():
    section = Section(
        name="Section 01",
        elements={"Deck": SlabInput(thickness=800), "Pile(1)": PileInput(head_level=2.7)},
    )
    project = Project(sections=[section])
    results = run_section(DesignSettings(), section, deck_workbook())
    results["run_at"] = "2026-09-24T21:00"
    return project, section, results


def _head(**kw) -> C.Head:
    host = C.Host("Deck", "slab", 0.0, 0.8, {}, {})
    h = C.Head(
        "Pile(1)",
        "pile",
        0,
        0.0,
        0.0,
        1200.0,
        [{"count": 8, "diameter_mm": 32.0, "radius_mm": 500.0}],
        host,
        0,
    )
    h.z1, h.legs_m = [0.7], [0.0]
    for k, v in kw.items():
        setattr(h, k, v)
    return h


def test_a_bar_through_a_pile_bar_clashes_and_turning_the_cage_clears_it():
    # One Ø25 along X right over the pile bar at (500, 0) mm.
    bar = C.HBar("s|x|1|mesh|0", "X", 0.0, 0.4, 25.0, "bottom bars along X", "slab|bottom_x|1", "mesh")
    head = _head(hbars=[bar])
    rule = ClashSettings()
    hits = C.pile_hits(C.conflicts(head, rule, 20.0, C.pile_bars(head)))
    assert {(x.i, x.kind) for x in hits} == {(0, "clash"), (4, "clash")}
    assert hits[0].gap == pytest.approx(-28.5)
    ctx = type("Ctx", (), {"rule": rule, "dg": 20.0})()
    turn, left = C.best_turn(ctx, head)
    assert not left and 0 < abs(turn) <= 45 / 2
    # Clear gap after the turn at least the fixing tolerance: bar centre 500 sin(turn) from the bar.
    assert 500 * abs(np.sin(np.radians(turn))) - (32 + 25) / 2 >= rule.fixing_tolerance


def test_the_ec2_rule_flags_bars_that_do_not_touch():
    bar = C.HBar("s|x|1|mesh|0", "X", 0.060, 0.4, 25.0, "bottom", "slab|bottom_x|1", "mesh")
    head = _head(hbars=[bar])
    touch = C.pile_hits(C.conflicts(head, ClashSettings(), 20.0, C.pile_bars(head)))
    ec2 = C.pile_hits(C.conflicts(head, ClashSettings(rule="ec2"), 20.0, C.pile_bars(head)))
    assert not touch  # 60 - 28.5 = 31.5 mm clear
    assert [x.kind for x in ec2] == ["tight", "tight"]  # needs max(32, 25, 20) = 32 mm


def test_pile_bars_turn_into_an_l_under_the_slab_top_bars(designed):
    project, section, results = designed
    out = C.find_clashes(project, section, results)
    assert out["heads_checked"] == 1
    g = out["groups"][0]
    assert g["key"] == "Pile(1)|Deck"
    assert g["connection"]["shape"] == "L bars"
    assert "L leg" in g["connection"]["text"]


def test_solutions_are_checked_again_and_the_cheapest_passing_one_recommended(designed):
    project, section, results = designed
    c = C.Clashes(project, section, results)
    e = c.entry(c.heads[0])
    sols = {s["id"]: s for s in e["solutions"]}
    assert {"rotate", "shift", "crank", "cut_trim", "cut"} <= set(sols)
    rec = [s for s in e["solutions"] if s["recommended"]]
    assert len(rec) == 1 and rec[0]["passes"]
    passing = [s for s in e["solutions"] if s["passes"]]
    assert max(rec[0]["delta_kg"], 0) == min(max(s["delta_kg"], 0) for s in passing)
    # Cutting bars is designed again: the slab strip at the pile with less steel.
    cut = sols["cut"]
    slab = [x for x in cut["checks"] if x["element"] == "Deck" and "MRd_kNm_per_m" in x["before"]]
    assert slab and all(x["after"]["as_mm2_per_m"] < x["before"]["as_mm2_per_m"] for x in slab)
    assert sols["cut_trim"]["delta_kg"] > 0 > cut["delta_kg"]
    # The crank designs the pile head again with the smaller circle.
    crank = next(x for x in sols["crank"]["checks"] if x["element"] == "Pile(1)")
    assert crank["after"]["utilisation"] >= crank["before"]["utilisation"]


def test_a_what_if_is_checked_again_without_changing_the_design(designed):
    project, section, results = designed
    before = repr(results)
    c = C.Clashes(project, section, results)
    head = c.heads[0]
    bottom = [h.id for h in head.hbars if "bottom" in h.layer][:6]
    w = WhatIf(group="Pile(1)|Deck", bars=bottom + ["nope"], pile_bars=["0:0", "0:1", "9:9"])
    out = c.whatif(w)
    assert out["bars_found"] == 6
    assert out["unknown"] == ["nope", "9:9"]
    assert out["delta_kg"] < 0
    whats = [x["what"] for x in out["checks"]]
    assert any("taken out" in s and "Deck" in s for s in whats)
    pile = next(x for x in out["checks"] if x["element"] == "Pile(1)")
    assert pile["after"]["utilisation"] > pile["before"]["utilisation"]
    assert repr(results) == before
    assert c.whatif(WhatIf(group="Pile(9)|Deck"))["error"]


def test_punching_layout_follows_9_4_3():
    head = _head(punch_info={"d_mm": 600, "phi": 12, "asw_mm2_per_perimeter": 1000})
    legs = []
    for k, r in enumerate((600 + 250, 600 + 250 + 450)):
        for i in range(12):
            a = 2 * np.pi * i / 12
            legs.append(C.Leg(f"p|{k}|{i}", r / 1e3 * np.cos(a), r / 1e3 * np.sin(a), 12.0, "links", k))
    lay = C.punching_layout(None, head, legs)
    assert lay["passes"]
    assert [r["from_face_mm"] for r in lay["rows"]] == [[250, 250], [700, 700]]
    far = [C.Leg(g.id, g.x * 1.2, g.y * 1.2, g.phi, g.group, g.link) if g.link else g for g in legs]
    lay = C.punching_layout(None, head, far)
    assert not lay["passes"] and lay["rows"][1]["radial_mm"] > 0.75 * 600


@pytest.fixture()
def api(designed, tmp_path, monkeypatch):
    monkeypatch.setenv("TRITON_DATA_DIR", str(tmp_path))
    project, section, results = designed
    p = Project(**project.model_dump())
    p.locked = True
    store().save(p)
    store().save_results(p.id, section.id, results)
    return TestClient(app), f"/api/projects/{p.id}/sections/{section.id}"


def test_the_clashes_routes(api):
    client, base = api
    out = client.get(base + "/clashes").json()
    assert out["groups"][0]["key"] == "Pile(1)|Deck" and "scene" not in out["groups"][0]["heads"][0]
    head = client.get(base + "/clashes/head", params={"group": "Pile(1)|Deck", "index": 0}).json()
    assert head["scene"]["pile_bars"] and head["scene"]["hbars"] and head["solutions"]
    assert client.get(base + "/clashes/head", params={"group": "Pile(7)|Deck"}).status_code == 404
    # Settings are saved while the project is locked: they never change the design.
    body = {"rule": "ec2", "choices": {"Pile(1)|Deck": "cut_trim"}}
    s = client.put(base + "/clashes/settings", json=body).json()
    assert s["rule"] == "ec2"
    again = client.get(base + "/clashes").json()
    assert again["settings"]["rule"] == "ec2" and again["groups"][0]["choice"] == "cut_trim"
    assert again["groups"][0]["count"]["pairs"] >= out["groups"][0]["count"]["pairs"]
    bar = head["scene"]["hbars"][0]["id"]
    w = {"group": "Pile(1)|Deck", "head": 0, "bars": [bar], "pile_bars": ["0:0"], "note": "cannot fix"}
    checked = client.post(base + "/clashes/whatif", json=w).json()
    assert checked["bars_found"] == 1 and checked["checks"]
    assert client.get(base + "/clashes").json()["whatifs"] == []
    kept = client.post(base + "/clashes/whatifs", json=w).json()
    assert client.get(base + "/clashes").json()["whatifs"][0]["id"] == kept["id"]
    for fmt in ("docx", "pdf"):
        r = client.get(base + f"/clashes/calc.{fmt}", params={"whatif": kept["id"]})
        assert r.status_code == 200 and "what-if" in r.headers["content-disposition"]
        if fmt == "pdf":
            assert r.content.startswith(b"%PDF")
        else:
            assert any(n.startswith("word/media/") for n in zipfile.ZipFile(io.BytesIO(r.content)).namelist())
    r = client.get(base + "/clashes/calc.xlsx", params={"group": "Pile(1)|Deck", "index": 0})
    assert r.status_code == 200
    assert client.delete(base + f"/clashes/whatifs/{kept['id']}").status_code == 204
    assert client.get(base + f"/clashes/calc.pdf?whatif={kept['id']}").status_code == 404


def test_saving_the_project_page_keeps_the_what_ifs(api):
    client, base = api
    pid = base.split("/")[3]
    page = client.get(f"/api/projects/{pid}").json()
    client.post(base + "/clashes/whatifs", json={"group": "Pile(1)|Deck", "bars": [], "pile_bars": ["0:0"]})
    page["prices"] = {**page.get("prices", {})}
    assert client.put(f"/api/projects/{pid}", json=page).status_code == 200
    assert len(client.get(base + "/clashes").json()["whatifs"]) == 1


def test_set_out_lays_the_slab_bars_between_the_pile_bars():
    # Ø20 bars along X at 150 mm across a cage of 8 Ø32: a few pass over a pile bar.
    bars = [
        C.HBar(
            f"s|x|1|mesh|{k}",
            "X",
            (-750 + 150 * k) / 1e3 + 0.0,
            0.4,
            20.0,
            "bottom",
            "slab|bottom_x|1",
            "mesh",
            150.0,
        )
        for k in range(11)
    ]
    head = _head(hbars=bars)
    ctx = type("Ctx", (), {"rule": ClashSettings(), "dg": 20.0})()
    assert C.pile_hits(C.conflicts(head, ctx.rule, ctx.dg, C.pile_bars(head)))
    so = C.set_out(ctx, head)
    (g,) = so["groups"]
    assert g["ok"] and not g["cut"] and g["widest_mm"] <= 150 + 1e-6
    moved = [replace(b, at=b.at + g["moved"].get(j, 0.0) / 1e3) for j, b in enumerate(bars)]
    assert not C.pile_hits(C.conflicts(head, ctx.rule, ctx.dg, C.pile_bars(head, so["turn"]), moved, []))


def test_pile_bars_run_straight_into_a_beam_by_default():
    assert ClashSettings().beam_bars == "straight"


def test_weld_of_a_t32_to_the_tube_matches_the_office_report():
    # Appendix 2: T32 welded to the steel pile, E70XX, 16 mm fillet: 124 mm of weld per bar.
    head = _head(part="infill", rings=[{"count": 36, "diameter_mm": 32.0, "radius_mm": 700.0}])
    ctx = type("Ctx", (), {"rule": ClashSettings(), "fyd": 500 / 1.15})()
    w = C.weld_check(ctx, head)
    assert w["rows"][0]["force_kN"] == pytest.approx(349.7, abs=0.1)
    assert w["rows"][0]["length_mm"] == pytest.approx(124, abs=1)
    assert C.weld_check(ctx, _head()) is None  # a pile, not a combi wall infill


def test_bars_end_straight_in_a_beam_and_as_an_l_in_a_slab():
    rows = [{"count": 24, "diameter_mm": 32.0, "bar_top_m": 3.5}]
    beam = C.Host("Rear Beam", "beam", 1.0, 3.0, {}, {})
    (end,) = C.bar_ends(ClashSettings(), beam, 100.0, rows)
    assert end == {"end_m": 2.884, "leg_m": 0.0, "short_m": 0.616}
    (end,) = C.bar_ends(ClashSettings(beam_bars="l"), beam, 100.0, rows)
    assert end["leg_m"] == 0.616 and end["short_m"] == 0.0
    slab = replace(beam, element="Deck", kind="slab")
    assert C.bar_ends(ClashSettings(), slab, 100.0, rows)[0]["leg_m"] == 0.616


def _rings(*rows: tuple[int, float, float], top: float = 3.5) -> list[dict]:
    """Rows of a top run (count, Ø, radius), outer first, each with its anchorage up to ``top``."""
    return [{"count": n, "diameter_mm": d, "radius_mm": r, "bar_top_m": top} for n, d, r in rows]


def test_inner_rows_turn_their_l_legs_out_lower_under_the_outer_legs():
    """Rows of L bars further in turn out under the legs outside them, by one bar and the clear gap between
    the rows (the design's row gap, here 32 mm), as the office details them: each leg longer by what its bar
    loses in height, so every row keeps its anchorage."""
    slab = C.Host("Deck", "slab", 2.0, 3.0, {}, {})
    rows = _rings((22, 32.0, 499.0), (22, 32.0, 435.0), (11, 32.0, 371.0))
    assert C.row_gap(rows) == 32.0 and C.leg_drop(rows[0], rows[1], 32.0) == 64.0
    ends = C.bar_ends(ClashSettings(), slab, 100.0, rows, floor_m=2.15)
    assert [e["end_m"] for e in ends] == [2.884, 2.82, 2.756]
    assert [e["leg_m"] for e in ends] == [0.616, 0.68, 0.744]
    assert all(e["end_m"] + e["leg_m"] == pytest.approx(3.5) and e["short_m"] == 0 for e in ends)
    # Rows given inner first: the same, row by row.
    back = C.bar_ends(ClashSettings(), slab, 100.0, rows[::-1], floor_m=2.15)
    assert back == ends[::-1]
    # A smaller inner bar: one bar (the larger) and the gap, the rows' own gap where it is wider.
    mixed = _rings((26, 25.0, 502.5), (26, 16.0, 437.0))
    assert C.row_gap(mixed) == 45.0
    low = C.bar_ends(ClashSettings(), slab, 100.0, mixed, floor_m=2.15)
    assert low[0]["end_m"] - low[1]["end_m"] == pytest.approx(0.070, abs=1.5e-3)  # 25 + 45


def test_inner_legs_already_clear_or_straight_are_left_where_they_are():
    slab = C.Host("Deck", "slab", 2.0, 3.0, {}, {})
    # The inner row's anchorage is reached under the top bars: a straight bar, nothing to turn out.
    rows = _rings((22, 32.0, 499.0), (22, 32.0, 435.0))
    rows[1]["bar_top_m"] = 2.8
    ends = C.bar_ends(ClashSettings(), slab, 100.0, rows, floor_m=2.15)
    assert ends[1] == {"end_m": 2.8, "leg_m": 0.0, "short_m": 0.0} and ends[0]["end_m"] == 2.884
    # The outer row stops well under the inner row's leg (its anchorage reached): the leg passes over it.
    rows = _rings((22, 32.0, 499.0), (22, 32.0, 435.0))
    rows[0]["bar_top_m"] = 2.6
    ends = C.bar_ends(ClashSettings(), slab, 100.0, rows, floor_m=2.15)
    assert ends[0]["end_m"] == 2.6 and ends[1] == {"end_m": 2.884, "leg_m": 0.616, "short_m": 0.0}
    # A short leg that does not reach the row outside it.
    rows = _rings((22, 32.0, 499.0), (22, 32.0, 300.0), top=2.95)
    assert C.bar_ends(ClashSettings(), slab, 100.0, rows)[1]["end_m"] == 2.884
    # Straight bars into a beam stop under its top bars, every row at its own level, as before.
    beam = C.Host("Rear Beam", "beam", 1.0, 3.0, {}, {})
    rows = _rings((22, 32.0, 499.0), (22, 32.0, 435.0))
    assert [e["end_m"] for e in C.bar_ends(ClashSettings(), beam, 100.0, rows)] == [2.884, 2.884]


def test_inner_legs_stop_over_the_bottom_bars_in_a_thin_slab():
    """No leg goes down into the bottom bars (or the pile head): one with no room stays there, still in the
    way of the outer legs (the drawing flags it)."""
    slab = C.Host("Deck", "slab", 2.0, 2.4, {}, {})
    rows = _rings((22, 32.0, 499.0), (22, 32.0, 435.0), (11, 32.0, 371.0))
    ends = C.bar_ends(ClashSettings(), slab, 100.0, rows, floor_m=2.15)
    assert [e["end_m"] for e in ends] == [2.284, 2.22, 2.198]  # 2.15 + (16 + 32) mm at the lowest
    assert all(e["end_m"] + e["leg_m"] == pytest.approx(3.5) for e in ends)


def test_the_connection_and_the_clash_check_take_the_lower_legs():
    """The bar file's connection, the heads the Clashes tab checks and its words agree on the levels."""
    deck = {
        "element": "Deck",
        "box_m": {"X": [-5.0, 5.0], "Y": [-5.0, 5.0]},
        "thickness_mm": 1000.0,
        "level_m": 3.0,
        "faces": [],
    }
    rows = [
        {**r, "bar_bottom_m": -5.0, "bar_length_m": 8.5, "first_bar_angle_deg": 0.0}
        for r in _rings((22, 32.0, 499.0), (22, 32.0, 435.0))
    ]
    drawing = {
        "piles": [
            {
                "element": "Pile(1)",
                "part": "pile",
                "diameter_mm": 1200.0,
                "head_level_m": 2.1,
                "positions": [{"x": 0.0, "y": 0.0}],
                "runs": [{"top_m": 2.1, "bottom_m": -5.0, "rows": rows}],
            }
        ],
        "slabs": [deck],
        "beams": [],
    }
    (conn,) = C.pile_connections(ClashSettings(), drawing, {})[("Pile(1)", "pile")]
    assert [(r["bar_top_m"], r["leg_m"]) for r in conn["rows"]] == [(2.984, 0.516), (2.92, 0.58)]
    assert [r["bar_length_m"] for r in conn["rows"]] == [8.5, 8.5]  # the same bar, its leg longer
    (head,), _ = C.heads(ClashSettings(), DesignSettings(), drawing, {})
    assert head.z1 == [2.984, 2.92] and head.legs_m == [0.516, 0.58]
    text = C.connection(head)["text"]
    assert "row 1 22Ø32 up 0.98 m, then an L leg of 0.52 m outwards under the top bars" in text
    assert "row 2 22Ø32 up 0.92 m, then an L leg of 0.58 m outwards lower, under the legs outside it" in text


def test_each_pile_keeps_its_connection_and_real_bar_lengths(designed):
    from copy import deepcopy

    from triton.design.export import pile_cages

    _, section, results = designed
    r = deepcopy(results)
    kg = r["piles"][0]["steel"]["total_kg"]
    C.apply_connections(r, section.clashes)
    C.apply_connections(r, section.clashes)  # again: the same
    p = r["piles"][0]
    (g,) = p["connection_groups"]
    assert g["host"] == "Deck" and g["shape"] == "L" and g["count"] == len(p["positions"])
    assert all(row["leg_m"] > 0 and row["short_m"] == 0 for row in g["rows"])
    assert p["steel"]["total_kg"] == kg  # the L leg is the anchorage turned: same length
    assert sum(n.startswith(C.CONNECTION_NOTE) for n in p["notes"]) == 1
    d = pile_cages("x", r)["piles"][0]
    conn = d["positions"][0]["connection"]
    assert (
        conn["host"] == "Deck" and conn["rows"][0]["bar_length_m"] == d["runs"][0]["rows"][0]["bar_length_m"]
    )
    assert conn["rows"][0]["bar_top_m"] < conn["rows"][0]["anchor_top_m"]
    # A design made before: worked out when the file is made.
    assert pile_cages("x", results)["piles"][0]["connections"] == d["connections"]


def test_kept_connections_from_other_settings_are_worked_out_again(designed):
    """The bar file keeps each pile's connection from the design, unless it names another element or
    other levels over the head than the section's Clashes settings give now (kept before they changed)."""
    from copy import deepcopy

    from triton.design.export import pile_cages

    _, _, results = designed
    r = deepcopy(results)
    mid = ClashSettings(plate_level="mid")
    C.apply_connections(r, mid)
    kept = r["piles"][0]["connections"][0]
    assert pile_cages("x", r, clashes=mid)["piles"][0]["positions"][0]["connection"] == kept
    now = pile_cages("x", r, clashes=ClashSettings())["piles"][0]["positions"][0]["connection"]
    assert now["host_top_m"] == pytest.approx(kept["host_top_m"] - 0.4)  # the 800 deck's top at its plate


def test_a_kept_connection_is_dropped_where_the_model_has_nothing_over_the_head_now(designed):
    """Kept for a deck or beam left out of the results (a pick of elements), not for one in them that is no
    longer over the head: that one is stale (kept by an earlier design)."""
    from copy import deepcopy

    from triton.design.export import pile_cages

    _, section, results = designed
    r = deepcopy(results)
    C.apply_connections(r, section.clashes)
    x, y = r["piles"][0]["positions"][0]
    r["piles"][0]["positions"][0] = [x + 1000.0, y]  # far off the deck, its kept connection still there
    assert r["piles"][0]["connections"][0]["host"] == "Deck"
    (p,) = pile_cages("x", r, clashes=section.clashes)["piles"]
    assert "connection" not in p["positions"][0] and not p["connections"]
    # Only the pile picked: its deck is not in these results, so the kept connection stands.
    (p,) = pile_cages("x", {**r, "slabs": []}, clashes=section.clashes)["piles"]
    assert p["positions"][0]["connection"]["host"] == "Deck"


def test_the_front_beam_is_checked_against_the_water():
    from triton.project import WaterLevel

    section = Section(name="S")
    section.site.water_levels = [WaterLevel(name="MHWS", level=0.945), WaterLevel(name="LAT", level=0.0)]
    project = Project(sections=[section])
    beam = {"element": "Front Beam", "kind": "front_beam", "level_m": 2.7, "depth_mm": 1600.0}
    rear = {**beam, "element": "Rear Beam", "kind": "rear_beam"}
    rule = ClashSettings(plate_level="mid")  # the levels below take the plates at mid-depth

    def check(level):
        return C.water_check(project, section, rule, {"beams": [{**beam, "level_m": level}, rear]})

    soffit, block = check(2.7)  # soffit +1.90; the block (2.5 m deep) +1.00, 0.06 m above MHWS
    assert soffit["severity"] == "ok" and soffit["clearance_m"] == pytest.approx(0.955)
    assert block["severity"] == "warning" and "just above MHWS" in block["status"]
    assert check(1.3)[0]["status"] == "in the tidal zone"  # soffit +0.50
    wet = check(0.5)[0]  # soffit -0.30
    assert wet["severity"] == "critical" and "cofferdam" in wet["text"]
    section.furniture.protrusion = False
    assert len(check(2.7)) == 1


def test_a_corner_part_finds_the_deck_or_beam_over_each_pile_in_its_own_axes():
    """A corner berth's slabs and beams are given in their part's own axes (``frame``): Part 2 turned 90°
    about the corner. Each pile is turned into a part's axes before the box test, and where the two parts'
    boxes overlap past the corner it is the part's on whose side of the corner (x + y = 0) it stands."""

    def frame(n: int, deg: float) -> dict:
        return {"part": f"Part {n}", "rotation_deg": deg, "pivot_m": [0.0, 0.0], "run_m": [None, None]}

    def beam(n: int, deg: float) -> dict:
        return {
            "element": f"Front Beam · Part {n}",
            "frame": frame(n, deg),
            "along": "Y",
            "start_m": -20.0 if n == 1 else -1.0,
            "end_m": 1.0 if n == 1 else 20.0,
            "centre_m": 0.0,
            "width_mm": 2000.0,
            "depth_mm": 2000.0,
            "level_m": 3.5,
        }

    def deck(n: int, deg: float) -> dict:
        y = [-20.0, 8.0] if n == 1 else [-8.0, 20.0]
        return {
            "element": f"Deck · Part {n}",
            "frame": frame(n, deg),
            "box_m": {"X": [-12.0, -1.0], "Y": y},
            "thickness_mm": 700.0,
            "level_m": 3.5,
        }

    # Part 1 runs up Y to the corner (0, 0); Part 2 on along X: its own (x, y) is the plan's (-y, x).
    at = [
        ("Front Beam · Part 1", (0.0, -10.0)),
        ("Front Beam · Part 2", (10.0, 0.0)),  # own axes (0, 10)
        ("Deck · Part 2", (10.0, 6.0)),  # own axes (-6, 10)
        ("Deck · Part 2", (-3.0, 6.0)),  # in both decks' boxes, past the corner on Part 2's side
        ("Deck · Part 1", (-6.0, 3.0)),  # in both, on Part 1's side
        (None, (10.0, -6.0)),  # seaward of Part 2's front beam
    ]
    rows = [{"count": 20, "diameter_mm": 25.0, "radius_mm": 500.0, "bar_top_m": 3.2, "bar_length_m": 9.0}]
    drawing = {
        "beams": [beam(1, 0.0), beam(2, 90.0)],
        "slabs": [deck(1, 0.0), deck(2, 90.0)],
        "piles": [
            {
                "element": "Pile(1)",
                "part": "pile",
                "diameter_mm": 1200.0,
                "head_level_m": 1.6,
                "runs": [{"top_m": 1.6, "rows": rows}],
                "positions": [{"x": x, "y": y} for _, (x, y) in at],
            }
        ],
    }
    punching = {"x": -6.0, "y": 10.0, "d_mm": 600.0, "link_radii_mm": [800.0], "asw_mm2_per_perimeter": 400.0}
    results = {"slabs": [{"element": "Deck · Part 2", "punching": [punching]}]}
    rule = ClashSettings()
    hosts = C._hosts(rule, drawing, results)
    found = [(h.element if h else None) for h in (C.host_at(hosts, x, y) for _, (x, y) in at)]
    assert found == [name for name, _ in at]
    conns = C.pile_connections(rule, drawing, results)[("Pile(1)", "pile")]
    assert [c and c["host"] for c in conns] == found
    beam_conn = conns[1]
    assert beam_conn["host_soffit_m"] == 1.5 and beam_conn["shape"] == "straight"
    # The heads (the Clashes tab) are in the element's own axes, as its bars and its punching results are.
    heads, _ = C.heads(rule, DesignSettings(), drawing, results)
    head = next(h for h in heads if h.host.element == "Deck · Part 2" and h.index == 2)
    assert (head.x, head.y) == pytest.approx((-6.0, 10.0)) and head.punch_info is not None


def _front_beam(faces: bool = True) -> dict:
    """A 2000 x 1600 front beam in Y direction, top at +2.70 (soffit +1.10): 50 cover, ø16 links, top bars
    ø20, bottom bars ø25, side bars ø32 at its sides (the top one 120 mm under the top bars), two layers of
    ø25 transverse top bars. ``faces``: each bar with the face the design gives it (a bar file made before:
    none)."""
    bars = [{"y_mm": y, "z_mm": 724.0, "diameter_mm": 20, "face": "top"} for y in (-924.0, 0.0, 924.0)]
    bars += [{"y_mm": y, "z_mm": -721.5, "diameter_mm": 25, "face": "bottom"} for y in (-921.5, 0.0, 921.5)]
    sides = [(y, z) for y in (-918.0, 918.0) for z in (-601.0, 603.5)]
    bars += [{"y_mm": y, "z_mm": z, "diameter_mm": 32, "face": "side"} for y, z in sides]
    return {
        "element": "Front Beam",
        "along": "Y",
        "start_m": -10.0,
        "end_m": 10.0,
        "centre_m": 0.0,
        "width_mm": 2000.0,
        "depth_mm": 1600.0,
        "cover_mm": 50.0,
        "level_m": 2.7,
        "links": {"diameter_mm": 16.0, "legs": 6, "spacing_mm": 175.0},
        "transverse": {
            "top": {"diameter_mm": 25, "spacing_mm": 100.0, "layers": 2},
            "bottom": {"diameter_mm": 25, "spacing_mm": 175.0, "layers": 1},
        },
        "bars": bars if faces else [{k: v for k, v in b.items() if k != "face"} for b in bars],
    }


def _infill_drawing(beam: dict, top: float = 1.1, top_set: bool | None = True) -> dict:
    """A combi wall infill (42ø32 on a 694 mm ring) under ``beam``, its design up to ``top`` with the bars
    45ø (1450) above it, rounded as the design gives them; ``top_set``: whether its top level was set."""
    rows = [
        {
            "count": 42,
            "diameter_mm": 32.0,
            "radius_mm": 694.0,
            "first_bar_angle_deg": 0.0,
            "bar_top_m": round(top + 1.45, 3),
            "bar_bottom_m": -1.75,
            "bar_length_m": round(top + 1.45 + 1.75, 2),
        }
    ]
    pile = {
        "element": "Combi Wall",
        "part": "infill",
        "diameter_mm": 1590.0,
        "head_level_m": top,
        "positions": [{"x": 0.0, "y": 0.0}],
        "runs": [{"top_m": top, "bottom_m": -0.3, "rows": rows}],
    }
    if top_set is not None:
        pile["head_level_set"] = top_set
    return {"piles": [pile], "beams": [beam], "slabs": []}


def test_pile_bars_run_past_the_beam_side_bars_up_to_its_top_bars():
    """The beam's side bars stand at its sides, clear of a pile cage under it: the top one, within two bars
    and 60 mm of the top bars, is no second layer of top bars. The pile bars stop under the top bars and the
    transverse top bars under them (186 mm down), not under that side bar (312.5 mm down, 126.5 mm lower).
    A bar file without faces goes by where the bars sit, as before."""
    beam = _front_beam()
    assert {b["face"] for b in C._beam_groups(beam)["top"]} == {"top"}
    assert {b["face"] for b in C._beam_groups(beam)["bottom"]} == {"bottom"}
    assert C._beam_top_zone(beam) == pytest.approx(50 + 16 + 20 + 2 * (25 + 25))
    assert C._beam_top_zone(_front_beam(faces=False)) == pytest.approx(800 - (603.5 - 16) + 2 * (25 + 25))
    # The infill set at the soffit +1.10: its bars end 186 + 16 mm under +2.70, 1398 above the soffit,
    # 52 short of the 1450 asked.
    (conn,) = C.pile_connections(ClashSettings(), _infill_drawing(beam), {})[("Combi Wall", "infill")]
    (r,) = conn["rows"]
    assert (r["anchor_top_m"], r["bar_top_m"], r["up_m"], r["short_m"]) == (2.55, 2.498, 1.398, 0.052)
    assert r["bar_length_m"] == round(2.55 + 1.75 - 0.052, 2)
    # The clash model places the transverse top bars under the top bars, where the drawing has them.
    head = C.heads(ClashSettings(), DesignSettings(), _infill_drawing(beam), {})[0][0]
    tr = {round(b.z, 4) for b in head.hbars if b.layer.startswith("beam|tr_top")}
    assert tr == {round(1.9 + (724 - 10 - 12.5) / 1e3, 4), round(1.9 + (724 - 10 - 12.5 - 50) / 1e3, 4)}
    assert head.z1 == [2.498] and head.short_m == [0.052]


def test_without_a_top_level_the_anchorage_is_counted_from_the_soffit():
    """A combi wall with no king pile top level is designed up to its highest result, +2.70 at the front
    beam's top: its bars' 1450 above that would end at +4.15, over the beam. It meets the beam at the soffit
    (+1.10), so the anchorage is counted from there: the same 52 mm short as with the top level set, not
    1652. The bar is the same either way (L= from -1.75 to +2.498); what is not there of the length the
    design counted (``cut_m``) is the anchorage counted inside the beam and the shortfall."""
    beam = _front_beam()
    unset = _infill_drawing(beam, top=2.7, top_set=False)
    (conn,) = C.pile_connections(ClashSettings(), unset, {})[("Combi Wall", "infill")]
    (r,) = conn["rows"]
    assert (r["anchor_top_m"], r["bar_top_m"], r["up_m"], r["short_m"]) == (2.55, 2.498, 1.398, 0.052)
    assert r["cut_m"] == pytest.approx(1.6 + 0.052) and r["bar_length_m"] == round(2.498 + 1.75, 2)
    (head,), _ = C.heads(ClashSettings(), DesignSettings(), unset, {})
    assert head.z1 == [2.498] and head.short_m == [0.052]
    assert "straight, 1.40 m into it, stopping under the top bars (0.05 m short" in C.connection(head)["text"]
    # A top level set, or a bar file made before the flag: from the pile's top, as the design gave it.
    for flag in (True, None):
        (conn,) = C.pile_connections(ClashSettings(), _infill_drawing(beam, 2.7, flag), {})[
            ("Combi Wall", "infill")
        ]
        (r,) = conn["rows"]
        assert (r["anchor_top_m"], r["short_m"], r["cut_m"]) == (4.15, 1.652, 1.652)
        assert r["bar_length_m"] == round(2.498 + 1.75, 2)
    # The bar file's lengths and the design's weight take off what is not there, not the shortfall alone.
    from triton.design.export import _lengths_from

    (conn,) = C.pile_connections(ClashSettings(), unset, {})[("Combi Wall", "infill")]
    top_rows = unset["piles"][0]["runs"][0]["rows"]
    assert _lengths_from(conn, top_rows)["rows"][0]["bar_length_m"] == round(2.498 + 1.75, 2)
    old = {**conn, "rows": [{k: v for k, v in conn["rows"][0].items() if k != "cut_m"}]}  # kept before
    assert _lengths_from(old, top_rows)["rows"][0]["bar_length_m"] == round(5.9 - 0.052, 2)


def _straight_berth(trim: float = 2.0) -> tuple[dict, dict]:
    """A straight berth as designed with its ends trimmed: the deck and the beams' outlines stop ``trim``
    short of the model's (Y ±16.8, cut to ±14.8), the front beam at X 0, the rear beam at X -24 and a
    transverse beam across the deck at Y 10."""
    rows = [{"count": 20, "diameter_mm": 25.0, "radius_mm": 500.0, "bar_top_m": 3.2, "bar_length_m": 9.0}]
    end = 16.8 - trim

    def beam(name: str, kind: str, along: str, start: float, stop: float, centre: float) -> dict:
        bars = [{"y_mm": y, "z_mm": z, "diameter_mm": 32.0} for y in (-900.0, 900.0) for z in (-700.0, 700.0)]
        return {
            "element": name,
            "kind": kind,
            "along": along,
            "start_m": start,
            "end_m": stop,
            "centre_m": centre,
            "width_mm": 2000.0,
            "depth_mm": 1600.0,
            "level_m": 2.7,
            "cover_mm": 75.0,
            "bars": bars,
            "links": {"diameter_mm": 12.0, "legs": 4, "spacing_mm": 200.0},
        }

    drawing = {
        "beams": [
            beam("Front Beam", "front_beam", "Y", -end, end, 0.0),
            beam("Rear Beam", "rear_beam", "Y", -end, end, -24.0),
            beam("Cross Beam", "transverse_beam", "X", -23.0, -1.0, 10.0),
        ],
        "slabs": [
            {
                "element": "Deck",
                "box_m": {"X": [-23.0, -1.0], "Y": [-end, end]},
                "thickness_mm": 700.0,
                "level_m": 2.7,
            }
        ],
        "piles": [
            {
                "element": "Pile(1)",
                "part": "pile",
                "diameter_mm": 1200.0,
                "head_level_m": 2.0,
                "runs": [{"top_m": 2.0, "rows": rows}],
                "positions": [],
            }
        ],
    }
    cut = {"trim_m": trim, "cut_m": [trim, 33.6 - trim], "ends_m": {"Deck": [0.0, 33.6]}} if trim else None
    return drawing, {"end_trim": cut}


def test_a_pile_in_the_trimmed_end_strip_takes_the_deck_or_beam_over_it():
    """The end trim cuts the deck and beams' results short of the model's ends along the berth, while the
    piles there stand under the model's deck and beams and stay in the design (design.edges keeps every
    pile within OUTSIDE_M of them). A head in no outline as designed takes the one it stands in run on
    along the berth by the trim and OUTSIDE_M: the beam first, as under the designed outline. Not across
    the quay (the deck's sides are its real edges), nor a beam across the berth along it."""
    drawing, results = _straight_berth()
    at = [
        ("Deck", (-7.5, 0.0), False),  # under the deck as designed
        ("Deck", (-7.5, 15.4), True),  # in the end strip: under the model's deck
        ("Front Beam", (0.0, -16.0), True),  # a king pile in the strip at the other end
        ("Rear Beam", (-24.0, 15.4), True),
        ("Deck", (-7.5, 18.6), True),  # 1.8 m past the model's deck: kept by the design, its end
        (None, (-7.5, 18.9), False),  # past the trim and OUTSIDE_M: the design leaves such a pile out
        (None, (2.5, 15.4), False),  # seaward of the front beam: not run on across the quay
        ("Cross Beam", (-12.0, 10.5), False),
        ("Deck", (-12.0, 11.5), False),  # beside the cross beam: it is not widened along the berth
    ]
    rule = ClashSettings()
    hosts = C._hosts(rule, drawing, results)
    found = [C.host_at(hosts, x, y) for _, (x, y), _ in at]
    assert [h and h.element for h in found] == [name for name, _, _ in at]
    assert [bool(h and h.run_on) for h in found] == [run_on for _, _, run_on in at]
    # Not trimmed: the outlines are the model's and only OUTSIDE_M runs them on.
    hosts = C._hosts(rule, *_straight_berth(0.0))
    assert C.host_at(hosts, -7.5, 18.6).element == "Deck" and C.host_at(hosts, -7.5, 19.0) is None
    # The bars round a head in the strip run on past the beam's designed end at their pitch.
    drawing["piles"][0]["positions"] = [{"x": -24.0, "y": 11.2}, {"x": -24.0, "y": 15.4}]
    heads, _ = C.heads(rule, DesignSettings(), drawing, results)
    inside, strip = heads
    assert not inside.host.run_on and strip.host.run_on
    assert all(b.lo == -14.8 and b.hi == 14.8 for b in inside.hbars if b.kind == "longitudinal")
    assert all(b.lo == -18.8 and b.hi == 18.8 for b in strip.hbars if b.kind == "longitudinal")
    links = [round((b.at + 14.8 - 0.075) / 0.2, 6) for b in strip.hbars if b.kind == "link leg"]
    assert max(links) > 29.5 / 0.2 and all(k == int(k) for k in links)  # past the end, on the designed pitch
    assert C.conflicts(strip, rule, 20.0, C.pile_bars(strip))  # its bars meet the beam's there


def test_the_end_piles_are_in_the_deck_in_the_bar_file_the_clash_check_and_the_drawings():
    """End to end: a deck 20 m long along the berth with its ends trimmed 2 m (to Y ±8) and three piles:
    under it, in its end strip at Y 9 (under the model's deck) and 3.5 m past it, which the design leaves
    out. The pile in the strip connects to the deck like the other: one connection in the bar file, its
    head checked with the deck's bars laid on over it, no "no deck or beam found" on its drawing."""
    from test_slabs import deck_rows, piles_at

    from triton.design.export import pile_cages
    from triton.drawings import from_cages
    from triton.project import DrawingSettings
    from triton.validation import import_sheets

    def forces(x, y):
        return [0.0, 0.0, 0.0, 20.0, 30.0, -600.0 if abs(x + 4) < 1.5 else 150.0, 80.0, 0.0]

    pts = [(-4.0, 0.0), (-4.0, 9.0), (-4.0, 13.5)]
    span = {"y_range": (-10.0, 10.0)}
    wb = import_sheets(
        {
            "Deck-PT-B-Apron": deck_rows(forces, **span),
            "Deck-QP": deck_rows(lambda x, y: [0.0] * 5 + [100.0, 50.0, 0.0], **span),
            "Pile(1)-PT-B-Apron": piles_at(pts),
            "Pile(1)-QP": piles_at(pts, 1000.0),
        }
    )
    section = Section(
        name="S", elements={"Deck": SlabInput(thickness=800), "Pile(1)": PileInput(head_level=2.7)}
    )
    results = run_section(DesignSettings(), section, wb)
    assert results["end_trim"]["trim_m"] == 2.0 and results["slabs"][0]["box"]["Y"] == [-8.0, 8.0]
    assert results["outside"] == {"Pile(1)": {"piles": [[-4.0, 13.5]]}}
    C.apply_connections(results, section.clashes)
    p = results["piles"][0]
    assert p["positions"] == [[-4.0, 0.0], [-4.0, 9.0]]
    (g,) = p["connection_groups"]
    assert g["host"] == "Deck" and g["positions"] == [0, 1]
    d = pile_cages("x", results, clashes=section.clashes)
    assert [q["connection"]["host"] for q in d["piles"][0]["positions"]] == ["Deck", "Deck"]
    assert d["left_off"] == [{"element": "Pile(1)", "part": "pile", "x": -4.0, "y": 13.5}]
    views = [v for v in from_cages(d, DrawingSettings())["views"] if v["element"] == "Pile(1)"]
    assert views and not any("no deck or beam" in c for v in views for c in v["caption"])
    heads, _ = C.heads(section.clashes, DesignSettings(), d, results)
    assert [(h.index, h.host.element, h.host.run_on) for h in heads] == [
        (0, "Deck", False),
        (1, "Deck", True),
    ]
    assert any(b.along == "X" and abs(b.at - 9.0) < 0.3 for b in heads[1].hbars)  # past Y 8, laid on
