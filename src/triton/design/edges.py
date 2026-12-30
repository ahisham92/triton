"""Piles and walls that stand outside the model's deck and beams are left out of the design.

A Plaxis export can stop the deck and beam plates short of the piles (the Tincan corner's plates end at
X -15 while its rear piles run on to X -28). Results there belong to no part of the structure that is
designed, so they must not govern anything (Ahmed, 2026-12-30: "we just exclude things that are out of
edges"). A pile is outside when its head is more than ``OUTSIDE_M`` from every deck and beam node in plan;
a wall result likewise. Piles under the deck, even at its edge or inside the end trim, keep every result.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from ..elements import ElementType
from ..importer import SheetData

OUTSIDE_M = 2.0  # a pile head this far in plan from every deck or beam node is outside the structure
SUPERSTRUCTURE = {
    ElementType.SLAB,
    ElementType.FRONT_BEAM,
    ElementType.REAR_BEAM,
    ElementType.TRANSVERSE_BEAM,
    ElementType.PORTAL_FRAME,
}
PILE_LIKE = {ElementType.PILE, ElementType.COMBI_WALL}
WALLS = {ElementType.SHEET_PILE_WALL, ElementType.DIAPHRAGM_WALL}


def _nearest(nodes: np.ndarray, q: np.ndarray) -> np.ndarray:
    """Plan distance from each point of ``q`` to the nearest of ``nodes``."""
    out = np.empty(len(q))
    for i in range(0, len(q), 256):
        d = q[i : i + 256, None, :] - nodes[None, :, :]
        out[i : i + 256] = np.sqrt((d**2).sum(axis=2).min(axis=1))
    return out


def _type(sheets: dict[str, SheetData]) -> ElementType | None:
    for sh in sheets.values():
        if sh.parsed is not None:
            return sh.parsed.spec.type
    return None


def leave_out_outside(
    elements: dict[str, dict[str, SheetData]], tol: float = OUTSIDE_M
) -> tuple[dict[str, dict[str, SheetData]], dict[str, Any] | None]:
    """The results with the piles (whole pile lines) and wall results outside the deck and beams left
    out, and what was left out: {element: {"piles": [[x, y], ...]} or {"rows": n}}. Nothing is left out
    when the workbook has no deck or beam results."""
    plan = [
        sh.frame[["X", "Y"]].to_numpy(float)
        for sheets in elements.values()
        if _type(sheets) in SUPERSTRUCTURE
        for sh in sheets.values()
        if not sh.frame.empty and {"X", "Y"} <= set(sh.frame.columns)
    ]
    if not plan:
        return elements, None
    nodes = np.unique(np.vstack(plan).round(1), axis=0)
    out = dict(elements)
    left: dict[str, Any] = {}
    for name, sheets in elements.items():
        kind = _type(sheets)
        if kind not in PILE_LIKE | WALLS:
            continue
        new, gone_piles, gone_rows = {}, set(), 0
        for combo, sh in sheets.items():
            f = sh.frame
            if f.empty or not {"X", "Y"} <= set(f.columns):
                new[combo] = sh
                continue
            if kind in PILE_LIKE and "Z" in f.columns:
                # Each pile by its plan position (as everywhere in Triton), judged by its head.
                px, py = f["X"].round(2), f["Y"].round(2)
                top = f.loc[f.groupby([px, py])["Z"].idxmax(), ["X", "Y"]].to_numpy(float)
                d = _nearest(nodes, top)
                far = {(round(x, 2), round(y, 2)) for (x, y), dd in zip(top, d, strict=True) if dd > tol}
                drop = pd.Series(list(zip(px, py, strict=True)), index=f.index).isin(far).to_numpy()
                gone_piles |= far
            else:
                d = _nearest(nodes, f[["X", "Y"]].to_numpy(float))
                drop = d > tol
                gone_rows = max(gone_rows, int(drop.sum()))
            new[combo] = SheetData(sh.name, sh.parsed, f[~drop]) if drop.any() else sh
        if gone_piles or gone_rows:
            out[name] = new
            left[name] = (
                {"piles": sorted([x, y] for x, y in gone_piles)} if gone_piles else {"rows": gone_rows}
            )
    return out, (left or None)


def note(left: dict[str, Any] | None) -> list[str]:
    """One line per element that lost results, for the design's notes."""
    lines = []
    for name, what in (left or {}).items():
        if "piles" in what:
            pts = what["piles"]
            shown = ", ".join(f"X {x:g} Y {y:g}" for x, y in pts[:6]) + (" …" if len(pts) > 6 else "")
            lines.append(
                f"{name}: {len(pts)} pile{'s' if len(pts) > 1 else ''} outside the deck and beams in the "
                f"workbook left out ({shown}): no designed part of the structure stands on them."
            )
        else:
            lines.append(
                f"{name}: {what['rows']} results outside the deck and beams in the workbook left out."
            )
    return lines
