"""Run the element designs of a project against its checked workbook."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Collection
from dataclasses import replace
from typing import Any

from ..alignment import (
    corner_cuts,
    corner_zones,
    element_in_part,
    part_elements,
    section_parts,
    tag_part,
    trim_ends,
)
from ..axes import in_global_directions, infer_axes, needs_directions, set_signs
from ..drawn_inputs import in_use
from ..elements import ElementType
from ..forces import scale_forces
from ..geometry import elements_geometry, section_geometry
from ..importer import SheetData
from ..joints import restraint_length, section_joints, segment_lengths
from ..materials import SHEET_PILE_GRADES
from ..project import (
    ApproachSlabInput,
    BeamInput,
    CombiWallInput,
    DesignSettings,
    DiaphragmWallInput,
    PileInput,
    Section,
    SheetPileInput,
    SlabInput,
    SlabStrips,
    _now,
    with_project_grades,
)
from ..validation import ImportResult
from .approach import ELEMENT as APPROACH
from .approach import design_approach
from .beams import design_beam
from .combi import design_combi_wall, zone_share
from .construction_joints import add_weights, beam_lines, beam_top, for_beam, for_pile, for_slab
from .drawn_beams import check_beam
from .dwall_design import design_diaphragm_wall
from .edges import leave_out_outside
from .edges import note as edge_note
from .governing import steel_sets, uls_frame
from .peaks import treat_peaks
from .pile_heads import assumed_heads, plate_outside
from .piles import design_pile
from .slabs import design_slab_meshes
from .spw_design import design_spw
from .standard import MODES
from .standard import mark as mark_standard
from .stop import Stopped


def king_piles(section: Section, geometry: list[dict[str, Any]]) -> list[tuple[float, float, float]]:
    """Plan position and radius (m) of every combi wall king pile in the section's workbook."""
    out = []
    for g in geometry:
        el = section.elements.get(g["element"])
        if isinstance(el, CombiWallInput):
            out += [(x, y, el.tube_diameter / 2000) for x, y, *_ in g.get("lines") or []]
    return out


def factored_elements(section: Section, workbook: ImportResult) -> dict[str, dict[str, SheetData]]:
    """element -> combination -> sheet, with the section's load multipliers applied to the forces
    and only the results inside the section's working zone (and below a sheet pile wall's top level)."""
    out = {}
    for element, combos in workbook.elements().items():
        out[element] = {}
        for combo, sheet in combos.items():
            f = section.factor_for(sheet.name)
            frame = sheet.frame if f == 1.0 else scale_forces(sheet.frame, f)
            if section.has_zone and {"X", "Y"} <= set(frame.columns):
                frame = frame[section.in_zone(frame["X"], frame["Y"])]
            wall = section.elements.get(element)
            if isinstance(wall, SheetPileInput) and wall.top_level is not None and "Z" in frame.columns:
                frame = frame[frame["Z"] <= wall.top_level + 1e-6]  # above it: in the capping beam
            out[element][combo] = sheet if frame is sheet.frame else replace(sheet, frame=frame)
    return out


TWIN_M = 0.05  # pile nodes closer than this in plan are one pile (Plaxis twin nodes, e.g. 1 cm apart)


def _positions(sheets: dict[str, SheetData], outside: list[list[float]] | None = None) -> list[list[float]]:
    """X, Y of every pile of an element in the workbook, working zone or not; twin nodes a few cm apart
    are one pile, and the piles left out as outside the deck and beams are not counted."""
    seen: set[tuple[float, float]] = set()
    for sheet in sheets.values():
        if {"X", "Y"} <= set(sheet.frame.columns):
            seen |= set(map(tuple, sheet.frame[["X", "Y"]].round(2).to_numpy().tolist()))
    gone = {(round(x, 2), round(y, 2)) for x, y in outside or []}
    kept: list[tuple[float, float]] = []
    for p in sorted(seen - gone, key=lambda p: (p[1], p[0])):
        if all(math.hypot(p[0] - q[0], p[1] - q[1]) > TWIN_M for q in kept):
            kept.append(p)
    return [list(p) for p in kept]


def _multiplier_note(section: Section, sheets: dict[str, SheetData]) -> str | None:
    factored = [
        f"{c} ×{section.factor_for(s.name):g}" for c, s in sheets.items() if section.factor_for(s.name) != 1.0
    ]
    return "Load multipliers applied: " + ", ".join(factored) + "." if factored else None


def _vertical_note(name: str, wall: SheetPileInput, found: list[dict[str, Any]]) -> str | None:
    """A note when the upload check read the wall's other local axis as the vertical one."""
    local = next((a.get("local") or {} for a in found if a.get("element") == name), {})
    read = next((k for k, v in local.items() if v == "Z"), None)
    if read is None or read == wall.vertical_axis:
        return None
    return (
        f"The upload check reads local {read} as vertical (Sections tab, local axes), but the wall is set to "
        f"local {wall.vertical_axis}: set Vertical local axis to {read} if the check is right."
    )


def _zone_note(section: Section, trimmed: bool = True) -> str | None:
    cut = []
    if trimmed and section.end_trim > 0:
        cut.append(f"{section.end_trim:g} m at each end along the berth")
    if trimmed and section.side_trim > 0:
        cut.append(f"{section.side_trim:g} m at each side across the quay")
    trim = f"Results within {' and '.join(cut)} are not used (FE edges; Sections tab)." if cut else None
    if not section.has_zone:
        return trim
    parts = []
    for axis, lo, hi in (("X", section.x_min, section.x_max), ("Y", section.y_min, section.y_max)):
        if lo is not None or hi is not None:
            lo_s = "−∞" if lo is None else f"{lo:g}"
            hi_s = "∞" if hi is None else f"{hi:g}"
            parts.append(f"{axis} {lo_s} to {hi_s} m")
    zone = f"Working zone {', '.join(parts)}: results outside it are not used."
    return zone if trim is None else f"{zone} {trim}"


def _peak_note(section: Section, peaks: list[dict]) -> str | None:
    if not peaks:
        return None
    left = sum(p["treatment"] == "left out" for p in peaks)
    how = "averaged with the nodes either side" if section.peaks == "average" else "used as they are"
    text = f"{len(peaks)} isolated peak(s) above {section.peak_ratio:g}× their neighbours, {how}"
    return text + (f"; {left} left out." if left else ".")


def combi_bands(wall: dict[str, Any], positions: list[list[float]]) -> list[list[float]]:
    """[x, y, z, utilisation] per king pile and 0.5 m band: the infill's or the tube's, whichever is higher.

    Below the infill only the tube works; its utilisation is per level, the same at every king pile.
    """
    tube = {float(q["z"]): float(q["util"]) for q in wall["tube"].get("profile") or []}
    out: dict[tuple[float, float, float], float] = {}
    for x, y, z, u in wall["infill"].get("bands") or []:
        out[(x, y, z)] = max(u, tube.get(z, 0.0))
    for x, y in positions:
        for z, u in tube.items():
            out.setdefault((x, y, z), u)
    return [[x, y, z, round(u, 3)] for (x, y, z), u in out.items()]


def along_axis(section: Section) -> str:
    slab = next((e for e in section.elements.values() if isinstance(e, SlabInput)), None)
    return "X" if slab is not None and slab.strip_direction == "Y" else "Y"


def section_alignment(
    section: Section, sheets: dict[str, dict[str, SheetData]]
) -> tuple[list, dict[str, Any]]:
    """The parts the section's slabs and beams are designed in (none for a straight berth), from its
    results as designed (multipliers and working zone applied)."""
    return section_parts(section.alignment, sheets, along_axis(section))


def with_main_bars(settings: DesignSettings, element: Any) -> DesignSettings:
    """The design settings with the element's own main bar sizes, when it has them."""
    own = getattr(element, "main_bars", None)
    if not own:
        return settings
    bars = settings.reinforcement.model_copy(update={"bar_diameters": sorted(set(own))})
    return settings.model_copy(update={"reinforcement": bars})


def run_section(
    settings: DesignSettings,
    section: Section,
    workbook: ImportResult,
    progress: Callable[[float, str], None] | None = None,
    only: Collection[str] | None = None,
    deadline: float | None = None,
    approach: ApproachSlabInput | None = None,
    furniture_at: Callable[[float], list[dict[str, Any]]] | None = None,
    mode: str = "detailed",
) -> dict[str, Any]:
    """Design the piles, combi walls and beams of one section; pick the sheet pile wall's governing sets.
    ``progress(fraction, step)`` is told as each element is started. ``only``: design just these
    elements. ``deadline`` (``time.monotonic()``): start no element after it (at least one is done);
    the rest are listed in ``left``, the ones done in ``designed``. ``approach``: the project's approach
    slab, designed as the element "Approach Slab" with its ledge on the rear beam, whose load and
    torque the rear beam takes too. ``mode``: "detailed" or "standard": the same design, Standard marked as
    having no drawings, AdSec files or clash checks (see design/standard.py)."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    started: list[str] = []
    handled: list[str] = []
    left: list[str] = []
    on: list[str] = []  # the element being designed, if any

    def tick(name: str) -> None:
        on.clear()
        if progress:
            progress(
                len(started) / max(len(only) if only is not None else len(section.elements), 1),
                f"Designing {name}",
            )
        started.append(name)
        on.append(name)

    def take(name: str) -> bool:
        if only is not None and name not in only:
            return False
        if deadline is not None and handled and time.monotonic() > deadline:
            left.append(name)
            return False
        handled.append(name)
        return True

    out: dict[str, Any] = {k: [] for k in (*RESULT_KINDS, "skipped")}
    out |= {"alignment": None, "joints": None, "end_trim": None, "outside": None}
    stopped = False
    section, heads = assumed_heads(section, workbook)
    try:
        _design(settings, section, workbook, approach, furniture_at, tick, take, out, only=only)
        on.clear()
    except Stopped:
        # Stop pressed: the elements finished so far keep their results; the one under way is dropped.
        stopped = True
        for kind in RESULT_KINDS:
            out[kind] = [e for e in out[kind] if e.get("element") not in on]
        found = {e.get("element") for kind in RESULT_KINDS for e in out[kind]}
        said = {m.split(":")[0] for m in out["skipped"]}
        unfinished = [n for n in handled if n in on or not (n in started or n in found or n in said)]
        handled[:] = [n for n in handled if n not in unfinished]
        left[:0] = unfinished
    except Exception as e:
        if on:
            e.triton_element = on[0]  # named in the error the page shows (errors.py)
        raise
    for e in out["piles"]:
        if e.get("element") in heads:
            e.setdefault("notes", []).append(heads[e["element"]])
    if mode == "standard":
        for kind in RESULT_KINDS:
            for e in out[kind]:
                mark_standard(kind, e)
    result = {
        "run_at": _now(),
        "mode": mode,
        **{k: out[k] for k in RESULT_KINDS},
        "alignment": out["alignment"] or {"parts": [], "points": []},
        "joints": out["joints"],
        "end_trim": out["end_trim"],
        "outside": out["outside"],
        "skipped": out["skipped"],
        "designed": handled,
        "left": left,
        "working_zone": any(
            v is not None for v in (section.x_min, section.x_max, section.y_min, section.y_max)
        ),
    }
    if stopped:
        result["stopped"] = True
        if out["alignment"] is None:  # not reached: the earlier layout stays
            del result["alignment"], result["joints"]
    return result


RESULT_KINDS = (
    "piles",
    "combi_walls",
    "sheet_pile_walls",
    "diaphragm_walls",
    "beams",
    "slabs",
    "approach_slabs",
)


def _design(
    settings: DesignSettings,
    section: Section,
    workbook: ImportResult,
    approach: ApproachSlabInput | None,
    furniture_at: Callable[[float], list[dict[str, Any]]] | None,
    tick: Callable[[str], None],
    take: Callable[[str], bool],
    found_so_far: dict[str, Any],
    standard: bool = False,
    only: list[str] | None = None,
) -> None:
    """run_section's work, element by element, into ``found_so_far`` as it goes (a Stop keeps it)."""
    raw = workbook.elements()
    sheets = factored_elements(section, workbook)
    # The berth's line and parts from the whole model, before its ends are trimmed.
    line = section_alignment(section, sheets)
    # Piles and walls standing outside the model's deck and beams belong to nothing designed: left out
    # (judged against the whole deck and beams, before their ends are trimmed).
    sheets, outside = leave_out_outside(sheets)
    found_so_far["outside"] = outside
    outside_notes = dict(zip(outside or {}, edge_note(outside), strict=True))
    if section.end_trim > 0 or section.side_trim > 0:
        # The FE edges: results near each element's ends along the berth (round a corner) and its sides
        # across the quay are left out.
        pile_names = {n for n, e in section.elements.items() if isinstance(e, PileInput)}
        sheets, trimmed = trim_ends(
            sheets,
            line[1].get("points"),
            along_axis(section),
            section.end_trim,
            pile_names,
            section.side_trim,
        )
        found_so_far["end_trim"] = trimmed
    known = {s.name for s in workbook.sheets}
    missing = sorted({n for r in section.load_factors for n in r.sheets} - known)
    excluded = set(section.excluded_peaks)
    piles, walls, skipped = found_so_far["piles"], found_so_far["combi_walls"], found_so_far["skipped"]
    for name, element in section.elements.items():
        if not isinstance(element, PileInput | CombiWallInput) or not take(name):
            continue
        if name not in sheets or all(s.frame.empty for s in sheets[name].values()):
            where = " inside the working zone" if name in sheets else ""
            skipped.append(f"{name}: no usable results in the workbook{where}.")
            continue
        top = element.top_level_to_ignore if isinstance(element, CombiWallInput) else element.head_level
        if top is not None:
            top += settings.results_into_connection / 1e3
        tick(name)
        own, peaks = treat_peaks(name, sheets[name], section.peaks, section.peak_ratio, excluded, top)
        zone = _zone_note(section, trimmed=isinstance(element, CombiWallInput))
        notes = [_multiplier_note(section, own), zone, _peak_note(section, peaks)]
        notes = [n for n in notes if n]
        positions = _positions(raw.get(name, {}), ((outside or {}).get(name) or {}).get("piles"))
        count = element.count or len(positions) or 1
        if isinstance(element, CombiWallInput):
            wall = design_combi_wall(
                name,
                element,
                with_main_bars(settings, element),
                own,
                section.user_cages.get(name),
                standard,
                in_use(section.drawn, name),
            )
            wall["notes"][:0] = notes
            wall["peaks"] = peaks
            # The infill's moments are its share of the Plaxis ones, the share of the peak's zone.
            wall["infill"]["peaks"] = [
                {
                    **q,
                    "M_kNm": round(q["M_kNm"] * share, 1),
                    "neighbours_M_kNm": round(q["neighbours_M_kNm"] * share, 1),
                }
                for q in peaks
                for share in [1 - zone_share(wall, q["z"])]
            ]
            wall["bands"] = combi_bands(wall, positions)
            wall["tension"] = wall["infill"].get("tension") or {}
            wall["positions"] = wall["infill"]["positions"] = positions
            wall["count"] = wall["infill"]["count"] = count
            if (wall["infill"].get("steel") or {}).get("total_kg") is not None:
                wall["infill"]["steel"]["element_total_t"] = round(
                    wall["infill"]["steel"]["total_kg"] * count / 1000, 2
                )
            walls.append(wall)
            continue
        d = design_pile(
            name,
            element,
            with_main_bars(settings, element),
            own,
            section.user_cages.get(name),
            standard,
            in_use(section.drawn, name),
        )
        d.notes[:0] = notes
        out = d.to_dict()
        out["peaks"] = peaks
        out["positions"] = positions
        out["count"] = count
        if not standard:
            out["construction_joints"] = add_weights(for_pile(name, element, settings, own, out), count)
        steel = out.get("steel") or {}
        if steel.get("total_kg") is not None:
            out["steel"]["element_total_t"] = round(steel["total_kg"] * count / 1000, 2)
        piles.append(out)
    spws = found_so_far["sheet_pile_walls"]
    geometry = None
    for name, combos in sheets.items():
        if not any(s.parsed and s.parsed.spec.type is ElementType.SHEET_PILE_WALL for s in combos.values()):
            continue
        if not take(name):
            continue
        sets = steel_sets(uls_frame(combos), "plate")
        if not sets["rows"]:
            where = " inside the working zone" if section.has_zone else ""
            skipped.append(f"{name}: no usable results in the workbook{where}.")
            continue
        z = [
            float(v)
            for sh in combos.values()
            if not sh.frame.empty
            for v in (sh.frame["Z"].min(), sh.frame["Z"].max())
        ]
        entry = {
            "element": name,
            "kind": "sheet_pile_wall",
            "governing_sets": sets,
            "length_m": round(max(z) - min(z), 2) if z else None,
        }
        wall = section.elements.get(name)
        if isinstance(wall, SheetPileInput):
            tick(name)
            fy = SHEET_PILE_GRADES[wall.steel or settings.materials.sheet_pile_steel]
            if geometry is None:
                geometry = section_geometry(workbook)
            entry["design"] = design_spw(
                name,
                wall,
                fy,
                combos,
                king_piles(section, geometry),
                vertical=wall.vertical_axis,
            )
            entry["notes"] = [
                n
                for n in (
                    _multiplier_note(section, combos),
                    _zone_note(section),
                    _vertical_note(name, wall, getattr(workbook, "axes", None) or []),
                )
                if n
            ]
        spws.append(entry)
    for name, element in section.elements.items():
        if isinstance(element, SheetPileInput) and name not in sheets and take(name):
            skipped.append(f"{name}: no usable results in the workbook.")
    dwalls = found_so_far["diaphragm_walls"]
    for name, element in section.elements.items():
        if not isinstance(element, DiaphragmWallInput) or not take(name):
            continue
        combos = sheets.get(name) or {}
        if not combos or all(s.frame.empty for s in combos.values()):
            where = " inside the working zone" if name in sheets else ""
            skipped.append(f"{name}: no usable results in the workbook{where}.")
            continue
        tick(name)
        wall = with_project_grades(element, settings.materials, settings.durability)
        d = design_diaphragm_wall(name, wall, settings, combos, in_use(section.drawn, name))
        if d is None:
            skipped.append(f"{name}: no usable results in the workbook.")
            continue
        notes = [n for n in (_multiplier_note(section, combos), _zone_note(section)) if n]
        dwalls.append(
            {
                "element": name,
                "kind": "diaphragm_wall",
                "design": d,
                "notes": notes,
                "utilisation": d["uf"],
                "passed": d["ok"],
                "steel": d["steel"],
                "count": d["count"],
                "length_m": d["height"],
                **{k: d.pop(k) for k in ("drawn", "user_set", "failure") if k in d},
            }
        )
    beams = found_so_far["beams"]
    found = getattr(workbook, "axes", None) or []
    # The beams and slabs this run may design (taken one by one below, when their turn comes: taking
    # them here listed them as designed in a step that ran out of time before reaching them).
    plates = [
        n
        for n, e in section.elements.items()
        if isinstance(e, (BeamInput, SlabInput)) and (only is None or n in only)
    ]
    if settings.plate_positive_moment == "auto" and any(
        a["kind"] == "plate" and a["element"] in plates and "positive" not in a for a in found
    ):
        found = infer_axes(workbook.elements())[0]  # read before Triton read the sign
    elif needs_directions(found, plates):
        found = infer_axes(workbook.elements())[0]  # read before Triton read which way the axes point
    if plates:
        # Every plate as if its local axes pointed along +X and +Y, before anything is turned.
        by_name = {a["element"]: a for a in found if a["kind"] == "plate"}
        sheets = {n: in_global_directions(c, by_name.get(n)) if n in plates else c for n, c in sheets.items()}
    axes = {a["element"]: a.get("local") for a in found}
    signs = set_signs({a["element"]: a for a in found if a["kind"] == "plate"}, section.elements, settings)
    parts, alignment = line if plates else ([], {"parts": [], "points": []})
    joints = (
        section_joints(settings, section, raw, parts, along_axis(section), furniture_at) if plates else None
    )
    found_so_far["alignment"], found_so_far["joints"] = alignment, joints
    use_joints = bool(joints and joints.get("segments") and settings.joints.use_in_restraint)

    def with_joints(element: Any, part: Any) -> tuple[Any, list[float]]:
        """The element with its length between movement joints from the joint layout, and the segment
        lengths its part of the berth runs through."""
        if not use_joints:
            return element, []
        index = part.index if part is not None else None
        length = restraint_length(joints, index)
        if not length:
            return element, []
        return element.model_copy(update={"joint_spacing": length}), segment_lengths(joints, index)

    def joint_note(element: Any, length: float) -> str:
        return (
            f"Restraint: {length:.1f} m between movement joints, the longest segment of the expansion "
            f"joint layout (Design settings; the element's own {element.joint_spacing:g} m is not used)."
        )

    # Per part: every element's results inside it, turned onto the quay's axis, and their geometry.
    views: list[tuple[Any, dict[str, dict[str, SheetData]], list[dict[str, Any]]]] = []
    if parts:
        for part in parts:
            own = part_elements(sheets, parts, part, axes)
            views.append((part, own, elements_geometry(own)))

    def runs(name: str) -> list[tuple[Any, dict[str, SheetData], list[dict[str, Any]], str]]:
        """(part, the element's sheets, geometry, choice key) for each part the element is in."""
        nonlocal geometry
        if not parts:
            if geometry is None:
                geometry = section_geometry(workbook)
            own = {c: s for c, s in sheets[name].items() if not s.frame.empty}
            return [(None, own, geometry, name)]
        out = []
        for part, own_all, geo in views:
            own = {c: s for c, s in (own_all.get(name) or {}).items() if not s.frame.empty}
            if own:
                out.append((part, own, geo, f"{name} · {part.name}" if len(parts) > 1 else name))
        return out

    def piles_in(around: dict[str, dict[str, SheetData]]) -> dict[str, dict[str, SheetData]]:
        return {n: around[n] for n, e in section.elements.items() if isinstance(e, PileInput) and n in around}

    def slab_runs(name: str, element: SlabInput) -> list[tuple]:
        """runs() with each part's pile sheets, and, when the slab's corner zone is designed on its
        own, each part without its corner zones and then each corner zone side by side (the corner
        index; None for a part)."""
        if not parts or element.corner_zone != "own" or len(parts) < 2:
            return [
                (part, own, geo, key, piles_in(views[part.index][1] if part else sheets), None)
                for part, own, geo, key in runs(name)
            ]
        length = element.corner_zone_length
        # Where each part's strips stop: from the whole deck, the same for its piles.
        first = next(
            sh.frame for sh in sheets[name].values() if not sh.frame.empty
        )  # every combination: the same nodes
        cuts = corner_cuts(parts, first["X"].to_numpy(float), first["Y"].to_numpy(float), length)
        pile_names = {
            n: sheets[n] for n, e in section.elements.items() if isinstance(e, PileInput) and n in sheets
        }
        out = []
        pieces = [(p, None) for p in parts]
        pieces += [(parts[k + i], k) for k in range(len(parts) - 1) for i in (0, 1)]
        for part, zone in pieces:
            want = -1 if zone is None else zone

            def keep(x, y, want=want):
                return corner_zones(parts, x, y, length, cuts) == want

            own = part_elements({name: sheets[name]}, parts, part, axes, keep).get(name) or {}
            own = {c: sh for c, sh in own.items() if not sh.frame.empty}
            if not own:
                continue
            if zone is None:
                key = f"{name} · {part.name}"
            else:
                corner = "Corner" if len(parts) == 2 else f"Corner {zone + 1}"
                key = f"{name} · {corner}, {part.name} side"
            piles = part_elements(pile_names, parts, part, axes, keep)
            out.append((part, own, views[part.index][2], key, piles, zone))
        return out

    def corner_note(element: SlabInput, part: Any, zone: int | None, n: int) -> str:
        if zone is None:
            return (
                f"Corner zone designed on its own (slab setting): this part's strips stop on a line square "
                f"across the deck, {element.corner_zone_length:g} m short of the corner's wedge (the deck "
                "past the square line through the back end of the line halving the corner, or through the "
                "corner itself when that is nearer). The wedge and those metres are designed on their own."
            )
        return (
            f"Corner zone{'' if n == 2 else f' {zone + 1}'}, {part.name}'s side: the deck from where "
            f"{part.name}'s strips stop ({element.corner_zone_length:g} m short of the corner's wedge) "
            "to the line halving the corner, designed per 1 m cell "
            f"(no strips) in {part.name}'s bar directions, its moments resolved into them."
        )

    rear = next(
        (e for e in section.elements.values() if isinstance(e, BeamInput) and e.kind == "rear_beam"), None
    )
    approach_design = None
    if approach is not None:
        approach_design = design_approach(approach, settings, rear)
    for name, element in section.elements.items():
        if not isinstance(element, BeamInput) or not take(name):
            continue
        if name not in sheets or all(s.frame.empty for s in sheets[name].values()):
            where = " inside the working zone" if name in sheets else ""
            skipped.append(f"{name}: no usable results in the workbook{where}.")
            continue
        tick(name)
        for part, own, geo, key in runs(name):
            placed, lengths = with_joints(element, part)
            shown = in_use(section.drawn, key, name)
            args = (
                name,
                placed,
                with_main_bars(settings, element),
                own,
                geo,
                section.elements,
                axes.get(name),
            )
            more = {
                "sign": signs.get(name),
                "joint_lengths": lengths,
                "ledge": (approach_design or {}).get("ledge") if element.kind == "rear_beam" else None,
                "standard": standard,
            }
            if shown is not None:
                b = check_beam(shown, *args, **more)
            else:
                b = design_beam(*args, section.beam_cages.get(key), **more)
            b["notes"][:0] = [n for n in (_multiplier_note(section, own), _zone_note(section)) if n]
            if element.top_level is not None:
                b["top_level_m"] = element.top_level  # its own top of concrete: drawings, bar file, clashes
                if (outside := plate_outside(b.get("level_m"), element.top_level, element.depth)) is not None:
                    b["notes"].append(outside)
            if lengths and element.restraint_factor is None:
                b["notes"].append(joint_note(element, placed.joint_spacing))
            if lengths and isinstance(b.get("restraint"), dict):  # none: no ULS results, or no bars fit
                b["restraint"]["length_from"] = "expansion joints"
            if element.construction_joints and not standard:
                top = beam_top(
                    section.clashes,
                    name,
                    b.get("level_m") or 0.0,
                    float(b.get("depth_mm") or 0),
                    element.top_level,
                )
                b["construction_joints"] = add_weights(
                    for_beam(
                        name,
                        element,
                        settings,
                        own,
                        geo,
                        section.elements,
                        axes.get(name),
                        signs.get(name),
                        b,
                        top,
                    )
                )
            beams.append(b if part is None else tag_part(b, part, parts))
    slabs = found_so_far["slabs"]
    for name, element in section.elements.items():
        if not isinstance(element, SlabInput) or not take(name):
            continue
        if name not in sheets or all(s.frame.empty for s in sheets[name].values()):
            where = " inside the working zone" if name in sheets else ""
            skipped.append(f"{name}: no usable results in the workbook{where}.")
            continue
        tick(name)
        pieces = slab_runs(name, element)
        # A corner berth in strips: every part on the same stations (the stations are distances from the
        # front wall line, the same across every part), unless the user set a part's own on the Design
        # tab. They come from the slab's inputs, else the first part whose stations the user set, else
        # the part that is not turned (or the longest) with its automatic stations, designed first.
        whole = [i for i, q in enumerate(pieces) if q[0] is not None and q[5] is None]
        ref, shared = None, None
        if len(whole) > 1 and element.strips == "column_and_field" and not element.stations:
            saved = [i for i in whole if (section.slab_strips.get(pieces[i][3]) or SlabStrips()).stations]
            if saved:
                ref = min(saved, key=lambda i: (pieces[i][0].turned, pieces[i][0].index))
                shared = (list(section.slab_strips[pieces[ref][3]].stations or []), pieces[ref][0].name, True)
            else:
                ref = min(whole, key=lambda i: (pieces[i][0].turned, -pieces[i][0].length))
        order = sorted(range(len(pieces)), key=lambda i: i != ref)
        designed: dict[int, dict[str, Any]] = {}
        for i in order:
            part, own, geo, key, pile_sheets, zone = pieces[i]
            choice = section.slab_strips.get(key)
            # A mesh spacing given for the whole slab (a comparison's) holds for every part without its own.
            overall = section.slab_strips.get(name) if key != name else None
            if overall is not None and overall.spacing and not (choice and choice.spacing):
                choice = (choice or SlabStrips()).model_copy(update={"spacing": overall.spacing})
            follows = None
            if shared is not None and i in whole and i != ref and not (choice and choice.stations):
                choice = (choice or SlabStrips()).model_copy(update={"stations": shared[0]})
                follows = shared
            around = views[part.index][1] if part else sheets
            placed, lengths = with_joints(element, part)
            if zone is not None:
                placed = placed.model_copy(update={"strips": "uniform"})
            d = design_slab_meshes(
                name,
                element_in_part(placed, part),
                with_main_bars(settings, element),
                own,
                geo,
                section.elements,
                axes.get(name),
                pile_sheets,
                choice,
                signs.get(name),
                standard,
                in_use(section.drawn, key, name),
            )
            d["notes"][:0] = [n for n in (_multiplier_note(section, own), _zone_note(section)) if n]
            if element.top_level is not None:
                d["top_level_m"] = element.top_level  # its own top of concrete: drawings, bar file, clashes
                if (
                    outside := plate_outside(d.get("level_m"), element.top_level, element.thickness)
                ) is not None:
                    d["notes"].append(outside)
            sd = d.get("strip_design") or {}
            if i == ref and shared is None and sd.get("stations"):
                shared = ([float(b) for b in sd["stations"][1:-1]], part.name, False)
            if follows is not None and sd:
                sd["stations_from"] = follows[1]
                d["notes"].insert(
                    0,
                    f"Stations: the same as {follows[1]}'s ("
                    + ("set on the Design tab" if follows[2] else "automatic, from its rows of piles")
                    + "), so every part of the corner has the same stations. Set this part's own on the "
                    "Design tab to change them here only.",
                )
            if element.construction_joints and not standard:
                lines = beam_lines(around, section.elements, axes)
                d["construction_joints"] = add_weights(
                    for_slab(name, element, settings, own, axes.get(name), signs.get(name), d, lines)
                )
            if lengths:
                if element.restraint_check != "off" and element.restraint_factor is None:
                    d["notes"].append(joint_note(element, placed.joint_spacing))
                if isinstance(d.get("restraint"), dict):
                    d["restraint"]["length_from"] = "expansion joints"
            if part is not None and element.corner_zone == "own" and len(parts) > 1:
                d["notes"].insert(0, corner_note(element, part, zone, len(parts)))
            d = d if part is None else tag_part(d, part, parts)
            if zone is not None:
                d["key"] = key
                d["part"] = {
                    **d["part"],
                    "name": key.split(" · ", 1)[1],
                    "length_m": element.corner_zone_length,
                }
                d["corner_zone"] = {
                    "corner": zone + 1,
                    "side": part.name,
                    "length_m": element.corner_zone_length,
                }
            elif part is not None and element.corner_zone == "own" and len(parts) > 1 and sd:
                sd["corner_zone_m"] = (
                    element.corner_zone_length
                )  # left out of the strips, designed on its own
            designed[i] = d
        slabs.extend(designed[i] for i in range(len(pieces)))
    approach_slabs = found_so_far["approach_slabs"]
    if approach_design is not None and take(APPROACH):
        tick(APPROACH)
        approach_slabs.append(approach_design)
    if missing:
        skipped.append(f"Load multiplier sheets not in the workbook: {', '.join(missing)}.")
    for kind in ("piles", "combi_walls", "sheet_pile_walls", "diaphragm_walls"):
        for e in found_so_far[kind]:
            if e.get("element") in outside_notes:
                e.setdefault("notes", []).append(outside_notes[e["element"]])
    _where(found_so_far, sheets, section.load_factors)


def _where(found: dict[str, Any], sheets: dict[str, Any], factors: list[Any]) -> None:
    """Where each governing load came from (governing3d.where). Display only: a failure here never stops
    a design."""
    from ..governing3d import where

    try:
        where(found, sheets, factors)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("could not place the governing loads")
