"""Project inputs: everything the design needs that is not in the Plaxis workbook.

Dimensions of sections are in mm, levels in m (same datum as the Plaxis model),
stresses in MPa. Each element in the workbook (e.g. ``Pile(1)``) gets one
element input whose ``kind`` matches its element type.
"""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import clock
from .design.sheet_piles import DEFAULT_SECTION as DEFAULT_SHEET_PILE
from .design.sheet_piles import SECTION_NAMES as SHEET_PILE_SECTIONS
from .design.sheet_piles import normalise as _normalise_sheet_pile
from .drawn_inputs import DrawnElement
from .durability import bs6349_corrosion, bs6349_covers
from .elements import ElementType, parse_sheet_name
from .furniture_inputs import QuayFurniture, SectionFurniture
from .materials import (
    BAR_DIAMETERS,
    CONCRETE_GRADES,
    REINFORCEMENT_GRADES,
    SHEET_PILE_GRADES,
    STRUCTURAL_STEEL_GRADES,
)

ConcreteGrade = Literal[tuple(CONCRETE_GRADES)]  # type: ignore[valid-type]
RebarGrade = Literal[tuple(REINFORCEMENT_GRADES)]  # type: ignore[valid-type]
SteelGrade = Literal[tuple(STRUCTURAL_STEEL_GRADES)]  # type: ignore[valid-type]
SheetPileGrade = Literal[tuple(SHEET_PILE_GRADES)]  # type: ignore[valid-type]
SheetPileSection = Literal[tuple(SHEET_PILE_SECTIONS)]  # type: ignore[valid-type]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


def _mm(title: str, default: float | None = None, **kw) -> Field:
    return Field(default, title=title, json_schema_extra={"unit": "mm"}, **kw)


def _m(title: str, default: float | None = None, extra: dict | None = None, **kw) -> Field:
    return Field(default, title=title, json_schema_extra={"unit": "m", **(extra or {})}, **kw)


# A field shown on the form only while another field of the same object has one of these values.
STRUCTURAL_CASING = {"show_when": {"role": ["structural"]}}


# --- Project-wide settings -------------------------------------------------


# Where a project is built. One project can have several sites (e.g. two berths in different ports):
# each design section is placed at one of them, and may carry its own pin on the map.
class Site(_Model):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    name: str = Field("Site 1", title="Site name", min_length=1)
    lat: float | None = Field(None, title="Latitude", ge=-90, le=90)
    lon: float | None = Field(None, title="Longitude", ge=-180, le=180)
    note: str = Field("", title="Note")


class ProjectInfo(_Model):
    name: str = Field("New project", title="Project name", min_length=1)
    number: str = Field("", title="Project number")
    client: str = Field("", title="Client")
    location: str = Field("", title="Location")
    designer: str = Field("", title="Designed by")
    checker: str = Field("", title="Checked by")
    approver: str = Field("", title="Approved by")
    document_number: str = Field("", title="Calculation document number")
    revision: str = Field(
        "P01",
        title="Revision",
        description="Printed on the reports' cover.",
    )
    sites: list[Site] = Field(
        default_factory=list,
        title="Sites",
        description="Where the project is built, shown on the projects map. Set on the Project tab's map; "
        "not a design input.",
        json_schema_extra={"hidden": True},
    )


# National Annexes to EN 1992-1-1: the values that differ from the recommended ones. αcc for bending and
# axial load (3.1.6(1)P, 1.0 for everything else), the largest cot θ where shear acts with axial tension
# (6.2.3(2)), and punching (6.4.5): vRd,max / (ν·fcd) at the pile face and the most links can raise vRd,c.
# UK: NA to BS EN 1992-1-1, Table NA.1. Singapore: NA to SS EN 1992-1-1 with its Amendment 1, the same
# values. Ireland: NA to I.S. EN 1992-1-1, punching as recommended (EN 1992-1-1/A1).
NATIONAL_ANNEXES: dict[str, dict[str, float]] = {
    "eurocode": {"acc_bending": 1.0, "cot_tension": 2.5, "punch_face": 0.4, "punch_kmax": 1.5},
    "uk": {"acc_bending": 0.85, "cot_tension": 1.25, "punch_face": 0.5, "punch_kmax": 2.0},
    "singapore": {"acc_bending": 0.85, "cot_tension": 1.25, "punch_face": 0.5, "punch_kmax": 2.0},
    "ireland": {"acc_bending": 0.85, "cot_tension": 1.25, "punch_face": 0.4, "punch_kmax": 1.5},
}
ANNEX_NAMES = {
    "eurocode": "None (recommended values)",
    "uk": "UK (BS EN)",
    "singapore": "Singapore (SS EN)",
    "ireland": "Ireland (I.S. EN)",
}


class PartialFactors(_Model):
    national_annex: Literal["eurocode", "uk", "singapore", "ireland"] = Field(
        "eurocode",
        title="National Annex to EN 1992-1-1",
        description="None (default): the recommended values, with αcc as typed below. UK, Singapore and "
        "Ireland: αcc 0.85 in bending and axial load (1.0 in shear and the rest), and cot θ at most 1.25 "
        "for links where the element is in tension. UK and Singapore also change punching: 0.5·ν·fcd at "
        "the pile face, and links up to 2·vRd,c. A smaller αcc typed below is kept. The partial factors "
        "and crack limits stay as you set them.",
    )
    gamma_c: float = Field(1.5, title="γc concrete", gt=1)
    gamma_s: float = Field(1.15, title="γs reinforcement", gt=1)
    gamma_c_accidental: float = Field(1.2, title="γc accidental / seismic", ge=1)
    gamma_s_accidental: float = Field(1.0, title="γs accidental / seismic", ge=1)
    gamma_m0: float = Field(
        1.1, title="γM0 steel cross-section", ge=1, description="The office sheets use 1.10 for king piles."
    )
    gamma_m1: float = Field(
        1.1, title="γM1 steel buckling", ge=1, description="EN 1993-5 and the office sheets: 1.1."
    )
    alpha_cc: float = Field(
        1.0,
        title="αcc long-term factor",
        gt=0,
        le=1,
        description="1.0 as in the AdSec files and capacity sheets.",
    )
    deduct_bar_area: bool = Field(
        False,
        title="Deduct the concrete displaced by the bars",
        description="Off (default): the gross concrete area, as AdSec and the capacity sheets take it.",
    )
    steel_curve: Literal["adsec", "flat"] = Field(
        "adsec",
        title="Reinforcement stress-strain curve",
        description="As AdSec (default): AdSec's 500B strain-hardening curve, fyd rising to 1.08 fyd at 5% "
        "strain, the bars held to 4.5% (EN 1992-1-1 3.2.7(2) a); capacities land within 0.5% of the issued "
        "AdSec files. Flat: the horizontal top branch at fyd (3.2.7(2) b), 0.1-6% below AdSec.",
    )

    @property
    def _annex(self) -> dict[str, float]:
        return NATIONAL_ANNEXES[self.national_annex]

    @property
    def acc_bending(self) -> float:
        """αcc for bending and axial load."""
        return min(self.alpha_cc, self._annex["acc_bending"])

    @property
    def acc_other(self) -> float:
        """αcc for shear, torsion, punching, joints and bearing."""
        return self.alpha_cc

    @property
    def punch_face(self) -> float:
        """vRd,max / (ν·fcd) at the pile face, 6.4.5(3)."""
        return self._annex["punch_face"]

    @property
    def punch_kmax(self) -> float:
        """The most links can raise the punching resistance over vRd,c, 6.4.5(1)."""
        return self._annex["punch_kmax"]

    def cot_max(self, n: Any) -> Any:
        """The largest cot θ of the links for each axial force ``n`` (tension negative), 6.2.3(2)."""
        return np.where(np.asarray(n, float) < 0, self._annex["cot_tension"], 2.5)


class ReinforcementSettings(_Model):
    grade: RebarGrade = Field("B500B", title="Reinforcement grade")
    bar_diameters: list[int] = Field(
        default_factory=lambda: [10, 12, 16, 20, 25, 32],
        title="Bars available on this project",
        description="Only these sizes are used in any design.",
        json_schema_extra={"unit": "mm"},
    )
    min_clear_spacing: float = _mm("Minimum clear spacing (slabs and beams)", 50.0, gt=0)
    slab_min_clear_spacing: float = _mm(
        "Minimum clear spacing in slabs",
        32.0,
        gt=0,
        description="EC2 8.2(2): the larger bar's Ø, aggregate + 5 mm and 20 mm, at least; 32 mm lets Ø32 "
        "additional bars sit between Ø20 @ 150 mesh bars, as on the issued drawings.",
    )
    slab_min_bar_spacing: float | None = _mm(
        "Least spacing of additional slab bars",
        None,
        gt=0,
        description="Each set of additional bars in a slab is at this spacing or wider: 150 on a 150 mm "
        "mesh keeps Ø @ 150 (every gap) and Ø @ 300 (every second gap) and drops the bars @ 75 behind "
        "the mesh bars; more layers @ 150 take their place. Empty: no limit.",
    )
    max_spacing: float = _mm("Maximum bar spacing (slabs and beams)", 250.0, gt=0)
    spacing_step: float = _mm("Spacing increment (slabs and beams)", 25.0, gt=0)
    slab_spacings: list[float] = Field(
        default_factory=lambda: [150.0, 200.0],
        title="Slab mesh spacings",
        description="The only spacings of slab meshes (additional bars go in layers above the bottom mesh "
        "or below the top mesh, behind its bars). "
        "Empty: from the maximum spacing down in the spacing increment.",
        json_schema_extra={"unit": "mm"},
    )
    max_layers: int = Field(
        2,
        title="Maximum bar layers per face (beams, slab meshes)",
        ge=1,
        le=3,
        description="Slab additional bars take as many layers as the design needs, up to mid-depth.",
    )
    objective: Literal["min_steel", "min_cost"] = Field(
        "min_steel",
        title="Choose pile cages by",
        description="Least steel, or lowest cost: the steel and the placing of its bars at the two rates "
        "below, so fewer, bigger bars can win. With no placing cost it is the same as least steel. Beams "
        "and slabs always take the least steel.",
    )
    rebar_cost_per_tonne: float = Field(0.0, title="Reinforcement cost per tonne", ge=0)
    cost_per_bar_placed: float = Field(0.0, title="Placing cost per bar (per m)", ge=0)

    @field_validator("bar_diameters")
    @classmethod
    def _known_bars(cls, v: list[int]) -> list[int]:
        bad = [d for d in v if d not in BAR_DIAMETERS]
        if bad:
            raise ValueError(f"Unknown bar size(s): {bad}. Available: {BAR_DIAMETERS}")
        if not v:
            raise ValueError("Pick at least one bar size.")
        return sorted(set(v))


RowOption = Literal[1, 1.5, 2, 2.5, 3]


class PileReinforcement(_Model):
    even_bar_count: bool = Field(True, title="Even number of bars in each row")
    aggregate_size: float = _mm("Maximum aggregate size dg", 20.0, gt=0)
    min_clear_spacing: float = _mm(
        "Minimum clear spacing between bars",
        80.0,
        gt=0,
        description="Project value, between neighbouring bars of every row, measured around the circle. "
        "Never less than EN 1992-1-1 8.2(2): max(φ, dg + 5 mm, 20 mm).",
    )
    max_clear_spacing: float = _mm(
        "Maximum clear spacing between bars",
        200.0,
        gt=0,
        le=200,
        description="Outer row, around the periphery. EN 1992-1-1 9.8.5(3): at most 200 mm.",
    )
    row_clear_spacing: float | None = _mm(
        "Clear gap between rows",
        None,
        gt=0,
        description="Radial gap between rows. Empty: the EN 1992-1-1 8.2(2) minimum "
        "max(φ, dg + 5 mm, 20 mm) for the larger bar.",
    )
    rows: list[RowOption] = Field(
        default_factory=lambda: [1, 1.5, 2, 2.5, 3],
        title="Rows allowed",
        description="1.5 rows is a full outer row plus half as many bars behind every second bar, "
        "e.g. 26Ø32 + 13Ø16.",
    )
    extra_rows_only_when_needed: bool = Field(
        True,
        title="Use extra rows only when one row is not enough",
        description="Off: pick the lightest cage even if it has more rows.",
    )
    splice: Literal["lap", "coupler"] = Field("lap", title="Bar splices")
    lap_factor: float = Field(
        45.0,
        title="Lap length",
        gt=0,
        description="Lap length as a multiple of the bar diameter (45 gives 45φ).",
        json_schema_extra={"unit": "φ"},
    )
    head_anchorage_factor: float = Field(
        45.0,
        title="Bars into the element above",
        ge=0,
        description="The pile bars run on above the pile head into the beam or slab over it, as a multiple "
        "of the bar diameter (45 gives 45φ); counted in bar lengths, weights and costs. 0 for none.",
        json_schema_extra={"unit": "φ"},
    )
    max_steel_ratio: float = Field(
        4.0,
        title="Maximum steel ratio",
        gt=0,
        le=8,
        description="EN 1992-1-1 9.5.2(3): 4% outside laps and 8% at laps (recommended values). "
        "Above 4% only with couplers.",
        json_schema_extra={"unit": "%"},
    )
    links: Literal["unified", "zoned"] = Field(
        "unified",
        title="Links along the pile",
        description="Unified: one spacing over the whole pile, the closest one needed anywhere. "
        "Zoned: closer links only where shear, the slab connection or laps need them.",
    )
    shear_depth: Literal["0.8D", "feltham"] = Field(
        "0.8D",
        title="Effective depth for shear",
        description="0.8D: d = 0.8 × diameter, as in the office pile shear sheets. "
        "Feltham: d = r + 2rs/π (about 5% less).",
    )
    hoop_legs: Literal["two_legs", "feltham"] = Field(
        "two_legs",
        title="A circular link counts as",
        description="Two legs: 2 × the bar area, as in the office pile shear sheets. "
        "Feltham: π/2 × the bar area (the hoop's component across the shear).",
    )
    curtail: bool = Field(True, title="Reduce the reinforcement down the pile")
    curtailment: Literal["least_steel", "standard_lengths"] = Field(
        "least_steel",
        title="Choose the zones for",
        description="Least steel with zones of at least the minimum length, or bar lengths from the "
        "standard cut lengths where possible.",
    )
    shift_rule: bool = Field(
        False,
        title="Shift rule where the reinforcement reduces",
        description="EN 1992-1-1 9.2.1.3: where the bars reduce, those that go on also carry the N and M "
        "up to al = z·cot θ/2 (about 0.9 × diameter) back from the step, the bars that end counted less and "
        "less over their lap, so the heavier bars may run on further. For the piles and the "
        "combi wall infill. Off: not applied, as in the office's pile design; a pile that would fail with "
        "it says so in its notes.",
    )
    min_eccentricity: bool = Field(
        False,
        title="Minimum eccentricity of the axial force",
        description="EN 1992-1-1 6.1(4): with compression N the moment is at least N × max(D/30, 20 mm). "
        "For the piles and the combi wall infill. Off: not applied, as in the office's pile design; a pile "
        "that would fail with it says so in its notes.",
    )
    min_zone_length: float = _m("Minimum zone length", 3.0, gt=0)
    standard_bar_lengths: list[float] = Field(
        default_factory=lambda: [6.0, 8.0, 9.0, 12.0],
        title="Standard cut lengths",
        json_schema_extra={"unit": "m"},
    )
    max_bar_length: float = _m("Longest bar", 12.0, gt=0)

    @field_validator("rows")
    @classmethod
    def _some_rows(cls, v: list[float]) -> list[float]:
        if not v:
            raise ValueError("Allow at least one row option.")
        return sorted(set(v))

    @field_validator("standard_bar_lengths")
    @classmethod
    def _lengths(cls, v: list[float]) -> list[float]:
        if not v or any(x <= 0 for x in v):
            raise ValueError("Give at least one positive cut length.")
        return sorted(set(v))

    @model_validator(mode="after")
    def _checks(self) -> PileReinforcement:
        if self.min_clear_spacing >= self.max_clear_spacing:
            raise ValueError("The minimum clear spacing must be less than the maximum.")
        if self.max_steel_ratio > 4.0 and self.splice != "coupler":
            raise ValueError("A steel ratio above 4% needs couplers (EN 1992-1-1 9.5.2(3)).")
        if self.max_bar_length < self.min_zone_length:
            raise ValueError("The longest bar must be at least the minimum zone length.")
        return self


class Materials(_Model):
    """Project grades. Each element uses these unless it sets its own."""

    concrete: ConcreteGrade = Field("C40/50", title="Concrete grade (piles, slabs, beams)")
    infill_concrete: ConcreteGrade = Field("C32/40", title="Combi wall infill concrete grade")
    structural_steel: SteelGrade = Field("S355", title="Tube and casing steel grade")
    sheet_pile_steel: SheetPileGrade = Field("S355GP", title="Sheet pile steel grade")


_COVERS = bs6349_covers(50)
_CORROSION = bs6349_corrosion(50)


class Covers(_Model):
    """Project covers to the outer bars' links. Each element uses these unless it sets its own."""

    piles: float = _mm(
        "Piles", _COVERS["piles"], gt=0, description="BS 6349: 75 mm; EN 1992: XS3, at least 75 mm."
    )
    combi_infill: float = _mm(
        "Combi wall infill", _COVERS["combi_infill"], gt=0, description="BS 6349: 75 mm; EN 1992: XS2."
    )
    slab_top: float = _mm("Slab top", _COVERS["slab_top"], gt=0, description="BS 6349: 50 mm; EN 1992: XS1.")
    slab_bottom: float = _mm(
        "Slab bottom", _COVERS["slab_bottom"], gt=0, description="BS 6349: 50 mm; EN 1992: XS3."
    )
    beams: float = _mm("Beams", _COVERS["beams"], gt=0, description="BS 6349: 50 mm; EN 1992: XS3.")


class CorrosionAllowances(_Model):
    """Loss of steel thickness over the design life. Each element uses these unless it sets its own."""

    casing: float = _mm(
        "Pile casing",
        _CORROSION["casing"],
        ge=0,
        description="BS 6349-1-4:2021: splash zone. EN 1993-5: zone of high attack.",
    )
    combi_tube: float = _mm(
        "Combi wall tube",
        _CORROSION["combi_tube"],
        ge=0,
        description="BS 6349-1-4:2021: splash zone. EN 1993-5: zone of high attack.",
    )
    sheet_pile_per_face: float = _mm(
        "Sheet piles, per face",
        _CORROSION["sheet_pile_per_face"],
        ge=0,
        description="BS 6349-1-4:2021: continuous immersion. EN 1993-5: permanent immersion or intertidal.",
    )


class Durability(_Model):
    cover_code: Literal["en1992", "bs6349"] = Field(
        "bs6349",
        title="Covers from",
        description="Choosing the code or changing the design life fills in the covers below; "
        "they can still be edited.",
    )
    corrosion_code: Literal["en1993_5", "bs6349"] = Field(
        "bs6349",
        title="Corrosion allowances from",
        description="Choosing the code or changing the design life fills in the allowances below.",
    )
    covers: Covers = Field(default_factory=Covers, title="Covers")
    corrosion: CorrosionAllowances = Field(default_factory=CorrosionAllowances, title="Corrosion allowances")


class Cracking(_Model):
    """Crack widths under QP loads, and cracking from restrained temperature and shrinkage."""

    creep_coefficient: float = Field(
        2.0,
        title="Creep coefficient φ for QP stresses",
        ge=0,
        le=5,
        description="Cracked-section stresses under QP loads use Ec,eff = Ecm / (1 + φ).",
    )
    early_age_drop: float = Field(
        30.0,
        title="Early-age temperature drop T1",
        ge=0,
        json_schema_extra={"unit": "°C"},
        description="Peak hydration temperature to ambient (CIRIA C660). About 25 to 35 °C for 1 to 2 m "
        "sections with blended cements.",
    )
    seasonal_drop: float = Field(
        20.0, title="Seasonal temperature drop T2", ge=0, json_schema_extra={"unit": "°C"}
    )
    thermal_expansion: float = Field(
        10.0, title="Coefficient of thermal expansion", gt=0, json_schema_extra={"unit": "µε/°C"}
    )
    creep_factor: float = Field(
        0.65, title="K1 creep factor on restrained strain", gt=0, le=1, description="CIRIA C660: 0.65."
    )


class ExpansionJoints(_Model):
    """How Triton places the expansion (movement) joints along a berth. Positions are proposed per
    section on the Sections tab; they never change the elements' Plaxis results."""

    max_segment: float = _m(
        "Longest segment between joints",
        58.0,
        gt=0,
        description="No segment of deck and beams is longer than this. 58 m is the office's joint spacing.",
    )
    preferred_segment: float | None = _m(
        "Preferred segment length",
        None,
        gt=0,
        description="Empty: as few joints as the longest segment allows. Given: about this length, so a "
        "shorter value gives more joints.",
    )
    min_segment: float = _m(
        "Shortest segment",
        20.0,
        gt=0,
        description="No segment (end ones included) shorter than this.",
    )
    position: Literal["midway", "at_row", "anywhere"] = Field(
        "midway",
        title="Joint position against the pile rows",
        description="Mid-way between two rows of piles: the deck cantilevers half a bay each side. At a "
        "row: a doubled row of piles, one each side of the joint. Anywhere: every 0.5 m.",
    )
    furniture_clearance: float = _m(
        "Clear distance from fenders, bollards and other furniture",
        1.5,
        ge=0,
        description="Measured along the berth from the item's centre. Items are the section's furniture "
        "positions, else the fenders, bollards and other items priced each on the Costing tab.",
    )
    at_corners: bool = Field(
        True,
        title="A joint at each corner of a corner berth",
        description="Off: segments may run round a corner (lengths measured along the quay line).",
    )
    use_in_restraint: bool = Field(
        True,
        title="Beam and slab restraint checks use the segment lengths",
        description="On: the length between movement joints of each beam and slab is the longest segment "
        "of its part of the berth (the element's own length is used when there is no joint layout). Off: "
        "each element's own length between movement joints.",
    )


class ConstructionJointRules(_Model):
    """How the construction joints set on the elements are checked (EN 1992-1-1 6.2.5). The defaults
    follow the office's Final Design Report (Appendix 18, shear check at construction joint)."""

    lever_arm: float = Field(
        0.8,
        title="Lever arm z / d",
        gt=0.5,
        le=0.95,
        description="z = 0.8 d in the office report; 0.9 d is the usual EN 1992-1-1 value.",
    )
    effective_depth: Literal["cover", "bars"] = Field(
        "cover",
        title="Effective depth d",
        description="cover: d = h − cover (office report, 700 − 50 = 650). bars: to the centroid of the "
        "tension bars.",
    )
    sigma_n_area: Literal["d", "h"] = Field(
        "d",
        title="σn = N / (b × …)",
        description="d: N over b d (office report). h: N over the whole joint b h.",
    )
    actions: Literal["peak", "strip_mean"] = Field(
        "peak",
        title="Slab actions along the joint",
        description="peak: the largest shear at the joint (office report). strip_mean: the mean over the "
        "strip width, as the slab design.",
    )
    tension: Literal["separate", "add"] = Field(
        "separate",
        title="Tension across the joint",
        description="separate: the joint bars are the shear-friction steel alone, N counted through σn and "
        "bending checked in the element design (office report). add: the tension steel for N with M is added "
        "on top (more conservative).",
    )


class DesignSettings(_Model):
    code: Literal["EN 1992 / EN 1993 + BS 6349"] = Field("EN 1992 / EN 1993 + BS 6349", title="Design code")
    design_life_years: int = Field(50, title="Design life", ge=1, json_schema_extra={"unit": "years"})
    materials: Materials = Field(default_factory=Materials, title="Project grades")
    durability: Durability = Field(default_factory=Durability, title="Covers and corrosion")
    partial_factors: PartialFactors = Field(default_factory=PartialFactors, title="Partial factors")
    reinforcement: ReinforcementSettings = Field(default_factory=ReinforcementSettings, title="Reinforcement")
    piles: PileReinforcement = Field(default_factory=PileReinforcement, title="Pile reinforcement")
    cracking: Cracking = Field(default_factory=Cracking, title="Cracking and restraint")
    plate_positive_moment: Literal["auto", "sagging", "hogging"] = Field(
        "auto",
        title="Positive plate moments (M11, M22) in the workbook",
        description="Auto reads it from each workbook: away from the piles and walls the shears follow the "
        "slope of the moments, and the load the deck carries between them sets which way, whatever sign "
        "Plaxis gives the shears (Workbook tab, directions check). Sagging: positive M puts the bottom face "
        "of slabs and beams in tension; hogging: the top face. The sample model reads as hogging.",
    )
    beam_actions: Literal["peak_width", "integrated"] = Field(
        "peak_width",
        title="Beam bending and shear from the plates",
        description="Peak × width: the largest nodal M and Q per metre near each station times the beam "
        "width, as the calc report takes them. Integrated: the plate results fitted and integrated across "
        "the model's width (smaller where the mesh is coarse and noisy).",
    )
    beam_support_results: Literal["all", "faces"] = Field(
        "all",
        title="Beam results over piles and king piles",
        description="All: every Plaxis result along the beam is designed, over the supports too, as the "
        "office's beam designs take them. Faces: results inside a pile or king pile are left out as FE "
        "peaks in the connection; bending is taken at its faces and shear at d (or 2d) from them.",
    )
    shear_check_distance: Literal["d", "2d"] = Field(
        "d",
        title="Shear checked at (beams)",
        description="Distance from the support face. Slabs are always checked from 2d off the pile faces: "
        "nearer than that, punching governs.",
    )
    results_into_connection: float = _mm(
        "Results taken into the slab or beam above",
        100.0,
        ge=0,
        le=1000,
        description="Piles and king piles are designed up to this far above their top level, at the face "
        "inside the slab or beam, with the results there at their own level. Results higher up are FE "
        "peaks inside the connection and are ignored.",
    )
    joints: ExpansionJoints = Field(default_factory=ExpansionJoints, title="Expansion joints")
    construction_joints: ConstructionJointRules = Field(
        default_factory=ConstructionJointRules, title="Construction joints"
    )


# --- Element inputs ----------------------------------------------------------


_PROJECT_GRADE = "Empty: the project grade from Design settings."
_PROJECT_VALUE = "Empty: the project value from Design settings (Covers and corrosion)."


MainBar = Literal[10, 12, 14, 16, 20, 25, 28, 32, 40]
_LINK_TARGET = (
    "Spare capacity in the shear and torsion links, and in a slab's punching links and the bars added over "
    "its piles: at 0.9, 10% is kept. 1.0 (default): none. Where it cannot be kept, that part is designed to "
    "1.0 and a note says so."
)
_TARGET = (
    "Below 1.0 keeps spare capacity: the main bars are chosen so bending, axial force and crack width "
    "stay at or below it, e.g. 0.95 for 5% spare. Links and punching are still designed to 1.0, bars "
    "you set yourself are checked against 1.0, and an element passes at 1.0 as before."
)
_MAIN_BARS = (
    "Tick the sizes this element may use, e.g. only 25 and 32. None ticked: the project's bars "
    "(Design settings)."
)
_TOP_OF_CONCRETE = (
    "Empty: from the Plaxis plate level and the Clashes setting (top of concrete or mid-depth)."
)


def _top_of_concrete() -> Field:
    """A beam's or slab's own top of concrete (m): its soffit is this less its depth or thickness."""
    return _m("Top of concrete level", None, description=_TOP_OF_CONCRETE)


class _ConcreteSection(_Model):
    concrete: ConcreteGrade | None = Field(None, title="Concrete grade", description=_PROJECT_GRADE)
    crack_width_limit: float = _mm(
        "Crack width limit wk (QP)", 0.2, gt=0, le=0.5, description="0.2 mm in the BS 6349 design reports."
    )


class Casing(_Model):
    """Permanent steel casing around a pile over part of its length."""

    role: Literal["crack_only", "structural"] = Field(
        "crack_only",
        title="Is the casing designed?",
        description="No: the casing only removes the crack width check between its levels, and the "
        "concrete carries all forces. Yes: the casing works with the concrete; between its levels the "
        "forces are shared by E·I, as in the combi wall, and the casing itself is checked.",
    )
    top_level: float = _m(
        "Casing top level",
        2.7,
        description="At or above the pile's top level (slab soffit): the casing runs into the slab and "
        "covers the design top too (soffit + 10 cm), so no crack check there either.",
    )
    bottom_level: float = _m("Casing bottom level", -1.3)
    thickness: float = _mm("Casing wall thickness", 16.0, gt=0)
    corrosion_loss: float | None = _mm(
        "Corrosion loss over design life", None, ge=0, description=_PROJECT_VALUE
    )
    steel: SteelGrade | None = Field(None, title="Casing steel grade", description=_PROJECT_GRADE)
    connection_bar_count: int | None = Field(
        None,
        title="Bars welded to the casing at its top",
        ge=0,
        description="Where the casing stops, these bars (cover 0, welded to the pipe) and the cage carry "
        "the forces with no help from the casing.",
        json_schema_extra=STRUCTURAL_CASING,
    )
    connection_bar_diameter: int = Field(
        32, title="Welded bar diameter", json_schema_extra={"unit": "mm", **STRUCTURAL_CASING}
    )
    connection_length: float = _m(
        "Connection zone length",
        0.5,
        gt=0,
        description="Length checked without the casing, from the casing top upward (or the top of the pile "
        "downward when the casing reaches it).",
        extra=STRUCTURAL_CASING,
    )

    @model_validator(mode="after")
    def _levels(self) -> Casing:
        if self.bottom_level >= self.top_level:
            raise ValueError("Casing bottom level must be below its top level.")
        if self.corrosion_loss is not None and self.corrosion_loss >= self.thickness:
            raise ValueError("Corrosion loss must be less than the casing thickness.")
        return self


Surface = Literal["very smooth", "smooth", "rough", "indented"]
_SURFACE = (
    "Indented (keyed, e.g. Stremaform, μ 0.9) as the office report. EN 1992-1-1 6.2.5(2): very smooth "
    "(cast against steel or timber), smooth (slipformed, or left without treatment after vibration), "
    "rough (at least 3 mm roughness at about 40 mm spacing, e.g. raked or exposed aggregate) or "
    "indented (shear keys)."
)


class PileJoint(_Model):
    """A construction joint across the pile at a level: the pile top under the slab or beam, or a pour
    break."""

    level: float = _m(
        "Joint level Z", 0.0, description="e.g. the pile top level for the joint into the slab."
    )
    surface: Surface = Field("indented", title="Joint surface", description=_SURFACE)
    note: str = Field("", title="Note", description="e.g. Pile to slab, pour break.")


class BeamJoint(_Model):
    """A construction joint in a beam: a horizontal joint at a level (the beam cast in lifts, or up to the
    slab soffit), or a vertical stop end at a position along the beam."""

    kind: Literal["level", "along"] = Field(
        "level",
        title="Joint",
        description="level: horizontal, at level Z. along: vertical, at a position along the beam (X or Y "
        "along it).",
    )
    at: float = _m("Level Z, or position along the beam", 0.0)
    surface: Surface = Field("indented", title="Joint surface", description=_SURFACE)
    note: str = Field("", title="Note", description="e.g. Slab soffit, first lift.")


class SlabJoint(_Model):
    """A construction joint through the slab along a line: at an X or a Y, or at a beam's face (the slab cast
    against a beam)."""

    line: Literal["at X", "at Y", "beam face"] = Field(
        "at X",
        title="Joint line",
        description="at X: the joint runs along Y at that X (bars along X cross it). at Y: along X at that "
        "Y. beam face: the slab's joint with the beam named, at the beam's face.",
    )
    at: float | None = _m("X or Y of the line", None, description="Not used at a beam face.")
    beam: str = Field("", title="Beam (beam face)", description="e.g. Front Beam.")
    start: float | None = _m("From (along the line)", None, description="Empty: the whole slab.")
    end: float | None = _m("To (along the line)", None)
    surface: Surface = Field("indented", title="Joint surface", description=_SURFACE)
    note: str = Field("", title="Note", description="e.g. Pour 1 / pour 2.")


_JOINTS = (
    "Each joint is checked in the design (EN 1992-1-1 6.2.5 shear across it, and the bars crossing it carry "
    "the tension there); where the bars are not enough, the additional bars at that joint are given."
)


class PileInput(_ConcreteSection):
    kind: Literal["pile"] = "pile"
    target_utilisation: float = Field(
        1.0,
        title="Design up to a utilisation of",
        ge=0.5,
        le=1.0,
        description=_TARGET,
    )
    link_utilisation: float = Field(
        1.0,
        title="Design links up to a utilisation of",
        ge=0.5,
        le=1.0,
        description=_LINK_TARGET,
    )
    main_bars: list[MainBar] = Field(
        default_factory=list,
        title="Main bar sizes for this element",
        description=_MAIN_BARS,
        json_schema_extra={"unit": "mm"},
    )
    diameter: float = _mm("Pile diameter", 1200.0, gt=0)
    cover: float | None = _mm("Cover to links", None, gt=0, description=_PROJECT_VALUE)
    link_diameter: float = _mm(
        "Smallest link diameter",
        10.0,
        gt=0,
        description="The links are designed: every size from this one up is tried at pitches of 100, 150 "
        "or 200 mm, and the one that passes with the least link steel is kept.",
    )
    link_size: float | None = _mm(
        "Your link size",
        None,
        gt=0,
        description="Leave empty to let Triton choose, or set it (e.g. 12) to design the pile with these "
        "links: they are checked and their utilisation shown.",
    )
    link_spacing: float | None = _mm(
        "Your link spacing",
        None,
        gt=0,
        description="Empty: the largest of 100, 150 or 200 mm that works. Set: used wherever EN 1992 9.5.3 "
        "allows it (closer near the slab and at laps), and checked.",
    )
    count: int | None = Field(
        None,
        title="Number of piles",
        ge=1,
        description="Piles of this type in the section. Empty: counted from the workbook.",
    )
    bar_count: int | None = Field(
        None,
        title="Bars in the outer row",
        ge=6,
        description="Leave empty to let Triton choose, or fix it (e.g. 26 for a 1200 mm pile).",
    )
    head_level: float | None = _m(
        "Top level of the pile (slab soffit)",
        None,
        description="The pile is designed up to the design top, 10 cm above this (the distance is in "
        "Design settings); results higher up are inside the slab and ignored. Empty: every result is used.",
    )
    casing: Casing | None = Field(
        None,
        title="This pile has a permanent steel casing",
        description="Tick it and give the casing's top and bottom levels: there is no crack width check "
        "between them. Leave it unticked for a plain concrete pile.",
    )
    construction_joints: list[PileJoint] = Field(
        default_factory=list, title="Construction joints", description=_JOINTS
    )


class CorrosionZone(_Model):
    """Loss of tube wall over one length, from the zone above (or the top) down to ``bottom_level``."""

    name: str = Field("", title="Zone name", description="As the office sheet's columns, e.g. Splash.")
    bottom_level: float = _m("Zone bottom level", 0.0)
    outside: float = _mm("Loss on the sea side", 0.0, ge=0, description="The outside face towards the sea.")
    land: float | None = _mm(
        "Loss on the land side",
        None,
        ge=0,
        description="The outside face towards the land. As the office sheets, the tube's diameter (and "
        "so its E·I and the infill's share) takes the average of the two sides, its wall thickness the "
        "larger loss. Empty: the same as the sea side.",
    )
    inside: float = _mm(
        "Loss inside the tube", 0.0, ge=0, description="Where the tube has no concrete; 0 where it is filled."
    )

    @property
    def mean_outside(self) -> float:
        """The loss off the diameter: the average of the sea and land sides."""
        return self.outside if self.land is None else (self.outside + self.land) / 2

    @property
    def max_outside(self) -> float:
        """The loss off the wall thickness: the larger of the two sides."""
        return self.outside if self.land is None else max(self.outside, self.land)


def _office_tube_zones() -> list[CorrosionZone]:
    # The office's king pile sheets: splash, immersion, immersion with soil, soil (filled), then the
    # steel-only length below the infill with 1.75 mm lost inside as well. BS 6349-1-4 mean losses; no
    # loss on the land side above -14.5 where the fill behind is cement stabilised sand.
    return [
        CorrosionZone(name="Splash", bottom_level=-0.5, outside=4.5, land=0.0),
        CorrosionZone(name="Submerged", bottom_level=-14.5, outside=2.5, land=0.0),
        CorrosionZone(name="Submerged & soil", bottom_level=-16.12, outside=2.5, land=1.75),
        CorrosionZone(name="Soil", bottom_level=-25.0, outside=1.75, land=1.75),
        CorrosionZone(name="Soil (steel only)", bottom_level=-39.0, outside=1.75, land=1.75, inside=1.75),
    ]


class CombiWallInput(_Model):
    kind: Literal["combi_wall"] = "combi_wall"
    target_utilisation: float = Field(
        1.0,
        title="Design up to a utilisation of",
        ge=0.5,
        le=1.0,
        description=_TARGET,
    )
    link_utilisation: float = Field(
        1.0,
        title="Design links up to a utilisation of",
        ge=0.5,
        le=1.0,
        description=_LINK_TARGET,
    )
    main_bars: list[MainBar] = Field(
        default_factory=list,
        title="Main bar sizes for this element",
        description=_MAIN_BARS,
        json_schema_extra={"unit": "mm"},
    )
    tube_diameter: float = _mm("King pile tube diameter", 1626.0, gt=0)
    tube_thickness: float = _mm("Tube wall thickness", 18.0, gt=0)
    corrosion_loss: float | None = _mm(
        "Corrosion loss over design life", None, ge=0, description=_PROJECT_VALUE
    )
    steel: SteelGrade | None = Field(None, title="Tube steel grade", description=_PROJECT_GRADE)
    concrete: ConcreteGrade | None = Field(None, title="Infill concrete grade", description=_PROJECT_GRADE)
    concrete_bottom_level: float = _m("Concrete infill bottom level", -25.0)
    top_level_to_ignore: float | None = _m(
        "Top level of the king pile (front beam soffit)",
        None,
        description="Results more than the distance set in Design settings (default 10 cm) above it are "
        "inside the front beam and ignored. Empty: every result is used.",
    )
    cover: float | None = _mm("Cover to infill links", None, gt=0, description=_PROJECT_VALUE)
    link_diameter: float = _mm(
        "Smallest infill link diameter",
        10.0,
        gt=0,
        description="The links are designed: from this size up, the first that carries the shear.",
    )
    bar_count: int | None = Field(
        None,
        title="Infill bars in the outer row",
        ge=6,
        description="Leave empty to let Triton choose, or fix it.",
    )
    count: int | None = Field(
        None,
        title="Number of king piles",
        ge=1,
        description="King piles in the section. Empty: counted from the workbook.",
    )
    tube_share: Literal["ei_split", "all"] = Field(
        "ei_split",
        title="Actions on the tube",
        description="E·I split: where filled, the tube takes its E·I share of the actions and the infill "
        "the rest; below the infill the tube takes everything. All: the tube carries every action along "
        "its length (the infill is still designed for its share).",
    )
    tube_check: Literal["office", "ec3"] = Field(
        "office",
        title="Tube check",
        description="Office sheets: elastic, class 4 effective properties wherever d/t > 90ε², filled or "
        "not. EN 1993: plastic where filled (EN 1993-5 5.5.4(9)), shell buckling to EN 1993-1-6 where empty.",
    )
    tube_forces: Literal["corresponding", "with_moment"] = Field(
        "corresponding",
        title="Tube forces per zone",
        description="Always corresponding values: each check takes one result's own N, V and M (one king "
        "pile, level and combination), never each one's largest from different results. Corresponding: the "
        "zone's sheet shows the result that governs. With moment: it shows the zone's largest moment with "
        "its own N and V, as the office pipe sheet; every result is still checked.",
    )

    @field_validator("tube_forces", mode="before")
    @classmethod
    def _no_largest_together(cls, v: Any) -> Any:
        # Saved walls: the largest N, V and M together is gone (Ahmed, 2026-12-30: corresponding values).
        return "corresponding" if v == "largest_together" else v

    corrosion_zones: list[CorrosionZone] = Field(
        default_factory=_office_tube_zones,
        title="Corrosion by zone",
        description="From the top down; the last zone runs on to the toe. Losses on the sea side, the land "
        "side and inside the tube (only where it has no concrete). The values are the office's king pile "
        "sheets: splash 4.5 / 0, immersion 2.5 / 0 to −14.5, 2.5 / 1.75 to −16.12, soil 1.75 / 1.75 to "
        "−25, then 1.75 inside too below the infill. The E·I share of the infill is worked out zone by "
        "zone, with each filled zone's average of the sea and land sides. Empty: the single loss above, "
        "outside only.",
    )
    buckling_length_factor: float = Field(
        0.7,
        title="Column buckling length factor",
        gt=0,
        le=2,
        description="Lcr = factor × L, L from the king pile top level down to the firm soil level "
        "(or the toe).",
    )
    firm_soil_level: float | None = _m(
        "Firm soil level (column buckling)",
        None,
        description="L of the column buckling check runs from the king pile top level down to here, as the "
        "office sheet's 'length between the pile head and the firm soil'. Empty: down to the toe.",
    )
    column_ei: float | None = Field(
        None,
        title="Equivalent EI of the whole king pile",
        gt=0,
        json_schema_extra={"unit": "kN·m²"},
        description="For N_cr = π²·EI/Lcr², e.g. from a SAP frame model of the king pile (the office sheet: "
        "7.14E+15 N·mm² = 7.14E+06 kN·m²). Empty: the zones' E·I_eff averaged over the length.",
    )
    tube_fy: float | None = Field(
        None,
        title="Tube yield strength fy",
        gt=0,
        json_schema_extra={"unit": "MPa"},
        description="Empty: from the grade and the wall thickness (EN 10025-2: S355 is 345 MPa over 16 mm). "
        "The office sheet takes 355 MPa for the 18 mm tube.",
    )
    buckling_curve: Literal["a", "b", "c"] = Field(
        "c",
        title="Column buckling curve",
        description="c as the office sheets; EN 1994 gives a for filled tubes.",
    )
    fabrication_class: Literal["A", "B", "C"] = Field(
        "B",
        title="Tube fabrication quality class",
        description="EN 1993-1-6 Table D.1, for local buckling below the infill (A excellent, B high, "
        "C normal).",
    )

    @model_validator(mode="after")
    def _tube(self) -> CombiWallInput:
        if self.tube_diameter <= 2 * self.tube_thickness:
            raise ValueError("Tube thickness must be less than half the diameter.")
        if self.corrosion_loss is not None and self.corrosion_loss >= self.tube_thickness:
            raise ValueError("Corrosion loss must be less than the tube thickness.")
        for z in self.corrosion_zones:
            if z.max_outside + z.inside >= self.tube_thickness:
                raise ValueError(f"Corrosion to {z.bottom_level:g} m must be less than the tube thickness.")
        levels = [z.bottom_level for z in self.corrosion_zones]
        if levels != sorted(levels, reverse=True):
            raise ValueError("Corrosion zones go from the top down: each bottom level below the one before.")
        return self


class SheetPileZone(_Model):
    """A corrosion zone of the sheet pile wall, from the zone above down to its bottom level."""

    bottom_level: float = _m("Zone bottom level", 0.0)
    front: float = _mm("Loss, front face", 0.0, ge=0)
    back: float = _mm("Loss, back face", 0.0, ge=0)


def _office_spw_zones() -> list[SheetPileZone]:
    # The office's Durability run: splash, immersion, immersion with soil behind, soil; no loss at the
    # back above −14.5 where the fill is cement stabilised sand.
    return [
        SheetPileZone(bottom_level=-0.5, front=4.5, back=0.0),
        SheetPileZone(bottom_level=-14.5, front=2.5, back=0.0),
        SheetPileZone(bottom_level=-16.12, front=2.5, back=1.75),
        SheetPileZone(bottom_level=-19.0, front=1.75, back=1.75),
    ]


class SheetPileIgnore(_Model):
    """Leave N or V out of the sheet pile checks, for one combination or all of them, where Plaxis
    gives values the sheet pile does not carry. The result shows both: as Plaxis and as designed."""

    combination: str = Field(
        "All combinations",
        title="Combination",
        description="As in the workbook (e.g. PT-B-Apron), or All combinations.",
    )
    ignore_n: bool = Field(False, title="Ignore N")
    ignore_q: bool = Field(False, title="Ignore Q (shear)")


_HIDDEN = {"hidden": True}


class SheetPileInput(_Model):
    kind: Literal["sheet_pile_wall"] = "sheet_pile_wall"
    section_name: SheetPileSection = Field(
        DEFAULT_SHEET_PILE, title="Sheet pile section", description="ArcelorMittal AZ, AU or PU range"
    )
    steel: SheetPileGrade | None = Field(None, title="Steel grade", description=_PROJECT_GRADE)
    # Kept so saved projects still open; the section's catalogue values are used.
    area: float | None = Field(None, gt=0, json_schema_extra=_HIDDEN)
    elastic_modulus: float | None = Field(None, gt=0, json_schema_extra=_HIDDEN)
    plastic_modulus: float | None = Field(None, gt=0, json_schema_extra=_HIDDEN)
    section_class: Literal[1, 2, 3, 4] = Field(2, json_schema_extra=_HIDDEN)
    class_from: Literal["auto", "catalogue", "flange"] = Field(
        "auto",
        title="Section class",
        description="flange: from b / tf / ε of the corroded flange (EN 1993-5 Table 5.1), as "
        "Durability; catalogue: never better than the class ArcelorMittal lists; auto: flange where "
        "the real flange width is known (AZ 14-770, or given), else catalogue.",
    )
    use_wel_only: bool = Field(
        False, title="Use Wel only", description="No plastic modulus for class 1 and 2."
    )
    flange_width: float | None = _mm(
        "Flange width b",
        None,
        gt=0,
        description="For the class and the water pressure factor. Empty: the real b for AZ 14-770 "
        "(351 mm, as Durability), else Triton's estimate (Durability's Sheet pile tab shows b).",
    )
    web_angle: float | None = Field(
        None,
        title="Web angle α",
        gt=0,
        lt=90,
        description="Empty: Triton's estimate (see flange width).",
        json_schema_extra={"unit": "°"},
    )
    gamma_m0: float = Field(1.0, title="γM0", gt=0, description="EN 1993-5 5.1.1 (4)")
    gamma_m1: float = Field(1.1, title="γM1", gt=0, description="EN 1993-5 5.1.1 (4); UK NA 1.0")
    buckling_length: float | None = _m(
        "Buckling length",
        None,
        gt=0,
        description="EN 1993-5 Figure 5.8; only matters where N is checked. Empty: 0.7 L, L from the "
        "top of the wall to the firm soil level, as the office's combi sheet.",
    )
    firm_soil_level: float | None = _m(
        "Firm soil level",
        None,
        description="For the assumed buckling length. Empty: the toe of the wall in the results.",
    )
    eccentricity: float = _mm("Eccentricity of N", 0.0, ge=0, description="Adds N e to M, as Durability.")
    differential_head: float = _m(
        "Differential water head",
        0.0,
        ge=0,
        description="Over 5 m, fy for bending is reduced by ρP (EN 1993-5 5.2.4, Table 5.2).",
    )
    welded_interlocks: bool = Field(False, title="Welded interlocks", description="ρP = 1.0")
    beta_b: float = Field(
        0.8,
        title="βB (U-piles)",
        gt=0,
        le=1,
        description="Reduction of the moduli of U-piles for interlock shear (EN 1993-5 5.2.2 (2), National "
        "Annex). 0.8 and βD 0.55: Durability's UK example for unwelded, uncrimped single piles. Not used for "
        "AZ.",
    )
    beta_d: float = Field(
        0.55,
        title="βD (U-piles)",
        gt=0,
        le=1,
        description="Reduction of the inertia of U-piles for buckling (EN 1993-5 5.2.3 (4)). "
        "Not used for AZ.",
    )
    top_level: float | None = _m(
        "Top level of the wall (capping beam soffit)",
        None,
        description="Straining actions above this level are ignored, in the design and in the exports. "
        "Empty: every result is used.",
    )
    # The project's single allowance; the design uses the zones.
    corrosion_loss_per_face: float | None = Field(
        None, ge=0, title="Corrosion loss per face", json_schema_extra={"unit": "mm", **_HIDDEN}
    )
    corrosion_zones: list[SheetPileZone] = Field(
        default_factory=_office_spw_zones,
        title="Corrosion zones",
        description="Top down, front and back loss of each zone down to its bottom level; the design "
        "takes front + back off every plate. The values are the office's sample run.",
    )
    shear: Literal["Q_13", "Q_23", "slope"] = Field(
        "Q_13",
        title="Shear",
        description="Q_13: Plaxis's shear of the vertical bending (M_11). Slope of the moment: the shear "
        "the bending needs, V = dM/dz down each line of nodes (equilibrium). Plaxis plate shears can be "
        "several times the moment slope at a fixed head, near the toe or at a bend in the wall.",
    )
    vertical_axis: Literal["1", "2"] = Field(
        "1",
        title="Vertical local axis",
        description="Which Plaxis local axis of the wall's plates is vertical. 1: M_11, N_1 and Q_13 are the "
        "sheet pile's bending, axial force and shear. 2: M_22, N_2 and Q_23 are. The upload check reads the "
        "axes from the results (Workbook tab); check them in the Plaxis model when unsure.",
    )
    along_wall: Literal["shown", "counted"] = Field(
        "shown",
        title="Bending along the wall (M_22)",
        description="A sheet pile wall has no section depth for bending along its length: what resists it is "
        "the bending of its own flange and web plates, t² fy / 4 per metre of height. Shown: the "
        "utilisation is shown beside the result but does not change it (EN 1993-5 checks the vertical "
        "bending only). Counted: it counts in the wall's utilisation. A large M_22 in Plaxis usually means "
        "the plate was given the same stiffness both ways; sheet pile plates are normally given a far "
        "smaller EI and EA along the wall.",
    )
    ignore: list[SheetPileIgnore] = Field(
        default_factory=list,
        title="Ignore N or Q",
        description="Where Plaxis values are suspect: the result shows the check with every action "
        "and the one with these left out.",
    )

    @field_validator("section_name", mode="before")
    @classmethod
    def _known_section(cls, v: Any) -> str:
        # The field was free text before the design came in: an unknown name falls back to the default.
        name = _normalise_sheet_pile(v if isinstance(v, str) else None)
        return name if name in SHEET_PILE_SECTIONS else DEFAULT_SHEET_PILE

    @model_validator(mode="after")
    def _zones_descend(self) -> SheetPileInput:
        levels = [z.bottom_level for z in self.corrosion_zones]
        if any(b >= a for a, b in zip(levels, levels[1:], strict=False)):
            raise ValueError("Sheet pile corrosion zones must go down, top zone first.")
        return self


class DiaphragmWallInput(_ConcreteSection):
    """A reinforced concrete diaphragm wall as the front wall: a vertical plate in Plaxis (like the sheet
    pile wall), designed per metre run with vertical bars on both faces, horizontal bars, shear links and
    QP crack widths (EN 1992-1-1)."""

    kind: Literal["diaphragm_wall"] = "diaphragm_wall"
    thickness: float = _mm(
        "Wall thickness", 1000.0, gt=0, description="The grab (panel) width across the wall."
    )
    panel_width: float = _mm(
        "Panel length along the berth",
        2800.0,
        gt=0,
        description="One grab bite; sets the bars per cage, the cage weights and the panels in the costing.",
    )
    cover: float | None = _mm(
        "Cover to the outer bars",
        None,
        gt=0,
        description="Empty: the project's pile cover (75 mm), cast against soil under bentonite.",
    )
    top_level: float | None = _m(
        "Top level of the wall (capping beam soffit)",
        None,
        description="Results more than the distance set in Design settings (default 10 cm) above it are "
        "inside the capping beam and ignored. Empty: every result is used.",
    )
    crack_width_limit: float = _mm(
        "Crack width limit wk (QP), front (sea) face", 0.2, gt=0, le=0.5, description="0.2 mm as BS 6349."
    )
    crack_width_limit_back: float = _mm("Crack width limit wk (QP), back (soil) face", 0.2, gt=0, le=0.5)
    front_face: Literal["auto", "positive", "negative"] = Field(
        "auto",
        title="Front (sea) face is in tension under",
        description="auto: the sign of the largest M_11, as a wall retaining soil bends towards the sea "
        "in its span. positive / negative: M_11 of that sign puts the front face in tension.",
    )
    shear: Literal["Q_13", "Q_23"] = Field(
        "Q_13", title="Shear", description="Q_13: the shear of the vertical bending (M_11)."
    )
    vertical_spacings: list[float] = Field(
        default_factory=lambda: [100.0, 125.0, 150.0, 200.0],
        title="Vertical bar spacings",
        json_schema_extra={"unit": "mm"},
        description="Centre to centre on each face; bars in a second layer sit behind the first.",
    )
    horizontal_spacings: list[float] = Field(
        default_factory=lambda: [150.0, 200.0, 250.0],
        title="Horizontal bar spacings",
        json_schema_extra={"unit": "mm"},
    )
    max_layers: int = Field(2, title="Most vertical bar layers per face", ge=1, le=3)
    min_zone_length: float = _m(
        "Shortest zone of vertical bars",
        3.0,
        gt=0,
        description="The bars change no more often down the wall.",
    )
    link_diameter: float = _mm(
        "Smallest link diameter",
        12.0,
        gt=0,
        description="Links where the shear needs them: from this size up, the first that carries it.",
    )
    count: int | None = Field(
        None,
        title="Number of panels",
        ge=1,
        description="Panels in the section. Empty: the wall's length in the workbook over the panel length.",
    )

    @model_validator(mode="after")
    def _sizes(self) -> DiaphragmWallInput:
        if not self.vertical_spacings or not self.horizontal_spacings:
            raise ValueError("Give at least one vertical and one horizontal bar spacing.")
        if any(s <= 0 for s in self.vertical_spacings + self.horizontal_spacings):
            raise ValueError("Bar spacings must be positive.")
        return self


class SlabMesh(_Model):
    diameter: int = Field(16, title="Bar diameter", json_schema_extra={"unit": "mm"})
    spacing: float = _mm("Spacing", 150.0, gt=0)
    layers: int = Field(1, title="Layers", ge=1, le=2)


class PunchingDepth(_Model):
    x: float = _m("Pile X", 0.0)
    y: float = _m("Pile Y", 0.0)
    thickness: float = _mm("Slab thickness at the pile", 700.0, gt=0)


class CraneArea(_Model):
    """Factored mobile crane minus factored live load from the SAP model, per metre, over a plan area."""

    x_from: float = _m("X from", 0.0)
    x_to: float = _m("X to", 0.0)
    y_from: float = _m("Y from", 0.0)
    y_to: float = _m("Y to", 0.0)
    mx: float = Field(0.0, title="Mx", json_schema_extra={"unit": "kNm/m"})
    my: float = Field(0.0, title="My", json_schema_extra={"unit": "kNm/m"})
    vx: float = Field(0.0, title="Vx", json_schema_extra={"unit": "kN/m"})
    vy: float = Field(0.0, title="Vy", json_schema_extra={"unit": "kN/m"})
    nx: float = Field(0.0, title="Nx (compression +)", json_schema_extra={"unit": "kN/m"})
    ny: float = Field(0.0, title="Ny (compression +)", json_schema_extra={"unit": "kN/m"})

    @model_validator(mode="before")
    @classmethod
    def _no_twisting(cls, data: Any) -> Any:
        # The SAP output gives Mx, My, Vx, Vy, Nx and Ny only; older projects may carry an Mxy.
        if isinstance(data, dict):
            data = {k: v for k, v in data.items() if k != "mxy"}
        return data


class SlabVoids(_Model):
    """Circular voids cast in the slab (e.g. PVC pipes), running across the quay between the beams."""

    diameter: float = _mm("Void diameter", 500.0, gt=0)
    spacing: float = _mm(
        "Spacing",
        700.0,
        gt=0,
        description="Centre to centre, across the voids (along the berth when they run across the quay).",
    )
    centre_depth: float | None = _mm(
        "Centre below the top",
        None,
        gt=0,
        description="Depth of the voids' centre below the top of the slab. Empty: mid-depth.",
    )
    direction: Literal["X", "Y"] = Field(
        "X", title="Voids run along", description="The global axis the voids run along (X: across the quay)."
    )
    start_offset: float = _m(
        "Start from the front beam face",
        1.0,
        ge=0,
        description="Solid slab between the front beam and the voids.",
    )
    end_offset: float = _m(
        "End before the rear beam face",
        1.0,
        ge=0,
        description="Solid slab between the voids and the rear beam.",
    )
    first_at: float | None = _m(
        "First void at",
        None,
        description="Global coordinate across the voids (Y when they run along X) of one void's centre; "
        "the others "
        "follow at the spacing. Empty: half a spacing in from the slab's edge.",
    )
    positions: list[float] = Field(
        default_factory=list,
        title="Void positions",
        description="Global coordinates across the voids of every void's centre, when they are not at a "
        "regular "
        "spacing. Empty: from the spacing.",
        json_schema_extra={"unit": "m"},
    )
    at_piles: Literal["stop", "leave_out"] = Field(
        "stop",
        title="Where a pile passes",
        description="Stop: the voids stop short of every pile and start again beyond it, so the slab is "
        "solid over the piles and punching is checked on the solid slab. Leave out: a void that would "
        "come near a pile is left out along its whole length.",
    )
    clear_to_piles: float = _mm(
        "Clear to the pile faces",
        150.0,
        ge=0,
        description="Solid concrete kept between a pile's face and the nearest void.",
    )


class Manhole(_Model):
    """An opening in the deck (a manhole or a pit), not in the Plaxis model: the bars it cuts go to
    trimmer bars each side."""

    name: str = Field("Manhole 1", title="Manhole")
    x: float = _m("Centre X", 0.0)
    y: float = _m("Centre Y", 0.0)
    size_x: float = _mm("Size along X", 1000.0, gt=0, description="Inside size in plan.")
    size_y: float = _mm("Size along Y", 1000.0, gt=0)
    depth: float | None = _mm(
        "Pit depth",
        None,
        gt=0,
        description="Empty: through the slab. Set: a pit from the top with the rest of the slab under it.",
    )
    floor_load: float = Field(10.0, title="Load on the pit floor", ge=0, json_schema_extra={"unit": "kPa"})


class Channel(_Model):
    """A service channel cast into the deck, not in the Plaxis model: the slab's actions go round it
    through its walls and base."""

    name: str = Field("Channel 1", title="Channel")
    direction: Literal["X", "Y"] = Field("Y", title="Runs along")
    start: float = _m("From", 0.0, description="Where it starts along its direction (m, model coordinate).")
    end: float = _m("To", 10.0)
    at: float = _m("Centre line at", 0.0, description="Its centre line, across its direction (m).")
    width: float = _mm("Inside width", 600.0, gt=0)
    depth: float = _mm("Inside depth", 500.0, gt=0, description="From the top of the slab.")
    walls: float = _mm("Wall thickness", 250.0, gt=0)
    base: float | None = _mm(
        "Base thickness",
        None,
        gt=0,
        description="Empty: what the slab leaves under it. Deeper than the slab: the base hangs below the "
        "soffit.",
    )
    floor_load: float = Field(10.0, title="Load in the channel", ge=0, json_schema_extra={"unit": "kPa"})

    @model_validator(mode="after")
    def _ends(self) -> Channel:
        if self.end <= self.start:
            raise ValueError(f"{self.name}: 'To' must be past 'From'")
        return self


class SlabInput(_ConcreteSection):
    kind: Literal["slab"] = "slab"
    target_utilisation: float = Field(
        1.0,
        title="Design up to a utilisation of",
        ge=0.5,
        le=1.0,
        description=_TARGET,
    )
    link_utilisation: float = Field(
        1.0,
        title="Design links up to a utilisation of",
        ge=0.5,
        le=1.0,
        description=_LINK_TARGET,
    )
    main_bars: list[MainBar] = Field(
        default_factory=list,
        title="Main bar sizes for this element",
        description=_MAIN_BARS,
        json_schema_extra={"unit": "mm"},
    )
    thickness: float = _mm("Slab thickness", 700.0, gt=0)
    top_level: float | None = _top_of_concrete()
    positive_moment: Literal["project", "sagging", "hogging"] = Field(
        "project",
        title="Positive plate moments (this element)",
        description="Project: the Design settings value. Sagging: positive M11/M22 puts the bottom bars in "
        "tension; hogging: the top bars. For a model whose plates do not share one sign (the office's "
        "AdSec deck strips take the Plaxis moment x -1, its beams as they are).",
    )
    cover_top: float | None = _mm("Top cover", None, gt=0, description=_PROJECT_VALUE)
    cover_bottom: float | None = _mm("Bottom cover", None, gt=0, description=_PROJECT_VALUE)
    strips: Literal["uniform", "column_and_field"] = Field(
        "column_and_field",
        title="Reinforcement layout",
        description="Column and field strips: strips from the front beam to the rear beam, each designed "
        "for the moments across its width (peak or average, below), every column strip together "
        "and every field strip together, station by station. Uniform: bars per 1 m cell, zoned.",
    )
    strip_direction: Literal["X", "Y"] = Field(
        "X",
        title="Strips run along",
        description="The global axis the strips run along, from the wall to the rear beam (across the quay).",
    )
    column_strip_width: float = _m(
        "Column strip width",
        2.2,
        gt=0,
        description="Centred on each line of piles along the strip.",
    )
    field_strip_width: float = _m(
        "Field strip width",
        2.0,
        gt=0,
        description="Centred between two lines of piles; it passes through no pile.",
    )
    strip_moments: Literal["peak", "average"] = Field(
        "peak",
        title="Moment across a strip",
        description="Peak (default, as the calc report and its AdSec strips): at each cut, the node with "
        "the largest moment across the strip's width, with its own N. Average: the moment and N averaged "
        "across the width, which spreads the peaks over the piles.",
    )
    stations: list[float] = Field(
        default_factory=list,
        title="Station boundaries",
        description="Distances (m) from the sea side: from the front wall line (the front beam's centre), "
        "increasing towards the rear beam. Empty: a station 2 m each side of every row of piles, and the "
        "spans between them. Stations can also be set on the diagram on the Design tab.",
        json_schema_extra={"unit": "m"},
    )
    station_thicknesses: list[float] = Field(
        default_factory=list,
        title="Thickness at each station",
        description="mm, one per station from the front beam (for a slab that slopes or steps): the bars "
        "along the strips at each station are designed at its own thickness, as the calc report's AdSec "
        "strips. Empty: one thickness (the slab thickness) everywhere. The bars across the strips, shear, "
        "punching and restraint keep the slab thickness.",
        json_schema_extra={"unit": "mm"},
    )
    corner_zone: Literal["strips", "own"] = Field(
        "strips",
        title="Corner zone",
        description="A corner berth: In the strips: each part's column and field strips run up to the "
        "corner. Designed on its own: each part's strips stop on a line square across the deck, the corner "
        "zone length short of the corner's wedge (the deck past the square line through the back end of "
        "the line halving the corner); the wedge and those metres are designed per 1 m cell, each side of "
        "the halving line in its own part's bar directions.",
    )
    corner_zone_length: float = _m(
        "Corner zone length, each side of the corner",
        5.0,
        gt=0,
        description="How far short of the corner's wedge each part's strips stop, square to the part.",
    )
    twisting: Literal["ignore", "wood_armer"] = Field(
        "ignore",
        title="Twisting moment Mxy",
        description="Ignore (the office's method and the AdSec files): M11 with N1 only, M22 with N2 only, "
        "nothing counted twice. Wood–Armer: Mxy added to both M11 and M22 as design moments, which is safer "
        "where the slab twists, round the piles.",
    )
    punching_face_beta: Literal["ec2", "office"] = Field(
        "ec2",
        title="Punching β at the pile face",
        description="EC2 6.4.5(3): the same β as at the basic control perimeter u1 (1 + 0.6πe/(D + 4d)). "
        "Office sheets: β0 = 1 + 0.6πe/D, from the pile diameter itself, which is larger.",
    )
    shear_links: Literal["office", "ec2"] = Field(
        "office",
        title="Shear links carry",
        description="Office: V = Asw/s · 0.8d · 0.8fyk (θ = 45°), as in the office slab sheets. "
        "EC2: 6.2.3 with cot θ = 2.5, z = 0.9d and fyk/γs (about 3 times more per link).",
    )
    zone_size: float = _m(
        "Zone grid",
        1.0,
        gt=0.2,
        le=5,
        description="Cells of this size carry either the basic mesh or heavier bars in a zone.",
    )
    peaks: Literal["peak", "face_mean", "ring_mean", "envelope_face_mean"] = Field(
        "face_mean",
        title="Moments at the pile faces",
        description="Peak: as they are. Face mean: each face on its own, from the face out to one slab "
        "thickness over the pile diameter plus the slab thickness each side, per combination. Ring mean: "
        "all round the pile over one diameter (mixes opposite faces). Envelope then face mean: each node's "
        "worst value over the combinations, then the face mean. The Method tab explains each.",
    )

    @field_validator("peaks", mode="before")
    @classmethod
    def _old_peaks(cls, v: object) -> object:
        # Saved before the methods were named: "design" was the peak, "average" the default averaging.
        return {"design": "peak", "average": "face_mean"}.get(v, v) if isinstance(v, str) else v

    min_zone_length: float = _m(
        "Shortest additional bars", 2.5, gt=0, description="Shortest length of a zone of additional bars."
    )
    layout_bottom_x: Literal["mesh_and_additional", "mesh_only"] = Field(
        "mesh_and_additional",
        title="Bottom, reinforcement in X direction",
        description="A mesh with additional bars, or a mesh only.",
    )
    layout_bottom_y: Literal["mesh_and_additional", "mesh_only"] = Field(
        "mesh_and_additional",
        title="Bottom, reinforcement in Y direction",
        description="A mesh with additional bars, or a mesh only.",
    )
    layout_top_x: Literal["mesh_and_additional", "mesh_only"] = Field(
        "mesh_and_additional",
        title="Top, reinforcement in X direction",
        description="A mesh with additional bars, or a mesh only.",
    )
    layout_top_y: Literal["mesh_and_additional", "mesh_only"] = Field(
        "mesh_and_additional",
        title="Top, reinforcement in Y direction",
        description="A mesh with additional bars, or a mesh only.",
    )
    mesh_bottom_x: SlabMesh | None = Field(
        None,
        title="Basic mesh, bottom, reinforcement in X direction",
        description="Empty: the mesh with the least steel.",
    )
    mesh_bottom_y: SlabMesh | None = Field(
        None,
        title="Basic mesh, bottom, reinforcement in Y direction",
        description="Empty: the mesh with the least steel.",
    )
    mesh_top_x: SlabMesh | None = Field(
        None,
        title="Basic mesh, top, reinforcement in X direction",
        description="Empty: the mesh with the least steel.",
    )
    mesh_top_y: SlabMesh | None = Field(
        None,
        title="Basic mesh, top, reinforcement in Y direction",
        description="Empty: the mesh with the least steel.",
    )
    punching_thickness: float | None = _mm(
        "Thickness for punching",
        None,
        gt=0,
        description="Sloped slab: the depth at the piles when it differs (e.g. 720 mm with 700 mm for "
        "bending). Empty: the slab thickness. Single piles can be set in the punching results.",
    )
    punching_piles: list[str] = Field(
        default_factory=list,
        title="Punching for",
        description="The pile types checked for punching. Empty: every pile type with heads under the slab "
        "(not under a beam).",
    )
    punching_per: Literal["type", "head"] = Field(
        "type",
        title="Punching design",
        description="One per pile type: every head of a type gets the design of its worst head, as detailed "
        "on site (each head's own check is still shown). Per head: each head its own links.",
    )
    punching_fix: Literal["bars", "report"] = Field(
        "bars",
        title="Punching that links cannot carry",
        description="Bars: where vEd is over kmax·vRd,c, bars are added over the pile (face in tension, both "
        "ways) until ρl is enough, and links carry the rest. Report: the check fails and says what would fix "
        "it (more bars, or a thicker slab at the pile).",
    )
    punching_depths: list[PunchingDepth] = Field(
        default_factory=list,
        title="Slab thickness at single piles",
        description="For punching only, e.g. on a slope.",
    )
    manholes: list[Manhole] = Field(
        default_factory=list,
        title="Manholes and pits",
        description="Openings in the deck that the Plaxis model does not have (Openings tab).",
    )
    channels: list[Channel] = Field(
        default_factory=list,
        title="Service channels",
        description="Channels cast into the deck that the Plaxis model does not have (Openings tab).",
    )
    crane: list[CraneArea] = Field(
        default_factory=list,
        title="Mobile crane additions",
        description="From the SAP model: factored crane minus factored live load, per metre, added to every "
        "ULS combination over each area.",
    )
    joint_spacing: float = _m(
        "Length between movement joints",
        58.0,
        gt=0,
        description=(
            "For the temperature and shrinkage restraint check (restraint from length / thickness); "
            "58 m is the office's joint spacing."
        ),
    )
    restraint_factor: float | None = Field(
        0.5,
        title="Restraint factor R",
        ge=0,
        le=1,
        description="Empty: from the length between joints and the thickness (ACI 207.2R, a wall on its "
        "base), which gives about 1 for a slab.",
    )
    restraint_check: Literal["off", "report", "design"] = Field(
        "off",
        title="Restraint cracking (temperature and shrinkage)",
        description="Off: no check; temperature and shrinkage come in as axial tension in the combinations, "
        "as the office's slab design. Report only: the restraint crack width of the bars along the quay is "
        "shown but does not choose the bars. Design: every mesh along the quay must also control it.",
    )
    crack_width_limit: float = _mm("Crack width limit wk (QP), top face", 0.2, gt=0, le=0.5)
    crack_width_limit_bottom: float = _mm(
        "Crack width limit wk (QP), bottom face",
        0.2,
        gt=0,
        le=0.5,
        description="e.g. tighter where the soffit is in the splash zone",
    )
    shear_in_tension: Literal["none", "ec2"] = Field(
        "none",
        title="Concrete shear resistance in tension",
        description="None: where the slab is in tension in the direction of the shear, the links carry it "
        "all, as the office's slab sheets. EC2 6.2.2(1): VRd,c reduced by 0.15·σcp for the tension.",
    )
    voids: SlabVoids | None = Field(
        None,
        title="Circular voids (PVC pipes)",
        description="Voids cast in the slab between the beams: bending on the voided section, shear on the "
        "webs between the voids with links in the webs only; the voids stop short of the piles, so the slab "
        "is solid over them.",
    )
    construction_joints: list[SlabJoint] = Field(
        default_factory=list, title="Construction joints", description=_JOINTS
    )


class TieBars(_Model):
    """A group of straight tie bars from a bollard back into the deck, at a plan angle."""

    count: int = Field(3, title="Bars", ge=1)
    diameter: int = Field(32, title="Bar diameter", json_schema_extra={"unit": "mm"})
    angle: float = Field(
        0.0,
        title="Plan angle",
        ge=-90,
        le=90,
        description="From the line straight back from the quay face (0°), positive one way along the quay.",
        json_schema_extra={"unit": "°"},
    )


def _office_ties() -> list[TieBars]:
    # As the office drawing SC-502: 2Ø32 straight back, and a fan of 3Ø32 at 45° each side.
    return [TieBars(count=2, angle=0.0), TieBars(count=3, angle=45.0), TieBars(count=3, angle=-45.0)]


class Bollard(_Model):
    """A bollard on the front beam, tied back into the deck by straight bars (the fender loads are
    carried by the beam's own bars)."""

    capacity: float = Field(150.0, title="Bollard capacity", gt=0, json_schema_extra={"unit": "t"})
    load_factor: float = Field(
        0.75,
        title="Load factor",
        gt=0,
        description="On the rated capacity, taken as the characteristic mooring load. 0.75 is the office "
        "report's mooring factor (Table 3-6, ULS 01: 1.5 × ψ0 0.5); 1.5 treats mooring as the leading "
        "action.",
    )
    ties: list[TieBars] = Field(default_factory=_office_ties, title="Tie bars")
    tie_slope: float = Field(
        8.11,
        title="Tie bar slope in elevation",
        ge=0,
        lt=60,
        description="The ties run down from the bollard into the slab's bottom layer (8.11° on SC-502).",
        json_schema_extra={"unit": "°"},
    )
    lap_length: float = _mm(
        "Lap with the slab bottom bars", 1600.0, gt=0, description="SC-502: at least 1600 mm."
    )
    line_height: float = _m("Line pull height above the cope", 0.35, gt=0)
    max_line_angle: float = Field(
        60.0,
        title="Line angle above horizontal up to",
        ge=0,
        le=90,
        description="For the uplift on the beam.",
        json_schema_extra={"unit": "°"},
    )
    span: float | None = _m(
        "Beam span either side (king pile spacing)",
        None,
        gt=0,
        description="Empty: the truss check's king pile spacing, else 3.2 m.",
    )
    extra_bar: int = Field(25, title="Extra longitudinal bar", json_schema_extra={"unit": "mm"})
    extra_link: int = Field(16, title="Extra link bar", json_schema_extra={"unit": "mm"})
    slab_thickness: float = _mm("Slab thickness beyond the thickening", 700.0, gt=0)
    thickening: float | None = _mm(
        "Slab thickness at the bollard",
        1400.0,
        gt=0,
        description="The slab thickened behind the beam at the bollard (the office's 1.4 m). Empty: none.",
    )
    thickening_length: float = _m("Thickening length back from the beam", 3.0, gt=0)
    thickening_width: float = _m("Thickening width along the quay", 4.0, gt=0)
    slab_bar: int = Field(20, title="Slab mesh bar at the step", json_schema_extra={"unit": "mm"})
    slab_spacing: float = _mm("Slab mesh spacing at the step", 150.0, gt=0)


class BeamRoom(_Model):
    """A room cut into the beam from the top (e.g. for electrical work), over part of its length.

    The beam keeps a floor under the room and a wall on each side (and a roof when the room does
    not reach the top); Triton checks that section where the room is and designs its extra bars.
    """

    name: str = Field("Room 1", title="Room")
    start: float = _m(
        "From",
        0.0,
        description="Position along the beam where the room starts (m, as on the beam's diagrams).",
    )
    end: float = _m("To", 3.0, description="Position along the beam where the room ends (m).")
    height: float = _mm("Room height", 1700.0, gt=0)
    width: float = _mm("Room width", 1000.0, gt=0, description="Inside width, across the beam.")
    bottom: float | None = _mm(
        "Concrete below",
        None,
        gt=0,
        description="Floor thickness under the room. Empty: beam depth − roof − room height. When set, the "
        "room height is what is left.",
    )
    top: float = _mm(
        "Roof", 0.0, ge=0, description="Concrete over the room. 0: open at the top (removable covers)."
    )
    front_wall: float | None = _mm(
        "Sea-side wall",
        None,
        gt=0,
        description="Wall thickness on the sea side. Empty: the room is centred (equal walls).",
    )
    floor_load: float = Field(
        10.0,
        title="Floor load",
        ge=0,
        description="Imposed load on the room floor (equipment), characteristic.",
        json_schema_extra={"unit": "kPa"},
    )

    @model_validator(mode="after")
    def _ends(self) -> BeamRoom:
        if self.end <= self.start:
            raise ValueError(f"{self.name}: 'To' must be past 'From'")
        return self


class FrontBeamTruss(_Model):
    """The office's strut-and-tie check of the front beam between king piles (service loads)."""

    pile_spacing: float | None = _m(
        "King pile spacing",
        None,
        gt=0,
        description="Empty: from the king piles inside the beam in the workbook (3.2 m on Section 01a).",
    )
    crane_load: float = Field(
        900.0,
        title="Crane load on the beam",
        ge=0,
        description="Per metre along the beam (the office's 90 t/m).",
        json_schema_extra={"unit": "kN/m"},
    )
    surcharge: float = Field(
        35.0, title="Surcharge", ge=0, description="The office's 3.5 t/m².", json_schema_extra={"unit": "kPa"}
    )
    unit_weight: float = Field(
        25.0, title="Reinforced concrete weight", gt=0, json_schema_extra={"unit": "kN/m³"}
    )
    slab_width: float = _m(
        "Slab width carried by the beam",
        3.0,
        ge=0,
        description="Tributary width of deck slab behind the beam.",
    )
    slab_thickness: float = _mm("Slab thickness", 700.0, ge=0)
    bollard_slab_thickness: float | None = _mm(
        "Slab thickness at bollards",
        1400.0,
        gt=0,
        description="The slab is thickened at the bollards; checked as a second case. Empty: no such case.",
    )
    working_stress: float = Field(
        100.0,
        title="Allowable tie stress",
        gt=0,
        description="Service stress in the bottom bars; the office's 1 t/cm² for a 0.1 mm crack width.",
        json_schema_extra={"unit": "MPa"},
    )


class BeamInput(_ConcreteSection):
    kind: Literal["front_beam", "rear_beam", "transverse_beam"] = "front_beam"
    target_utilisation: float = Field(
        1.0,
        title="Design up to a utilisation of",
        ge=0.5,
        le=1.0,
        description=_TARGET,
    )
    link_utilisation: float = Field(
        1.0,
        title="Design links up to a utilisation of",
        ge=0.5,
        le=1.0,
        description=_LINK_TARGET,
    )
    main_bars: list[MainBar] = Field(
        default_factory=list,
        title="Main bar sizes for this element",
        description=_MAIN_BARS,
        json_schema_extra={"unit": "mm"},
    )
    width: float | None = _mm(
        "Beam width", None, gt=0, description="Empty: the beam's width in the Plaxis model."
    )
    depth: float = _mm("Beam depth", 2000.0, gt=0)
    top_level: float | None = _top_of_concrete()
    cover: float | None = _mm("Cover to links", None, gt=0, description=_PROJECT_VALUE)
    positive_moment: Literal["project", "sagging", "hogging"] = Field(
        "project",
        title="Positive plate moments (this element)",
        description="Project: the Design settings value. Sagging: positive M11/M22 puts the bottom bars in "
        "tension; hogging: the top bars. For a model whose plates do not share one sign (the office's "
        "AdSec deck strips take the Plaxis moment x -1, its beams as they are).",
    )
    link_diameter: float = _mm("Link diameter", 16.0, gt=0)
    spikes: Literal["keep", "remove"] = Field(
        "keep",
        title="Spikes in the Plaxis results",
        description="Keep: every node's value is designed for, as it is. Remove: a lone node more than "
        "the spike ratio times every node within 1 m of it is replaced by their mean, and a node more than "
        "the ratio times the average across the width at its station by that average; each place is listed. "
        "Peak-width actions only (Design settings).",
    )
    spike_ratio: float = Field(
        1.5,
        title="Spike ratio",
        ge=1.1,
        le=5.0,
        description="Remove spikes: how many times its neighbours (or the width average) a value must be "
        "to count as a spike.",
    )
    joint_spacing: float = _m(
        "Length between movement joints",
        58.0,
        gt=0,
        description=(
            "For the temperature and shrinkage restraint check (restraint from length / depth); "
            "58 m is the office's joint spacing."
        ),
    )
    restraint_factor: float | None = Field(
        None,
        title="Restraint factor R",
        ge=0,
        le=1,
        description="Empty: from the length between joints and the depth (edge restraint, ACI 207.2R).",
    )
    crack_width_limit: float = _mm("Crack width limit wk (QP), top face", 0.2, gt=0, le=0.5)
    crack_width_limit_bottom: float = _mm(
        "Crack width limit wk (QP), bottom face",
        0.2,
        gt=0,
        le=0.5,
        description="e.g. tighter where the soffit is in the splash zone",
    )
    bollard: Bollard | None = Field(
        None, title="Bollard", description="Front beam: a bollard and its tie bars. Empty: no bollard check."
    )
    truss: FrontBeamTruss | None = Field(
        None,
        title="Truss model between king piles",
        description="Front beam: struts from the loads down to the king pile heads, tied by the bottom bars. "
        "Empty: no truss check.",
    )
    rooms: list[BeamRoom] = Field(
        default_factory=list,
        title="Rooms in the beam",
        description="Rooms cut into the beam from the top, e.g. for electrical work. Each is checked on the "
        "section left (floor and walls) for the Plaxis actions over its length.",
    )
    construction_joints: list[BeamJoint] = Field(
        default_factory=list,
        title="Construction joints",
        description=_JOINTS + " The slab's joint at the beam face is set on the slab.",
    )


ElementInput = Annotated[
    PileInput | CombiWallInput | SheetPileInput | DiaphragmWallInput | SlabInput | BeamInput,
    Field(discriminator="kind"),
]

_KIND_FOR_TYPE = {
    ElementType.PILE: PileInput,
    ElementType.COMBI_WALL: CombiWallInput,
    ElementType.SHEET_PILE_WALL: SheetPileInput,
    ElementType.DIAPHRAGM_WALL: DiaphragmWallInput,
    ElementType.SLAB: SlabInput,
    ElementType.FRONT_BEAM: BeamInput,
    ElementType.REAR_BEAM: BeamInput,
    ElementType.TRANSVERSE_BEAM: BeamInput,
}


def with_project_grades(element: Any, materials: Materials, durability: Durability | None = None) -> Any:
    """A copy of ``element`` with every unset grade, cover and corrosion allowance taken from the project."""
    d = durability or Durability()
    cv, co = d.covers, d.corrosion
    update: dict[str, Any] = {}
    if isinstance(element, CombiWallInput):
        update = {"concrete": element.concrete or materials.infill_concrete}
        update["steel"] = element.steel or materials.structural_steel
        update["cover"] = _or(element.cover, cv.combi_infill)
        update["corrosion_loss"] = _or(element.corrosion_loss, co.combi_tube)
    elif isinstance(element, SheetPileInput):
        update = {"steel": element.steel or materials.sheet_pile_steel}
        update["corrosion_loss_per_face"] = _or(element.corrosion_loss_per_face, co.sheet_pile_per_face)
    elif isinstance(element, _ConcreteSection):
        update = {"concrete": element.concrete or materials.concrete}
        if isinstance(element, PileInput):
            update["cover"] = _or(element.cover, cv.piles)
        elif isinstance(element, SlabInput):
            update["cover_top"] = _or(element.cover_top, cv.slab_top)
            update["cover_bottom"] = _or(element.cover_bottom, cv.slab_bottom)
        elif isinstance(element, BeamInput):
            update["cover"] = _or(element.cover, cv.beams)
        elif isinstance(element, DiaphragmWallInput):
            update["cover"] = _or(element.cover, cv.piles)
        casing = getattr(element, "casing", None)
        if casing is not None:
            update["casing"] = casing.model_copy(
                update={
                    "steel": casing.steel or materials.structural_steel,
                    "corrosion_loss": _or(casing.corrosion_loss, co.casing),
                }
            )
    return element.model_copy(update=update)


def pile_cover(pile: PileInput, settings: DesignSettings) -> float:
    """The pile's cover to links, or the project cover when it has none of its own."""
    return settings.durability.covers.piles if pile.cover is None else pile.cover


def _or(value: float | None, default: float) -> float:
    return default if value is None else value


def default_element(name: str) -> ElementInput | None:
    """Default inputs for an element found in the workbook (e.g. 'Pile(2)')."""
    parsed = parse_sheet_name(f"{name}-X")
    if parsed is None:
        return None
    cls = _KIND_FOR_TYPE.get(parsed.spec.type)
    if cls is None:
        return None
    if cls is BeamInput:
        # The office's current sizes (width x depth): front beam 2.0 x 1.6 m, rear beam 2.0 x 2.0 m.
        kind = parsed.spec.type.value
        if kind == "front_beam":
            return BeamInput(kind=kind, width=2000.0, depth=1600.0, truss=FrontBeamTruss())
        if kind == "rear_beam":
            return BeamInput(kind=kind, width=2000.0, depth=2000.0)
        return BeamInput(kind=kind, depth=2000.0)
    return cls()


# --- Project -------------------------------------------------------------------


def _now() -> str:
    return clock.stamp()


# --- Costing -------------------------------------------------------------------


class CarbonFactors(_Model):
    """Embodied carbon per unit of material, for the Costing tab. They do not change any design."""

    concrete: float | None = Field(
        None,
        title="Concrete",
        ge=0,
        description="From the supplier's EPD or your office's carbon database, for the concrete mix used.",
        json_schema_extra={"unit": "kgCO2e/m³"},
    )
    rebar: float | None = Field(None, title="Reinforcement", ge=0, json_schema_extra={"unit": "kgCO2e/t"})
    steel: float | None = Field(
        None,
        title="Structural steel (tubes and sheet piles)",
        ge=0,
        json_schema_extra={"unit": "kgCO2e/t"},
    )


class SteelPrice(_Model):
    """A priced steel element: a sheet pile section, a tube, a casing and so on."""

    name: str = Field("AZ 26-700", title="Steel element", description="e.g. AZ 26-700, tube 1626 × 18")
    unit: Literal["t", "m²", "m"] = Field("t", title="Priced per")
    price: float | None = Field(None, title="Price", ge=0)
    mass: float | None = Field(
        None,
        title="Mass per m² or per m",
        ge=0,
        description="For the tonnage when priced per m² (kg/m²) or per m (kg/m).",
        json_schema_extra={"unit": "kg"},
    )


class PilePrice(_Model):
    """Bored piles are priced per linear metre with an allowance of reinforcement included."""

    diameter: float = _mm("Pile diameter", 1200.0, gt=0)
    price_per_m: float | None = Field(None, title="Price per linear metre", ge=0)
    rebar_included: float = Field(
        150.0,
        title="Reinforcement included",
        ge=0,
        description="What the price per metre allows for; designed reinforcement above it is added at the "
        "reinforcement price.",
        json_schema_extra={"unit": "kg/m"},
    )


def _office_steel_prices() -> list[SteelPrice]:
    return [SteelPrice(name="AZ 26-700", unit="t", mass=155.2), SteelPrice(name="King pile tube", unit="t")]


class Prices(_Model):
    """Unit prices for the Costing tab. They do not change any design."""

    @model_validator(mode="before")
    @classmethod
    def _usd_default(cls, data: Any) -> Any:
        # Saved before USD became the default (2026-09-24): "EGP" was the old default, not a choice.
        if isinstance(data, dict) and "currency_default" not in data and data.get("currency") == "EGP":
            data = {**data, "currency": "USD"}
        return data

    currency: str = Field("USD", title="Currency")
    currency_default: int = Field(
        2, json_schema_extra=_HIDDEN, description="Set by Triton: which default the currency was saved with."
    )
    concrete_slab: float | None = Field(
        None, title="Concrete, slab", ge=0, json_schema_extra={"unit": "per m³"}
    )
    concrete_beams: float | None = Field(
        None, title="Concrete, beams", ge=0, json_schema_extra={"unit": "per m³"}
    )
    concrete_infill: float | None = Field(
        None,
        title="Concrete, combi wall infill",
        ge=0,
        description="Empty: the beam concrete price.",
        json_schema_extra={"unit": "per m³"},
    )
    concrete_diaphragm_wall: float | None = Field(
        None,
        title="Diaphragm wall, excavated and concreted",
        ge=0,
        description="Grab excavation under bentonite and tremie concrete. Empty: the beam concrete price.",
        json_schema_extra={"unit": "per m³"},
    )
    rebar: float | None = Field(
        None,
        title="Reinforcement",
        ge=0,
        description="Slab, beams, combi infill, diaphragm wall, and pile reinforcement above what the "
        "pile price includes.",
        json_schema_extra={"unit": "per t"},
    )
    steel: float | None = Field(
        None,
        title="Structural steel",
        ge=0,
        description="For steel elements with no price of their own below.",
        json_schema_extra={"unit": "per t"},
    )
    steel_elements: list[SteelPrice] = Field(
        default_factory=_office_steel_prices, title="Steel elements (AZ sheet piles, tubes, …)"
    )
    piles: list[PilePrice] = Field(
        default_factory=lambda: [PilePrice()], title="Bored piles, per linear metre with reinforcement"
    )
    carbon: CarbonFactors = Field(default_factory=CarbonFactors, title="Embodied carbon factors")


OFFICE_LINE_STYLE = "T{d}-Reinforcement Section"  # the office's Revit line style for each bar size


class BarLayer(_Model):
    """How one bar size is drawn: its AutoCAD layer and its Revit line style or detail family."""

    diameter: int = Field(16, title="Bar", json_schema_extra={"unit": "mm"})
    cad_layer: str = Field("T16-Reinforcement Section", title="AutoCAD layer")
    revit_line_style: str = Field(
        "T16-Reinforcement Section",
        title="Revit line style",
        description="Bars along the view; made if the template lacks it.",
    )
    revit_section_type: str = Field(
        "",
        title="Revit family type, cut bar",
        description="Detail component at each cut bar of this size, as 'Family: Type'. Empty: the cut bar "
        "family below.",
    )
    revit_line_type: str = Field(
        "",
        title="Revit family type, bar line",
        description="Line-based detail component for bars along the view, as 'Family: Type'. Empty: a "
        "detail line in the line style.",
    )

    @model_validator(mode="before")
    @classmethod
    def _office_names(cls, data):
        """Projects saved with the first placeholders (REBAR-16) take the office names."""
        if isinstance(data, dict) and data.get("diameter") is not None:
            d = data["diameter"]
            data = dict(data)
            for k in ("cad_layer", "revit_line_style"):
                if data.get(k) in (None, "", f"REBAR-{d}"):
                    data[k] = OFFICE_LINE_STYLE.format(d=d)
        return data


def _office_bar_layers() -> list[BarLayer]:
    return [BarLayer(diameter=d) for d in BAR_DIAMETERS]


# The general notes on every sheet, as the office's sheets carry them (generic wording: no names).
SHEET_NOTES = [
    "THIS DRAWING SHALL BE READ IN CONJUNCTION WITH THE GENERAL NOTES DRAWINGS AND ALL OTHER RELEVANT "
    "DRAWINGS AND SPECIFICATIONS.",
    "ALL DIMENSIONS ARE IN MILLIMETRES UNLESS OTHERWISE STATED.",
    "ALL LEVELS ARE IN METRES REFERRED TO CHART DATUM (CD).",
    "DO NOT SCALE FROM THIS DRAWING. USE THE FIGURED DIMENSIONS ONLY.",
    "CONCRETE GRADE, CONCRETE COVER AND LAP LENGTHS ARE AS PER THE DESIGN REPORT UNLESS OTHERWISE STATED.",
    "THE CONTRACTOR SHALL CHECK ALL DIMENSIONS AND LEVELS ON SITE BEFORE STARTING THE WORK.",
    "THE CONTRACTOR SHALL NOTIFY THE ENGINEER IMMEDIATELY IN CASE OF ANY CLASH OF ELEMENTS, BARS OR "
    "EMBEDDED ITEMS AND EXISTING STRUCTURES.",
    "SHOP DRAWINGS OF THE REINFORCEMENT SHALL CONSIDER THE REINFORCEMENT OF THE CONNECTING BEAMS, SLABS "
    "AND PILES TO AVOID CLASHING OF BARS, AND SHALL BE SUBMITTED TO THE ENGINEER FOR APPROVAL BEFORE "
    "FABRICATION.",
]


class DrawingSettings(_Model):
    """Names used by the AutoCAD and Revit drawing exports. They do not change any design."""

    bars: list[BarLayer] = Field(
        default_factory=_office_bar_layers,
        title="Bars: layer, line style and family type by diameter",
        description="A size not listed is drawn on T<Ø>-Reinforcement Section.",
    )
    cut_bar_family: str = Field(
        "DET_Rebar_Dot Bar_Dar: Section Bar",
        title="Revit family, cut bar (dot)",
        description="'Family: Type'. Its DAR_BAR DIAMETER is set to the bar. Empty or not loaded: a "
        "filled dot.",
    )
    pile_section_family: str = Field(
        "DET_Round_Col_RFT_Dar: Round Col-RFT",
        title="Revit family, pile section",
        description="Placed at each pile cage section with its bar and link parameters set. Empty or not "
        "loaded: drawn with lines and dots.",
    )
    stirrup_family: str = Field(
        "DET_Rebar_51_Dar 1: Rebar_51",
        title="Revit family, closed link (beam sections)",
        description="Its DAR_A and DAR_B are set to the link's outside size. Empty or not loaded: lines.",
    )
    additional_bars_x_family: str = Field(
        "RFT_ADD_MODIFIED: RFT_ADD_TOP HL",
        title="Revit family, slab additional bars horizontal on the plan",
        description="On the slab plans (the berth left to right, the sea at the bottom), one per strip and "
        "bar set of the bars horizontal on the plan: the bars in Y direction.",
    )
    additional_bars_y_family: str = Field(
        "RFT_ADD_MODIFIED: RFT_ADD_TOP VL",
        title="Revit family, slab additional bars vertical on the plan",
        description="On the slab plans, one per strip and bar set of the bars vertical on the plan: the bars "
        "in X direction (towards the sea).",
    )
    lap_factor: float = Field(
        45.0,
        title="Additional bars run past their zone by",
        gt=0,
        json_schema_extra={"unit": "Ø"},
        description="Each end; the slab plans give L = zone length + 2 × this × Ø, rounded up to 100 mm.",
    )
    pile_into_slab: float = _mm(
        "Pile head into the slab",
        100.0,
        ge=0,
        description="For the slab section at a pile: bottom bars are cranked over the pile head when it "
        "sits above them.",
    )
    concrete_cad_layer: str = Field("TRITON-CONCRETE", title="AutoCAD layer, concrete outline")
    concrete_revit_line_style: str = Field("TRITON-CONCRETE", title="Revit line style, concrete outline")
    zones_cad_layer: str = Field("TRITON-ZONES", title="AutoCAD layer, zones, frames and level marks")
    zones_revit_line_style: str = Field(
        "TRITON-ZONES", title="Revit line style, zones, frames and level marks"
    )
    text_cad_layer: str = Field("TRITON-TEXT", title="AutoCAD layer, text and dimensions")
    revit_text_type: str = Field(
        "", title="Revit text type", description="Empty: the project's default text type."
    )
    revit_dimension_type: str = Field(
        "", title="Revit dimension type", description="Empty: the project's default linear dimension type."
    )
    revit_view_prefix: str = Field("Triton", title="Revit drafting view names start with")
    revit_view_scale: int = Field(
        50,
        title="Revit drafting view scale",
        ge=1,
        description="1:this for a drawing with no scale of its own (Revit draws each drawing in a view at its"
        " own scale) and for the line patterns of the DXF's model layout.",
    )
    # Sheets (the PDF and the DXF's sheet layout): only drawn, never part of a design.
    sheet_size: Literal["A1", "A0"] = Field(
        "A1",
        title="Sheet size",
        description="A view too big for it goes on an A0 sheet, or on a longer one: views keep their scale.",
    )
    sheet_prefix: str = Field(
        "",
        title="Sheet numbers start with",
        description="{number}: the project number, {section}: the section's code (its name without the "
        "word Section: Section 01a gives 01A), e.g. {number}-0100D-FD-{section}-SC-. Empty: "
        "{number}-{section}-SC- (N25185-01A-SC-). Then 1xx pile layout, 2xx slab, 4xx piles, 5xx beams, as "
        "the office numbers them.",
    )
    design_stage: str = Field(
        "FINAL DESIGN", title="Design stage", description="In the stamp box, with the month and year."
    )
    sheet_notes: list[str] = Field(
        default_factory=lambda: list(SHEET_NOTES),
        title="General notes",
        description="One per line, numbered on every sheet under Notes.",
    )
    sheet_tides: bool = Field(
        True,
        title="Tidal levels on the sheets",
        description="The section's water levels (3D view settings; the Clashes tab checks the front beam "
        "against them too) as the tidal bar under the notes.",
    )


class ElementCosting(_Model):
    """How many of an element the berth needs, when not as in the design model."""

    spacing: float | None = _m(
        "Spacing along the berth", None, gt=0, description="Empty: as in the model (its length / count)."
    )
    count: int | None = Field(
        None, title="Number along the berth", ge=0, description="Overrides the spacing."
    )
    length: float | None = _m(
        "Length",
        None,
        gt=0,
        description="Pile or tube length, sheet pile length, or slab width across the quay. Empty: from "
        "the design.",
    )
    steel_element: str = Field("", title="Steel element price", description="A name from the price list.")
    intermediate_element: str = Field(
        "", title="Combi wall intermediate sheets", description="A name from the price list, e.g. AZ 26-700."
    )
    intermediate_length: float | None = _m("Intermediate sheet length", None, gt=0)


class OtherItem(_Model):
    """Something the berth needs besides the designed elements: fenders, bollards, crane rails, ..."""

    name: str = Field("", title="Item")
    unit: Literal["each", "m", "lump"] = Field(
        "each", title="Priced", description="each: per item at a spacing; m: per metre of berth; lump: once."
    )
    price: float | None = Field(None, title="Unit price", ge=0)
    spacing: float | None = _m(
        "Spacing along the berth",
        None,
        gt=0,
        description="For items priced each: one at each end and at this spacing.",
    )
    count: int | None = Field(None, title="Number", ge=0, description="Overrides the spacing.")
    runs: float = Field(
        1.0,
        title="Lines",
        gt=0,
        description="For items priced per metre: how many run along the berth (2 rails).",
    )
    length: float | None = _m(
        "Length",
        None,
        gt=0,
        description="For items priced per metre: the length of each line. Empty: the berth.",
    )


def _other_items() -> list[OtherItem]:
    # Spacings are common for a container berth, not from a drawing: change them to the project's.
    return [
        OtherItem(name="Fenders", unit="each", spacing=20.0),
        OtherItem(name="Bollards", unit="each", spacing=30.0),
        OtherItem(name="Crane rails", unit="m", runs=2.0),
        OtherItem(name="Ladders", unit="each", spacing=30.0),
        OtherItem(name="Storm pins", unit="each"),
        OtherItem(name="Crane stoppers", unit="each"),
        OtherItem(name="Crane tie-downs", unit="each"),
    ]


class SectionCosting(_Model):
    berth_length: float | None = _m(
        "Berth length of this section",
        None,
        gt=0,
        description="The real berth length (e.g. 500 m), never the model's. Needed for costing.",
    )
    model_length: float | None = _m(
        "Length of berth the model covers",
        None,
        gt=0,
        description="Empty: the front or rear beam's length, else the slab's extent along the berth.",
    )
    elements: dict[str, ElementCosting] = Field(default_factory=dict)
    items: list[OtherItem] = Field(
        default_factory=_other_items, title="Other items", description="Fenders, bollards, crane rails, ..."
    )


class LoadFactor(_Model):
    factor: float = Field(1.35, title="Multiplier", gt=0)
    sheets: list[str] = Field(
        default_factory=list,
        title="Sheets",
        description="Workbook sheets whose straining actions are multiplied. X, Y and Z are not changed.",
    )
    note: str = Field("", title="Note", description="e.g. Set B actions to design values")
    applied_at: str | None = Field(
        None, title="Applied", description="When this multiplier last changed (set by Triton)."
    )


class CageRow(_Model):
    """One row of bars of a cage set by the user."""

    count: int = Field(26, title="Bars", ge=1)
    diameter: int = Field(32, title="Bar", json_schema_extra={"unit": "mm"})


class UserCage(_Model):
    """A pile (or combi wall infill) cage set by the user instead of the one Triton chooses.

    ``row_bars`` sets every row from the outside in, each with its own bar count and size (e.g.
    26Ø32 + 26Ø25 + 13Ø20). Without it the cage is ``rows`` of ``count`` bars (a half row has half
    as many), the outer row ``diameter`` and the inner rows ``inner_diameter``.
    """

    rows: float = Field(1, title="Rows", ge=1, le=4)
    count: int = Field(26, title="Bars in the outer row", ge=6)
    diameter: int = Field(32, title="Outer row bar", json_schema_extra={"unit": "mm"})
    inner_diameter: int | None = Field(
        None,
        title="Inner rows bar",
        description="Empty: the outer row's bar.",
        json_schema_extra={"unit": "mm"},
    )
    row_bars: list[CageRow] | None = Field(
        None, title="Rows, outer row first", description="Each row with its own bar count and size."
    )
    over_limit_with_couplers: bool = Field(
        False,
        title="Proceed over the steel limit with couplers",
        description="Steel over the limit (4%) is accepted for this cage, spliced with couplers at its "
        "joint (EN 1992-1-1 9.5.2(3)), up to 8%. The zones below are designed as usual.",
    )

    @model_validator(mode="before")
    @classmethod
    def _from_rows(cls, data: Any) -> Any:
        # The summary fields follow the rows: a row with fewer bars than the outer row counts as that
        # fraction of a row (26 + 26 + 13 bars is 2.5 rows).
        rows = data.get("row_bars") if isinstance(data, dict) else None
        if not rows:
            return data
        rows = [r.model_dump() if isinstance(r, CageRow) else dict(r) for r in rows]
        try:
            n0 = int(rows[0]["count"])
            share = sum(min(1.0, int(r["count"]) / n0) for r in rows) if n0 > 0 else 1
        except (KeyError, TypeError, ValueError):
            return data  # the field checks say what is wrong
        return {
            **data,
            "count": n0,
            "diameter": rows[0]["diameter"],
            "inner_diameter": rows[1]["diameter"] if len(rows) > 1 else None,
            "rows": max(1.0, min(4.0, round(2 * share) / 2)),
        }

    @model_validator(mode="after")
    def _rows(self) -> UserCage:
        if self.row_bars:
            if len(self.row_bars) > 4:
                raise ValueError("At most 4 rows of bars.")
            return self
        if self.rows not in (1, 1.5, 2, 2.5, 3):
            raise ValueError("Rows: 1, 1.5, 2, 2.5 or 3.")
        if self.rows in (1.5, 2.5) and self.count % 2:
            raise ValueError("A half row sits behind every second bar: use an even number of bars.")
        return self

    def row_list(self) -> list[tuple[int, int]]:
        """(bars, bar size) of each row from the outside in."""
        if self.row_bars:
            return [(r.count, r.diameter) for r in self.row_bars]
        inner = self.inner_diameter or self.diameter
        full, half = int(self.rows), self.rows % 1 > 0
        out = [(self.count, self.diameter)] + [(self.count, inner)] * (full - 1)
        return out + [(self.count // 2, inner)] if half else out


class BeamFace(_Model):
    """Bars along one face of a beam set by the user."""

    count: int = Field(10, title="Bars per layer", ge=0)
    diameter: int = Field(25, title="Bar", json_schema_extra={"unit": "mm"})
    layers: int = Field(1, title="Layers", ge=1, le=4)
    extra: int = Field(
        0,
        title="Additional bars",
        ge=0,
        description="Bars of the same size behind the full layers, each over a first-layer bar "
        "(Triton uses half the first layer's count or 2 bars).",
    )


class BeamCage(_Model):
    """A beam's longitudinal bars set by the user instead of the ones Triton chooses."""

    top: BeamFace = Field(default_factory=BeamFace, title="Top")
    bottom: BeamFace = Field(default_factory=BeamFace, title="Bottom")
    side: BeamFace = Field(
        default_factory=lambda: BeamFace(count=4, diameter=20), title="Each side", description="One layer."
    )


class SlabStrips(_Model):
    """Stations and bars for a slab's column and field strips, set on the Design tab."""

    stations: list[float] | None = Field(
        None,
        title="Station boundaries",
        description="Distances (m) from the sea side. Empty: the slab's own stations.",
        json_schema_extra={"unit": "m"},
    )
    bars: dict[str, str] = Field(
        default_factory=dict,
        title="Bars set by the user",
        description="Additional bars per 'layer|from|to|strip', by label ('mesh only' for none).",
    )
    spacing: float | None = Field(
        None,
        title="Mesh spacing picked",
        description="The slab is designed with each mesh spacing in Design settings; this one drives the "
        "results, drawings, AdSec files and report. Empty: the lighter one.",
        json_schema_extra={"unit": "mm"},
    )
    lines: list[float] | None = Field(
        None,
        exclude=True,
        description="Only while checking moved piles (never saved): the lines of piles the column strips "
        "were designed on, so the bars stay where they are.",
    )


def _short_id() -> str:
    return uuid.uuid4().hex[:8]


class SheetMapping(_Model):
    """A workbook sheet assigned by hand, when its name does not follow '<Element>-<Combination>'."""

    element: str = Field(
        "", title="Element", description="As Triton names it: Pile(3), Deck, Front Beam, SPW, ..."
    )
    combination: str = Field("", title="Combination", description="e.g. PT-B-Apron or QP")
    ignore: bool = Field(False, title="Leave this sheet out")

    @model_validator(mode="after")
    def _known(self) -> SheetMapping:
        from .elements import element_spec

        if not self.ignore:
            if element_spec(self.element) is None:
                raise ValueError(
                    f"'{self.element}' is not an element Triton knows: use Pile(n), Combi Wall, SPW, D-Wall, "
                    "Deck, Front Beam, Rear Beam or Transverse Beam."
                )
            if not self.combination.strip():
                raise ValueError("Give the sheet's combination, e.g. PT-B-Apron or QP.")
        return self


DEFAULT_COMBINATIONS = [
    "QP",
    "PT-B-Apron",
    "PT-B-Yard",
    "PT-C-Apron",
    "PT-C-Yard",
    "Accidental-Apron",
    "Accidental-Yard",
    "Seismic 1",
    "Seismic 2",
    "Seismic 3",
    "Seismic 4",
]


class Alignment(_Model):
    """The quay's line in plan, for berths that are not one straight line (a corner)."""

    mode: Literal["auto", "straight", "manual"] = Field(
        "auto",
        title="Berth alignment",
        description="Automatic: the straight and inclined parts are found from the front beam's nodes. "
        "Straight: the whole section is one straight berth. By hand: the corner points below.",
    )
    points: list[list[float]] = Field(
        default_factory=list,
        title="Alignment points (X, Y)",
        description="By hand: the start, every corner and the end of the quay's line (the front beam's "
        "centre line), in plan, m. Each run between two points is a part.",
    )
    min_angle: float = Field(
        2.0,
        title="Least turn for a corner",
        gt=0,
        le=45,
        json_schema_extra={"unit": "°"},
        description="Parts that turn by less than this are designed as they are (straight).",
    )
    own_axes: list[int] = Field(
        default_factory=list,
        title="Parts with results in their own axes",
        description="Part numbers whose plate results Plaxis gives in the part's own axes (a plate drawn "
        "along the inclined part): they are turned in plan only. Others are in global X/Y and are "
        "transformed (M11, M22, M12 together, likewise N and Q).",
    )

    @field_validator("points")
    @classmethod
    def _points(cls, v: list[list[float]]) -> list[list[float]]:
        for q in v:
            if len(q) != 2:
                raise ValueError("Each alignment point is X, Y.")
        return v


class FurnitureAt(_Model):
    """A fender, bollard, ladder or other item at a chainage along the berth."""

    name: str = Field("", title="Item", description="e.g. Fender, Bollard, Ladder")
    chainage: float = _m("Chainage along the berth", 0.0, ge=0, description="From the start of the berth.")


class SectionJoints(_Model):
    """The berth the expansion joints are placed along (rules in Design settings)."""

    runs: list[float] = Field(
        default_factory=list,
        title="Straight runs of the berth",
        description="Length of each straight run between corners, in order, m. Empty: no joints are "
        "placed (the berth length on the Costing tab is for costing only).",
    )
    pile_spacing: float | None = _m(
        "Spacing of the pile rows along the berth",
        None,
        gt=0,
        description="Empty: from the piles in the workbook.",
    )
    first_row: float | None = _m(
        "First pile row from the start of each run",
        None,
        ge=0,
        description="Empty: half the pile row spacing.",
    )
    furniture: list[FurnitureAt] = Field(
        default_factory=list,
        title="Furniture positions",
        description="Empty: the items priced each on the Costing tab (fenders, bollards, ...), one at each "
        "end of the berth and evenly between at their spacing.",
    )
    fixed: list[float] = Field(
        default_factory=list,
        title="Joints set by hand",
        description="Chainages (m) that must be joints; Triton places the others round them.",
    )
    mode: Literal["auto", "manual"] = Field(
        "auto",
        title="Joints",
        description="Automatic: placed by the rules round any joints set by hand. By hand: only the joints "
        "set by hand.",
    )

    @field_validator("runs")
    @classmethod
    def _runs(cls, v: list[float]) -> list[float]:
        if any(x <= 0 for x in v):
            raise ValueError("Each run of the berth must be longer than 0 m.")
        return v


class WhatIf(_Model):
    """Bars taken out at one pile connection to see what it does (e.g. the contractor cannot place them).
    It never changes the design."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    group: str = Field(..., title="Pile and element", description="e.g. 'Pile(1)|Deck'")
    head: int = Field(0, title="Pile number in its element (from 0)", ge=0)
    bars: list[str] = Field(
        default_factory=list, title="Slab or beam bars taken out", description="Bar ids from the Clashes tab."
    )
    pile_bars: list[str] = Field(
        default_factory=list, title="Pile bars taken out", description="'row:bar' from the Clashes tab."
    )
    note: str = Field("", title="Note", description="e.g. why the bars cannot be placed")


class WeldSettings(_Model):
    """Pile bars welded to the steel tube of a combi wall king pile (the office's report, appendix 2)."""

    welded: bool = Field(True, title="Combi wall bars welded to the tube")
    filler_fu: float = Field(
        482.6,
        title="Filler metal tensile strength",
        gt=0,
        json_schema_extra={"unit": "MPa"},
        description="E70XX: 70 ksi = 482.6 MPa.",
    )
    leg: float = _mm("Fillet weld leg", 16.0, gt=0)
    beta_w: float = Field(
        0.9, title="Correlation factor βw", gt=0, description="EN 1993-1-8 Table 4.1; 0.9 for S355."
    )
    gamma_m2: float = Field(1.25, title="γM2", gt=0)


class ClashSettings(_Model):
    """How the Clashes tab finds clashes between the pile bars and the slab and beam bars."""

    rule: Literal["touch", "ec2"] = Field(
        "touch",
        title="A clash is",
        description="Touch: bars that would overlap (less than the fixing tolerance apart). "
        "EC2: bars closer than EN 1992-1-1 8.2(2) allows, max(Ø, dg + 5, 20 mm), even if they do not touch.",
    )
    fixing_tolerance: float = _mm("Fixing tolerance", 10.0, ge=0, le=50)
    water_margin: float = Field(
        0.5,
        title="Clear height above the highest water",
        ge=0,
        description="A front beam soffit or protrusion block less than this above the highest water level "
        "(MHWS) is flagged: waves and surge reach it.",
        json_schema_extra={"unit": "m"},
    )
    beam_bars: Literal["straight", "l"] = Field(
        "straight",
        title="Pile bars into a beam",
        description="Straight: they stop under the beam's top bars, as the office details them "
        "(drawing SC-401). L: they turn outwards under the top bars for the rest of their "
        "anchorage, as into a slab.",
    )
    plate_level: Literal["mid", "top"] = Field(
        "top",
        title="Plaxis plates are at the element's",
        description="Mid-depth (Plaxis) or top of concrete.",
    )
    top_levels: dict[str, float] = Field(
        default_factory=dict, title="Top of concrete by element (m)", description="Overrides the plate level."
    )
    mesh_start: dict[str, float] = Field(
        default_factory=dict,
        title="Slab mesh shifted by (mm)",
        description="By 'slab|X' (bars along X) or 'slab|Y': moves where the mesh starts from "
        "the slab's edge.",
    )
    weld: WeldSettings = Field(default_factory=WeldSettings, title="Bars welded to the tube")
    choices: dict[str, str] = Field(
        default_factory=dict, title="Solution chosen", description="By 'pile|element': the solution used."
    )
    whatifs: list[WhatIf] = Field(default_factory=list, title="Bars taken out (what if)")


class Displacement(_Model):
    """A displacement of the section as received from the geotechnical team, and its limit."""

    what: str = Field("", title="What", description="e.g. Front beam, horizontal; Crane rail, vertical.")
    value: float = _mm("Displacement", 0.0)
    limit: float | None = _mm("Limit", None, ge=0, description="Empty: no limit, shown only.")
    combination: str = Field("", title="Combination or phase")
    source: str = Field("", title="Source", description="e.g. Geotechnical email of 24 September.")

    @property
    def passed(self) -> bool | None:
        return None if self.limit is None else abs(self.value) <= self.limit + 1e-9


class DeflectionSettings(_Model):
    """How the Design tab estimates displacements from the straining actions (no Plaxis displacement
    run). Not a design input: it never makes the design out of date."""

    toe: Literal["tied", "fixed", "firm_soil"] = Field(
        "tied",
        title="Piles and walls",
        description="Tied at the deck: every pile and wall head under the deck moves the same (the deck is "
        "stiff in its own plane), by the mean head movement of the piles fixed at their toes; each wall "
        "is held at its toe (or firm soil level) and rotates about it to meet the deck. Fixed: each "
        "member on its own, no displacement and no rotation at the toe. Firm soil: each member on its "
        "own, no displacement at the toe or at the firm soil level.",
    )
    firm_soil_level: float | None = _m(
        "Firm soil level",
        None,
        description="Tied: the level each member rotates about (empty: the toe). Firm soil: the second "
        "level held. Empty: the combi wall's and sheet pile wall's own firm soil level; piles without "
        "one at the toe.",
    )
    stiffness: Literal["gross", "cracked"] = Field(
        "gross",
        title="Stiffness",
        description="Gross: uncracked E·I. Cracked: piles by EN 1992-1-1 7.4.3 (ζ between the uncracked "
        "and the fully cracked curvature, β 0.5), the combi wall infill at 0.6 Ecm·Ic (EN 1994-1-1 "
        "6.7.3.3). Steel does not crack; slabs and beams stay gross.",
    )
    long_term: bool = Field(
        False,
        title="Long term (creep)",
        description="Concrete at Ec,eff = Ecm / (1 + φ), φ the creep coefficient of Design settings.",
    )
    combination: str = Field(
        "",
        title="Combination",
        description="Empty: the QP combination where there is one, else each element's governing phase.",
    )
    baseline: str = Field(
        "",
        title="Movement from",
        description="Empty: the total movement since the start of the Plaxis model, construction included. "
        "A phase or combination (the end of construction): its moments are taken off first, so the "
        "estimate is the movement after it.",
    )

    @model_validator(mode="before")
    @classmethod
    def _tied_by_default(cls, data: Any) -> Any:
        # Saved before 'tied' existed (no baseline key): 'fixed' was only the default then.
        if isinstance(data, dict) and "baseline" not in data and data.get("toe") == "fixed":
            data = {**data, "toe": "tied"}
        return data


class ElementCheck(_Model):
    """The checker's word on one element's design."""

    status: Literal["designed", "comments", "checked", "approved"] = Field("designed", title="Status")
    by: str = Field("", title="By")
    comment: str = Field("", title="Comment")
    at: str | None = Field(None, title="When")
    design_run_at: str | None = Field(
        None, description="The design run it was given on: a later design makes it 'on an earlier design'."
    )


class WaterLevel(_Model):
    """A named water level drawn in the 3D views (HAT, MHWS, MSL, LAT...)."""

    name: str = Field("Water level", title="Name", min_length=1)
    level: float = _m("Level", 0.0)


# The project's tidal bar (Ahmed, 2026-09-25): its only water levels.
TIDES = [
    ("MHWS", 0.945),
    ("MHWN", 0.701),
    ("MSL", 0.380),
    ("MLWN", 0.213),
    ("MLWS", 0.091),
    ("LAT", 0.0),
]
_ASSUMED_WATER = [{"name": "Water level", "level": 0.0}]


class SiteView(_Model):
    """The site round the structure in the 3D views: seabed, water, soil, quay furniture and the STS
    crane. Only what is drawn: it never changes the design, so it is open while the model is locked."""

    seabed_level: float = _m(
        "Seabed level in front of the wall",
        -16.12,
        description="The dredged level at the quay face.",
    )
    water_levels: list[WaterLevel] = Field(
        default_factory=lambda: [WaterLevel(name=n, level=v) for n, v in TIDES],
        title="Water levels",
        description="Each drawn as its own see-through plane on the sea side, switched on and off in the 3D "
        "view. By default the project's tidal bar (MHWS to LAT).",
    )
    soil_level: float | None = _m(
        "Soil level behind the front wall",
        None,
        description="Empty: up to the underside of the deck.",
    )
    soil: Literal["hidden", "half", "full"] = Field(
        "half",
        title="Soil",
        description="Hidden, 50% see-through, or full (the parts of the piles and walls in the ground are "
        "then drawn faint).",
    )
    water: bool = Field(True, title="Show the water")
    water_hidden: list[str] = Field(
        default_factory=list, title="Water levels switched off", json_schema_extra=_HIDDEN
    )
    furniture: bool = Field(True, title="Show the fenders, bollards and crane rails")
    extrude: bool = Field(
        True,
        title="Extrude the elements",
        description="Draw piles, walls, slabs and beams with their real diameter, thickness and depth; "
        "off: as the Plaxis plates and lines.",
    )
    crane: bool = Field(
        True,
        title="Show the STS crane",
        description="Drawn only where the section has STS cranes (its furniture settings); this only "
        "hides it.",
    )
    existing: Literal["show", "see_through", "hidden"] = Field(
        "see_through",
        title="Existing structure",
        description="Drawn solid, see-through or not at all, where the section has an existing structure "
        "(Construction sequence tab).",
    )

    @model_validator(mode="before")
    @classmethod
    def _one_water_level(cls, data: Any) -> Any:
        """Saved with one water level (the first version): it becomes the list, and the assumed 0.0 m
        the tidal bar. The seabed's first assumed default (-16.0) becomes this project's dredge level,
        -16.12 m."""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if "water_level" in data:
            level = data.pop("water_level")
            data.setdefault("water_levels", [{"name": "Water level", "level": level}])
        if data.get("water_levels") == _ASSUMED_WATER:
            # The level assumed before the tidal bar came: the tidal bar's levels.
            data.pop("water_levels")
        if data.get("seabed_level") == -16.0:
            data["seabed_level"] = -16.12
        return data


_COMBI_ONLY = {"show_when": {"system": ["combi_wall"]}}
_GRAVITY_ONLY = {"show_when": {"system": ["gravity_wall"]}}


class ExistingStructure(_Model):
    """The quay already on site where the new one is built: drawn in the 3D views and the construction
    sequence and checked against the new piles and walls. Never a design input."""

    use: bool = Field(False, title="This section has an existing structure")
    system: Literal["combi_wall", "gravity_wall"] = Field(
        "combi_wall",
        title="Existing system",
        description="Combi wall with tie rods to piles inside, or gravity block wall with quarry run behind.",
    )
    edge: float | None = _m(
        "Existing edge (sea face of its capping beam), inland of the new quay face",
        None,
        description="Empty: at the land-side edge of the new steel pipes, so the existing capping "
        "beam is the "
        "working platform for the new combi wall.",
    )
    cope_level: float | None = _m("Existing cope level", None, description="Empty: the new cope.")
    dredge_level: float = _m(
        "Existing dredge level",
        -14.0,
        description="The seabed until the new berth is dredged (last step of the sequence).",
    )
    capping_width: float = _m("Existing capping beam width", 2.0, gt=0)
    capping_depth: float = _m("Existing capping beam depth", 1.5, gt=0)
    wall_diameter: float = Field(
        1220.0, title="Existing king pile diameter", gt=0, json_schema_extra={"unit": "mm", **_COMBI_ONLY}
    )
    wall_toe: float = _m("Existing combi wall toe", -26.0, extra=_COMBI_ONLY)
    tie_rods: bool = Field(True, title="Tie rods", json_schema_extra=_COMBI_ONLY)
    tie_rod_length: float = _m("Tie rod length", 36.0, gt=0, extra=_COMBI_ONLY)
    tie_rod_spacing: float = _m("Tie rods every", 1.4, gt=0, extra=_COMBI_ONLY)
    tie_rod_diameter: float = Field(
        75.0, title="Tie rod diameter", gt=0, json_schema_extra={"unit": "mm", **_COMBI_ONLY}
    )
    tie_rod_level: float | None = _m(
        "Tie rod level", None, extra=_COMBI_ONLY, description="Empty: the existing cope less 0.5 m."
    )
    tie_rod_fy: float = Field(
        355.0, title="Tie rod yield strength", gt=0, json_schema_extra={"unit": "MPa", **_COMBI_ONLY}
    )
    tie_rod_share: float = Field(
        0.5,
        title="Share of the tie rods' stiffness that holds the new wall",
        gt=0,
        le=1,
        json_schema_extra=_COMBI_ONLY,
        description="Slack, the anchor piles moving and the connection through the new front beam: an "
        "assumed half by default.",
    )
    piles: bool = Field(True, title="Existing piles (slab on piles)", json_schema_extra=_COMBI_ONLY)
    pile_diameter: float = Field(
        600.0, title="Existing pile diameter", gt=0, json_schema_extra={"unit": "mm", **_COMBI_ONLY}
    )
    pile_toe: float = _m("Existing pile toe", -25.0, extra=_COMBI_ONLY)
    pile_spacing: float = _m("Existing piles along a row, every", 6.0, gt=0, extra=_COMBI_ONLY)
    row_spacing: float = _m("Existing pile rows, every", 4.2, gt=0, extra=_COMBI_ONLY)
    pile_offset: float = _m(
        "First existing pile along the berth, from the model's start",
        3.0,
        extra=_COMBI_ONLY,
    )
    first_row: float = _m(
        "First existing pile row, inland of the existing edge", 5.0, ge=0, extra=_COMBI_ONLY
    )
    rows: int = Field(3, title="Existing pile rows under the slab", ge=0, json_schema_extra=_COMBI_ONLY)
    anchor_row: bool = Field(
        True,
        title="Anchor pile row at the tie rods' end",
        json_schema_extra=_COMBI_ONLY,
        description="The row the tie rods are anchored to, the tie rod length from the existing wall.",
    )
    slab_thickness: float = Field(
        500.0, title="Existing slab thickness", gt=0, json_schema_extra={"unit": "mm", **_COMBI_ONLY}
    )
    block_base_width: float = _m("Block wall width at its base", 10.0, gt=0, extra=_GRAVITY_ONLY)
    block_top_width: float = _m("Block wall width at its top", 3.0, gt=0, extra=_GRAVITY_ONLY)
    block_founding: float = _m("Block wall founding level", -15.5, extra=_GRAVITY_ONLY)
    quarry_slope: float = Field(
        1.0,
        title="Quarry run slope behind the blocks (horizontal per 1 vertical)",
        gt=0,
        json_schema_extra=_GRAVITY_ONLY,
    )
    warehouse: bool = Field(True, title="Warehouses behind the quay")
    warehouse_distance: float = _m("Warehouses from the existing edge", 21.0, ge=0)
    warehouse_depth: float = _m("Warehouse depth across the quay", 40.0, gt=0)
    warehouse_height: float = _m("Warehouse height", 12.0, gt=0)
    clearance: float = _m(
        "Clear gap kept from existing piles and tie rods",
        0.3,
        ge=0,
        description="New piles closer than this (face to face) are reported as clashes.",
    )
    warehouse_clearance: float = _m(
        "Working room kept from the warehouses",
        5.0,
        ge=0,
        description="New elements closer than this to a warehouse are flagged for the piling rig.",
    )

    @model_validator(mode="before")
    @classmethod
    def _first_version(cls, data: Any) -> Any:
        """Saved by the first version (rows back from the anchor, assumed Ø800 piles): Ahmed's values
        (2026-09-25) replace the assumed ones."""
        if isinstance(data, dict) and "last_row" in data:
            data = {k: v for k, v in data.items() if k != "last_row"}
            if data.get("pile_diameter") == 800.0:
                data.pop("pile_diameter")
        return data


SEQUENCE_WORKS = (
    "steel_pipes",
    "combi_cages",
    "combi_infill",
    "sheet_piles",
    "diaphragm_wall",
    "demolition",
    "pile_cages",
    "pile_concrete",
    "pile_heads",
    "front_beam",
    "rear_beam",
    "transverse_beam",
    "slab",
    "approach_slab",
    "crane_rail",
    "tie_downs",
    "stow_pins",
    "crane_stoppers",
    "fenders",
    "bollards",
    "sts_crane",
    "furniture",
    "dredging",
)


class SequenceStep(_Model):
    """One step of the construction sequence."""

    work: Literal[SEQUENCE_WORKS] = Field("pile_cages", title="Work")  # type: ignore[valid-type]
    name: str = Field("", title="Name", description="Empty: the work's own name.")
    with_previous: bool = Field(False, title="At the same time as the step before")


class ConstructionSequence(_Model):
    steps: list[SequenceStep] = Field(
        default_factory=list,
        title="Steps",
        description="Empty: the default order (pipes, cages, infill, sheet piles, demolition, piles, beams, "
        "slabs, the furniture item by item ending with the STS crane, dredging).",
    )
    cast_above: float = _m(
        "Piles cast above their cut-off level by", 1.0, ge=0, description="Broken down in their own step."
    )


class SectionLocation(_Model):
    """Where a section is on the map: at one of the project's sites, optionally with its own pin."""

    site: str = Field("", title="Site", description="The id of one of the project's sites; empty: none.")
    lat: float | None = Field(None, title="Latitude", ge=-90, le=90)
    lon: float | None = Field(None, title="Longitude", ge=-180, le=180)


class Section(_Model):
    """One part of the structure with its own Plaxis workbook, e.g. Section 01a."""

    id: str = Field(default_factory=_short_id)
    name: str = Field("Section 1", title="Section name", min_length=1, description="e.g. Section 01a")
    locked: bool = Field(
        False,
        title="Locked",
        description="Set when this section is designed: its inputs cannot change until it is unlocked to "
        "edit. Other sections stay open (Ahmed, 2026-09-26).",
        json_schema_extra=_HIDDEN,
    )
    x_min: float | None = _m(
        "Working zone: X from",
        None,
        description="Older sections only: results outside the working zone are not used. Replaced by the "
        "edges left out along the berth and across the quay.",
    )
    x_max: float | None = _m("Working zone: X to", None)
    y_min: float | None = _m("Working zone: Y from", None)
    y_max: float | None = _m("Working zone: Y to", None)
    peaks: Literal["raw", "average"] = Field(
        "raw",
        title="Isolated peaks",
        description="Raw: use the values as they are. Average: replace a peak by the mean of the nodes "
        "above and below it.",
    )
    end_trim: float = _m(
        "Leave out along the berth, at each end",
        2.0,
        ge=0,
        description="Results this close to each end of every element along the berth are not used (the FE "
        "edges; the office leaves out 2 m at each end). Along a corner or an inclined deck it is measured "
        "along the berth's line, so only the berth's two outer ends are cut, never the corner. Piles are not "
        "cut. 0: every result is used.",
    )
    side_trim: float = _m(
        "Leave out across the quay, at each side",
        0.0,
        ge=0,
        description="Results this close to each side of every element across the quay (sea side and land "
        "side) are not used. 0 (the default): none are left out.",
    )
    drawings_raise: float | None = _m(
        "Drawings raised by",
        None,
        ge=0,
        le=5,
        description="The structure as issued sits this much above the Plaxis model (raised after the "
        "analysis). The design stays in model levels; the drawings add this to the deck, the beams and the "
        "tops of piles, king piles, sheet piles and diaphragm walls. Toes, tide levels, the seabed and "
        "corrosion zones stay where they are, so piles are drawn longer at the top. Empty: drawn at model "
        "levels.",
    )
    peak_ratio: float = Field(
        1.5,
        title="A peak is a moment above both neighbours by",
        gt=1,
        le=10,
        json_schema_extra={"unit": "×"},
    )
    excluded_peaks: list[str] = Field(
        default_factory=list, title="Peaks left out", description="element|combination|node"
    )
    elements: dict[str, ElementInput] = Field(default_factory=dict, title="Elements")
    load_factors: list[LoadFactor] = Field(default_factory=list, title="Load multipliers")
    sheet_map: dict[str, SheetMapping] = Field(
        default_factory=dict, title="Sheet mapping", description="Sheets assigned by hand, by sheet name."
    )
    costing: SectionCosting = Field(default_factory=SectionCosting, title="Costing")
    alignment: Alignment = Field(default_factory=Alignment, title="Berth alignment")
    furniture: SectionFurniture = Field(
        default_factory=SectionFurniture,
        title="Quay furniture on this berth",
        description="The items are the project's (Furniture tab); this is only where this berth differs.",
    )
    joints: SectionJoints = Field(default_factory=SectionJoints, title="Expansion joints")
    site: SiteView = Field(
        default_factory=SiteView,
        title="Site in the 3D views",
        description="Seabed, water, soil, furniture and crane as drawn in 3D; never a design input.",
    )
    existing: ExistingStructure = Field(
        default_factory=ExistingStructure,
        title="Existing structure",
        description="The quay already on site: drawn, sequenced and checked for clashes; never a "
        "design input.",
    )
    sequence: ConstructionSequence = Field(
        default_factory=ConstructionSequence,
        title="Construction sequence",
        description="The order the works are built in; never a design input.",
    )
    user_cages: dict[str, UserCage] = Field(
        default_factory=dict,
        title="Cages set by the user",
        description="Pile or combi wall infill cages set on the Design tab, by element; Check designs "
        "the element with its cage.",
    )
    beam_cages: dict[str, BeamCage] = Field(
        default_factory=dict,
        title="Beam bars set by the user",
        description="By beam: top, bottom and side bars set on the Design tab; Check designs the beam with "
        "them.",
    )
    slab_strips: dict[str, SlabStrips] = Field(
        default_factory=dict,
        title="Slab stations and bars set by the user",
        description="By slab: stations and additional bars set on the Design tab; Re-check designs the "
        "slab with them.",
    )
    drawn: dict[str, DrawnElement] = Field(
        default_factory=dict,
        title="Reinforcement as drawn",
        description="By element (or a corner berth's part): the bars and links of an issued drawing, "
        "checked exactly as they are. Triton designs nothing for an element while its entry is in use.",
    )
    displacements: list[Displacement] = Field(
        default_factory=list,
        title="Displacements",
        description="Values received from the geotechnical team (not read from the workbook), each with its "
        "limit; checked as typed, so they are open while the model is locked.",
    )
    deflection: DeflectionSettings = Field(
        default_factory=DeflectionSettings,
        title="Estimated displacements",
        description="How displacements are estimated from the straining actions on the Design tab; not a "
        "design input, so it is open while the model is locked.",
    )
    checks: dict[str, ElementCheck] = Field(
        default_factory=dict,
        title="Checking",
        description="By element: designed, returned with comments, checked or approved, by whom and when.",
    )
    clashes: ClashSettings = Field(
        default_factory=ClashSettings,
        title="Reinforcement clashes",
        description="Clashes tab settings, solutions chosen and bars taken out. It never changes the design.",
    )
    combinations: list[str] = Field(
        default_factory=lambda: list(DEFAULT_COMBINATIONS),
        title="Load combinations",
        description="The combinations this section's workbook should have. An upload is checked against "
        "them first, and sheets are mapped only to them.",
    )
    review: dict[str, Literal["accept", "reject"]] = Field(
        default_factory=dict,
        title="Reviewed warnings",
        description="The user's decision on each workbook warning, by its id.",
    )
    combination_map: dict[str, str] = Field(
        default_factory=dict,
        title="Workbook combinations read as",
        description="A combination as spelled in the workbook, and the defined one it is (empty: left out).",
    )
    location: SectionLocation = Field(
        default_factory=SectionLocation,
        title="Location",
        description="The site this section is at and its own pin on the map; never a design input.",
        json_schema_extra=_HIDDEN,
    )

    @field_validator("combinations")
    @classmethod
    def _combinations(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for c in (x.strip() for x in v):
            if c and c.lower() not in {o.lower() for o in out}:
                out.append(c)
        return out

    @model_validator(mode="after")
    def _zone(self) -> Section:
        for lo, hi, axis in ((self.x_min, self.x_max, "X"), (self.y_min, self.y_max, "Y")):
            if lo is not None and hi is not None and lo >= hi:
                raise ValueError(f"Working zone: {axis} from must be less than {axis} to.")
        return self

    def in_zone(self, x: Any, y: Any) -> Any:
        """Boolean mask (or bool) of points inside the working zone."""
        ok = True
        for v, lo, hi in ((x, self.x_min, self.x_max), (y, self.y_min, self.y_max)):
            if lo is not None:
                ok = ok & (v >= lo - 1e-9)
            if hi is not None:
                ok = ok & (v <= hi + 1e-9)
        return ok

    @property
    def has_zone(self) -> bool:
        return any(v is not None for v in (self.x_min, self.x_max, self.y_min, self.y_max))

    @model_validator(mode="before")
    @classmethod
    def _drop_slab_soffit(cls, data: Any) -> Any:
        """Sections saved with a shared slab soffit level: it becomes the top level of their piles."""
        if not isinstance(data, dict) or "slab_soffit_level" not in data:
            return data
        data = dict(data)
        soffit = data.pop("slab_soffit_level")
        if soffit is not None:
            elements = {}
            for name, el in (data.get("elements") or {}).items():
                if isinstance(el, dict) and el.get("kind") == "pile" and el.get("head_level") is None:
                    el = {**el, "head_level": soffit}
                elements[name] = el
            data["elements"] = elements
        return data

    @field_validator("id")
    @classmethod
    def _safe_id(cls, v: str) -> str:
        if not re.fullmatch(r"[a-f0-9]{6,32}", v):
            raise ValueError("Invalid section id.")
        return v

    @field_validator("elements")
    @classmethod
    def _names_match_kinds(cls, v: dict[str, ElementInput]) -> dict[str, ElementInput]:
        for name, element in v.items():
            parsed = parse_sheet_name(f"{name}-X")
            if parsed is None:
                raise ValueError(f"'{name}' is not a known element name (e.g. Pile(1), Deck, Combi Wall).")
            if parsed.spec.type.value != element.kind:
                raise ValueError(f"'{name}' is a {parsed.spec.type.value}, not a {element.kind}.")
        return v

    @field_validator("load_factors")
    @classmethod
    def _each_sheet_once(cls, v: list[LoadFactor]) -> list[LoadFactor]:
        seen: set[str] = set()
        for rule in v:
            twice = seen & set(rule.sheets)
            if twice:
                raise ValueError(f"Sheet(s) in more than one multiplier: {', '.join(sorted(twice))}.")
            seen |= set(rule.sheets)
        return v

    def factor_for(self, sheet: str) -> float:
        return next((r.factor for r in self.load_factors if sheet in r.sheets), 1.0)

    def add_elements(self, names: list[str]) -> list[str]:
        """Add default inputs for workbook elements not yet in the section."""
        added = []
        elements = dict(self.elements)
        for name in names:
            if name in elements:
                continue
            element = default_element(name)
            if element is not None:
                elements[name] = element
                added.append(name)
        self.elements = elements
        return added


class Ledge(_Model):
    """The ledge (nib) on the rear beam that the approach slab rests on, across the expansion joint."""

    projection: float = _mm("Projection from the rear beam face", 400.0, gt=0)
    depth: float = _mm("Depth at the beam face", 600.0, gt=0)
    top_below_beam_top: float | None = _mm(
        "Ledge top below the rear beam top",
        None,
        ge=0,
        description="Empty: the approach slab thickness plus the bearing thickness, so the slab's top "
        "is level with the beam's.",
    )
    bearing_width: float = _mm(
        "Bearing strip width",
        200.0,
        gt=0,
        description="Elastomeric strip under the slab end, across the ledge.",
    )
    bearing_thickness: float = _mm("Bearing strip thickness", 20.0, ge=0)
    edge_distance: float = _mm("Bearing strip to the ledge tip", 50.0, ge=0)
    cover: float | None = _mm("Cover", None, gt=0, description="Empty: the project's beam cover.")
    horizontal_ratio: float = Field(
        0.2,
        title="Horizontal force H / vertical load F",
        ge=0,
        le=1,
        description="EN 1992-1-1 J.3: at least 0.2 F for restraint and bearing friction.",
    )
    crack_width_limit: float = _mm("Crack width limit wk (QP)", 0.2, gt=0, le=0.5)


class ApproachSlabInput(_Model):
    """The approach slab between the quay and the existing slab on grade.

    One for the whole project (typical); each section designs it with its own rear beam. Plaxis does
    not model it, so its size and loads are entered here.
    """

    length: float = _m(
        "Length (rear beam to the slab on grade)",
        6.0,
        gt=0,
        description="From the bearing line on the ledge to the far end, which rests on the existing slab on "
        "grade or the ground.",
    )
    thickness: float = _mm("Thickness", 400.0, gt=0)
    concrete: ConcreteGrade | None = Field(None, title="Concrete grade", description=_PROJECT_GRADE)
    cover_top: float | None = _mm(
        "Cover, top", None, gt=0, description="Empty: the project's slab top cover."
    )
    cover_bottom: float = _mm("Cover, bottom (against the ground)", 75.0, gt=0)
    joint_width: float = _mm("Expansion joint at the rear beam", 25.0, ge=0)
    unsupported_length: float | None = _m(
        "Length with no ground support",
        None,
        ge=0,
        description="From the ledge, where the fill may settle away from the slab. Empty: the whole "
        "length, so "
        "the slab spans from the ledge to its far end. Beyond it the slab rests on the ground (springs).",
    )
    subgrade_modulus: float = Field(
        20000.0,
        title="Modulus of subgrade reaction",
        gt=0,
        description="Where the slab rests on the ground.",
        json_schema_extra={"unit": "kN/m³"},
    )
    unit_weight: float = Field(
        25.0, title="Reinforced concrete weight", gt=0, json_schema_extra={"unit": "kN/m³"}
    )
    surfacing: float = Field(
        2.0, title="Surfacing and finishes", ge=0, description="Permanent.", json_schema_extra={"unit": "kPa"}
    )
    surcharge: float = Field(
        35.0, title="Surcharge", ge=0, description="The office's 3.5 t/m².", json_schema_extra={"unit": "kPa"}
    )
    wheel_load: float = Field(
        150.0,
        title="Wheel or outrigger load",
        ge=0,
        description="Characteristic, dynamic factor included; 150 kN is a wheel of the EN 1991-2 tandem "
        "(300 kN axle). 0: none.",
        json_schema_extra={"unit": "kN"},
    )
    wheel_contact: float = _mm("Wheel contact width", 400.0, gt=0)
    gamma_g: float = Field(1.35, title="γG permanent", ge=1)
    gamma_q: float = Field(1.5, title="γQ variable (surcharge and wheel)", ge=1)
    psi2: float = Field(
        0.6,
        title="ψ2 of the surcharge (QP)",
        ge=0,
        le=1,
        description="The wheel is traffic: ψ2 = 0 in the QP combination.",
    )
    crack_width_limit: float = _mm("Crack width limit wk (QP), top face", 0.2, gt=0, le=0.5)
    crack_width_limit_bottom: float = _mm("Crack width limit wk (QP), bottom face", 0.2, gt=0, le=0.5)
    ledge: Ledge = Field(default_factory=Ledge, title="Ledge on the rear beam")


class Project(_Model):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)
    info: ProjectInfo = Field(default_factory=ProjectInfo, title="Project")
    design: DesignSettings = Field(default_factory=DesignSettings, title="Design settings")
    prices: Prices = Field(default_factory=Prices, title="Prices")
    drawings: DrawingSettings = Field(default_factory=DrawingSettings, title="Drawings (AutoCAD and Revit)")
    furniture: QuayFurniture = Field(
        default_factory=QuayFurniture,
        title="Quay furniture",
        description="Fenders, bollards, ladders, storm pins, crane rails and stoppers, tie rods: the same "
        "on every section's berth.",
    )
    sections: list[Section] = Field(default_factory=lambda: [Section()], title="Sections", min_length=1)
    approach: ApproachSlabInput | None = Field(
        None,
        title="Approach slab and rear beam ledge",
        description="One for the whole project; each section designs it with its own rear beam, and adds the "
        "ledge's load and torsion to that beam. Empty: no approach slab.",
    )
    locked: bool = Field(
        False,
        title="Locked",
        description="Set while any section is locked (each section has its own lock): the shared settings "
        "cannot change until every designed section is unlocked to edit.",
    )

    @model_validator(mode="before")
    @classmethod
    def _one_section_projects(cls, data):
        """Projects saved before sections existed keep their elements as their first section."""
        if (
            isinstance(data, dict)
            and "sections" not in data
            and ("elements" in data or "load_factors" in data)
        ):
            data = dict(data)
            info = dict(data.get("info") or {})
            name = info.pop("section", "") or "Section 1"
            data["info"] = info
            data["sections"] = [
                {
                    "name": name,
                    "elements": data.pop("elements", {}),
                    "load_factors": data.pop("load_factors", []),
                }
            ]
        elif isinstance(data, dict) and isinstance(data.get("info"), dict) and "section" in data["info"]:
            data = dict(data)
            data["info"] = {k: v for k, v in data["info"].items() if k != "section"}
        if isinstance(data, dict) and "revisions" in data:  # issued revisions were dropped
            data = {k: v for k, v in data.items() if k != "revisions"}
        fur = data.get("furniture") if isinstance(data, dict) else None
        off = [
            k for k in ("protrusion", "sts_crane") if isinstance(fur, dict) and k in fur and fur[k] is None
        ]
        if off and isinstance(data.get("sections"), list):
            # The protrusion and STS crane ticks were the project's: unticked there, unticked on every
            # section.
            data = dict(data)
            data["sections"] = [
                {**sec, "furniture": {**(sec.get("furniture") or {}), **{k: False for k in off}}}
                if isinstance(sec, dict)
                else sec
                for sec in data["sections"]
            ]
        return data

    @field_validator("id")
    @classmethod
    def _safe_id(cls, v: str) -> str:
        if not re.fullmatch(r"[a-f0-9]{6,32}", v):
            raise ValueError("Invalid project id.")
        return v

    @field_validator("sections")
    @classmethod
    def _unique_sections(cls, v: list[Section]) -> list[Section]:
        ids = [s.id for s in v]
        names = [s.name.strip().lower() for s in v]
        if len(set(ids)) != len(ids):
            raise ValueError("Two sections have the same id.")
        if len(set(names)) != len(names):
            raise ValueError("Two sections have the same name.")
        return v

    def section(self, section_id: str) -> Section:
        for s in self.sections:
            if s.id == section_id:
                return s
        raise KeyError(section_id)
