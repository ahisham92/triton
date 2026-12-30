"""Sheet pile wall design to EN 1993-5, as ArcelorMittal Durability 4.2.1 checks it.

Durability takes a few load levels per wall; Triton checks every Plaxis result instead
(every node of every ULS combination below the wall's top level, points inside the combi wall
king piles left out), each with its own concurrent actions:

    M = |M_11| + |N| e          vertical bending, kNm/m (Durability adds N e to M)
    V = |Q_13| (or |Q_23|)      the shear chosen on the element
    N = −N_1                    compression positive (Plaxis gives compression negative)

and with the corrosion loss (front + back) of the zone the point lies in. M_22, the bending along
the wall, has no EN 1993-5 check: the profile has no section depth that way, so Triton sets it
against the bending of the thinner plate itself, t² fy / (4 γM0) per metre of height, and reports
the utilisation beside the result (or counts it, element setting "Bending along the wall").

Plaxis sometimes gives axial forces or shears a sheet pile does not really carry (the plate
smears the wall). For each combination, or all of them, N or V can be left out; the result is
then given twice: with every action (as Plaxis) and with the actions left out (as designed).
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from ..importer import SheetData
from ..materials import SHEET_PILE_GRADES
from ..project import SheetPileInput
from .along import envelope
from .governing import uls_frame
from .sheet_piles import (
    CHECK_TITLES,
    CHECKS,
    SECTION_NAMES,
    UF_CAP,
    Options,
    check,
    normalise,
    reduced,
    section,
    web_angle,
)

ALL = "All combinations"


def loss_at(z: np.ndarray, wall: SheetPileInput) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Front and back loss (mm) and zone number (1-based) at levels ``z``. A zone runs from the one
    above (or the top of the wall) down to its bottom level; points below the last zone take it."""
    zones = wall.corrosion_zones
    if not zones:
        zero = np.zeros(len(z))
        return zero, zero, np.ones(len(z), int)
    bottoms = np.array([zz.bottom_level for zz in zones])
    idx = np.searchsorted(-bottoms, -np.asarray(z, float) - 1e-6, side="left")
    idx = np.minimum(idx, len(zones) - 1)
    front = np.array([zz.front for zz in zones])[idx]
    back = np.array([zz.back for zz in zones])[idx]
    return front, back, idx + 1


def class_floor(class_from: str, sec, flange: float | None) -> int:
    """catalogue: never better than the catalogue's class; flange: from b / tf / ε only; auto:
    flange where the real flange width is known (given, or held for the section), else catalogue."""
    known = flange is not None or sec.b is not None
    use_catalogue = class_from == "catalogue" or (class_from == "auto" and not known)
    return sec.catalogue_class if use_catalogue else 1


def _options(wall: SheetPileInput, fy: float, length: float) -> tuple[Options, str]:
    name = normalise(wall.section_name)
    sec = section(name)
    l_b = wall.buckling_length or round(0.7 * length, 2)
    return (
        Options(
            fy=fy,
            gamma_m0=wall.gamma_m0,
            gamma_m1=wall.gamma_m1,
            buckling_length=max(l_b, 0.1),
            wel_only=wall.use_wel_only,
            class_floor=class_floor(wall.class_from, sec, wall.flange_width),
            head=wall.differential_head,
            welded=wall.welded_interlocks,
            flange=wall.flange_width,
            angle=wall.web_angle,
            kind=sec.kind,
            beta_b=wall.beta_b if sec.kind == "U" else 1.0,
            beta_d=wall.beta_d if sec.kind == "U" else 1.0,
        ),
        name,
    )


# With local 2 vertical, the vertical actions are the 2-direction ones: read them under the 1 names.
SWAP = {"M_11": "M_22", "M_22": "M_11", "N_1": "N_2", "N_2": "N_1", "Q_13": "Q_23", "Q_23": "Q_13"}


def moment_slope(f: pd.DataFrame) -> np.ndarray:
    """|dM_11/dz| at each row, down its line of nodes (same combination and plan position): the shear
    the vertical bending needs. Rows at the same node and level are averaged first. A node alone on its
    line takes the slope of the nearest node that has one (same combination), never zero."""
    out = np.full(len(f), np.nan)
    key = [f["combination"].astype(str), f["X"].round(2), f["Y"].round(2)]
    for _, g in f.groupby(key, sort=False):
        z = g["Z"].round(3)
        line = g.groupby(z)["M_11"].mean().sort_index()
        if len(line) < 2:
            continue
        slope = pd.Series(np.abs(np.gradient(line.to_numpy(float), line.index.to_numpy(float))), line.index)
        out[f.index.get_indexer(g.index)] = slope.reindex(z).to_numpy(float)
    lone = np.isnan(out)
    if lone.any():
        xyz = f[["X", "Y", "Z"]].to_numpy(float)
        combo = f["combination"].astype(str).to_numpy()
        for i in np.flatnonzero(lone):
            near = ~lone & (combo == combo[i])
            if near.any():
                j = np.flatnonzero(near)[int(np.argmin(np.linalg.norm(xyz[near] - xyz[i], axis=1)))]
                out[i] = out[j]
    return np.nan_to_num(out)


def _frame(
    sheets: dict[str, SheetData], wall: SheetPileInput, king_piles, vertical: str = "1"
) -> pd.DataFrame:
    f = uls_frame(sheets)
    if vertical == "2":
        f = f.rename(columns=SWAP)
    if f.empty or "M_11" not in f.columns:
        return pd.DataFrame()
    for x, y, r in king_piles:
        f = f[np.hypot(f["X"] - x, f["Y"] - y) >= r - 1e-6]
    if wall.shear == "slope":
        f = f.dropna(subset=["Z", "M_11"]).reset_index(drop=True)
        f = f.assign(slope=moment_slope(f))
    keep = ["combination", "Node", "X", "Y", "Z", "M_11", "M_22", "N_1", wall.shear]
    f = f[[c for c in dict.fromkeys(keep) if c in f.columns]].copy()
    for c in ("N_1", "M_22", wall.shear):
        if c not in f.columns:
            f[c] = 0.0
    f = f.dropna(subset=["Z", "M_11"])
    # A node shared by neighbouring plates has one result per plate: keep each (only exact repeats go).
    return f.drop_duplicates()


def _ignored(wall: SheetPileInput, combos: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    n = np.zeros(len(combos), bool)
    q = np.zeros(len(combos), bool)
    for rule in wall.ignore:
        hit = (
            np.ones(len(combos), bool)
            if rule.combination in ("", ALL)
            else (combos == rule.combination).to_numpy()
        )
        n |= hit & rule.ignore_n
        q |= hit & rule.ignore_q
    return n, q


def _row(f: pd.DataFrame, i: int, res: dict[str, np.ndarray], M, V, N, loss, zone) -> dict[str, Any]:
    r = f.iloc[i]
    checks = {k: (None if np.isnan(res[k][i]) else round(float(res[k][i]), 3)) for k in CHECKS}
    return {
        "z": round(float(r["Z"]), 2),
        "node": int(r["Node"]) if "Node" in f.columns and pd.notna(r["Node"]) else None,
        "combination": str(r["combination"]),
        "zone": int(zone[i]),
        "M": round(float(M[i]), 1),
        "V": round(float(V[i]), 1),
        "N": round(float(N[i]), 1),
        "loss": round(float(loss[i]), 2),
        "uf": round(float(res["uf"][i]), 3),
        "governs": CHECKS[int(res["governs"][i])],
        "checks": checks,
        "values": {
            k: (None if np.isnan(v := float(res[k][i])) else round(v, 3 if k in ("chi", "rho_p") else 1))
            for k in (
                "class",
                "fy_used",
                "rho_p",
                "W",
                "Mc",
                "Mv",
                "Vpl",
                "Vb",
                "c_tw_eps",
                "Npl",
                "Ncr",
                "chi",
                "Mn",
                "slender",
                "tf",
                "tw",
                "h",
                "area",
                "inertia",
                "wel",
                "wpl",
                "av",
            )
        },
    }


def _pass(f, M, V, N, loss, zone, name, opts) -> dict[str, Any]:
    res = check(name, opts, M, V, N, loss)
    uf = res["uf"]
    i = int(np.argmax(uf))
    per_zone = []
    for k in sorted(set(zone.tolist())):
        idx = np.flatnonzero(zone == k)
        j = int(idx[np.argmax(uf[idx])])
        per_zone.append(_row(f, j, res, M, V, N, loss, zone))
    per_check = {}
    for c in CHECKS:
        vals = np.nan_to_num(res[c], nan=-1.0)
        j = int(np.argmax(vals))
        per_check[c] = _row(f, j, res, M, V, N, loss, zone) if vals[j] >= 0 else None
    # Utilisation profile down the wall: the largest Uf at each level (to 0.1 m).
    lv = np.round(f["Z"].to_numpy(float), 1)
    prof = pd.DataFrame({"z": lv, "uf": uf}).groupby("z")["uf"].max().sort_index(ascending=False)
    return {
        "uf": round(float(uf[i]), 3),
        "ok": bool(uf[i] <= 1.0 + 1e-9),
        "governing": _row(f, i, res, M, V, N, loss, zone),
        "zones": per_zone,
        "checks": per_check,
        "profile": [[float(z), round(float(u), 3)] for z, u in prof.items()],
        "_uf": uf,
        "_gov": res["governs"],
        "_z": f["Z"].to_numpy(float),
    }


def along_wall(f: pd.DataFrame, sec, loss: np.ndarray, fy: float, gamma_m0: float) -> dict[str, Any] | None:
    """Bending along the wall (M_22) against the bending of the thinner plate of the profile,
    M_Rd = t² fy / (4 γM0) per metre of height, t the plate thickness less the loss at that level."""
    m22 = np.abs(f["M_22"].to_numpy(float))
    if not np.isfinite(m22).any() or np.nanmax(m22) <= 0:
        return None
    t = np.maximum(min(sec.tf, sec.tw) - loss, 0.1)
    mrd = t**2 * fy / (4 * gamma_m0) / 1000  # kNm/m
    uf = np.minimum(np.nan_to_num(m22 / mrd), UF_CAP)
    i = int(np.argmax(uf))
    m11 = np.abs(f["M_11"].to_numpy(float))
    return {
        "uf": round(float(uf[i]), 3),
        "ok": bool(uf[i] <= 1.0 + 1e-9),
        "M": round(float(m22[i]), 1),
        "MRd": round(float(mrd[i]), 1),
        "t": round(float(t[i]), 2),
        "z": round(float(f["Z"].iloc[i]), 2),
        "combination": str(f["combination"].iloc[i]),
        "share": round(float(np.nanmax(m22) / max(float(np.nanmax(m11)), 1e-9)), 2),
    }


def summary_table(
    f, M, V, N, loss, opts: Options, class_from: str = "auto", u_beta: tuple[float, float] = (0.8, 0.55)
) -> list[dict[str, Any]]:
    """Durability's Uf summary: the wall's largest Uf for every AZ, AU and PU section and grade, with the
    actions as designed and the element's corrosion, settings and buckling length (``u_beta``: βB, βD of
    the U-piles)."""
    rows = []
    for name in SECTION_NAMES:
        s = section(name)
        cells = {}
        for grade, fy in SHEET_PILE_GRADES.items():
            bb, bd = u_beta if s.kind == "U" else (1.0, 1.0)
            o = Options(
                **{
                    **opts.__dict__,
                    **{"fy": fy, "flange": None, "angle": None, "kind": s.kind, "beta_b": bb, "beta_d": bd},
                }
            )
            o.class_floor = class_floor(class_from, s, None)
            if np.any(loss >= min(s.tf, s.tw)):
                cells[grade] = None
                continue
            cells[grade] = round(float(check(name, o, M, V, N, loss)["uf"].max()), 2)
        rows.append({"section": name, "mass": s.mass, "uf": cells})
    return rows


def design_spw(
    name: str,
    wall: SheetPileInput,
    fy: float,
    sheets: dict[str, SheetData],
    king_piles: list[tuple[float, float, float]] = (),
    uf_summary: bool = True,
    vertical: str = "1",
) -> dict[str, Any] | None:
    """``vertical``: the plates' local axis that is vertical ("1" or "2", see SheetPileInput)."""
    f = _frame(sheets, wall, king_piles, vertical)
    if f.empty:
        return None
    z = f["Z"].to_numpy(float)
    top = wall.top_level if wall.top_level is not None else float(z.max())
    firm = wall.firm_soil_level if wall.firm_soil_level is not None else float(z.min())
    length = max(top - firm, 0.1)
    opts, sec_name = _options(wall, fy, length)
    sec = section(sec_name)
    front, back, zone = loss_at(z, wall)
    loss = front + back
    notes: list[str] = []
    too_much = loss >= min(sec.tf, sec.tw)
    if too_much.any():
        worst = float(loss.max())
        return {
            "error": f"The corrosion loss ({worst:g} mm, front + back) eats the whole {sec_name} "
            f"({sec.tf:g} mm flange, {sec.tw:g} mm web). Choose a thicker section or check the zones."
        }
    e = wall.eccentricity / 1000
    m11 = f["M_11"].to_numpy(float)
    n1 = f["N_1"].to_numpy(float)
    q = f[wall.shear].to_numpy(float)
    N_all = -n1  # compression positive
    M_all = np.abs(m11) + np.abs(N_all) * e
    V_all = np.abs(q)
    ign_n, ign_q = _ignored(wall, f["combination"])
    N_des = np.where(ign_n, 0.0, N_all)
    M_des = np.abs(m11) + np.abs(N_des) * e
    V_des = np.where(ign_q, 0.0, V_all)
    as_plaxis = _pass(f, M_all, V_all, N_all, loss, zone, sec_name, opts)
    adjusted = ign_n.any() or ign_q.any()
    designed = _pass(f, M_des, V_des, N_des, loss, zone, sec_name, opts) if adjusted else as_plaxis
    uf_p, uf_d = as_plaxis.pop("_uf"), designed.pop("_uf", None)
    gov_d = (designed if uf_d is not None else as_plaxis).pop("_gov")
    zs = (designed if uf_d is not None else as_plaxis).pop("_z")
    for x in (as_plaxis, designed):
        x.pop("_gov", None)
        x.pop("_z", None)
    # Plaxis's axial force is a design choice: the result always gives the wall without it as well.
    without_n = None
    if (N_des != 0).any():
        w = _pass(f, np.abs(m11), V_des, np.zeros(len(f)), loss, zone, sec_name, opts)
        without_n = {k: w[k] for k in ("uf", "ok", "governing")}
    along = along_wall(f, sec, loss, fy, wall.gamma_m0)
    if along and along["share"] >= 0.2:
        notes.append(
            f"Plaxis gives the wall a bending along its length up to {along['M']:g} kNm/m, "
            f"{along['share']:.0%} of its largest vertical bending. A sheet pile wall resists it only by "
            f"the bending of its plates ({along['MRd']:g} kNm/m here): the Plaxis plate was probably given "
            "the same stiffness both ways. Sheet pile plates are normally given a far smaller EI and EA "
            "along the wall; with that, this moment and N_2 would mostly go."
        )
    if vertical == "2":
        notes.append(
            "Local 2 of the plates is vertical (element setting), so M_22, N_2 and Q_23 are read as the "
            "sheet pile's bending, axial force and shear."
        )
    if wall.shear == "slope":
        notes.append(
            "Shear from the slope of the moment, V = dM/dz down each line of nodes, not Plaxis's plate shear."
        )
    if not wall.buckling_length and (N_des > 0).any():
        where = (
            f"the firm soil level {firm:g} m"
            if wall.firm_soil_level is not None
            else f"the toe {firm:g} m (firm soil level not given)"
        )
        notes.append(
            f"Buckling length assumed: 0.7 L as the office's combi sheet, L from the top {top:g} m to "
            f"{where}: l = 0.7 × {length:.2f} = {opts.buckling_length:g} m. It only matters where N is "
            "checked; give it, or the firm soil level, on the element (EN 1993-5 Figure 5.8)."
        )
    below = (
        z < wall.corrosion_zones[-1].bottom_level - 1e-6 if wall.corrosion_zones else np.zeros(len(z), bool)
    )
    if below.any():
        notes.append(
            f"{int(below.sum())} results lie below the last corrosion zone "
            f"({wall.corrosion_zones[-1].bottom_level:g} m); they take its losses."
        )
    if (N_all < 0).any():
        notes.append(
            "Where N_1 is tension, the sheet pile is checked for N with bending (EN 1993-5 5.2.3 (9)) "
            "and not for buckling."
        )
    base = reduced(sec_name, 0.0, wall.flange_width, wall.web_angle)
    bf = float(base["b"])
    rules = [
        {
            "combination": r.combination or ALL,
            "ignore_n": r.ignore_n,
            "ignore_q": r.ignore_q,
            "rows": int(
                (
                    np.ones(len(f), bool)
                    if r.combination in ("", ALL)
                    else (f["combination"] == r.combination).to_numpy()
                ).sum()
            ),
        }
        for r in wall.ignore
        if r.ignore_n or r.ignore_q
    ]
    combos = sorted(f["combination"].astype(str).unique())
    by_combo = []
    for c in combos:
        m = (f["combination"] == c).to_numpy()
        u = uf_d if uf_d is not None else uf_p
        j = np.flatnonzero(m)[int(np.argmax(u[m]))]
        by_combo.append(
            {
                "combination": c,
                "uf_plaxis": round(float(uf_p[m].max()), 3),
                "uf": round(float((uf_d if uf_d is not None else uf_p)[m].max()), 3),
                "ignore_n": bool(ign_n[m].any()),
                "ignore_q": bool(ign_q[m].any()),
                "max_N": round(float(N_all[m].max()), 1),
                "max_V": round(float(V_all[m].max()), 1),
                "max_M": round(float(np.abs(m11[m]).max()), 1),
                "governs": CHECKS[int(gov_d[j])],
                "z": round(float(zs[j]), 2),
            }
        )
    out = {
        "section": sec_name,
        "steel": {"fy": fy},
        "properties": {
            "width": sec.width,
            "h": sec.h,
            "tf": sec.tf,
            "tw": sec.tw,
            "area": sec.area,
            "inertia": sec.inertia,
            "wel": sec.wel,
            "wpl": sec.wpl,
            "mass": sec.mass,
            "catalogue_class": sec.catalogue_class,
            "flange": round(bf, 1),
            "flange_given": wall.flange_width is not None,
            "flange_known": wall.flange_width is None and sec.b is not None,
            "angle": round(wall.web_angle or web_angle(sec_name, wall.flange_width), 1),
            "angle_given": wall.web_angle is not None,
            "c": round(float(base["c"]), 1),
            "av": round(float(base["av"]), 1),
        },
        "settings": {
            "gamma_m0": opts.gamma_m0,
            "gamma_m1": opts.gamma_m1,
            "buckling_length": opts.buckling_length,
            "buckling_length_given": bool(wall.buckling_length),
            "buckling_from": [round(top, 2), round(firm, 2), wall.firm_soil_level is not None],
            "eccentricity_mm": wall.eccentricity,
            "wel_only": opts.wel_only,
            "class_from": wall.class_from,
            "head": opts.head,
            "welded": opts.welded,
            "shear": wall.shear,
            "vertical_axis": vertical,
            "along_wall": wall.along_wall,
        },
        "zones": [
            {
                "zone": k,
                "bottom": zz.bottom_level,
                "front": zz.front,
                "back": zz.back,
                "total": zz.front + zz.back,
            }
            for k, zz in enumerate(wall.corrosion_zones, 1)
        ],
        "top": round(float(z.max()), 2),
        "toe": round(float(z.min()), 2),
        "points": int(len(f)),
        "left_out_king_piles": len(king_piles),
        "ignored": rules,
        "adjusted": bool(adjusted),
        "as_plaxis": as_plaxis,
        "designed": designed,
        "without_n": without_n,
        "along": along,
        "uf": designed["uf"],
        "ok": designed["ok"],
        "by_combination": by_combo,
        "check_titles": CHECK_TITLES,
        # The actions as designed (those left out are 0) down the wall, N compression +.
        "actions": envelope(
            f.assign(N=N_des, V=np.where(ign_q, 0.0, q)), "Z", 0.5, {"N": "N", "M": "M_11", "V": "V"}
        ),
        "notes": notes,
    }
    if along and wall.along_wall == "counted" and along["uf"] > out["uf"]:
        out["uf"], out["ok"] = along["uf"], along["ok"]
        out["governed_by_along"] = True
    if uf_summary:
        out["uf_summary"] = {
            "grades": list(SHEET_PILE_GRADES),
            "rows": summary_table(
                f, M_des, V_des, N_des, loss, opts, wall.class_from, (wall.beta_b, wall.beta_d)
            ),
        }
    return out


def fmt_uf(u: float | None) -> str:
    if u is None or (isinstance(u, float) and math.isnan(u)):
        return "–"
    return "> 10, unsafe by far" if u > 10 else f"{u:.2f}"
