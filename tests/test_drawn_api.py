"""Checking a drawing through the site: the form's starting bars, the switch, the lock, what goes stale and
the files made from the results."""

import pytest
from conftest import pile_sheet
from fastapi.testclient import TestClient
from test_design import xlsx_bytes

from triton.api import app

CAGE = {"kind": "pile", "bars": [{"count": 21, "diameter": 20}], "links": [{"diameter": 12, "spacing": 140}]}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TRITON_DATA_DIR", str(tmp_path))
    return TestClient(app)


@pytest.fixture
def site(client):
    p = client.post("/api/projects", json={"element_names": ["Pile(1)", "Pile(2)"]}).json()
    url = f"/api/projects/{p['id']}/sections/{p['sections'][0]['id']}"
    sheets = {f"{n}-{c}": pile_sheet() for n in ("Pile(1)", "Pile(2)") for c in ("PT-B-Apron", "QP")}
    client.post(f"{url}/workbook", files={"file": ("s.xlsx", xlsx_bytes(sheets))})
    return p["id"], url


def save(client, pid, drawn):
    project = client.get(f"/api/projects/{pid}").json()
    project["sections"][0]["drawn"] = drawn
    return client.put(f"/api/projects/{pid}", json=project)


def test_a_drawing_is_entered_checked_and_switched_back(client, site):
    pid, url = site
    form = f"{url}/drawn"
    assert client.get(form, params={"key": "Pile(1)"}).status_code == 404  # nothing designed to start from
    assert client.get(form, params={"key": "Pile(9)"}).status_code == 404
    own = client.post(f"{url}/design").json()["piles"][0]
    start = client.get(form, params={"key": "Pile(1)"}).json()
    assert start["from"] == "design" and start["entry"]["kind"] == "pile" and start["entry"]["bars"]

    # Entered while the section is locked: only that pile goes out of date.
    assert client.get(f"/api/projects/{pid}").json()["locked"]
    assert save(client, pid, {"Pile(1)": CAGE | {"drawing": "SC-1"}}).status_code == 200
    assert client.get(f"{url}/design").json()["stale"] == ["Pile(1)"]
    got = client.post(f"{url}/design", json={"elements": ["Pile(1)"]}).json()
    pile = next(p for p in got["piles"] if p["element"] == "Pile(1)")
    assert pile["arrangement"]["label"] == "21Ø20" and pile["drawn"]["drawing"] == "SC-1"
    assert client.get(f"{url}/design").json()["stale"] == []
    kept = client.get(form, params={"key": "Pile(1)"}).json()
    assert kept["from"] == "saved" and kept["entry"]["bars"][0]["count"] == 21

    # The drawing's number changes no result; every file is made from the bars as drawn.
    save(client, pid, {"Pile(1)": CAGE | {"drawing": "SC-2"}})
    assert client.get(f"{url}/design").json()["stale"] == []
    for f in (
        "report.docx",
        "report.pdf?detail=detailed",
        "drawings.dxf",
        "drawings.crm",
        "adsec.zip",
        "cages.json",
    ):
        assert client.get(f"{url}/design/{f}").status_code == 200, f

    # Back to Triton's own design, with the entry kept for next time.
    save(client, pid, {"Pile(1)": CAGE | {"use": False}})
    again = client.post(f"{url}/design", json={"elements": ["Pile(1)"]}).json()["piles"]
    pile = next(p for p in again if p["element"] == "Pile(1)")
    assert pile["arrangement"] == own["arrangement"] and not pile.get("drawn")
    assert client.get(form, params={"key": "Pile(1)"}).json()["entry"]["bars"][0]["count"] == 21


def test_an_entry_not_in_use_puts_nothing_out_of_date(client, site):
    pid, url = site
    client.post(f"{url}/design")
    save(client, pid, {"Pile(1)": CAGE | {"use": False}})
    assert client.get(f"{url}/design").json()["stale"] == []


def test_the_report_says_where_the_drawing_fails(client, site):
    from triton.report import Report, _as_drawn

    pid, url = site
    save(client, pid, {"Pile(1)": CAGE | {"drawing": "SC-1", "links": [{"diameter": 6, "spacing": 600}]}})
    res = client.post(f"{url}/design").json()
    r = Report("t", "s")
    _as_drawn(r, res)
    text = str([vars(b) for b in r.blocks])
    assert "Pile(1), drawing SC-1" in text and "Pile(2)" not in text
    assert any(f["check"] in text for f in res["piles"][0]["drawn"]["findings"] if f["fails"])
