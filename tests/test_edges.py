"""Piles and walls outside the model's deck and beams are left out of the design."""

import numpy as np
import pandas as pd

from triton.design.edges import leave_out_outside, note
from triton.design.runner import _positions
from triton.elements import ElementType
from triton.importer import SheetData


class _Spec:
    def __init__(self, t):
        self.type = t


class _Parsed:
    def __init__(self, t):
        self.spec = _Spec(t)


def _sheet(t, f):
    return {"C": SheetData("x", _Parsed(t), f)}


def test_piles_past_the_deck_are_left_out_and_listed():
    deck = pd.DataFrame(
        [(x, y, 3.0) for x in np.arange(-15, 15.1, 1) for y in np.arange(0, 20.1, 1)], columns=list("XYZ")
    )
    rows = []
    for k, (x, y) in enumerate([(-14.5, 5.0), (-16.0, 10.0), (-25.0, 10.0)]):  # inside, at the edge, outside
        for z in (2.0, -5.0, -10.0):
            rows.append((k, x, y, z, 100.0 * (k + 1)))
    piles = pd.DataFrame(rows, columns=["Node", "X", "Y", "Z", "M_2"])
    els = {"Deck": _sheet(ElementType.SLAB, deck), "Pile(1)": _sheet(ElementType.PILE, piles)}
    out, left = leave_out_outside(els)
    kept = out["Pile(1)"]["C"].frame
    assert sorted(kept["X"].unique().tolist()) == [-16.0, -14.5]  # 1 m past the edge stays
    assert left == {"Pile(1)": {"piles": [[-25.0, 10.0]]}}
    assert "1 pile outside the deck and beams" in note(left)[0]
    assert leave_out_outside({"Pile(1)": els["Pile(1)"]})[1] is None  # no deck in the workbook: nothing


def test_twin_nodes_a_centimetre_apart_are_one_pile():
    f = pd.DataFrame({"X": [-3.35, -3.35, 0.0], "Y": [0.51, 0.52, 0.0]})
    assert len(_positions({"C": SheetData("x", None, f)})) == 2
    assert _positions({"C": SheetData("x", None, f)}, [[0.0, 0.0]]) == [[-3.35, 0.51]]
