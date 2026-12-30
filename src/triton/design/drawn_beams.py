"""A beam's bars and links entered as drawn, checked length by length.

Each length of the beam the drawing details separately is checked on its own stations with its own bars
(``beams.design_beam`` with nothing to choose). The beam's result is the length that governs, with every
length listed, and the findings of all of them.
"""

from __future__ import annotations

import math
from typing import Any

from ..drawn_inputs import DrawnBeam, DrawnBeamZone, DrawnLayer
from ..materials import concrete
from ..project import BeamInput, DesignSettings, with_project_grades
from . import drawn as dr
from .beams import Geometry, as_min_beam, design_beam, layout

TORSION_BAR_GAP = 350.0  # mm, 9.2.3(4)
FACE_NAMES = {"top": "Top bars", "bottom": "Bottom bars", "side": "Side bars"}


def check_beam(
    drawn: DrawnBeam, name: str, beam: BeamInput, settings: DesignSettings, sheets, geometry, elements, axes,
    **more,
) -> dict[str, Any]:  # fmt: skip
    """The beam with the drawing's bars. ``more``: the rest of ``design_beam``'s arguments."""
    lay = layout(sheets, axes)
    zones = sorted(
        ((q.start if q.start is not None else lay.start, q.end if q.end is not None else lay.end, q)
         for q in drawn.zones),
        key=lambda z: z[0],
    )  # fmt: skip
    single = len(zones) == 1 and drawn.zones[0].start is None and drawn.zones[0].end is None
    findings: list[dict] = []
    results: list[tuple[float, float, DrawnBeamZone, dict]] = []
    at = lay.start
    for a, b, q in zones:
        if a > at + 0.05:
            findings.append(_gap(at, a))
        at = max(at, b)
        own = beam.model_copy(update={"rooms": _rooms(beam, a, b)}) if beam.rooms else beam
        window = None if single else (a, b)
        r = design_beam(name, own, settings, sheets, geometry, elements, axes, drawn=q, window=window, **more)
        results.append((max(a, lay.start), min(b, lay.end), q, r))
        if r["utilisation"] is None and "cage" not in r:
            continue
        where = "" if single else f"{a:.1f} to {b:.1f} m"
        findings += judge(
            with_project_grades(beam, settings.materials, settings.durability), settings, q, r, where
        )
    if at < lay.end - 0.05:
        findings.append(_gap(at, lay.end))
    out = _join(results, lay.start)
    out["user_set"] = True
    out["drawn"] = dr.summary(findings, _entered(results), drawn.drawing)
    out["passed"] = not out["drawn"]["fails"] and "cage" in out
    out["failure"] = dr.sentences(out["drawn"]["findings"])
    out["notes"].append(
        "Checked as drawn: every bar and link is the drawing's, none is chosen by Triton. Where they fail is "
        "listed with the results."
    )
    return out


def _gap(a: float, b: float) -> dict:
    return dr.remark("Bars", f"{a:.1f} to {b:.1f} m", "no bars are entered over this length", fails=True)


def _rooms(beam: BeamInput, a: float, b: float) -> list:
    """The rooms whose middle is on this length of the beam."""
    return [r for r in beam.rooms if a - 1e-6 <= (r.start + r.end) / 2 < b]


def _entered(results) -> list[dict]:
    return [
        {
            "start": round(a, 2),
            "end": round(b, 2),
            "top": _label(q.top),
            "bottom": _label(q.bottom),
            "side": f"{q.side.count}Ø{q.side.diameter:g} each side" if q.side.count else "none",
            "links": f"Ø{q.links.diameter:g}, {q.links.legs} legs @ {q.links.spacing:g}",
            "across_top": _mesh(q.across_top),
            "across_bottom": _mesh(q.across_bottom),
            "utilisation": r["utilisation"],
            "passed": r["passed"],
        }
        for a, b, q, r in results
    ]


def _mesh(m) -> str:
    if m is None:
        return "the links' legs"
    return f"Ø{m.diameter:g} @ {m.spacing:g}" + (f" in {m.layers} layers" if m.layers > 1 else "")


def _label(layers: list[DrawnLayer]) -> str:
    return " + ".join(f"{q.count}Ø{q.diameter:g}" for q in sorted(layers, key=lambda q: q.layer))


def judge(beam: BeamInput, settings: DesignSettings, q: DrawnBeamZone, r: dict, where: str) -> list[dict]:
    """Every limit this length of the beam breaks, and by how much."""
    out: list[dict | None] = []

    def at(text: str) -> str:
        return f"{where}, {text}" if where and text else where or text or "the whole beam"

    # Strength.
    bend = r["bending"]
    alone = bend.get("without_torsion")
    out.append(
        _bending(
            "Bending with axial force", at, alone or {**bend["governing"], "utilisation": bend["utilisation"]}
        )
    )
    if alone is not None:
        t = bend["torsion_steel"]
        f = _bending(
            "Bending with the bars torsion leaves",
            at,
            {**bend["governing"], "utilisation": bend["utilisation"]},
        )
        if f:
            f["ref"] = "6.3.2(3)"
            f["text"] += (
                f"; torsion needs {dr.number(t['asl_mm2'])} mm² of the bars along the beam, "
                f"{dr.number(t['top_mm2'])} mm² of it from the top and as much from the bottom"
            )
        out.append(f)
    sh = r["shear"]
    g = sh.get("governing") or {}
    f = dr.capacity("Shear and torsion", at(f"at {g.get('s', 0):g} m"), sh["utilisation"], "6.2.3, 6.3.2")
    if f and g:
        f["text"] += f": V {g['V_kN']:,.0f} kN with T {g['T_kNm']:,.0f} kNm ({g['combination']})"
    out.append(f)
    out += [{**f, "where": at(f["where"])} for f in sh.get("findings") or []]
    tr = r["transverse"]
    g = tr.get("governing") or {}
    f = dr.capacity("Bending across the beam", at(f"at {g.get('s', 0):g} m"), tr["utilisation"], "6.1")
    if f and g:
        f["text"] += (
            f": M {g['M_kNm_per_m']:,.0f} kNm/m with N {g['N_kN_per_m']:,.0f} kN/m ({g['combination']})"
        )
    out.append(f)
    out += [{**f, "where": at(f["where"])} for f in tr.get("findings") or []]
    # Crack widths.
    for face, c in r["cracks"].items():
        if not c["passed"]:
            place = at(f"{face} face at {c['s']:g} m")
            out.append(dr.finding("Crack width (QP)", place, c["wk"], c["limit"], "mm", "7.3.4"))
    for face, c in (tr.get("cracks") or {}).items():
        if not c["passed"]:
            place = at(f"{face} face, bars across the beam")
            out.append(dr.finding("Crack width (QP)", place, c["wk"], c["limit"], "mm", "7.3.4"))
    for face, c in r["restraint"]["faces"].items():
        if c["passed"]:
            continue
        if not math.isfinite(c["wk"]):
            text = "no side bars are drawn, so nothing holds the cracks of cooling and shrinkage"
            out.append(dr.remark("Restraint cracking", at("side faces"), text, "EN 1992-3", fails=True))
        else:
            place = at(f"{face} face{'s' if face == 'side' else ''}")
            out.append(
                dr.finding("Restraint cracking", place, c["wk"], c["limit"], "mm", "EN 1992-3 Annex M")
            )
    # The bars themselves.
    dg = settings.piles.aggregate_size
    geo = Geometry(float(r["width_mm"]), float(r["depth_mm"]), float(r["cover_mm"]), q.links.diameter, dg)
    fctm = concrete(beam.concrete).fctm
    from ..materials import REINFORCEMENT_GRADES
    from .beams import DrawnFace

    fyk = REINFORCEMENT_GRADES[settings.reinforcement.grade]
    faces = {"top": DrawnFace.of(q.top), "bottom": DrawnFace.of(q.bottom)}
    total = 2 * q.side.count * math.pi * q.side.diameter**2 / 4
    for name, face in faces.items():
        total += face.area
        need = as_min_beam(fctm, fyk, geo.b, geo.h - geo.centroid(face, dg))
        if face.area < need * (1 - 1e-6):
            out.append(
                dr.finding(
                    f"Minimum steel, {name}", at(face.label), face.area, need, "mm²", "9.2.1.1", least=True
                )
            )
        for k, g_ in enumerate(face.groups):
            n = sum(c for c, _ in g_)
            big = max(phi for _, phi in g_)
            place = at(f"{name}, layer {k + 1} ({n} bars)")
            if n < 2:
                continue
            span = geo.b - 2 * (geo.cover + geo.link)
            clear = (span - sum(c * phi for c, phi in g_)) / (n - 1)
            least = max(big, dg + 5, 20)
            if clear < least - 0.5:
                out.append(
                    dr.finding("Clear spacing of the bars", place, clear, least, "mm", "8.2(2)", least=True)
                )
            elif clear < settings.reinforcement.min_clear_spacing - 0.5:
                limit = settings.reinforcement.min_clear_spacing
                why = "design settings; EN 1992-1-1 8.2(2) is met"
                out.append(
                    dr.finding("Clear spacing of the bars", place, clear, limit, "mm", why, False, True)
                )
            if k == 0:
                pitch = clear + big
                torsion = float(sh.get("torsion_long_steel_mm2") or 0) > 0
                out += _wide(place, pitch, settings, torsion)
    if q.side.count:
        height = geo.h - geo.inner(faces["top"].phi) - geo.inner(faces["bottom"].phi)
        torsion = float(sh.get("torsion_long_steel_mm2") or 0) > 0
        out += _wide(at("side bars"), height / (q.side.count + 1), settings, torsion)
    ratio = 100 * total / (geo.b * geo.h)
    if ratio > 4 + 1e-6:
        out.append(dr.finding("Steel along the beam", at(""), ratio, 4.0, "%", "9.2.1.1(3)"))
    for part, what in (("bollard", "Bollard"), ("truss", "Truss between king piles")):
        v = r.get(part)
        if v is not None and not v["passed"]:
            out.append(
                dr.capacity(what, at(""), v.get("utilisation"))
                or dr.remark(what, at(""), "fails", fails=True)
            )
    for rm in r.get("rooms") or []:
        if not rm["passed"]:
            f = dr.capacity(rm["name"], f"{rm['start_m']:g} to {rm['end_m']:g} m", rm["utilisation"])
            out.append(f or dr.remark(rm["name"], f"{rm['start_m']:g} m", "fails its checks", fails=True))
    return [f for f in out if f]


def _bending(check: str, at, g: dict) -> dict | None:
    f = dr.capacity(check, at(f"at {g['s']:g} m"), g["utilisation"], "5.8.9")
    if f:
        f["text"] += f": N {g['N_kN']:,.0f} kN, Mv {g['Mv_kNm']:,.0f} kNm, Mh {g['Mh_kNm']:,.0f} kNm"
        f["text"] += f" against MRd {g['MRd_v_kNm']:,.0f} and {g['MRd_h_kNm']:,.0f} kNm ({g['combination']})"
    return f


def _wide(place: str, pitch: float, settings: DesignSettings, torsion: bool) -> list[dict]:
    """A spacing over 9.2.3(4)'s 350 mm where there is torsion, or over the project's own maximum."""
    if torsion and pitch > TORSION_BAR_GAP + 0.5:
        return [dr.finding("Spacing of the bars", place, pitch, TORSION_BAR_GAP, "mm", "9.2.3(4), torsion")]
    limit = settings.reinforcement.max_spacing
    if pitch > limit + 0.5:
        return [dr.finding("Spacing of the bars", place, pitch, limit, "mm", "design settings", fails=False)]
    return []


def _worst(r: dict) -> float:
    u = r.get("utilisation")
    return math.inf if u is None and "cage" in r else -1.0 if u is None else u


def _join(results, start: float) -> dict[str, Any]:
    """One result for the beam: the length that governs, with what runs along the beam from every length."""
    main = max((r for *_, r in results), key=_worst)
    done = [(a, b, r) for a, b, _, r in results if "cage" in r]
    if len(done) < 2:
        return dict(main)
    out = dict(main)
    out["notes"] = [*main["notes"], "The length of the beam that governs is shown; each length is listed."]
    for key in ("bands", "crack_bands"):
        best: dict[tuple, list] = {}
        for *_, r in done:
            for q in r.get(key) or []:
                if tuple(q[:3]) not in best or q[3] > best[tuple(q[:3])][3]:
                    best[tuple(q[:3])] = q
        out[key] = list(best.values())
    for key, by in (("profile", "s"), ("profile_qp", "s"), ("actions", "at")):
        rows: dict[float, dict] = {}
        for *_, r in done:
            for q in r.get(key) or []:
                if q[by] not in rows or q.get("u", 0) > rows[q[by]].get("u", 0):
                    rows[q[by]] = q
        out[key] = [rows[k] for k in sorted(rows)]
    out["governing_sets"] = [
        {**s, "top": round(a, 2), "bottom": round(b, 2)} for a, b, r in done for s in r["governing_sets"]
    ]
    steel = dict(main["steel"])
    length = sum(b - a for a, b, _ in done)
    for key in (
        "longitudinal_kg_per_m",
        "links_kg_per_m",
        "transverse_kg_per_m",
        "kg_per_m",
        "kg_per_m3",
        "ratio_pct",
    ):
        steel[key] = round(sum((r["steel"][key] or 0) * (b - a) for a, b, r in done) / length, 2)
    steel["total_kg"] = round(steel["kg_per_m"] * steel["length_m"])
    steel["element_total_t"] = round(steel["total_kg"] / 1000, 2)
    out["steel"] = steel
    out["lengths"] = [
        {
            "start_m": round(a, 2),
            "end_m": round(b, 2),
            "cage": r["cage"],
            "links": (r["shear"].get("link") or {}).get("label"),
            "across": {f: r["transverse"][f]["label"] for f in ("top", "bottom")},
            "utilisation": r["utilisation"],
            "passed": r["passed"],
        }
        for a, b, r in done
    ]
    return out
