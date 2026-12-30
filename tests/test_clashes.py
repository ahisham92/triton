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


def test_the_front_beam_is_checked_against_the_water():
    from triton.project import WaterLevel

    section = Section(name="S")
    section.site.water_levels = [WaterLevel(name="MHWS", level=0.945), WaterLevel(name="LAT", level=0.0)]
    project = Project(sections=[section])
    beam = {"element": "Front Beam", "kind": "front_beam", "level_m": 2.7, "depth_mm": 1600.0}
    rear = {**beam, "element": "Rear Beam", "kind": "rear_beam"}
    rule = ClashSettings(plate_level="mid")  # the plates at mid-depth: the soffit 0.8 m under the level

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
