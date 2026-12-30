"""A beam's or deck's own top of concrete level (set on the element): when set, its top of concrete is that
level and its soffit that level less its depth or thickness, whatever the Plaxis plate level and the
Clashes setting; empty, everything stays as it was. Synthetic data only."""

from __future__ import annotations

import pytest
from test_beams import beam_rows, pile_line, uniform
from test_slabs import deck_workbook

from triton import clashes as C
from triton import fresh
from triton import furniture as F
from triton.design.export import pile_cages
from triton.design.runner import run_section
from triton.drawings import _beam_top, drawings, from_cages
from triton.project import (
    ApproachSlabInput,
    BeamInput,
    ClashSettings,
    DesignSettings,
    DrawingSettings,
    PileInput,
    Project,
    Section,
    SlabInput,
    WaterLevel,
)
from triton.site3d import _soffit, sizes
from triton.validation import import_sheets

PLATE = 2.7  # the Plaxis plate level of every synthetic beam and deck here
DEPTH = 1800.0  # the beam's depth (mm)
TOP = 3.2  # the beam's own top of concrete level: soffit +1.40, the plate 0.5 m under the top


def _beam_book():
    """A front beam in Y direction at X 0 (plate +2.70) on a line of piles, their top nodes at the plate."""
    return import_sheets(
        {
            "Front Beam-PT-B-Apron": beam_rows(uniform(m22=150.0, q23=400.0, m11=300.0), z=PLATE),
            "Front Beam-QP": beam_rows(uniform(m22=100.0, m11=200.0), z=PLATE),
            "Pile(1)-PT-B-Apron": pile_line([0.0, 6.0, 12.0], z_top=PLATE),
            "Pile(1)-QP": pile_line([0.0, 6.0, 12.0], z_top=PLATE),
        }
    )


def _design(top: float | None, plate: str = "top"):
    section = Section(
        name="S",
        elements={"Front Beam": BeamInput(depth=DEPTH, top_level=top), "Pile(1)": PileInput()},
    )
    section.clashes.plate_level = plate
    results = run_section(DesignSettings(), section, _beam_book())
    results["run_at"] = "2026-12-30T10:00"
    C.apply_connections(results, section.clashes)
    return section, results


@pytest.fixture(scope="module")
def plain():
    return _design(None)


@pytest.fixture(scope="module")
def own():
    return _design(TOP)


def _connections(bar: dict) -> list[dict]:
    return [q["connection"] for p in bar["piles"] for q in p["positions"] if q.get("connection")]


def _texts(v: dict) -> list[str]:
    return [i["text"] for i in v["items"] if i["type"] == "text"]


# --- Empty: as before -----------------------------------------------------------------------------------


def test_empty_keeps_the_levels_from_the_plate_and_the_clashes_setting(plain):
    section, results = plain
    (b,) = results["beams"]
    assert "top_level_m" not in b
    bar = pile_cages("P", results, "S", section.clashes)
    (e,) = bar["beams"]
    assert "top_level_m" not in e  # bar files of beams without one stay as they were
    assert e["top_m"] == PLATE  # the plate at the top of the concrete (the default)
    mid = pile_cages("P", results, "S", ClashSettings(plate_level="mid"))
    assert mid["beams"][0]["top_m"] == pytest.approx(PLATE + DEPTH / 2000)
    given = pile_cages("P", results, "S", ClashSettings(top_levels={"Front Beam": 3.0}))
    assert given["beams"][0]["top_m"] == 3.0  # a top level given on the Clashes tab, as before
    (host,) = C._hosts(section.clashes, bar, results)
    assert host.top == pytest.approx(PLATE) and host.soffit == pytest.approx(PLATE - DEPTH / 1000)
    (mhost,) = C._hosts(ClashSettings(plate_level="mid"), mid, results)
    assert mhost.top == pytest.approx(PLATE + 0.9) and mhost.soffit == pytest.approx(PLATE - 0.9)
    # A pile with no top level sits at the plate less the beam's depth.
    (p,) = results["piles"]
    assert p["section"]["head_level_m"] == pytest.approx(PLATE - DEPTH / 1000)
    assert any("the Front Beam level in the Plaxis model" in n for n in p["notes"])
    conns = _connections(bar)
    assert conns and all(c["host_top_m"] == PLATE for c in conns)
    assert not any("SET ON THE ELEMENT" in n for n in C.assumptions(section.clashes, DesignSettings(), bar))


def test_empty_draws_the_beam_at_the_plate(plain):
    section, results = plain
    views = {
        v["name"]: v for v in drawings("P", results, DrawingSettings(), "S", clashes=section.clashes)["views"]
    }
    assert {"+2.70", "+0.90"} <= set(_texts(views["Front Beam - section"]))
    assert not any("SET ON THE ELEMENT" in t for t in _texts(views["Pile layout plan"]))


# --- Set: the element's own top and soffit --------------------------------------------------------------


@pytest.mark.parametrize("rule", [ClashSettings(), ClashSettings(plate_level="mid")])
def test_a_set_top_level_moves_the_top_and_soffit_in_the_bar_file(own, rule):
    _, results = own
    (b,) = results["beams"]
    assert b["top_level_m"] == TOP and b["level_m"] == PLATE  # the plate stays where the model has it
    bar = pile_cages("P", results, "S", rule)
    (e,) = bar["beams"]
    assert e["top_level_m"] == TOP and e["top_m"] == TOP  # over either plate setting
    (host,) = C._hosts(rule, bar, results)
    assert host.top == TOP and host.soffit == pytest.approx(TOP - DEPTH / 1000)  # +1.40
    # Over a top level given for it on the Clashes tab too.
    given = rule.model_copy(update={"top_levels": {"Front Beam": 3.0}})
    assert pile_cages("P", results, "S", given)["beams"][0]["top_m"] == TOP


def test_the_pile_connections_and_heads_follow_the_set_level(own):
    section, results = own
    (p,) = results["piles"]
    # The pile had no top level: it sits at the new soffit, 3.20 - 1.80.
    assert p["section"]["head_level_m"] == pytest.approx(TOP - DEPTH / 1000)
    assert any("top of concrete level (3.2 m, set on it)" in n for n in p["notes"])
    conns = p["connections"]  # kept with the design (apply_connections)
    kept = [c for c in conns if c]
    assert kept and all(c["host_top_m"] == TOP and c["host_soffit_m"] == pytest.approx(1.4) for c in kept)
    bar = pile_cages("P", results, "S", section.clashes)
    assert all(c["host_top_m"] == TOP for c in _connections(bar))
    heads, _ = C.heads(section.clashes, DesignSettings(), bar, results)
    assert heads and all(h.host.top == TOP and h.z0 == pytest.approx(1.4) for h in heads)
    words = " ".join(C.assumptions(section.clashes, DesignSettings(), bar))
    assert "Top of concrete set on the element: Front Beam +3.20 m." in words


def test_the_drawings_take_the_set_level(own):
    section, results = own
    bar = pile_cages("P", results, "S", section.clashes)
    assert _beam_top(bar["beams"][0], bar["piles"]) == TOP
    assert _beam_top(bar["beams"][0], []) == TOP  # without the piles' connections too
    views = {
        v["name"]: v for v in drawings("P", results, DrawingSettings(), "S", clashes=section.clashes)["views"]
    }
    for name in ("Front Beam - section", "Front Beam - elevation"):
        assert {"+3.20", "+1.40"} <= set(_texts(views[name]))
    assert any("top of beam +3.20" in c for c in views["Front Beam - section"]["caption"])
    plan = " ".join(_texts(views["Pile layout plan"]))
    assert "TOP OF CONCRETE SET ON THE ELEMENT:" in plan and "FRONT BEAM +3.20." in plan
    assert "+1.40 CD" in _texts(views["Pile(1) - elevation"])  # the pile head at the new soffit


def test_the_water_check_takes_the_set_soffit():
    section = Section(name="S")
    section.site.water_levels = [WaterLevel(name="HW", level=1.2), WaterLevel(name="LW", level=0.1)]
    section.furniture.protrusion = False
    project = Project(sections=[section])
    beam = {"element": "Front Beam", "kind": "front_beam", "level_m": PLATE, "depth_mm": DEPTH}
    (plain,) = C.water_check(project, section, ClashSettings(), {"beams": [beam]})
    assert plain["level_m"] == pytest.approx(0.9) and plain["status"] == "in the tidal zone"
    (own,) = C.water_check(project, section, ClashSettings(), {"beams": [{**beam, "top_level_m": TOP}]})
    assert own["level_m"] == pytest.approx(1.4) and own["severity"] == "warning"  # 0.2 m above HW


def test_a_deck_with_its_own_top_level():
    """The deck (800 thick, plate +2.70) set to +3.50: its soffit +2.70; a pile with no top level under
    it sits there."""
    section = Section(
        name="S", elements={"Deck": SlabInput(thickness=800, top_level=3.5), "Pile(1)": PileInput()}
    )
    results = run_section(DesignSettings(), section, deck_workbook())
    (d,) = results["slabs"]
    assert d["top_level_m"] == 3.5
    (p,) = results["piles"]
    assert p["section"]["head_level_m"] == pytest.approx(2.7)
    C.apply_connections(results, section.clashes)
    bar = pile_cages("P", results, "S", section.clashes)
    (s,) = bar["slabs"]
    assert s["top_level_m"] == 3.5 and s["top_m"] == 3.5
    (host,) = C._hosts(section.clashes, bar, results)
    assert host.top == 3.5 and host.soffit == pytest.approx(2.7)
    assert all(c["host_soffit_m"] == pytest.approx(2.7) for c in _connections(bar))
    # The deck's long section without the piles' connections: from its own level, not the plate's.
    views = {v["name"]: v for v in from_cages({**bar, "piles": []}, DrawingSettings())["views"]}
    (cut,) = [v for n, v in views.items() if n.startswith("Deck - slab reinforcement in X")]
    assert any("800 slab, soffit +2.70, top +3.50" in c for c in cut["caption"])


# --- 3D, furniture and the default pile head from the inputs --------------------------------------------


def _geometry() -> list[dict]:
    return [
        {"element": "Front Beam", "type": "front_beam", "kind": "plate", "box": _box(-1.0, 1.0)},
        {"element": "Deck", "type": "slab", "kind": "plate", "box": _box(-20.0, -1.0)},
        {
            "element": "Pile(1)",
            "type": "pile",
            "kind": "beam",
            "lines": [[-8.0, 5.0 * i, 1.0, -25.0] for i in range(4)],
        },
    ]


def _box(x0: float, x1: float) -> dict:
    return {"X": [x0, x1], "Y": [0.0, 20.0], "Z": [PLATE, PLATE]}


def _section(beam_top: float | None = None, deck_top: float | None = None) -> Section:
    return Section(
        name="S",
        elements={
            "Front Beam": BeamInput(depth=DEPTH, width=2000.0, top_level=beam_top),
            "Deck": SlabInput(thickness=700, top_level=deck_top),
            "Pile(1)": PileInput(),
        },
    )


def test_the_3d_view_places_the_beam_and_deck_by_their_own_level():
    plain = sizes(_section(), _geometry())
    assert plain["Front Beam"] == {"t": 1.8, "at": "top", "w": 2.0}  # as before: no "top"
    assert "top" not in plain["Deck"]
    assert _soffit(_section(), _geometry()) == pytest.approx(PLATE - 0.7)
    s = _section(TOP, 3.4)
    s.clashes.top_levels = {"Front Beam": 3.0}
    own = sizes(s, _geometry())
    assert own["Front Beam"]["top"] == TOP and own["Deck"]["top"] == 3.4  # the element's own wins
    assert _soffit(s, _geometry()) == pytest.approx(3.4 - 0.7)


def test_the_cope_is_the_front_beam_top_level():
    p = Project(sections=[_section()])
    assert F.berth_frame(p, p.sections[0], _geometry())["cope_m"] == PLATE
    p.sections[0].clashes.plate_level = "mid"
    assert F.berth_frame(p, p.sections[0], _geometry())["cope_m"] == pytest.approx(PLATE + 0.9)
    p = Project(sections=[_section(TOP)])
    p.sections[0].clashes.plate_level = "mid"
    assert F.berth_frame(p, p.sections[0], _geometry())["cope_m"] == TOP


# --- The fingerprint ------------------------------------------------------------------------------------


def _project(beam: dict, deck: dict, pile: dict | None = None) -> Project:
    return Project.model_validate(
        {
            "id": "0123456789ab",
            "info": {"name": "Q"},
            "sections": [
                {
                    "id": "abcdef12",
                    "name": "S",
                    "elements": {
                        "Rear Beam": {"kind": "rear_beam", "depth": 2000, **beam},
                        "Deck": {"kind": "slab", "thickness": 700, **deck},
                        "Pile(1)": {"kind": "pile", "diameter": 1200, **(pile or {})},
                        "Pile(2)": {"kind": "pile", "diameter": 1200, "head_level": 1.0},
                    },
                }
            ],
        }
    )


def _parts(p: Project) -> tuple[dict, dict]:
    s = p.sections[0]
    return fresh.fingerprint(p, s, None), fresh.supports(s)


def test_an_empty_top_level_leaves_the_fingerprint_alone():
    absent = _project({}, {})
    empty = _project({"top_level": None}, {"top_level": None})
    absent.approach = empty.approach = ApproachSlabInput()
    assert _parts(absent) == _parts(empty)
    # (The hash each element had before the field existed: test_beams, test_construction_joints.)
    s = absent.sections[0]
    now = fresh.fingerprint(absent, s, None)
    s.elements["Deck"].top_level = 3.4
    assert fresh.fingerprint(absent, s, None)["Deck"] != now["Deck"]


def test_a_set_top_level_counts_for_every_part_that_reads_it():
    p0, p1 = _project({}, {}), _project({"top_level": 3.6}, {})
    for p in (p0, p1):
        p.approach = ApproachSlabInput()
    (f0, u0), (f1, u1) = _parts(p0), _parts(p1)
    assert f1["Rear Beam"] != f0["Rear Beam"]  # its own design (construction joints, bar file)
    assert f1["Pile(1)"] != f0["Pile(1)"]  # no top level: it takes the beam's soffit
    assert f1["Pile(2)"] == f0["Pile(2)"]  # its own top level: not read
    assert f1["Deck"] == f0["Deck"]  # the deck's own inputs are unchanged ...
    assert u1["Deck"] != u0["Deck"]  # ... but the pile heads under it may move
    assert f1[fresh.APPROACH] == f0[fresh.APPROACH]  # the approach slab reads no beam level
    # A pile with its own top level set reads none of them.
    q0, q1 = _project({}, {}, {"head_level": 1.5}), _project({"top_level": 3.6}, {}, {"head_level": 1.5})
    assert _parts(q0)[0]["Pile(1)"] == _parts(q1)[0]["Pile(1)"]
    assert _parts(q0)[1] == _parts(q1)[1]
