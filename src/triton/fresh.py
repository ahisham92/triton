"""Whether a section's results still match its inputs.

A design records a fingerprint of everything it was run from: the project's design settings, the
section's working zone and peak handling, each element, the load multipliers, the sheet mapping
and the workbook. When any of them changes afterwards, the results are flagged as out of date,
naming what changed, until the section is designed again.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any

from .furniture_inputs import costing_left_out
from .project import (
    BeamInput,
    CombiWallInput,
    DiaphragmWallInput,
    PileInput,
    Project,
    Section,
    SheetPileInput,
    SlabInput,
)

_SECTION_OWN = {
    "id",
    "name",
    "locked",
    "elements",
    "load_factors",
    "sheet_map",
    "costing",
    "combinations",
    "combination_map",
    "review",
    "user_cages",
    "beam_cages",
    "slab_strips",
    "drawn",
    "clashes",
    "checks",
    "furniture",
    "displacements",
    "deflection",
    "joints",
    "site",
    "existing",
    "sequence",
    "location",
    "drawings_raise",  # the drawings' levels only: never a design input
}


def _furniture_spots(project: Project, section: Section) -> list | None:
    """The quay furniture's positions the joints keep clear of (the joints set the restraint length)."""
    from .furniture import nominal

    if section.joints.furniture:
        return None  # positions given for the section, already in its joints
    # The joints are laid only along the section's own runs, never the Costing berth length
    # (Ahmed, 2026-09-27).
    berth = sum(section.joints.runs) or 0.0
    return nominal(project.furniture, section.furniture, berth) or None


# Costing items added to the defaults with the Furniture tab.
_NEW = {"Ladders", "Storm pins", "Crane stoppers", "Crane tie-downs"}


def _hash(value: Any) -> str:
    return hashlib.sha1(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:12]


APPROACH = "Approach Slab"


def names(project: Project, section: Section) -> list[str]:
    """Every element the section designs: its own, and the project's approach slab when it has one."""
    return list(section.elements) + ([APPROACH] if project.approach is not None else [])


def _rear_beam(section: Section) -> Any:
    return next((e for e in section.elements.values() if getattr(e, "kind", None) == "rear_beam"), None)


def _plate_tops(section: Section) -> dict[str, list[float]]:
    """The decks and beams with their own top of concrete level, with their thickness or depth: a pile with
    no top level of its own takes its top level from the one over it, that level less that thickness or
    depth (design/pile_heads.py), so a change in either moves the pile head."""
    return {
        n: [e.top_level, e.thickness if isinstance(e, SlabInput) else e.depth]
        for n, e in section.elements.items()
        if isinstance(e, BeamInput | SlabInput) and e.top_level is not None
    }


def _settings_left_out(project: Project) -> dict:
    """Design settings the fingerprint leaves out: joints (their own part), and settings added later
    while they are empty, so designs run before they existed stay fresh."""
    out: dict = {"joints": True, "construction_joints": True}  # the latter in the elements' own parts
    if project.design.reinforcement.slab_min_bar_spacing is None:
        out["reinforcement"] = {"slab_min_bar_spacing"}
    if off := {k for k in ("shift_rule", "min_eccentricity") if not getattr(project.design.piles, k)}:
        out["piles"] = off
    if project.design.partial_factors.national_annex == "eurocode":
        out["partial_factors"] = {"national_annex"}
    return out


SLAB_BARS_RULE = "additional bars inside the mesh"
SLAB_ADSEC_RULE = "deck strength counts the compression bars; crack width by AdSec's outer-layer method"
SLAB_SECOND_PASS_RULE = "deck strips failing the check with both faces' bars get more bars"
SLAB_Y_DEPTH_RULE = "the Y bars sit inside the X layer's largest bar, not their own size"
PILE_LINKS_RULE = "pile links: pitch 100, 150 or 200; least link steel of the sizes that pass"
PILE_TOP_RULE = "forces at the pile top level itself, between the Plaxis points"
PILE_OWN_CAGE_RULE = "a cage set by the user is the one at the pile head, never a lighter one"
BEAM_BARS_RULE = "beam bars: even, top as many as bottom; layers behind: same count, half or 2"
PLATE_CHECK_RULE = (
    "independent check: plate axis directions, bar depths of shear and punching, layers in cracks"
)
JOINT_CHECK_RULE = "independent check: every pile at a joint, the largest shear shown, torsion in beam joints"
WALL_CHECK_RULE = "independent check: horizontal bars and shared nodes counted in the result"
SLAB_LEVELS_RULE = "X and Y layers lie on one another, never at the same depth"
MATCHING_RULE = "N, V, M and T checked together act at one place in one combination"
SPW_SHARED_NODE_RULE = (
    "sheet pile walls: a node shared by two plates keeps each plate's result; a lone node's moment slope "
    "from its nearest neighbour; k2 1.11 for class 1 and 2 Z-piles"
)
BEAM_N_RULE = "beam N: the peak node's own N x the design width, as the office sheets"


def fingerprint(project: Project, section: Section, workbook: dict[str, Any] | None) -> dict[str, str]:
    """What the design of a section depends on, part by part, as short hashes."""
    parts = {
        "design settings": _hash(project.design.model_dump(mode="json", exclude=_settings_left_out(project))),
        # No edge left out (0): the hash it had before the settings existed. The 2 m along the berth
        # every section has by default (Ahmed, 2026-09-25) asks sections designed before for a redesign.
        "working zone and peaks": _hash(
            section.model_dump(
                mode="json",
                exclude=_SECTION_OWN | {k for k in ("end_trim", "side_trim") if not getattr(section, k)},
            )
        ),
        # A multiplier's note does not change the results, so it is blanked (Ahmed, 2026-09-27). Empty
        # notes hash as they did before.
        "load multipliers": _hash([{**f.model_dump(mode="json"), "note": ""} for f in section.load_factors]),
        "sheet mapping": _hash({k: v.model_dump(mode="json") for k, v in section.sheet_map.items()}),
        "load combinations": _hash([section.combinations, section.combination_map]),
        "reviewed warnings": _hash(sorted(section.review.items())),
        "workbook": _hash([(workbook or {}).get(k) for k in ("version", "uploaded_at")]),
    }
    joints = project.design.joints
    plates = any(isinstance(e, (BeamInput, SlabInput)) for e in section.elements.values())
    if joints.use_in_restraint and plates:
        # The joint layout sets the beams' and slabs' restraint length: its rules, the section's runs
        # and the furniture priced each. A section with no beam or slab does not use it, so its
        # costing stays out of the design. The berth length on the Costing tab no longer lays the
        # joints (Ahmed, 2026-09-27), so it is left out; the None in its place keeps earlier hashes.
        c = section.costing
        # Items with no berth place nothing; those added to the defaults later then keep earlier hashes.
        berth = sum(section.joints.runs)
        parts[JOINTS] = _hash(
            [
                joints.model_dump(mode="json"),
                section.joints.model_dump(mode="json"),
                None,
                [
                    i.model_dump(mode="json")
                    for i in c.items
                    if i.unit == "each"
                    and (berth or i.name not in _NEW)
                    and i.name.strip().lower() not in costing_left_out(section.furniture)
                ],
            ]
            # Only when the Furniture tab places something, so earlier designs keep their hash.
            + ([spots] if (spots := _furniture_spots(project, section)) else [])
        )
    tops = _plate_tops(section)
    for name, element in section.elements.items():
        cage = section.user_cages.get(name) or section.beam_cages.get(name) or section.slab_strips.get(name)
        own = element.model_dump(mode="json")
        if own.get("top_level") is None and isinstance(element, BeamInput | SlabInput):
            own.pop("top_level", None)  # from the plate: designs made before it keep their hash
        own_keys = ("rooms", "manholes", "channels", "construction_joints", "punching_piles")
        for key in own_keys + ("link_size", "link_spacing", "station_thicknesses"):
            if not own.get(key):
                own.pop(key, None)  # none: the fingerprint it had before these existed
        for z in own.get("corrosion_zones") or []:
            if z.get("land") is None:
                z.pop("land", None)  # no land side: walls stored before it keep their hash
        if own.get("target_utilisation") == 1.0:
            own.pop("target_utilisation")  # the default: designs made before it keep their hash
        if own.get("link_utilisation") == 1.0:
            own.pop("link_utilisation")
        if not own.get("main_bars"):
            own.pop("main_bars", None)
        if own.get("positive_moment") == "project":
            own.pop("positive_moment")
        if own.get("corner_zone") == "strips":
            own.pop("corner_zone")  # the default: slabs designed before it keep their hash
            own.pop("corner_zone_length", None)  # read only when the corner zone is on its own
        if own.get("spikes") == "keep":
            own.pop("spikes")  # the default: beams designed before it keep their hash
            own.pop("spike_ratio", None)  # read only when spikes are removed
        if own.get("construction_joints"):
            own["construction_joint_rules"] = project.design.construction_joints.model_dump(mode="json")
            own["construction_joint_check"] = JOINT_CHECK_RULE  # elements with a joint: one redesign
        if own.get("vertical_axis") == "1":
            own.pop("vertical_axis")  # the default: walls designed before it keep their hash
        if own.get("along_wall") == "shown":
            own.pop("along_wall")  # the default: walls designed before it keep their hash
        if own.get("beta_b") == 0.8 and own.get("beta_d") == 0.55:
            own.pop("beta_b")  # the defaults (U-piles only): walls designed before them keep their hash
            own.pop("beta_d")
        # tube_forces stays in the hash: corresponding values (2026-12-30) redesign every combi wall once.
        if own.get("punching_fix") == "bars":
            own.pop("punching_fix")  # the default: designs made before it keep their hash
        if own.get("punching_per") == "type":
            own.pop("punching_per")  # the default: older results are unified when read (store)
        # A corner berth's parts keep their own bars and stations ("Deck · Part 2").
        each = {
            k: v.model_dump(mode="json")
            for store in (section.beam_cages, section.slab_strips)
            for k, v in store.items()
            if k.startswith(f"{name} · ")
        }
        value = own if cage is None else [own, cage.model_dump(mode="json")]
        if project.approach is not None and getattr(element, "kind", None) == "rear_beam":
            value = [value, project.approach.model_dump(mode="json")]  # the ledge's load and torque
        if isinstance(element, SlabInput):
            # Additional bars in layers of their own above the bottom mesh or below the top mesh,
            # none between its bars (Ahmed, 2026-09-26): slabs designed before ask for a redesign.
            value = [value, SLAB_BARS_RULE]
            # Strength with the compression bars and crack width as AdSec (Ahmed, 2026-09-27):
            # decks designed before ask for a redesign.
            value = [value, SLAB_ADSEC_RULE]
            # More bars where the check with both faces' own bars fails: decks designed before ask for
            # a redesign.
            value = [value, SLAB_SECOND_PASS_RULE]
            # The Y bars' depth from the X bars they lie on, not their own size (2026-12-30): decks designed
            # before ask for a redesign.
            value = [value, SLAB_Y_DEPTH_RULE]
            # Additional X and Y layers at depths that overlapped (2026-12-30): one redesign.
            value = [value, SLAB_LEVELS_RULE]
        if isinstance(element, PileInput):
            # Link pitches of 100, 150 or 200 mm only, and the size with the least link steel
            # (Ahmed, 2026-09-27): piles designed before ask for a redesign.
            value = [value, PILE_LINKS_RULE]
            if element.head_level is None and tops:
                value = [value, {"plate tops": tops}]  # its top level from the deck or beam over it
        top = "head_level" if isinstance(element, PileInput) else "top_level_to_ignore"
        if isinstance(element, (PileInput, CombiWallInput)) and getattr(element, top) is not None:
            # A pile with no Plaxis point at its top level is read there, between the points below and
            # above (2026-12-30): piles and combi walls with a top level ask for a redesign.
            value = [value, PILE_TOP_RULE]
        if isinstance(element, (PileInput, CombiWallInput)) and section.user_cages.get(name):
            # The zones down the pile started with a lighter cage where the user's was heavier than the loads
            # need (2026-12-30): piles and combi walls with a cage of the user's ask for a redesign.
            value = [value, PILE_OWN_CAGE_RULE]
        if isinstance(element, BeamInput):
            # The first layers of top and bottom bars have the same count, so each link leg ties a
            # top bar and the bottom bar under it, and a layer behind holds the same count, half of it
            # or 2 bars (Ahmed, 2026-09-27): beams designed before ask for a redesign.
            value = [value, BEAM_BARS_RULE]
            # N with each peak moment is the node's own, not integrated (Ahmed, 2026-09-27).
            value = [value, BEAM_N_RULE]
        if isinstance(element, SlabInput | BeamInput):
            # The independent check of 2026-12-30 (which way the plates' axes point, the real bars' depth in
            # shear and punching, layers in the crack width): decks and beams ask for a redesign once.
            value = [value, PLATE_CHECK_RULE]
        if isinstance(element, DiaphragmWallInput):
            value = [value, WALL_CHECK_RULE]
        # Actions checked together are corresponding values (Ahmed, 2026-12-30): one redesign.
        openings = isinstance(element, SlabInput) and (element.manholes or element.channels)
        if isinstance(element, BeamInput | DiaphragmWallInput) or openings:
            value = [value, MATCHING_RULE]
        if isinstance(element, SheetPileInput):
            # Results at nodes shared by neighbouring plates were cut to the first plate's (2026-12-30):
            # walls designed before ask for a redesign.
            value = [value, SPW_SHARED_NODE_RULE]
        value = [value, sorted(each.items())] if each else value
        # What is entered from a drawing counts only while it is checked: an element Triton designs keeps
        # the hash it had before. The drawing's number changes no result.
        drawn = {
            k: d.model_dump(mode="json", exclude={"drawing", "use"})
            for k, d in section.drawn.items()
            if d.use and (k == name or k.startswith(f"{name} · "))
        }
        parts[name] = _hash([value, "as drawn", sorted(drawn.items())] if drawn else value)
    if project.approach is not None:
        rear = _rear_beam(section)
        parts[APPROACH] = _hash(
            [
                project.approach.model_dump(mode="json"),
                _rear_for_approach(rear) if rear is not None else None,
            ]
        )
    return parts


def _rear_for_approach(rear: BeamInput) -> dict:
    """The rear beam as the approach slab's part reads it. Beam options added later are left out at
    their defaults, so approach slabs designed before them keep their hash."""
    d = rear.model_dump(mode="json")
    for key in ("target_utilisation", "link_utilisation"):
        if d.get(key) == 1.0:
            d.pop(key)
    if not d.get("main_bars"):
        d.pop("main_bars", None)
    d.pop("top_level", None)  # the beam's levels: the approach slab does not read them
    return d


SUPPORTS = "piles and walls under it"
JOINTS = "expansion joints"


def supports(section: Section) -> dict[str, str]:
    """What each beam and slab takes from the other elements: the piles' and king piles' sizes and
    head levels (supports, punching) and which elements the section has. A change there redesigns
    the beams and slabs, as their own inputs do."""
    tops = _plate_tops(section)
    under = [
        [name, type(e).__name__]
        + (
            [e.diameter, e.head_level]
            if isinstance(e, PileInput)
            else [e.tube_diameter]
            if isinstance(e, CombiWallInput)
            else []
        )
        # A pile with no top level takes it from the deck or beam over it, when that has its own.
        + ([tops] if isinstance(e, PileInput) and e.head_level is None and tops else [])
        for name, e in section.elements.items()
    ]
    h = _hash(under)
    return {n: h for n, e in section.elements.items() if isinstance(e, (BeamInput, SlabInput))}


def _diff(then: dict[str, str], now: dict[str, str]) -> list[str]:
    out = []
    for part in list(now) + [p for p in then if p not in now]:
        if then.get(part) == now.get(part):
            continue
        if part not in then:
            if part in ("load combinations", "reviewed warnings", "expansion joints", SUPPORTS):
                continue  # designed before these were kept
            out.append(f"{part} (added)")
        elif part not in now:
            out.append(f"{part} (removed)")
        else:
            out.append(part)
    return out


def element_inputs(
    now: dict[str, str], elements: Iterable[str], names: Iterable[str], under: dict[str, str] | None = None
) -> dict:
    """What each of ``names`` was designed from: the section-wide parts, its own and, for a beam or
    slab, the elements under it (``under``, from :func:`supports`)."""
    shared = {k: v for k, v in now.items() if k not in set(elements)}
    plates = None if under is None else set(under)
    under = under or {}
    return {
        n: _own_joints(
            {**shared, **({n: now[n]} if n in now else {}), **({SUPPORTS: under[n]} if n in under else {})},
            n,
            plates,
        )
        for n in names
    }


def _own_joints(parts: dict[str, str], name: str, plates: set[str] | None) -> dict[str, str]:
    """The joint layout sets only the beams' and slabs' restraint length (``plates``, the elements
    :func:`supports` names): the other elements leave it out, so a change to the joints never puts a
    pile or wall out of date. ``plates`` None: kept for every element as before."""
    if plates is None or name in plates or JOINTS not in parts:
        return parts
    return {k: v for k, v in parts.items() if k != JOINTS}


def _by_element(results: dict[str, Any], elements: Iterable[str]) -> dict[str, dict[str, str]] | None:
    """Each designed element's inputs; results designed in one go before elements could be designed
    on their own carry one fingerprint for all."""
    by = results.get("element_inputs")
    if isinstance(by, dict):
        return by
    then = results.get("inputs")
    if not isinstance(then, dict):
        return None
    names = set(elements) | {e["element"] for e in _designed(results)}
    shared = {k: v for k, v in then.items() if k not in names}
    return {n: {**shared, n: then[n]} for n in names if n in then}


KINDS = ("piles", "combi_walls", "beams", "slabs", "sheet_pile_walls", "diaphragm_walls", "approach_slabs")


def _designed(results: dict[str, Any]) -> list[dict]:
    return [e for k in KINDS for e in results.get(k) or []]


def status(
    results: dict[str, Any], now: dict[str, str], elements: Iterable[str], under: dict[str, str] | None = None
) -> tuple[list | None, list]:
    """What changed since the results were designed ([] = up to date, None for results designed
    before fingerprints were kept), and the elements whose results are out of date. ``under``: the
    beams' and slabs' supports now (:func:`supports`), compared where the results kept them."""
    elements = list(elements)
    plates = None if under is None else set(under)
    under = under or {}
    by = _by_element(results, elements)
    if by is None:
        return None, []
    shared = {k: v for k, v in now.items() if k not in set(elements)}
    changed: list[str] = []
    stale: list[str] = []
    for name, then in by.items():
        own = {**shared, name: now[name]} if name in now else dict(shared)
        if name in under:
            own[SUPPORTS] = under[name]
        diff = _diff(_own_joints(then, name, plates), _own_joints(own, name, plates))
        if diff:
            stale.append(name)
        changed += [d for d in diff if d not in changed]
    for name in elements:
        if name not in by:
            changed.append(f"{name} (added)")
            stale.append(name)
    return changed, stale


def to_redesign(results: dict[str, Any] | None, now: dict[str, str], elements: Iterable[str], under: dict):
    """The elements a design of only what changed takes: those out of date (their inputs, or what
    they depend on, changed; or never designed), or None for all of them (no results to keep, or
    results designed before fingerprints were kept)."""
    if not results:
        return None
    changed, stale = status(results, now, elements, under)
    if changed is None:
        return None
    return [n for n in elements if n in stale]


def changes(results: dict[str, Any], now: dict[str, str]) -> list[str] | None:
    """The inputs changed since the results were designed in one go: [] when none, None for results
    designed before fingerprints were kept (nothing to compare)."""
    then = results.get("inputs")
    return _diff(then, now) if isinstance(then, dict) else None


def with_status(project: Project, section: Section, results: dict[str, Any], workbook: dict | None) -> dict:
    """The results with ``changed``: what changed since they were designed ([] = up to date), and
    ``stale``: the elements whose results are out of date."""
    changed, stale = status(
        results, fingerprint(project, section, workbook), names(project, section), supports(section)
    )
    return {**results, "changed": changed, "stale": stale}
