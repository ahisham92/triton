"""Straining actions of one element for its 3D view on the Design tab: display only."""

import pytest
from conftest import pile_sheet, plate_sheet
from fastapi.testclient import TestClient
from test_design import xlsx_bytes

from triton.api import app


@pytest.fixture()
def section(tmp_path, monkeypatch):
    monkeypatch.setenv("TRITON_DATA_DIR", str(tmp_path))
    client = TestClient(app)
    p = client.post(
        "/api/projects", json={"info": {"name": "A"}, "element_names": ["Pile(1)", "Deck"]}
    ).json()
    url = f"/api/projects/{p['id']}/sections/{p['sections'][0]['id']}"
    data = xlsx_bytes(
        {
            "Pile(1)-PT-B-Apron": pile_sheet(scale=1.0),
            "Pile(1)-PT-B-Yard": pile_sheet(scale=-2.0),
            "Pile(1)-QP": pile_sheet(scale=10.0),
            "Deck-PT-B-Apron": plate_sheet(scale=1.0),
            "Deck-QP": plate_sheet(scale=1.0),
        }
    )
    assert client.post(f"{url}/workbook", files={"file": ("s.xlsx", data)}).status_code == 200
    return client, url


def test_a_pile_by_case_and_envelope(section):
    client, url = section
    r = client.get(f"{url}/actions", params={"element": "Pile(1)", "case": "PT-B-Apron", "action": "M_3"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["kind"] == "frame" and [a["label"] for a in out["actions"]][:5] == [
        "N",
        "Q12",
        "Q13",
        "M2",
        "M3",
    ]
    assert set(out["combinations"]) == {"PT-B-Apron", "PT-B-Yard", "QP"} and "QP" not in out["design"]
    # Nodes at z -1..-5, one per 0.5 m step: M_3 is node + 5 (Plaxis value, multipliers of 1).
    by_z = {p[2]: v for p, v in zip(out["points"], out["values"], strict=True)}
    assert by_z[-0.75] == 6.0 and by_z[-4.75] == 10.0
    # Envelopes over the design combinations only (QP's ten times larger values left out).
    mx = client.get(
        f"{url}/actions", params={"element": "Pile(1)", "case": "env_max", "action": "M_3"}
    ).json()
    mn = client.get(
        f"{url}/actions", params={"element": "Pile(1)", "case": "env_min", "action": "M_3"}
    ).json()
    ab = client.get(
        f"{url}/actions", params={"element": "Pile(1)", "case": "env_abs", "action": "M_3"}
    ).json()
    i = [p[2] for p in mx["points"]].index(-0.75)
    assert mx["values"][i] == 6.0 and mx["source"][i] == "PT-B-Apron"
    assert mn["values"][i] == -12.0 and mn["source"][i] == "PT-B-Yard"
    assert ab["values"][i] == -12.0  # the larger in size, with its sign


def test_the_deck_on_its_grid_and_no_stale_design(section):
    client, url = section
    out = client.get(
        f"{url}/actions", params={"element": "Deck", "case": "PT-B-Apron", "action": "M_11"}
    ).json()
    assert out["kind"] == "plate" and out["size"] == 1.0
    assert "M11" in [a["label"] for a in out["actions"]]
    assert len(out["points"]) == len(out["values"]) > 0
    assert client.get(f"{url}/actions", params={"element": "Nothing"}).status_code == 404


def test_squares_between_coarse_nodes_are_filled_but_not_past_the_edge():
    from triton.actions3d import _fill_gaps

    # Nodes every 2 m on a 1 m grid: the squares between them take the nearest node's values.
    points = [[x + 0.5, y + 0.5, 1.0] for x in (0.0, 2.0, 4.0) for y in (0.0, 2.0)]
    lo = {"C": {"M_11": [float(i) for i in range(len(points))]}}
    hi = {"C": {"M_11": [float(i) for i in range(len(points))]}}
    filled = _fill_gaps(points, lo, hi, 1.0, "Z")
    cells = {(p[0], p[1]) for p in points}
    assert (1.5, 0.5) in cells and (3.5, 2.5) in cells and (1.5, 1.5) in cells
    assert not any(p[0] > 4.5 or p[1] > 2.5 or p[0] < 0.5 or p[1] < 0.5 for p in points)  # nothing outside
    assert filled[:6] == [None] * 6 and all(f is not None for f in filled[6:])
    assert len(lo["C"]["M_11"]) == len(points) == len(hi["C"]["M_11"])


def test_the_governing_points_of_a_designed_pile(section):
    client, url = section
    assert client.get(f"{url}/governing", params={"element": "Pile(1)"}).status_code == 404  # not designed
    assert client.post(f"{url}/design").status_code == 200
    out = client.get(f"{url}/governing", params={"element": "Pile(1)"}).json()
    assert out["points"] and out["points"][0]["n"] == 1
    titles = [line["title"] for p in out["points"] for line in p["lines"]]
    assert any(t.startswith("Bending with N (N–M)") for t in titles)
    assert any(t.startswith("AdSec set ULS") for t in titles)
    assert all(len(p["at"]) == 3 for p in out["points"])


def test_each_square_is_named_by_its_design_part_and_corner_zone():
    from triton.actions3d import regions
    from triton.alignment import Part

    parts = [
        Part(0, "Part 1", (0.0, -20.0), (0.0, 0.0), 0.0, (0.0, 0.0)),
        Part(1, "Part 2", (0.0, 0.0), (14.1, 14.1), -45.0, (0.0, 0.0)),
    ]
    pts = [[-3.0, -15.0, 2.7], [-3.0, -2.0, 2.7], [5.0, 12.0, 2.7]]
    assert regions(pts, parts, None) == ["Part 1", "Part 1", "Part 2"]
    assert regions(pts, parts, 5.0) == ["Part 1", "Corner zone", "Part 2"]
    assert regions(pts, parts[:1], 5.0) is None  # a straight berth: nothing to outline


def test_the_deck_bars_are_pinned_where_they_are_most_used():
    from triton.governing3d import element_points

    lay = {"utilisation": 0.9, "governing_cell": {"x": 3.5, "y": 1.5, "utilisation": 0.9}}
    deck = {
        "element": "Deck",
        "level_m": 3.0,
        # the largest sagging M11 is at square (0, 0); the bars are most used at (3, 1)
        "moment_cells": {
            "size": 1.0,
            "x0": 0.0,
            "y0": 0.0,
            "cells": [[0, 0, 500, -10, 5, -5], [3, 1, 300, -20, 4, -4]],
        },
        "layers": {"bottom_x": lay, "top_x": {"utilisation": 0.4}},
    }
    pins = element_points({"slabs": [deck]}, "Deck", {})
    bars = next(p for p in pins if p["lines"][0]["title"].startswith("Bottom reinforcement in X direction"))
    assert bars["at"] == [3.5, 1.5, 3.0] and bars["utilisation"] == 0.9 and bars["n"] == 1
    assert "ULS M11 -20 to 300 kNm/m here" in bars["lines"][0]["text"]
    # No square kept (a design from before): the largest moment, not counted as governing.
    top = [
        ln for p in pins for ln in p["lines"] if ln["title"].startswith("Top reinforcement in X direction")
    ]
    assert top == [
        {
            "title": "Top reinforcement in X direction: largest M11",
            "text": "M11 -20 kNm/m (the bars' utilisation 0.40 is where they are most used, which may be "
            "elsewhere: design again to pin it)",
        }
    ]


def test_a_deck_in_stations_is_pinned_station_by_station():
    from triton.governing3d import element_points

    def row(face, strip, ratio, at):
        return {
            "layer": f"{face}_x", "face": face, "strip": strip, "station": [0.0, 4.0], "moment": "M11",
            "ratio": ratio, "wk_mm": 0.1, "wk_limit_mm": 0.2, "M_kNm_per_m": 500, "MRd_kNm_per_m": 600,
            "combination": "ULS1", "bars": "Ø16 @ 150", "at": at,
        }  # fmt: skip

    deck = {
        "element": "Deck",
        "level_m": 3.0,
        "strip_design": {
            "along": "X",
            "stations": [0.0, 4.0],
            "rows": [
                row("bottom", "column", 0.9, [1.0, 0.0]),
                row("bottom", "field", 0.7, [1.0, 2.0]),
                row("top", "field", 0.6, [3.0, 2.0]),
            ],
        },
        "shear": {
            "by_station": [
                {
                    "station": [0.0, 4.0],
                    "x": 2.0,
                    "y": 1.0,
                    "combination": "ULS1",
                    "V_kN_per_m": 300,
                    "VRd_c_kN_per_m": 250,
                    "VRd_max_kN_per_m": 2000,
                    "links": True,
                    "utilisation": 0.15,
                }
            ]
        },  # fmt: skip
        "layers": {
            "bottom_y": {"utilisation": 0.5, "governing_cell": {"x": 2.5, "y": 2.5, "utilisation": 0.5}}
        },
    }
    titles = [ln["title"] for p in element_points({"slabs": [deck]}, "Deck", {}) for ln in p["lines"]]
    assert titles == [
        "Station 0.00 to 4.00, bottom reinforcement in X direction (M11), column strip: utilisation 0.90",
        "Station 0.00 to 4.00, top reinforcement in X direction (M11), field strip: utilisation 0.60",
        "Bottom reinforcement in Y direction, utilisation 0.50",
        "Station 0.00 to 4.00, shear: utilisation 0.15",
    ]


def test_each_governing_load_says_where_it_came_from(section):
    client, url = section
    assert client.post(f"{url}/design").status_code == 200
    res = client.get(f"{url}/design").json()
    pile = next(p for p in res["piles"] if p["element"] == "Pile(1)")
    g, rows = pile["governing"], pile["where"]
    bend = next(w for w in rows if w["check"].startswith("Bending with N"))
    assert bend["combination"] == g["combination"] and bend["z"] == g["z"]
    assert bend["factor"] == 1.0 and bend["width_mm"] is None
    from triton.report import where_rows

    assert any(r[1].startswith("Bending with N") for r in where_rows(res))


def test_issued_loads_are_found_as_typed_or_once_scaled(section):
    client, url = section
    # pile_sheet: M_3 is the node number + 5 (node 1 has 6).
    actions = client.get(
        f"{url}/actions", params={"element": "Pile(1)", "case": "PT-B-Apron", "action": "M_3"}
    ).json()
    assert actions["values"]
    out = client.post(
        f"{url}/issued-check",
        json={"element": "Pile(1)", "rows": [{"combination": "PT-B-Apron", "M_3": 6.0}]},
    ).json()["rows"][0]
    assert out["as_typed"]["misfit_pct"] == 0 and out["as_typed"]["values"] == {"M_3": 6.0}
    assert out["verdict"].startswith("found")
    assert client.post(f"{url}/issued-check", json={"element": "Nothing", "rows": []}).status_code == 404


def test_a_per_metre_value_left_unmultiplied_shows_its_factor():
    import pandas as pd

    from triton.issued import check

    class S:
        def __init__(self, f):
            self.frame = f

    f = pd.DataFrame(
        {
            "Node": [1, 2, 3],
            "X": [0.0, 1.0, 2.0],
            "Y": 0.0,
            "Z": 3.5,
            "N_1": [10.0, 40.0, 5.0],
            "M_11": [100.0, 300.0, 50.0],
            "M_22": [20.0, 90.0, 7.0],
        }
    )
    typed = {"N_1": 180.0, "M_11": 1350.0, "M_22": 405.0}  # node 2 times 4.5 m
    out = check({"C": S(f)}, [typed])[0]
    assert out["as_typed"]["misfit_pct"] > 50
    assert out["scaled"]["node"] == 2 and out["scaled"]["factor"] == 4.5
    assert "scaled by 4.5" in out["verdict"]
