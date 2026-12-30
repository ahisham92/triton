"""X and Y bars of a deck face lie on one another, never at the same depth."""

import pytest
from test_slabs import design_deck

from triton.design.slabs import bar_layers, layer_ends

MESH = (1340.0, 16, 150, 1)


def _spans(lay):
    out = {}
    for r in lay:
        half = max(b["diameter_mm"] for b in r["bars"]) / 2
        out[r["layer"]] = (r["from_face_mm"] - half, r["from_face_mm"] + half)
    return out


def test_layers_go_in_turns_from_the_face():
    # Cover 50. X mesh Ø16 50 to 66, then Ø32 in L1 a clear 32 further: 98 to 130.
    x = bar_layers(MESH, [None, (32, 150)], 50)
    assert _spans(x) == {1: (50, 66), 2: (98, 130)}
    # Alone, Y mesh 66 to 82 and Ø20 in L1 at 107 to 127: in the X bars. It goes on them, 130 to 150.
    assert _spans(bar_layers(MESH, [None, (20, 150)], 50, 16)) == {1: (66, 82), 2: (107, 127)}
    y = bar_layers(MESH, [None, (20, 150)], 50, 16, layer_ends(x))
    assert _spans(y) == {1: (66, 82), 2: (130, 150)}
    # X bars Ø25 in L1 and L2 elsewhere: L2 alone starts at 141, on the Y bars it starts at 150.
    lay = bar_layers(MESH, [None, (25, 150), (25, 150)], 50, 0.0, layer_ends(y), same=False)
    assert [r["from_face_mm"] for r in lay] == [58, 104, 162]


def test_layers_that_do_not_meet_stay_where_they_were():
    spec = [None, (25, 150)]
    ends = layer_ends(bar_layers((3270.0, 25, 150, 1), spec, 50))
    y = bar_layers((3270.0, 25, 150, 1), spec, 50, 25)
    assert bar_layers((3270.0, 25, 150, 1), spec, 50, 25, ends) == y


def _face(d, face, direction):
    key = f"{face}_{direction}"
    lay = d["layers"][key]
    rows = [r for r in (d["strip_design"] or {})["rows"] if r["layer"] == key]
    return [
        lay["mesh_bar_layers"],
        *(r["bar_layers"] for r in rows),
        *(z["bar_layers"] for z in lay["zones"]),
    ]


@pytest.mark.parametrize("mesh_y", [None, {"diameter": 32, "spacing": 150, "layers": 1}])
def test_no_two_layers_of_a_deck_share_a_depth(mesh_y):
    # A Ø32 Y mesh is thicker than the gap behind a small X mesh, so the X bars in L1 must go deeper.
    small = {"diameter": 12, "spacing": 150, "layers": 1}
    d = design_deck(
        mesh_bottom_x=small,
        mesh_top_x=small,
        mesh_bottom_y=mesh_y or small,
        mesh_top_y=mesh_y or small,
    )
    added = 0
    for face in ("bottom", "top"):
        xs = [s for lay in _face(d, face, "x") for s in _spans(lay).values()]
        ys = [s for lay in _face(d, face, "y") for s in _spans(lay).values()]
        added += len(set(xs)) > 1
        for x0, x1 in xs:
            for y0, y1 in ys:
                assert min(x1, y1) - max(x0, y0) <= 1.01
    assert added  # there are additional X bars to check
    assert not any("still meet" in n for n in d["notes"])
