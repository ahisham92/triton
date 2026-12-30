"""More bars where a strip fails the final check with both faces' bars in the section."""

import numpy as np
from test_slabs import design_deck

from triton.design import slabs


def _row(layer, wk, heavier, user_set=False, qp=True):
    n = np.array([-400.0])
    return {
        "key": f"{layer}|0|4|column",
        "layer": layer,
        "face": layer.split("_")[0],
        "station": [0, 4],
        "strip": "column",
        "voided": False,
        "user_set": user_set,
        "M_kNm_per_m": 100.0,
        "ratio": 0.5,
        "wk_mm": wk,
        "sets": {"qp": []},
        "_calc": {
            "o": (1000.0,),
            "d": 640.0,
            "n": -400.0,
            "h": 700.0,
            "heavier": heavier,
            "qp": (np.array([10.0]), n, np.array(["QP1"]), np.array([False])) if qp else None,
        },
    }


def _check(rows, limit=0.2):
    # Crack width falls with the steel; 1000 mm²/m gives 0.3 mm.
    return slabs.strips_with_other_face(
        rows,
        lambda o, d, face, hh, direction: [(o[0], d, 16, 150)],
        lambda o, d, n, *a, **k: o[0] / 2,
        lambda m, n, o, *a, **k: np.array([300.0 / o[0]]),
        700.0,
        {"top": limit, "bottom": limit},
    )


HEAVIER = [("A", (1200.0,), 640.0), ("B", (1600.0,), 640.0), ("C", (3000.0,), 640.0)]


def test_the_least_steel_that_passes_is_asked_for():
    rows = [_row("top_x", 0.1, HEAVIER), _row("bottom_x", 0.1, [])]
    assert _check(rows) == {"top_x|0|4|column": "B"}
    assert rows[0]["wk_mm"] == 0.3 and "_calc" not in rows[0]


def test_your_bars_and_strips_nothing_can_fix_stay():
    assert _check([_row("top_x", 0.1, HEAVIER, user_set=True), _row("bottom_x", 0.1, [])]) == {}
    assert _check([_row("top_x", 0.1, HEAVIER[:1]), _row("bottom_x", 0.1, [])]) == {}
    assert _check([_row("top_x", 0.1, HEAVIER), _row("bottom_x", 0.1, [])], limit=0.4) == {}


def test_the_deck_is_designed_again_with_the_added_bars(monkeypatch):
    before = design_deck()
    row = next(
        r
        for r in before["strip_design"]["rows"]
        if r["additional"] == "mesh only" and r.get("strip") != "all"
    )
    text = before["layers"][row["layer"]]["additional_labels"][1]
    real, calls = slabs.strips_with_other_face, []

    def first_fails(rows, *a):
        real(rows, *a)
        if rows[0]["mesh"]["spacing_mm"] != before["mesh_choice"]["chosen_mm"]:
            return {}
        calls.append(1)
        return {row["key"]: text} if len(calls) == 1 else {}

    monkeypatch.setattr(slabs, "strips_with_other_face", first_fails)
    after = design_deck()
    got = next(r for r in after["strip_design"]["rows"] if r["key"] == row["key"])
    assert len(calls) == 2
    assert after["mesh_choice"]["chosen_mm"] == before["mesh_choice"]["chosen_mm"]
    assert got["additional"] == text and not got["user_set"]
    assert got["as_mm2_per_m"] > row["as_mm2_per_m"]
    assert got["set_by"] == "final check with both faces' bars"
    assert any(n.startswith("More bars at 1 strip") for n in after["notes"])
