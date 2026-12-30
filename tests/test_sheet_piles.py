"""Sheet pile wall design (EN 1993-5, as ArcelorMittal Durability 4.2.1)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from triton.design.sheet_piles import (
    CHECKS,
    SECTIONS,
    Options,
    evaluate,
    idealised,
    normalise,
    reduced,
    rho_p,
)
from triton.design.spw_design import design_spw, loss_at
from triton.importer import SheetData
from triton.project import SheetPileInput, SheetPileZone


def _props(tf, tw, h, area, inertia, wel, wpl, b, alpha, c, av):
    a = np.array
    return {
        "tf": a(tf), "tw": a(tw), "h": a(h), "area": a(area), "inertia": a(inertia), "wel": a(wel),
        "wpl": a(wpl), "b": b, "alpha": alpha, "c": c, "av": a(av),
    }  # fmt: skip


# Durability Part C, example 1.3: AU 25 S 320 GP head wall after 2.35 mm, NAD UK factors, l = 8 m.
AU25 = _props(12.15, 7.85, 447.6, 156.0, 47020, 2095, 2400, 406, 59.6, 252.5, 45.6)
AU25_OPTS = Options(fy=320, gamma_m0=1.0, gamma_m1=1.0, buckling_length=8, kind="U", beta_b=0.8, beta_d=0.55)


def test_durability_au25_head_wall():
    levels = [(-191, 317, 68, 38), (389, -9, 140, 41)]  # z = -0.75 and -4.40 m
    M = [abs(m) + n * e / 1000 for m, _, n, e in levels]
    r = evaluate(AU25, 750, AU25_OPTS, M, [v for _, v, _, _ in levels], [n for _, _, n, _ in levels])
    assert r["class"].tolist() == [3, 3]
    assert r["Mc"][0] == pytest.approx(536, abs=1)
    assert r["Vpl"][0] == pytest.approx(842, abs=1)
    assert r["Npl"][0] == pytest.approx(4992, abs=1)
    assert r["Ncr"][0] == pytest.approx(8375, abs=1)
    assert r["c_tw_eps"][0] == pytest.approx(37.5, abs=0.1)
    assert np.isnan(r["web_buckling"]).all()  # 37.5 ≤ 72: not needed
    # Durability: Uf 0.38 and 0.74.
    assert np.round(r["uf"], 2).tolist() == [0.38, 0.74]


def test_durability_au14_anchor_wall_class_4():
    # AU 14 S 460 AP after 1.2 mm: class 4, taken as class 3 with fy,red = 235 (k + 0.5)² tf² / b²:
    # Durability shows 416.3 MPa.
    p = _props(8.8, 7.1, 406.8, 117.3, 25260, 1240, 1240, 327.2, 47.8, 268.6, 37.7)
    o = Options(fy=460, gamma_m0=1.0, gamma_m1=1.0, buckling_length=7, kind="U", beta_b=0.8, beta_d=0.55)
    r = evaluate(p, 750, o, [362], [275], [125])
    assert r["class"][0] == 4
    assert r["fy_used"][0] == pytest.approx(416.3, abs=0.3)
    assert r["Ncr"][0] == pytest.approx(5877, rel=0.002)
    assert r["uf"][0] == pytest.approx(0.88, abs=0.02)


def test_catalogue_and_idealised_section():
    assert normalise("az14-770") == "AZ 14-770"
    assert normalise("") == "AZ 14-770"
    for name, s in SECTIONS.items():
        p = reduced(name, 0.0)
        assert float(p["area"]) == pytest.approx(s.area)
        assert float(p["inertia"]) == pytest.approx(s.inertia)
        assert float(p["wel"]) == pytest.approx(s.wel)
        assert float(p["wpl"]) == pytest.approx(s.wpl)
        # The idealised double pile fitted to A and I lands close to the catalogue Wpl and Wel.
        from triton.design.sheet_piles import _thin

        bf, ai, lever = idealised(name)
        t = _thin(s, bf, ai, 0.0, lever)
        assert float(t["wpl"]) == pytest.approx(s.wpl, rel=0.025), name
        assert float(t["inertia"]) * 0.1 / (s.h / 2) * 10 == pytest.approx(s.wel, rel=0.01), name


def test_corrosion_takes_thickness_off_every_plate():
    p = reduced("AZ 14-770", np.array([0.0, 2.35]))
    assert p["tf"].tolist() == [9.5, 7.15]
    assert p["h"].tolist() == [345.0, 342.65]
    assert p["av"][0] == pytest.approx((345 - 9.5) * 9.5 / 770 * 10)


# The office's issued Durability 4.2.1 run: AZ 14-770 S355GP, γM0 1.0, γM1 1.1, M 75 kNm/m and
# N 0 at every level; level, loss (front + back), V.
OFFICE = [
    (3.5, 0.0, 0.0),
    (-0.5, 4.5, 114.0),
    (-14.5, 2.5, 151.0),
    (-16.12, 4.25, 117.0),
    (-19.0, 3.5, 161.0),
]


def test_durability_reduced_az14_770():
    p = reduced("AZ 14-770", np.array([2.5, 3.5, 4.25, 4.5]))
    assert p["b"] == 351.0 and p["alpha"] == pytest.approx(39.5) and p["c"] == pytest.approx(527.5, abs=0.1)
    # Durability's Sheet pile tab: A, I, Wel of the reduced sections.
    assert p["area"] == pytest.approx([101.8, 90.0, 81.2, 78.2], rel=0.005)
    assert p["inertia"] == pytest.approx([18310, 16330, 14860, 14380], rel=0.005)
    assert p["wel"] == pytest.approx([1065, 950, 865, 835], rel=0.005)


@pytest.mark.parametrize("given", [True, False])
def test_durability_office_run(given):
    loss = np.array([x[1] for x in OFFICE])
    V = [x[2] for x in OFFICE]
    M = [0.0, 75, 75, 75, 75]
    o = Options(fy=355, gamma_m0=1.0, gamma_m1=1.1, buckling_length=10)
    if given:  # Durability's own reduced properties
        red = {"area": [131.6, 78.2, 101.8, 81.2, 90.0], "inertia": [23300, 14380, 18310, 14860, 16330]}
        red["wel"] = [1355 * i / 23300 for i in red["inertia"]]
        h, tf = 345 - loss, 9.5 - loss
        p = _props(
            tf, tf, h, red["area"], red["inertia"], red["wel"], 1611, 351, 39.5, 527.5, (h - tf) * tf / 77
        )
        r = evaluate(p, 770, o, M, V, [0.0] * 5)
    else:  # Triton's idealised section
        r = evaluate(reduced("AZ 14-770", loss), 770, o, M, V, [0.0] * 5)
    assert r["class"].tolist()[1:] == [4, 3, 4, 4]
    assert r["fy_used"][1:] == pytest.approx([210.8, 355, 232.4, 303.6], abs=0.15)
    assert r["Mc"][1:] == pytest.approx([176, 378, 201, 288], abs=1.0)
    assert r["Vpl"][1:] == pytest.approx([265, 625, 307, 458], abs=0.6)
    assert r["c_tw_eps"][1:] == pytest.approx([99.9, 92.6, 99.9, 99.9], abs=0.1)
    assert r["Vb"][1:] == pytest.approx([191, 485, 221, 329], abs=0.6)
    assert np.round(r["uf"], 2).tolist() == [0.0, 0.60, 0.31, 0.53, 0.49]
    assert [CHECKS[g] for g in r["governs"][1:]] == ["web_buckling"] * 4


def test_rho_p():
    assert rho_p(4.0, 45) == 1.0
    assert rho_p(10.0, 40) == 0.95
    assert rho_p(20.0, 50) == 0.60
    assert rho_p(12.5, 35) == pytest.approx(0.95)


def _sheets(n=-400.0, v=150.0, m=120.0):
    rows = []
    for combo, k in (("PT-B-Apron", 1.0), ("PT-C-Apron", 1.2)):
        z = np.linspace(2.0, -19.0, 43)
        f = pd.DataFrame(
            {
                "Node": np.arange(len(z)),
                "X": 0.0,
                "Y": np.where(np.arange(len(z)) % 2, 1.0, 5.0),
                "Z": z,
                "N_1": n * k,
                "M_11": m * k * np.sin(np.linspace(0, 3, len(z))),
                "M_22": 5.0,
                "Q_13": v * k,
                "Q_23": 1.0,
            }
        )
        rows.append((combo, SheetData(f"SPW-{combo}", None, f)))
    return dict(rows)


def test_zones_top_down():
    wall = SheetPileInput(
        corrosion_zones=[
            SheetPileZone(bottom_level=0, front=2, back=0),
            SheetPileZone(bottom_level=-10, front=1, back=1),
        ]
    )
    front, back, zone = loss_at(np.array([3.0, 0.0, -0.1, -10.0, -12.0]), wall)
    assert zone.tolist() == [1, 1, 2, 2, 2]
    assert (front + back).tolist() == [2, 2, 2, 2, 2]


def test_design_with_n_left_out_shows_both():
    wall = SheetPileInput(buckling_length=12.0)
    d = design_spw("SPW", wall, 355.0, _sheets(n=-900.0))
    assert d["section"] == "AZ 14-770" and not d["adjusted"]
    assert d["designed"]["governing"]["governs"] in ("buckling", "bending_axial")
    wall = SheetPileInput(
        buckling_length=12.0, ignore=[{"combination": "All combinations", "ignore_n": True}]
    )
    d2 = design_spw("SPW", wall, 355.0, _sheets(n=-900.0))
    assert d2["adjusted"]
    assert d2["as_plaxis"]["uf"] == pytest.approx(d["uf"])  # the check with every action is kept
    assert d2["uf"] < d["uf"]
    assert d2["designed"]["governing"]["N"] == 0
    assert [c["ignore_n"] for c in d2["by_combination"]] == [True, True]
    # One combination only.
    wall = SheetPileInput(buckling_length=12.0, ignore=[{"combination": "PT-C-Apron", "ignore_n": True}])
    d3 = design_spw("SPW", wall, 355.0, _sheets(n=-900.0))
    assert {c["combination"]: c["ignore_n"] for c in d3["by_combination"]} == {
        "PT-B-Apron": False,
        "PT-C-Apron": True,
    }
    assert d3["designed"]["governing"]["combination"] == "PT-B-Apron"


def test_king_piles_left_out_and_summary():
    d = design_spw("SPW", SheetPileInput(buckling_length=10), 355.0, _sheets(), king_piles=[(0.0, 5.0, 0.8)])
    assert d["points"] == 2 * 21  # every other node sits in a king pile
    grades = d["uf_summary"]["grades"]
    assert "S460AP" in grades
    row = next(r for r in d["uf_summary"]["rows"] if r["section"] == "AZ 14-770")
    assert row["uf"]["S355GP"] == pytest.approx(d["uf"], abs=0.006)


def test_corrosion_through_the_section_is_an_error():
    wall = SheetPileInput(
        section_name="AZ 12-770", corrosion_zones=[SheetPileZone(bottom_level=-30, front=5, back=4)]
    )
    assert "eats the whole" in design_spw("SPW", wall, 355.0, _sheets())["error"]


def test_saved_walls_still_open():
    old = {"kind": "sheet_pile_wall", "section_name": "AZ 26-700", "section_class": 2, "area": 187.0}
    w = SheetPileInput.model_validate(old)
    assert w.section_name == "AZ 26-700" and w.class_from == "auto"
    assert SheetPileInput.model_validate({"section_name": "GU 16N"}).section_name == "AZ 14-770"
    assert SheetPileInput.model_validate({"section_name": "PU 22"}).section_name == "PU 22"


def test_shear_beyond_vpl_is_not_astronomical():
    # V above Vpl,Rd once gave M / 1e-9 (Uf ~5e10). With a moment acting there is no moment
    # resistance left, so bending with shear reads "unsafe by far" (UF_CAP), never a huge number.
    r = evaluate(
        reduced("AZ 14-770", np.array([4.25, 4.25])),
        770,
        Options(buckling_length=12.3),
        [77.5, 5],
        [751.6, 20],
        [156.7, 0],
    )
    assert r["bending_shear"][0] == 99
    assert r["uf"][0] == 99
    assert CHECKS[r["governs"][0]] == "bending_shear"
    # With no moment, shear alone stays V / Vpl,Rd.
    r0 = evaluate(
        reduced("AZ 14-770", np.array([4.25, 4.25])),
        770,
        Options(buckling_length=12.3),
        [0.0, 5],
        [751.6, 20],
        [0.0, 0],
    )
    assert r0["bending_shear"][0] == pytest.approx(751.6 / r0["Vpl"][0], rel=1e-6)
    assert np.all(np.nan_to_num(np.vstack([r[c] for c in CHECKS])) <= 99)


def test_both_results_with_and_without_plaxis_n():
    # Plaxis N is the designer's choice: the result always carries the wall without it too.
    d = design_spw("SPW", SheetPileInput(buckling_length=12.0), 355.0, _sheets(n=-900.0))
    wn = d["without_n"]
    assert wn["governing"]["N"] == 0 and wn["uf"] < d["uf"]
    left_out = SheetPileInput(
        buckling_length=12.0, ignore=[{"combination": "All combinations", "ignore_n": True}]
    )
    assert design_spw("SPW", left_out, 355.0, _sheets(n=-900.0))["without_n"] is None  # N already left out


def test_local_2_vertical_reads_the_2_direction_actions():
    def swapped(sheets):
        out = {}
        for c, s in sheets.items():
            f = s.frame.rename(
                columns={"M_11": "M_22", "M_22": "M_11", "N_1": "N_2", "Q_13": "Q_23", "Q_23": "Q_13"}
            )
            out[c] = SheetData(s.name, None, f.assign(N_1=0.0))
        return out

    a = design_spw("SPW", SheetPileInput(buckling_length=12.0), 355.0, _sheets(n=-900.0))
    b = design_spw(
        "SPW",
        SheetPileInput(buckling_length=12.0, vertical_axis="2"),
        355.0,
        swapped(_sheets(n=-900.0)),
        vertical="2",
    )
    assert b["uf"] == pytest.approx(a["uf"]) and b["settings"]["vertical_axis"] == "2"
    assert any("Local 2" in n for n in b["notes"])


def test_shear_from_the_moment_slope():
    from triton.design.spw_design import moment_slope

    z = np.linspace(0.0, -10.0, 11)
    f = pd.DataFrame({"combination": "A", "X": 0.0, "Y": 0.0, "Z": z, "M_11": 30.0 * z})
    assert moment_slope(f) == pytest.approx(np.full(11, 30.0))
    # Plaxis's plate shear ten times the slope: with the slope the shear is what the bending needs.
    sheets = _sheets(v=900.0)
    q = design_spw("SPW", SheetPileInput(buckling_length=12.0), 355.0, sheets)
    s = design_spw("SPW", SheetPileInput(buckling_length=12.0, shear="slope"), 355.0, sheets)
    assert q["designed"]["governing"]["V"] >= 900
    assert s["designed"]["governing"]["V"] < 30 and s["uf"] < q["uf"]


def test_bending_along_the_wall_shown_or_counted():
    sheets = {c: SheetData(sh.name, None, sh.frame.assign(M_22=30.0)) for c, sh in _sheets(n=0.0).items()}
    shown = design_spw("SPW", SheetPileInput(), 355.0, sheets, uf_summary=False)
    a = shown["along"]
    # AZ 14-770 at 9.5 mm less the zone's loss: t² fy / 4 per metre of height
    assert a["MRd"] == pytest.approx(a["t"] ** 2 * 355 / 4 / 1000, abs=0.1) and a["uf"] > 1
    assert shown["uf"] < a["uf"] and any("along its length" in n for n in shown["notes"])
    counted = design_spw("SPW", SheetPileInput(along_wall="counted"), 355.0, sheets, uf_summary=False)
    assert counted["uf"] == a["uf"] and counted["governed_by_along"]


def test_au_and_pu_sections_from_the_catalogue():
    au14, pu22 = SECTIONS["AU 14"], SECTIONS["PU 22"]
    assert au14.kind == "U" and (au14.width, au14.h, au14.tf, au14.tw) == (750, 408, 10.0, 8.3)
    assert (au14.area, au14.inertia, au14.wel, au14.wpl, au14.catalogue_class) == (132, 28680, 1405, 1663, 3)
    assert pu22.kind == "U" and pu22.wpl == 2580 and normalise("pu22") == "PU 22"
    # The idealised U (interlocks on the centre line) lands within about 1° of the catalogue drawings.
    assert reduced("AU 20", 0.0)["alpha"] == pytest.approx(54.7, abs=1.0)
    assert reduced("PU 28", 0.0)["alpha"] == pytest.approx(68.0, abs=1.0)


def test_corroded_au25_close_to_durability():
    # Durability Part C example 1.3: AU 25 after 2.35 mm: A 156.0, I 47,020, Wel 2,095, Wpl 2,400,
    # c 252.5 (half the web, to the interlock on the centre line), Av 45.6.
    p = reduced("AU 25", 2.35)
    assert float(p["area"]) == pytest.approx(156.0, rel=0.005)
    assert float(p["inertia"]) == pytest.approx(47020, rel=0.02)
    assert float(p["wel"]) == pytest.approx(2095, rel=0.02)
    assert float(p["wpl"]) == pytest.approx(2400, rel=0.025)
    assert p["c"] == pytest.approx(252.5, abs=0.5) and float(p["av"]) == pytest.approx(45.6, abs=0.1)


def test_a_u_pile_wall_takes_its_beta_factors():
    a = design_spw("SPW", SheetPileInput(section_name="AU 25"), 355.0, _sheets(), uf_summary=False)
    b = design_spw("SPW", SheetPileInput(section_name="AU 25", beta_b=1.0, beta_d=1.0), 355.0, _sheets(),
                   uf_summary=False)  # fmt: skip
    assert "error" not in a and a["uf"] > b["uf"]
    # AZ walls ignore them.
    z1 = design_spw("SPW", SheetPileInput(), 355.0, _sheets(), uf_summary=False)
    z2 = design_spw("SPW", SheetPileInput(beta_b=0.5), 355.0, _sheets(), uf_summary=False)
    assert z1["uf"] == z2["uf"]


def test_a_node_shared_by_two_plates_keeps_each_plates_result():
    # Plaxis gives a node between two plates once per plate, with each plate's own values: the second
    # plate's larger moment must not be dropped as a repeat.
    base = _sheets(n=0.0)
    sheets = {}
    for c, sh in base.items():
        f = sh.frame
        twin = f.iloc[[20]].assign(M_11=f["M_11"].abs().max() * 3)
        sheets[c] = SheetData(sh.name, None, pd.concat([f, twin], ignore_index=True))
    one = design_spw("SPW", SheetPileInput(), 355.0, base, uf_summary=False)
    two = design_spw("SPW", SheetPileInput(), 355.0, sheets, uf_summary=False)
    assert two["uf"] > one["uf"] * 1.15


def test_bending_with_n_is_continuous_at_k1_for_z_piles():
    # EN 1993-5 5.2.3 (11): class 1 and 2 Z-piles MN,Rd = 1.11 Mc,Rd (1 - NEd / Npl,Rd), so just over
    # k1 = 0.10 the resistance is still about Mc,Rd.
    p = reduced("AZ 26-700", 0.0)
    o = Options(fy=355, buckling_length=0.1)
    r0 = evaluate(p, 700, o, [800.0], [0.0], [0.0])
    npl = float(r0["Npl"][0])
    r = evaluate(p, 700, o, [800.0], [0.0], [0.101 * npl])
    assert r["class"][0] <= 2
    assert r["bending_axial"][0] == pytest.approx(r0["bending"][0], rel=0.003)


def test_a_lone_node_takes_its_neighbours_moment_slope():
    from triton.design.spw_design import moment_slope

    f = pd.DataFrame(
        {
            "combination": "C",
            "X": [0.0, 0.0, 0.0, 0.3],
            "Y": 0.0,
            "Z": [0.0, -1.0, -2.0, -1.0],
            "M_11": [0.0, 50.0, 100.0, 70.0],
        }
    )
    assert moment_slope(f).tolist() == [50.0, 50.0, 50.0, 50.0]
