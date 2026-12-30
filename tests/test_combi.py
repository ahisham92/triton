import math

import numpy as np
import pytest
from test_design import pile_rows

from triton.design.combi import design_combi_wall
from triton.design.export import pile_cages
from triton.design.runner import run_section
from triton.design.tube import Tube, check_tube, plastic_utilisation
from triton.project import CombiWallInput, DesignSettings, Section
from triton.validation import import_sheets

TUBE = Tube(1626, 18, 3, "S355")


def test_corroded_tube_properties():
    d, t = 1620, 15
    assert TUBE.fy == 345  # t > 16 mm
    assert TUBE.area == pytest.approx(math.pi / 4 * (d**2 - (d - 2 * t) ** 2))
    assert TUBE.w_pl == pytest.approx((d**3 - (d - 2 * t) ** 3) / 6)
    r = TUBE.resistances()
    assert r["V_pl_kN"] == pytest.approx(2 * TUBE.area / math.pi * 345 / math.sqrt(3) / 1e3)
    # d/t = 108 > 90ε² = 61: class 4 where the tube is empty.
    assert TUBE.section_class == 4
    assert Tube(610, 25, 0, "S355").section_class == 1


def test_shell_buckling_to_en_1993_1_6():
    # Hand calculation, EN 1993-1-6 D.1.2 with class B (Q = 25), r = 802.5, t = 15.
    b = TUBE.buckling()
    dwk_t = math.sqrt(802.5 / 15) / 25
    alpha = 0.62 / (1 + 1.91 * dwk_t**1.44)
    lam = math.sqrt(345 / (0.605 * 210_000 * 15 / 802.5))
    chi = 1 - 0.6 * (lam - 0.2) / (math.sqrt(alpha / 0.4) - 0.2)
    assert b["alpha"] == pytest.approx(alpha, abs=1e-3)
    assert b["chi"] == pytest.approx(chi, abs=1e-3)
    assert b["sigma_Rd_MPa"] == pytest.approx(chi * 345 / 1.1, abs=0.1)
    chi_c, chi_a = (Tube(1626, 18, 3, "S355", q).buckling()["chi"] for q in "CA")
    assert chi_c < b["chi"] < chi_a


def test_plastic_tube_interaction():
    r = TUBE.resistances()
    npl, mpl = r["N_pl_kN"], r["M_pl_kNm"]
    n = np.array([npl / 2, npl / 2, 0.0, -npl / 2])
    m = np.array([0.0, mpl * math.cos(math.pi / 4), mpl / 2, mpl * math.cos(math.pi / 4)])
    u = plastic_utilisation(n, m, np.zeros(4), TUBE)
    assert u == pytest.approx([0.5, 1.0, 0.5, 1.0], abs=1e-6)
    # High shear reduces the resistance (EN 1993-1-1 6.2.8).
    assert plastic_utilisation(n[:1], m[:1], np.array([0.75 * r["V_pl_kN"]]), TUBE)[0] > 0.5


def loads_frame(rows):
    import pandas as pd

    return pd.DataFrame(rows, columns=["combination", "Node", "Z", "N", "V", "M", "filled"])


def test_en_1993_check_uses_full_section_where_filled():
    # Same forces: plastic where filled (EN 1993-5 5.5.4(9)), buckling where empty.
    m = 9000.0
    out = check_tube(TUBE, loads_frame([("A", 1, -10.0, -1000.0, 0.0, m, True)]), method="ec3")
    empty = check_tube(TUBE, loads_frame([("A", 1, -30.0, -1000.0, 0.0, m, False)]), method="ec3")
    assert out["governing"]["zone"] == "concrete filled"
    assert empty["utilisation"] > out["utilisation"]
    sigma = 1000e3 / TUBE.area + m * 1e6 / TUBE.w_el
    assert empty["utilisation"] == pytest.approx(sigma / TUBE.buckling()["sigma_Rd_MPa"], abs=2e-3)


# Moment fading with depth; the tube runs on below the infill at -25 m.
LOADS = [(i + 1, 1.0 - i, -2000.0 - 50.0 * i, 12000.0 * math.exp(-i / 8), 0.0) for i in range(36)]


def combi_sheets():
    raw = {"Combi Wall-PT-B-Apron": pile_rows(LOADS), "Combi Wall-QP": pile_rows(LOADS)}
    return import_sheets(raw)


def test_combi_wall_design():
    wall = CombiWallInput(top_level_to_ignore=0.0)
    w = design_combi_wall("Combi Wall", wall, DesignSettings(), combi_sheets().elements()["Combi Wall"])
    share = w["steel_share"]
    assert 0.3 < share < 0.36  # the 67% concrete check from the design office
    infill, tube = w["infill"], w["tube"]
    assert infill["section"]["diameter_mm"] == 1590
    assert infill["section"]["head_level_m"] == 0.0 and infill["section"]["toe_level_m"] == -25.0
    # The infill gets its share, with the concrete sign (compression +).
    g = infill["governing"]
    z = g["z"]
    src = next(x for x in LOADS if abs(x[1] - z) < 1e-6)
    assert g["M_kNm"] == pytest.approx(src[3] * (1 - share), rel=1e-3)
    assert g["N_kN"] == pytest.approx(-src[2] * (1 - share), rel=1e-3)
    # The tube carries everything below the infill.
    below = [p for p in tube["profile"] if p["z"] < -25]
    assert below and min(p["z"] for p in tube["profile"]) == -34.0
    assert max(p["M_kNm"] for p in tube["profile"] if p["z"] == -26.0) == pytest.approx(
        12000 * math.exp(-27 / 8), rel=1e-3
    )
    assert w["utilisation"] == max(infill["utilisation"], tube["utilisation"])
    assert w["count"] == 1 and infill["count"] == 1
    # The tube is a casing: the infill's QP sets are 1s.
    assert all(r["N_kN"] == 1.0 for st in infill["governing_sets"] for r in st["qp"])


def test_section_run_and_export_include_the_combi_wall():
    section = Section()
    section.add_elements(["Combi Wall"])
    out = run_section(DesignSettings(), section, combi_sheets())
    (w,) = out["combi_walls"]
    assert out["piles"] == []
    cages = pile_cages("Berth", out)
    (c,) = cages["piles"]
    assert c["part"] == "infill" and c["diameter_mm"] == 1590


def test_class_4_effective_properties_as_the_office_sheets():
    tube = Tube(1626, 18, 4.5, "S355")  # 50-year splash, d/t = 120
    eps2, ratio = 235 / 345, 1617 / 13.5  # fy 345 for the 18 mm plate
    assert tube.a_eff / tube.area == pytest.approx(math.sqrt(90 * eps2 / ratio))  # about 0.72
    assert tube.w_eff / tube.w_el == pytest.approx((140 * eps2 / ratio) ** 0.25)  # about 0.94
    thick = Tube(610, 25, 0, "S355")
    assert (thick.a_eff, thick.w_eff) == (thick.area, thick.w_el)


def test_tube_share_and_check_options_and_column_buckling():
    els = combi_sheets().elements()["Combi Wall"]
    split = design_combi_wall("Combi Wall", CombiWallInput(top_level_to_ignore=0.0), DesignSettings(), els)
    assert split["tube"]["method"] == "office"
    wall = CombiWallInput(top_level_to_ignore=0.0, tube_share="all")
    alone = design_combi_wall("Combi Wall", wall, DesignSettings(), els)
    assert alone["tube"]["utilisation"] > split["tube"]["utilisation"]
    ec3 = CombiWallInput(top_level_to_ignore=0.0, tube_check="ec3")
    plastic = design_combi_wall("Combi Wall", ec3, DesignSettings(), els)["tube"]
    assert (
        plastic["method"] == "ec3"
        and plastic["governing"]["M_Rd_kNm"] > split["tube"]["governing"]["M_Rd_kNm"]
    )
    col = alone["tube"]["column"]
    assert col["buckling_length_m"] == pytest.approx(0.7 * col["length_m"], abs=0.02)
    assert 0 < col["chi"] < 1 and col["curve"] == "c" and col["N_b_Rd_kN"] > 0
    assert col["length_m"] == pytest.approx(34.0)  # from the ignored top at 0 to the toe


def test_corrosion_zones_set_the_tube_per_level():
    zones = [
        {"bottom_level": -5.0, "outside": 4.5, "inside": 0.0},
        {"bottom_level": -40.0, "outside": 1.75, "inside": 1.75},
    ]
    wall = CombiWallInput(top_level_to_ignore=0.0, corrosion_zones=zones)
    w = design_combi_wall("Combi Wall", wall, DesignSettings(), combi_sheets().elements()["Combi Wall"])
    top, low = w["tube"]["zones"]
    assert (top["outside_mm"], low["outside_mm"], low["inside_mm"]) == (4.5, 1.75, 1.75)
    assert top["t_mm"] == pytest.approx(18 - 4.5) and low["t_mm"] == pytest.approx(18 - 3.5)
    assert low["top"] == -5.0 and low["bottom"] == -40.0
    with pytest.raises(ValueError):
        CombiWallInput(corrosion_zones=[{"bottom_level": -5.0, "outside": 10.0, "inside": 9.0}])


def test_infill_has_no_crack_check_inside_the_tube():
    wall = CombiWallInput(top_level_to_ignore=0.0)
    w = design_combi_wall("Combi Wall", wall, DesignSettings(), combi_sheets().elements()["Combi Wall"])
    cracks = w["infill"]["cracks"]
    assert cracks["wk_mm"] is None and cracks["passed"] and "permanent casing" in cracks["casing"]


def test_the_office_king_pile_sheet_section_1():
    """Ahmed's SECTION #1 sheet: 1590 infill, 18 mm tube, fy 355, five corrosion zones, L 36.6 m, SAP EI."""
    from triton.design.tube import Segment, office_sheet, sheet_table

    def tube(c, inside=0.0):
        return Tube(1626, 18, c, "S355", inside=inside, fy_set=355)

    segs = [
        Segment("Splash", 3.5, -0.5, tube(4.5), True, 0),
        Segment("Submerged", -0.5, -14.5, tube(2.5), True, 1),
        Segment("Submerged & soil", -14.5, -16.12, tube(2.5), True, 2),
        Segment("Soil", -16.12, -25, tube(1.75), True, 3),
        Segment("Soil (steel only)", -25, -35, tube(1.75, 1.75), False, 4),
    ]
    forces = [
        {"N": n, "V": v, "M": m, "N_total": nt}
        for n, v, m, nt in (
            (914, 223, 1201, 2742),
            (1472, 197, 4558.9, 4416),
            (1487, 169, 4078.2, 4461),
            (3133, 366, 3894, 9399),
            (9433, 1473, 3579, 9433),
        )
    ]
    sh = office_sheet(
        segs,
        forces,
        length=36.6,
        factor=0.7,
        infill_diameter=1590,
        fck=40,
        ecm=35000,
        curve="c",
        column_ei=7.14e15,
        gamma_m0=1.1,
        gamma_m1=1.1,
    )
    cols = sh["columns"]
    assert sh["Npl_w"] / 1e3 == pytest.approx(70371, rel=1e-3)
    assert sh["N_cr"] / 1e3 == pytest.approx(107341.5, rel=1e-3)
    # NEd/NRd, MEd/MRd, σ/fy and the buckling interaction, % as the sheet (it takes π as 3.142).
    sheet = [
        (5.90, 14.68, 16.30, 7.05, 20.43),
        (7.73, 46.84, 46.62, 11.60, 54.65),
        (7.81, 41.90, 42.32, 11.72, 50.23),
        (15.32, 37.71, 44.41, 24.89, 60.37),
    ]
    for c, (un, um, us, unb, unm) in zip(cols, sheet, strict=False):
        assert c["cls"] == 4
        assert 100 * c["u_N"] == pytest.approx(un, abs=0.03)
        assert 100 * c["u_M"] == pytest.approx(um, abs=0.03)
        assert 100 * c["u_sigma"] == pytest.approx(us, abs=0.03)
        assert 100 * c["u_Nb"] == pytest.approx(unb, abs=0.03)
        assert 100 * c["u_NM"] == pytest.approx(unm, abs=0.03)
    steel = cols[4]  # below the infill: steel only, both faces corroded
    assert steel["Npl_Rk"] / 1e3 == pytest.approx(18997, rel=2e-3)
    assert 100 * steel["u_Nb"] == pytest.approx(16.64, abs=0.03)
    assert steel["chi"] == pytest.approx(0.886, abs=2e-3)  # α 0.49, as the sheet's Nb,Rd
    # The sheet's I there takes the inner diameter as 1590 + 1.75 (not 1593.5): I 2.51E+10 against 2.37E+10.
    assert steel["I"] == pytest.approx(2.368e10, rel=2e-3)
    # With effective properties and γM0 (EN 1993-1-1 6.2.1(7)) the steel-only zone is at 94.5%.
    assert steel["check"].startswith("N/Aeff + M/Weff") and steel["u"] == pytest.approx(0.945, abs=2e-3)
    table = sheet_table(sh, 35000, 40)
    assert table["columns"][0] == "Splash" and table["groups"][0]["title"] == "Pile parameters"


def test_the_wall_shows_as_its_concrete_infill_and_its_steel():
    from triton.design.combi import failing_parts, parts
    from triton.design.standard import combi_parts
    from triton.runner import _outcome

    w = design_combi_wall(
        "Combi Wall",
        CombiWallInput(top_level_to_ignore=0.0),
        DesignSettings(),
        combi_sheets().elements()["Combi Wall"],
    )
    infill, steel = parts(w)
    assert infill["element"] == "Combi Wall – concrete infill" and steel["element"] == "Combi Wall – steel"
    assert (
        infill["utilisation"] == w["infill"]["utilisation"]
        and steel["utilisation"] == w["tube"]["utilisation"]
    )
    # Results stored before the split: only the tube fails, and it is the one named.
    w["tube"]["passed"], w["passed"] = False, False
    assert failing_parts(w) == ["Combi Wall – steel"]
    overview = combi_parts(w)
    assert [o["workable"] for o in overview] == [w["infill"]["passed"], False]
    assert overview[1]["why"] == ["Steel tube (EN 1993) fails."]
    w["infill"]["passed"] = False
    assert _outcome({"designed": ["Combi Wall"], "combi_walls": [w]}) == ("done", "2 unsafe")


def _corroded(loss, **kw):
    s = DesignSettings()
    s.durability.corrosion.combi_tube = loss
    wall = CombiWallInput(top_level_to_ignore=0.0, tube_thickness=8.0, **kw)
    return design_combi_wall("Combi Wall", wall, s, combi_sheets().elements()["Combi Wall"])


def test_corrosion_through_the_tube_leaves_the_infill_alone():
    # The project's 9 mm loss eats the 8 mm tube: the tube is not counted, the infill takes every
    # action with its crack width checked, and the element says so.
    from triton.design.sheet_piles import UF_CAP

    w = _corroded(9.0)
    assert w["steel_share"] == 0 and w["tube_gone"]
    gone = "Corrosion 9 mm over the design life is more than the 8 mm tube wall"
    assert any(n.startswith(gone) and "crack width checked" in n for n in w["notes"])
    g = w["infill"]["governing"]
    src = next(x for x in LOADS if abs(x[1] - g["z"]) < 1e-6)
    assert g["M_kNm"] == pytest.approx(src[3], rel=1e-3)  # all of it
    assert w["infill"]["cracks"]["wk_mm"] is not None and "casing" not in w["infill"]["cracks"]
    # Below the infill only the tube carried the actions: nothing is left there.
    assert w["tube"]["utilisation"] == UF_CAP and not w["tube"]["passed"] and not w["passed"]
    assert w["utilisation"] == UF_CAP

    # Infill down to the toe: the infill alone is the design.
    full = _corroded(8.0, concrete_bottom_level=-40.0)
    assert full["tube"]["utilisation"] is None and full["tube"]["passed"]
    assert full["utilisation"] == full["infill"]["utilisation"]
    assert any("8 mm over the design life is as much as the 8 mm tube wall" in n for n in full["notes"])


def test_sea_and_land_sides_as_the_office_pipe_sheet():
    # SPWPIPE (N25185, Tincan B5&6): Ø1626 × 18, S355, γM0 1.1. The diameter takes the average of the
    # sea and land sides, the thickness the larger loss; below the infill 1.75 inside as well.
    from triton.design.combi import combi_section, tube_zones
    from triton.project import CorrosionZone

    zones = [(4.5, 0, 0), (2.5, 0, 0), (2.5, 1.75, 0), (1.75, 1.75, 0)]
    a_eff = [48103.74, 59107.05, 59042.72, 63350.21]
    m_rd = [9561.20, 10525.90, 9970.39, 10327.31]
    for (sea, land, inside), a, m in zip(zones, a_eff, m_rd, strict=True):
        t = Tube(1626, 18, max(sea, land), "S355", inside=inside, fy_set=355, mean_outside=(sea + land) / 2)
        assert t.a_eff == pytest.approx(a, rel=0.001)
        assert t.resistances(1.1)["M_eff_kNm"] == pytest.approx(m, rel=0.001)

    wall = CombiWallInput(tube_diameter=1626, tube_thickness=18, concrete="C40/50")
    assert [z.land for z in wall.corrosion_zones] == [0, 0, 1.75, 1.75, 1.75]
    # Splash 4.5 / 0 gives 2.25 off the diameter: the infill takes 67% of E·I, as the office.
    assert 1 - combi_section(wall).steel_share == pytest.approx(0.673, abs=0.002)
    assert tube_zones(wall)[0][2].t == pytest.approx(13.5)
    # Walls stored before the land side keep the single loss for the split and one loss all round.
    old = CombiWallInput(
        tube_diameter=1626,
        tube_thickness=18,
        concrete="C40/50",
        corrosion_loss=4.5,
        corrosion_zones=[CorrosionZone(bottom_level=-0.5, outside=4.5)],
    )
    assert 1 - combi_section(old).steel_share == pytest.approx(0.706, abs=0.002)


def test_the_ei_share_is_worked_out_zone_by_zone():
    # Office zones: splash 4.5 / 0 to -0.5, 2.5 / 0 to -14.5, 2.5 / 1.75 to -16.12, 1.75 / 1.75 to -25,
    # then steel only (bottom typed as -50: the last zone runs on to the toe either way).
    from triton.design.combi import share_zones, zone_share
    from triton.design.tube import tube_loads
    from triton.forces import CombiSection
    from triton.materials import concrete

    wall = CombiWallInput(top_level_to_ignore=1.0, tube_diameter=1626, tube_thickness=18, concrete="C40/50")
    wall.corrosion_zones[-1].bottom_level = -50.0
    ecm = concrete("C40/50").ecm * 1e3

    def steel(loss):
        return CombiSection(1.626, 0.018, loss / 1e3, e_concrete=ecm).steel_share

    zones = share_zones(wall)
    filled = [round(s[2].steel_share, 4) for s in zones if s[3] is not None]
    assert filled == [round(steel(x), 4) for x in (2.25, 1.25, 2.125, 1.75)]
    sheets = combi_sheets().elements()["Combi Wall"]
    w = design_combi_wall("Combi Wall", wall, DesignSettings(), sheets)
    assert w["steel_share"] == pytest.approx(steel(2.25), abs=1e-3)  # the splash zone, the least steel
    assert [s["share"] for s in w["steel_shares"]] == pytest.approx(filled, abs=1e-3)
    assert zone_share(w, -5.0) == pytest.approx(steel(1.25), abs=1e-3)
    assert zone_share(w, -40.0) == w["steel_shares"][-1]["share"]
    assert "zone by zone" in w["notes"][0]
    # Each filled level goes to the tube at its own zone's share; below the infill, all of it.
    loads = tube_loads(sheets, lambda z: np.array([zone_share(w, x) for x in z]), -25.0, 1.0)
    for z, loss in ((0.0, 2.25), (-5.0, 1.25), (-16.0, 2.125), (-20.0, 1.75), (-30.0, None)):
        row = loads[(loads["Z"] == z) & (loads["combination"] == loads["combination"].iloc[0])].iloc[0]
        expect = 1.0 if loss is None else steel(loss)
        assert row["N"] == pytest.approx(row["N_total"] * expect, rel=3e-3)  # shares kept to 3 places
    # The infill is designed for its zone's share at the governing level.
    g = w["infill"]["governing"]
    src = next(x for x in LOADS if abs(x[1] - g["z"]) < 1e-6)
    assert g["M_kNm"] == pytest.approx(src[3] * (1 - zone_share(w, g["z"])), rel=1e-3)


def test_tube_forces_are_always_corresponding_values():
    # Ahmed (2026-12-30): N, V and M are corresponding values, never each one's largest from different
    # results. Result 1: large M with small N; result 2: large N with small M.
    import pandas as pd

    from triton.design.tube import check_tube
    from triton.project import CombiWallInput

    rows = [("A", 1, -30.0, -1000.0, 50.0, 6000.0, False), ("A", 2, -31.0, -7000.0, 50.0, 1000.0, False)]
    loads = pd.DataFrame(rows, columns=["combination", "Node", "Z", "N", "V", "M", "filled"]).assign(
        N_total=lambda f: f["N"]
    )
    column = dict(
        top=1.0,
        toe=-35.0,
        filled_from=-25.0,
        infill_diameter=1590.0,
        fck=40.0,
        ecm=35220.0,
        factor=0.7,
        curve="c",
        firm=None,
        column_ei=None,
    )
    corr = check_tube(TUBE, loads, column=column)
    g = corr["governing"]
    assert (g["N_kN"], g["M_kNm"]) in ((-1000, 6000), (-7000, 1000))  # one result's own pair
    one = [check_tube(TUBE, loads.iloc[[i]], column=column)["utilisation"] for i in (0, 1)]
    assert corr["utilisation"] == pytest.approx(max(one), abs=0.002)  # the worst real set governs
    own = check_tube(TUBE, loads, column=column, forces="with_moment")
    assert own["utilisation"] <= corr["utilisation"] + 1e-9
    # Saved walls with the old "largest together" open on corresponding values.
    assert CombiWallInput.model_validate({"tube_forces": "largest_together"}).tube_forces == "corresponding"
