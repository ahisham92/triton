"""A pile (or combi wall infill) cage entered as drawn, laid out for the pile checks.

Each set of bars has its row, count, size and end levels. The pile is cut at every level where the bars
that work change, and each length is checked with exactly the bars it has:

* bars that follow others in the same row (their ends overlap by no more than twice the lap) are a splice:
  the lower set takes over from its own top, as in Triton's own zones, and the overlap is the lap
  checked against the lap length (pile settings, 45φ);
* any other bars in one row are placed side by side in it;
* a bar that stops with nothing following it, or starts below the head, works in full only an anchorage
  length (the same 45φ) inside its physical end;
* bars with no top level run into the slab or beam over the pile (45φ), as Triton's own.

Row radii are fixed down the pile: row 1 against the links as drawn, each other row the clear gap inside
the largest bar of the one before.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..drawn_inputs import DrawnBars, DrawnPile
from ..materials import STEEL_DENSITY
from ..project import DesignSettings, PileInput, pile_cover
from . import drawn as dr
from .piles import (
    MAX_RATIO_AT_LAPS,
    MIN_BAR,
    MIN_BARS,
    Arrangement,
    RingSpec,
    _row_gap,
    _utilisation,
    crack_utilisation,
    design_top,
    ec2_min_clear,
    max_ratio,
)


@dataclass
class _Set:
    """One set of bars: where it is physically, and over what length it works."""

    n: int  # as entered, from 1
    bars: DrawnBars
    top: float
    bottom: float
    works_top: float
    works_bottom: float
    above: float = 0.0  # m into the element over the pile
    lapped_from: float | None = None  # the splice's length above this set's works_top

    @property
    def area(self) -> float:
        return self.bars.count * math.pi * self.bars.diameter**2 / 4

    @property
    def label(self) -> str:
        return f"{self.bars.count}Ø{self.bars.diameter:g}"

    @property
    def name(self) -> str:
        return f"{self.label} in row {self.bars.row}"


@dataclass
class Plan:
    pile: PileInput  # with the links' size as drawn, for the bars' radius
    head: Arrangement
    curtailment: dict
    links: list[tuple[float, float, float, float]]  # (top, bottom, Ø, spacing), top down
    findings: list[dict]


def _level(z: float) -> str:
    return f"{z:+.2f} m"


def _between(top: float, bottom: float) -> str:
    return f"{_level(top)} to {_level(bottom)}"


def _sets(drawn: DrawnPile, settings: DesignSettings, head: float, soffit: float, toe: float):
    """The sets with where they work, and the findings on their laps and ends."""
    pr = settings.piles
    out: list[_Set] = []
    findings = []
    for i, b in enumerate(drawn.bars):
        into = pr.head_anchorage_factor * b.diameter / 1000
        top = b.top if b.top is not None else max(soffit + into, head)
        bottom = b.bottom if b.bottom is not None else min(toe, top)
        out.append(_Set(i + 1, b, top, bottom, min(top, head), max(bottom, toe), max(0.0, top - head)))
    for s in out:
        if s.bars.bottom is not None and s.bottom < toe - 0.005:
            findings.append(
                dr.remark(
                    "Bar length", s.name, f"ends at {_level(s.bottom)}, below the last result {_level(toe)}"
                )
            )
    for row in sorted({s.bars.row for s in out}):
        mine = sorted((s for s in out if s.bars.row == row), key=lambda s: (-s.top, s.bottom))
        followed: set[int] = set()
        for k, low in enumerate(mine):
            if low.top >= head - 1e-9:
                continue
            # The set it follows: the one above it in the row that stops nearest below its top.
            best = None
            for up in mine[:k]:
                need = pr.lap_factor * max(up.bars.diameter, low.bars.diameter) / 1000
                over = low.top - up.bottom
                if up.n in followed or low.bottom > up.bottom - 1e-9 or not -0.005 <= over <= 2 * need + 1e-9:
                    continue
                if best is None or over < best[1]:
                    best = (up, over, need)
            la = pr.lap_factor * low.bars.diameter / 1000
            if best is None:
                low.works_top = max(low.works_bottom, min(head, low.top - la))
                continue
            up, over, need = best
            followed.add(up.n)
            up.works_bottom = low.works_top = low.top
            up.lapped_from = over
            if not drawn.couplers and over < need - 0.005:
                findings.append(
                    dr.finding(
                        "Lap length",
                        f"{up.label} to {low.label}, row {row}, at {_level(low.top)}",
                        1000 * max(over, 0.0),
                        1000 * need,
                        "mm",
                        f"8.7.3, {pr.lap_factor:g}φ in the pile settings",
                        least=True,
                    )
                )
        for s in mine:
            if s.n in followed or s.bottom <= toe + 0.005:
                continue
            la = pr.lap_factor * s.bars.diameter / 1000
            s.works_bottom = min(s.works_top, s.bottom + la)
    # A row that stops working just below a splice of another stops at the splice: laps are rounded up, and
    # a sliver of a few centimetres is no length of its own.
    splices = [s.works_top for s in out if 0 < head - s.works_top]
    for s in out:
        near = [z for z in splices if 0 < z - s.works_bottom <= 0.1 and z < s.works_top - 0.1]
        if near and s.works_bottom > toe + 1e-9:
            s.works_bottom = min(near)
    for s in out:
        if s.top >= head - 1e-9 and s.bars.top is not None:
            need = pr.head_anchorage_factor * s.bars.diameter / 1000
            has = max(0.0, s.top - soffit)
            if has < need - 0.005:
                findings.append(
                    dr.finding(
                        "Anchorage over the pile head",
                        s.name,
                        1000 * has,
                        1000 * need,
                        "mm",
                        f"8.4, {pr.head_anchorage_factor:g}φ in the pile settings",
                        least=True,
                        text=f"{1000 * has:.0f} mm above the pile's top level, straight, against "
                        f"{1000 * need:.0f} mm: check the drawing for a bend or hook",
                        fails=False,
                    )
                )
    return out, findings


def _radii(drawn: DrawnPile, pile: PileInput, settings: DesignSettings) -> dict[int, float]:
    """Distance from the pile's centre to the outside of each row's bars (mm)."""
    edge = pile.diameter / 2 - pile_cover(pile, settings) - pile.link_diameter
    rows = sorted({b.row for b in drawn.bars})
    size = {r: max(b.diameter for b in drawn.bars if b.row == r) for r in rows}
    out = {}
    for i, r in enumerate(rows):
        if i:
            prev = size[rows[i - 1]]
            gap = drawn.row_gap if drawn.row_gap is not None else _row_gap(settings, prev, size[r])
            edge -= prev + gap
        out[r] = edge
    return out


def _cage(active: list[_Set], edges: dict[int, float]) -> tuple[Arrangement, list[_Set]]:
    """The bars at one level as a cage, outer row first, and the set of each of its rings."""
    active = sorted(active, key=lambda s: (s.bars.row, -s.bars.diameter, s.n))
    rings = []
    for s in active:
        radius = edges[s.bars.row] - s.bars.diameter / 2
        row = [q for q in active if q.bars.row == s.bars.row]
        n = sum(q.bars.count for q in row)
        used = sum(q.bars.count * q.bars.diameter for q in row)
        clear = (2 * math.pi * max(radius, 0.0) - used) / n
        rings.append(RingSpec(s.bars.count, s.bars.diameter, radius, clear))
    count: dict[int, int] = {}
    for s in active:
        count[s.bars.row] = count.get(s.bars.row, 0) + s.bars.count
    first = next(iter(count.values()), 1)
    rows = max(1.0, round(2 * sum(min(1.0, c / first) for c in count.values())) / 2)
    weight = sum(r.area for r in rings) / 1e6 * STEEL_DENSITY
    return Arrangement(tuple(rings), rows, weight, 0.0), active


def _cage_findings(pile: PileInput, settings: DesignSettings, a: Arrangement, sets: list[_Set], where: str):
    pr = settings.piles
    out = []
    ac = math.pi * pile.diameter**2 / 4
    seen = set()
    for r, s in zip(a.rings, sets, strict=True):
        row = s.bars.row
        if row in seen:
            continue
        seen.add(row)
        phi = max(q.bars.diameter for q in sets if q.bars.row == row)
        place = f"row {row}, {where}"
        least = ec2_min_clear(settings, phi)
        if r.clear_spacing < least - 0.5:
            out.append(
                dr.finding(
                    "Clear spacing of the bars", place, r.clear_spacing, least, "mm", "8.2(2)", least=True
                )
            )
        elif r.clear_spacing < pr.min_clear_spacing - 0.5:
            out.append(
                dr.finding(
                    "Clear spacing of the bars",
                    place,
                    r.clear_spacing,
                    pr.min_clear_spacing,
                    "mm",
                    "pile settings; EN 1992-1-1 8.2(2) is met",
                    fails=False,
                    least=True,
                )
            )
        if len(seen) == 1 and r.clear_spacing > pr.max_clear_spacing + 0.5:
            out.append(
                dr.finding(
                    "Clear spacing of the bars",
                    place,
                    r.clear_spacing,
                    pr.max_clear_spacing,
                    "mm",
                    "9.8.5(3)",
                )
            )
    if a.bar_count < MIN_BARS:
        out.append(dr.finding("Number of bars", where, a.bar_count, MIN_BARS, "bars", "9.8.5(3)", least=True))
    thin = min((r.diameter for r in a.rings), default=MIN_BAR)
    if thin < MIN_BAR:
        out.append(dr.finding("Bar size", where, thin, MIN_BAR, "mm", "9.8.5(3)", least=True))
    from .piles import min_area_pile

    least = min_area_pile(ac)
    if a.area < least - 1:
        out.append(dr.finding("Steel", where, a.area, least, "mm²", "Table 9.6N", least=True))
    if a.area > max_ratio(settings) * ac * (1 + 1e-6):
        out.append(
            dr.finding(
                "Steel", where, 100 * a.area / ac, pr.max_steel_ratio, "%", "9.5.2(3) and the pile settings"
            )
        )
    return out


def plan_pile(
    pile: PileInput, settings: DesignSettings, loads: pd.DataFrame, qp: pd.DataFrame, drawn: DrawnPile
) -> Plan:
    """The drawing's cage cut into the lengths the pile checks run over, each with its own bars."""
    head = design_top(pile, loads)
    toe = float(loads["Z"].min())
    soffit = head if pile.head_level is None else pile.head_level
    pile = pile.model_copy(update={"link_diameter": max(q.diameter for q in drawn.links)})
    sets, findings = _sets(drawn, settings, head, soffit, toe)
    edges = _radii(drawn, pile, settings)
    if min(edges[s.bars.row] - s.bars.diameter / 2 for s in sets) <= 0:
        raise ValueError("The rows of bars do not fit in the pile.")
    cuts = {head, toe} | {z for s in sets for z in (s.works_top, s.works_bottom) if toe < z < head}
    levels = sorted(cuts, reverse=True)
    levels = [z for i, z in enumerate(levels) if i == 0 or levels[i - 1] - z > 0.005]
    levels[-1] = toe
    ac = math.pi * pile.diameter**2 / 4
    runs, cages = [], []
    for top, bottom in zip(levels, levels[1:], strict=False):
        mid = (top + bottom) / 2
        active = [s for s in sets if s.works_bottom < mid < s.works_top]
        a, order = _cage(active, edges)
        where = _between(top, bottom)
        if not active:
            findings.append(dr.remark("Bars", where, "no bars are drawn over this length", fails=True))
        else:
            findings += _cage_findings(pile, settings, a, order, where)
        z = loads["Z"].to_numpy()
        inside = (z <= top + 1e-9) & ((z > bottom + 1e-9) | (bottom == toe))
        u = _utilisation(pile, a, settings, loads[inside]) if active and inside.any() else np.zeros(0)
        crack = np.zeros(0)
        if len(qp) and active:
            zq = qp["Z"].to_numpy()
            crack = crack_utilisation(
                pile, a, settings, qp[(zq <= top + 1e-9) & ((zq > bottom + 1e-9) | (bottom == toe))]
            )
        ends = [s.works_bottom >= bottom - 1e-6 and bottom > toe for s in order]
        below = [
            max(0.0, bottom - max(s.bottom, toe)) if e else 0.0 for s, e in zip(order, ends, strict=True)
        ]
        above = [s.above if top == head else max(0.0, s.top - s.works_top) for s in order]
        above = [x if s.works_top <= top + 0.006 else 0.0 for s, x in zip(order, above, strict=True)]
        length = top - bottom
        weight = sum(
            s.area / 1e6 * STEEL_DENSITY * (length + b + t)
            for s, b, t in zip(order, below, above, strict=True)
        )
        joint = "toe" if bottom == toe else "coupler" if drawn.couplers else "lap"
        runs.append(
            {
                "top": round(top, 3),
                "bottom": round(bottom, 3),
                "length_m": round(length, 2),
                "cage": a.to_dict() if active else {**_empty(), "label": "no bars"},
                "bar_lengths_m": [round(s.top - s.bottom, 2) for s in order],
                "lap_below_m": [round(x, 2) for x in below] or [0.0],
                "above_head_m": [round(x, 2) for x in above],
                "joint": joint,
                "utilisation": round(float(u.max()), 3) if len(u) else 0.0,
                "crack_utilisation": round(float(crack.max()), 3) if len(crack) else 0.0,
                "weight_kg": round(weight, 1),
            }
        )
        cages.append(a)
    for up, low in ((s, q) for s in sets for q in sets if s.lapped_from and q.works_top == s.works_bottom):
        if drawn.couplers or up.bars.row != low.bars.row:
            continue
        mid = low.top - up.lapped_from / 2
        both = sum(s.area for s in sets if s.bottom <= mid <= s.top)
        if both > MAX_RATIO_AT_LAPS * ac * (1 + 1e-6):
            findings.append(
                dr.finding("Steel at the lap", _level(low.top), 100 * both / ac, 8.0, "%", "9.5.2(3)")
            )
    long = settings.piles.max_bar_length
    for s in sets:
        if s.top - s.bottom > long + 0.005:
            findings.append(
                dr.finding("Bar length", s.name, s.top - s.bottom, long, "m", "pile settings", fails=False)
            )
    volume = ac / 1e6 * (head - toe)
    weight = sum(s.area / 1e6 * STEEL_DENSITY * (s.top - max(s.bottom, toe)) for s in sets)
    curtailment = {
        "element": None,
        "mode": "as_drawn",
        "splice": "coupler" if drawn.couplers else "lap",
        "head_level": round(head, 2),
        "toe_level": round(toe, 2),
        "length_m": round(head - toe, 2),
        "runs": runs,
        "weight_kg": round(weight, 1),
        "steel_ratio_kg_m3": round(weight / volume, 1),
        "unified_weight_kg": None,
        "unified_steel_ratio_kg_m3": None,
        "couplers": sum(s.bars.count for s in sets if s.lapped_from is not None) if drawn.couplers else 0,
        "notes": [],
        "sets": [
            {
                "row": s.bars.row,
                "label": s.label,
                "top": round(s.top, 2),
                "bottom": round(s.bottom, 2),
                "length_m": round(s.top - s.bottom, 2),
                "works_from": round(s.works_top, 2),
                "works_to": round(s.works_bottom, 2),
                "ends": "splice"
                if s.lapped_from is not None
                else "toe"
                if s.bottom <= toe + 0.005
                else "stops",
            }
            for s in sets
        ],
    }
    links = []
    for q in drawn.links:
        top = head if q.top is None else min(head, q.top)
        bottom = toe if q.bottom is None else max(toe, q.bottom)
        if top > bottom:
            links.append((top, bottom, float(q.diameter), float(q.spacing)))
    links.sort(key=lambda q: -q[0])
    first = next((a for a in cages if a.rings), None)
    if first is None:
        raise ValueError("No bars are drawn between the pile's head and toe.")
    return Plan(pile, first, curtailment, links, findings)


def _empty() -> dict:
    return {
        "rows": 0,
        "bar_count": 0,
        "rings": [],
        "area_mm2": 0,
        "clear_spacing_mm": 0,
        "weight_kg_per_m": 0.0,
        "cost_per_m": 0.0,
    }


def judge(
    pile: PileInput,
    plan: Plan,
    util: np.ndarray,
    loads: pd.DataFrame,
    cracks: dict,
    shear: dict | None,
    casing: dict | None,
) -> list[dict]:
    """Where the cage as drawn does not carry the loads, length by length, its cracks and its links."""
    out = []
    z = loads["Z"].to_numpy()
    runs = plan.curtailment["runs"]
    for k, r in enumerate(runs):
        last = k == len(runs) - 1
        m = (z <= r["top"] + 1e-9) & ((z > r["bottom"] + 1e-9) | last)
        if k == 0:
            m |= z > r["top"]
        if not m.any():
            continue
        i = int(np.flatnonzero(m)[np.argmax(util[m])])
        g = loads.iloc[i]
        f = dr.capacity(
            "Bending with axial force",
            f"{r['cage']['label']}, {_between(r['top'], r['bottom'])}",
            float(util[i]),
            "6.1",
        )
        if f:
            f["text"] += (
                f": N {g['N']:,.0f} kN, M {g['M']:,.0f} kNm at {_level(float(g['Z']))} ({g['combination']})"
            )
            out.append(f)
    for st in cracks.get("stations") or []:
        limit = cracks["limit_mm"]
        if st["wk_mm"] > limit + 1e-9:
            where = _between(st["top"], st["bottom"])
            out.append(dr.finding("Crack width (QP)", where, st["wk_mm"], limit, "mm", "7.3.4"))
    if shear is not None:
        g = shear.get("governing") or {}
        f = dr.capacity("Shear", f"at {_level(g.get('z', 0.0))}", shear["utilisation"], "6.2.3")
        if f:
            f["text"] += f": V {g['V_kN']:,.0f} kN with N {g['N_kN']:,.0f} kN ({g['combination']})"
            out.append(f)
        out += shear.get("findings") or []
    if casing is not None and not casing["tube"]["passed"]:
        f = dr.capacity("Steel casing", "its length", casing["tube"].get("utilisation"), "EN 1993-1-1")
        out.append(f or dr.remark("Steel casing", "its length", "fails its check", fails=True))
    return out
