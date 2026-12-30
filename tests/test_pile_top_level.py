"""Pile forces are read at the pile top level itself when Plaxis has no point there."""

import pandas as pd
import pytest

from triton.forces import up_to_top_level


def _frame(rows):
    return pd.DataFrame(rows, columns=["Node", "X", "Y", "Z", "N", "M_2"])


def test_a_pile_without_a_point_at_its_top_level_is_read_there():
    f = _frame(
        [
            (1, 0.0, 0.0, 0.5, 100.0, 1000.0),
            (2, 0.0, 0.0, 1.5, 200.0, 2000.0),
            (3, 0.0, 0.0, 2.5, 400.0, 3000.0),
        ]
    )
    out = up_to_top_level(f, 2.1, 0.1)
    assert out["Z"].tolist() == [0.5, 1.5, 2.1]
    head = out.iloc[-1]
    assert (head["N"], head["M_2"]) == (pytest.approx(320.0), pytest.approx(2600.0))  # corresponding


def test_each_pile_on_its_own_and_a_point_at_the_top_is_kept_as_it_is():
    f = _frame(
        [
            (1, 0.0, 0.0, 1.5, 1.0, 10.0),
            (2, 0.0, 0.0, 2.15, 1.0, 20.0),  # within the allowance over the top level
            (3, 0.0, 0.0, 3.0, 1.0, 90.0),
            (4, 0.0, 4.2, 1.1, 1.0, 10.0),
            (5, 0.0, 4.2, 3.1, 1.0, 30.0),
        ]
    )
    out = up_to_top_level(f, 2.1, 0.1)
    assert out.loc[out["Y"] == 0.0, "M_2"].tolist() == [10.0, 20.0]
    assert out.loc[out["Y"] == 4.2, "M_2"].tolist() == [10.0, pytest.approx(20.0)]


def test_nothing_is_extended_past_the_results():
    f = _frame([(1, 0.0, 0.0, 0.5, 1.0, 10.0), (2, 0.0, 0.0, 1.5, 1.0, 20.0)])
    assert up_to_top_level(f, 2.1, 0.1)["Z"].tolist() == [0.5, 1.5]
    assert up_to_top_level(f, None) is f
    over = _frame([(1, 0.0, 0.0, 3.0, 1.0, 10.0)])
    assert up_to_top_level(over, 2.1, 0.1).empty
