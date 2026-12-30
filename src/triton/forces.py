"""Prepare imported Plaxis forces for design.

Design uses the phase value of each action (N, Q, M), not the Plaxis min/max
envelope columns.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .elements import ElementSpec

AXIAL = ("N", "N_1", "N_2")
# Columns that locate a result rather than being one: never multiplied.
LOCATION_COLUMNS = frozenset({"plaxis_label", "Node", "local_number", "X", "Y", "Z"})


def scale_forces(frame: pd.DataFrame, factor) -> pd.DataFrame:
    """Multiply every straining action (phase, min and max) by ``factor``, one number or one per row;
    X, Y, Z are kept."""
    out = frame.copy()
    cols = [c for c in out.columns if c not in LOCATION_COLUMNS and pd.api.types.is_numeric_dtype(out[c])]
    if np.ndim(factor):
        out[cols] = out[cols].mul(np.asarray(factor, dtype=float), axis=0)
    else:
        out[cols] = out[cols] * factor
    return out


def phase_values(frame: pd.DataFrame, actions: list[str]) -> pd.DataFrame:
    """Node, coordinates and phase-value actions only; min/max columns dropped."""
    keep = [c for c in ("Node", "X", "Y", "Z", *actions) if c in frame.columns]
    return frame[keep].copy()


def to_concrete_sign(frame: pd.DataFrame) -> pd.DataFrame:
    """Flip axial forces for concrete design.

    AdSec's sign convention for compression and tension is the opposite of
    Plaxis, so the team multiplies N by -1 for concrete elements.
    """
    out = frame.copy()
    for col in AXIAL:
        if col in out.columns:
            out[col] = -out[col]
    return out


def design_forces(frame: pd.DataFrame, spec: ElementSpec, actions: list[str]) -> pd.DataFrame:
    out = phase_values(frame, actions)
    return to_concrete_sign(out) if spec.concrete else out


_NOT_ACTIONS = {"Node", "X", "Y", "Z", "excel_row", "local_number"}


def up_to_top_level(frame: pd.DataFrame, level: float | None, above: float = 0.0) -> pd.DataFrame:
    """The results of piles or king piles up to ``above`` (m) over their top level.

    Plaxis gives results only at its own points, which can be more than a metre apart at the head. A pile
    with no point between the top level and ``above`` over it gets one at the top level, on the straight
    line between its nearest points below and above. Nothing is extended past the results.
    """
    if level is None or frame.empty:
        return frame
    kept = frame[frame["Z"] <= level + above + 1e-9]
    if "X" not in frame.columns or "Y" not in frame.columns:
        return kept
    actions = [c for c in frame.select_dtypes("number").columns if c not in _NOT_ACTIONS]
    added = []
    for _, pile in frame.groupby([frame["X"].round(2), frame["Y"].round(2)], sort=False):
        z = pile["Z"]
        under, over = pile[z < level - 1e-6], pile[z > level + above + 1e-9]
        if len(under) + len(over) < len(pile) or under.empty or over.empty:
            continue  # a point at the top level already, or none to one side
        low = under[under["Z"] >= under["Z"].max() - 1e-6]
        high = over[over["Z"] <= over["Z"].min() + 1e-6]
        z0, z1 = float(low["Z"].iloc[0]), float(high["Z"].iloc[0])
        t = (level - z0) / (z1 - z0)
        row = low.iloc[0].to_dict() | {"Z": level}
        a, b = low[actions].mean(), high[actions].mean()
        row |= {c: float(a[c] + t * (b[c] - a[c])) for c in actions}
        added.append(row)
    if not added:
        return kept
    return pd.concat([kept, pd.DataFrame(added, columns=frame.columns)], ignore_index=True)


@dataclass(frozen=True)
class CombiSection:
    """Concrete-filled steel tube of the combi wall. Lengths in m, moduli in kPa."""

    outer_diameter: float
    wall_thickness: float
    corrosion_loss: float  # loss of wall thickness from the outside over the design life
    e_steel: float = 210e6
    e_concrete: float = 33e6
    concrete_bottom_level: float = -25.0  # concrete fill stops here; steel only below

    def __post_init__(self) -> None:
        if self.wall_thickness <= 0 or self.outer_diameter <= 2 * self.wall_thickness:
            raise ValueError("Wall thickness must be positive and smaller than the radius.")
        if self.corrosion_loss < 0:
            raise ValueError("Corrosion loss cannot be negative.")

    @property
    def inner_diameter(self) -> float:
        return self.outer_diameter - 2 * self.wall_thickness

    @property
    def i_steel(self) -> float:
        # Corrosion through the whole wall leaves no steel: it carries nothing.
        if self.corrosion_loss >= self.wall_thickness:
            return 0.0
        d_out = self.outer_diameter - 2 * self.corrosion_loss
        return math.pi / 64 * (d_out**4 - self.inner_diameter**4)

    @property
    def i_concrete(self) -> float:
        return math.pi / 64 * self.inner_diameter**4

    @property
    def steel_share(self) -> float:
        """Share of the actions carried by the steel tube where it is concrete filled."""
        es_is = self.e_steel * self.i_steel
        ec_ic = self.e_concrete * self.i_concrete
        return es_is / (es_is + ec_ic)


def split_combi_wall(
    frame: pd.DataFrame, section: CombiSection, actions: list[str]
) -> dict[str, pd.DataFrame]:
    """Split combi wall forces into the steel tube and the concrete core.

    Above ``concrete_bottom_level`` the actions are shared between steel and
    concrete in proportion to their flexural stiffness (E x I, with the
    corroded steel section). The axial force uses the same ratio as the
    moments and shears. Below it the steel carries everything. The concrete
    part gets the concrete sign convention for N.
    """
    base = phase_values(frame, actions)
    filled = base["Z"] >= section.concrete_bottom_level
    share = section.steel_share

    steel = base.copy()
    steel.loc[filled, actions] = base.loc[filled, actions] * share
    steel["zone"] = filled.map({True: "composite", False: "steel_only"})

    concrete = base.loc[filled].copy()
    concrete[actions] = concrete[actions] * (1 - share)
    concrete = to_concrete_sign(concrete)
    return {"steel": steel.reset_index(drop=True), "concrete": concrete.reset_index(drop=True)}
