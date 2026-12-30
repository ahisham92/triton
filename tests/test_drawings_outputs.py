"""What the drawings file hands to its writers (Revit, the DXF, the sheets): no empty text, dimensions whose
words Revit can show, text types by height and views at their scales in the Revit code, R12 text, tables
without a scale, the approach slab's words, and a corner's parts kept apart on the slab sheets."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from test_drawings_slab import deck, draw, texts, view

from triton import revit, sheets
from triton.drawings import View, _crosses, _table, from_cages, text_boxes, text_overlaps
from triton.dxf import _cad_text
from triton.project import DrawingSettings, ProjectInfo

SAMPLE = json.loads((Path(__file__).parent / "data" / "sample_cages.json").read_text("utf-8"))


def approach() -> dict:
    """An approach slab as the bar file gives it (made-up sizes and bars)."""
    return {
        "element": "Approach Slab",
        "length_m": 5.0,
        "thickness_mm": 350.0,
        "cover_top_mm": 50.0,
        "cover_bottom_mm": 75.0,
        "joint_mm": 20.0,
        "bottom": {"bars": "Ø20 @ 150", "phi": 20, "spacing_mm": 150.0},
        "top": {"bars": "Ø16 @ 200", "phi": 16, "spacing_mm": 200.0},
        "distribution": {"bottom": "Ø12 @ 200", "top": "Ø10 @ 200"},
        "links": 650.0,
        "links_zone_m": 2.0,
        "ledge": {
            "projection_mm": 350.0,
            "depth_mm": 500.0,
            "top_below_beam_top_mm": 370.0,
            "cover_mm": 50.0,
            "bearing_width_mm": 120.0,
            "bearing_thickness_mm": 20.0,
            "edge_distance_mm": 40.0,
            "tie": "Ø16 @ 150",
            "tie_phi": 16,
            "links": "closed Ø10 @ 150 (2 legs)",
            "hanger": "Ø16 @ 150 vertical legs at the beam's land face",
        },
    }


def with_approach() -> dict:
    return from_cages({**copy.deepcopy(SAMPLE), "approach": [approach()]}, DrawingSettings())


def all_texts(items: list[dict]) -> list[dict]:
    out = []
    for it in items:
        if "fallback" in it:
            out += all_texts(it["fallback"])
        elif it["type"] == "text":
            out.append(it)
    return out


# --- S1: no empty text (Revit makes no empty text note) ------------------------------------------------


def test_a_table_writes_no_text_for_an_empty_cell():
    v = View("t", "t", 100, "E")
    _table(v, (0.0, 0.0), "MARKS", ["MARK", "STRIP"], [["BX01", "C.S."], ["BY01", ""], ["BY02", "  "]])
    words = [t["text"] for t in all_texts(v.items)]
    assert words == ["MARKS", "MARK", "STRIP", "BX01", "C.S.", "BY01", "BY02"]
    # The lines of the table are all there: three rows and the heading, two columns.
    assert sum(1 for i in v.items if i["type"] == "line") == (3 + 2) + 1 + 3


def test_no_drawing_has_an_empty_text():
    for out in (with_approach(), draw()):
        for v in out["views"]:
            assert all(t["text"].strip() for t in all_texts(v["items"])), v["name"]


def test_the_revit_code_skips_empty_text_and_leaves_out_what_revit_refuses():
    code = revit.devkit_code()
    assert "if (words.Trim().Length == 0) continue;" in code
    # Each item in its own try: one Revit refuses is counted and listed, the rest still drawn.
    loop = code[code.index("drawItems = delegate") : code.index("drawView = delegate")]
    assert loop.index("try") < loop.index('if (type == "family")')
    assert "leftOut++;" in loop and "note(" in loop
    assert "were left out" in code
    # The Python script for pyRevit and Dynamo skips empty text too.
    assert 'elif t == "text" and it["text"].strip():' in revit.script()


# --- S3: dimensions whose words are not the plain length ---------------------------------------------


def dims_of(v: View) -> list[dict]:
    return [i for i in v.items if i["type"] == "dim"]


def test_a_dimension_says_how_revit_shows_its_words():
    v = View("t", "t", 25, "E")
    v.dim((0.0, 0.0), (1200.0, 0.0), -100.0)  # the length
    v.dim((0.0, 0.0), (1200.0, 0.0), -100.0, "ø1200")  # round it: a prefix
    v.dim((0.0, 0.0), (1626.0, 0.0), -100.0, "ø 1626")
    v.dim((0.0, 0.0), (13200.0, 0.0), 100.0, "13200 (OF 29551)")  # a suffix
    v.dim((0.0, 0.0), (0.0, -6000.0), -100.0, "14000")  # a length drawn broken: not the length
    v.dim((0.0, 0.0), (200.0, 0.0), -100.0, "ø1200")  # 200 is not a number in the words
    plain, dia, dia2, part, broken, other = dims_of(v)
    assert not {"prefix", "suffix", "as_lines"} & set(plain)
    assert (dia["prefix"], dia["suffix"]) == ("ø", "") and "as_lines" not in dia
    assert (dia2["prefix"], dia2["suffix"]) == ("ø ", "")
    assert (part["prefix"], part["suffix"]) == ("", " (OF 29551)")
    assert broken["as_lines"] is True and "prefix" not in broken
    assert other["as_lines"] is True
    # The words stay on the dimension and in its fallback, as the PDF and DXF draw them.
    for d in (dia, part, broken):
        assert d["text"] in [t["text"] for t in all_texts(d["fallback"])]


def test_the_revit_code_sets_prefix_and_suffix_and_draws_the_rest_as_lines():
    code = revit.devkit_code()
    dim = code[code.index("drawDim = delegate") : code.index("drawItems = delegate")]
    assert 'get(it, "as_lines")' in dim and "return false;" in dim
    assert "dim.Prefix = pre;" in dim and "dim.Suffix = suf;" in dim
    # Words that are not the length (Revit would show the length): the fallback's lines and words.
    assert "double.TryParse(mid" in dim and "System.Math.Abs(shown - len) > 1.0" in dim


# --- S4: text types by height on paper, views at their drawings' scales -----------------------------


def test_the_revit_code_makes_a_text_type_per_height_and_a_view_per_scale():
    code = revit.devkit_code()
    assert "textTypeFor(th / System.Math.Max(1, view.Scale))" in code
    assert "BuiltInParameter.TEXT_SIZE" in code and ".Duplicate(name)" in code
    # The default: a new drafting view for each scale of the drawings ticked, at that scale.
    assert "view.Scale = atScale.Key;" in code
    # A drafting view drawn again gets its drawing's scale too.
    assert 'old.Scale = System.Math.Max(1, (int)num(v, "scale"));' in code


def _code_only(code: str) -> str:
    """The C# without its comments, strings and characters (verbatim strings too)."""
    out, i, n = [], 0, len(code)
    while i < n:
        c = code[i]
        if code.startswith("//", i):
            i = code.find("\n", i)
            i = n if i < 0 else i
        elif code.startswith('@"', i):
            i += 2
            while i < n and not (code[i] == '"' and code[i + 1 : i + 2] != '"'):
                i += 2 if code[i] == '"' else 1
            i += 1
            out.append('""')
        elif c in "\"'":
            j = i + 1
            while code[j] != c:
                j += 2 if code[j] == "\\" else 1
            out.append(c + c)
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def test_the_revit_code_is_c_sharp_5_with_its_brackets_matched():
    bare = _code_only(revit.devkit_code())
    stack = []
    for ch in bare:
        if ch in "([{":
            stack.append(ch)
        elif ch in ")]}":
            assert stack and stack.pop() + ch in ("()", "[]", "{}")
    assert not stack
    # C# 5: no interpolated strings, no null-conditional members, no nameof.
    assert '$"' not in bare and "?." not in bare and "nameof(" not in bare


# --- S8: R12 text ------------------------------------------------------------------------------------


def test_dxf_text_spells_out_what_r12_cannot_show():
    assert _cad_text("shear links 809 mm²/m²") == "shear links 809 mm2/m2"
    assert _cad_text("Ø12 @150, ø16, 45° ± 5, 1×2 m³") == "%%c12 @150, %%c16, 45%%d %%p 5, 1x2 m3"
    assert _cad_text("Deck · Part 1 – café “a” ‘b’ … µm") == "Deck - Part 1 - cafe \"a\" 'b' ... um"
    for c in sheets._SWAP:  # every character the PDF spells out, the DXF too
        assert "?" not in _cad_text(c), c
    assert _cad_text("θ") == "?"  # nothing to spell it with


def test_every_text_of_the_drawings_reads_in_the_dxf():
    for out in (with_approach(), draw()):
        for v in out["views"]:
            for t in all_texts(v["items"]):
                assert "?" not in _cad_text(t["text"]) or "?" in t["text"], t["text"]


# --- S12: no scale under a table ---------------------------------------------------------------------


def test_the_bar_marks_tables_have_no_scale_but_the_plans_do():
    out = draw()
    table = view(out, "Deck - bar marks")
    assert not [t for t in texts(table) if t["text"].startswith("SCALE")]
    assert any(t["text"] == "DECK - ADDITIONAL BAR MARKS" for t in texts(table))
    plan = view(out, "Deck - bottom plan M11")
    assert [t["text"] for t in texts(plan) if t["text"].startswith("SCALE")] == ["SCALE: 1 : 100"]


# --- S7 and S6: the approach slab's words ------------------------------------------------------------


def test_the_approach_slab_says_in_x_and_y_direction_in_capitals_clear_of_its_dimensions():
    v = next(v for v in with_approach()["views"] if v["name"] == "Approach Slab - section")
    words = [t["text"] for t in all_texts(v["items"]) if t.get("role") not in ("title", "caption", "bp")]
    assert "TOP ø16 @200 IN X DIRECTION, ø10 @200 IN Y DIRECTION" in words
    assert "BOTTOM ø20 @150 IN X DIRECTION, ø12 @200 IN Y DIRECTION" in words
    assert "LEDGE TIE U-BARS ø16 @150, 45ø INTO THE BEAM" in words
    assert "LEDGE LINKS: CLOSED ø10 @150 (2 LEGS)" in words
    for w in words + v["caption"]:
        low = f" {w.lower()} "
        assert " along " not in low and " across " not in low and "(main)" not in low, w
    assert all(w == w.upper().replace("Ø", "ø") for w in words) and not any("Ø" in w for w in words)
    # No words over the dimension figures, and no dimension line through the words.
    assert text_overlaps(v["items"]) == []
    labels = [b for b, w in text_boxes(v["items"]) if w in words and not re.fullmatch(r"\d+", w)]
    for d in (i for i in v["items"] if i["type"] == "dim"):
        for ln in (i for i in d["fallback"] if i["type"] == "line"):
            assert not _crosses(tuple(ln["a"]), tuple(ln["b"]), labels), ln


# --- S2: a corner's parts kept apart on the slab sheets ----------------------------------------------


def block(name: str, w: float, h: float, element: str) -> dict:
    """A slab view whose drawing is a w x h mm rectangle on paper at 1:100."""
    v = View(name, name, 100, element)
    v.rect("concrete", (0.0, 0.0), (w * 100, -h * 100))
    v.group = "slab"
    return v.as_dict()


def test_a_corners_parts_keep_their_slab_views_together_and_apart():
    one, two = "Deck · Part 1", "Deck · Part 2"
    views = [
        *[block(f"{one} - plan {k}", 330, 320, one) for k in range(4)],  # fill an A0 sheet
        block(f"{one} - long section 1", 880, 140, one),
        block(f"{one} - long section 2", 880, 140, one),
        block(f"{one} - bar marks", 400, 260, one),  # leaves room beside it on the second sheet
        block(f"{two} - plan M11", 330, 420, two),  # fits in that room, but the next plans do not
        block(f"{two} - plan M22", 330, 250, two),
        block(f"{two} - plan top M11", 330, 420, two),
        block(f"{two} - plan top M22", 330, 250, two),
        block(f"{two} - bar marks", 300, 150, two),
    ]
    data = {"project": "P", "section": "Corner", "layers": {}, "views": views}
    out = sheets.compose(data, ProjectInfo(name="P", number="1"), DrawingSettings(sheet_size="A0"))
    on = {p["name"]: k for k, sh in enumerate(out) for p in sh["views"]}
    for sh in out:  # never the two parts on one sheet
        assert len({data["views"][p["index"]]["element"] for p in sh["views"]}) == 1, sh["number"]
    plans = {on[f"{two} - {n}"] for n in ("plan M11", "plan M22", "plan top M11", "plan top M22")}
    assert len(plans) == 1 and on[f"{two} - bar marks"] >= plans.pop()
    # In order: Part 2's sheets after Part 1's.
    assert max(on[v["name"]] for v in views if v["element"] == one) < min(
        on[v["name"]] for v in views if v["element"] == two
    )
    # One element (no parts): a view fills the room left on an earlier sheet, as before.
    flat = [{**v, "element": "Deck"} for v in views]
    out = sheets.compose(
        {**data, "views": flat}, ProjectInfo(name="P", number="1"), DrawingSettings(sheet_size="A0")
    )
    on = {p["name"]: k for k, sh in enumerate(out) for p in sh["views"]}
    assert on[f"{two} - plan M11"] == on[f"{one} - bar marks"] < on[f"{two} - plan M22"]


def test_the_sample_deck_still_packs_as_before():
    data = draw(deck())
    out = sheets.compose(data, ProjectInfo(name="P", number="1"))
    placed = sorted(p["index"] for sh in out for p in sh["views"])
    assert placed == list(range(len(data["views"])))
