"""Checks worked by hand from the Eurocode or from statics, not from the code (review of 2026-12-30)."""

from __future__ import annotations

import copy
import math
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from test_alignment import ONLY, berth, loose_plate, section, summary, turn_workbook
from test_dwall import _design, _sheets
from test_links_and_annexes import _punch

from triton.alignment import rotate_tensor
from triton.axes import in_global_directions, infer_axes, needs_directions
from triton.design.beams import Cage, Face, Geometry, _link_design, face_cracks
from triton.design.crack import layers_in_reach, strain_shape
from triton.design.dwall_design import _frame
from triton.design.runner import run_section
from triton.elements import ResultKind
from triton.materials import concrete
from triton.project import BeamInput, DesignSettings, DiaphragmWallInput, SlabInput

# --- Which way the plates' local axes point --------------------------------------------------------


def mirrored(wb, s1=-1, s2=1):
    """The same model as Plaxis gives it when local 1 (or 2) points against the global axis."""
    out = copy.copy(wb)
    flip = {"M_12": s1 * s2, "Q_12": s1 * s2, "Q_13": s1, "Q_23": s2}
    sheets = []
    for sh in wb.sheets:
        if sh.parsed is not None and sh.parsed.spec.kind is ResultKind.PLATE and not sh.frame.empty:
            f = sh.frame.copy()
            for c, s in flip.items():
                f[c] *= s
            sh = replace(sh, frame=f)
        sheets.append(sh)
    out.sheets = sheets
    return out


@pytest.mark.parametrize("signs", [(1, 1), (-1, 1), (1, -1), (-1, -1)])
def test_the_directions_of_the_local_axes_are_read_from_the_results(signs):
    found, issues = infer_axes(mirrored(berth(), *signs).elements())
    for a in found:
        if a["kind"] == "plate":
            assert a["directions"] == list(signs) and a["directions_clear"], a["text"]
    assert not issues


@pytest.mark.parametrize("signs", [(-1, 1), (1, -1), (-1, -1)])
def test_a_corner_designs_the_same_whichever_way_plaxis_points_its_axes(signs):
    corner = turn_workbook(berth(), -25.0, where=lambda x, y: y >= 0)
    a = run_section(DesignSettings(), section(), corner, only=ONLY)
    b = run_section(DesignSettings(), section(), mirrored(corner, *signs), only=ONLY)
    for kind in ("slabs", "beams"):
        assert [summary(d) for d in a[kind]] == [summary(d) for d in b[kind]]
    for p, q in zip(a["beams"], b["beams"], strict=True):
        assert p["bending"]["extremes"] == q["bending"]["extremes"]  # T and Vh too


def test_no_moment_crosses_the_free_edge_of_an_inclined_plate():
    """A strip at 57° to X: Mn = 0 at its free edge t = 0, whatever Ms and Mns are. Given with local 1
    along −X, the turned results still have to say so."""
    deg = 57.0
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    along, off = np.meshgrid(np.linspace(0, 12, 25), np.linspace(0, 4, 9))
    along, off = along.ravel(), off.ravel()
    ms, mn, msn = 80 * np.sin(along / 3), 25 * off * (along - 6), 40 * np.cos(along / 4)
    # Shears by equilibrium in the strip's own axes, then everything turned to global X, Y.
    qs = 80 / 3 * np.cos(along / 3)
    qn = 25 * (along - 6) - 10 * np.sin(along / 4)
    m11, m22, m12 = rotate_tensor(ms, mn, msn, deg)
    q1, q2 = c * qs - s * qn, s * qs + c * qn
    f = pd.DataFrame({"X": c * along - s * off, "Y": s * along + c * off, "Z": 0.0})
    f = f.assign(M_11=m11, M_22=m22, M_12=-m12, Q_13=-q1, Q_23=q2, N_1=0.0, N_2=0.0, Q_12=0.0)
    from triton.axes import plate_directions
    from triton.importer import SheetData

    sheets = {"PT-B-Apron": SheetData("Deck-PT-B-Apron", None, f)}
    got = plate_directions(sheets, ["X", "Y"], 0)
    assert got["directions"] == [-1, 1] and got["directions_clear"]
    edge = off == 0
    g = in_global_directions(sheets, got)["PT-B-Apron"].frame
    right = rotate_tensor(*(g[k].to_numpy() for k in ("M_11", "M_22", "M_12")), -deg)[1]
    wrong = rotate_tensor(*(f[k].to_numpy() for k in ("M_11", "M_22", "M_12")), -deg)[1]
    assert np.abs(right[edge]).max() < 1e-9 and np.abs(wrong[edge]).max() > 50


def test_workbooks_checked_before_are_read_again_and_a_corner_that_cannot_tell_warns():
    found, _ = infer_axes(berth().elements())
    assert not needs_directions(found, ["Deck"])
    old = [{k: v for k, v in a.items() if k != "directions"} for a in found]
    assert needs_directions(old, ["Deck"]) and not needs_directions(old, ["Pile(1)"])


# --- Cracks with several layers --------------------------------------------------------------------


def test_layers_that_count_in_a_crack():
    # Rows at 100, 150 and 200 mm, 1000 mm² each, h = 1500 in bending with x = 300: hc = 2.5 × 100 = 250
    # reaches all three, their centroid is 150, so hc = 375 (< 400) and d = 1350 with 3000 mm².
    assert layers_in_reach(1500, 300, [(100, 1000), (150, 1000), (200, 1000)]) == (1350, 3000)
    # A shallow member: (h − x)/3 = 120 mm stops short of the second row.
    assert layers_in_reach(460, 100, [(60, 800), (125, 800)]) == (400, 800)


def test_k2_goes_from_bending_to_pure_tension():
    assert strain_shape({"x": 100.0, "eps_top": 1e-4, "eps_bottom": -3e-4}) == 0.5
    assert strain_shape({"x": 0.0, "eps_top": -2e-4, "eps_bottom": -2e-4}) == pytest.approx(1.0)
    assert strain_shape({"x": 0.0, "eps_top": -1e-4, "eps_bottom": -3e-4}) == pytest.approx(4 / 6)


def test_a_beam_all_in_tension_cracks_at_both_faces():
    from triton.design.beams import _laws, cage_bars
    from triton.design.rect import RectSection

    beam = BeamInput(kind="front_beam", width=1000, depth=1000, concrete="C40/50")
    g = Geometry(1000.0, 1000.0, 50.0, 12.0)
    cage = Cage(Face(8, 16), Face(8, 32), Face(0, 16))
    sec = RectSection(1000.0, 1000.0, cage_bars(g, cage, 20.0), *_laws(beam, DesignSettings()))
    c = face_cracks(sec, g, cage, -1200.0, 1.0, 15000.0, concrete("C40/50"))
    assert set(c) == {"top", "bottom"} and c["top"]["wk"] > c["bottom"]["wk"]
    assert set(face_cracks(sec, g, cage, 0.0, 800.0, 15000.0, concrete("C40/50"))) == {"bottom"}


# --- Beam links ------------------------------------------------------------------------------------


def _links(cage, **row):
    beam = BeamInput(kind="front_beam", width=1500, depth=1000, concrete="C40/50", link_diameter=16)
    g = Geometry(1500.0, 1000.0, 50.0, 16.0)
    f = pd.DataFrame([{"combination": "C", "s": 0.0, "N": 0.0, "V": 0.0, "T": 0.0, "Vh": 0.0, **row}])
    return _link_design(beam, DesignSettings(), g, cage, f, pd.DataFrame(), None)


def test_link_shear_lever_arm_is_to_the_centroid_of_the_layers():
    # 14Ø32 in two layers: first at 50 + 16 + 16 = 82 mm, the second 64 mm further in, centroid 114 mm.
    two = Cage(Face(14, 32, 2), Face(14, 32, 2), Face(3, 16))
    out = _links(two, V=3000.0)
    d, link = 1000 - 114, out["link"]
    vrds = link["legs"] * math.pi * 16**2 / 4 / link["spacing_mm"] * 0.9 * d * 500 / 1.15 * 2.5 / 1e3
    assert out["utilisation"] == pytest.approx(3000 / vrds, abs=2e-3)
    vmax = 1500 * 0.9 * d * 0.6 * (1 - 40 / 250) * 40 / 1.5 / (2.5 + 0.4) / 1e3
    assert out["governing"]["VRd_max_kN"] == pytest.approx(vmax, abs=1)


def test_sideways_shear_can_crush_the_beam():
    cage = Cage(Face(14, 25), Face(14, 25), Face(4, 16))
    # Across the width: bw = 1000, d = 1500 − 66 − 8 = 1426, z = 1283; at 45° VRd,max = bw z ν fcd / 2.
    vmax = 1000 * 0.9 * 1426 * 0.6 * (1 - 40 / 250) * 40 / 1.5 / 2 / 1e3
    ok = _links(cage, Vh=2500.0)
    assert ok["passed"] and 0 < ok["horizontal"]["utilisation"] <= ok["utilisation"] <= 1
    bad = _links(cage, Vh=1.05 * vmax)
    assert not bad["passed"]


# --- Punching --------------------------------------------------------------------------------------


def test_punching_links_are_not_less_than_the_minimum():
    q = _punch(SlabInput(thickness=800), n=4900.0, m=0.0)
    assert q["d_mm"] == 730 and q["needs_reinforcement"]
    sr, last = 0.75 * 730, 500 + 0.5 * 730 + (q["perimeters"] - 1) * 0.75 * 730
    least = 0.08 * math.sqrt(40) / 500 * sr * 2 * math.pi * last / 1.5
    assert q["asw_min_mm2_per_perimeter"] == pytest.approx(least, abs=1)
    assert q["asw_mm2_per_perimeter"] >= round(least)


# --- Diaphragm wall --------------------------------------------------------------------------------


def test_a_wall_whose_horizontal_bars_cannot_carry_it_fails(monkeypatch):
    sheets = _sheets()
    for sh in sheets.values():
        sh.frame["M_22"] = 6000.0
    monkeypatch.setattr("test_dwall._sheets", lambda **k: sheets)
    d = _design()
    assert not d["ok"] and d["uf"] > 1
    assert any("No horizontal bars" in n for n in d["notes"])
    assert all(z["util"]["horizontal"] > 1 for z in d["zones"])


def test_every_plates_value_at_a_shared_node_is_kept():
    sheets = _sheets()
    name, sh = next(iter(sheets.items()))
    twin = sh.frame.iloc[[5]].assign(M_11=4321.0)
    sheets[name] = replace(sh, frame=pd.concat([sh.frame, sh.frame.iloc[[7]], twin], ignore_index=True))
    f = _frame(sheets, DiaphragmWallInput(top_level=2.0), 2.0, qp=False)
    one = f[f["combination"] == name]
    assert len(one) == len(sh.frame) + 1 and one["M"].max() == 4321.0


def test_loose_shears_at_a_corner_leave_a_warning_or_a_reading():
    _, issues = infer_axes(turn_workbook(berth(loose_plate), 0.0).elements())
    assert all(i.code != "plate_directions_unclear" for i in issues)  # a straight berth is not turned
