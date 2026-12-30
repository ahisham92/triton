"""Longitudinal reinforcement of concrete piles for axial force and bending (EN 1992-1-1).

For each pile element (e.g. ``Pile(1)``, a row of piles in the Plaxis model) the
design takes every ULS node result below the pile head, and picks the
arrangement of equal bars on one circle that carries all of them with the
least steel (or lowest cost), subject to the pile detailing rules of 9.8.5 and
the bar spacing rules of 8.2.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

from ..drawn_inputs import DrawnPile
from ..elements import CombinationType, combination_type
from ..forces import design_forces, up_to_top_level
from ..importer import SheetData
from ..materials import REINFORCEMENT_GRADES, STEEL_DENSITY, concrete
from ..project import DesignSettings, PileInput, UserCage, pile_cover, with_project_grades
from .along import envelope, thin_curve
from .circular import CircularSection, ConcreteLaw, Ring, SteelLaw, hull_indices
from .drawn import sentences
from .drawn import summary as drawn_summary
from .governing import qp_loads, station_sets
from .pile_cracks import pile_crack_widths
from .tension import pile_tension
from .tube import steel_gone

MIN_BAR = 16  # mm, EN 1992-1-1 9.8.5(3)
MIN_BARS = 6  # 9.8.5(3)
NO_BARS = 99.0  # the utilisation given where a drawing has no bars at all
MAX_RATIO = 0.04  # 9.5.2(3), outside laps
MAX_RATIO_AT_LAPS = 0.08  # 9.5.2(3)


def min_area_pile(ac_mm2: float) -> float:
    """Minimum longitudinal steel of bored piles, EN 1992-1-1 Table 9.6N (mm²)."""
    ac = ac_mm2 / 1e6
    if ac <= 0.5:
        return 0.005 * ac_mm2
    if ac <= 1.0:
        return 2500.0
    return 0.0025 * ac_mm2


@dataclass(frozen=True)
class RingSpec:
    count: int
    diameter: int  # mm
    radius: float  # mm, circle through the bar centres
    clear_spacing: float  # mm, between neighbouring bars of this row

    @property
    def area(self) -> float:
        return self.count * math.pi * self.diameter**2 / 4


@dataclass(frozen=True)
class Arrangement:
    """A cage of one or more rows of bars; row 1 is the outer row."""

    rings: tuple[RingSpec, ...]
    rows: float  # 1, 1.5, 2, 2.5 or 3
    weight_per_m: float  # kg/m
    cost_per_m: float

    @property
    def area(self) -> float:
        return sum(r.area for r in self.rings)

    @property
    def bar_count(self) -> int:
        return sum(r.count for r in self.rings)

    @property
    def outer(self) -> RingSpec:
        return self.rings[0]

    @property
    def clear_spacing(self) -> float:
        """Clear spacing of the outer row."""
        return self.outer.clear_spacing

    @property
    def label(self) -> str:
        """Row by row from the outside, e.g. 26Ø32 + 13Ø16."""
        return " + ".join(f"{r.count}Ø{r.diameter}" for r in self.rings)

    def to_dict(self) -> dict:
        return {
            "label": self.label,
            "rows": self.rows,
            "bar_count": self.bar_count,
            "rings": [
                {
                    "count": r.count,
                    "diameter": r.diameter,
                    "radius": round(r.radius, 1),
                    "clear_spacing_mm": round(r.clear_spacing),
                }
                for r in self.rings
            ],
            "area_mm2": round(self.area),
            "clear_spacing_mm": round(self.clear_spacing),
            "weight_kg_per_m": round(self.weight_per_m, 1),
            "cost_per_m": round(self.cost_per_m, 2),
        }


@dataclass
class PileLoads:
    """ULS results of one pile element in the design sign convention (N compression +)."""

    frame: pd.DataFrame  # columns: combination, category, Node, Y, Z, N, M, M_2, M_3

    @classmethod
    def from_sheets(
        cls, sheets: dict[str, SheetData], head_level: float | None, above: float = 0.0, qp: bool = False
    ) -> PileLoads:
        """ULS results (or the QP ones with ``qp``) in the design sign convention.

        Results up to ``above`` (m) over the head level are kept at their own level: that face, inside
        the slab or beam over the pile, is the top of the pile's design. A pile with no result there is
        read at the head level itself (``up_to_top_level``).
        """
        parts = []
        for combo, sheet in sheets.items():
            ctype = combination_type(combo)
            if (ctype is CombinationType.SLS_QP) != qp:
                continue
            f = design_forces(sheet.frame, sheet.parsed.spec, ["N", "Q_12", "Q_13", "M_2", "M_3"])
            f = up_to_top_level(f, head_level, above)
            f = f.assign(combination=combo, category=ctype.value, M=np.hypot(f["M_2"], f["M_3"]))
            parts.append(f)
        if not parts:
            return cls(pd.DataFrame(columns=["combination", "category", "Node", "Y", "Z", "N", "M"]))
        return cls(pd.concat(parts, ignore_index=True))


@dataclass
class PileDesign:
    element: str
    arrangement: Arrangement | None
    utilisation: float
    passed: bool
    governing: dict
    area_min: float
    area_max: float
    steel_ratio_kg_m3: float
    reinforcement_ratio: float
    spacing_limits: dict = field(default_factory=dict)
    section: dict = field(default_factory=dict)
    positions: list[list[float]] = field(default_factory=list)
    curtailment: dict | None = None
    shear: dict | None = None
    steel: dict | None = None
    alternatives: list[dict] = field(default_factory=list)
    governing_sets: list[dict] = field(default_factory=list)
    connection: dict | None = None
    casing: dict | None = None
    cracks: dict | None = None
    bands: list[list[float]] = field(default_factory=list)
    tension: dict = field(default_factory=dict)
    moments: list[dict] = field(default_factory=list)
    moments_qp: list[dict] = field(default_factory=list)  # the same along the pile for the QP results
    notes: list[str] = field(default_factory=list)
    curve: list[list[float]] = field(default_factory=list)
    profile: list[dict] = field(default_factory=list)
    points: list[list] = field(default_factory=list)
    actions: list[dict] = field(default_factory=list)  # design actions along the pile (``along``)
    user_set: bool = False  # the cage was set by the user and checked, not chosen
    head_utilisation: float | None = None  # the head cage over every result (the N–M diagram)
    failure: list[str] = field(default_factory=list)  # why it fails, plainly
    with_couplers: dict | None = None  # what passes with couplers when the 4% limit stops it
    code_rules: dict = field(default_factory=dict)  # 9.2.1.3 and 6.1(4), applied or not (``_code_rules``)
    drawn: dict | None = None  # checked as an issued drawing shows it: where it fails (``drawn``)

    def to_dict(self) -> dict:
        a = self.arrangement
        return {
            "element": self.element,
            "arrangement": None if a is None else a.to_dict(),
            "utilisation": round(self.utilisation, 3) if math.isfinite(self.utilisation) else None,
            "passed": self.passed,
            "governing": self.governing,
            "area_min_mm2": round(self.area_min),
            "area_max_mm2": round(self.area_max),
            "spacing_limits": self.spacing_limits,
            "section": self.section,
            "positions": self.positions,
            "curtailment": self.curtailment,
            "shear": self.shear,
            "steel": self.steel,
            "governing_sets": self.governing_sets,
            "connection": self.connection,
            "casing": self.casing,
            "cracks": self.cracks,
            "bands": self.bands,
            "tension": self.tension,
            "moments": self.moments,
            "moments_qp": self.moments_qp,
            "steel_ratio_kg_m3": round(self.steel_ratio_kg_m3, 1),
            "reinforcement_ratio_pct": round(100 * self.reinforcement_ratio, 3),
            "alternatives": self.alternatives,
            "notes": self.notes,
            "curve": self.curve,
            "profile": self.profile,
            "points": self.points,
            "actions": self.actions,
            "user_set": self.user_set,
            "head_utilisation": None
            if self.head_utilisation is None or not math.isfinite(self.head_utilisation)
            else round(self.head_utilisation, 3),
            "failure": self.failure,
            "with_couplers": self.with_couplers,
            "code_rules": self.code_rules,
            **({} if self.drawn is None else {"drawn": self.drawn}),
        }


# --- Candidate cages -------------------------------------------------------------------

# Rows of each layout as (count factor, bar) with bar 1 = outer row size, 2 = inner row size.
ROW_LAYOUTS: dict[float, tuple[tuple[float, int], ...]] = {
    1: ((1, 1),),
    1.5: ((1, 1), (0.5, 2)),
    2: ((1, 1), (1, 2)),
    2.5: ((1, 1), (1, 2), (0.5, 2)),
    3: ((1, 1), (1, 2), (1, 2)),
}


def _min_clear(settings: DesignSettings, phi: float) -> float:
    """Clear spacing within a row: the project minimum, and never below EN 1992-1-1 8.2(2)."""
    return max(settings.piles.min_clear_spacing, ec2_min_clear(settings, phi))


def ec2_min_clear(settings: DesignSettings, phi: float) -> float:
    """EN 1992-1-1 8.2(2) with the recommended k1 = 1, k2 = 5 mm."""
    return max(phi, settings.piles.aggregate_size + 5, 20.0)


def design_top(pile: PileInput, loads: pd.DataFrame) -> float:
    """The top of the pile's design: the highest result kept (results up to ``results_into_connection``
    over the top level are kept at their own level), and never below the pile's top level."""
    top = float(loads["Z"].max())
    return top if pile.head_level is None else max(pile.head_level, top)


def max_ratio(settings: DesignSettings) -> float:
    return settings.piles.max_steel_ratio / 100


def _row_gap(settings: DesignSettings, phi_a: float, phi_b: float) -> float:
    gap = settings.piles.row_clear_spacing
    return gap if gap is not None else ec2_min_clear(settings, max(phi_a, phi_b))


def make_arrangement(
    pile: PileInput,
    settings: DesignSettings,
    rows: float,
    n: int,
    phi1: int,
    phi2: int | None,
    strict: bool = True,
) -> Arrangement | None:
    """The cage with n bars of phi1 in the outer row, or None if it breaks a spacing rule (with
    ``strict=False`` only if it does not fit in the pile at all; see ``cage_breaches``)."""
    layout = ROW_LAYOUTS[rows]
    if any(f == 0.5 for f, _ in layout) and n % 2:
        return None  # a half row sits behind every second bar
    specs = [(int(n * factor), phi1 if which == 1 else phi2) for factor, which in layout]
    return _build(pile, settings, specs, rows, strict)


def user_arrangement(pile: PileInput, settings: DesignSettings, cage: UserCage) -> Arrangement | None:
    """The cage the user set, row by row, or None if it does not fit in the pile (see ``cage_breaches``)."""
    return _build(pile, settings, cage.row_list(), cage.rows, strict=False)


def _build(
    pile: PileInput, settings: DesignSettings, specs: list[tuple[int, int]], rows: float, strict: bool
) -> Arrangement | None:
    """Rows of (bars, bar size) from the outside in, each at the row gap inside the one before."""
    pr, r = settings.piles, settings.reinforcement
    radius = pile.diameter / 2 - pile_cover(pile, settings) - pile.link_diameter - specs[0][1] / 2
    rings: list[RingSpec] = []
    prev_phi = None
    for i, (count, phi) in enumerate(specs):
        if prev_phi is not None:
            radius -= prev_phi / 2 + _row_gap(settings, prev_phi, phi) + phi / 2
        if radius <= 0 or count < 1:
            return None
        clear = 2 * math.pi * radius / count - phi
        if strict and clear < _min_clear(settings, phi) - 1e-9:
            return None
        if strict and i == 0 and clear > pr.max_clear_spacing + 1e-9:
            return None
        if clear <= 0:
            return None
        rings.append(RingSpec(count, phi, radius, clear))
        prev_phi = phi
    area = sum(x.area for x in rings)
    if strict and area > max_ratio(settings) * math.pi * pile.diameter**2 / 4:
        return None
    weight = area / 1e6 * STEEL_DENSITY
    bars = sum(x.count for x in rings)
    cost = weight / 1000 * r.rebar_cost_per_tonne + bars * r.cost_per_bar_placed
    return Arrangement(tuple(rings), rows, weight, cost)


def cage_breaches(pile: PileInput, settings: DesignSettings, a: Arrangement) -> list[str]:
    """The spacing and steel limits a cage set by the user does not meet."""
    pr = settings.piles
    out = []
    for i, r in enumerate(a.rings):
        least = _min_clear(settings, r.diameter)
        if r.clear_spacing < least - 1e-9:
            out.append(
                f"Row {i + 1}: clear spacing {r.clear_spacing:.0f} mm is below the {least:.0f} mm minimum."
            )
    if a.clear_spacing > pr.max_clear_spacing + 1e-9:
        out.append(
            f"Outer row: clear spacing {a.clear_spacing:.0f} mm is over the "
            f"{pr.max_clear_spacing:g} mm maximum."
        )
    ratio = a.area / (math.pi * pile.diameter**2 / 4)
    if ratio > max_ratio(settings) + 1e-9:
        out.append(f"Steel {100 * ratio:.2f}% is over the {pr.max_steel_ratio:g}% limit.")
    return out


def _sort_key(settings: DesignSettings):
    if settings.reinforcement.objective == "min_cost":
        return lambda a: (a.cost_per_m, a.area, a.rows, a.bar_count)
    return lambda a: (a.area, a.rows, a.bar_count)


def _families(pile: PileInput, settings: DesignSettings) -> list[list[Arrangement]]:
    """Cages grouped by (outer bar, rows, inner bar), each group in order of bar count.

    Within a group every row keeps its radius, so capacity rises with the bar count.
    """
    pr = settings.piles
    bars = [d for d in settings.reinforcement.bar_diameters if d >= MIN_BAR]
    out = []
    for phi1 in bars:
        radius = pile.diameter / 2 - pile_cover(pile, settings) - pile.link_diameter - phi1 / 2
        if radius <= 0:
            continue
        circumference = 2 * math.pi * radius
        if pile.bar_count is not None:
            counts = [pile.bar_count]
        else:
            lo = max(MIN_BARS, math.ceil(circumference / (pr.max_clear_spacing + phi1)))
            hi = int(circumference // (_min_clear(settings, phi1) + phi1))
            counts = list(range(lo, hi + 1))
        if pr.even_bar_count:
            counts = [n for n in counts if n % 2 == 0]
        for rows in pr.rows:
            inner = [None] if rows == 1 else [d for d in bars if d <= phi1]
            for phi2 in inner:
                fam = [a for n in counts if (a := make_arrangement(pile, settings, rows, n, phi1, phi2))]
                if fam:
                    out.append(fam)
    return out


def candidate_arrangements(pile: PileInput, settings: DesignSettings) -> list[Arrangement]:
    """Every cage that meets the spacing and 4% rules, best first by the chosen objective."""
    return sorted((a for fam in _families(pile, settings) for a in fam), key=_sort_key(settings))


# --- Design ------------------------------------------------------------------------------


def _section(pile: PileInput, a: Arrangement, settings: DesignSettings, accidental: bool) -> CircularSection:
    pf = settings.partial_factors
    gamma_c, gamma_s = (
        (pf.gamma_c_accidental, pf.gamma_s_accidental) if accidental else (pf.gamma_c, pf.gamma_s)
    )
    fck = concrete(pile.concrete).fck
    fyk = REINFORCEMENT_GRADES[settings.reinforcement.grade]
    return CircularSection(
        pile.diameter,
        tuple(Ring(r.count, r.diameter, r.radius) for r in a.rings),
        ConcreteLaw(fck, gamma_c, pf.acc_bending),
        SteelLaw.of(fyk, gamma_s, pf.steel_curve),
        deduct=pf.deduct_bar_area,
    )


def tension_shift(pile: PileInput, settings: DesignSettings, a: Arrangement) -> float:
    """al (m) of EN 1992-1-1 9.2.1.3(2) for a section with links, z·cot θ/2, with the z of the links' check
    (0.9 d) and the flattest strut allowed: the longest shift, on the safe side."""
    d = 0.8 * pile.diameter
    if settings.piles.shear_depth != "0.8D":
        d = pile.diameter / 2 + 2 * a.outer.radius / math.pi
    return 0.9 * d * float(settings.partial_factors.cot_max(np.zeros(1))[0]) / 2 / 1e3


def passed_on(areas: Sequence[float], ends: Sequence[float], x: float) -> float:
    """The share of the force the bars that end at a step have handed on at ``x`` (m) past it: linear over
    each row's length past the step (its lap or anchorage, 9.2.1.3(3)), by steel area. Rows with no such
    length do not count (as drawn, bars that run on); all of it at once when none has any (couplers)."""
    rows = [(a, min(max(x, 0.0) / e, 1.0)) for a, e in zip(areas, ends, strict=False) if e > 1e-9]
    if not rows:
        return 1.0
    return sum(a * done for a, done in rows) / sum(a for a, _ in rows)


def shared_utilisation(ending: np.ndarray, going_on: np.ndarray, r: np.ndarray | float) -> np.ndarray:
    """The utilisation where the bars that end keep 1 − ``r`` of their resistance and those that go on have
    developed ``r`` of theirs."""
    tiny = 1e-9
    return 1 / ((1 - r) / np.maximum(ending, tiny) + r / np.maximum(going_on, tiny))


def min_eccentricity(pile: PileInput) -> float:
    """e0 (mm) of EN 1992-1-1 6.1(4)."""
    return max(pile.diameter / 30, 20.0)


def with_min_eccentricity(pile: PileInput, loads: pd.DataFrame) -> pd.DataFrame:
    """The ULS results with M at least N·e0 where N is compression, in the direction it had."""
    least = loads["N"].clip(lower=0) * min_eccentricity(pile) / 1e3
    low = loads["M"] < least
    if not low.any():
        return loads
    out = loads.copy()
    m = loads["M"].where(loads["M"] > 1e-9)
    for col, alone in (("M_2", 0.0), ("M_3", 1.0)):  # no moment at all: taken about axis 3
        if col in out:
            out[col] = loads[col].where(~low, (loads[col] / m).fillna(alone) * least)
    out["M"] = np.maximum(loads["M"], least)
    return out


def _accidental(loads: pd.DataFrame) -> np.ndarray:
    special = [CombinationType.SEISMIC.value, CombinationType.ACCIDENTAL.value]
    return loads["category"].isin(special).to_numpy()


def _utilisation(
    pile: PileInput, a: Arrangement, settings: DesignSettings, loads: pd.DataFrame
) -> np.ndarray:
    util = np.zeros(len(loads))
    accidental = _accidental(loads)
    for flag in (False, True):
        mask = accidental == flag
        if mask.any():
            sec = _section(pile, a, settings, flag)
            util[mask] = sec.utilisation(loads["N"].to_numpy()[mask], loads["M"].to_numpy()[mask])
    return util


def casing_band(pile: PileInput, settings: DesignSettings) -> tuple[float, float] | None:
    """(bottom, top) of the length with no crack width check. A casing whose top is at or above the
    pile's top level (the slab soffit) runs into the slab, so it also covers the results kept above the
    soffit (up to ``results_into_connection``)."""
    c = pile.casing
    if c is None:
        return None
    top = c.top_level
    if pile.head_level is not None and top >= pile.head_level - 1e-9:
        top = max(top, pile.head_level + settings.results_into_connection / 1e3)
    return c.bottom_level, top


def crack_loads(pile: PileInput, qp: pd.DataFrame, settings: DesignSettings) -> pd.DataFrame:
    """The QP rows whose crack width is checked: none inside a steel casing (``casing_band``)."""
    band = casing_band(pile, settings)
    if band is None or qp.empty:
        return qp
    inside = (qp["Z"] >= band[0] - 1e-9) & (qp["Z"] <= band[1] + 1e-9)
    return qp[~inside]


def crack_widths(pile: PileInput, a: Arrangement, settings: DesignSettings, qp: pd.DataFrame) -> pd.DataFrame:
    """7.3.4 crack width of each QP row (see ``pile_cracks``)."""
    conc = concrete(pile.concrete)
    return pile_crack_widths(
        pile.diameter,
        [(r.count, r.diameter, r.radius) for r in a.rings],
        qp,
        fctm=conc.fctm,
        ecm=conc.ecm,
        creep=settings.cracking.creep_coefficient,
    )


def crack_utilisation(
    pile: PileInput, a: Arrangement, settings: DesignSettings, qp: pd.DataFrame
) -> np.ndarray:
    if qp.empty:
        return np.zeros(0)
    return crack_widths(pile, a, settings, qp)["wk"].to_numpy() / pile.crack_width_limit


STANDARD_ZONE_CAGES = 6  # cages the zones down the pile choose from in a Standard design
STANDARD_ZONE_STEP = 1.0  # m, the zone lengths tried in a Standard design (0.25 m in a Detailed one)


def crack_candidates(qp: pd.DataFrame, diameter: float, k: int = 3) -> pd.DataFrame:
    """At each level (5 cm), the QP rows that can give the widest crack there: the largest moments,
    the largest tensions and the largest steel force estimate M/z − N/2 (N compression positive,
    z = 0.6 D). The crack width grows with each, so the worst row is among them (Standard design)."""
    if len(qp) <= 3 * k:
        return qp
    z = 0.6 * diameter / 1000
    m = qp["M"].abs()
    level = (qp["Z"] / 0.05).round()
    keep = set()
    for score in (m, -qp["N"], m / z - qp["N"] / 2):
        keep.update(score.groupby(level).nlargest(k).index.get_level_values(-1))
    return qp.loc[sorted(keep)]


class _Checker:
    """Maximum utilisation of a cage over all loads, using only the hull points of each load group.

    With QP loads the crack width over its limit counts too.
    """

    def __init__(
        self, pile: PileInput, settings: DesignSettings, loads: pd.DataFrame, qp: pd.DataFrame | None = None
    ) -> None:
        self.pile, self.settings = pile, settings
        self.qp = qp if qp is not None else pd.DataFrame()
        self.groups = []
        accidental = _accidental(loads)
        for flag in (False, True):
            sub = loads[accidental == flag]
            if len(sub):
                idx = hull_indices(sub["N"].to_numpy(), sub["M"].to_numpy())
                self.groups.append((flag, sub["N"].to_numpy()[idx], sub["M"].to_numpy()[idx]))
        self.memo: dict[Arrangement, float] = {}

    def __call__(self, a: Arrangement) -> float:
        if a not in self.memo:
            self.memo[a] = max(
                [
                    float(_section(self.pile, a, self.settings, flag).utilisation(n, m).max())
                    for flag, n, m in self.groups
                ]
                + [float(crack_utilisation(self.pile, a, self.settings, self.qp).max(initial=0.0))]
            )
        return self.memo[a]


def design_pile(
    name: str,
    pile: PileInput,
    settings: DesignSettings,
    sheets: dict[str, SheetData],
    cage: UserCage | None = None,
    standard: bool = False,
    drawn: DrawnPile | None = None,
) -> PileDesign:
    """Choose the pile's cage, or check the one the user set (``cage``), or check every bar and link of
    an issued drawing (``drawn``). ``standard``: the quick overview (Standard design): no alternatives or
    AdSec sets."""
    if drawn is not None:
        cage = None
    pile = with_project_grades(pile, settings.materials, settings.durability)
    # A structural casing that corrosion eats before the end of the design life carries nothing: the
    # pile is designed without it, with its crack width checked there too.
    gone = None
    if pile.casing is not None and pile.casing.role == "structural":
        gone = steel_gone(pile.casing.corrosion_loss, pile.casing.thickness, "casing", "reinforced concrete")
        if gone:
            pile = pile.model_copy(update={"casing": None})
    above = settings.results_into_connection / 1e3
    full_loads = None
    casing_check = None
    if pile.casing is not None and pile.casing.role == "structural":
        full_loads = PileLoads.from_sheets(sheets, pile.head_level, above).frame
        if settings.piles.min_eccentricity and not full_loads.empty:
            full_loads = with_min_eccentricity(pile, full_loads)
        sheets, casing_check = structural_casing(pile, settings, sheets)
    loads = PileLoads.from_sheets(sheets, pile.head_level, above).frame
    ac = math.pi * pile.diameter**2 / 4
    area_min, area_max = min_area_pile(ac), max_ratio(settings) * ac
    pr = settings.piles
    limits = {
        "min_clear_mm": pr.min_clear_spacing,
        "max_clear_mm": pr.max_clear_spacing,
        "row_gap_mm": pr.row_clear_spacing,
        "aggregate_mm": pr.aggregate_size,
        "max_ratio_pct": pr.max_steel_ratio,
    }
    geom = {"diameter_mm": pile.diameter, "cover_mm": pile.cover, "link_diameter_mm": pile.link_diameter}
    if not loads.empty:
        head = design_top(pile, loads)
        geom |= {
            "head_level_m": round(head, 2),
            "toe_level_m": round(float(loads["Z"].min()), 2),
            "head_level_set": pile.head_level is not None,
            "soffit_m": pile.head_level,
            "results_to_m": None if pile.head_level is None else round(pile.head_level + above, 3),
        }
    if pile.casing is not None:
        geom |= {
            "casing_m": [pile.casing.bottom_level, pile.casing.top_level],
            "no_crack_m": [round(v, 3) for v in casing_band(pile, settings)],
            # As entered (the project's grade where none is): for the drawings, whatever its role.
            "casing_thickness_mm": pile.casing.thickness,
            "casing_grade": pile.casing.steel,
        }
    notes: list[str] = [gone] if gone else []
    if casing_check is not None:
        notes.append(casing_check["note"])
    if pile.head_level is None:
        notes.append("No pile top level is set, so results inside the slab are included.")
    elif above > 0:
        top = design_top(pile, loads) if not loads.empty else pile.head_level
        into = (
            f", {100 * (top - pile.head_level):.0f} cm into the slab or beam,"
            if top > pile.head_level
            else ""
        )
        notes.append(
            f"Designed up to {top:g} m{into} at the results' own levels: results up to "
            f"{pile.head_level + above:g} m ({above * 100:g} cm above the pile top level "
            f"{pile.head_level:g} m) are included, higher ones are FE peaks inside the connection and are "
            "ignored. A pile with no Plaxis point there is read at its top level, between the points below "
            "and above."
        )
    acts = loads  # as Plaxis gives them, for the diagrams of the actions
    if settings.piles.min_eccentricity and not loads.empty:
        loads = with_min_eccentricity(pile, loads)
        notes.append(
            f"Minimum eccentricity applied (EN 1992-1-1 6.1(4)): with compression the moment is at least "
            f"N × {min_eccentricity(pile):.0f} mm."
        )
    if loads.empty:
        notes.append("No ULS results.")
        return PileDesign(name, None, 0.0, False, {}, area_min, area_max, 0.0, 0.0, limits, geom, notes=notes)

    plan = None
    if drawn is not None:
        from .drawn_piles import plan_pile  # imports this module

        qp = crack_loads(pile, qp_loads(sheets, pile.head_level, above), settings)
        try:
            plan = plan_pile(pile, settings, loads, qp, drawn)
        except ValueError as err:
            notes.append(str(err))
            return PileDesign(
                name, None, math.inf, False, {}, area_min, area_max, 0.0, 0.0, limits, geom, notes=notes,
                user_set=True, failure=[str(err)],
            )  # fmt: skip
        pile = plan.pile
        geom["link_diameter_mm"] = pile.link_diameter

    breaches: list[str] = []
    head_couplers = False  # the user's cage over the steel limit is spliced with couplers
    if plan is not None:
        families = [[plan.head]]
    elif cage is not None:
        own = user_arrangement(pile, settings, cage)
        if own is None:
            label = " + ".join(f"{n}Ø{d}" for n, d in cage.row_list())
            notes.append(f"Your cage ({label}) does not fit in the pile.")
            return PileDesign(
                name,
                None,
                math.inf,
                False,
                {},
                area_min,
                area_max,
                0.0,
                0.0,
                limits,
                geom,
                notes=notes,
                user_set=True,
            )
        breaches = cage_breaches(pile, settings, own)
        ratio = own.area / (math.pi * pile.diameter**2 / 4)
        if cage.over_limit_with_couplers and ratio <= MAX_RATIO_AT_LAPS + 1e-9:
            over = [b for b in breaches if "% limit" in b]
            breaches = [b for b in breaches if b not in over]
            if over:
                head_couplers = True
                notes.append(
                    f"Steel {100 * ratio:.2f}% is over the {pr.max_steel_ratio:g}% limit: you chose to "
                    "proceed, so this cage is spliced with couplers at its joint (EN 1992-1-1 9.5.2(3), "
                    "at most 8%)."
                )
        if own.area < area_min - 1e-9:
            breaches.append(f"Steel {own.area:.0f} mm² is below the {area_min:.0f} mm² minimum (Table 9.6N).")
        families = [[own]]
    else:
        families = [[a for a in fam if a.area >= area_min] for fam in _families(pile, settings)]
        families = [f for f in families if f]
    if not families:
        n = pile.bar_count
        if n and n % 2 and settings.piles.even_bar_count and cage is None:
            # The settings keep only even bar counts, so a typed odd count leaves no cage at all.
            notes.append(
                f"Bar counts must be even (pile settings): {n} bars in the outer row cannot be used; "
                f"use {n - 1} or {n + 1}."
            )
        else:
            fixed = f" with {n} bars in the outer row" if n else ""
            notes.append(f"No cage fits the pile{fixed} with the chosen bar sizes, rows and spacing limits.")
        return PileDesign(
            name, None, math.inf, False, {}, area_min, area_max, 0.0, 0.0, limits, geom, notes=notes
        )

    qp = crack_loads(pile, qp_loads(sheets, pile.head_level, above), settings)
    if standard:
        qp = crack_candidates(qp, pile.diameter)
    check = _Checker(pile, settings, loads, qp)
    strength = _Checker(pile, settings, loads)
    # The utilisation to stay within, below 1.0 for spare capacity; a cage set by the user is checked as is.
    aim = pile.target_utilisation if cage is None and plan is None else 1.0
    passing = [a for fam in families if (a := _fewest(fam, check, aim))]
    if not passing and aim < 1:
        passing = [a for fam in families if (a := _fewest(fam, check))]
        if passing:
            notes.append(
                f"No cage stays within the utilisation of {aim:g} asked for: designed to 1.0 instead, with "
                "no spare capacity kept."
            )
        aim = 1.0
    elif aim < 1:
        notes.append(f"Main bars chosen for a utilisation of at most {aim:g} (N–M and crack width).")

    key = _sort_key(settings)
    passed = bool(passing) and not breaches
    failure: list[str] = []  # why it fails, plainly, shown first on the card
    with_couplers = None
    if plan is not None:
        chosen = plan.head
        passed = True  # judged below, each length of the pile with its own bars
        notes.append("Checked as drawn: every bar and link is the drawing's, none is chosen by Triton.")
    elif cage is not None:
        chosen = families[0][0]
        notes.append(f"Cage set by you: {chosen.label}. Triton checks it; it does not choose one.")
        failure += breaches
        if not passing:
            u = strength(chosen)
            failure.append(
                f"It does not carry the loads: N–M utilisation {u:.2f}."
                if u > 1.0
                else "It carries the loads, but the QP crack width is over the limit."
            )
    elif passed:
        pool = passing
        if pr.extra_rows_only_when_needed and any(a.rows == 1 for a in passing):
            pool = [a for a in passing if a.rows == 1]
        chosen = min(pool, key=key)
    else:
        # Nothing passes both: the cage must carry the loads first (the lightest one that does, with
        # the smallest crack width among those), else the one closest to carrying them.
        strong = [a for fam in families if (a := _fewest(fam, strength))]
        if strong:
            chosen = min(strong, key=lambda a: (check(a), key(a)))
            notes.append(
                "No cage within the allowed rows and steel limit keeps the QP crack widths within the "
                "limit; the cage shown carries the loads, with the smallest crack width of those that do."
            )
            failure.append(
                f"No cage within the {pr.max_steel_ratio:g}% steel limit and the allowed rows keeps the QP "
                "crack width within the limit."
            )
        else:
            chosen = min((fam[-1] for fam in families), key=lambda a: (strength(a), key(a)))
            notes.append(
                f"No cage within the {pr.max_steel_ratio:g}% limit and the allowed rows carries the loads; "
                "the strongest one is shown."
            )
            failure.append(
                f"No cage within the {pr.max_steel_ratio:g}% steel limit and the allowed rows carries the "
                f"loads: the strongest one ({chosen.label}) reaches utilisation {strength(chosen):.2f}."
            )
        if pr.max_steel_ratio < 8:
            with_couplers = _with_couplers(pile, settings, loads, qp, area_min)

    if breaches and any("% limit" in b for b in breaches):
        with_couplers = _coupler_offer(chosen, ac, settings)

    curtailment = None
    if plan is not None:
        curtailment = {**plan.curtailment, "element": name}
    elif pr.curtail:
        # Below a cage that fails (set by the user, or the strongest Triton has), the zones under the
        # head are still designed: the head cage covers the length no lighter cage can carry.
        from .curtailment import curtail  # imports this module

        curtailment = curtail(
            name,
            pile,
            settings,
            loads,
            chosen,
            area_min,
            qp,
            head_may_fail=not passed,
            aim=aim,
            head_couplers=head_couplers,
            max_cages=STANDARD_ZONE_CAGES if standard else None,
            **({"length_step": STANDARD_ZONE_STEP} if standard else {}),
        )
    links = None if plan is None else plan.links
    shear, steel = _shear_and_steel(pile, settings, loads, chosen, curtailment, geom, links)
    positions = (
        loads[["X", "Y"]].round(2).drop_duplicates().sort_values(["Y", "X"]).to_numpy().tolist()
        if {"X", "Y"} <= set(loads.columns)
        else []
    )

    chosen_util = _utilisation(pile, chosen, settings, loads)
    # Each result against the cage of its own zone (the head cage without zones).
    zoned_util, zone_cage = chosen_util, [chosen] * len(loads)
    if runs := (curtailment or {}).get("runs"):
        reach = tension_shift(pile, settings, chosen) if pr.shift_rule else 0.0
        zoned_util, zone_cage = _zoned_utilisation(pile, settings, loads, runs, reach)
        if reach and len(runs) > 1:
            notes.append(
                f"Shift rule applied (EN 1992-1-1 9.2.1.3): where the bars reduce, those that go on also "
                f"carry the N and M up to {reach:.2f} m back from the step."
            )
    code_rules, rule_notes = _code_rules(pile, settings, acts, chosen, runs or [], float(zoned_util.max()))
    notes += rule_notes
    i = int(np.argmax(zoned_util))
    g = loads.iloc[i]
    sec = _section(pile, chosen, settings, False)
    governing = {
        "combination": g["combination"],
        "node": int(g["Node"]),
        "y": round(float(g["Y"]), 2),
        "z": round(float(g["Z"]), 2),
        "N_kN": round(float(g["N"]), 1),
        "M_kNm": round(float(g["M"]), 1),
        "M_Rd_kNm": round(_section(pile, zone_cage[i], settings, False).moment_capacity(float(g["N"])), 1)
        if zone_cage[i].rings
        else 0.0,
    }
    if zone_cage[i] is not chosen:
        governing["cage"] = zone_cage[i].label
    for r in (curtailment or {}).get("runs") or []:  # each zone's own N–M curve, for the report
        if not r["cage"]["rings"]:
            continue
        r["curve"] = thin_curve(_section(pile, _run_cage(r), settings, False).interaction())
    loads = loads.assign(util=zoned_util)
    profile = (
        loads.groupby(loads["Z"].round(1))["util"].max().sort_index(ascending=False).reset_index().round(3)
    )
    runs = (curtailment or {}).get("runs") or []
    stations = [(r["top"], r["bottom"], r["cage"]) for r in runs if r["cage"]["rings"]] or [
        (geom["head_level_m"], geom["toe_level_m"], chosen.to_dict())
    ]
    governing_sets = (
        []
        if standard
        else station_sets(pile, settings, loads, qp_loads(sheets, pile.head_level, above), stations)
    )
    cracks = crack_summary(pile, settings, qp, stations)
    if casing_check is not None and not casing_check["tube"]["passed"]:
        passed = False
        notes.append("The steel casing fails its check.")
        failure.append("The steel casing fails its check.")
    if not cracks["passed"]:
        passed = False
        notes.append(
            f"QP crack width {cracks['wk_mm']:g} mm is over the {pile.crack_width_limit:g} mm limit."
        )
        failure = [f for f in failure if not f.startswith("It carries the loads")] + [
            f"QP crack width {cracks['wk_mm']:g} mm is over the {pile.crack_width_limit:g} mm limit."
        ]
    if shear is not None and shear.get("passed") is False:
        passed = False
        text = "The links do not carry the shear: larger links, or a larger pile."
        if plan is not None:
            text = "The links as drawn fail their check."
        notes.append(text)
        failure = [f for f in failure if not f.startswith("It carries the loads")] + [text]
    checked = None
    if plan is not None:
        from .drawn_piles import judge

        findings = plan.findings + judge(pile, plan, zoned_util, loads, cracks, shear, casing_check)
        checked = drawn_summary(findings, curtailment["sets"], drawn.drawing)
        passed = not checked["fails"]
        failure = sentences(checked["findings"])
    alternatives = [
        {
            **a.to_dict(),
            "utilisation": round(check(a), 3),
            "steel_ratio_kg_m3": round(a.area / ac * STEEL_DENSITY, 1),
            "chosen": a == chosen,
        }
        for a in ([] if standard or plan is not None else _alternatives(chosen, passing, key))
    ]
    return PileDesign(
        name,
        chosen,
        float(zoned_util.max()),
        passed,
        governing,
        area_min,
        area_max,
        steel_ratio_kg_m3=chosen.area / ac * STEEL_DENSITY,
        reinforcement_ratio=chosen.area / ac,
        spacing_limits=limits,
        section=geom,
        positions=positions,
        curtailment=curtailment,
        shear=shear,
        steel=steel,
        alternatives=alternatives,
        governing_sets=governing_sets,
        connection=connection_check(pile, settings, loads if full_loads is None else full_loads, chosen),
        casing=casing_check,
        cracks=cracks,
        bands=util_bands(loads),
        tension=pile_tension(pd.concat([acts, qp_loads(sheets, pile.head_level, above)]), pile.diameter),
        moments=moment_profile(acts),
        moments_qp=moment_profile(qp_loads(sheets, pile.head_level, above)),
        notes=notes,
        curve=np.round(sec.interaction(), 1).tolist(),
        profile=[{"z": float(r.Z), "util": float(r.util)} for r in profile.itertuples()],
        # [combination, N, M, utilisation with the head cage, M signed as its larger component], the
        # last for the closed N–M diagram, where each point sits on the side of the moment that
        # dominates it.
        points=[
            [
                c,
                round(n, 1),
                round(m, 1),
                round(u, 3),
                round(math.copysign(m, a3 if abs(a3) >= abs(a2) else a2), 1),
            ]
            for c, n, m, u, a2, a3 in loads[["combination", "N", "M", "M_2", "M_3"]]
            .assign(head=chosen_util)[["combination", "N", "M", "head", "M_2", "M_3"]]
            .itertuples(index=False)
        ],
        actions=envelope(
            acts.assign(V=np.hypot(acts["Q_12"], acts["Q_13"])),
            "Z",
            0.5,
            {"N": "N", "M2": "M_2", "M3": "M_3", "M": "M", "V": "V"},
        ),
        user_set=cage is not None or plan is not None,
        code_rules=code_rules,
        drawn=checked,
        head_utilisation=float(chosen_util.max()),
        failure=[] if passed else failure,
        with_couplers=None if passed else with_couplers,
    )


def _run_cage(r: dict) -> Arrangement:
    """The cage of one bar run of the curtailment, for its section."""
    rings = tuple(RingSpec(g["count"], g["diameter"], g["radius"], 0.0) for g in r["cage"]["rings"])
    return Arrangement(rings, r["cage"]["rows"], 0.0, 0.0)


def _zoned_utilisation(
    pile: PileInput, settings: DesignSettings, loads: pd.DataFrame, runs: list[dict], reach: float = 0.0
) -> tuple[np.ndarray, list[Arrangement]]:
    """Each result's utilisation with the cage of the zone it is in, and that cage; with ``reach`` (m, the
    shift rule) also the bars past each step up to that distance from it, where fewer bars go on."""
    z = loads["Z"].to_numpy()
    util = np.zeros(len(loads))
    cages: list[Arrangement | None] = [None] * len(loads)
    for k, r in enumerate(runs):
        last = k == len(runs) - 1
        a = _run_cage(r)
        mask = (z <= r["top"] + 1e-9) & ((z > r["bottom"] + 1e-9) | last)
        if k == 0:
            mask |= z > r["top"]  # nothing is above the head run; kept for safety
        if mask.any():
            util[mask] = _bars_utilisation(pile, a, settings, loads[mask])
            for j in np.flatnonzero(mask):
                cages[j] = a
    if not reach:
        return util, cages
    for upper, lower in zip(runs, runs[1:], strict=False):
        level = upper["bottom"]
        if lower["cage"]["area_mm2"] < upper["cage"]["area_mm2"]:
            ends, on, past = upper, lower, z - level  # the results above the step, shifted down past it
            lengths = upper["lap_below_m"]
        elif lower["cage"]["area_mm2"] > upper["cage"]["area_mm2"]:  # only as drawn
            ends, on, past = lower, upper, level - z
            lengths = lower["above_head_m"]
        else:
            continue
        near = np.flatnonzero((past > 1e-9) & (past < reach))
        if not len(near):
            continue
        a, b = _run_cage(ends), _run_cage(on)
        areas = [r.area for r in a.rings]
        r = np.array([passed_on(areas, lengths, reach - x) for x in past[near]])
        rows = loads.iloc[near]
        u = shared_utilisation(
            _bars_utilisation(pile, a, settings, rows), _bars_utilisation(pile, b, settings, rows), r
        )
        for j, v in zip(near, u, strict=True):
            if v > util[j]:
                util[j], cages[j] = v, b
    return util, cages


def _bars_utilisation(
    pile: PileInput, a: Arrangement, settings: DesignSettings, loads: pd.DataFrame
) -> np.ndarray:
    """``_utilisation``; with no bars (a drawing's gap) nothing carries the bending."""
    return _utilisation(pile, a, settings, loads) if a.rings else np.full(len(loads), NO_BARS)


def _code_rules(
    pile: PileInput,
    settings: DesignSettings,
    acts: pd.DataFrame,
    chosen: Arrangement,
    runs: list[dict],
    now: float,
) -> tuple[dict, list[str]]:
    """The shift rule (9.2.1.3) and the minimum eccentricity (6.1(4)) on the finished pile, whether the
    settings apply them or not: the N–M utilisation with each, and a note where the pile passes only
    because one is left out. ``acts``: the ULS results as Plaxis gives them; ``now``: the utilisation of the
    design as it is."""
    pr = settings.piles
    reach = tension_shift(pile, settings, chosen)
    raised = with_min_eccentricity(pile, acts)

    def worst(shift: bool, eccentric: bool) -> tuple[float, float]:
        frame = raised if eccentric else acts
        if runs:
            u = _zoned_utilisation(pile, settings, frame, runs, reach if shift else 0.0)[0]
        else:
            u = _utilisation(pile, chosen, settings, frame)
        i = int(np.argmax(u))
        return float(u[i]), float(frame["Z"].iloc[i])

    def shown(u: float) -> float | None:
        return round(u, 3) if u < NO_BARS else None

    shift = worst(True, pr.min_eccentricity) if len(runs) > 1 else (now, 0.0)
    ecc = worst(pr.shift_rule, True)
    out = {
        "shift_rule": {"applied": pr.shift_rule, "length_m": round(reach, 2), "utilisation": shown(shift[0])},
        "min_eccentricity": {
            "applied": pr.min_eccentricity,
            "e0_mm": round(min_eccentricity(pile), 1),
            "utilisation": shown(ecc[0]),
        },
    }
    if now > 1:
        return out, []  # it fails already
    notes = []
    if not pr.shift_rule and shift[0] > 1:
        notes.append(
            f"Not applied, and this pile would fail with it: the shift rule (EN 1992-1-1 9.2.1.3). Where the "
            f"bars reduce, those that go on would carry the N and M up to {reach:.2f} m back from the step: "
            f"N–M utilisation {_uf(shift[0])} with those at {shift[1]:.2f} m. "
            "Turn it on in Design settings, Pile reinforcement."
        )
    if not pr.min_eccentricity and ecc[0] > 1:
        notes.append(
            f"Not applied, and this pile would fail with it: the minimum eccentricity (EN 1992-1-1 6.1(4)). "
            f"With the moment at least N × {min_eccentricity(pile):.0f} mm, N–M utilisation {_uf(ecc[0])} at "
            f"{ecc[1]:.2f} m. Turn it on in Design settings, Pile reinforcement."
        )
    if not notes and not pr.shift_rule and not pr.min_eccentricity and len(runs) > 1:
        both = worst(True, True)
        if both[0] > 1:
            notes.append(
                "Not applied, and this pile would fail with both together: the shift rule (EN 1992-1-1 "
                f"9.2.1.3) and the minimum eccentricity (6.1(4)), N–M utilisation {_uf(both[0])} at "
                f"{both[1]:.2f} m."
            )
    return out, notes


def _uf(u: float) -> str:
    return f"{u:.2f}" if u >= 1.005 else f"{u:.3f}"


def _with_couplers(
    pile: PileInput, settings: DesignSettings, loads: pd.DataFrame, qp: pd.DataFrame, area_min: float
) -> dict:
    """The lightest cage that would pass with couplers and the steel limit up to 8% (9.5.2(3))."""
    pr = settings.piles
    relaxed = settings.model_copy(
        update={"piles": pr.model_copy(update={"splice": "coupler", "max_steel_ratio": 8.0})}
    )
    families = [[a for a in fam if a.area >= area_min] for fam in _families(pile, relaxed)]
    families = [f for f in families if f]
    ac = math.pi * pile.diameter**2 / 4
    check = _Checker(pile, relaxed, loads, qp)
    passing = [a for fam in families if (a := _fewest(fam, check))]
    if not passing:
        return {
            "passes": False,
            "note": "Even with couplers and 8% steel, no cage with the allowed bars and rows carries the "
            "loads and keeps the crack widths: the pile needs a larger diameter or stronger concrete.",
        }
    best = min(passing, key=_sort_key(settings))
    ratio = best.area / ac
    couplers = ratio > MAX_RATIO + 1e-9
    allow = _allow(ratio)
    how = f"With couplers and a {allow:g}% steel limit" if couplers else f"With a {allow:g}% steel limit"
    return {
        "passes": True,
        "label": best.label,
        "rows": best.rows,
        "ratio_pct": round(100 * ratio, 2),
        "utilisation": round(check(best), 3),
        "allow_pct": allow,
        "couplers": couplers,
        "note": f"{how}, {best.label} ({best.rows:g} rows, {100 * ratio:.2f}% steel) passes at utilisation "
        f"{check(best):.2f}." + ("" if couplers else " Up to 4% needs no couplers."),
    }


def _coupler_offer(a: Arrangement, ac: float, settings: DesignSettings) -> dict:
    """Couplers let the steel of a cage over the limit go up to 8% (EN 1992-1-1 9.5.2(3))."""
    ratio = a.area / ac
    if ratio > MAX_RATIO_AT_LAPS + 1e-9:
        return {
            "passes": False,
            "ratio_pct": round(100 * ratio, 2),
            "note": f"{100 * ratio:.2f}% steel is over 8%, the limit even with couplers: use fewer or "
            "smaller bars.",
        }
    allow = _allow(ratio)
    splice = "" if settings.piles.splice == "coupler" else "couplers and "
    return {
        "passes": True,
        "label": a.label,
        "rows": a.rows,
        "ratio_pct": round(100 * ratio, 2),
        "allow_pct": allow,
        "couplers": ratio > MAX_RATIO + 1e-9,
        "note": f"EN 1992-1-1 9.5.2(3) allows more than 4% only with couplers (no laps). With {splice}"
        f"a {allow:g}% steel limit this cage meets the steel rule.",
    }


def _allow(ratio: float) -> float:
    """The steel limit (%) to allow ``ratio``: rounded up to 0.5% and at most 8%."""
    return min(8.0, math.ceil(100 * ratio * 2 - 1e-6) / 2)


def _fewest(fam: list[Arrangement], check, aim: float = 1.0) -> Arrangement | None:
    """The cage of a family (in order of bar count) with the fewest bars whose ``check`` is within ``aim``."""
    if check(fam[-1]) > aim:
        return None
    lo, hi = 0, len(fam) - 1  # fam[hi] passes
    while lo < hi:
        mid = (lo + hi) // 2
        if check(fam[mid]) <= aim:
            hi = mid
        else:
            lo = mid + 1
    return fam[hi]


def moment_profile(f: pd.DataFrame) -> list[dict]:
    """Largest resultant moment per 0.5 m level, top down."""
    if f is None or f.empty:
        return []
    return [
        {"z": float(z), "M_kNm": round(float(m), 1)}
        for z, m in f.groupby(f["Z"].mul(2).round() / 2)["M"].max().sort_index(ascending=False).items()
    ]


def crack_summary(pile: PileInput, settings: DesignSettings, qp: pd.DataFrame, stations: list[tuple]) -> dict:
    """The worst QP crack width down the pile with the cage of each station, and a profile per 0.5 m."""
    out: dict = {"limit_mm": pile.crack_width_limit, "wk_mm": None, "passed": True, "profile": []}
    c, band = pile.casing, casing_band(pile, settings)
    if c is not None:
        out["casing"] = f"No crack check inside the steel casing, {c.bottom_level:g} to {c.top_level:g} m."
        if band[1] > c.top_level + 1e-9:
            out["casing"] = (
                f"No crack check inside the steel casing, {c.bottom_level:g} to {band[1]:g} m: the casing "
                f"reaches the slab soffit ({pile.head_level:g} m), so it also covers the results kept up to "
                f"{band[1]:g} m in the connection."
            )
    if qp.empty:
        out["note"] = "No QP results outside a casing: no crack check."
        return out
    parts = []
    for i, (top, bottom, cage) in enumerate(stations):
        last = i == len(stations) - 1
        rows = qp[(qp["Z"] <= top + 1e-9) & ((qp["Z"] > bottom + 1e-9) | last)]
        if rows.empty:
            continue
        rings = [RingSpec(g["count"], g["diameter"], g["radius"], 0.0) for g in cage["rings"]]
        a = Arrangement(tuple(rings), 1, 0.0, 0.0)
        part = rows.join(crack_widths(pile, a, settings, rows)).assign(cage=cage["label"])
        parts.append(part)
        out.setdefault("stations", []).append(
            {"top": top, "bottom": bottom, "wk_mm": round(float(part["wk"].max()), 3)}
        )
    if not parts:
        return out
    f = pd.concat(parts)
    w = f.loc[f["wk"].idxmax()]
    out |= {
        "wk_mm": round(float(w["wk"]), 3),
        "passed": bool(f["wk"].max() <= pile.crack_width_limit + 1e-9),
        "governing": {
            "combination": w["combination"],
            "z": round(float(w["Z"]), 2),
            "N_kN": round(float(w["N"]), 1),
            "M_kNm": round(float(w["M"]), 1),
            "sigma_s_MPa": round(float(w["sigma_s"]), 1),
            "sr_max_mm": None if pd.isna(w["sr_max"]) else round(float(w["sr_max"])),
            "rho_eff": round(float(w["rho_eff"]), 4),
            "x_mm": round(float(w["x"])),
            "cage": w["cage"],
        },
        "profile": [
            {"z": float(z), "wk": round(float(v), 3)}
            for z, v in f.groupby(f["Z"].mul(2).round() / 2)["wk"].max().sort_index(ascending=False).items()
        ],
    }
    if {"X", "Y"} <= set(f.columns):
        # wk / limit per pile position and 0.5 m band, for the 3D view's "Crack width" mode.
        g = f.groupby([f["X"].round(2), f["Y"].round(2), f["Z"].mul(2).round() / 2])["wk"].max()
        lim = pile.crack_width_limit
        out["bands"] = [
            [float(x), float(y), float(z), round(float(w) / lim, 3)] for (x, y, z), w in g.items()
        ]
    return out


def util_bands(loads: pd.DataFrame) -> list[list[float]]:
    """[x, y, z, utilisation]: the highest utilisation of each pile per 0.5 m band, for the 3D view."""
    if not {"X", "Y", "Z", "util"} <= set(loads.columns):
        return []
    key = [loads["X"].round(2), loads["Y"].round(2), loads["Z"].mul(2).round() / 2]
    g = loads.groupby(key)["util"].max()
    return [[float(x), float(y), float(z), round(float(u), 3)] for (x, y, z), u in g.items()]


def structural_casing(
    pile: PileInput, settings: DesignSettings, sheets: dict[str, SheetData]
) -> tuple[dict[str, SheetData], dict]:
    """A casing designed with the pile: between its levels the actions are shared by E·I with the
    corroded casing (as in the combi wall). Returns the sheets with the concrete's share, and the
    casing's own check (EN 1993, plastic: the casing is concrete filled)."""
    from ..forces import CombiSection, scale_forces
    from .tube import Tube, check_tube, tube_loads

    c = pile.casing
    loss = c.corrosion_loss or 0.0
    conc = concrete(pile.concrete)
    share = CombiSection(
        pile.diameter / 1e3,
        c.thickness / 1e3,
        loss / 1e3,
        e_steel=210e6,
        e_concrete=conc.ecm * 1e3,
    ).steel_share

    def inside(f: pd.DataFrame) -> pd.Series:
        return (f["Z"] >= c.bottom_level - 1e-9) & (f["Z"] <= c.top_level + 1e-9)

    concrete_part, casing_part = {}, {}
    for combo, sheet in sheets.items():
        f = sheet.frame
        if f.empty or "Z" not in f:
            concrete_part[combo] = sheet
            continue
        m = inside(f)
        concrete_part[combo] = replace(
            sheet, frame=pd.concat([f[~m], scale_forces(f[m], 1 - share)]).sort_index()
        )
        if m.any():
            casing_part[combo] = replace(sheet, frame=f[m])
    above = settings.results_into_connection / 1e3
    loads = tube_loads(casing_part, share, -math.inf, pile.head_level, above)
    pf = settings.partial_factors
    tube = Tube(pile.diameter, c.thickness, loss, c.steel or settings.materials.structural_steel)
    check = check_tube(tube, loads, method="ec3", gamma_m0=pf.gamma_m0, gamma_m1=pf.gamma_m1)
    note = (
        f"Structural steel casing from {c.bottom_level:g} to {c.top_level:g} m: there, {share:.0%} of the "
        f"actions go to the casing and {1 - share:.0%} to the reinforced concrete (E·I, casing corroded by "
        f"{loss:g} mm, Ecm {conc.ecm / 1e3:.1f} GPa). The concrete is taken at the full pile diameter. "
        "No crack width check inside the casing."
    )
    return concrete_part, {
        "top": c.top_level,
        "bottom": c.bottom_level,
        "steel_share": round(share, 3),
        "tube": check,
        "note": note,
    }


def connection_check(
    pile: PileInput, settings: DesignSettings, loads: pd.DataFrame, cage: Arrangement
) -> dict | None:
    """N–M check where a structural casing stops: welded bars (cover 0) plus the head cage, no casing.

    The zone runs ``connection_length`` up from the casing top, or down from the pile's top level when
    the casing reaches it. The concrete diameter is the pile diameter; the welded bars sit against the
    casing, their centres φ/2 inside it.
    """
    c = pile.casing
    if c is None or c.role != "structural" or loads.empty:
        return None
    top = pile.head_level if pile.head_level is not None else float(loads["Z"].max())
    if c.top_level < top - 1e-9:
        lo, hi = c.top_level, min(c.top_level + c.connection_length, top)
    else:
        lo, hi = top - c.connection_length, top
    zone = loads[(loads["Z"] >= lo - 1e-9) & (loads["Z"] <= hi + 1e-9)]
    phi = c.connection_bar_diameter
    welded = c.connection_bar_count or 0
    rings = list(cage.rings)
    if welded:
        spacing = math.pi * (pile.diameter - phi) / welded - phi
        rings.insert(0, RingSpec(welded, phi, pile.diameter / 2 - phi / 2, spacing))
    section = replace(cage, rings=tuple(rings))
    out = {
        "top": round(hi, 2),
        "bottom": round(lo, 2),
        "welded": f"{welded}Ø{phi}" if welded else None,
        "cage": cage.label,
        "utilisation": None,
        "passed": None,
        "governing": None,
        "notes": [],
    }
    if not welded:
        out["notes"].append("No welded bars are entered: the cage alone is checked.")
    if zone.empty:
        out["notes"].append("No results in the connection zone.")
        return out
    util = _utilisation(pile, section, settings, zone)
    i = int(np.argmax(util))
    g = zone.iloc[i]
    out |= {
        "utilisation": round(float(util[i]), 3),
        "passed": bool(util[i] <= 1.0),
        "governing": {
            "combination": g["combination"],
            "z": round(float(g["Z"]), 2),
            "N_kN": round(float(g["N"]), 1),
            "M_kNm": round(float(g["M"]), 1),
        },
    }
    if welded and spacing < _min_clear(settings, phi):
        out["notes"].append(
            f"The welded bars are {spacing:.0f} mm apart, closer than the minimum clear spacing."
        )
    return out


def _shear_and_steel(
    pile, settings, loads, chosen, curtailment, geom, links=None
) -> tuple[dict | None, dict | None]:
    """Links for shear, and the steel of one pile: longitudinal (with laps) and links. ``links``: a
    drawing's, checked as they are."""
    from .pile_shear import CageZone, check_links, design_shear

    head, toe = geom.get("head_level_m"), geom.get("toe_level_m")
    if head is None or toe is None or head <= toe:
        return None, None
    runs = (curtailment or {}).get("runs") or []
    if runs:
        zones = [
            CageZone(
                r["top"],
                r["bottom"],
                r["cage"]["area_mm2"],
                r["cage"]["rings"][0]["radius"],
                max(g["diameter"] for g in r["cage"]["rings"]),
                min(g["diameter"] for g in r["cage"]["rings"]),
                max(r["lap_below_m"]),
                tuple((g["radius"], g["diameter"]) for g in r["cage"]["rings"][1:]),
            )
            for r in runs
            if r["cage"]["rings"]
        ]
        longitudinal = curtailment["weight_kg"]
    else:
        diameters = [g.diameter for g in chosen.rings]
        inner = tuple((g.radius, g.diameter) for g in chosen.rings[1:])
        zones = [
            CageZone(head, toe, chosen.area, chosen.outer.radius, max(diameters), min(diameters), 0.0, inner)
        ]
        from .curtailment import anchorage  # imports this module

        above = anchorage(settings, chosen)
        longitudinal = sum(
            r.area / 1e6 * STEEL_DENSITY * (head - toe + a) for r, a in zip(chosen.rings, above, strict=True)
        )
        geom["above_head_m"] = [round(a, 2) for a in above]
    if links is None:
        shear = design_shear(pile, settings, loads, zones)
    else:
        shear = check_links(pile, settings, loads, zones, links)
    volume = math.pi * pile.diameter**2 / 4 / 1e6 * (head - toe)
    total = longitudinal + shear["links_kg"]
    steel = {
        "longitudinal_kg": round(longitudinal, 1),
        "links_kg": shear["links_kg"],
        "total_kg": round(total, 1),
        "kg_per_m3": round(total / volume, 1),
        # Over the whole pile, bars with their laps, not the head section alone.
        "ratio_pct": round(100 * longitudinal / STEEL_DENSITY / volume, 2),
        "concrete_m3": round(volume, 2),
    }
    return shear, steel


def _alternatives(chosen: Arrangement, passing: list[Arrangement], key) -> list[Arrangement]:
    """The chosen cage, then the best passing cage for each number of rows and outer bar size."""
    best: dict[tuple, Arrangement] = {}
    for a in sorted(passing, key=key):
        best.setdefault((a.rows, a.outer.diameter), a)
    rest = [a for a in best.values() if a != chosen]
    return [chosen] + sorted(rest, key=key)[:7]
