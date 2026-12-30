"""Reinforcement data for drawing tools (a Revit / Dynamo script reads this file).

Everything a script needs to place the bars is spelled out, so it does not
have to repeat any design logic:

* each pile of each pile element, and the concrete infill of each combi wall
  king pile (``part`` "infill"), at its Plaxis X, Y (m), from the head level
  down to the toe level (m, same datum as the model);
* each bar run: its cage, row by row, with the radius of the bar circle (mm),
  the angle of the first bar (degrees, anticlockwise from the model X axis;
  the other bars follow at equal steps) and the top and bottom level of the
  bars, including the lap below the run. The top run's ``bar_top_m`` is where
  the anchorage the design asks would reach; no bar runs lower than the cover
  above the toe, and the rings sit inside the links the shear design chose;
* how the top bars really end at each position (``positions[i].connection``):
  the slab or beam over the head in the model, "L" or "straight", and per row
  the real ``bar_top_m``, the L leg (``leg_m``, outwards under the top bars),
  what a straight bar into a beam lacks of the anchorage (``short_m``) and the
  real top-run bar length (``bar_length_m``, the "L="). ``connections`` groups
  the positions that share one. A pile with no top level set
  (``head_level_set`` false) whose design ran up into the element meets it at
  its soffit: the anchorage is counted from there (``anchor_top_m``).

A combi wall's infill also carries its king pile (``tube``): the steel tube as
rolled, its toe level, the corrosion zones down it with their losses, the
infill bottom, the king pile spacing and the sheet piles between the king
piles. A value the results do not give is None. A pile with a permanent steel
casing carries it (``casing``): its levels and, for a casing designed with the
pile, its wall and grade.

Beams (``beams``): the straight cage between the beam's ends along global X or
Y, each longitudinal bar at its place in the section (y across from the
centreline, z up from mid-depth, mm), the links, and the transverse bars of the
top and bottom faces per metre. ``level_m`` is the plate's level in the model; ``top_m`` the beam's
top of concrete: the top of concrete level set on the beam (``top_level_m``, only when it is set), else
from the plate as the Clashes tab places it (``plate_level``). Rooms cut into the beam (``rooms``) give
their hole in the section and the bars over their length.

Diaphragm walls (``diaphragm_walls``, only when the section has one): one panel's cage zone by zone
down the wall, both faces' vertical bars, the horizontal bars and the links, and the wall's line in plan.

Slabs (``slabs``): per face and direction, the basic mesh and each zone of
added bars (a plan rectangle), layer by layer with the distance of each layer
from its face (mm), and the shear link zones; their ``level_m``, ``top_m`` and
``top_level_m`` as the beams'.

Each pile, king pile tube, beam, slab and approach slab says whether its design
passed (``passed``, ``utilisation``) and, where it did not or lacks bars, why
(``failing``): the drawings flag it on its views. A slab also lists the checks
its design could not make (``not_checked``: the check and why): when the
section's results hold no piles and the deck's design found no pile heads, the
shear within 2d of the pile faces cannot be left out, so a deck's failing shear
check is not made rather than failed (``passed`` None unless another check
failed).

Coordinates stay in the Plaxis model system; the script maps them to the
Revit project base point.

A section whose structure was raised after the analysis (``raise_m``, the section's "Drawings raised by")
has its file in the levels as issued (``raised_m``, on the file and on each pile): the deck's and the
beams' levels, tops and soffits, their construction joints, each pile's head, its top run (the bars'
tops and lengths, the cage running on up to the raised head), its top link zone's top, the joints in the
element over it, the top of a casing that reaches the head (``raised`` on the casing), its connections
(the element's levels and where the bars end; the L legs, ``up_m`` and what a bar lacks stay), the sheet
piles' top and each diaphragm wall's top (``raised_m`` on it) with its top zone's, all that much higher.
The toes, the lower runs and link zones, the casing's bottom (and the top of one that stops below the
head), the infill bottom, the corrosion zones and a wall's lower zones stay where the design put them:
the pile (the wall) is drawn longer at its top.
"""

from __future__ import annotations

import copy
import math
import re
from typing import Any

from ..alignment import named_parts

FORMAT = "triton.pile-cages/1"


def pile_cages(
    project_name: str,
    results: dict[str, Any],
    section: str = "",
    clashes: Any = None,
    piles_in_section: bool | None = None,
    raise_m: float | None = None,
) -> dict[str, Any]:
    """The bar file. ``clashes``: the section's Clashes settings (where the Plaxis plates sit in the deck
    and beams, tops given by element), the defaults without them. ``piles_in_section``: whether the
    section's results hold piles (None: whether these do; an export of picked elements gives the whole
    section's, the deck's shear check depends on it: ``_slab_check``). ``raise_m``: how far (m) the
    structure as issued sits above the model (``_raised``); None or 0: the model's levels, as before."""
    from ..project import ClashSettings
    from .construction_joints import beam_top

    rule = clashes if clashes is not None else ClashSettings()
    results = named_parts(results)  # a corner berth's parts by their own names
    has_piles = bool(results.get("piles")) if piles_in_section is None else piles_in_section
    piles = []
    cages = [(p, "pile") for p in results.get("piles", [])]
    cages += [(w["infill"], "infill") for w in results.get("combi_walls", [])]
    stored = {(p["element"], part): p.get("connections") for p, part in cages}
    walls = {w["element"]: w for w in results.get("combi_walls", [])}
    for p, part in cages:
        c = p.get("curtailment") or {}
        link = (p.get("shear") or {}).get("link_diameter_mm") or p["section"]["link_diameter_mm"]
        a = p.get("arrangement")
        if a is None:
            continue
        if part == "infill" and p["element"] in walls:
            tube = {**_tube(walls[p["element"]], results), **_check(walls[p["element"]].get("tube"))}
        else:
            tube = None
        runs = c.get("runs") or [_single_run(p)]
        # The design places the rings for the link size it was given; the shear design may choose a larger
        # one, so the rings move in by the difference and keep the cover to the links. The bars stop the
        # cover short of the toe (the design's runs reach it, or up to one 50 mm step below it).
        inward = link - p["section"]["link_diameter_mm"]
        toe = p["section"].get("toe_level_m")
        end = None if toe is None else round(toe + p["section"]["cover_mm"] / 1000, 3)
        piles.append(
            {
                "element": p["element"],
                "part": part,
                "count": p.get("count", len(p.get("positions", [])) or 1),
                "diameter_mm": p["section"]["diameter_mm"],
                "cover_mm": p["section"]["cover_mm"],
                "link_diameter_mm": (p.get("shear") or {}).get("link_diameter_mm")
                or p["section"]["link_diameter_mm"],
                "head_level_m": p["section"].get("head_level_m"),
                # False: no top level set, the design ran up to its highest result (clashes.anchored_rows).
                "head_level_set": p["section"].get("head_level_set"),
                "toe_level_m": p["section"].get("toe_level_m"),
                "positions": [{"x": x, "y": y} for x, y in p.get("positions", [])],
                "splice": c.get("splice", "lap"),
                "construction_joints": joints_for_drawing(p),
                "link_zones": [
                    {
                        "top_m": z.get("top"),
                        "bottom_m": _above_end(z.get("bottom"), end, z.get("top")),
                        "spacing_mm": z.get("spacing_mm"),
                        "label": z.get("link"),
                    }
                    for z in (p.get("shear") or {}).get("zones") or []
                ],
                "user_set": bool(p.get("user_set")),
                **_check(p),
                "runs": [
                    {
                        "top_m": r["top"],
                        "bottom_m": r["bottom"] if toe is None else round(max(r["bottom"], toe), 3),
                        "label": r["cage"]["label"],
                        # Inner link rings (same size and pitch as the outer links), one per inner row.
                        "inner_link_hoops_mm": [
                            round(2 * (ring["radius"] - inward + ring["diameter"] / 2 + link / 2), 1)
                            for ring in r["cage"]["rings"][1:]
                        ],
                        "rows": [
                            {
                                "count": ring["count"],
                                "diameter_mm": ring["diameter"],
                                "radius_mm": ring["radius"] - inward,
                                "first_bar_angle_deg": 0.0,
                                "bar_top_m": round(r["top"] + above, 3),
                                "bar_bottom_m": _above_end(round(r["bottom"] - lap, 3), end),
                                "bar_length_m": _cut_length(length, round(r["bottom"] - lap, 3), end),
                            }
                            for ring, lap, length, above in zip(
                                r["cage"]["rings"],
                                r["lap_below_m"],
                                r["bar_lengths_m"],
                                r.get("above_head_m") or [0.0] * len(r["cage"]["rings"]),
                                strict=True,
                            )
                        ],
                    }
                    for r in runs
                ],
            }
        )
        if tube:
            piles[-1]["tube"] = tube
        casing = _casing(p) if part == "pile" else None  # an infill's casing is its tube
        if casing:
            piles[-1]["casing"] = casing
    out = {
        "format": FORMAT,
        "project": project_name,
        "section": section,
        "run_at": results.get("run_at"),
        "piles": piles,
        "beams": [_beam(b) for b in results.get("beams", []) if b.get("cage")],
        "slabs": [_slab(d, has_piles) for d in results.get("slabs", []) if d.get("layers")],
        "approach": [_approach(a) for a in results.get("approach_slabs", []) if a.get("bending")],
    }
    walls = [_dwall(w) for w in results.get("diaphragm_walls", []) if (w.get("design") or {}).get("zones")]
    if walls:  # only when the engineer has a diaphragm wall: other projects' files stay as they were
        out["diaphragm_walls"] = walls
    # The piles the design left out (outside the model's deck and beams: design.edges), for the layout
    # plan's note, and the end trim (the piles in the end strips stand under the real deck).
    combi = {w["element"] for w in results.get("combi_walls", [])}
    out["left_off"] = [
        {"element": name, "part": "infill" if name in combi else "pile", "x": x, "y": y}
        for name, what in (results.get("outside") or {}).items()
        for x, y in (what or {}).get("piles") or []
    ]
    out["end_trim_m"] = (results.get("end_trim") or {}).get("trim_m") or 0.0
    # Each deck and beam's top of concrete (the drawings' levels): the level set on the element, else as
    # the Clashes tab places the plates.
    out["plate_level"] = rule.plate_level
    for e, depth in [(b, b.get("depth_mm")) for b in out["beams"]] + [
        (d, d.get("thickness_mm")) for d in out["slabs"]
    ]:
        if e.get("level_m") is not None or e.get("top_level_m") is not None:
            level = float(e["level_m"]) if e.get("level_m") is not None else 0.0
            own = e.get("top_level_m")
            e["top_m"] = round(beam_top(rule, e["element"], level, float(depth or 0.0), own), 3)
    _connections(out, results, stored, rule)
    if raise_m:
        _raised(out, raise_m)
    return out


def _up(level: float | None, by: float) -> float | None:
    return None if level is None else round(level + by, 3)


def _raised(out: dict[str, Any], by: float) -> None:
    """The bar file ``out`` (worked out in the model's levels, its connections too) in the levels as issued:
    the structure raised ``by`` (m) after the analysis. The deck and the beams go up whole; each pile's
    head, its top run (bar tops and lengths: the cage runs on up to the raised head), its top link zone's
    top, the construction joints at its top (in the element over it), the top of a casing that reaches the
    head (``raised`` on it) and its connections (they follow the element over the head); the sheet piles'
    top; each diaphragm wall's top and its top zone's top. What the design set at a level down the pile
    stays: the toe, the lower runs and link zones, the casing's bottom (and the top of one that stops below
    the head), a joint lower down, the infill bottom, the king pile's toe and corrosion zones, the sheet
    piles' toe, a diaphragm wall's toe and its lower zones. A zone the design counted from the
    head (closer links for a length D under it, EN 1992-1-1 9.5.3) is the top zone: it runs on up with the
    head, its bottom kept, so it covers that length under the raised head too."""
    out["raised_m"] = by
    for p in out["piles"]:
        _raised_pile(p, by)
    for w in out.get("diaphragm_walls") or []:  # the wall's top (under the beam) and its top zone's
        w["raised_m"] = by
        w["top_level_m"] = _up(w.get("top_level_m"), by)
        if w.get("zones"):
            w["zones"][0]["top_m"] = _up(w["zones"][0].get("top_m"), by)
    for e in out["beams"] + out["slabs"]:
        for key in ("level_m", "top_level_m", "top_m"):
            if e.get(key) is not None:
                e[key] = _up(e[key], by)
        for j in e.get("construction_joints") or []:
            j["level_m"] = _up(j.get("level_m"), by)


def _raised_pile(p: dict[str, Any], by: float) -> None:
    """One pile (or infill) of the bar file raised ``by`` (m) at its top (``_raised``)."""
    runs = p.get("runs") or []
    top = p.get("head_level_m")
    top = top if top is not None else (runs[0].get("top_m") if runs else None)
    soffits = [
        float(c["host_soffit_m"])
        for q in p.get("positions") or []
        if (c := q.get("connection")) and c.get("host_soffit_m") is not None
    ]
    p["raised_m"] = by
    p["head_level_m"] = _up(p.get("head_level_m"), by)
    if runs:
        runs[0]["top_m"] = _up(runs[0].get("top_m"), by)
        for r in runs[0]["rows"]:
            r["bar_top_m"] = _up(r.get("bar_top_m"), by)
            r["bar_length_m"] = _up(r.get("bar_length_m"), by)
    tops = [z["top_m"] for z in p.get("link_zones") or [] if z.get("top_m") is not None]
    for z in p.get("link_zones") or []:
        if tops and z.get("top_m") is not None and z["top_m"] >= max(tops) - 1e-6:
            z["top_m"] = _up(z["top_m"], by)
    # The head, or the soffit of the element over it where that is lower: what reaches it goes up.
    floor = None if top is None else min([float(top)] + soffits) - 1e-3
    if floor is not None:  # a joint at the head or in the element over it goes up with them
        for j in p.get("construction_joints") or []:
            if j.get("level_m") is not None and j["level_m"] >= floor:
                j["level_m"] = _up(j["level_m"], by)
    # A casing up to the head (or into the element over it) goes up with it; one that stops lower down
    # (Casing.top_level below the head) stays at its level, as the design set it.
    cas = p.get("casing")
    if cas and floor is not None and cas.get("top_m") is not None and cas["top_m"] >= floor:
        cas["top_m"] = _up(cas["top_m"], by)
        cas["raised"] = True
    sp = (p.get("tube") or {}).get("sheet_piles")
    if sp:
        sp["top_m"] = _up(sp.get("top_m"), by)
    for q in p.get("positions") or []:
        if not q.get("connection"):
            continue
        # Its own copy: a connection kept with the design can be the results' own (or one shared).
        c = q["connection"] = copy.deepcopy(q["connection"])
        for key in ("host_top_m", "host_soffit_m"):
            if key in c:
                c[key] = _up(c[key], by)
        for r in c.get("rows") or []:
            for key in ("anchor_top_m", "bar_top_m", "bar_length_m"):
                if key in r:
                    r[key] = _up(r[key], by)
    for g in p.get("connections") or []:
        for r in g.get("rows") or []:
            if "bar_length_m" in r:
                r["bar_length_m"] = _up(r["bar_length_m"], by)


def _dwall(w: dict[str, Any]) -> dict[str, Any]:
    """A diaphragm wall: one panel's cage, zone by zone from the top down. Vertical bars per face
    (``per_cage`` of them in a cage, ``layers`` deep, spread evenly between ``end_clear_mm`` from each
    end of the cage), horizontal bars outermost with the cover to them, and the links across the wall."""
    from .dwall_design import END_CLEAR

    d = w["design"]

    def face(f: dict[str, Any]) -> dict[str, Any]:
        return {
            "bars": f["bars"],
            "diameter_mm": f["phi"],
            "spacing_mm": f["spacing"],
            "layers": f.get("layers", 1),
            "per_cage": f.get("per_cage"),
        }

    zones = []
    for z in d["zones"]:
        lk = z["shear"].get("links") or {}
        zones.append(
            {
                "top_m": z["top"],
                "bottom_m": z["bottom"],
                "front": face(z["front"]),
                "back": face(z["back"]),
                "horizontal": {
                    f: {
                        "bars": z["horizontal"][f]["bars"],
                        "diameter_mm": z["horizontal"][f]["phi"],
                        "spacing_mm": z["horizontal"][f]["spacing"],
                    }
                    for f in ("front", "back")
                },
                "links": {
                    "label": lk["label"],
                    "diameter_mm": lk["phi"],
                    "spacing_mm": lk["spacing"],
                    "leg_spacing_mm": lk["leg_spacing"],
                }
                if lk.get("found")
                else None,
            }
        )
    return {
        "element": w["element"],
        "thickness_mm": d["thickness"],
        "panel_width_mm": d["panel_width"],
        "cover_mm": d["cover"],
        "end_clear_mm": END_CLEAR,
        "top_level_m": d["top"],
        "toe_level_m": d["toe"],
        "count": d.get("count"),
        "line_m": d.get("line"),
        "front_face": d.get("front_sign"),
        "zones": zones,
    }


def _tube(w: dict[str, Any], results: dict[str, Any]) -> dict[str, Any]:
    """A combi wall's king pile for the drawings: the tube as rolled (diameter, wall, grade), its toe,
    the corrosion zones from the top down (name, levels, losses outside and inside), the infill bottom,
    the king pile spacing and the sheet piles between the king piles. None where the results lack it."""
    t = w.get("tube") or {}
    sec = t.get("section") or {}
    sheet = _tube_sheet_levels(t)
    toe, toe_from = None, ""
    bands = [p["z"] for p in t.get("profile") or [] if isinstance(p, dict) and p.get("z") is not None]
    if sheet:  # the office sheet's segments run down to the lowest tube result: the toe, exactly
        toe, toe_from = sheet[-1][2], "results"
    elif bands:  # the check's profile, in 0.5 m bands
        toe, toe_from = min(bands), "results (to 0.5 m)"
    shares = {s.get("bottom"): s.get("zone") or "" for s in w.get("steel_shares") or []}
    zones = []
    for z in t.get("zones") or []:
        top, bottom = z.get("top"), z.get("bottom")
        hi = math.inf if top is None else top
        lo = -math.inf if bottom is None else bottom
        # Named as the office sheet's column for a length inside the zone, or the filled zone's share.
        name = next((n for n, a, b in sheet if n and a <= hi + 1e-6 and b >= lo - 1e-6), "")
        zones.append(
            {
                "name": name or shares.get(bottom, ""),
                "top_m": top,
                "bottom_m": bottom,
                "outside_mm": z.get("outside_mm"),
                "inside_mm": z.get("inside_mm"),
            }
        )
    return {
        "diameter_mm": sec.get("diameter_mm"),
        "thickness_mm": sec.get("thickness_mm"),
        "grade": sec.get("grade"),
        "corroded_through": bool(w.get("tube_gone")),
        # Set on the element (results made before this was kept: the infill's design top was set from it).
        "top_level_set": bool(
            w["top_level_set"]
            if "top_level_set" in w
            else (((w.get("infill") or {}).get("section") or {}).get("head_level_set"))
        ),
        "infill_bottom_m": w.get("infill_bottom_level"),
        "toe_m": toe,
        "toe_from": toe_from,
        "zones": zones,
        "spacing_m": _spacing(w.get("positions") or []),
        "sheet_piles": _sheet_piles(results),
    }


def _casing(p: dict[str, Any]) -> dict[str, Any] | None:
    """A pile's permanent steel casing for the drawings: its bottom and top levels (m), its wall thickness
    (mm) and steel grade, and whether it is designed with the pile (``structural``) or only takes away the
    crack width check between its levels. The wall and grade of a casing designed with the pile come from
    its check, of the other from the pile's input kept with the design (None in results made before)."""
    sec = p.get("section") or {}
    levels = sec.get("casing_m")
    if not levels or len(levels) != 2:
        return None
    tube = ((p.get("casing") or {}).get("tube") or {}).get("section") or {}
    out = {
        "bottom_m": min(levels),
        "top_m": max(levels),
        "thickness_mm": tube.get("thickness_mm") or sec.get("casing_thickness_mm"),
        "grade": tube.get("grade") or sec.get("casing_grade"),
        "structural": bool(p.get("casing")),
    }
    # A casing set to run on above the pile head (say to the model's plate, over the pile's design face) is
    # cut at the head: nothing of the pile is left above it to case, only the deck or beam over it.
    head = sec.get("head_level_m")
    if head is not None and out["top_m"] > head + 1e-3 and out["bottom_m"] < head:
        out["set_top_m"], out["top_m"] = out["top_m"], float(head)
    return out


def _tube_sheet_levels(t: dict[str, Any]) -> list[tuple[str, float, float]]:
    """(name, top, bottom) of each column of the office king pile sheet, from its Levels row ("+2.7 to
    -0.5"); the names without "(filled)" / "(steel only)", or "" where the column is named by its levels."""
    sheet = t.get("sheet") or {}
    names = sheet.get("columns") or []
    row = next(
        (r for g in sheet.get("groups") or [] for r in g.get("rows") or [] if r.get("item") == "Levels"), None
    )
    if not row or len(row.get("values") or []) != len(names):
        return []
    out = []
    for name, text in zip(names, row["values"], strict=True):
        m = re.fullmatch(r"\s*([+-]?\d+(?:\.\d+)?)\s+to\s+([+-]?\d+(?:\.\d+)?)\s*", str(text))
        if not m:
            return []
        name = str(name)
        # A zone the infill bottom cuts is two columns, "<zone> (filled)" and "<zone> (steel only)".
        base = re.sub(r" \((filled|steel only)\)$", "", name)
        if base != name and {f"{base} (filled)", f"{base} (steel only)"} <= set(names):
            name = base
        out.append(("" if re.match(r"[+-]?\d", name) else name, float(m.group(1)), float(m.group(2))))
    return out


def _spacing(positions: list) -> float | None:
    """The usual distance between neighbouring king piles (m), None with fewer than two."""
    gaps = sorted(
        round(math.dist(a, b), 3)
        for a, b in zip(positions, positions[1:], strict=False)
        if math.dist(a, b) > 0
    )
    return gaps[len(gaps) // 2] if gaps else None


def _sheet_piles(results: dict[str, Any]) -> dict[str, Any] | None:
    """The sheet piles between the king piles: the designed sheet pile wall that left the king piles out
    of its results (the first designed one if none says so), its section and levels."""
    walls = [s for s in results.get("sheet_pile_walls") or [] if (s.get("design") or {}).get("section")]
    if not walls:
        return None
    s = next((x for x in walls if x["design"].get("left_out_king_piles")), walls[0])
    d = s["design"]
    return {
        "element": s.get("element"),
        "section": d.get("section"),
        "width_mm": (d.get("properties") or {}).get("width"),
        "top_m": d.get("top"),
        "toe_m": d.get("toe"),
    }


def _connections(out: dict[str, Any], results: dict[str, Any], stored: dict[tuple, list], rule: Any) -> None:
    """Each pile position's connection (``positions[i].connection``) and the positions grouped by it
    (``connections``): the slab or beam over the head, L or straight, and per row of the top run the
    real bar top, L leg and bar length ("L="). Kept with the design; worked out here (with the section's
    Clashes settings, ``rule``) for a design made before it was, or where the kept ones name another
    element or other levels over a head than the settings and the model give now (kept before a change)."""
    from ..clashes import _hosts, connection_groups, pile_connections  # imports this module

    found = pile_connections(rule, out, results)
    here = {h.element for h in _hosts(rule, out, results)}  # the decks and beams in these results

    def over(c: dict | None) -> tuple | None:
        """The element over the head, its levels and where each row ends (a connection kept before the
        inner rows' L legs were set lower is worked out again)."""
        ends = tuple(
            (r.get("bar_top_m"), r.get("leg_m"), r.get("anchor_top_m")) for r in (c or {}).get("rows") or []
        )
        return c and (c.get("host"), c.get("host_top_m"), c.get("host_soffit_m"), ends)

    def pick(old: list | None, new: list | None) -> list | None:
        """Per position the kept connection where it agrees with the one worked out now, or where none is
        worked out because its deck or beam is not in these results (a pick of elements), else the new one
        (none: the model has nothing over that head now)."""
        if not old:
            return new
        new = list(new or [])
        new += [None] * (len(old) - len(new))
        return [
            o if (n is None and (o or {}).get("host") not in here) or over(o) == over(n) else n
            for o, n in zip(old, new, strict=False)
        ]

    stored = {k: pick(stored.get(k), found.get(k)) for k in set(stored) | set(found)}
    for p in out["piles"]:
        conns = stored.get((p["element"], p["part"])) or []
        # The real lengths from this file's top run (a run down to the toe stops the cover short of it).
        top = p["runs"][0]["rows"] if p["runs"] else []
        conns = [_lengths_from(c, top) for c in conns]
        for pos, c in zip(p["positions"], conns, strict=False):
            if c is not None:  # nothing over the head: no key
                pos["connection"] = c
        p["connections"] = connection_groups(conns)


def _lengths_from(c: dict[str, Any] | None, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A connection with each row's bar length ("L=") from the top run's ``rows``, less what is not there
    of it (``cut_m``: what a straight bar stops short of its anchorage, and the anchorage a pile with no
    top level counted inside the element; as ``clashes.pile_connections`` works it out)."""
    if c is None or [(r["count"], r["diameter_mm"]) for r in c.get("rows") or []] != [
        (r["count"], r["diameter_mm"]) for r in rows
    ]:
        return c
    return {
        **c,
        "rows": [
            {
                **cr,
                "bar_length_m": cr.get("bar_length_m")
                if r.get("bar_length_m") is None
                else round(r["bar_length_m"] - (cr.get("cut_m", cr.get("short_m")) or 0.0), 2),
            }
            for cr, r in zip(c["rows"], rows, strict=True)
        ],
    }


def _approach(a: dict[str, Any]) -> dict[str, Any]:
    """The approach slab and its ledge: sizes and bars per metre, for the section drawing."""
    led = a.get("ledge") or {}
    return {
        "element": a["element"],
        "length_m": a.get("length_m"),
        "thickness_mm": a.get("thickness_mm"),
        "cover_top_mm": a.get("cover_top_mm"),
        "cover_bottom_mm": a.get("cover_bottom_mm"),
        "joint_mm": a.get("joint_mm"),
        **_check(a),
        "bottom": {k: (a["bending"].get("bottom") or {}).get(k) for k in ("bars", "phi", "spacing_mm")},
        "top": {k: (a["bending"].get("top") or {}).get(k) for k in ("bars", "phi", "spacing_mm")},
        "distribution": {f: (a.get("distribution") or {}).get(f, {}).get("bars") for f in ("bottom", "top")},
        "links": (a.get("shear") or {}).get("links_mm2_per_m2"),
        "links_zone_m": (a.get("shear") or {}).get("links_zone_m"),
        "ledge": {
            k: led.get(k)
            for k in (
                "projection_mm",
                "depth_mm",
                "top_below_beam_top_mm",
                "cover_mm",
                "bearing_width_mm",
                "bearing_thickness_mm",
                "edge_distance_mm",
            )
        }
        | {
            "tie": (led.get("tie") or {}).get("bars"),
            "tie_phi": (led.get("tie") or {}).get("phi"),
            "links": (led.get("links") or {}).get("bars"),
            "hanger": (led.get("hanger") or {}).get("bars"),
        },
    }


def _check(d: dict[str, Any] | None, lacking: list[str] | None = None) -> dict[str, Any]:
    """Whether an element's design passed (``passed``, ``utilisation``) and, where it did not or lacks bars,
    why in plain words (``failing``: the design's own reasons, else each check that did not pass, else
    the governing one where the result names it), so the drawings say so on its views."""
    d = d or {}
    why = [str(x) for x in d.get("failure") or [] if x]
    if d.get("passed") is False and not why:
        for k, v in d.items():
            if isinstance(v, dict) and v.get("passed") is False:
                u = v.get("utilisation")
                notes = [str(n) for n in v.get("notes") or [] if n]
                why.append(
                    f"{k.replace('_', ' ')} check not passed"
                    + (f" (utilisation {u:.2f})" if isinstance(u, (int, float)) else "")
                    + (f": {notes[0]}" if notes else "")
                )
    g = d.get("governing") if isinstance(d.get("governing"), dict) else {}
    if d.get("passed") is False and not why and g.get("check"):
        z = g.get("z")
        why.append(f"governing: {g['check']}" + (f" at {z:+.2f} m" if isinstance(z, (int, float)) else ""))
    return {
        "passed": d.get("passed"),
        "utilisation": d.get("utilisation"),
        "failing": why + list(lacking or []),
    }


NO_PILES_SHEAR = (
    "Shear and the shear links drawn not checked: this section's results hold no piles, so the shear at "
    "the pile heads cannot be left out. Design the deck with the full workbook."
)


# The slab design's note when it found pile heads under the slab (from the workbook's geometry, whatever
# was designed) and so left out the results inside them and the shear within 2d of their faces.
PILE_HEADS_LEFT_OUT = "pile heads inside the slab: results inside them are left out"


def _slab_check(d: dict[str, Any], piles: bool) -> dict[str, Any]:
    """``_check`` of a slab, with the checks its design could not make (``not_checked``). With no piles in
    the section's results and none found by the slab's own design, the design cannot leave out the shear
    within 2d of the pile faces (punching governs there), so the peaks at the pile heads count: a failing
    shear check is then not made rather than failed, and the slab fails only where another check does
    (``passed`` None where none does)."""
    shear = d.get("shear") if isinstance(d.get("shear"), dict) else {}
    if piles or _found_pile_heads(d) or shear.get("passed") is not False:
        return {**_check(d), "not_checked": []}
    from .drawn import sentences

    # A deck checked as drawn gives its failures as findings: those on the shear (the concrete strut, the
    # links, the concrete without links) go with the shear check.
    found = [f for f in (d.get("drawn") or {}).get("findings") or [] if f.get("fails")]
    of_shear = set(sentences([f for f in found if str(f.get("check", "")).startswith("Shear")]))
    rest = {k: v for k, v in d.items() if k != "shear"}
    rest["failure"] = [x for x in d.get("failure") or [] if x not in of_shear]
    out = _check({**rest, "passed": False if _fails_besides_shear(rest) else None})
    if d.get("drawn"):
        out["utilisation"] = None  # a drawn deck's counts the shear (drawn_slabs.Deck)
    return {**out, "not_checked": [{"check": "shear", "why": NO_PILES_SHEAR}]}


def _found_pile_heads(d: dict[str, Any]) -> bool:
    """Whether a slab's own design found pile heads under it, so left out the shear near them: it checked
    punching at some, or its notes say it left out the results inside them (also where the slab setting
    "Punching for" leaves every head out, or the piles have no results to check punching with)."""
    return bool(d.get("punching")) or any(PILE_HEADS_LEFT_OUT in str(n) for n in d.get("notes") or [])


def _fails_besides_shear(d: dict[str, Any]) -> bool:
    """Whether a slab's design fails on a check other than the shear: its own reasons, its bending and
    crack width (the utilisation, which counts no shear in a designed slab), restraint cracking where the
    design counts it (slab setting "Design", not "Report only") or an opening. Punching cannot fail here:
    a slab that checked it found pile heads (``_found_pile_heads``)."""
    if d.get("failure") or d.get("utilisation") is None:
        return True
    if d.get("drawn"):  # checked as drawn: every failure is one of its findings (``failure``)
        return False
    rs = d.get("restraint") or {}
    restraint = (rs.get("layers") or {}).values() if rs.get("check", "design") == "design" else []
    openings = (d.get("openings") or {}).get("manholes", []) + (d.get("openings") or {}).get("channels", [])
    return (
        d["utilisation"] > 1
        or any(r.get("passed") is False for r in restraint)
        or any(o.get("passed") is False for o in openings)
    )


def joints_for_drawing(d: dict[str, Any]) -> list[dict[str, Any]]:
    """An element's construction joints where they are, and the additional bars at each."""
    out = []
    for j in d.get("construction_joints") or []:
        stretches = [s for s in j.get("stretches") or [] if s.get("bars")]
        extra = [{**s["bars"], "from_m": s["from_m"], "to_m": s["to_m"]} for s in stretches] or (
            [j["additional"]] if j.get("additional") else []
        )
        out.append(
            {
                "where": j["where"],
                "note": j.get("note", ""),
                "level_m": j.get("level_m"),
                "at_m": j.get("at_m"),
                "height_above_soffit_mm": j.get("height_above_soffit_mm"),
                "line": j.get("line"),
                "passed": j.get("passed"),
                "status": j.get("status"),
                "additional": extra,
            }
        )
    return out


def _frame(d: dict[str, Any]) -> dict[str, Any]:
    """A corner berth's part (``frame``): what turns the plan's X, Y (m) into the part's own, in which its
    box, start and end, centre and bars are given: ``rotation_deg`` anticlockwise about ``pivot_m``. None
    for a straight berth, so its files stay as they were."""
    part = d.get("part")
    if (d.get("parts") or 1) < 2 or not isinstance(part, dict):
        return {}
    return {
        "frame": {
            "part": part.get("name"),
            "rotation_deg": part.get("rotation_deg") or 0.0,
            "pivot_m": part.get("pivot") or [0.0, 0.0],
            "run_m": [part.get("start"), part.get("end")],  # its stretch of the alignment, in the plan
        }
    }


def _own_top(e: dict[str, Any]) -> dict[str, Any]:
    """The top of concrete level set on the beam or deck (``top_level_m``), only when it is set: files of
    elements without one stay as they were."""
    return {} if e.get("top_level_m") is None else {"top_level_m": e["top_level_m"]}


def _beam(b: dict[str, Any]) -> dict[str, Any]:
    cage = b["cage"]
    link = (b.get("shear") or {}).get("link") or {}
    trans = b.get("transverse") or {}
    return {
        "element": b["element"],
        **_frame(b),
        "kind": b.get("kind"),
        "along": b.get("along"),
        "start_m": b.get("start_m"),
        "end_m": b.get("end_m"),
        "centre_m": b.get("centre_m"),
        "level_m": b.get("level_m"),
        **_own_top(b),
        "width_mm": b.get("width_mm"),
        "depth_mm": b.get("depth_mm"),
        "cover_mm": b.get("cover_mm"),
        "user_set": bool(b.get("user_set")),
        "construction_joints": joints_for_drawing(b),
        "label": cage.get("label"),
        "bars": _beam_bars(cage),
        "links": {
            "diameter_mm": link.get("phi"),
            "legs": link.get("legs"),
            "spacing_mm": link.get("spacing_mm"),
        }
        if link
        else None,
        "transverse": {
            face: {
                "diameter_mm": t.get("phi"),
                "spacing_mm": t.get("spacing_mm"),
                "layers": t.get("layers", 1),
            }
            for face, t in trans.items()
            if face in ("top", "bottom") and isinstance(t, dict)
        },
        "rooms": [_room(rm) for rm in b.get("rooms") or [] if rm.get("section")],
        **_check(b, [] if link else ["no links in the design results, none drawn"]),
    }


def _beam_bars(cage: dict[str, Any]) -> list[dict[str, Any]]:
    """The cage's longitudinal bars (y across, z up from the beam's centre, mm), each with its face ("top",
    "bottom" or "side") as the design lists them (beams.cage_bars: the top rows, the bottom rows, then the
    two side columns), so the drawings count an additional layer with its face, not by where it sits. No
    face where the cage's counts do not account for its bars that way (the drawings then go by z)."""
    bars = [{"y_mm": y, "z_mm": z, "diameter_mm": phi} for y, z, phi in cage.get("bars") or []]
    n_top = int((cage.get("top") or {}).get("count") or 0)
    n_bottom = int((cage.get("bottom") or {}).get("count") or 0)
    n_side = 2 * int((cage.get("side") or {}).get("count") or 0)
    faces = ["top"] * n_top + ["bottom"] * n_bottom + ["side"] * n_side
    if len(faces) != len(bars) or any(
        (f == "top" and b["z_mm"] <= 0) or (f == "bottom" and b["z_mm"] >= 0)
        for f, b in zip(faces, bars, strict=True)
    ):
        return bars
    return [{**b, "face": f} for f, b in zip(faces, bars, strict=True)]


def _room(rm: dict[str, Any]) -> dict[str, Any]:
    """A room cut into the beam: where it is, the hole in the section (y from, y to, z from, z to, mm)
    and every longitudinal bar over its length."""
    walls = {k: (v.get("link") or {}) for k, v in (rm.get("shear") or {}).items() if k in ("sea", "land")}
    fr = rm.get("frame") or {}
    return {
        "name": rm["name"],
        "start_m": rm["start_m"],
        "end_m": rm["end_m"],
        "void_mm": rm["section"]["void_mm"],
        "land_side": rm["section"]["land_side"],
        "bars": [{"y_mm": y, "z_mm": z, "diameter_mm": phi} for y, z, phi in rm["bars"]["all"]],
        "wall_links": {
            k: {"diameter_mm": v.get("phi"), "spacing_mm": v.get("spacing_mm")} for k, v in walls.items() if v
        },
        "wall_top_bars_past_ends_mm": (rm.get("corners") or {}).get("wall_top_bars_past_ends_mm"),
        "diagonals": (rm.get("corners") or {}).get("diagonals"),
        "floor_per_metre": {
            f: {
                "diameter_mm": (fr.get("floor") or {}).get(f, {}).get("phi"),
                "spacing_mm": (fr.get("floor") or {}).get(f, {}).get("spacing_mm"),
            }
            for f in ("top", "bottom")
        },
        "walls_per_metre": {
            "diameter_mm": (fr.get("walls") or {}).get("top", {}).get("phi"),
            "spacing_mm": (fr.get("walls") or {}).get("top", {}).get("spacing_mm"),
        },
    }


def _slab(d: dict[str, Any], piles: bool = True) -> dict[str, Any]:
    """A slab's bars for drawing. ``piles``: whether the section's results hold piles."""
    h = d.get("thickness_mm") or 0

    def placed(face: str, rows: list[dict]) -> list[dict]:
        # Height of each layer above the soffit: the layers go inward from their mesh.
        return [
            {**r, "above_soffit_mm": r["from_face_mm"] if face == "bottom" else round(h - r["from_face_mm"])}
            for r in rows
            if "from_face_mm" in r
        ]

    strip_zones = _strip_zones(d)
    faces = []
    for key, lay in (d.get("layers") or {}).items():
        face, direction = key.split("_")
        # With column and field strips the designed bars are the strip design's rows (per station and
        # strip along the strips, per zone across them), not the cell zones.
        zones = strip_zones.get(key)
        if zones is None:
            zones = [
                {"x_m": z["x"], "y_m": z["y"], "label": z.get("label"), "layers": z.get("bar_layers") or []}
                for z in lay.get("zones") or []
            ]
        faces.append(
            {
                "face": face,
                "bars_along": direction.upper(),
                "cover_mm": lay.get("cover_mm"),
                "mesh": {
                    "diameter_mm": (lay.get("basic") or {}).get("phi"),
                    "spacing_mm": (lay.get("basic") or {}).get("spacing_mm"),
                    "layers": placed(face, lay.get("mesh_bar_layers") or []),
                },
                "zones": [{**z, "layers": placed(face, z["layers"])} for z in zones]
                + [{**z, "layers": placed(face, z["layers"])} for z in _punching_zones(d, face, direction)],
            }
        )
    return {
        "element": d["element"],
        **_frame(d),
        "thickness_mm": d.get("thickness_mm"),
        "level_m": d.get("level_m"),
        **_own_top(d),
        "box_m": d.get("box"),
        "voids": _voids(d.get("voids")),
        "construction_joints": joints_for_drawing(d),
        **_slab_check(d, piles),
        "faces": faces,
        "links": [
            {
                "x_m": z["x"],
                "y_m": z["y"],
                "diameter_mm": z.get("phi"),
                "sx_mm": z.get("sx_mm"),
                "sy_mm": z.get("sy_mm"),
            }
            for z in (d.get("shear") or {}).get("links") or []
        ],
        "manholes": [
            _manhole(m) for m in (d.get("openings") or {}).get("manholes") or [] if m.get("directions")
        ],
        "channels": [
            {
                **_room(c),
                "direction": c["direction"],
                "at_m": c["at_m"],
                "strip_mm": c["strip_mm"],
                "depth_mm": c["depth_total_mm"],
                "cover_mm": max(d.get("cover_top_mm") or 0, d.get("cover_bottom_mm") or 0),
            }
            for c in (d.get("openings") or {}).get("channels") or []
            if c.get("section")
        ],
    }


def _punching_zones(d: dict[str, Any], face: str, direction: str) -> list[dict]:
    """Bars added over pile heads for punching, on this face and direction: one rectangle per head,
    the bars' length along them and the width they are spread over across them."""
    out = []
    for b in d.get("punching_bars") or []:
        v = (b.get("directions") or {}).get(direction)
        if b.get("face") != face or not v:
            continue
        half_l, half_w = v["length_mm"] / 2000, b["width_mm"] / 2000
        for x, y in b["heads"]:
            hx, hy = (half_l, half_w) if direction == "x" else (half_w, half_l)
            out.append(
                {
                    "x_m": [round(x - hx, 3), round(x + hx, 3)],
                    "y_m": [round(y - hy, 3), round(y + hy, 3)],
                    "label": f"{v['label']} (punching, {b['pile']})",
                    "punching": True,
                    "layers": [
                        {
                            "layer": 9,
                            "text": f"{v['label']} (added for punching)",
                            "from_face_mm": v["from_face_mm"],
                            "as_mm2_per_m": v["as_mm2_per_m"],
                            "bars": [
                                {"diameter_mm": v["phi"], "spacing_mm": v["spacing_mm"], "kind": "punching"}
                            ],
                        }
                    ],
                }
            )
    return out


def _manhole(m: dict[str, Any]) -> dict[str, Any]:
    """An opening in the deck (plan, m) and its trimmer bars: for the bars along X and along Y, per face,
    the bars each side, their size and length (centred on the opening)."""
    return {
        "name": m["name"],
        "x_m": m["x"],
        "y_m": m["y"],
        "size_x_mm": m["size_x_mm"],
        "size_y_mm": m["size_y_mm"],
        "through": m["through"],
        "trimmers": {
            along: {
                face: {k: t[k] for k in ("count", "phi", "length_mm")} | {"strip_mm": dd["strip_mm"]}
                for face, t in dd["trimmers"].items()
            }
            for along, dd in m["directions"].items()
        },
        "diagonals": m["corners"],
    }


def _strip_zones(d: dict[str, Any]) -> dict[str, list[dict]]:
    """Zones of additional bars per layer from the strip design's rows: along the strips, one rectangle
    per station and strip (column strips centred on the pile lines, field strips between them); across
    them, each zone row's rectangle. Layers the strips do not cover are left out (the cell zones stand)."""
    sd = d.get("strip_design")
    if not sd or not sd.get("rows"):
        return {}
    box = d.get("box") or {}
    along, sign, origin = sd["along"], sd["sign"], sd["origin"]
    across = "Y" if along == "X" else "X"
    lines = sorted(sd.get("lines") or [])
    cw = sd.get("column_width_m") or 0.0
    lo, hi = (box.get(across) or [min(lines, default=0.0), max(lines, default=0.0)])[:2]
    if len(lines) > 1:
        # The field strips fill the gaps between the column strips (their design width is per metre),
        # and the outer column strips run on to the slab's edges: no part of the slab is left with the
        # mesh alone next to a strip that needs additional bars.
        column = [(c - cw / 2, c + cw / 2) for c in lines]
        column[0] = (min(lo, column[0][0]), column[0][1])
        column[-1] = (column[-1][0], max(hi, column[-1][1]))
        # Lines of piles closer than a column strip's width: their column strips overlap, and as the design
        # takes them (slabs.locate: a point within half a column strip of any line is column strip) they
        # are one column strip, with no field strip between (else each overlapping strip's bars would be
        # issued on top of the others').
        merged: list[tuple[float, float]] = []
        for a, b in column:
            if merged and a < merged[-1][1] + 0.1:  # (a gap under 100 mm holds no bar)
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        column = merged
        field = [(a[1], b[0]) for a, b in zip(column, column[1:], strict=False)]
    else:  # one line of piles: a field strip each side of it
        column = [(c - cw / 2, c + cw / 2) for c in lines]
        field = [(lo, lines[0] - cw / 2), (lines[0] + cw / 2, hi)] if lines else []
    strips = {"column": column, "field": field}
    out: dict[str, list[dict]] = {}
    for r in sd["rows"]:
        layer = r["layer"]
        out.setdefault(layer, [])
        if not r.get("additional_bars"):
            continue  # the mesh alone
        entry = {"label": r["bars"], "layers": r.get("bar_layers") or [], "row": r.get("key")}
        if r.get("strip") in ("column", "field"):
            entry["strip"] = r["strip"]
        if r.get("zone"):
            (x0, x1), (y0, y1) = r["zone"]
            out[layer].append({"x_m": [x0, x1], "y_m": [y0, y1], **entry})
            continue
        a, b = sorted(origin + sign * s for s in r["station"])
        for t0, t1 in strips.get(r.get("strip"), []):
            t0, t1 = max(t0, lo), min(t1, hi)
            if t1 <= t0:
                continue
            rect = {along: [round(a, 3), round(b, 3)], across: [round(t0, 3), round(t1, 3)]}
            out[layer].append({"x_m": rect["X"], "y_m": rect["Y"], **entry})
    return out


def _voids(v: dict[str, Any] | None) -> dict[str, Any] | None:
    """Circular voids for drawing: each void's axis (global, m), its diameter and depth below the top."""
    if not v or not v.get("positions"):
        return None
    return {
        "diameter_mm": v["diameter_mm"],
        "centre_below_top_mm": v["centre_depth_mm"],
        "along": v["along"],
        "from_m": v["run"][0],
        "to_m": v["run"][1],
        "positions_m": v["positions"],
    }


def _above_end(level: float | None, end: float | None, top: float | None = None) -> float | None:
    """A level (m) no lower than the bars' end ``end`` (the toe and its cover); a zone whose ``top`` is not
    above the end stays as it is."""
    if level is None or end is None or (top is not None and top <= end):
        return level
    return round(max(level, end), 3)


def _cut_length(length: float | None, bottom: float, end: float | None) -> float | None:
    """A bar's length (m) once its bottom (m) is raised to ``end``: to the cm below, so it stays clear."""
    if length is None or end is None or bottom >= end:
        return length
    return math.floor(round((length - (end - bottom)) * 100, 6)) / 100


def _single_run(p: dict[str, Any]) -> dict[str, Any]:
    """One run over the design length when the pile was not curtailed."""
    top, bottom = p["section"].get("head_level_m"), p["section"].get("toe_level_m")
    length = round(top - bottom, 2) if top is not None and bottom is not None else None
    rings = p["arrangement"]["rings"]
    above = p["section"].get("above_head_m") or [0.0] * len(rings)
    return {
        "top": top,
        "bottom": bottom,
        "cage": p["arrangement"],
        "lap_below_m": [0.0] * len(rings),
        "above_head_m": above,
        "bar_lengths_m": [None if length is None else round(length + a, 2) for a in above],
    }
