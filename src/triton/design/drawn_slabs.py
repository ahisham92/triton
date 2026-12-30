"""A deck's mesh, additional bars and links entered as drawn, laid over the deck for the slab checks.

``Deck`` answers the slab design's questions with the drawing's bars instead of choosing any:

* which bars are at a station and strip, or in a 1 m square (``specs``). A set of bars works in full only an
  anchorage length lb,rqd (EN 1992-1-1 8.4.3, straight bars at fyd) inside each physical end that is
  inside the deck; ends at the deck's edges are taken as anchored there;
* bars that would share a level with another set take the next layer in;
* the stations are the slab's own, cut again where the drawing's bars start or stop working;
* the shear links are the drawing's at each result, and punching counts them, or the links drawn
  round the pile, by 6.4.5.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from ..drawn_inputs import LAYERS, DrawnPunching, DrawnSlab, DrawnSlabBars
from ..materials import REINFORCEMENT_GRADES, concrete
from ..project import DesignSettings, SlabInput
from . import drawn as dr

LONGEST_LAP = 3.0  # m: two sets of one layer overlapping end to end by no more than this are a lap
SNAP = 0.25  # m: a bar's working end this close to a station boundary is moved to it, the bar the shorter
FACE_TEXT = {
    "bottom_x": "bottom reinforcement in X direction",
    "bottom_y": "bottom reinforcement in Y direction",
    "top_x": "top reinforcement in X direction",
    "top_y": "top reinforcement in Y direction",
}
INF = math.inf
# What the slab's own settings become while a drawing is checked: nothing is chosen, nothing kept spare.
AS_DRAWN = {
    **{f"layout_{k}": "mesh_and_additional" for k in LAYERS},
    **{f"mesh_{k}": None for k in LAYERS},
    "target_utilisation": 1.0,
    "link_utilisation": 1.0,
    "punching_fix": "report",
}


def drawn_zones(
    cell: pd.DataFrame, chosen: np.ndarray, options: list, labels: list, size: float, x0, y0, box, gaps
) -> dict:
    """The mesh over the whole slab and a rectangle for each area with the same additional bars, as
    ``slabs.area_zones`` gives them, from the bars each square has. Squares with no result of their own
    take the bars of most of the squares round them."""
    at = {(int(i), int(j)): int(v) for i, j, v in zip(cell["i"], cell["j"], chosen, strict=True)}
    for ij, (donors, _) in gaps.items():
        vals = [at[d] for d in donors if d in at]
        if vals and ij not in at:
            at[ij] = max(set(vals), key=lambda v: (vals.count(v), -v))
    zones = []
    for level in sorted({v for v in at.values() if v > 0}):
        mine = {ij for ij, v in at.items() if v == level}
        while mine:
            i0, j0 = min(mine)
            i1 = i0
            while (i1 + 1, j0) in mine:
                i1 += 1
            j1 = j0
            while all((i, j1 + 1) in mine for i in range(i0, i1 + 1)):
                j1 += 1
            mine -= {(i, j) for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)}
            zones.append(
                {
                    "x": [
                        round(max(box["X"][0], x0 + i0 * size), 2),
                        round(min(box["X"][1], x0 + (i1 + 1) * size), 2),
                    ],
                    "y": [
                        round(max(box["Y"][0], y0 + j0 * size), 2),
                        round(min(box["Y"][1], y0 + (j1 + 1) * size), 2),
                    ],
                    "label": labels[level],
                    "as_mm2_per_m": round(options[level][0]),
                    "cells": (i1 - i0 + 1) * (j1 - j0 + 1),
                }
            )
    area, phi, spacing, n = options[0][:4]
    return {
        "cell_index": np.asarray(chosen, int),
        "basic": {
            "phi": phi,
            "spacing_mm": spacing,
            "layers": n,
            "as_mm2_per_m": round(area),
            "label": labels[0],
        },
        "basic_index": 0,
        "zones": sorted(zones, key=lambda q: (q["x"][0], q["y"][0])),
    }


def anchorage(phi: float, top: bool, h: float, fck: float, fctk: float, fyd: float, gc: float) -> float:
    """lb,rqd (m) of a straight bar at fyd, 8.4.2 and 8.4.3: poor bond for top bars in a slab over 250 mm."""
    eta1 = 0.7 if top and h > 250 else 1.0
    eta2 = 1.0 if phi <= 32 else (132 - phi) / 100
    fbd = 2.25 * eta1 * eta2 * min(fctk, 3.1) / gc
    return phi / 4 * fyd / fbd / 1000


def runs(metres: set[int]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for m in sorted(metres):
        if out and m <= out[-1][1] + 1:
            out[-1][1] = m
        else:
            out.append([m, m])
    return [(a, b) for a, b in out]


class Deck:
    """The drawing over the deck: which bars and links are where, and what fails."""

    def __init__(
        self, drawn: DrawnSlab, slab: SlabInput, settings: DesignSettings, ends: bool = False
    ) -> None:
        """``ends``: bars count only from an anchorage length inside their ends, not over their length."""
        self.ends = ends
        self.drawn, self.slab, self.settings = drawn, slab, settings
        self.findings: list[dict] = []
        conc = concrete(slab.concrete)
        self.fyk = REINFORCEMENT_GRADES[settings.reinforcement.grade]
        pf = settings.partial_factors
        self.fyd = self.fyk / pf.gamma_s
        self.fck = conc.fck
        self.fctk = 0.7 * conc.fctm
        self.dg = settings.piles.aggregate_size
        self.shared_level: set[str] = set()

    def mesh(self, layer: str) -> tuple:
        m = self.drawn.mesh[layer]
        area = m.layers * 1000 * math.pi * m.diameter**2 / 4 / m.spacing
        return (area, m.diameter, m.spacing, m.layers)

    # --- Where the bars are --------------------------------------------------------------------------

    def set_out(self, frame: dict | None, box: dict, beams: list[dict]) -> dict | None:
        """Take the deck's axes from ``frame`` (None: a deck without strips), work out how far each set of
        bars works, and return the frame with its stations cut where bars start or stop working."""
        self.along = self.slab.strip_direction
        self.across = "Y" if self.along == "X" else "X"
        self.box = box
        if frame is not None:
            self.origin, self.sign = frame["origin"], frame["sign"]
        else:
            lo, hi = box[self.along]
            front = next((b for b in beams if b.get("type") == "front_beam"), None)
            mid = None if front is None else sum(front["box"][self.along]) / 2
            from_hi = mid is None or abs(mid - hi) <= abs(mid - lo)
            self.origin, self.sign = (
                (mid if mid is not None else hi if from_hi else lo),
                -1.0 if from_hi else 1.0,
            )
        ends = sorted((v - self.origin) * self.sign for v in box[self.along])
        self.s_range = (round(ends[0], 2), round(ends[1], 2))
        self.c_range = tuple(box[self.across])
        bounds = list(frame["bounds"]) if frame is not None else []
        self.works: list[tuple[float, float, float, float]] = []  # per set: s from, s to, c from, c to
        for b in self.drawn.bars:
            s0, s1 = b.from_sea if b.from_sea is not None else -INF, b.to_sea if b.to_sea is not None else INF
            c0 = b.berth_from if b.berth_from is not None else -INF
            c1 = b.berth_to if b.berth_to is not None else INF
            face, direction = b.layer.split("_")
            lb = anchorage(
                b.diameter, face == "top", self.slab.thickness, self.fck, self.fctk, self.fyd,
                self.settings.partial_factors.gamma_c,
            )  # fmt: skip
            runs_on = self._lapped(b, lb) if self.ends else (True, True)
            lo, hi = (0.0 if on else lb for on in runs_on)
            if direction.upper() == self.along:
                s0 = s0 + lo if s0 > self.s_range[0] + 0.05 else -INF
                s1 = s1 - hi if s1 < self.s_range[1] - 0.05 else INF
                if frame is not None:
                    s0, s1 = self._snap(bounds, s0, s1)
            else:
                c0 = c0 + lo if c0 > self.c_range[0] + 0.05 else -INF
                c1 = c1 - hi if c1 < self.c_range[1] - 0.05 else INF
            self.works.append((s0, s1, c0, c1))
            if s1 <= s0 or c1 <= c0:
                self.findings.append(
                    dr.remark(
                        "Bar length",
                        f"{FACE_TEXT[b.layer]}, {self.name(b)}",
                        f"shorter than twice its anchorage length ({1000 * lb:.0f} mm at each end), so it "
                        "never reaches its full strength: not counted",
                        "8.4.3",
                    )
                )
        if frame is None:
            return None
        return {**frame, "bounds": sorted(set(bounds))}

    def _extent(self, b: DrawnSlabBars) -> tuple[float, float]:
        """From where to where a set's bars run, as drawn."""
        along = b.layer.split("_")[1].upper() == self.along
        lo, hi = (b.from_sea, b.to_sea) if along else (b.berth_from, b.berth_to)
        return (lo if lo is not None else -INF, hi if hi is not None else INF)

    def _laps(self, a: DrawnSlabBars, b: DrawnSlabBars) -> float:
        """How far (m) two sets of one layer overlap end to end, neither within the other: a lap. 0: none."""
        if a is b or a.layer != b.layer or (a.strip != b.strip and "all" not in (a.strip, b.strip)):
            return 0.0
        (a0, a1), (b0, b1) = self._extent(a), self._extent(b)
        if (a0 <= b0 and a1 >= b1) or (b0 <= a0 and b1 >= a1):
            return 0.0
        return max(min(a1, b1) - max(a0, b0), 0.0)

    def _lapped(self, b: DrawnSlabBars, lb: float) -> tuple[bool, bool]:
        """Whether the first and the last end of a set lap with other bars that take over: at least
        l0 = 1.5 lb,rqd (8.7.3 with every bar lapped at one place)."""
        over = [q for q in self.drawn.bars if self._laps(b, q) >= 1.5 * lb - 0.01]
        lo, hi = self._extent(b)
        return any(self._extent(q)[0] < lo for q in over), any(self._extent(q)[1] > hi for q in over)

    @staticmethod
    def _snap(bounds: list[float], s0: float, s1: float) -> tuple[float, float]:
        """The working length with its ends on station boundaries: an existing one just inside, or a new
        one added to ``bounds``."""
        if math.isfinite(s0):
            near = [v for v in bounds if s0 - 0.005 <= v <= s0 + SNAP]
            s0 = min(near) if near else round(s0, 2)
        if math.isfinite(s1):
            near = [v for v in bounds if s1 - SNAP <= v <= s1 + 0.005]
            s1 = max(near) if near else round(s1, 2)
        if s1 > s0:
            for v in (s0, s1):
                if math.isfinite(v) and v not in bounds and min(bounds) < v < max(bounds):
                    bounds.append(v)
        return s0, s1

    def name(self, b: DrawnSlabBars) -> str:
        where = f"{b.from_sea if b.from_sea is not None else self.s_range[0]:g} to "
        where += f"{b.to_sea if b.to_sea is not None else self.s_range[1]:g} m"
        strip = "" if b.strip == "all" else f", {b.strip} strips"
        return f"Ø{b.diameter:g} @ {b.spacing:g} at {where}{strip}"

    def spec(self, layer: str, inside) -> tuple:
        """The bar layers of a place: ``inside(k, set)`` says whether set k works there. As the slab
        design keeps them: (Ø, spacing) at mesh level, then in each layer inside the mesh."""
        n = self.drawn.mesh[layer].layers
        at: dict[int, tuple[float, float]] = {}
        sets: dict[int, DrawnSlabBars] = {}
        for k, b in enumerate(self.drawn.bars):
            if b.layer != layer or not inside(k, b):
                continue
            place = 0 if b.level == 0 else n + b.level - 1
            if place in at and 0 < self._laps(b, sets[place]) <= LONGEST_LAP:
                # The two lap here: the section has the larger, not both.
                if b.diameter**2 / b.spacing <= sets[place].diameter ** 2 / sets[place].spacing:
                    continue
                del at[place]
            if place in at:
                self.shared_level.add(layer)
                place = max(n, place)
                while place in at:
                    place += 1
            at[place], sets[place] = (b.diameter, b.spacing), b
        return tuple(at.get(i) for i in range(max(at) + 1)) if at else ()

    def at_station(self, layer: str, frame: dict, k: tuple[int, int]) -> tuple:
        """The bars along the strips at station k[0], in the column (0) or field (1) strips."""
        lo, hi = frame["bounds"][k[0]], frame["bounds"][k[0] + 1]
        kind = "column" if k[1] == 0 else "field"

        def inside(i: int, b: DrawnSlabBars) -> bool:
            s0, s1, c0, c1 = self.works[i]
            whole = c0 <= self.c_range[0] + 0.05 and c1 >= self.c_range[1] - 0.05
            return b.strip in ("all", kind) and whole and s0 <= lo + 0.006 and s1 >= hi - 0.006

        return self.spec(layer, inside)

    def at_nodes(self, layer: str, s: np.ndarray, c: np.ndarray, kind: np.ndarray | None) -> tuple:
        """The bars every one of these points has."""

        def inside(i: int, b: DrawnSlabBars) -> bool:
            s0, s1, c0, c1 = self.works[i]
            if b.strip != "all" and (kind is None or (kind != (0 if b.strip == "column" else 1)).any()):
                return False
            return (
                s.min() >= s0 - 0.01
                and s.max() <= s1 + 0.01
                and c.min() >= c0 - 0.01
                and c.max() <= c1 + 0.01
            )

        return self.spec(layer, inside)

    def distance(self, v) -> np.ndarray:
        return (np.asarray(v, float) - self.origin) * self.sign

    # --- Shear links ---------------------------------------------------------------------------------

    def links_at(self, s: np.ndarray, c: np.ndarray, kind: np.ndarray | None) -> np.ndarray:
        """mm² of link legs per m² of deck at each point."""
        out = np.zeros(len(s))
        for q in self.drawn.links:
            m = np.ones(len(s), bool)
            for v, lo, hi, end in (
                (s, q.from_sea, q.to_sea, self.s_range[1]),
                (c, q.berth_from, q.berth_to, self.c_range[1]),
            ):
                # Up to its end, not at it: where two areas meet, a point has one area's links.
                m &= v >= (lo if lo is not None else -INF) - 0.01
                m &= v < (hi - 0.01 if hi is not None and hi < end - 0.05 else INF)
            if q.strip != "all":
                m &= False if kind is None else kind == (0 if q.strip == "column" else 1)
            out[m] += math.pi * q.diameter**2 / 4 / (q.spacing_x * q.spacing_y / 1e6)
        return out

    def link_rows(self, frame: dict | None, need: np.ndarray, s, c, kind) -> list[dict]:
        """The drawing's links as the slab's result lists them: one rectangle for each area."""
        out = []
        for q in self.drawn.links:
            s0 = max(self.s_range[0], q.from_sea if q.from_sea is not None else -INF)
            s1 = min(self.s_range[1], q.to_sea if q.to_sea is not None else INF)
            c0 = max(self.c_range[0], q.berth_from if q.berth_from is not None else -INF)
            c1 = min(self.c_range[1], q.berth_to if q.berth_to is not None else INF)
            widths = [(c0, c1)]
            if q.strip != "all" and frame is not None:
                lines = frame["lines"]
                half = frame["column"] / 2 if q.strip == "column" else frame["field"] / 2
                mids = (
                    lines
                    if q.strip == "column"
                    else [(a + b) / 2 for a, b in zip(lines, lines[1:], strict=False)]
                )
                widths = [(max(c0, v - half), min(c1, v + half)) for v in mids]
            m = (s >= s0 - 0.01) & (s <= s1 + 0.01) & (c >= c0 - 0.01) & (c <= c1 + 0.01)
            if q.strip != "all" and kind is not None:
                m &= kind == (0 if q.strip == "column" else 1)
            span = sorted(self.origin + v * self.sign for v in (s0, s1))
            for lo, hi in widths:
                if hi <= lo or s1 <= s0:
                    continue
                out.append(
                    {
                        self.along.lower(): [round(v, 2) for v in span],
                        self.across.lower(): [round(lo, 2), round(hi, 2)],
                        "phi": q.diameter,
                        "sx_mm": q.spacing_x,
                        "sy_mm": q.spacing_y,
                        "asw_mm2_per_m2": round(
                            math.pi * q.diameter**2 / 4 / (q.spacing_x * q.spacing_y / 1e6)
                        ),
                        "needs_mm2_per_m2": round(float(need[m].max())) if m.any() else 0,
                        "cells": round((s1 - s0) * (hi - lo)),
                        "label": f"Ø{q.diameter:g} @ {q.spacing_x:g} × {q.spacing_y:g}",
                    }
                )
        return out

    def judge_shear(self, sh: pd.DataFrame, u, v, vrdc, vrdc_ec2, vmax, asw, has, d, s) -> None:
        """Where the drawing's links, or the concrete without any, do not carry the shear: the runs of
        metres from the sea side that fail, each at its worst result."""
        x, y, combo = (sh[k].to_numpy() for k in ("X", "Y", "combination"))
        metre = np.floor(s + 1e-9).astype(int)
        bare = (has <= 0) & (v > vrdc)
        rows = [
            ("strut", v / vmax, v > vmax * (1 + 1e-6)),
            ("links", u, (has > 0) & (u > 1 + 1e-6)),
            ("none", v / np.maximum(vrdc_ec2, 1e-6), bare & (v > vrdc_ec2 * (1 + 1e-6))),
            # Carried by 6.2.2 with the tension counted, but not by the project's rule for tension.
            ("tension", v, bare & (v <= vrdc_ec2 * (1 + 1e-6)) & (v > 1)),
        ]
        for what, ratio, bad in rows:
            for a, b in runs(set(metre[bad].tolist())):
                there = np.flatnonzero(bad & (metre >= a) & (metre <= b))
                i = int(there[np.argmax(ratio[there])])
                place = f"{a} to {b + 1} m from the front line, worst at X {x[i]:.1f}, Y {y[i]:.1f}"
                case = f"v {v[i]:,.0f} kN/m, {combo[i]}"
                if what == "strut":
                    f = dr.finding("Shear, concrete strut", place, v[i], vmax[i], "kN/m", "6.2.3(3)")
                elif what == "links":
                    f = dr.finding("Shear links", place, has[i], asw[i], "mm²/m²", "6.2.3", least=True)
                elif what == "none":
                    f = dr.finding("Shear, no links drawn", place, v[i], vrdc_ec2[i], "kN/m", "6.2.2")
                else:
                    f = dr.remark(
                        "Shear in tension, no links drawn",
                        place,
                        f"v {v[i]:,.0f} kN/m is within VRd,c {vrdc_ec2[i]:,.0f} kN/m with the tension "
                        "counted (6.2.2), but this deck's setting gives the concrete no shear in tension",
                        "deck setting",
                    )
                f["text"] += f" ({case})"
                self.findings.append(f)
        rho_min = 0.08 * math.sqrt(self.fck) / self.fyk * 1e6
        deep = float(d.min())
        for q in self.drawn.links:
            label = f"Ø{q.diameter:g} @ {q.spacing_x:g} × {q.spacing_y:g}"
            has_ = math.pi * q.diameter**2 / 4 / (q.spacing_x * q.spacing_y / 1e6)
            if has_ < rho_min * (1 - 1e-6):
                self.findings.append(
                    dr.finding("Minimum link steel", label, has_, rho_min, "mm²/m²", "9.2.2(5)", least=True)
                )
            least, most = sorted((q.spacing_x, q.spacing_y))
            if least > 0.75 * deep + 0.5:
                self.findings.append(dr.finding("Link spacing", label, least, 0.75 * deep, "mm", "9.3.2(4)"))
            if most > 1.5 * deep + 0.5:
                self.findings.append(dr.finding("Link spacing", label, most, 1.5 * deep, "mm", "9.3.2(5)"))

    # --- Punching ------------------------------------------------------------------------------------

    def _round_pile(self, pile: str) -> DrawnPunching | None:
        own = [q for q in self.drawn.punching if q.pile == pile]
        return next(iter(own or [q for q in self.drawn.punching if not q.pile]), None)

    def punching(self, heads: list[dict], frame: dict | None) -> list[dict]:
        """Each pile head that needs links, with the drawing's: the links round the pile, or the deck's
        shear links where they reach round it (6.4.5: vRd,cs, kmax·vRd,c and the outer perimeter)."""
        from .slabs import locate

        pf = self.settings.partial_factors
        before, self.findings = self.findings, []
        for q in heads:
            place = f"{q['pile']} at X {q['x']:g}, Y {q['y']:g}"
            if q["vEd_face_MPa"] > q["vRd_max_MPa"]:
                has, most = q["vEd_face_MPa"], q["vRd_max_MPa"]
                self.findings.append(
                    dr.finding("Punching at the pile face", place, has, most, "MPa", "6.4.5(3)")
                )
            if not q["needs_reinforcement"]:
                continue
            D, d, u1 = q["D_mm"], float(q["d_mm"]), float(q["u1_mm"])
            ved, vrdc = q["vEd_MPa"], q["vRd_c_MPa"]
            fywd = min(250 + 0.25 * d, self.fyd)
            links = self._round_pile(q["pile"])
            if links is not None:
                leg = math.pi * links.diameter**2 / 4
                asw_sr = links.legs * leg / links.spacing  # mm² per mm outwards
                last = links.first + (links.perimeters - 1) * links.spacing
                n, first, sr = links.perimeters, links.first, links.spacing
                text = f"{n} perimeters of {links.legs}Ø{links.diameter:g}"
                self._punch_details(place, links, D, d)
            else:
                asw_sr, last = self._links_round(q, D, d, u1, frame, locate)
                sr = 0.75 * d
                first, n = 0.5 * d, max(1, 1 + math.floor((last - 0.5 * d) / sr + 1e-9)) if last > 0 else 0
                text = "the deck's shear links round the pile"
            vrdcs = 0.75 * vrdc + 1.5 * d * asw_sr * fywd / (u1 * d) if asw_sr > 0 else vrdc
            u_out = q["beta"] * q["V_kN"] * 1e3 / (vrdc * d)
            has_out = 2 * math.pi * (D / 2 + last + 1.5 * d) if asw_sr > 0 else 0.0
            ratios = {"links": ved / vrdcs, "kmax": ved / (pf.punch_kmax * vrdc)}
            if asw_sr > 0:
                ratios["outer"] = u_out / has_out
            face_u = q["vEd_face_MPa"] / q["vRd_max_MPa"]
            u = max(face_u, *(ratios.values() if asw_sr > 0 else [ved / vrdc]))
            q["utilisation"] = q["utilisation_with_links"] = round(u, 3)
            q["passed"] = bool(u <= 1 + 1e-6)
            q.pop("fix", None)
            q["links_drawn"] = text if asw_sr > 0 else "none"
            radii = [round(D / 2 + first + i * sr) for i in range(n)]
            q |= {
                "asw_mm2_per_perimeter": round(asw_sr * sr),
                "asw_min_mm2_per_perimeter": 0,
                "radial_spacing_mm": round(sr),
                "u_out_mm": round(u_out),
                "perimeters": n,
                "reinforced_to_mm": round(last),
                "r_out_mm": round(u_out / (2 * math.pi)),
                "link_radii_mm": radii,
            }
            if asw_sr <= 0:
                self.findings.append(
                    dr.finding("Punching, no links drawn", place, ved, vrdc, "MPa", "6.4.3, vRd,c")
                )
                continue
            if ratios["kmax"] > 1 + 1e-6:
                most = pf.punch_kmax * vrdc
                self.findings.append(
                    dr.finding("Punching with links", place, ved, most, "MPa", "6.4.5(1), kmax·vRd,c")
                )
            if ratios["links"] > 1 + 1e-6:
                self.findings.append(
                    dr.finding("Punching links", f"{place}, {text}", ved, vrdcs, "MPa", "6.4.5(1), vRd,cs")
                )
            if ratios["outer"] > 1 + 1e-6:
                reach = u_out / (2 * math.pi) - D / 2 - 1.5 * d
                self.findings.append(
                    dr.finding(
                        "Punching links, how far out",
                        f"{place}, {text}",
                        last,
                        reach,
                        "mm",
                        "6.4.5(4)",
                        least=True,
                    )
                )
        # One row for each check and pile: its worst head, and how many more fail it.
        names = {f"{q['pile']} at X {q['x']:g}, Y {q['y']:g}": q["pile"] for q in heads}
        by: dict[tuple, list[dict]] = {}
        for f in self.findings:
            pile = next(p for t, p in names.items() if f["where"].startswith(t))
            by.setdefault((f["check"], pile), []).append(f)
        self.findings = before
        for same in by.values():
            worst = max(same, key=lambda f: f["by_pct"] or 0)
            if len(same) > 1:
                worst["where"] += f" and {len(same) - 1} more"
            self.findings.append(worst)
        return heads

    def _links_round(self, q, D, d, u1, frame, locate) -> tuple[float, float]:
        """The deck's shear links round a pile as punching links: mm² per mm outwards at the control
        perimeter, and how far from the face they run in every direction (mm)."""
        if not self.drawn.links:
            return 0.0, 0.0
        turn = np.linspace(0, 2 * math.pi, 24, endpoint=False)

        def ring(r: float) -> np.ndarray:
            x, y = q["x"] + r / 1000 * np.cos(turn), q["y"] + r / 1000 * np.sin(turn)
            a, c = (x, y) if self.along == "X" else (y, x)
            kind = locate(frame, a, c)["kind"] if frame is not None else None
            # Past the deck's edge there is nothing to reinforce: not counted against the links.
            out = self.links_at(self.distance(a), c, kind)
            edge = (
                (x < self.box["X"][0])
                | (x > self.box["X"][1])
                | (y < self.box["Y"][0])
                | (y > self.box["Y"][1])
            )
            return np.where(edge, INF, out)

        near = [ring(D / 2 + f * d) for f in (0.5, 1.0, 1.5)]
        least = min(float(r.min()) for r in near)
        if not math.isfinite(least) or least <= 0:
            return 0.0, 0.0
        flat = np.concatenate(near)
        per_m2 = float(flat[np.isfinite(flat)].mean())
        last = 1.5 * d
        while last < 12 * d and float(ring(D / 2 + last + 100).min()) > 0:
            last += 100
        return per_m2 / 1e6 * u1, last

    def _punch_details(self, place: str, q: DrawnPunching, D: float, d: float) -> None:
        add = self.findings.append
        if q.first > 0.5 * d + 0.5:
            add(dr.finding("First punching perimeter", place, q.first, 0.5 * d, "mm", "9.4.3(1)"))
        if q.first < 0.3 * d - 0.5:
            add(dr.finding("First punching perimeter", place, q.first, 0.3 * d, "mm", "9.4.3(4)", least=True))
        if q.spacing > 0.75 * d + 0.5:
            add(dr.finding("Punching links, perimeter spacing", place, q.spacing, 0.75 * d, "mm", "9.4.3(1)"))
        if q.perimeters < 2:
            add(dr.finding("Punching links, perimeters", place, q.perimeters, 2, "", "9.4.3(1)", least=True))
        leg = math.pi * q.diameter**2 / 4
        for i in range(q.perimeters):
            r = q.first + i * q.spacing
            st = 2 * math.pi * (D / 2 + r) / q.legs
            most = 1.5 * d if r <= 2 * d else 2 * d
            least = 0.08 * math.sqrt(self.fck) / self.fyk * q.spacing * st / 1.5
            if st > most + 0.5 or leg < least * (1 - 1e-6):
                where = f"{place}, perimeter {i + 1}"
                if st > most + 0.5:
                    add(dr.finding("Punching links, leg spacing", where, st, most, "mm", "9.4.3(1)"))
                else:
                    add(dr.finding("Punching link leg", where, leg, least, "mm²", "9.4.3(2)", least=True))
                return

    # --- The bars --------------------------------------------------------------------------------------

    def judge(self, result: dict, rows: list[dict], a_min: dict[str, float], rest_counts: bool) -> None:
        """Every strip, station and zone whose bars fail, and the drawing's own spacings."""
        seen: set = set()
        for r in rows:
            face = FACE_TEXT[r["layer"]]
            if r["strip"] == "all":
                where = f"{face}, {r['label'][0].lower() + r['label'][1:]}"
            else:
                where = f"{face}, {r['strip']} strips, {r['station'][0]:g} to {r['station'][1]:g} m"
            n = dr.number(round(r["N_kN_per_m"]))
            case = f"{r['bars']}: M {dr.number(r['M_kNm_per_m'])} kNm/m with N {n} kN/m"
            case += f" ({r['combination']})"
            u = r["ratio"] if r["ratio"] is not None else INF
            if r["M_kNm_per_m"] > 0:
                f = dr.capacity("Bending", where, u, "6.1")
                if f:
                    f["text"] += f": {case} against MRd {r['MRd_kNm_per_m']:,.0f} kNm/m"
                    self.findings.append(f)
            if r["wk_mm"] is not None and r["wk_mm"] > r["wk_limit_mm"] + 1e-9:
                f = dr.finding("Crack width (QP)", where, r["wk_mm"], r["wk_limit_mm"], "mm", "7.3.4")
                f["text"] += f": {r['bars']}"
                self.findings.append(f)
            if r["as_mm2_per_m"] < a_min[r["layer"]] - 1 and (r["layer"], r["bars"]) not in seen:
                seen.add((r["layer"], r["bars"]))
                least = a_min[r["layer"]]
                self.findings.append(
                    dr.finding(
                        "Minimum steel", where, r["as_mm2_per_m"], least, "mm²/m", "9.2.1.1", least=True
                    )
                )
        if rest_counts:
            for layer, c in (result["restraint"].get("layers") or {}).items():
                if not c["passed"]:
                    f = dr.finding(
                        "Restraint cracking", FACE_TEXT[layer], c["wk"], c["limit"], "mm", "EN 1992-3"
                    )
                    self.findings.append(f)
        self._spacings()
        for layer in sorted(self.shared_level):
            self.findings.append(
                dr.remark(
                    "Position of the bars",
                    FACE_TEXT[layer],
                    "two sets of additional bars are given the same position in one place: the second is "
                    "taken one layer further in",
                )
            )

    def _spacings(self) -> None:
        own = self.settings.reinforcement.slab_min_clear_spacing
        for layer in LAYERS:
            m = self.drawn.mesh[layer]
            if m.spacing > min(400.0, 3 * self.slab.thickness) + 0.5:
                self.findings.append(
                    dr.finding(
                        "Mesh spacing",
                        FACE_TEXT[layer],
                        m.spacing,
                        min(400.0, 3 * self.slab.thickness),
                        "mm",
                        "9.3.1.1(3)",
                    )
                )
        rows = [(FACE_TEXT[k], f"mesh Ø{m.diameter:g} @ {m.spacing:g}", m.spacing - m.diameter, m.diameter)
                for k, m in self.drawn.mesh.items()]  # fmt: skip
        for b in self.drawn.bars:
            m = self.drawn.mesh[b.layer]
            clear = b.spacing - b.diameter
            if b.level == 0:  # one between each two mesh bars, or as near as its spacing lets it be
                clear = min(clear, m.spacing / 2 - (b.diameter + m.diameter) / 2)
            rows.append(
                (FACE_TEXT[b.layer], self.name(b), clear, max(b.diameter, m.diameter if b.level == 0 else 0))
            )
        for face, name, clear, phi in rows:
            least = max(phi, self.dg + 5, 20)
            if clear < least - 0.5:
                self.findings.append(
                    dr.finding(
                        "Clear spacing of the bars",
                        f"{face}, {name}",
                        clear,
                        least,
                        "mm",
                        "8.2(2)",
                        least=True,
                    )
                )
            elif clear < own - 0.5:
                why = "design settings; EN 1992-1-1 8.2(2) is met"
                self.findings.append(
                    dr.finding(
                        "Clear spacing of the bars", f"{face}, {name}", clear, own, "mm", why, False, True
                    )
                )

    def entered(self) -> dict[str, Any]:
        mesh = {}
        for k, m in self.drawn.mesh.items():
            mesh[k] = f"Ø{m.diameter:g} @ {m.spacing:g}" + (f" in {m.layers} layers" if m.layers > 1 else "")
        bars = [
            {"layer": b.layer, "text": self.name(b), "level": b.level, "works": [
                None if not math.isfinite(v) else round(v, 2) for v in w]}
            for b, w in zip(self.drawn.bars, self.works, strict=True)
        ]  # fmt: skip
        return {
            "mesh": mesh,
            "bars": bars,
            "links": len(self.drawn.links),
            "punching": len(self.drawn.punching),
        }

    def finish(self, result: dict) -> dict:
        """The result with what the check found."""
        result["user_set"] = True
        result["drawn"] = dr.summary(self.findings, self.entered(), self.drawn.drawing)
        result["passed"] = bool(result["utilisation"] is not None and not result["drawn"]["fails"])
        result["failure"] = dr.sentences(result["drawn"]["findings"])
        result["notes"].insert(
            0,
            "Checked as drawn: every bar and link is the drawing's, none is chosen by Triton. Additional "
            "bars count over their full drawn length"
            + (
                "; where the deck does not pass until they are anchored (8.4.3) is reported on its own."
                if self.drawn.check_ends
                else ", and their anchorage at the ends is not checked."
            ),
        )
        return result


def add_ends(result: dict, anchored: dict, drawn: DrawnSlab) -> dict:
    """The check at the ends of the additional bars. ``anchored`` is the same deck with each bar counted
    only from an anchorage length inside its ends: what fails bending there and not in ``result`` is
    one finding for each face, strip and bar end."""
    before = (result.get("strip_design") or {}).get("rows") or []

    def passes(r: dict) -> bool:
        """Whether the place passes with the bars over their full length."""
        mid = sum(r["station"]) / 2
        there = [
            q
            for q in before
            if q["layer"] == r["layer"]
            and q["strip"] == r["strip"]
            and q["station"][0] - 0.01 <= mid <= q["station"][1] + 0.01
        ]
        return all((q["ratio"] or 0) <= 1 + 1e-6 for q in there)

    by: dict[tuple, dict] = {}
    for r in (anchored.get("strip_design") or {}).get("rows") or []:
        if r["strip"] == "all" or (r["ratio"] or 0) <= 1 + 1e-6 or not passes(r):
            continue
        mid = sum(r["station"]) / 2
        ends = [
            (abs(v - mid), v, b.diameter)
            for b in drawn.bars
            if b.layer == r["layer"] and b.strip in ("all", r["strip"])
            for v in (b.from_sea, b.to_sea)
            if v is not None
        ]
        if not ends:
            continue
        key = (r["layer"], r["strip"], min(ends)[1])
        if key not in by or r["ratio"] > by[key]["ratio"]:
            by[key] = r
    new = []
    for (layer, strip, end), r in by.items():
        f = dr.capacity("Bars not anchored yet", "", r["ratio"], "8.4.3")
        f["where"] = f"{FACE_TEXT[layer]}, {strip} strips, at the bar ends at {end:g} m"
        f["text"] += (
            f": M {dr.number(r['M_kNm_per_m'])} kNm/m ({r['combination']}) against MRd "
            f"{dr.number(r['MRd_kNm_per_m'])} kNm/m of the bars anchored there, {r['bars']}. "
            "Longer bars, or a full lap"
        )
        new.append(f)
    if new:
        found = result["drawn"]
        result["drawn"] = dr.summary(found["findings"] + new, found["entered"], found["drawing"])
        result["failure"] += dr.sentences(new)
        result["passed"] = False
    return result
