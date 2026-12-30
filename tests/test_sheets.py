"""Issue sheets: views packed at their own scales on framed sheets with the office's title column, as a
PDF and as the DXF's sheet layout."""

from __future__ import annotations

import io
import json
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


def check_layout(data: dict, out: list[dict]) -> None:
    """No view overlaps another or the title column; each keeps its size on paper (never shrunk)."""
    for sh in out:
        x0, y0, x1, y1 = sheets.area(sh["width_mm"], sh["height_mm"])
        column = [sh["width_mm"] - sheets.RIGHT - sheets.COLUMN_MM, 0, sh["width_mm"], sh["height_mm"]]
        for k, p in enumerate(sh["views"]):
            v = data["views"][p["index"]]
            b = sheets.paper_box(v)
            assert p["box"][2] - p["box"][0] == pytest.approx(b[2] - b[0], abs=0.02)
            assert p["box"][3] - p["box"][1] == pytest.approx(b[3] - b[1], abs=0.02)
            # The view's items on paper land inside the box it was given.
            items = sheets.to_paper(v["items"], v["scale"], *p["at"])
            got = sheets.box(items)
            assert got[0] >= p["box"][0] - 0.05 and got[2] <= p["box"][2] + 0.05
            assert got[1] >= p["box"][1] - 0.05 and got[3] <= p["box"][3] + 0.05
            assert p["box"][0] >= x0 - 1e-6 and p["box"][2] <= x1 + 1e-6
            assert p["box"][1] >= y0 - 1e-6 and p["box"][3] <= y1 + 1e-6
            assert not overlaps(p["box"], column)
            for q in sh["views"][k + 1 :]:
                assert not overlaps(p["box"], q["box"]), (p["name"], q["name"])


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
    assert at["section D"][1][0] > at["section A"][1][2]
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


def test_a_view_too_big_gets_a0_then_a_longer_sheet():
    data = drawings_of(
        block("small", 100, 100, 20, "beams"),
        block("big", 640, 300, 50, "beams"),  # too wide for A1's drawing area: the sheet becomes A0
        block("tall", 150, 700, 50, "beams"),  # A0 too, beside them
        block("berth", 3000, 250, 100, "beams"),  # wider than A0's: a longer sheet of its own
        block("after", 100, 100, 20, "beams"),  # fills the long sheet's rest
    )
    out = sheets.compose(data, INFO)
    check_layout(data, out)
    assert [sh["size"] for sh in out] == ["A0", "custom"]
    assert [[p["name"] for p in sh["views"]] for sh in out] == [["small", "big", "tall"], ["berth", "after"]]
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


def test_sample_drawings_on_sheets_without_overlaps():
    data = sample()
    out = sheets.compose(data, INFO, levels=TIDES)
    check_layout(data, out)
    placed = sorted(p["index"] for sh in out for p in sh["views"])
    assert placed == list(range(len(data["views"])))  # every view once
    assert [sh["group"] for sh in out] == sorted((sh["group"] for sh in out), key=sheets.BLOCKS.get)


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
        "P123-SC-101",
        "P123-SC-201",
        "P123-SC-401",
        "P123-SC-402",
        "P123-SC-501",
        "P123-SC-701",
    ]
    assert out[2]["title"] == ["STRUCTURAL", "SECTION 02", "PILES DETAILS - 1"]
    assert out[3]["title"][-1] == "PILES DETAILS - 2"
    assert {p["name"] for p in out[4]["views"]} == {"beam", "Front Beam bollard"}
    assert out[-1]["title"][-1] == "QUAY FURNITURE DETAILS - 1"
    custom = sheets.compose(data, INFO, DrawingSettings(sheet_prefix="X-DWG-"))
    assert custom[0]["number"] == "X-DWG-101"
    assert sheets.compose(data)[0]["number"] == "SC-101"  # no project number


def test_group_of_by_element_name_and_results():
    g = sheets.group_of
    assert g({"group": "slab", "element": "Pile(1)", "name": "x"}) == "slab"
    assert g({"group": "Pile(1)", "element": "Pile(1)", "name": "Pile(1) - pile sheet"}) == "piles"
    assert g({"element": "Combi Wall", "name": "Combi Wall infill - pile sheet"}) == "piles"
    assert g({"element": "Approach Slab", "name": "Approach Slab - section"}) == "approach"
    assert (
        g({"element": "D-Wall", "name": "D-Wall - zone 1 plan", "title": "D-Wall: zone 1 plan section"})
        == "dwall"
    )
    assert g({"element": "FB", "name": "FB bollard"}) == "beams"
    assert g({"element": "Furniture", "name": "Fender protrusion"}) == "furniture"
    assert g({"element": "Platform", "name": "Platform - top plan M22"}) == "slab"
    assert g({"element": "Platform", "name": "Platform - section"}, {"Platform": "slab"}) == "slab"
    kinds = sheets.kinds_of({"beams": [{"element": "B1"}], "diaphragm_walls": [{"element": "W"}]})
    assert kinds == {"B1": "beams", "W": "dwall"}
    assert g({"element": "Odd", "name": "Odd - x"}) == "other"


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
    # No legend where the section has no tidal levels.
    (bare, *_) = sheets.compose(data, INFO)
    assert "Legend:" not in [i["text"] for i in sheets.chrome(bare) if i["type"] == "text"]


def test_pdf_one_page_per_sheet():
    data = sample()
    data["sheets"] = sheets.compose(data, INFO, levels=TIDES)
    pdf = pdfsheets.to_pdf(data)
    assert pdf[:5] == b"%PDF-"
    pages = re.findall(rb"/Type /Page\b", pdf)
    assert len(pages) == len(data["sheets"])
    assert re.search(rb"/MediaBox \[ 0 0 2383\.937 1683\.78 \]", pdf)  # A1 landscape in points
    assert pdfsheets.to_pdf(drawings_of())[:5] == b"%PDF-"  # nothing to draw: still a PDF
    assert sheets.pdf_text("ø25 @150 ≥ φ32") == "ø25 @150 >= ø32"


def test_dxf_sheet_layout_and_layer_colours():
    data = sample()
    v = View("extra", "extra", 50, "Deck")
    for key in ("spiral", "grid", "hidden", "title", "mystery"):
        v.line(key, (0.0, 0.0), (1000.0, 0.0))
    v.group = "slab"
    data["views"].append(v.as_dict())
    data["sheets"] = sheets.compose(data, INFO, levels=TIDES)
    text = dxf.to_dxf(data, layout="sheets")
    model = dxf.to_dxf(data)
    assert "TRITON-SHEET" in text and "TRITON-SHEET" not in model
    assert data["sheets"][0]["number"] in text
    ezdxf = pytest.importorskip("ezdxf")
    doc = ezdxf.read(io.StringIO(text.replace("\r\n", "\n")))  # as a file opened as text reads it
    layers = {ly.dxf.name: ly for ly in doc.layers}
    assert layers["SPIRAL"].color == 8 and layers["GRID"].color == 8 and layers["MYSTERY"].color == 7
    assert layers["GRID"].dxf.linetype == "CENTER" and layers["HIDDEN"].dxf.linetype == "DASHED"
    assert layers["TRITON-TITLE"].color == 7
    msp = doc.modelspace()
    xs = [x.dxf.location.x for e in msp.query("POLYLINE") for x in e.vertices]  # the sheets' edges
    xs += [p.x for e in msp.query("LINE") for p in (e.dxf.start, e.dxf.end)]
    total = sum(s["width_mm"] for s in data["sheets"]) + dxf.SHEET_GAP_MM * (len(data["sheets"]) - 1)
    assert min(xs) == pytest.approx(0.0, abs=0.01) and max(xs) == pytest.approx(total, abs=0.01)
    centred = [e for e in msp.query("TEXT") if e.dxf.halign == 1]
    assert any(e.dxf.text == data["sheets"][0]["number"] for e in centred)
    assert len(ezdxf.read(io.StringIO(model.replace("\r\n", "\n"))).modelspace()) > 0  # 1:1 still reads


def test_new_drawing_settings_change_no_design():
    from triton import fresh
    from triton.api import _model

    p = Project()
    stored = json.loads(p.model_dump_json())
    for k in ("sheet_size", "sheet_prefix", "design_stage", "sheet_notes"):
        stored["drawings"].pop(k)
    old = Project.model_validate(stored)  # a project saved before the fields existed
    assert old.drawings.sheet_size == "A1" and old.drawings.design_stage == "FINAL DESIGN"
    assert old.drawings.sheet_notes == DrawingSettings().sheet_notes
    section = old.sections[0]
    before, locked = fresh.fingerprint(old, section, None), _model(old)
    old.drawings.sheet_notes = ["ONE NOTE"]
    old.drawings.sheet_prefix = "Z-"
    old.drawings.sheet_size = "A0"
    assert fresh.fingerprint(old, section, None) == before and _model(old) == locked


def test_sheet_routes(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from triton.api import app

    monkeypatch.setenv("TRITON_DATA_DIR", str(tmp_path))
    client = TestClient(app)
    p = client.post(
        "/api/projects", json={"info": {"name": "Berth 1", "number": "N9"}, "element_names": ["Pile(1)"]}
    ).json()
    url = f"/api/projects/{p['id']}/sections/{p['sections'][0]['id']}"
    assert client.get(f"{url}/design/drawings.pdf").status_code == 404
    data = xlsx_bytes({"Pile(1)-PT-B-Apron": pile_sheet(), "Pile(1)-QP": pile_sheet()})
    client.post(f"{url}/workbook", files={"file": ("s.xlsx", data)})
    client.post(f"{url}/design")
    r = client.get(f"{url}/design/drawings.pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.content[:5] == b"%PDF-" and "Berth_1_Section_1-drawings.pdf" in r.headers["content-disposition"]
    assert client.get(f"{url}/design/drawings.pdf", params={"elements": "Pile(1)"}).status_code == 200
    assert client.get(f"{url}/design/drawings.pdf", params={"element": "Deck"}).status_code == 404
    crm = client.get(f"{url}/design/drawings.crm").json()
    (sh,) = crm["sheets"]
    assert sh["number"] == "N9-SC-401" and sh["size"] == "A1" and sh["title"][-1] == "PILES DETAILS - 1"
    assert [v["name"] for v in sh["views"]] == [v["name"] for v in crm["views"]]
    assert all(len(v["at"]) == 2 and len(v["box"]) == 4 for v in sh["views"])
    assert "items" not in sh and sh["block"]["legend"][0] == ["MHWS", 0.945]
    paper = client.get(f"{url}/design/drawings.dxf")
    assert paper.status_code == 200 and "TRITON-SHEET" in paper.text and "N9-SC-401" in paper.text
    model = client.get(f"{url}/design/drawings.dxf", params={"layout": "model"})
    assert (
        model.status_code == 200
        and "TRITON-SHEET" not in model.text
        and "-model.dxf" in model.headers["content-disposition"]
    )
    assert client.get(f"{url}/design/drawings.dxf", params={"layout": "paper"}).status_code == 422
