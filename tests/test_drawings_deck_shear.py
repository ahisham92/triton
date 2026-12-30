"""A deck's shear check when its section's results hold no piles: the design cannot leave out the shear
within 2d of the pile faces, so a failing shear check is reported as not checked, not as a failure; any
other check that fails still shows as a failure (small synthetic designs)."""

from __future__ import annotations

import pytest
from test_drawings_piledata import pile_result

from triton.design.export import NO_PILES_SHEAR, pile_cages
from triton.drawings import TEXT_MM, from_cages
from triton.project import DrawingSettings

NOT_CHECKED = (
    "CHECK: SHEAR AND THE SHEAR LINKS DRAWN NOT CHECKED: THIS SECTION'S RESULTS HOLD NO PILES, SO THE SHEAR "
    "AT THE PILE HEADS CANNOT BE LEFT OUT. DESIGN THE DECK WITH THE FULL WORKBOOK."
)


def mesh(phi: int, z: float) -> dict:
    bars = [{"diameter_mm": phi, "spacing_mm": 150.0, "kind": "mesh"}]
    lay = {"layer": 1, "text": f"Ø{phi} @ 150", "from_face_mm": z, "as_mm2_per_m": 1340, "bars": bars}
    return {"cover_mm": 50, "basic": {"phi": phi, "spacing_mm": 150.0}, "mesh_bar_layers": [lay], "zones": []}


def deck(**extra) -> dict:
    """A deck's design result as the runner keeps it: 600 thick, X -20 to 0, Y -8.4 to 8.4, the meshes
    alone and two shear link zones; its shear check failing (above VRd,max), its bars passing."""
    links = [
        {"x": [-20.0, -10.0], "y": [-8.4, 8.4], "phi": 12, "sx_mm": 300.0, "sy_mm": 300.0},
        {"x": [-10.0, 0.0], "y": [-8.4, 8.4], "phi": 20, "sx_mm": 150.0, "sy_mm": 150.0},
    ]
    d = {
        "element": "Deck",
        "kind": "slab",
        "thickness_mm": 600.0,
        "level_m": 2.5,
        "box": {"X": [-20.0, 0.0], "Y": [-8.4, 8.4]},
        "layers": {
            "bottom_x": mesh(20, 60),
            "bottom_y": mesh(16, 80),
            "top_x": mesh(16, 58),
            "top_y": mesh(16, 74),
        },
        "shear": {"links": links, "utilisation": 1.812, "passed": False, "notes": []},
        "punching": [],
        "restraint": {"check": "off", "layers": {}},
        "utilisation": 0.988,
        "passed": False,
    }
    d.update(extra)
    return d


def section(d: dict, piles: bool = False) -> dict:
    """The section's results: the deck, and a pile of its own with ``piles``."""
    return {"slabs": [d], "piles": [pile_result()] if piles else []}


def check_of(results: dict, **kw) -> dict:
    (s,) = pile_cages("x", results, **kw)["slabs"]
    return {k: s[k] for k in ("passed", "utilisation", "failing", "not_checked")}


def deck_views(results: dict) -> list[dict]:
    return [
        v for v in from_cages(pile_cages("x", results), DrawingSettings())["views"] if v["element"] == "Deck"
    ]


def notes(v: dict) -> list[str]:
    """The CHECK notes drawn over a view (each note's wrapped lines joined), not its caption."""
    out: list[str] = []
    at = None  # where the lines of the note being read start
    for i in v["items"]:
        words = i["type"] == "text" and "role" not in i
        if words and i["text"].startswith("CHECK"):
            out.append(i["text"])
            at = i["at"][0]
        elif words and i["at"][0] == at:
            out[-1] += " " + i["text"]
        else:
            at = None
    return out


def note_items(v: dict) -> list[dict]:
    return [i for i in v["items"] if i["type"] == "text" and "role" not in i and "NOT CHECKED" in i["text"]]


def test_a_deck_failing_only_on_shear_with_no_piles_in_its_section_is_not_checked_not_failed():
    c = check_of(section(deck()))
    assert c["passed"] is None and c["failing"] == []
    assert c["not_checked"] == [{"check": "shear", "why": NO_PILES_SHEAR}]
    assert c["utilisation"] == 0.988  # the design's, as it is
    out = deck_views(section(deck()))
    first, links = out[0], next(v for v in out if v["name"] == "Deck - shear links")
    for v in (first, links):  # over the deck plan and the shear link zones, in full
        assert notes(v) == [NOT_CHECKED], v["name"]
        assert all(abs(i["h"] - TEXT_MM * v["scale"]) < 0.1 for i in note_items(v))
    sections = [v for v in out if any(c.startswith("Shear links drawn straight") for c in v["caption"])]
    assert sections  # the long sections draw the links: the same note over them
    for v in sections:
        assert notes(v) == [NOT_CHECKED], v["name"]
    for v in out:
        assert "NOT PASSED" not in " ".join(notes(v)) and not any("not passed" in c for c in v["caption"])
        if v is not first and v is not links and v not in sections:
            assert notes(v) == [], v["name"]


def test_the_same_deck_with_a_pile_in_its_section_fails_as_before():
    c = check_of(section(deck(), piles=True))
    assert c["passed"] is False and c["not_checked"] == []
    assert c["failing"] == ["shear check not passed (utilisation 1.81)"]
    out = deck_views(section(deck(), piles=True))
    assert notes(out[0]) == ["CHECK: DESIGN NOT PASSED - SEE NOTE BELOW"]
    assert all(notes(v) and "NOT CHECKED" not in " ".join(notes(v)) for v in out)
    assert "CHECK: design not passed: shear check not passed (utilisation 1.81)" in " ".join(
        out[0]["caption"]
    )


def test_a_pick_of_the_deck_alone_goes_by_the_whole_sections_piles():
    # An export of the deck alone holds no piles, but the section it was designed in does.
    c = check_of(section(deck()), piles_in_section=True)
    assert c["passed"] is False and c["not_checked"] == [] and c["failing"]


@pytest.mark.parametrize(
    "found",
    [
        {"punching": [{"pile": "Pile(1)", "passed": True, "utilisation": 0.6}]},
        # "Punching for" leaving every head out, or piles with no results to check punching with.
        {"notes": ["1 pile heads inside the slab: results inside them are left out."]},
    ],
)
def test_a_deck_whose_design_found_pile_heads_fails_on_shear_with_no_piles_in_the_results(found):
    # The Deck designed alone in a section whose workbook has the piles: its design found them and left
    # out the shear near them, so a failing shear check is a real failure.
    c = check_of(section(deck(**found)))
    assert c["passed"] is False and c["not_checked"] == []
    assert c["failing"] == ["shear check not passed (utilisation 1.81)"]
    out = deck_views(section(deck(**found)))
    assert notes(out[0]) == ["CHECK: DESIGN NOT PASSED - SEE NOTE BELOW"]
    assert all(notes(v) and "NOT CHECKED" not in " ".join(notes(v)) for v in out)


def test_the_deck_designed_alone_with_the_piles_in_its_workbook_is_checked():
    # The slab design's own record of the pile heads it found, with no pile designed and no punching
    # checked ("Punching for" another pile): its failing shear check is a failure.
    from test_slabs import deck_workbook

    from triton.design.runner import run_section
    from triton.project import DesignSettings, PileInput, Section, SlabInput

    slab = SlabInput(thickness=800, crack_width_limit=0.3, crack_width_limit_bottom=0.3, punching_piles=["P"])
    els = {"Deck": slab, "Pile(1)": PileInput(head_level=2.7)}
    res = run_section(DesignSettings(), Section(elements=els, end_trim=0.0), deck_workbook(), only=["Deck"])
    (d,) = res["slabs"]
    assert not res.get("piles") and d["punching"] == []
    d["shear"]["passed"], d["passed"] = False, False
    c = check_of({**res, "slabs": [d]})
    assert c["passed"] is False and c["not_checked"] == []
    assert any(x.startswith("shear check not passed") for x in c["failing"])


@pytest.mark.parametrize(
    "other, why",
    [
        ({"utilisation": 1.05}, None),  # the bars
        ({"restraint": {"check": "design", "layers": {"top_x": {"passed": False}}}}, None),
        ({"openings": {"manholes": [{"name": "Manhole 1", "passed": False}], "channels": []}}, None),
        ({"failure": ["Manhole 1 fails with the bars drawn (Openings tab)."]}, "Manhole 1 fails"),
    ],
)
def test_a_deck_failing_on_shear_and_another_check_with_no_piles_still_fails_on_the_other(other, why):
    d = deck(**other)
    c = check_of(section(d))
    assert c["passed"] is False and c["not_checked"] == [{"check": "shear", "why": NO_PILES_SHEAR}]
    assert not any("shear" in x for x in c["failing"])
    assert why is None or any(why in x for x in c["failing"])
    out = deck_views(section(d))
    first, links = out[0], next(v for v in out if v["name"] == "Deck - shear links")
    assert notes(first)[0].startswith("CHECK: DESIGN NOT PASSED") and notes(first)[1:] == [NOT_CHECKED]
    assert notes(links)[1:] == [NOT_CHECKED]
    assert all(notes(v)[0].startswith("CHECK: DESIGN NOT PASSED") for v in out)
    cap = " ".join(first["caption"])
    assert "CHECK: design not passed" in cap and "shear check" not in cap


def test_a_restraint_reported_not_designed_for_is_no_failure():
    # "Report only": the restraint crack width is shown but chooses no bars and counts in no pass.
    d = deck(restraint={"check": "report", "layers": {"top_x": {"passed": False, "wk": 0.4, "limit": 0.3}}})
    c = check_of(section(d))
    assert c == {"passed": None, "utilisation": 0.988, "failing": [], "not_checked": c["not_checked"]}
    assert c["not_checked"] == [{"check": "shear", "why": NO_PILES_SHEAR}]
    out = deck_views(section(d))
    first, links = out[0], next(v for v in out if v["name"] == "Deck - shear links")
    assert notes(first) == [NOT_CHECKED] and notes(links) == [NOT_CHECKED]
    assert not any("not passed" in x for v in out for x in v["caption"])


def test_a_deck_checked_as_drawn_leaves_its_shear_findings_out_of_the_failure():
    from triton.design.drawn import finding, sentences

    strut = finding("Shear, concrete strut", "0 to 3 m from the front line", 2900.0, 2400.0, "kN/m")
    spacing = finding("Link spacing", "Ø12 @ 300 × 300", 300.0, 270.0, "mm")

    def drawn(*found: dict) -> dict:
        return {"drawn": {"fails": len(found), "findings": list(found)}, "failure": sentences(list(found))}

    # Its utilisation counts the shear, so it is not given.
    c = check_of(section(deck(**drawn(strut), utilisation=1.21)))
    assert c == {"passed": None, "utilisation": None, "failing": [], "not_checked": c["not_checked"]}
    assert c["not_checked"] == [{"check": "shear", "why": NO_PILES_SHEAR}]
    # A link spacing past the rule fails whatever the piles.
    c = check_of(section(deck(**drawn(strut, spacing), utilisation=1.21)))
    assert c["passed"] is False and c["failing"] == sentences([spacing]) and c["not_checked"]


def test_a_deck_whose_shear_passed_has_nothing_not_checked():
    c = check_of(section(deck(shear={"links": [], "utilisation": 0.5, "passed": True}, passed=True)))
    assert c == {"passed": True, "utilisation": 0.988, "failing": [], "not_checked": []}
    assert not any(
        notes(v) for v in deck_views(section(deck(shear={"links": [], "passed": True}, passed=True)))
    )
