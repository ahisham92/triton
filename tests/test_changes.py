"""What a new workbook changed, and the usual settings new projects start from."""

import pytest
from conftest import pile_sheet
from fastapi.testclient import TestClient
from test_design import xlsx_bytes

from triton import changes
from triton.api import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TRITON_DATA_DIR", str(tmp_path))
    return TestClient(app)


def _upload(client, url, sheets, name):
    r = client.post(f"{url}/workbook", files={"file": (name, xlsx_bytes(sheets))})
    assert r.status_code == 200, r.text


def test_a_new_workbook_is_compared_with_the_design_before_it(client):
    p = client.post("/api/projects", json={"element_names": ["Pile(1)", "Pile(2)"]}).json()
    url = f"/api/projects/{p['id']}/sections/{p['sections'][0]['id']}"
    sheets = {f"Pile({i})-{c}": pile_sheet() for i in (1, 2) for c in ("PT-B-Apron", "QP")}
    _upload(client, url, sheets, "a.xlsx")
    first = client.post(f"{url}/design").json()
    assert first["workbook_changes"] is None  # nothing before it
    project = client.get(f"/api/projects/{p['id']}").json()
    project["locked"] = project["sections"][0]["locked"] = False
    client.put(f"/api/projects/{p['id']}", json=project)
    _upload(client, url, sheets, "b.xlsx")
    _upload(client, url, sheets, "c.xlsx")  # uploaded again before designing: still against the first
    one = client.post(f"{url}/design", json={"elements": ["Pile(1)"]}).json()["workbook_changes"]
    assert [r["name"] for r in one["rows"]] == ["Pile(1)"] and one["run_at"] == first["run_at"]
    client.post(f"{url}/design", json={"elements": ["Pile(2)"]})
    got = client.get(f"{url}/design").json()["workbook_changes"]
    assert {r["name"]: (r["verdict"], r["change"]) for r in got["rows"]} == {
        "Pile(1)": ("same", 0.0),
        "Pile(2)": ("same", 0.0),
    }


def test_failures_come_first_and_parts_are_matched():
    def pile(name, u, ok, **k):
        return {"element": name, "utilisation": u, "passed": ok, "steel": {"kg_per_m3": 100}, **k}

    before = changes.keep(None, {"run_at": "t", "piles": [pile("A", 0.9, True), pile("B", 0.5, True)]})
    now = {
        "piles": [pile("A", 1.1, False), pile("B", 0.9, True)],
        "slabs": [pile("Deck", 0.8, True, key="Deck · Part 1", shear={"utilisation": 0.95})],
    }
    rows = changes.compare(before, now)["rows"]
    assert [(r["name"], r["verdict"]) for r in rows] == [
        ("A", "now fails"),
        ("B", "same"),
        ("Deck · Part 1", "new"),
    ]
    assert rows[1]["change"] == 0.4 and rows[2]["after"]["utilisation"] == 0.95
    cracked = pile("A", 0.5, False, cracks={"wk_mm": 0.3, "limit_mm": 0.2})
    assert changes.snapshot({"piles": [cracked]})["A"]["utilisation"] == 1.5  # the crack width counts
    # Only A designed before the next workbook: B keeps the numbers from before.
    later = changes.keep(before, {"run_at": "u", "piles": [pile("A", 1.1, False)]})
    assert later["elements"]["A"]["utilisation"] == 1.1 and later["elements"]["B"]["utilisation"] == 0.5


def test_new_projects_can_start_from_the_usual_settings(client):
    assert client.get("/api/usual-settings").json() is None
    plain = client.post("/api/projects", json={"usual": True}).json()  # none saved: Triton's own
    p = client.post("/api/projects", json={"info": {"name": "Office"}}).json()
    p["design"]["reinforcement"]["bar_diameters"] = [16, 25]
    p["prices"]["rebar"] = 900
    assert client.put(f"/api/projects/{p['id']}", json=p).status_code == 200
    saved = client.put("/api/usual-settings", json={"project_id": p["id"]}).json()
    assert saved["project"] == "Office" and saved["saved_at"]
    new = client.post("/api/projects", json={"usual": True}).json()
    assert new["design"] == client.get(f"/api/projects/{p['id']}").json()["design"]
    assert new["prices"]["rebar"] == 900 and len(new["sections"]) == 1
    assert client.post("/api/projects", json={}).json()["design"] == plain["design"]
    assert client.delete("/api/usual-settings").status_code == 204
    assert client.get("/api/usual-settings").json() is None
