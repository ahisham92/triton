"""Issue sheets: views packed at their own scales on framed sheets with the office's title column, as a
PDF and as the DXF's sheet layout."""

from __future__ import annotations

import io
import json
import math
import re
from pathlib import Path

import pytest
from conftest import pile_sheet
from test_design import xlsx_bytes

from triton import dxf, pdfsheets, sheets
from triton.drawings import View, from_cages
from triton.project import TIDES, DrawingSettings, Project, ProjectInfo

SAMPLE = json.loads((Path(__file__).parent / "data" / "sample_cages.json").read_text("utf-8"))
INFO = ProjectInfo(
    name="Berth 9 rehabilitation", number="P123", designer="A.B.", checker="C.D.", approver="E.F."
)


def sample() -> dict:
    return from_cages(SAMPLE, DrawingSettings())


def block(
    name: str, w: float, h: float, scale: int, group: str = "", stack: bool = False, element: str = "E"
):
    """A view whose drawing is a w x h mm rectangle on paper (model mm = paper mm x scale)."""
    v = View(name, name, scale, element)
    v.rect("concrete", (0.0, 0.0), (w * scale, -h * scale))
    v.group, v.stack = group, stack
    return v.as_dict()


def drawings_of(*views: dict) -> dict:
    return {"project": "P", "section": "S1", "run_at": "2026-11-05T10:00", "layers": {}, "views": list(views)}


def overlaps(a: list[float], b: list[float]) -> bool:
    return a[0] < b[2] - 1e-6 and b[0] < a[2] - 1e-6 and a[1] < b[3] - 1e-6 and b[1] < a[3] - 1e-6


def text_boxes(it: dict) -> list[list[float]]:
    """A text's extents as the PDF draws it (condensed Helvetica) and as the DXF does (txt at its width
    factor), each measured on its own."""
    out = []
    for w in (
        sheets.pdf_width(it["text"], it["h"], bool(it.get("bold"))),
        sheets.cad_width(it["text"], it["h"]),
    ):
        x0 = {"center": -w / 2, "right": -w}.get(it.get("align") or "", 0.0)
        a = math.radians(it.get("rot") or 0.0)
        (x, y) = it["at"]
        pts = [
            (x + u * math.cos(a) - v * math.sin(a), y + u * math.sin(a) + v * math.cos(a))
            for u in (x0, x0 + w)
            for v in (0.0, it["h"])
        ]
        out.append(
            [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)]
        )
    return out


def check_layout(data: dict, out: list[dict]) -> None:
    """No view overlaps another or the title column; each keeps its size on paper (never shrunk); every
    text, as either writer draws it, stays in its view's box or in the title column."""
    for sh in out:
        W = sh["width_mm"]
        x0, y0, x1, y1 = sheets.area(W, sh["height_mm"])
        column = [W - sheets.RIGHT - sheets.COLUMN_MM, 0, W, sh["height_mm"]]
        for k, p in enumerate(sh["views"]):
            v = data["views"][p["index"]]
            b = sheets.paper_box(v)
            assert p["box"][2] - p["box"][0] == pytest.approx(b[2] - b[0], abs=0.02)
            assert p["box"][3] - p["box"][1] == pytest.approx(b[3] - b[1], abs=0.02)
            # The view's items on paper land inside the box it was given, text as both writers draw it.
            items = sheets.to_paper(v["items"], v["scale"], *p["at"])
            got = sheets.box(items)
            boxes = [got] + [tb for it in items if it["type"] == "text" for tb in text_boxes(it)]
            for g in boxes:
                assert g[0] >= p["box"][0] - 0.05 and g[2] <= p["box"][2] + 0.05, (p["name"], g, p["box"])
                assert g[1] >= p["box"][1] - 0.05 and g[3] <= p["box"][3] + 0.05, (p["name"], g, p["box"])
            assert p["box"][0] >= x0 - 1e-6 and p["box"][2] <= x1 + 1e-6
            assert p["box"][1] >= y0 - 1e-6 and p["box"][3] <= y1 + 1e-6
            assert not overlaps(p["box"], column)
            for q in sh["views"][k + 1 :]:
                assert not overlaps(p["box"], q["box"]), (p["name"], q["name"])
        for it in sheets.chrome(sh):
            if it["type"] == "text":
                for g in text_boxes(it):
                    assert column[0] < g[0] and g[2] < W - sheets.RIGHT, (it["text"], g)


def test_packing_honours_stack_and_never_shrinks():
    data = drawings_of(
        block("elevation", 120, 450, 50, "piles"),
        block("section A", 150, 125, 25, "piles"),
        block("section B", 150, 125, 25, "piles", stack=True),
        block("section C", 150, 125, 25, "piles", stack=True),
        block("section D", 150, 125, 25, "piles", stack=True),  # the column is full: a new one beside it
        block("other pile", 120, 450, 50, "piles"),
    )
    out = sheets.compose(data, INFO)
    check_layout(data, out)
    at = {p["name"]: (i, p["box"]) for i, sh in enumerate(out) for p in sh["views"]}
    assert at["section A"][1][0] > at["elevation"][1][2]  # beside the elevation
    for upper, lower in (("section A", "section B"), ("section B", "section C")):
        assert at[lower][0] == at[upper][0]
        assert at[lower][1][0] == pytest.approx(at[upper][1][0])  # the same column
        assert at[lower][1][3] == pytest.approx(at[upper][1][1] - sheets.GAP)  # right under it
    assert at["section D"][1][3] == pytest.approx(at["section A"][1][3])  # topped out: the next column
    assert at["section D"][1][0] == pytest.approx(at["section A"][1][2] + sheets.GAP)
    assert all(sh["size"] == "A1" and (sh["width_mm"], sh["height_mm"]) == (841.0, 594.0) for sh in out)


def test_sections_stacked_after_an_elevation_make_a_column_beside_it():
    data = drawings_of(
        block("elevation", 100, 400, 50, "piles"),  # tall and narrow
        *[block(f"section {c}", 100, 60, 25, "piles", stack=True) for c in "ABCD"],
        block("beam elevation", 500, 60, 50, "beams"),  # wide: its section goes under it
        block("beam section", 100, 80, 25, "beams", stack=True),
    )
    for size in ("A1", "A0"):  # on A0 the sections would fit under the elevation too
        out = sheets.compose(data, INFO, DrawingSettings(sheet_size=size))
        check_layout(data, out)
        at = {p["name"]: p["box"] for sh in out for p in sh["views"]}
        assert at["section A"][0] > at["elevation"][2] and at["section A"][3] == at["elevation"][3]
        for upper, lower in zip("ABC", "BCD", strict=True):
            assert at[f"section {lower}"][0] == at[f"section {upper}"][0]
            assert at[f"section {lower}"][3] < at[f"section {upper}"][1]
        assert at["beam section"][0] == at["beam elevation"][0]
        assert at["beam section"][3] < at["beam elevation"][1]


def test_a_short_pile_keeps_its_sections_beside_its_elevation():
    # A pile under 10 m at 1:50: its elevation is not 2.5 times as tall as wide, but its sections are wider
    # than it, so they still make a column beside it (they used to go under it, D alone at the top).
    (sh,) = sheets.pack([(99.4, 240.0, False)] + [(133.0, 70.75, True)] * 4)
    at = {i: (x, top, w, h) for i, x, top, w, h in sh.placed}
    ex, etop, ew, _ = at[0]
    assert at[1][0] == pytest.approx(ex + ew + sheets.GAP) and at[1][1] == pytest.approx(etop)
    for k in (2, 3, 4):
        assert at[k][0] == pytest.approx(at[1][0])
        assert at[k][1] == pytest.approx(at[k - 1][1] - at[k - 1][3] - sheets.GAP)


def test_a_piles_sections_go_beside_even_a_short_wide_elevation():
    # On the pile sheets the sections are beside the elevation whatever their sizes; elsewhere a narrower
    # stacked view goes under the one before it.
    sizes = [(80.0, 180.0, False)] + [(70.0, 70.0, True)] * 3
    (piles,) = sheets.pack(sizes, beside=True)
    (other,) = sheets.pack(sizes)
    at = {i: (x, top) for i, x, top, _, _ in piles.placed}
    assert at[1][0] == pytest.approx(at[0][0] + 80.0 + sheets.GAP) and at[1][1] == pytest.approx(at[0][1])
    assert at[2][0] == pytest.approx(at[1][0]) and at[3][0] == pytest.approx(at[1][0])
    under = {i: (x, top) for i, x, top, _, _ in other.placed}
    assert under[1][0] == pytest.approx(under[0][0]) and under[1][1] < under[0][1] - 180.0


def test_a_later_view_fills_the_room_left_on_an_earlier_sheet():
    # Two plans fill the width of an A1 sheet, the next two need sheets of their own; the cuts go in the
    # band under the first plans, not after the last.
    data = drawings_of(
        *[block(f"plan {k}", 290, 330, 100, "slab") for k in range(2)],
        block("wide", 600, 330, 100, "slab"),
        block("cut X", 120, 55, 20, "slab"),
        block("cut Y", 120, 55, 20, "slab"),
    )
    out = sheets.compose(data, INFO)
    check_layout(data, out)
    on = {p["name"]: k for k, sh in enumerate(out) for p in sh["views"]}
    assert on["cut X"] == on["cut Y"] == on["plan 0"] == on["plan 1"] == 0 and on["wide"] == 1
    plan = next(p["box"] for p in out[0]["views"] if p["name"] == "plan 0")
    cut = next(p["box"] for p in out[0]["views"] if p["name"] == "cut X")
    assert cut[3] < plan[1] and cut[0] == pytest.approx(plan[0])  # under the first plan, lined up


def test_views_are_spread_over_the_sheet_and_centred():
    one = sheets.compose(drawings_of(block("alone", 200, 100, 20, "beams")), INFO)
    x0, y0, x1, y1 = sheets.area(841.0, 594.0)
    (b,) = [p["box"] for p in one[0]["views"]]
    assert (b[0] + b[2]) / 2 == pytest.approx((x0 + x1) / 2) and (b[1] + b[3]) / 2 == pytest.approx(
        (y0 + y1) / 2
    )
    two = sheets.compose(
        drawings_of(block("a", 150, 100, 20, "beams"), block("b", 150, 120, 20, "beams")), INFO
    )
    a, c = (p["box"] for p in two[0]["views"])
    gap, left, right = c[0] - a[2], a[0] - x0, x1 - c[2]
    assert gap > 3 * sheets.GAP  # spread out, not packed in the top left corner
    assert left == pytest.approx(right) and gap == pytest.approx(left, rel=0.02)  # as wide as the margins
    assert a[3] == pytest.approx(c[3])  # still a row: tops level


def test_a_view_too_big_gets_a0_then_a_longer_sheet():
    data = drawings_of(
        block("small", 100, 100, 20, "beams"),
        block("big", 640, 300, 50, "beams"),  # too wide for A1's drawing area: the sheet becomes A0
        block("tall", 150, 700, 50, "beams"),  # A0 too, beside them
        block("berth", 3000, 250, 100, "beams"),  # wider than A0's: a longer sheet of its own
        block("after", 100, 100, 20, "beams"),  # fills the room left on the A0 sheet
    )
    out = sheets.compose(data, INFO)
    check_layout(data, out)
    assert [sh["size"] for sh in out] == ["A0", "custom"]
    assert [[p["name"] for p in sh["views"]] for sh in out] == [["small", "big", "tall", "after"], ["berth"]]
    long = out[1]
    assert long["width_mm"] >= 3000 + sheets.COLUMN_MM + 2 * sheets.PAD and long["height_mm"] == 594.0
    assert long["views"][0]["box"][2] - long["views"][0]["box"][0] >= 3000.0  # not shrunk
    # A view needing A0 after a full A1 sheet starts its own A0 sheet.
    data = drawings_of(
        *[block(f"p{i}", 180, 500, 50, "piles") for i in range(3)], block("big", 640, 450, 50, "piles")
    )
    out = sheets.compose(data, INFO)
    check_layout(data, out)
    assert [sh["size"] for sh in out] == ["A1", "A0"] and [p["name"] for p in out[1]["views"]] == ["big"]
    a0 = sheets.compose(data, INFO, DrawingSettings(sheet_size="A0"))
    assert [sh["size"] for sh in a0] == ["A0", "A0"] and len(a0[0]["views"]) == 3
    # One that fits beside the others on A0 takes them with it: the sheet becomes A0.
    data["views"][-1] = block("big", 300, 600, 50, "piles")
    assert [len(sh["views"]) for sh in sheets.compose(data, INFO) if sh["size"] == "A0"] == [4]


def test_a_group_goes_on_a0_when_that_takes_less_paper():
    # Four plans 340 wide: one to an A1 sheet (four sheets), or four on one A0 (half the paper).
    data = drawings_of(*[block(f"plan {k}", 340, 330, 100, "slab") for k in range(4)])
    out = sheets.compose(data, INFO)
    check_layout(data, out)
    assert [sh["size"] for sh in out] == ["A0"] and len(out[0]["views"]) == 4
    # Two piles: A1 is enough.
    out = sheets.compose(drawings_of(*[block(f"p{k}", 180, 500, 50, "piles") for k in range(2)]), INFO)
    assert [sh["size"] for sh in out] == ["A1"]


def test_sample_drawings_on_sheets_without_overlaps():
    data = sample()
    out = sheets.compose(data, INFO, levels=TIDES)
    check_layout(data, out)
    placed = sorted(p["index"] for sh in out for p in sh["views"])
    assert placed == list(range(len(data["views"])))  # every view once
    assert [sh["group"] for sh in out] == sorted((sh["group"] for sh in out), key=sheets.BLOCKS.get)
    for sh in out:
        for p in sh["views"]:  # the whole drafting view (frame and base point too) holds the sheet's box
            assert p["view_box"][0] <= p["box"][0] + 0.01 and p["view_box"][2] >= p["box"][2] - 0.01
            assert p["view_box"][1] <= p["box"][1] + 0.01 and p["view_box"][3] >= p["box"][3] - 0.01


def test_groups_and_sheet_numbers():
    data = drawings_of(
        block("p1", 250, 500, 50, "piles"),
        block("p2", 250, 500, 50, "piles"),
        block("p3", 250, 500, 50, "piles"),  # two to a sheet
        block("beam", 100, 80, 20, element="Front Beam"),  # no group: by its element
        block("Front Beam bollard", 100, 80, 50, element="Front Beam"),
        block("Deck - bottom plan M11", 280, 350, 100, element="Deck"),
        block("plan", 200, 100, 200, element="Furniture"),
        block("lay", 300, 200, 200, "layout"),
    )
    out = sheets.compose(data, INFO, section="Section 02")
    assert [sh["number"] for sh in out] == [
        "P123-02-SC-101",
        "P123-02-SC-201",
        "P123-02-SC-401",
        "P123-02-SC-402",
        "P123-02-SC-501",
        "P123-02-SC-701",
    ]
    assert out[2]["title"] == ["STRUCTURAL", "SECTION 02", "PILES DETAILS - 1"]
    assert out[3]["title"][-1] == "PILES DETAILS - 2"
    assert {p["name"] for p in out[4]["views"]} == {"beam", "Front Beam bollard"}
    assert out[4]["title"][-1] == "BEAMS REINFORCEMENT DETAILS"  # one sheet: no "- 1"
    assert out[-1]["title"][-1] == "QUAY FURNITURE DETAILS"
    # Another section's sheets have other numbers.
    other = sheets.compose(data, INFO, section="Section 01a")
    assert other[0]["number"] == "P123-01A-SC-101"
    assert not {s["number"] for s in out} & {s["number"] for s in other}
    custom = sheets.compose(data, INFO, DrawingSettings(sheet_prefix="X-DWG-"))
    assert custom[0]["number"] == "X-DWG-101"
    tokens = DrawingSettings(sheet_prefix="{number}-0100D-FD-TIN-{section}-SC-")
    assert sheets.compose(data, INFO, tokens, "Section 05")[0]["number"] == "P123-0100D-FD-TIN-05-SC-101"
    assert sheets.compose(data)[0]["number"] == "S1-SC-101"  # no project number: the section's code
    assert sheets.compose(data, section="")[0]["number"] == "SC-101"
    assert (
        sheets.section_code("Section 01a") == "01A"
        and sheets.section_code("Berth 5 north") == "BERTH-5-NORTH"
    )


def test_groups_the_office_does_not_number_get_hundreds_of_their_own(monkeypatch):
    monkeypatch.setitem(sheets.GROUP_TITLES, "bollards", "BOLLARDS")
    monkeypatch.setitem(sheets.GROUP_TITLES, "fenders", "FENDERS")
    data = drawings_of(block("b", 100, 100, 20, "bollards"), block("f", 100, 100, 20, "fenders"))
    assert [sh["number"] for sh in sheets.compose(data, INFO, section="")] == ["P123-SC-901", "P123-SC-1001"]


def test_some_elements_keep_the_whole_sets_sheet_numbers():
    whole = drawings_of(
        block("Pile(1) - pile sheet", 250, 500, 50, "piles", element="Pile(1)"),
        block("Pile(2) - pile sheet", 250, 500, 50, "piles", element="Pile(2)"),
        block("Pile(3) - pile sheet", 250, 500, 50, "piles", element="Pile(3)"),
    )
    like = sheets.compose(whole, INFO)
    assert [sh["number"] for sh in like] == ["P123-S1-SC-401", "P123-S1-SC-402"]
    for k in (1, 3):
        pick = drawings_of(whole["views"][k - 1])
        (alone,) = sheets.compose(pick, INFO)
        assert alone["number"] == "P123-S1-SC-401"  # exported alone it would be 401 either way ...
        (kept,) = sheets.compose(pick, INFO, like=like)
        on = next(s for s in like if any(p["name"] == pick["views"][0]["name"] for p in s["views"]))
        assert kept["number"] == on["number"] and kept["title"] == on["title"]  # ... here its sheet's
    check_layout(pick, [kept])


def test_title_column_and_dropped_cad_items():
    data = sample()
    (sh, *_) = sheets.compose(data, INFO, DrawingSettings(design_stage="TENDER DESIGN"), "Section 01", TIDES)
    items = sheets.paper_items(data, sh)
    texts = [i["text"] for i in items if i["type"] == "text"]
    for words in ("Notes:", "Legend:", "Project:", "Sheet Title", "Sheet No.", sh["number"], "TENDER DESIGN"):
        assert words in texts, words
    assert any(re.fullmatch(r"[A-Z]+ \d{4}", t) for t in texts)  # the stamp's month
    assert "Berth 9 rehabilitation" in texts and "C.D." in texts and "E.F." in texts
    assert "1." in texts and DrawingSettings().sheet_notes[1] in texts
    assert "MHWS" in texts and "+0.945" in texts and "MHWS: MEAN HIGH WATER SPRINGS" in texts
    assert not any(t.startswith("BP = ") or t == "BP" for t in texts)  # the CAD base point stays off
    assert not any(i.get("role") in ("frame", "bp") for i in items)
    assert all(i["type"] in ("line", "rect", "circle", "bar", "text") for i in items)  # plain items only
    # Nothing in the drawing area crosses into the title column.
    edge = sh["width_mm"] - sheets.RIGHT - sheets.COLUMN_MM
    views = [i for i in items if i["layer"] not in ("frame", "title", "tide")]
    assert sheets.box(views)[2] < edge
    # No legend where the section has no tidal levels, or where the Project tab leaves them off.
    (bare, *_) = sheets.compose(data, INFO)
    assert "Legend:" not in [i["text"] for i in sheets.chrome(bare) if i["type"] == "text"]
    (off, *_) = sheets.compose(data, INFO, DrawingSettings(sheet_tides=False), levels=TIDES)
    assert "Legend:" not in [i["text"] for i in sheets.chrome(off) if i["type"] == "text"]


def test_title_column_wraps_and_never_drops_unsaid():
    data = drawings_of(block("v", 100, 100, 20, "beams"))
    long_name = "Section 01a - Berth 5 north corner (quay wall type B, with the approach slab ledge)"
    many = DrawingSettings(sheet_notes=[f"NOTE NUMBER {k} " + "WORDS " * 50 for k in range(60)])
    info = INFO.model_copy(update={"name": "A project with a very long name " * 6, "client": "C " * 80})
    (sh,) = sheets.compose(data, info, many, long_name, TIDES)
    check_layout(data, [sh])  # every line inside the column, as both writers draw it
    items = sheets.chrome(sh)
    texts = [i["text"] for i in items if i["type"] == "text"]
    assert "STRUCTURAL" in texts and sum(1 for t in texts if "NORTH CORNER" in t or "APPROACH" in t) >= 1
    assert any(t.startswith("NOTES ") and t.endswith("SEE THE GENERAL NOTES DRAWINGS.") for t in texts)
    assert "Legend:" not in texts  # the tidal bar gives way to the notes, its levels in a line of text
    assert any(t.startswith("TIDAL LEVELS (m CD): MHWS +0.945, MHWN +0.701") for t in texts)
    # The title column's blocks do not run into each other: the notes stay above the project block.
    project = next(i for i in items if i["type"] == "text" and i["text"] == "Project:")
    lowest = min(i["at"][1] for i in items if i["type"] == "text" and i["at"][1] > project["at"][1] + 4)
    assert lowest > project["at"][1] + 6.0
    # The default notes and the tidal bar fit an A1 column.
    (plain,) = sheets.compose(data, INFO, levels=TIDES)
    words = [i["text"] for i in sheets.chrome(plain) if i["type"] == "text"]
    assert "Legend:" in words and not any(t.startswith("NOTES ") for t in words)
    assert f"{len(DrawingSettings().sheet_notes)}." in words


def test_every_text_on_the_sheets_is_2_5_mm_or_more():
    # The office's least text height on paper, in the views and in the title column, crowded or not:
    # crowding is met by wrapping and spacing, never by smaller text. No words over other words in a view.
    many = DrawingSettings(sheet_notes=[f"NOTE NUMBER {k} " + "WORDS " * 50 for k in range(60)])
    for data, settings in (
        (sample(), DrawingSettings()),
        (drawings_of(block("v", 100, 100, 20, "beams")), many),
    ):
        out = sheets.compose(data, INFO, settings, "Section 01a - Berth 5 north corner", TIDES)
        for sh in out:
            small = [
                i["text"] for i in sheets.paper_items(data, sh) if i["type"] == "text" and i["h"] < 2.5 - 1e-6
            ]
            assert small == [], (sh["number"], small[:5])
            for p in sh["views"]:
                v = data["views"][p["index"]]
                its = [i for i in sheets.to_paper(v["items"], v["scale"], *p["at"]) if i["type"] == "text"]
                for k, a in enumerate(its):
                    for b in its[k + 1 :]:
                        hit = any(overlaps(x, y) for x in text_boxes(a) for y in text_boxes(b))
                        assert not hit, (p["name"], a["text"], b["text"])
    # The view titles stay larger than the rest.
    data = sample()
    (sh, *_) = sheets.compose(data, INFO, levels=TIDES)
    titles = [i for i in sheets.paper_items(data, sh) if i["type"] == "text" and i.get("role") == "title"]
    assert titles and all(i["h"] > 2.5 for i in titles if not i["text"].startswith("SCALE"))


def test_text_at_its_height_and_length():
    # The PDF's Helvetica: capitals as high as the text (0.718 of the font size); condensed to about the
    # DXF's txt at its width factor, so a text measures the same in both, and boxes take the wider.
    assert 0.718 * sheets.FONT == pytest.approx(1.0, abs=0.002)
    assert dxf.TEXT_WIDTH == pytest.approx(0.8)
    words = "THE CONTRACTOR SHALL NOTIFY THE ENGINEER"
    assert sheets.cad_width(words, 2.0) == pytest.approx(0.8 * 2.0 * len(words))
    assert sheets.pdf_width(words, 2.0) <= sheets.cad_width(words, 2.0) * 1.05
    assert sheets.text_width(words, 2.0) == max(sheets.pdf_width(words, 2.0), sheets.cad_width(words, 2.0))


def test_pdf_one_page_per_sheet():
    data = sample()
    data["sheets"] = sheets.compose(data, INFO, levels=TIDES)
    pdf = pdfsheets.to_pdf(data)
    assert pdf[:5] == b"%PDF-"
    pages = re.findall(rb"/Type /Page\b", pdf)
    assert len(pages) == len(data["sheets"])
    sizes = {
        "A1": rb"/MediaBox \[ 0 0 2383\.937 1683\.78 \]",
        "A0": rb"/MediaBox \[ 0 0 3370\.394 2383\.937 \]",
    }
    for size in {sh["size"] for sh in data["sheets"]}:
        assert re.search(sizes[size], pdf)  # landscape, true size in points
    assert pdfsheets.to_pdf(drawings_of())[:5] == b"%PDF-"  # nothing to draw: still a PDF
    assert sheets.pdf_text("ø25 @150 ≥ φ32") == "ø25 @150 >= ø32"
    # The same sheet number twice still gives a page (and a bookmark) each.
    twice = drawings_of(block("a", 100, 100, 20, "beams"))
    twice["sheets"] = sheets.compose(twice, INFO) * 2
    pdf = pdfsheets.to_pdf(twice)
    assert len(re.findall(rb"/Type /Page\b", pdf)) == 2 and len(re.findall(rb"/Dest \[", pdf)) >= 2


def test_pdf_pens():
    assert pdfsheets.style("grid")[2] and pdfsheets.style("grid", "circle")[2] is None  # bubbles solid
    assert pdfsheets.style("hidden", "circle")[2]  # a hidden pile stays dashed
    assert pdfsheets.style("frame")[1] == 0.5 and pdfsheets.style("bar-25")[1] == 0.25


def test_dxf_sheet_layout_and_layer_colours():
    data = sample()
    v = View("extra", "extra", 50, "Deck")
    for key in ("spiral", "grid", "hidden", "title", "mystery"):
        v.line(key, (0.0, 0.0), (1000.0, 0.0))
    v.circle("grid", (0.0, 0.0), 500.0)  # a grid bubble
    v.group = "slab"
    data["views"].append(v.as_dict())
    data["layers"]["painted"] = {"cad_layer": "PAINTED", "cad_colour": 9}  # a layer with its own colour
    v.line("painted", (0.0, 0.0), (10.0, 0.0))
    data["views"][-1] = v.as_dict()
    data["sheets"] = sheets.compose(data, INFO, levels=TIDES)
    text = dxf.to_dxf(data, layout="sheets")
    model = dxf.to_dxf(data)
    assert "TRITON-SHEET" in text and "TRITON-SHEET" not in model
    assert data["sheets"][0]["number"] in text
    ezdxf = pytest.importorskip("ezdxf")
    doc = ezdxf.read(io.StringIO(text.replace("\r\n", "\n")))  # as a file opened as text reads it
    layers = {ly.dxf.name: ly for ly in doc.layers}

    def layer(key: str):  # the drawings may name a key's layer (the Project tab, a track's own)
        return layers[dxf._cad_name((data["layers"].get(key) or {}).get("cad_layer") or key)]

    assert layer("spiral").color == 8 and layer("grid").color == 8 and layer("mystery").color == 7
    assert layer("grid").dxf.linetype == "CENTER" and layer("hidden").dxf.linetype == "DASHED"
    assert layers["TRITON-TITLE"].color == 7 and layers["PAINTED"].color == 9
    msp = doc.modelspace()
    xs = [x.dxf.location.x for e in msp.query("POLYLINE") for x in e.vertices]  # the sheets' edges
    xs += [p.x for e in msp.query("LINE") for p in (e.dxf.start, e.dxf.end)]
    total = sum(s["width_mm"] for s in data["sheets"]) + dxf.SHEET_GAP_MM * (len(data["sheets"]) - 1)
    assert min(xs) == pytest.approx(0.0, abs=0.01) and max(xs) == pytest.approx(total, abs=0.01)
    centred = [e for e in msp.query("TEXT") if e.dxf.halign == 1]
    assert any(e.dxf.text == data["sheets"][0]["number"] for e in centred)
    assert all(e.dxf.width == pytest.approx(dxf.TEXT_WIDTH) for e in msp.query("TEXT"))  # as measured
    bubbles = [e for e in msp.query("CIRCLE") if e.dxf.layer == layer("grid").dxf.name]
    assert bubbles and all(e.dxf.linetype == "CONTINUOUS" for e in bubbles)  # solid on a CENTER layer
    assert len(ezdxf.read(io.StringIO(model.replace("\r\n", "\n"))).modelspace()) > 0  # 1:1 still reads


def test_new_drawing_settings_change_no_design():
    from triton import fresh
    from triton.api import _model

    p = Project()
    stored = json.loads(p.model_dump_json())
    for k in ("sheet_size", "sheet_prefix", "design_stage", "sheet_notes", "sheet_tides"):
        stored["drawings"].pop(k)
    old = Project.model_validate(stored)  # a project saved before the fields existed
    assert old.drawings.sheet_size == "A1" and old.drawings.design_stage == "FINAL DESIGN"
    assert old.drawings.sheet_notes == DrawingSettings().sheet_notes and old.drawings.sheet_tides
    section = old.sections[0]
    before, locked = fresh.fingerprint(old, section, None), _model(old)
    old.drawings.sheet_notes = ["ONE NOTE"]
    old.drawings.sheet_prefix = "Z-"
    old.drawings.sheet_size = "A0"
    old.drawings.sheet_tides = False
    assert fresh.fingerprint(old, section, None) == before and _model(old) == locked


def test_sheet_routes(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from triton.api import app

    monkeypatch.setenv("TRITON_DATA_DIR", str(tmp_path))
    client = TestClient(app)
    p = client.post(
        "/api/projects",
        json={"info": {"name": "Berth 1", "number": "N9"}, "element_names": ["Pile(1)", "Pile(2)"]},
    ).json()
    url = f"/api/projects/{p['id']}/sections/{p['sections'][0]['id']}"
    assert client.get(f"{url}/design/drawings.pdf").status_code == 404
    sheets_in = {f"Pile({k})-{c}": pile_sheet() for k in (1, 2) for c in ("PT-B-Apron", "QP")}
    client.post(f"{url}/workbook", files={"file": ("s.xlsx", xlsx_bytes(sheets_in))})
    client.post(f"{url}/design")
    r = client.get(f"{url}/design/drawings.pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.content[:5] == b"%PDF-" and "Berth_1_Section_1-drawings.pdf" in r.headers["content-disposition"]
    assert client.get(f"{url}/design/drawings.pdf", params={"elements": "Pile(1)"}).status_code == 200
    assert client.get(f"{url}/design/drawings.pdf", params={"element": "Deck"}).status_code == 404
    crm = client.get(f"{url}/design/drawings.crm").json()
    piles = [sh for sh in crm["sheets"] if sh["group"] == "piles"]
    assert piles and all(sh["number"].startswith("N9-1-SC-4") for sh in piles)  # Section 1: code 1
    assert piles[0]["number"] == "N9-1-SC-401" and piles[0]["title"][-1].startswith("PILES DETAILS")
    placed = [v["name"] for sh in crm["sheets"] for v in sh["views"]]
    assert sorted(placed) == sorted(v["name"] for v in crm["views"])  # every view on a sheet, once
    assert all(
        len(v["at"]) == 2 and len(v["box"]) == 4 and len(v["view_box"]) == 4 for v in piles[0]["views"]
    )
    assert "items" not in piles[0] and piles[0]["block"]["legend"][0] == ["MHWS", 0.945]
    # Pile(2) alone: on the sheet number it has in the whole set.
    where = {v["name"]: sh["number"] for sh in crm["sheets"] for v in sh["views"]}
    two = client.get(f"{url}/design/drawings.crm", params={"elements": "Pile(2)"}).json()
    assert two["sheets"] and all(
        where[v["name"]] == sh["number"] for sh in two["sheets"] for v in sh["views"]
    )
    paper = client.get(f"{url}/design/drawings.dxf")
    assert paper.status_code == 200 and "TRITON-SHEET" in paper.text and "N9-1-SC-401" in paper.text
    model = client.get(f"{url}/design/drawings.dxf", params={"layout": "model"})
    assert (
        model.status_code == 200
        and "TRITON-SHEET" not in model.text
        and "-model.dxf" in model.headers["content-disposition"]
    )
    assert client.get(f"{url}/design/drawings.dxf", params={"layout": "paper"}).status_code == 422
