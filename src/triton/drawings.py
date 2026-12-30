"""Reinforcement drawings as plain 2D detail items, for AutoCAD (DXF) and Revit (a script draws them).

Triton works out every line here, so the AutoCAD file and the Revit code only copy it:

* a view is one drawing (a pile sheet: elevation and cage sections, a beam section, a slab plan of one face,
  a slab section at a pile); its items are in mm in the view's own plane. Every view is framed, with a
  caption under the frame saying what it holds and a base point (a circled cross) to copy it from;
  ``at`` places it in the one drafting view (or DXF model space) that holds a whole run, a row per
  element;
* each item sits on a layer key: ``bar-<Ø>`` for bars and links, ``concrete``, ``zones`` (zone outlines,
  frames, base points and level marks), ``dims`` or ``text``; the project's drawing names (Project tab)
  turn a key into an AutoCAD layer, a Revit line style and, for cut bars, a Revit detail family;
* items: ``line`` (a to b), ``circle`` (centre c, radius r), ``bar`` (a cut bar: centre c, diameter d),
  ``rect`` (corners a and b), ``text`` (at, height h in mm on the view, left aligned), ``dim`` (a
  dimension from a to b, its line ``off`` mm to the left of a->b) and ``family`` (an office detail
  family placed at ``at`` with its ``params`` set). ``dim`` and ``family`` carry ``fallback``: the
  same thing as plain items, drawn by AutoCAD, and by Revit when the family or dimension cannot be made.

Slab plans are one per face and direction (bottom and top, M11 bars along X and M22 along Y): the mesh
is in the caption only (drawn by hand to suit the plan); the additional bars are the office's RFT_ADD
family, one per column strip and field strip (or per zone where the slab has no strips), with L,
spacing, diameter and distribution set and no hooks.
"""

from __future__ import annotations

import bisect
import math
import re
from collections.abc import Callable, Collection, Sequence
from typing import Any

from .design.export import pile_cages
from .design.slabs import layer_name
from .project import OFFICE_LINE_STYLE, DrawingSettings

FORMAT = "triton.drawings/2"
TEXT_MM = 2.5  # text height on paper
GAP_MM = 3000.0  # between views in the drafting view
ROW_WIDTH_MM = 120_000.0  # start a new row of views past this width
CLEAR_OVER_PILE = 25.0  # mm, bottom bars over a pile head that sits in the slab
CRANK_SLOPE = 6.0  # cranked bars rise 1 in this
BAR_PARAM = "DAR_BAR DIAMETER|Bar Diameter|Diameter"  # the cut bar family's size


# Sheet groups (View.group): the views of one group share sheets, under this sheet title.
GROUPS = {
    "layout": "PILE LAYOUT PLAN",
    "piles": "PILES DETAILS",
    "beams": "BEAMS REINFORCEMENT DETAILS",
    "slab": "SLAB REINFORCEMENT DETAILS",
}


def plan_pt(x: float, y: float) -> tuple[float, float]:
    """A plan point (model X across the quay, seaward positive; Y along the berth; mm) as it is drawn on
    every plan, as the office draws them: the berth left to right, the sea at the bottom."""
    return (y, -x)


# --- corner berths: each part in its own axes ------------------------------------------------------------
# A corner berth's slabs and beams come part by part, each in its part's own axes (``frame``: the plan's
# X, Y turned ``rotation_deg`` anticlockwise about ``pivot_m``, as alignment.rotate_points turns them),
# while the piles stand at their places in the plan. So a part's drawings take the piles turned into its
# axes, and the layout plan turns each part's outlines back into the plan's.


def turn(frame: dict[str, Any] | None, x: float, y: float, back: bool = False) -> tuple[float, float]:
    """A plan point (m) in a part's own axes (``back``: from them into the plan's); as it is without one."""
    if not frame:
        return x, y
    a = math.radians(-frame["rotation_deg"] if back else frame["rotation_deg"])
    c, s = math.cos(a), math.sin(a)
    px, py = frame["pivot_m"]
    dx, dy = x - px, y - py
    return px + c * dx - s * dy, py + s * dx + c * dy


def turn_mm(frame: dict[str, Any] | None, x: float, y: float, back: bool = False) -> tuple[float, float]:
    """``turn`` in mm."""
    if not frame:
        return x, y
    a, b = turn(frame, x / 1000, y / 1000, back)
    return a * 1000, b * 1000


def _part_name(d: dict[str, Any]) -> str | None:
    return (d.get("frame") or {}).get("part")


def piles_in(piles: list[dict[str, Any]], frame: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The piles at their places in a part's own axes (the same list without one)."""
    if not frame:
        return piles
    out = []
    for p in piles:
        moved = []
        for q in p.get("positions") or []:
            x, y = turn(frame, q["x"], q["y"])
            moved.append({**q, "x": round(x, 4), "y": round(y, 4)})
        out.append({**p, "positions": moved})
    return out


def _frame_words(frame: dict[str, Any]) -> str:
    px, py = frame["pivot_m"]
    return (
        f"Drawn in {frame.get('part') or 'the part'}'s own axes, as designed: the model's X, Y turned"
        f" {frame['rotation_deg']:+.1f}° about X {px:.3f}, Y {py:.3f} (m); the piles are set out on the pile"
        " layout plan"
    )


def _hosts(
    data: dict[str, Any],
) -> list[tuple[tuple[float, float, float, float], dict[str, Any] | None, int]]:
    """Each deck and beam's outline in its own axes (x0, x1, y0, y1 mm), its part (``frame``) and the part's
    place along the berth (0 for a straight one). A corner part's outline is run on to its corner's mitre
    where it stops just short of it (``_to_mitre``)."""
    out = []
    for b in data.get("beams") or []:
        if b.get("along") not in ("X", "Y") or b.get("start_m") is None or b.get("end_m") is None:
            continue
        c, w = (b.get("centre_m") or 0.0) * 1000, b.get("width_mm") or 0.0
        s0, s1 = sorted((b["start_m"] * 1000, b["end_m"] * 1000))
        bb = (c - w / 2, c + w / 2, s0, s1) if b["along"] == "Y" else (s0, s1, c - w / 2, c + w / 2)
        out.append((bb, b.get("frame"), _part_order(b)))
    for d in data.get("slabs") or []:
        bx = d.get("box_m") or {}
        if not bx.get("X") or not bx.get("Y"):
            continue
        (x0, x1), (y0, y1) = bx["X"], bx["Y"]
        out.append(((x0 * 1000, x1 * 1000, y0 * 1000, y1 * 1000), d.get("frame"), _part_order(d)))
    planes = corner_planes({o: fr for _, fr, o in out if fr})
    return [(_to_mitre(bb, fr, planes.get(o, []))[0], fr, o) for bb, fr, o in out]


def _part_order(d: dict[str, Any]) -> int:
    n = re.findall(r"\d+", _part_name(d) or "")
    return int(n[-1]) if n else 0


def _host_of(
    hosts: list[tuple[tuple[float, float, float, float], dict[str, Any] | None, int]], x: float, y: float
) -> tuple[int, float] | None:
    """The deck or beam a pile at x, y (plan, m) stands under, or else the nearest (its place in
    ``hosts``) and how far outside it the pile is (mm, 0 under it). On a corner berth a pile under two
    parts' boxes (they run past the corner) is the part's on whose side of the corner it stands."""
    planes = corner_planes({o: fr for _, fr, o in hosts if fr})
    best = None
    for k, (bb, fr, order) in enumerate(hosts):
        xf, yf = turn_mm(fr, x * 1000, y * 1000)
        gap = max(bb[0] - xf, xf - bb[1], bb[2] - yf, yf - bb[3], 0.0)
        wrong = any(_side((x * 1000, y * 1000), pl) < -1.0 for pl in planes.get(order, []))
        if best is None or (wrong, gap) < (best[2], best[1] - 1e-6):
            best = (k, gap, wrong)
    return None if best is None else (best[0], best[1])


Plane = tuple[tuple[float, float], tuple[float, float], float]  # point (mm), normal, keep the side: +1/-1


def corner_planes(frames: dict[int, dict[str, Any]]) -> dict[int, list[Plane]]:
    """Where each part of a corner berth stops, by its place along the berth: the line halving the turn at
    each of its corners (through the corner, square to the sum of the two parts' directions), with the
    side it keeps. Empty for a straight berth."""
    order = sorted(k for k in frames if frames[k])
    out: dict[int, list[Plane]] = {k: [] for k in order}
    for a, b in zip(order[:-1], order[1:], strict=True):
        fa, fb = frames[a], frames[b]
        run = fa.get("run_m") or [None, None]
        c = run[1] if run[1] is not None else fb["pivot_m"]
        da = (math.sin(math.radians(fa["rotation_deg"])), math.cos(math.radians(fa["rotation_deg"])))
        db = (math.sin(math.radians(fb["rotation_deg"])), math.cos(math.radians(fb["rotation_deg"])))
        n = (da[0] + db[0], da[1] + db[1])
        if math.hypot(*n) < 1e-9:
            continue
        at = (c[0] * 1000, c[1] * 1000)
        out[a].append((at, n, -1.0))
        out[b].append((at, n, 1.0))
    return out


MITRE_REACH_MM = 1_000.0  # a corner part's box stopping within this of its corner's mitre is run on to it
MITRE_TOL_MM = 100.0  # a pile whose centre is this near a corner's mitre stands under both parts' beams


def _to_mitre(
    bb: tuple[float, float, float, float], frame: dict[str, Any] | None, planes: list[Plane]
) -> tuple[tuple[float, float, float, float], float]:
    """A corner part's deck or beam box (x0, x1, y0, y1 mm, in its own axes) run on along its Y to the line
    halving the turn at each of its corners (``planes``: the part's, in the plan) across its whole width,
    where the box reaches that line somewhere across it or stops short of it by MITRE_REACH_MM at most (its
    designed extent is measured along the part, so it stops short of the mitre at one face): cut to the
    mitre afterwards, the two parts' outlines meet on it. And how far an end stops short of its mitre
    beyond that (mm, 0: none), left as it is (for a note). As it is without a frame."""
    if not frame or not planes:
        return bb, 0.0
    x0, x1, y0, y1 = bb
    a = math.radians(frame["rotation_deg"])
    c, s = math.cos(a), math.sin(a)
    short = 0.0
    for (px, py), (nx, ny), keep in planes:
        cx, cy = turn_mm(frame, px, py)
        mx, my = keep * (c * nx - s * ny), keep * (s * nx + c * ny)  # towards the kept side, in its axes
        if abs(my) < 1e-9:
            continue
        ys = [cy - (x - cx) * mx / my for x in (x0, x1)]  # where the mitre crosses the box's long sides
        if my < 0:  # the part keeps the side towards -Y: the corner is at its end
            if y1 < max(ys) and y1 >= min(ys) - MITRE_REACH_MM:
                y1 = max(ys)
            short = max(short, min(ys) - y1)
        else:  # the corner is at its start
            if y0 > min(ys) and y0 <= max(ys) + MITRE_REACH_MM:
                y0 = min(ys)
            short = max(short, y0 - max(ys))
    return (x0, x1, y0, y1), max(short, 0.0)


def _side(p: tuple[float, float], plane: Plane) -> float:
    (cx, cy), (nx, ny), keep = plane
    return keep * ((p[0] - cx) * nx + (p[1] - cy) * ny)


def clip_segment(
    a: tuple[float, float], b: tuple[float, float], planes: list[Plane]
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """The part of a-b (plan mm) on the kept side of every plane, or None."""
    for pl in planes:
        sa, sb = _side(a, pl), _side(b, pl)
        if sa < 0 and sb < 0:
            return None
        if sa < 0 or sb < 0:
            t = sa / (sa - sb)
            m = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
            a, b = (m, b) if sa < 0 else (a, m)
    return a, b


def clip_polygon(pts: list[tuple[float, float]], planes: list[Plane]) -> list[tuple[float, float]]:
    """A polygon (plan mm) cut to the kept side of every plane."""
    for pl in planes:
        out: list[tuple[float, float]] = []
        for i, a in enumerate(pts):
            b = pts[(i + 1) % len(pts)]
            sa, sb = _side(a, pl), _side(b, pl)
            if sa >= 0:
                out.append(a)
            if (sa >= 0) != (sb >= 0):
                t = sa / (sa - sb)
                out.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
        pts = out
        if not pts:
            break
    return pts


def _f(v: float | None, n: int = 2) -> str:
    return "" if v is None else f"{v:+.{n}f}"


def _mm(v: float) -> str:
    return f"{v:.0f}"


SIZES = (8, 10, 12, 16, 20, 25, 28, 32)  # the office bar families' size switches T8 ... T32


HOOKS = ("Hook", "Hook2", "Hook_Top", "Hook2_Top", "Hook_Bottom", "Hook2_Bottom")  # RFT_ADD's hook switches


def switches(d: float) -> list[dict[str, Any]] | None:
    """The size switches of the office's bar families (T8, T10 ... Yes/No): the one for ``d`` on. None:
    the families have no switch for that size (the drawing is then made with lines)."""
    if not any(abs(t - d) < 0.5 for t in SIZES):
        return None
    return [{**P(f"T{t}", n=1 if abs(t - d) < 0.5 else 0), "only": "yesno"} for t in SIZES]


def P(
    names: str, *, mm: float | None = None, n: int | None = None, text: str | None = None
) -> dict[str, Any]:
    """A family parameter to set: the first of ``names`` ("A|B") the family has, to a length (mm), a
    count or a text."""
    out: dict[str, Any] = {"names": names}
    if mm is not None:
        out["mm"] = round(mm, 1)
    if n is not None:
        out["n"] = int(n)
    if text is not None:
        out["text"] = text
    return out


class View:
    to_scale = True  # False: only tables, not drawn to a scale (no scale under the title)

    def __init__(
        self,
        name: str,
        title: str,
        scale: int,
        element: str,
        base: tuple[float, float] | None = (0.0, 0.0),
        base_text: str = "",
    ) -> None:
        self.name, self.heading, self.scale, self.element = name, title, scale, element
        self.items: list[dict[str, Any]] = []
        self.caption: list[str] = []
        self.base, self.base_text = base, base_text
        # Sheets (sheets.py): views of one ``group`` share sheets, in order; ``stack``: under the view before
        # it (in the same column) rather than beside it, as a pile's sections sit beside its elevation.
        self.group = ""
        self.stack = False
        # The check of the design this view shows (a deck's shear link zones: "shear"), for the note of a
        # check the design could not make (``_flagged``).
        self.shows = ""
        self._done = False

    def sub(self) -> View:
        """A scratch view at the same scale, for a family's fallback items."""
        return View(self.name, "", self.scale, self.element, None)

    def line(self, layer: str, a: tuple[float, float], b: tuple[float, float]) -> None:
        self.items.append({"type": "line", "layer": layer, "a": _pt(a), "b": _pt(b)})

    def rect(self, layer: str, a: tuple[float, float], b: tuple[float, float]) -> None:
        self.items.append({"type": "rect", "layer": layer, "a": _pt(a), "b": _pt(b)})

    def circle(self, layer: str, c: tuple[float, float], r: float) -> None:
        self.items.append({"type": "circle", "layer": layer, "c": _pt(c), "r": round(r, 1)})

    def bar(self, d: float, c: tuple[float, float]) -> None:
        self.items.append({"type": "bar", "layer": bar_key(d), "c": _pt(c), "d": d})

    def text(self, at: tuple[float, float], text: str, size: float = 1.0, rot: float = 0.0) -> None:
        """Text from ``at`` (its bottom left), ``rot`` degrees anticlockwise (90: reading upward)."""
        h = round(TEXT_MM * size * self.scale, 1)
        it = {"type": "text", "layer": "text", "at": _pt(at), "text": text, "h": h}
        if rot:
            it["rot"] = rot
        self.items.append(it)

    def title(self, at: tuple[float, float], words: str, scale: int | None = None) -> None:
        """An office title: the words underlined, "SCALE: 1 : n" under the line."""
        s = self.scale
        self.text(at, words, 1.6)
        length = 0.8 * TEXT_MM * 1.6 * s * len(words)
        self.line("dims", (at[0], at[1] - 0.8 * s), (at[0] + length, at[1] - 0.8 * s))
        self.text((at[0], at[1] - 4.0 * s), f"SCALE: 1 : {scale or s}", 1.0)

    def leader(
        self, tip: tuple[float, float], at: tuple[float, float], words: str, size: float = 1.0
    ) -> None:
        """A label at ``at`` (its bottom left) with a line under it and on to ``tip``, what it names."""
        s = self.scale
        width = 0.8 * TEXT_MM * size * s * len(words)
        y = at[1] - 0.4 * s
        near = (at[0] + width, y) if tip[0] > at[0] + width / 2 else (at[0], y)
        self.line("dims", (at[0], y), (at[0] + width, y))
        self.line("dims", near, tip)
        self.text(at, words, size)

    def merge(self, other: View, dx: float, dy: float) -> None:
        """Another drawing's items, moved by (dx, dy), into this one."""
        self.items += _moved(other.items, dx, dy)

    def family(
        self,
        family: str,
        at: tuple[float, float],
        params: list[dict[str, Any]],
        fallback: View,
        align: str = "origin",
        rot: float = 0.0,
        expect: tuple[float, float] | None = None,
    ) -> None:
        """An office detail family at ``at`` (its origin there, or with align "center" its extents centred
        there), ``params`` set; ``fallback`` holds the same as plain items. No family named: the items.
        ``expect``: its size across and up the view (mm); Revit turns one that comes out the other way."""
        if not family:
            self.items += fallback.items
            return
        self.items.append(
            {
                "type": "family",
                "layer": "zones",
                "family": family,
                "at": _pt(at),
                "rot": rot,
                "align": align,
                "params": params,
                "fallback": fallback.items,
                **({"expect_mm": [round(expect[0], 1), round(expect[1], 1)]} if expect else {}),
            }
        )

    def dim(self, a: tuple[float, float], b: tuple[float, float], off: float, text: str = "") -> None:
        """A linear dimension from a to b, its line ``off`` mm to the left of a->b (negative: right)."""
        length = math.dist(a, b)
        if length < 1.0:
            return
        # A Revit dimension shows the length: words round it ("ø1200", "13200 (OF 29551)") go as its prefix
        # and suffix; words that are not the length (a length drawn broken) as the fallback's lines and text.
        m = re.search(rf"(?<![\d.]){_mm(length)}(?![\d.])", text)
        revit = (
            {}
            if not text or text == _mm(length)
            else {"prefix": text[: m.start()], "suffix": text[m.end() :]}
            if m
            else {"as_lines": True}
        )
        ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        nx, ny = -uy, ux
        a2 = (a[0] + nx * off, a[1] + ny * off)
        b2 = (b[0] + nx * off, b[1] + ny * off)
        fb = self.sub()
        sgn = 1 if off >= 0 else -1
        gap, ext = 1.0 * self.scale * sgn, 1.5 * self.scale * sgn
        for p, q in ((a, a2), (b, b2)):
            fb.line("dims", (p[0] + nx * gap, p[1] + ny * gap), (q[0] + nx * ext, q[1] + ny * ext))
        fb.line("dims", a2, b2)
        t = 1.0 * self.scale  # 45° ticks
        for q in (a2, b2):
            fb.line(
                "dims",
                (q[0] - t * (ux + nx), q[1] - t * (uy + ny)),
                (q[0] + t * (ux + nx), q[1] + t * (uy + ny)),
            )
        words = text or _mm(length)
        h = TEXT_MM * self.scale
        mx, my = (a2[0] + b2[0]) / 2, (a2[1] + b2[1]) / 2
        if abs(uy) > abs(ux):  # upright: the text beside the line, away from the drawing
            outward = nx * sgn
            at = (
                (mx + 0.8 * self.scale, my)
                if outward > 0
                else (mx - 0.8 * self.scale - 0.8 * h * len(words), my)
            )
        else:
            at = (mx - 0.4 * h * len(words), my + 0.6 * self.scale)
        fb.text(at, words, 1.0)
        self.items.append(
            {
                "type": "dim",
                "layer": "dims",
                "a": _pt(a),
                "b": _pt(b),
                "off": round(off, 1),
                "text": words,
                "fallback": fb.items,
                **revit,
            }
        )

    def finish(self) -> None:
        """The base point, the frame round the drawing and the caption under it."""
        if self._done:
            return
        self._done = True
        s = self.scale
        n0 = len(self.items)
        if self.base is not None:
            bx, by = self.base
            r = 1.5 * s
            self.circle("zones", (bx, by), r)
            self.line("zones", (bx - 2 * r, by), (bx + 2 * r, by))
            self.line("zones", (bx, by - 2 * r), (bx, by + 2 * r))
            self.text((bx + 2 * r, by + r), "BP", 1.0)
        for it in self.items[n0:]:
            it["role"] = "bp"  # for copying in CAD; left off the sheets
        x0, y0, x1, y1 = box(self.items[:n0])
        m = 5 * s
        x0, y0, x1, y1 = x0 - m, y0 - m, x1 + m, y1 + m
        self.rect("zones", (x0, y0), (x1, y1))
        self.items[-1]["role"] = "frame"
        n1 = len(self.items)
        self.title((x0, y0 - 5 * s), self.heading.upper().replace(": ", " - "))
        for it in self.items[n1:]:
            it["role"] = "title"
        if not self.to_scale:  # tables only: no "SCALE: 1 : n" under the title
            self.items = [
                it
                for it in self.items
                if not (it.get("role") == "title" and str(it.get("text", "")).startswith("SCALE"))
            ]
        n1 = len(self.items)
        # Each caption line wrapped to the frame's width or the title's (40 characters at least).
        room = max(x1 - x0, 0.8 * TEXT_MM * 1.6 * s * len(self.heading), 0.8 * TEXT_MM * s * 40)
        lines = [(part, 1.0) for c in self.caption for part in _wrap(c, int(room / (0.8 * TEXT_MM * s)))]
        if self.base is not None:
            lines.append(
                (f"BP = base point to copy from: {self.base_text or 'the origin of this drawing'}", 1.0)
            )
        y = y0 - 11.5 * s
        for words, size in lines:
            y -= TEXT_MM * size * s
            self.text((x0, y), words, size)
            y -= 0.8 * TEXT_MM * s
        for it in self.items[n1:]:
            it["role"] = "caption"

    def as_dict(self) -> dict[str, Any]:
        self.finish()
        return {
            "name": self.name,
            "title": self.heading,
            "element": self.element,
            "scale": self.scale,
            "base": _pt(self.base) if self.base is not None else None,
            "caption": self.caption,
            "group": self.group or self.element,
            "stack": self.stack,
            "box": box(self.items),
            "items": self.items,
        }


def _moved(items: list[dict[str, Any]], dx: float, dy: float) -> list[dict[str, Any]]:
    out = []
    for it in items:
        it = dict(it)
        for k in ("a", "b", "c", "at"):
            if k in it:
                it[k] = [round(it[k][0] + dx, 1), round(it[k][1] + dy, 1)]
        if "fallback" in it:
            it["fallback"] = _moved(it["fallback"], dx, dy)
        out.append(it)
    return out


def _pt(p: tuple[float, float]) -> list[float]:
    return [round(p[0], 1), round(p[1], 1)]


def bar_key(d: float) -> str:
    return f"bar-{int(round(d))}"


def box(items: list[dict[str, Any]]) -> list[float]:
    """[x0, y0, x1, y1] around the items (text counted by an estimate of its length)."""
    xs: list[float] = []
    ys: list[float] = []
    for it in items:
        t = it["type"]
        if t in ("family", "dim"):
            b = box(it["fallback"])
            if b != [0.0, 0.0, 0.0, 0.0]:
                xs += [b[0], b[2]]
                ys += [b[1], b[3]]
        elif t in ("line", "rect"):
            xs += [it["a"][0], it["b"][0]]
            ys += [it["a"][1], it["b"][1]]
        elif t in ("circle", "bar"):
            r = it.get("r", it.get("d", 0) / 2)
            xs += [it["c"][0] - r, it["c"][0] + r]
            ys += [it["c"][1] - r, it["c"][1] + r]
        elif t == "text":
            w = 0.8 * it["h"] * len(it["text"])
            if abs(it.get("rot", 0) - 90) < 1:  # reading upward
                xs += [it["at"][0] - it["h"], it["at"][0]]
                ys += [it["at"][1], it["at"][1] + w]
            else:
                xs += [it["at"][0], it["at"][0] + w]
                ys += [it["at"][1], it["at"][1] + it["h"]]
    if not xs:
        return [0.0, 0.0, 0.0, 0.0]
    return [round(min(xs), 1), round(min(ys), 1), round(max(xs), 1), round(max(ys), 1)]


def layout(views: list[dict[str, Any]]) -> None:
    """Where each view goes in the one drawing of a run (``at``: added to its points, mm): side by
    side, a new row for each element and past ROW_WIDTH_MM."""
    x = y = row_h = 0.0
    last = None
    for v in views:
        x0, y0, x1, y1 = v["box"]
        w, h = x1 - x0, y1 - y0
        if x > 0 and (x + w > ROW_WIDTH_MM or v["element"] != last):
            x, y, row_h = 0.0, y - row_h - 2 * GAP_MM, 0.0
        v["at"] = [round(x - x0, 1), round(y - y1, 1)]
        x += w + GAP_MM
        row_h = max(row_h, h)
        last = v["element"]


# --- piles -------------------------------------------------------------------------------------------


def _letter(i: int) -> str:
    return chr(ord("A") + i) if i < 26 else f"A{i - 25}"


def _links_in(p: dict[str, Any], top: float | None, bottom: float | None) -> dict[str, Any] | None:
    """The tightest link zone over a cage's length (from top to bottom, m)."""
    zones = [
        z
        for z in p.get("link_zones") or []
        if z.get("spacing_mm")
        and (top is None or z["bottom_m"] is None or z["bottom_m"] < top)
        and (bottom is None or z["top_m"] is None or z["top_m"] > bottom)
    ]
    return min(zones, key=lambda z: z["spacing_mm"]) if zones else None


def _ring_label(rows: list[dict[str, Any]]) -> str:
    """The office's bar label: "26ø32+26ø25"."""
    return "+".join(f"{r['count']}ø{r['diameter_mm']}" for r in rows)


def _spiral_label(link: float, pitch: float | None) -> str:
    return f"SPIRAL ø{_mm(link)}" + (f" PITCH {_mm(pitch)}" if pitch else "")


def _pile_section(
    v: View, p: dict[str, Any], run: dict[str, Any], c: tuple[float, float], st: DrawingSettings
) -> None:
    """A cage's section centred at ``c``, as the office draws it at 1:25: the office Round Col family (pile,
    spiral, up to four rings of bars and its own labels), inner hoops and any further rings as items. Drawn
    with lines, leaders name the spiral (up on the left) and the rings (up on the right) and the diameter is
    written along a line across."""
    D, cover, link = p["diameter_mm"], p["cover_mm"], p["link_diameter_mm"]
    cx, cy = c
    s = v.scale
    h = TEXT_MM * s
    z = _links_in(p, run["top_m"], run["bottom_m"])
    pitch = z["spacing_mm"] if z else None
    rows = run["rows"]
    R = D / 2
    r_link = R - cover - link / 2

    def ring(w: View, row: dict[str, Any]) -> None:
        n = row["count"]
        for k in range(n):
            a = math.radians(row["first_bar_angle_deg"] + 360.0 * k / n)
            w.bar(
                row["diameter_mm"], (cx + row["radius_mm"] * math.cos(a), cy + row["radius_mm"] * math.sin(a))
            )

    def wide(words: str) -> float:
        return 0.8 * h * len(words)

    def bar_at(row: dict[str, Any], deg: float) -> tuple[float, float]:
        """The outer edge of the ring's bar nearest ``deg``, for a leader's tip."""
        step = 360.0 / row["count"]
        a = math.radians(row["first_bar_angle_deg"] + step * round((deg - row["first_bar_angle_deg"]) / step))
        rr = row["radius_mm"] + row["diameter_mm"] / 2
        return (cx + rr * math.cos(a), cy + rr * math.sin(a))

    in_family = rows[:4]
    fb = v.sub()
    fb.circle("concrete", c, R)
    fb.circle(bar_key(link), c, r_link)
    for row in in_family:
        ring(fb, row)
    # The family writes these itself; drawn with lines, leaders say them, as the office: the spiral up on
    # the left in two lines ("SPIRAL ø10" over "PITCH 150"), the rings up on the right.
    y_b = cy + R + 1.2 * s  # the labels' bottom line
    lines = [f"SPIRAL ø{_mm(link)}"] + ([f"PITCH {_mm(pitch)}"] if pitch else [])
    x_r = cx - 0.45 * R
    x_l = x_r - max(wide(t) for t in lines)
    for k, words in enumerate(reversed(lines)):
        fb.text((x_l, y_b + k * 1.4 * h), words)
    a = math.radians(125)
    fb.line("dims", (x_l, y_b - 0.4 * s), (x_r, y_b - 0.4 * s))
    fb.line("dims", (x_r, y_b - 0.4 * s), (cx + r_link * math.cos(a), cy + r_link * math.sin(a)))
    if rows:
        x = cx + 0.15 * R
        words = _ring_label(in_family)
        fb.line("dims", (x, y_b - 0.4 * s), (x + wide(words), y_b - 0.4 * s))
        fb.line("dims", (x, y_b - 0.4 * s), bar_at(rows[0], 70.0))
        fb.text((x, y_b), words)
    # The diameter along a line across (the office's "ø 1200"), ticked at the face, the words over the line.
    a = math.radians(25)
    u, n = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
    ext = R + 1.0 * s
    fb.line("dims", (cx - ext * u[0], cy - ext * u[1]), (cx + ext * u[0], cy + ext * u[1]))
    t = 0.7 * s
    for sg in (-1, 1):
        px, py = cx + sg * R * u[0], cy + sg * R * u[1]
        fb.line(
            "dims",
            (px - t * (u[0] + n[0]), py - t * (u[1] + n[1])),
            (px + t * (u[0] + n[0]), py + t * (u[1] + n[1])),
        )
    words = f"ø{_mm(D)}"
    fb.text(
        (cx - wide(words) / 2 * u[0] + 0.6 * s * n[0], cy - wide(words) / 2 * u[1] + 0.6 * s * n[1]),
        words,
        1.0,
        25.0,
    )
    if rows:
        r0 = rows[0]
        params = [
            P("DAR_WIDTH|DAR_DIAMETER|Diameter", mm=D),
            P("DAR_COVER", mm=cover),
            P("DAR_NO OF BARS", n=r0["count"]),
            P("DAR_BAR DIAMETER", mm=r0["diameter_mm"]),
            P("DAR_STIRRUP DIAMETER", mm=link),
            P("DAR_MAIN RFT", text=_ring_label(in_family)),
            P("DAR_STIRRUPS RFT", text=_spiral_label(link, pitch)),
        ]
        if pitch:
            params.append(P("DAR_STIRRUPS SPACING", mm=pitch))
        sw = switches(r0["diameter_mm"])
        params += sw or []
        for k in (2, 3, 4):
            row = rows[k - 1] if len(rows) >= k else None
            # LAYER<k>: the ring's bar count (or, if the family has it as Yes/No, whether it is there).
            if row:
                params.append(P(f"LAYER{k}", n=row["count"]))
            else:  # not there: only a Yes/No LAYER<k> is set (a count of 0 would break the family)
                params.append({**P(f"LAYER{k}", n=0), "only": "yesno"})
            if row:
                params.append(P(f"Layer{k}_BarDiameter", mm=row["diameter_mm"]))
        v.family(st.pile_section_family if sw is not None else "", c, params, fb)
    else:
        v.items += fb.items
    for hoop in run["inner_link_hoops_mm"]:
        v.circle(bar_key(link), c, hoop / 2)
    for row in rows[4:]:
        ring(v, row)
    if len(rows) > 4:
        v.leader(
            bar_at(rows[4], -30.0), (cx + R + 3 * s, cy - 0.6 * R), _ring_label(rows[4:]) + " (INNER)", 1.0
        )


def _pile_views(p: dict[str, Any], st: DrawingSettings) -> list[View]:
    """A pile's drawings as the office's piles sheet has them: the elevation at 1:50 at true levels (the host
    its head is built into, the bars of each cage with their laps and lengths, the spiral as fine lines at
    its pitch, level marks, section marks; a long plain length broken out so it fits an A1 sheet) and a
    section of each cage at 1:25, stacked in a column beside it (group "piles")."""
    import textwrap

    infill = p["part"] == "infill"
    el = p["element"] + (" infill" if infill else "")
    # The section marks' prefix, as the office's "MP1": the initials and the number ("Pile(1)": P1).
    code = "".join(w if w.isdigit() else w[0].upper() for w in re.findall(r"[A-Za-z]+|\d+", el)) or "P"
    D, cover, link = p["diameter_mm"], p["cover_mm"], p["link_diameter_mm"]
    head, toe = p["head_level_m"], p["toe_level_m"]
    HEAD, TOE = ("TOP OF INFILL", "BOTTOM OF INFILL") if infill else ("PILE HEAD", "PILE TOE")
    runs = p["runs"]
    # Where the top bars really end (the Clashes thread's connection to the slab or beam over the head):
    # drawn and marked from it, the first group of positions if they differ.
    groups = p.get("connections") or []
    conn = None
    if groups and groups[0].get("positions"):
        conn = (p["positions"][groups[0]["positions"][0]] or {}).get("connection")
    if conn and runs and len(conn.get("rows") or []) == len(runs[0]["rows"]):
        top_rows = [
            {
                **r,
                "bar_top_m": c["bar_top_m"],
                "bar_length_m": c["bar_length_m"],
                "leg_m": c.get("leg_m") or 0.0,
                "short_m": c.get("short_m") or 0.0,
            }
            for r, c in zip(runs[0]["rows"], conn["rows"], strict=True)
        ]
        runs = [{**runs[0], "rows": top_rows}] + runs[1:]
    else:
        conn = None
    bar_top = max((r["bar_top_m"] for run in runs for r in run["rows"]), default=head)
    through = _legs_through(runs[0]["rows"]) if runs else []  # inner L legs through outer bars, as detailed
    tops = [r["top_m"] for r in runs] + [head, bar_top]
    top = max(t for t in tops if t is not None)
    bottom = toe if toe is not None else min(r["bottom_m"] for r in runs)
    y_head = (head if head is not None else top) * 1000
    y_toe = bottom * 1000
    # A permanent steel casing (``design.export``'s ``casing``): its wall drawn outside the pile between its
    # levels (at least 0.5 mm on paper), marked and named; its thickness said where the design gives it.
    cas = p.get("casing") if not infill else None
    if cas and (cas.get("top_m") is None or cas.get("bottom_m") is None):
        cas = None
    c_lo = max(cas["bottom_m"] * 1000, y_toe) if cas else 0.0
    c_hi = cas["top_m"] * 1000 if cas else 0.0
    v = View(
        f"{el} - elevation",
        f"{el} - elevation",
        50,
        p["element"],
        (0.0, y_head),
        f"the {'infill' if infill else 'pile'}'s axis at its {'top' if infill else 'head'} "
        f"({_f(y_head / 1000)})",
    )
    v.group = "piles"
    s = v.scale
    h = TEXT_MM * s  # a label's height
    bulge = 2.4 * s  # how far the host's break lines stand out

    def wide(words: str) -> float:
        return 0.8 * h * len(words)

    # Bars as seen: every bar of a ring projected on the plane of the drawing; alternate cages set in by
    # two bar sizes so the laps show side by side. Worked out first: the L legs set the host's width.
    seen: list[tuple[str, float, float, float, float | None]] = []  # layer, x, bottom, top, L leg's end
    for j, run in enumerate(runs):
        shift = (j % 2) * 2 * max((r["diameter_mm"] for r in run["rows"]), default=0)
        for row in run["rows"]:
            leg = (row.get("leg_m") or 0.0) * 1000
            rr = row["radius_mm"] - shift
            for i in range(row["count"]):
                x = round(rr * math.cos(math.radians(row["first_bar_angle_deg"] + 360.0 * i / row["count"])))
                end = x * (1 + leg / rr) if leg and rr > 0 else None  # the leg turned outwards, as seen
                item = (
                    bar_key(row["diameter_mm"]),
                    x,
                    row["bar_bottom_m"] * 1000,
                    row["bar_top_m"] * 1000,
                    end,
                )
                if item not in seen:
                    seen.append(item)
    reach = max([D / 2] + [abs(e) for *_, e in seen if e is not None])

    # The host the pile is built into, broken off at the sides.
    soffit = y_head - st.pile_into_slab
    cap_top = max(bar_top * 1000 + 150, soffit + 1500)
    host, host_name = "CAPPING BEAM / DECK", ""
    if conn and conn.get("host_soffit_m") is not None and conn.get("host_top_m") is not None:
        soffit, cap_top = conn["host_soffit_m"] * 1000, conn["host_top_m"] * 1000
        host_name = conn["host"]
        host = f"{host_name.upper()} (SEE ITS {'PLAN' if conn.get('host_kind') == 'slab' else 'SECTION'})"
    w = max(D / 2 + 4 * s, reach + 2 * s)
    # A head under the host's soffit (the pile's design and its connection disagree on the levels) is drawn
    # where the data has it: the gap shows, and the drawing says to check it.
    gap = soffit - y_head if host_name and soffit - y_head > 25.0 else 0.0
    # A combi wall's infill stops with its tube: at the host's soffit when no king pile top level is set (as
    # its king pile elevation draws it). Its design's top inside the host (``high`` over the soffit) is said.
    tube = p.get("tube") if infill else None
    high = (
        y_head - soffit
        if tube and not tube.get("top_level_set") and host_name and y_head > soffit + 25.0
        else 0.0
    )
    y_top = y_head - high  # the pile's (the infill's) concrete drawn up to here
    warns = [f"CHECK: {HEAD} {_mm(gap)} BELOW SOFFIT"] if gap else []  # over the host, on the left
    raised = p.get("raised_m") or 0.0  # drawn this much higher than the model (``raised_note``)
    if high:
        warns = _top_level_lines(p["element"], soffit / 1000, raised)
    longer, longer_words = _raised_lines(p)
    joints_all = [j for j in p.get("construction_joints") or [] if j.get("level_m") is not None]
    joints = [j for j in joints_all if y_toe - 1 <= j["level_m"] * 1000 <= max(y_head, soffit) + 1]

    # A long pile is broken in its longest plain length (no bar end, lap, zone or joint), as the office
    # does, so the drawing stays within 500 mm on paper (an A1 sheet with its title and caption).
    g = 4 * s  # left between the two break lines
    top_y = cap_top + 1.0 * s + h + 1.4 * h * len(warns) + (1.4 * h if through else 0.0)
    need = (top_y - (y_toe - 4 * s - 2 * h)) - 500 * s
    brk: tuple[float, float] | None = None
    if need > 0:
        feats = {y_head, y_toe, soffit}
        for run in runs:
            feats |= {run["top_m"] * 1000, run["bottom_m"] * 1000}
            feats |= {r[k] * 1000 for r in run["rows"] for k in ("bar_top_m", "bar_bottom_m")}
        for zn in p.get("link_zones") or []:
            feats |= {zn[k] * 1000 for k in ("top_m", "bottom_m") if zn.get(k) is not None}
        if cas:
            feats |= {c_lo, c_hi}
        for j in joints:
            for x in j["additional"] + [{}]:
                half = (x.get("length_m") or 0.0) * 500
                feats |= {j["level_m"] * 1000 - half, j["level_m"] * 1000 + half}
        ys = sorted(f for f in feats if y_toe <= f <= min(y_head, soffit))
        if len(ys) > 1:
            a, b = max(zip(ys, ys[1:], strict=False), key=lambda ab: ab[1] - ab[0])
            cut = min(need + g, b - a - 60 * s)  # 30 mm on paper kept each side for the marks
            if cut >= 20 * s + g:
                brk = ((a + b - cut) / 2, (a + b + cut) / 2)
    lo, hi = brk if brk else (0.0, 0.0)
    drop = hi - lo - g if brk else 0.0

    def Y(y: float) -> float:
        """A level (mm, not in the break) where it is drawn: under the break, moved up."""
        return y + drop if brk and y <= lo + 1e-6 else y

    def vline(layer: str, x: float, y0: float, y1: float) -> None:
        """A line up the pile from level y0 to y1, broken at the break."""
        if brk and y0 < hi and y1 > lo:
            if y1 > hi:
                v.line(layer, (x, hi), (x, y1))
            if y0 < lo:
                v.line(layer, (x, y0 + drop), (x, lo + drop))
        else:
            v.line(layer, (x, Y(y0)), (x, Y(y1)))

    def heavy(x0: float, x1: float, y: float) -> None:
        """A heavy short line (a section mark's end), as close lines 0.8 mm deep on paper."""
        for k in range(5):
            dy = (k - 2) * 0.2 * s
            v.line("dims", (x0, y + dy), (x1, y + dy))

    # The host.
    if gap:
        v.line("concrete", (-w, soffit), (w, soffit))
    else:
        v.line("concrete", (-w, soffit), (-D / 2, soffit))
        v.line("concrete", (D / 2, soffit), (w, soffit))
    v.line("concrete", (-w, cap_top), (w, cap_top))
    # Its break lines at mid-height, or clear of a level marked inside it.
    inside = sorted(y for y in [y_top] + [j["level_m"] * 1000 for j in joints] if soffit < y < cap_top)
    ym = (soffit + cap_top) / 2
    if any(abs(y - ym) < 4.5 * s for y in inside):
        edges = [soffit] + inside + [cap_top]
        ym = sum(max(zip(edges, edges[1:], strict=False), key=lambda ab: ab[1] - ab[0])) / 2
    for sx in (-1, 1):
        x = sx * w
        v.line("concrete", (x, soffit), (x, ym - 3 * s))
        v.line("concrete", (x, ym - 3 * s), (x + sx * bulge, ym - 1 * s))
        v.line("concrete", (x + sx * bulge, ym - 1 * s), (x - sx * bulge, ym + 1 * s))
        v.line("concrete", (x - sx * bulge, ym + 1 * s), (x, ym + 3 * s))
        v.line("concrete", (x, ym + 3 * s), (x, cap_top))
    v.text((-w, cap_top + 1.0 * s), host)
    # The pile, from its toe to its head (into the host, or short of it), and its bars.
    vline("concrete", -D / 2, y_toe, y_top)
    vline("concrete", D / 2, y_toe, y_top)
    v.line("concrete", (-D / 2, Y(y_toe)), (D / 2, Y(y_toe)))
    v.line("concrete", (-D / 2, y_top), (D / 2, y_top))
    t_cas = max(float((cas or {}).get("thickness_mm") or 0.0), 0.5 * s)  # the casing's wall as drawn
    if cas and c_hi > c_lo:
        for sx in (-1, 1):
            vline("concrete", sx * (D / 2 + t_cas), c_lo, c_hi)
            for y in (c_lo, c_hi):
                v.line("concrete", (sx * D / 2, Y(y)), (sx * (D / 2 + t_cas), Y(y)))
    for key, x, yb, yt, end in seen:
        vline(key, x, yb, yt)
        if end is not None:
            v.line(key, (x, Y(yt)), (end, Y(yt)))
    if brk:  # the break lines across the pile
        for yb in (hi, hi - g):
            pts = [
                (-D / 2 - 1.5 * s, yb),
                (-0.6 * s, yb),
                (-0.2 * s, yb + s),
                (0.2 * s, yb - s),
                (0.6 * s, yb),
            ]
            pts.append((D / 2 + 1.5 * s, yb))
            for q0, q1 in zip(pts, pts[1:], strict=False):
                v.line("concrete", q0, q1)
    # The spiral: its front half at the pitch of each link zone, fine light lines behind the bars.
    r = D / 2 - cover - link / 2
    zones = []
    lines = 0
    for zn in p.get("link_zones") or []:
        sp, zt, zb = zn.get("spacing_mm"), zn.get("top_m"), zn.get("bottom_m")
        if not sp or zt is None or zb is None or zt <= zb:
            continue
        zones.append((sp, zt * 1000, zb * 1000))
        y, yb = (min(zt * 1000, y_top) if high else zt * 1000), zb * 1000
        while y - sp / 2 >= yb - 1e-6 and lines < 4000:
            if not (brk and y > lo and y - sp / 2 < hi):
                v.line("spiral", (-r, Y(y)), (r, Y(y - sp / 2)))
            y -= sp
            lines += 1

    # Left of the pile, the heights taken (drawn mm): a label goes where nothing else is.
    busy: list[tuple[float, float]] = [(soffit - 2 * s, top_y + 1 * s)]
    if brk:
        busy.append((hi - g - 1.5 * s, hi + 1.5 * s))

    def free(lo_t: float, hi_t: float, down: float, up: float) -> float:
        """The level nearest the middle of lo_t..hi_t (mm) whose drawn band (down below it, up above) meets
        nothing and is not in the break."""
        mid = (lo_t + hi_t) / 2
        tries = [mid + sg * k * s for k in range(int((hi_t - lo_t) / (2 * s)) + 2) for sg in (1, -1)]
        tries = [t for t in tries if lo_t <= t <= hi_t and not (brk and lo - s < t < hi + s)] or [mid]
        clear = (t for t in tries if all(Y(t) + up < b0 or Y(t) - down > b1 for b0, b1 in busy))
        return next(clear, tries[0])

    # Level marks on the left, clear of the host: a filled triangle on a line to the pile, the level
    # ("+2.06 CD") over the line and what it is under it; marks close together keep their words apart
    # (over the line, under it, or further out).
    levels: dict[int, list[str]] = {}
    if high:  # the infill and its tube stop at the soffit
        levels[round(y_top)] = ["TOP OF TUBE", f"{host_name.upper()} SOFFIT"]
    elif head is not None:
        levels[round(y_head)] = [HEAD]
    levels.setdefault(round(y_toe), []).append(TOE)
    if cas and c_hi > c_lo:
        levels.setdefault(round(c_hi), []).append("TOP OF STEEL CASING")
        levels.setdefault(round(c_lo), []).append("BOTTOM OF STEEL CASING")
    if gap:
        levels.setdefault(round(soffit), []).append("SOFFIT")
    for j in joints:
        words = levels.setdefault(round(j["level_m"] * 1000), [])
        words.append("CONSTRUCTION JOINT")
        for x in j["additional"]:
            if x.get("count") and x.get("diameter_mm"):
                words.append(
                    f"{x['count']}ø{_mm(x['diameter_mm'])} DOWELS"
                    + (f" L= {_mm(x['length_m'] * 1000)}" if x.get("length_m") else "")
                )
    marks = [(Y(lv), [f"{lv / 1000:+.2f} CD"] + ws) for lv, ws in sorted(levels.items(), reverse=True)]
    maxw = max(wide(t) for _, ts in marks for t in ts)
    x_t0 = -w - bulge - 1.0 * s - maxw - 1.6 * s  # the triangles' tips, the words right of them

    def block(xt: float, y: float, ts: list[str], mode: str) -> tuple[list[tuple[float, float]], tuple]:
        """Where a mark's words go (bottom lefts) and the box round them and its triangle."""
        x, n = xt + 1.6 * s, len(ts)
        if mode == "split":  # the level over the line, the rest under it
            at = [(x, y + 0.5 * s)] + [(x, y - 0.5 * s - (i + 1) * h - i * 0.4 * h) for i in range(n - 1)]
        elif mode == "above":
            at = [(x, y + 0.5 * s + (n - 1 - i) * 1.4 * h) for i in range(n)]
        else:
            at = [(x, y - 0.5 * s - (i + 1) * h - i * 0.4 * h) for i in range(n)]
        y0 = min([y - 0.3 * s] + [q[1] for q in at])
        y1 = max([y + 1.6 * s] + [q[1] + h for q in at])
        return at, (xt - 1.2 * s, y0, x + max(wide(t) for t in ts), y1)

    def meets(a: tuple, b: tuple) -> bool:
        return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

    def options(k: int) -> list[tuple[float, list[tuple[float, float]], tuple, tuple]]:
        """Where mark k may go, best first: its triangle's tip, its words, their box and its line's."""
        y, ts = marks[k]
        x_end = -w if soffit - 1 <= y <= cap_top + 1 else -D / 2
        up = marks[k - 1][0] - y if k else math.inf
        dn = y - marks[k + 1][0] if k + 1 < len(marks) else math.inf
        modes = ["split", "above", "below"]
        if dn < (len(ts) - 1) * 1.4 * h + h + 2.5 * s:
            modes = ["above", "split", "below"]
        elif up < h + (len(marks[k - 1][1]) - 1) * 1.4 * h + 2.5 * s:
            modes = ["below", "split", "above"]
        out = []
        for c in range(3):
            xt = x_t0 - c * (maxw + 4 * s)
            for m in modes:
                at, bx = block(xt, y, ts, m)
                out.append((xt, at, bx, (xt - 1.2 * s, y - 0.1 * s, x_end, y + 0.1 * s)))
        return out

    tries = [0]

    def arrange(k: int, boxes: list[tuple], rules: list[tuple]) -> list | None:
        """The marks from k on placed so that no words meet other words or a mark's line (searched)."""
        if k == len(marks):
            return []
        for o in options(k):
            tries[0] += 1
            if tries[0] > 3000:
                return None
            if any(meets(o[2], q) for q in boxes + rules) or any(meets(o[3], q) for q in boxes):
                continue
            rest = arrange(k + 1, boxes + [o[2]], rules + [o[3]])
            if rest is not None:
                return [o] + rest
        return None

    chosen = arrange(0, [], []) or [options(k)[0] for k in range(len(marks))]
    for (y, ts), (xt, at, bx, rule) in zip(marks, chosen, strict=True):
        busy.append((bx[1] - 0.5 * s, bx[3] + 0.5 * s))
        v.line("dims", (xt - 1.2 * s, y), (rule[2], y))
        for i in range(9):  # the triangle, filled with lines
            t = i / 8
            v.line("dims", (xt - 0.9 * s * t, y + 1.6 * s * t), (xt + 0.9 * s * t, y + 1.6 * s * t))
        v.line("dims", (xt, y), (xt - 0.9 * s, y + 1.6 * s))
        v.line("dims", (xt, y), (xt + 0.9 * s, y + 1.6 * s))
        for q, words in zip(at, ts, strict=True):
            v.text(q, words)
    for k, words in enumerate(warns):  # read down, over the host
        v.text((min(x_t0 - 1.2 * s, -w), cap_top + 1.0 * s + 1.4 * h * (len(warns) - k)), words)
    if through:  # over the host (and the head's warning)
        y = cap_top + 1.0 * s + 1.4 * h * (len(warns) + 1)
        v.text((min(x_t0 - 1.2 * s, -w), y), "CHECK: L LEGS RUN THROUGH OUTER BARS - SEE NOTE BELOW", 1.0)
    for j in joints:
        y = j["level_m"] * 1000
        v.line("dims", (-D / 2, Y(y)), (D / 2, Y(y)))
        for x in j["additional"]:
            rr, half = x.get("radius_mm"), x.get("length_m", 0) * 500
            if rr:
                for sx in (-1, 1):
                    vline(bar_key(x["diameter_mm"]), sx * rr, y - half, y + half)
    # Section marks, as the office's: a heavy short line each side of the pile, a fine one across, the
    # name on the left; each where its cage is alone (below the laps of the cage above, under the host).
    above = min(soffit, y_head) - 3 * s
    cut_at: list[float] = []  # each section's level (mm)
    for j, run in enumerate(runs):
        hi_r, lo_r = min(run["top_m"] * 1000, above), run["bottom_m"] * 1000
        if hi_r < lo_r + 4 * s:  # all of it in laps: its middle
            hi_r, lo_r = run["top_m"] * 1000, run["bottom_m"] * 1000
        cut_at.append(free(lo_r + 2 * s, hi_r - 2 * s, h, h) if hi_r - lo_r > 4 * s else (hi_r + lo_r) / 2)
        y = Y(cut_at[-1])
        above = min([above] + [rw["bar_bottom_m"] * 1000 for rw in run["rows"]])
        cut = f"{code}-{_letter(j)}"
        v.line("dims", (-D / 2 - 0.5 * s, y), (D / 2 + 0.5 * s, y))
        heavy(-D / 2 - 4 * s, -D / 2 - 0.5 * s, y)
        heavy(D / 2 + 0.5 * s, D / 2 + 4 * s, y)
        v.text((-D / 2 - 5 * s - wide(cut), y - h / 2), cut)
        busy.append((y - h, y + h))
    # The casing named on the left, beside it where nothing else is: "STEEL CASING" over its wall.
    if cas and c_hi > c_lo:
        words2 = _casing_label(cas)
        bw = max(wide(t) for t in words2)
        hi_c, lo_c = min(c_hi, soffit, y_head) - 2 * s, max(c_lo, y_toe) + 2 * s
        if hi_c > lo_c:
            down, up = 1.0 * s, (len(words2) - 1) * 1.4 * h + h + 1.0 * s
            y = Y(free(lo_c, hi_c, down, up))
            busy.append((y - down, y + up))
            x_r = -D / 2 - 2 * s
            for k, words in enumerate(words2):  # read down, the last line on the leader's line
                v.text((x_r - bw, y + (len(words2) - 1 - k) * 1.4 * h), words)
            v.line("dims", (x_r - bw, y - 0.4 * s), (x_r, y - 0.4 * s))
            v.line("dims", (x_r, y - 0.4 * s), (-D / 2 - t_cas / 2, y - 0.4 * s))
    # The spiral named on the left in each zone, where nothing else is: "SPIRAL ø12" over "PITCH 150".
    for sp, zt, zb in zones:
        words2 = [f"SPIRAL ø{_mm(link)}", f"PITCH {_mm(sp)}"]
        bw = max(wide(t) for t in words2)
        hi_z, lo_z = min(zt, soffit, y_head) - 4 * s, max(zb, y_toe) + 4 * s
        if hi_z < lo_z:
            continue
        down, up = 1.0 * s, 2.4 * h + 1.0 * s
        y = free(lo_z, hi_z, down, up)
        k = max(0, round((zt - y - sp / 8) / sp))  # the spiral line the leader points at
        while brk and lo < zt - k * sp - sp / 8 < hi:
            k += 1 if y < lo else -1
        tip = (-r / 2, Y(zt - k * sp - sp / 8))
        y = Y(y)
        busy.append((y - down, y + up))
        x_r = -D / 2 - 2 * s
        v.text((x_r - bw, y + 1.4 * h), words2[0])
        v.text((x_r - bw, y), words2[1])
        v.line("dims", (x_r - bw, y - 0.4 * s), (x_r, y - 0.4 * s))
        v.line("dims", (x_r, y - 0.4 * s), tip)
    # The run of each size of bar, as the office marks it on the right: a line over its length with
    # "26ø32" and "L= 8000" reading up beside it. Marks that would meet go further out; a line beside the
    # host stands clear of it.
    x0, step = D / 2 + 11.5 * s, 8.5 * s
    host_x = w + bulge + 1.0 * s
    cols: list[list[tuple[float, float]]] = []
    for run in runs:
        by_d: dict[float, list[dict[str, Any]]] = {}
        for row in run["rows"]:
            by_d.setdefault(row["diameter_mm"], []).append(row)
        for d, rs in sorted(by_d.items(), reverse=True):
            y0, y1 = min(r["bar_bottom_m"] for r in rs) * 1000, max(r["bar_top_m"] for r in rs) * 1000
            if brk and y0 < hi and y1 > lo:
                pieces = ([(y0 + drop, lo + drop)] if y0 < lo else []) + ([(hi, y1)] if y1 > hi else [])
            else:
                pieces = [(Y(y0), Y(y1))]
            n = sum(r["count"] for r in rs)
            length = max(r["bar_length_m"] for r in rs) * 1000
            # The legs of its rows, outer first (inner rows' longer: turned out lower).
            legs = sorted(
                {_mm((r.get("leg_m") or 0.0) * 1000) for r in rs if (r.get("leg_m") or 0) > 0}, key=float
            )
            short = max((r.get("short_m") or 0.0) for r in rs) * 1000  # under the host's top bars
            count = f"{n}ø{_mm(d)}"
            many = "S" if len(legs) > 1 else ""
            words = (
                f"L= {_mm(length)}"
                + (f" (L-BAR{many}, LEG{many} {'/'.join(legs)})" if legs else "")
                + (f" ({_mm(short)} SHORT OF ANCHORAGE)" if short >= 0.5 else "")
            )
            half = max(wide(count), wide(words)) / 2
            a, b = max(pieces, key=lambda pc: pc[1] - pc[0])
            ym = (a + b) / 2
            if ym + half > soffit - 1.0 * s:  # the words under the host
                ym = max(min(a + half, soffit), min(ym, soffit - 1.0 * s - half))
            band = (min(pieces[0][0], ym - half) - 2 * s, max(pieces[-1][1], ym + half) + 2 * s)
            beside = pieces[-1][1] > soffit - 1.0 * s
            col = 0
            while (beside and x0 + col * step < host_x) or (
                col < len(cols) and any(band[1] >= b0 and band[0] <= b1 for b0, b1 in cols[col])
            ):
                col += 1
            while len(cols) <= col:
                cols.append([])
            cols[col].append(band)
            x = x0 + col * step
            for pc in pieces:
                v.line(bar_key(d), (x, pc[0]), (x, pc[1]))
            v.text((x - 1.6 * s - h, ym - wide(count) / 2), count, 1.0, 90)
            v.text((x - 0.6 * s, ym - wide(words) / 2), words, 1.0, 90)
    v.dim((-D / 2, Y(y_toe)), (D / 2, Y(y_toe)), -4 * s, f"ø{_mm(D)}")
    n = p.get("count") or 1
    kind = "infills" if infill else "piles"
    caption = [f"{n} No. ø{_mm(D)} {kind}, cover {_mm(cover)}"]
    if conn:
        # Every pile counted: the group drawn, the others' top bars (their L legs, any shortfall), the rest.
        # Rows further in turn out lower (clashes.bar_ends): each row's leg and its level said.
        top_rows = runs[0]["rows"]
        legged = [(k, r) for k, r in enumerate(top_rows, 1) if (r.get("leg_m") or 0) > 0]
        # (rows of other sizes bend a few mm apart under the top bars; one set lower is 28 mm down at least)
        levels = [r["bar_top_m"] for _, r in legged]
        levels_differ = bool(levels) and max(levels) - min(levels) > 0.02
        caption.append(
            f"Top bars into the {conn['host']}: "
            + ("L bars, legs turned outwards" if conn.get("shape") == "L" else "straight")
            + (f" ({groups[0]['count']} of the {n} {kind})" if groups[0]["count"] < n else "")
            + (
                "; the rows further in lower, each under the legs outside it: "
                + ", ".join(
                    f"row {k} {r['count']}ø{_mm(r['diameter_mm'])} leg {_mm(r['leg_m'] * 1000)} at "
                    f"{_f(r['bar_top_m'])}"
                    for k, r in legged
                )
                if levels_differ
                else ""
            )
        )
        for g_ in groups[1:]:
            ls = ", ".join(
                f"{r['count']}ø{_mm(r['diameter_mm'])} L={_mm(r['bar_length_m'] * 1000)}"
                + (f" leg {_mm(r['leg_m'] * 1000)}" if (r.get("leg_m") or 0) > 0 else "")
                + (f" ({_mm(r['short_m'] * 1000)} short)" if (r.get("short_m") or 0) > 0 else "")
                for r in g_["rows"]
                if r.get("bar_length_m") is not None
            )
            shape = "L bars" if g_["shape"] == "L" else "straight"
            caption.append(f"{g_['count']} of the {n} {kind} into the {g_['host']} ({shape}): top bars {ls}")
        rest = len(p.get("positions") or []) - sum(g_["count"] for g_ in groups)  # with no connection
        if rest > 0:
            caption.append(
                f"{rest} of the {n} {kind}: no deck or beam found over the head in the model, top bars to"
                " be detailed (see the pile layout plan)"
            )
        if _short_words(conn):
            caption.append(_short_words(conn))
    if high:
        caption.append(
            f"{_top_level_note(p['element'], soffit / 1000, raised)}. Without it the infill was designed up"
            f" to {_f(y_head / 1000)}, {_mm(high)} above the {host_name} soffit {_f(soffit / 1000)}: drawn to"
            " the soffit, where the tube and the spiral stop; the bars run on into the beam for their"
            " anchorage, counted from the soffit"
        )
    if gap:
        caption.append(
            f"CHECK: the {HEAD.lower()} {_f(y_head / 1000)} is {_mm(gap)} below the {host_name} soffit "
            f"{_f(soffit / 1000)}: the pile's design and its connection take different levels; set the "
            "real soffit on the pile"
        )
    caption += longer_words
    for j in joints_all:
        words = "; ".join(x["label"] for x in j["additional"]) or "no additional bars"
        off = "" if j in joints else " (not on the pile: not drawn)"
        caption.append(f"CONSTRUCTION JOINT {j['level_m']:+.2f}: {words}{off}")
    if through:
        caption.append(
            "CHECK: as detailed, "
            + "; ".join(
                f"the L legs of row {a} at {_f(z)} run through the bars of row {b}" for a, b, z in through
            )
            + " (rings in line, the legs not one bar and the clear gap under the legs outside them: no room"
            " in the element over the head): stagger the rings, or turn those legs inwards, on the shop"
            " drawings"
        )
    if cas:
        caption.append(_casing_words(cas))
    twin = [_twin_words(p, i) for i, q in enumerate(p.get("positions") or []) if q.get("twins")]
    if twin:
        caption.append(f"CHECK: {TWIN_WORDS}: " + "; ".join(twin))
    _over(v, longer)
    # Each line wrapped to the drawing's width (its frame), or its title's.
    bx = box(v.items)
    room = max((bx[2] - bx[0]) / s + 10, 0.8 * TEXT_MM * 1.6 * len(v.heading))
    for line in caption:
        v.caption += textwrap.wrap(line, max(30, int(room / (0.8 * TEXT_MM))))
    out = [v]
    for j, run in enumerate(runs):
        cut = _letter(j)
        sv = View(f"{el} - section {cut}", f"{el} - section {cut}", 25, p["element"], None)
        sv.group, sv.stack = "piles", True
        _pile_section(sv, p, run, (0.0, 0.0), st)
        sv.caption += textwrap.wrap(
            f"{_ring_label(run['rows'])} from {_f(run['top_m'])} to {_f(run['bottom_m'])}", 40
        )
        if cas and c_lo - 1 <= cut_at[j] <= c_hi + 1:  # cut through the casing: drawn round the pile
            _casing_section(sv, cas, D)
            sv.caption += textwrap.wrap(_casing_words(cas, short=True), 40)
        out.append(sv)
    return out


def _top_level_lines(element: str, soffit_m: float, raised: float = 0.0) -> list[str]:
    """The drawing's note when a combi wall's king pile top level is not set: what to enter, and where (the
    model's level: the soffit drawn ``raised`` m higher, ``raised_note``)."""
    model = " (MODEL LEVEL)" if raised else ""
    return [
        "CHECK: KING PILE TOP LEVEL NOT SET:",
        f"ENTER {_f(soffit_m - raised)}{model} ON THE {element.upper()} ELEMENT",
    ]


def _top_level_note(element: str, soffit_m: float, raised: float = 0.0) -> str:
    """The caption's words for the same: the element's input to set, and to design it again."""
    soffit = f"the soffit in the model, drawn at {_f(soffit_m)}" if raised else "the soffit"
    return (
        f"CHECK: the king pile top level is not set: enter {_f(soffit_m - raised)} ({soffit}) as the"
        f' "Top level of the king pile" on the {element} element and design it again'
    )


def raised_note(by: float, walls: bool = False) -> str:
    """The sheets' note of a section whose structure was raised ``by`` (m) after the analysis (the bar file's
    ``raised_m``, ``design.export.pile_cages``): what is drawn higher than the model, and what is not.
    ``walls``: the section has diaphragm walls (their tops raised too)."""
    tops = (
        "PILES, KING PILES, SHEET PILES AND DIAPHRAGM WALLS" if walls else "PILES, KING PILES AND SHEET PILES"
    )
    return (
        f"THE DECK, THE BEAMS AND THE TOPS OF THE {tops} ARE DRAWN {by:+.2f} ABOVE THE LEVELS OF THE"
        " ANALYSIS MODEL (THE STRUCTURE WAS RAISED AFTER THE ANALYSIS). THE TOES, THE TIDE LEVELS, THE"
        " SEABED AND THE CORROSION ZONES ARE NOT RAISED."
    )


def _raised_check(by: float) -> str:
    """The CHECK line over a pile, king pile or wall drawn ``by`` (m) longer at its top than analysed."""
    return f"CHECK: DRAWN {_mm(by * 1000)} LONGER AT THE TOP THAN ANALYSED - SEE NOTE BELOW"


def _over(v: View, lines: list[str]) -> None:
    """Lines over everything drawn in the view, at its left (read down)."""
    if not lines or not v.items:
        return
    x0, _, _, y1 = box(v.items)
    s = v.scale
    for i, words in enumerate(lines):
        v.text((x0, y1 + 2 * s + (len(lines) - 1 - i) * 1.4 * TEXT_MM * s), words, 1.0)


def _raised_lines(p: dict[str, Any]) -> tuple[list[str], list[str]]:
    """A pile (or king pile) drawn longer at its top than analysed (its ``raised_m``, from
    ``design.export.pile_cages``): the drawing's CHECK line and the caption's words; none when it is drawn as
    analysed."""
    by = p.get("raised_m") or 0.0
    if by <= 0:
        return [], []
    mm = _mm(by * 1000)
    king = bool(p.get("tube")) and p.get("part") == "infill"
    what = (
        ["the tube", "the infill's top cage", "its spiral"]
        if king
        else ["the top cage", "its links"]
        + (["the casing top"] if (p.get("casing") or {}).get("raised") else [])
    )
    top = "head" if p.get("part") == "pile" and not king else "top"
    free = "king pile" if king else "pile"
    words = (
        f"CHECK: drawn {mm} longer at its top than analysed (the structure raised {_f(by)} after the"
        f" analysis): {', '.join(what[:-1])} and {what[-1]} run up to the raised {top}; the extra length of"
        f" free {free} above the seabed is not covered by the design"
    )
    # Top bars that the raise makes longer than a stock bar (as the beams' laps count it): as they really
    # end in the element over the head, else as the top run has them.
    rows = [r for g in p.get("connections") or [] for r in g.get("rows") or []]
    rows = rows or (p.get("runs") or [{}])[0].get("rows") or []
    long = [
        r["bar_length_m"]
        for r in rows
        if r.get("bar_length_m") is not None
        and r["bar_length_m"] * 1000 > STOCK_MM + 1
        and (r["bar_length_m"] - by) * 1000 <= STOCK_MM + 1
    ]
    if long:
        words += (
            f"; its top bars, L= {_mm(max(long) * 1000)}, are then longer than the {STOCK_MM / 1000:g} m"
            " stock bar: to be lapped or coupled"
        )
    return [_raised_check(by)], [words]


def _legs_through(rows: list[dict[str, Any]]) -> list[tuple[int, int, float]]:
    """A guard: where the L legs of a top run, turned outwards, still meet the bars of a row outside them
    (the inner row, the outer row, both counted from 1 outside, the leg's level m). ``clashes.bar_ends``
    sets each inner row's legs lower, under the legs outside them, so this finds only legs it could not
    set clear (a slab too thin) or a bar file made before: a leg in line with an outer row's bars (closer
    than their two radii round the outer ring), reaching it, and not clear in height of that row's end (its
    leg, or its top) by one bar and the clear gap between the rows (``clashes.leg_drop``)."""
    from .clashes import leg_drop, row_gap

    if any(r.get("radius_mm") is None or not r.get("count") for r in rows):
        return []
    gap = row_gap(rows)
    out = []
    for j, a in enumerate(rows):
        leg = (a.get("leg_m") or 0.0) * 1000
        if leg <= 0:
            continue
        for i, b in enumerate(rows):
            r_a, r_b = a["radius_mm"], b["radius_mm"]
            touch = (a["diameter_mm"] + b["diameter_mm"]) / 2
            if i == j or r_b <= r_a or r_a + leg < r_b - touch:
                continue
            if abs(a["bar_top_m"] - b["bar_top_m"]) * 1000 >= leg_drop(a, b, gap) - 1.5:
                continue  # under (or over) the outer row's leg or top, clear of it
            step, a0 = 360.0 / b["count"], a.get("first_bar_angle_deg") or 0.0
            b0 = b.get("first_bar_angle_deg") or 0.0
            near = min(
                abs((a0 + 360.0 * k / a["count"] - b0 + step / 2) % step - step / 2)
                for k in range(a["count"])
            )
            if math.radians(near) * r_b < touch:
                out.append((j + 1, i + 1, a["bar_top_m"]))
                break
    return out


def _casing_label(cas: dict[str, Any]) -> list[str]:
    """A casing's name on the drawings, line by line: "STEEL CASING", its wall and grade, and, for one that
    only takes away the crack width check (not designed with the pile), what it is for."""
    t = cas.get("thickness_mm")
    words = ["STEEL CASING", f"t= {_mm(t)} {cas.get('grade') or ''}".strip() if t else "t: CHECK"]
    return words + ([] if cas.get("structural") else ["(CRACK WIDTH ONLY)"])


def _casing_words(cas: dict[str, Any], short: bool = False) -> str:
    """A pile's steel casing in words: its levels, its wall, and what it does (or that the results do not
    give the wall: made before the design kept it)."""
    t, grade = cas.get("thickness_mm"), cas.get("grade") or ""
    words = f"Permanent steel casing from {_f(cas['bottom_m'])} to {_f(cas['top_m'])}"
    if cas.get("set_top_m") is not None and not short:  # set higher: cut at the pile head
        words += " (cut at the pile head)"
    if not t:
        if short:
            return words + ", wall: CHECK"
        return words + (
            ": CHECK its wall thickness and grade, not in these design results (made before the design kept"
            " them: design the pile again)"
        )
    words += f", t= {_mm(t)} mm {grade}".rstrip()
    if cas.get("structural"):
        return words
    if short:
        return words + ", for the crack width only"
    return words + ": no crack width check inside it; it is not counted in the pile's strength"


def _casing_section(v: View, cas: dict[str, Any], D: float) -> None:
    """The casing round a pile's section (centred at the origin): its outer face (at least 0.5 mm on paper
    out) and a label naming it under the section on the right, its line on to the casing."""
    s = v.scale
    h = TEXT_MM * s
    t = max(float(cas.get("thickness_mm") or 0.0), 0.5 * s)
    R = D / 2
    v.circle("concrete", (0.0, 0.0), R + t)
    label = _casing_label(cas)
    lines = [" ".join(label[:2])] + label[2:]  # "STEEL CASING t= 16 S355" over "(CRACK WIDTH ONLY)"
    a = math.radians(-60)
    tip = ((R + t / 2) * math.cos(a), (R + t / 2) * math.sin(a))
    x, y = 0.6 * R + 2 * s, -R - 4 * s  # the last line's bottom left
    width = max(0.8 * h * len(w) for w in lines)
    for k, words in enumerate(lines):  # read down, the last line on the leader's line
        v.text((x, y + (len(lines) - 1 - k) * 1.4 * h), words, 1.0)
    v.line("dims", (x, y - 0.4 * s), (x + width, y - 0.4 * s))
    v.line("dims", (x, y - 0.4 * s), tip)


# --- combi wall king pile ----------------------------------------------------------------------------

COMBI_KEEP_BELOW_INFILL = 3.0  # m of the steel-only tube drawn under the infill before a break
COMBI_KEEP_ABOVE_TOE = 2.0  # m drawn over the toe after it
COMBI_BREAK_GAP = 1.0  # m the break takes on the drawing
COMBI_MAX_HEIGHT_MM = 720.0  # on paper at 1:50 (an A0 sheet's height less its frame); taller: 1:100


def _combi_wide(v: View, words: str, size: float = 1.0) -> float:
    """The length of a text on the view (mm), as ``box`` estimates it."""
    return 0.8 * TEXT_MM * size * v.scale * len(words)


def _combi_dashed(v: View, layer: str, a: tuple[float, float], b: tuple[float, float]) -> None:
    """A hidden line as dashes, 3 mm on paper with 1.5 mm gaps (the drawings carry no line types)."""
    s = v.scale
    length = math.dist(a, b)
    if length < 1.0:
        return
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    t = 0.0
    while t < length - 1e-6:
        e = min(t + 3.0 * s, length)
        v.line(layer, (a[0] + ux * t, a[1] + uy * t), (a[0] + ux * e, a[1] + uy * e))
        t = e + 1.5 * s


def _combi_break(v: View, x0: float, x1: float, y: float) -> None:
    """A break line across from x0 to x1 at y, its zigzag in the middle."""
    s = v.scale
    xm = (x0 + x1) / 2
    pts = [(x0, y), (xm - 0.6 * s, y), (xm - 0.2 * s, y + 1.0 * s), (xm + 0.2 * s, y - 1.0 * s)]
    pts += [(xm + 0.6 * s, y), (x1, y)]
    for a, b in zip(pts[:-1], pts[1:], strict=True):
        v.line("concrete", a, b)


def _combi_zone_words(z: dict[str, Any], k: int) -> str:
    """A corrosion zone as the drawing names it: "SPLASH ZONE 4.5 mm", "SOIL ZONE (STEEL ONLY) 1.75 mm
    + 1.75 mm INSIDE"."""
    name = str(z.get("name") or "").strip()
    m = re.fullmatch(r"(.*?)\s*(\(.*\))?", name)
    base, paren = (m.group(1), m.group(2) or "") if m else (name, "")
    if not base:
        label = f"ZONE {k + 1}"
    elif base.lower().endswith("zone"):
        label = base.upper()
    else:
        label = f"{base.upper()} ZONE"
    label += f" {paren.upper()}" if paren else ""
    out, ins = z.get("outside_mm"), z.get("inside_mm")
    if out is None:
        return f"{label} (LOSS NOT GIVEN)"
    return f"{label} {out:g} mm" + (f" + {ins:g} mm INSIDE" if ins else "")


def _combi_views(p: dict[str, Any]) -> list[View]:
    """A combi wall's king pile in elevation along the wall, as the office's SC-401 draws its front king
    pile: the steel tube (outside diameter, its wall a double line) from the front beam soffit to its
    toe, broken where the steel-only length is long; the front beam over it, broken off at mid-span, with
    the infill bars running straight up into it; the infill cage to its bottom (each run's bars with
    "34ø32 L= ..." marks reading up beside them), the spiral; level marks; the corrosion zones as bands
    beside it with their losses; the sheet piles between the king piles dashed behind. Nothing for a pile
    that is not a combi wall's infill with its tube (``design.export.pile_cages``)."""
    t = p.get("tube") if p.get("part") == "infill" else None
    if not t or not t.get("diameter_mm") or not p.get("runs"):
        return []
    D = float(t["diameter_mm"])
    wall = float(t.get("thickness_mm") or 0.0)
    R, Ri = D / 2, D / 2 - wall
    Di, cover, link = p["diameter_mm"], p["cover_mm"], p["link_diameter_mm"]
    head = p.get("head_level_m")
    notes: list[str] = []  # what the results do not give, said on the drawing
    # The top bars as they really end in the front beam (the Clashes thread's connection), as the pile
    # sheet draws them.
    runs = p["runs"]
    groups = p.get("connections") or []
    conn = None
    if groups and groups[0].get("positions"):
        i = groups[0]["positions"][0]
        conn = (p["positions"][i] or {}).get("connection") if i < len(p["positions"]) else None
    if conn and len(conn.get("rows") or []) == len(runs[0]["rows"]):
        top_rows = [
            {**r, "bar_top_m": c["bar_top_m"], "bar_length_m": c["bar_length_m"]}
            for r, c in zip(runs[0]["rows"], conn["rows"], strict=True)
        ]
        runs = [{**runs[0], "rows": top_rows}] + runs[1:]
    soffit = (conn or {}).get("host_soffit_m")
    beam_top = (conn or {}).get("host_top_m")
    host = str((conn or {}).get("host") or "front beam")
    # The tube's top: the front beam soffit (the king pile top level when it is set on the element).
    if t.get("top_level_set") and head is not None:
        top = head
    elif soffit is not None:
        top = soffit
    elif head is not None:
        top = head
        notes.append("Front beam soffit not in the results: the tube is drawn up to the pile head")
    else:
        return []
    # The host is drawn where its connection has it, the tube's top where the element has it: they can
    # differ (a king pile top level set), a tube top under the soffit (``gap``, mm) to be checked.
    base = soffit if soffit is not None else top
    gap = (base - top) * 1000 if base - top > 0.025 else 0.0
    bottom = t.get("infill_bottom_m")
    if bottom is None:
        bottom = min(r["bottom_m"] for r in runs)
    toe = t.get("toe_m")
    if toe is not None and toe > bottom + 1e-6:
        notes.append(
            f"Tube toe {toe:+.2f} above the infill bottom in the results: drawn to the infill bottom"
        )
        toe = bottom
    if toe is None:
        notes.append("Tube toe level not in the results: the tube is drawn broken off below the infill")
    elif "0.5 m" in str(t.get("toe_from") or ""):
        notes.append(f"Tube toe {toe:+.2f} from the tube's results in 0.5 m bands")
    toe_draw = toe if toe is not None else bottom - COMBI_KEEP_BELOW_INFILL
    sp = t.get("sheet_piles") or None
    sp_toe = (sp or {}).get("toe_m")
    if sp and sp_toe is None:
        notes.append(f"Sheet pile toe not in the results ({sp.get('element') or 'sheet piles'})")
    zones = [z for z in t.get("zones") or [] if isinstance(z, dict)]

    # A break in the steel-only length where it is long: the widest stretch with nothing marked in it.
    keep = sorted(
        {bottom, toe_draw}
        | {
            z["bottom_m"]
            for z in zones
            if z.get("bottom_m") is not None and toe_draw < z["bottom_m"] < bottom
        }
        | ({sp_toe} if sp_toe is not None and toe_draw < sp_toe < bottom else set()),
        reverse=True,
    )
    brk = None
    for hi, lo in zip(keep[:-1], keep[1:], strict=True):
        b0, b1 = hi - COMBI_KEEP_BELOW_INFILL, lo + COMBI_KEEP_ABOVE_TOE
        if b0 - b1 > 4.0 and (brk is None or b0 - b1 > brk[0] - brk[1]):
            brk = (b0, b1)

    def Y(level: float) -> float:
        """A level (m) on the drawing (mm): true over the break, moved up by what it leaves out under it."""
        if brk is None or level >= brk[0]:
            return level * 1000
        if level <= brk[1]:
            return (level + brk[0] - brk[1] - COMBI_BREAK_GAP) * 1000
        return (brk[0] - (brk[0] - level) / (brk[0] - brk[1]) * COMBI_BREAK_GAP) * 1000

    def pieces(hi: float, lo: float) -> list[tuple[float, float]]:
        """hi..lo (m) as drawn: in two where the break cuts it."""
        if brk is None or lo >= brk[0] or hi <= brk[1]:
            return [(hi, lo)] if hi > lo else []
        return [(a, b) for a, b in ((hi, max(lo, brk[0])), (min(hi, brk[1]), lo)) if a > b]

    def vline(layer: str, x: float, hi: float, lo: float, dashed: bool = False) -> None:
        for a, b in pieces(hi, lo):
            (_combi_dashed if dashed else View.line)(v, layer, (x, Y(a)), (x, Y(b)))

    bar_top = max((r["bar_top_m"] for run in runs for r in run["rows"]), default=top)
    if beam_top is None or beam_top <= base:
        beam_top = None
    cap_top = beam_top if beam_top is not None else max(bar_top + 0.15, base + 1.5)
    height = (Y(cap_top) - Y(toe_draw)) / 50
    scale = 50 if height <= COMBI_MAX_HEIGHT_MM else 100
    el = p["element"]
    v = View(
        f"{el} - elevation",
        f"{el} - king pile elevation",
        scale,
        el,
        (0.0, Y(top)),
        f"the king pile's axis at the top of the tube ({_f(top)})",
    )
    v.group = "piles"  # beside the piles on the piles sheets, as the office's SC-401
    s = v.scale
    h = TEXT_MM * s  # a text's height
    spacing = t.get("spacing_m")
    # Drawn to mid-way to the next king pile (no further than 2 m past the tube).
    half = min(max(R + 300.0, spacing * 500 if spacing else R + 900.0), R + 2000.0)

    # The front beam over the tube, broken off at mid-span each side; a tube short of its soffit closed.
    yb, yt = Y(base), Y(cap_top)
    if gap:
        v.line("concrete", (-half, yb), (half, yb))
        v.line("concrete", (-R, Y(top)), (R, Y(top)))
    else:
        v.line("concrete", (-half, yb), (-R, yb))
        v.line("concrete", (R, yb), (half, yb))
    v.line("concrete", (-half, yt), (half, yt))
    for sx in (-1, 1):
        x, ym = sx * half, (yb + yt) / 2
        v.line("concrete", (x, yb), (x, ym - 150))
        v.line("concrete", (x, ym - 150), (x + sx * 120, ym - 50))
        v.line("concrete", (x + sx * 120, ym - 50), (x - sx * 120, ym + 50))
        v.line("concrete", (x - sx * 120, ym + 50), (x, ym + 150))
        v.line("concrete", (x, ym + 150), (x, yt))
    v.text((-half, yt + 1.0 * s), f"{host.upper()} (SEE ITS SECTION)", 1.0)
    unset = not t.get("top_level_set") and head is not None and head > base + 0.025  # designed into the host
    short = _short_words(conn) if conn else ""
    warns = [f"CHECK: TOP OF TUBE {_mm(gap)} BELOW SOFFIT"] if gap else []
    warns += ["CHECK: INFILL BARS SHORT OF ANCHORAGE"] if short else []
    raised = p.get("raised_m") or 0.0  # drawn this much higher than the model (``raised_note``)
    warns += _top_level_lines(p["element"], base, raised) if unset else []
    longer, longer_words = _raised_lines(p)
    for k, words in enumerate(warns):  # over the host's name, read down
        v.text((-half, yt + 1.0 * s + 0.8 * h + 0.6 * h + (len(warns) - 1 - k) * 1.4 * h), words)
    # The tube: both faces of its wall each side, from the soffit to the toe.
    for x in sorted({-R, -Ri, Ri, R}):
        if x:
            vline("concrete", x, top, toe_draw)
    if toe is not None:
        v.line("concrete", (-R, Y(toe)), (R, Y(toe)))
    else:
        _combi_break(v, -R - 2 * s, R + 2 * s, Y(toe_draw))
        v.text((R + 3 * s, Y(toe_draw) - 0.5 * h), "TUBE TOE: NOT IN THE RESULTS", 1.0)
    if brk is not None:
        for lv in brk:
            _combi_break(v, -R - 2 * s, R + 2 * s, Y(lv))
    v.line("concrete", (-Ri, Y(bottom)), (Ri, Y(bottom)))  # the infill's bottom
    # The sheet piles between the king piles, dashed behind: to their toe, up to the beam soffit.
    sp_top = top if (sp or {}).get("top_m") is None else min(sp["top_m"], top)
    if sp and sp_toe is not None and sp_toe < top:
        for sx in (-1, 1):
            vline("concrete", sx * half, sp_top, sp_toe, dashed=True)
            _combi_dashed(v, "concrete", (sx * R, Y(sp_toe)), (sx * half, Y(sp_toe)))

    # The infill bars as seen, every bar of a ring on the plane of the drawing; alternate cages set in by
    # two bar sizes so the laps show side by side. Each run's bars of a size marked on the right.
    marks_x = half + 5 * s
    reach = marks_x
    for j, run in enumerate(runs):
        shift = (j % 2) * 2 * max((r["diameter_mm"] for r in run["rows"]), default=0)
        for row in run["rows"]:
            n = max(int(row["count"]), 1)
            xs = sorted(
                {
                    round(
                        (row["radius_mm"] - shift)
                        * math.cos(math.radians(row["first_bar_angle_deg"] + 360.0 * i / n))
                    )
                    for i in range(n)
                }
            )
            for x in xs:
                v.line(bar_key(row["diameter_mm"]), (x, Y(row["bar_bottom_m"])), (x, Y(row["bar_top_m"])))
        by_d: dict[float, list[dict[str, Any]]] = {}
        for row in run["rows"]:
            by_d.setdefault(row["diameter_mm"], []).append(row)
        for k, (d, rs) in enumerate(sorted(by_d.items(), reverse=True)):
            x = marks_x + ((j % 2) * len(by_d) + k) * 9 * s
            y0, y1 = Y(min(r["bar_bottom_m"] for r in rs)), Y(max(r["bar_top_m"] for r in rs))
            v.line(bar_key(d), (x, y0), (x, y1))
            count = f"{sum(r['count'] for r in rs)}ø{_mm(d)}"
            lengths = [r["bar_length_m"] for r in rs if r.get("bar_length_m") is not None]
            words = f"L= {_mm(max(lengths) * 1000)}" if lengths else ""
            ym = (y0 + y1) / 2 - 0.5 * _combi_wide(v, max(count, words, key=len))
            v.text((x - 0.4 * s, ym), count, 1.0, 90)
            if words:
                v.text((x + 0.5 * s + h, ym), words, 1.0, 90)
            reach = max(reach, x + 0.5 * s + h)
    # The spiral, drawn light: its front half, one line a pitch, from the soffit (where it stops with the
    # tube) down the infill.
    r_link = Di / 2 - cover - link / 2
    spirals = []
    lines = 0
    for zn in p.get("link_zones") or []:
        pitch, zt, zb = zn.get("spacing_mm"), zn.get("top_m"), zn.get("bottom_m")
        if not pitch or zt is None or zb is None:
            continue
        zt, zb = min(zt, top), max(zb, bottom)
        if zt <= zb:
            continue
        spirals.append((pitch, zt, zb))
        y = zt * 1000
        while y - pitch / 2 >= zb * 1000 - 1e-6 and lines < 4000:
            v.line("spiral", (-r_link, Y(y / 1000)), (r_link, Y((y - pitch / 2) / 1000)))
            y -= pitch
            lines += 1

    # Level marks on the left, as the pile sheets: a filled triangle on a line to the king pile, the level
    # over it ("+1.90 CD") and what it is under it.
    marks: dict[float, tuple[list[str], float]] = {}

    def mark(level: float, words: list[str], x_to: float) -> None:
        ws, x0 = marks.get(round(level, 3), ([], -1e12))
        marks[round(level, 3)] = (ws + words, max(x0, x_to))  # the line on to the nearer of the two

    if beam_top is not None:
        mark(beam_top, ["TOP OF " + host.upper()], -half)
    if abs(base - top) < 0.005:
        mark(top, ["TOP OF TUBE", f"{host.upper()} SOFFIT"], -half)
    elif abs(base - top) < 0.15:  # close: one mark, the soffit's level in its words
        mark(top, ["TOP OF TUBE", f"{host.upper()} SOFFIT {base:+.2f}"], -half)
    else:
        mark(base, [f"{host.upper()} SOFFIT"], -half)
        mark(top, ["TOP OF TUBE"], -R)
    if sp and sp_toe is not None and sp_toe < top:
        mark(sp_toe, ["TOE OF SHEET PILES"], -half)
    mark(bottom, ["BOTTOM OF CONCRETE INFILL"], -R)
    if toe is not None:
        mark(toe, ["TOE OF TUBE"], -R)
    words_w = max(_combi_wide(v, w) for lv, (ws, _) in marks.items() for w in [f"{lv:+.2f} CD", *ws])
    x_t = -half - 4 * s - words_w - 1.6 * s  # the triangles' tips
    busy: list[tuple[float, float]] = [(Y(min(top, base)) - 2 * s, Y(cap_top) + 3 * s)]  # taken on the left
    low = math.inf  # the foot of the mark above
    for lv in sorted(marks, reverse=True):
        ws, x_to = marks[lv]
        y = Y(lv)
        y_text = min(y, low - 1.0 * s - 0.5 * s - h)  # under the mark above where they would meet
        low = y_text - 0.5 * s - len(ws) * 1.4 * h
        v.line("dims", (x_t - 1.2 * s, y), (x_to, y))
        for k in range(9):  # the triangle, filled with lines
            f = k / 8
            v.line("dims", (x_t - 0.9 * s * f, y + 1.6 * s * f), (x_t + 0.9 * s * f, y + 1.6 * s * f))
        v.line("dims", (x_t, y), (x_t - 0.9 * s, y + 1.6 * s))
        v.line("dims", (x_t, y), (x_t + 0.9 * s, y + 1.6 * s))
        v.text((x_t + 1.6 * s, y_text + 0.5 * s), f"{lv:+.2f} CD")
        for i, wd in enumerate(ws):
            v.text((x_t + 1.6 * s, y_text - 0.5 * s - (i + 1) * h - i * 0.4 * h), wd)
        busy.append((low, max(y + 1.6 * s, y_text + 0.5 * s + h)))

    def free(want: float, up: float, down: float) -> float:
        """The height nearest ``want`` whose band (up above it, down below) meets nothing on the left."""
        for k in range(400):
            for y in (want - k * 0.5 * s, want + k * 0.5 * s):
                if all(y + up < b0 or y - down > b1 for b0, b1 in busy):
                    busy.append((y - down, y + up))
                    return y
        return want

    x_r = x_t - 1.6 * s  # the labels on the left end here
    lefts = [x_t - 1.2 * s]

    def label(tip: tuple[float, float], want: float, words: str) -> None:
        y = free(want, h + 0.8 * s, 1.2 * s)
        at = (x_r - _combi_wide(v, words), y)
        v.leader(tip, at, words)
        lefts.append(at[0])

    weld = _combi_weld()
    if weld:
        y = Y(top - 0.4)
        label((-Ri, y), y - 2 * s - h, f"WELD {weld[0]} {weld[1]:g} mm FILLET (BARS TO TUBE)")
    for pitch, zt, zb in spirals:
        y = Y(max(zt - 2.5, (zt + zb) / 2))
        label((-r_link * 0.6, y), y - h, _spiral_label(link, pitch))
    if sp and sp_toe is not None and sp_toe < top:
        y = Y((sp_top + sp_toe) / 2)
        words = " ".join(f"{sp.get('section') or ''} SHEET PILES (BEHIND)".split())
        label((-(R + half) / 2, y - 2 * s), y, words)
    y = Y(bottom + 1.5)
    label((-Ri * 0.5, y), y + 2 * s, f"CONCRETE INFILL TO {bottom:+.2f}")
    grade = f" {t['grade']}" if t.get("grade") else ""
    lv = bottom - min(1.5, (bottom - toe_draw) / 2) if bottom - toe_draw > 0.5 else (top + bottom) / 2
    label((-R, Y(lv)), Y(lv) + 2 * s, f"STEEL TUBE ø{_mm(D)} x {wall:g}{grade}")

    # The corrosion zones as bands on the right, each with its loss and levels beside it.
    x_b = reach + 8 * s
    bands = []
    for k, z in enumerate(zones):
        hi = top if z.get("top_m") is None else min(z["top_m"], top)
        last_zone = z.get("bottom_m") is None or k == len(zones) - 1  # it runs on to the toe
        lo = toe_draw if last_zone else max(z["bottom_m"], toe_draw)
        if hi > lo + 1e-6:
            bands.append((hi, lo, z, k))
    if bands:
        v.text((x_b, Y(top) + 2 * s), "CORROSION ZONES (LOSS OF TUBE WALL)", 1.0)
        low = Y(top) + 1.0 * s
        for hi, lo, z, k in bands:
            for a, b in pieces(hi, lo):
                v.rect("zones", (x_b, Y(a)), (x_b + 3 * s, Y(b)))
            ym = (Y(hi) + Y(lo)) / 2
            y = min(ym + 0.1 * h, low - 1.0 * s - h)  # the first line's foot, under the one above
            v.text((x_b + 5 * s, y), _combi_zone_words(z, k), 1.0)
            v.text((x_b + 5 * s, y - h - 0.6 * s), f"{hi:+.2f} TO {lo:+.2f} CD", 1.0)
            if ym - y > 3 * s:  # pushed down from its band: a line to it
                v.line("dims", (x_b + 3 * s, ym), (x_b + 4.6 * s, y + 0.3 * h))
            low = y - h - 0.6 * s

    # Lengths on the far left: the filled length and the tube alone under it (its own length written where
    # it is broken); the tube's diameter at the toe.
    x_d = min(lefts) - 4 * s
    v.dim((x_d + 2 * s, Y(top)), (x_d + 2 * s, Y(bottom)), -2 * s)
    if toe is not None and bottom - toe > 0.01:
        v.dim((x_d + 2 * s, Y(bottom)), (x_d + 2 * s, Y(toe)), -2 * s, _mm((bottom - toe) * 1000))
    v.dim((-R, Y(toe_draw)), (R, Y(toe_draw)), -4 * s, f"ø {_mm(D)}")

    n = p.get("count") or 1
    v.caption.append(
        f"{n} No. king piles: steel tube ø{_mm(D)} x {wall:g}{grade}, top {_f(top)} "
        + ("(the king pile top level set on the element)" if t.get("top_level_set") else f"({host} soffit)")
        + (f", toe {_f(toe)} CD" if toe is not None else ", toe not given")
        + (f", {spacing:.2f} m apart" if spacing else "")
    )
    v.caption.append(
        f"Concrete infill ø{_mm(Di)} (designed as a pile) from the top down to {_f(bottom)}, the tube alone "
        f"below; cage sections: see the {el} infill pile sheet"
    )
    stop = "its soffit" if abs(base - top) < 0.005 else f"the top of the tube {_f(top)}"
    if base - top <= -0.005:
        stop += f", {_mm((top - base) * 1000)} into it"
    v.caption.append(
        f"Infill bars straight up into the {host}; the spiral and the tube stop at {stop}"
        + (f"; bars welded to the tube, {weld[0]} {weld[1]:g} mm fillet welds" if weld else "")
    )
    if gap:
        v.caption.append(
            f"CHECK: the top of the tube {_f(top)} is {_mm(gap)} below the {host} soffit {_f(base)}: the"
            " king pile's top level and its connection take different levels; set the real soffit or the"
            " king pile top level on the element"
        )
    if short:
        v.caption.append(short)
    if unset:
        v.caption.append(
            f"{_top_level_note(p['element'], base, raised)}. Without it the infill was designed up to"
            f" {_f(head)}, {_mm((head - base) * 1000)} above the {host} soffit {_f(base)}: the tube and the"
            " spiral drawn to the soffit"
        )
    if bands:
        v.caption.append(
            "Corrosion: loss of the tube wall over the design life, outside (and inside where it is empty)"
        )
    if sp:
        levels = [f"{w} {_f(x)}" for w, x in (("top", sp.get("top_m")), ("toe", sp_toe)) if x is not None]
        v.caption.append(
            " ".join(f"Sheet piles {sp.get('section') or ''}".split())
            + f" ({sp.get('element') or 'sheet pile wall'}) between the king piles, dashed"
            + (f": {', '.join(levels)} CD in the results" if levels else "")
        )
    _over(v, longer)
    v.caption += longer_words
    if t.get("corroded_through"):
        notes.append("The tube is corroded through over the design life (see the combi wall's design)")
    twin = [_twin_words(p, i) for i, q in enumerate(p.get("positions") or []) if q.get("twins")]
    if twin:
        notes.append(f"{TWIN_WORDS[0].upper()}{TWIN_WORDS[1:]}: " + "; ".join(twin))
    v.caption += [f"Note: {x}" for x in notes]
    return [v]


def _combi_weld() -> tuple[str, float] | None:
    """The weld of the infill bars to the tube (electrode, fillet leg in mm), from the Clashes settings'
    defaults (the office's E70XX filler, a 16 mm leg); None when the bars are not welded."""
    from .project import WeldSettings

    w = WeldSettings()
    if not w.welded:
        return None
    return f"E{round(w.filler_fu / 6.894757):d}XX", w.leg  # the filler's strength in ksi


# --- beams -------------------------------------------------------------------------------------------


def _beam_views(
    b: dict[str, Any], st: DrawingSettings, piles: list[dict[str, Any]] | None = None
) -> list[View]:
    """The beam's cross-section A-A as the office draws it (SC-502): the concrete, the links (the office's
    Rebar_51 closed links), every bar cut, a leader to each group of bars and to the links, the cover,
    the overall sizes and the levels of the top and the soffit."""
    W, H, cover = b["width_mm"], b["depth_mm"], b["cover_mm"] or 0
    el = b["element"]
    v = View(
        f"{el} - section",
        f"{el}: section A-A",
        25,
        el,
        (0.0, H / 2),
        "the top of the beam on its centre line",
    )
    v.group = "beams"
    v.stack = bool(_beam_parts(b))  # under the elevation that marks it
    v.rect("concrete", (-W / 2, -H / 2), (W / 2, H / 2))
    links = b.get("links") or {}
    phi = links.get("diameter_mm")
    legs = int(links.get("legs") or 2)
    if phi:
        # The legs evenly across the beam: the outer link on the outer two, a closed link (the office's
        # Rebar_51) on each further pair inside it, and a single tie on a middle leg left over.
        e = cover + phi / 2
        n = max(legs, 2)
        xs = [-W / 2 + e + i * (W - 2 * e) / (n - 1) for i in range(n)]
        sw = switches(phi)
        for j in range(n // 2):
            x0, x1 = xs[j], xs[n - 1 - j]
            a, bb = x1 - x0 + phi, H - 2 * cover  # every closed link round the top and bottom bars
            fb = v.sub()
            fb.rect(bar_key(phi), (x0, -H / 2 + e), (x1, H / 2 - e))
            params = [P("DAR_A", mm=a), P("DAR_B", mm=bb), P("DAR_BAR DIAMETER", mm=phi), *(sw or [])]
            fam = st.stirrup_family if sw is not None else ""  # no switch for the size: lines
            v.family(fam, ((x0 + x1) / 2, 0.0), params, fb, align="center", expect=(a, bb))
        if n % 2:
            x = xs[n // 2]
            v.line(bar_key(phi), (x, -H / 2 + e), (x, H / 2 - e))
    for bar in b["bars"]:
        v.bar(bar["diameter_mm"], (bar["y_mm"], bar["z_mm"]))
    sc = v.scale
    # The labels in a column right of the beam, top to bottom, each with its leader to a bar of its group
    # (the right-most bar of the face; the right leg of the outer link).
    groups = _beam_groups(b)
    x_lab = W / 2 + 9 * sc
    if "top" in groups:
        g = groups["top"]
        tip = max(g["bars"], key=lambda x: (x["y_mm"], x["z_mm"]))
        v.leader((tip["y_mm"], tip["z_mm"]), (x_lab, H / 2 + 4 * sc), g["label"])
    if phi:
        e = cover + phi / 2
        v.leader((W / 2 - e, H / 4), (x_lab, H / 4 + 1.5 * sc), _links_words(links))
    if not phi and b["bars"]:  # none in the design: said where they would be (the caption says why)
        v.leader((W / 2 - cover, H / 4), (x_lab, H / 4 + 1.5 * sc), "NO LINKS DESIGNED: CHECK", 1.0)
    if "sides" in groups:
        right = [x for x in groups["sides"]["bars"] if x["y_mm"] > 0] or groups["sides"]["bars"]
        tip = min(right, key=lambda x: (abs(x["z_mm"] + H / 8), -x["y_mm"]))
        v.leader((tip["y_mm"], tip["z_mm"]), (x_lab, tip["z_mm"] + 1.5 * sc), groups["sides"]["label"])
    if "bottom" in groups:
        g = groups["bottom"]
        tip = max(g["bars"], key=lambda x: (x["y_mm"], -x["z_mm"]))
        v.leader((tip["y_mm"], tip["z_mm"]), (x_lab, -H / 2 - 6 * sc), g["label"])
    # The transverse bars (designed per metre, top and bottom): a line across the beam inside the links in
    # each layer, where the design takes them; labelled over the top bars' label and under the bottom's.
    trans = _transverse_layers(b, groups)
    clash = []
    # Across to the outside of the longitudinal bars (inside the links, as the design placed the bars).
    x_t = max(
        (abs(x["y_mm"]) + x["diameter_mm"] / 2 for x in b["bars"]), default=W / 2 - cover - (phi or 0.0)
    )
    for face, t, zs in trans:
        d_t = t["diameter_mm"]
        for k, z in enumerate(zs):
            v.line(bar_key(d_t), (-x_t, z), (x_t, z))
            hit = sorted(
                {
                    round(x["z_mm"])
                    for x in b["bars"]
                    if abs(x["y_mm"]) < x_t and abs(x["z_mm"] - z) < (x["diameter_mm"] + d_t) / 2 - 0.5
                }
            )
            if hit:
                clash.append(
                    f"{face} layer {k + 1} (z {z:+.0f}) with the longitudinal bars at z "
                    + ", ".join(f"{h:+d}" for h in hit)
                )
        y_t = H / 2 + 8 * sc if face == "top" else -H / 2 - 10 * sc
        v.leader((W / 4, zs[0]), (x_lab, y_t), _transverse_words(face, t), 1.0)
    if cover:
        v.leader((-W / 2 + cover, H / 2 - cover), (-W / 2 + 4 * sc, H / 2 + 4 * sc), f"COVER {_mm(cover)}")
    v.dim((-W / 2, -H / 2), (W / 2, -H / 2), -6 * sc)
    v.dim((-W / 2, H / 2), (-W / 2, -H / 2), -6 * sc)
    top = _beam_top(b, piles or [])
    if top is not None:
        x = -W / 2 - 9 * sc  # left of the depth's dimension line
        _level_tag(v, (x, H / 2), f"{top:+.2f}", "TOP OF BEAM", -1)
        _level_tag(v, (x, -H / 2), f"{top - H / 1000:+.2f}", "SOFFIT", -1)
    v.caption.append(f"{_mm(W)} x {_mm(H)}, cover {_mm(cover)}")
    if phi:
        v.caption.append(
            f"Links ø{_mm(phi)} @{_mm(links.get('spacing_mm') or 0)}, {legs} legs: outer link "
            f"{_mm(W - 2 * cover)} x {_mm(H - 2 * cover)} outside, closed links inside it"
        )
    tr = [
        f"{face} ø{t['diameter_mm']} @{_mm(t['spacing_mm'] or 0)}"
        + (f" in {t['layers']} layers" if t.get("layers", 1) > 1 else "")
        for face, t in (b.get("transverse") or {}).items()
        if t.get("diameter_mm")
    ]
    if tr:
        v.caption.append("Transverse bars: " + ", ".join(tr))
    if clash:
        v.caption.append(
            "Transverse bars where the design places them (inside the face's first layer) cross other bars,"
            " to be checked: " + "; ".join(clash)
        )
    overlaps = _bar_overlaps(b["bars"])
    if overlaps:
        v.caption.append("Bars that overlap in the cage as designed, to be checked: " + "; ".join(overlaps))
    along = b.get("along") or ""
    v.caption.append(
        f"In {along} direction from {along} = {_f(b.get('start_m'))} to {_f(b.get('end_m'))} m"
        + (f", top of beam {top:+.2f}" if top is not None else "")
    )
    for j in b.get("construction_joints") or []:
        h = j.get("height_above_soffit_mm")
        if h is not None and 0 < h < H:
            v.line("zones", (-W / 2 - 4 * v.scale, -H / 2 + h), (W / 2 + 4 * v.scale, -H / 2 + h))
        for words in [x["label"] for x in j["additional"]] or ["no additional bars"]:
            v.caption.append(f"Construction joint, {j['where']}: {words}")
    rooms = [_room_view(b, rm) for rm in b.get("rooms") or []]
    for r in rooms:
        r.group = "beams"
    return [v] + rooms


def _room_view(b: dict[str, Any], rm: dict[str, Any]) -> View:
    """A section through a room cut into the beam: the concrete left, the room and its bars."""
    W, H, cover = b["width_mm"], b["depth_mm"], b["cover_mm"] or 0
    u0, u1, v0, v1 = rm["void_mm"]
    v = View(
        f"{b['element']} - {rm['name']}",
        f"{b['element']}: section through {rm['name']}",
        25,
        b["element"],
        (0.0, H / 2),
        "the top of the beam on its centre line",
    )
    v.dim((-W / 2, -H / 2), (W / 2, -H / 2), -6 * v.scale)
    v.dim((-W / 2, H / 2), (-W / 2, -H / 2), -6 * v.scale)
    if v1 >= H / 2 - 1e-6:  # open at the top: the outline goes down round the room
        pts = [
            (-W / 2, H / 2),
            (-W / 2, -H / 2),
            (W / 2, -H / 2),
            (W / 2, H / 2),
            (u1, H / 2),
            (u1, v0),
            (u0, v0),
            (u0, H / 2),
            (-W / 2, H / 2),
        ]
        for a, c in zip(pts[:-1], pts[1:], strict=True):
            v.line("concrete", a, c)
    else:
        v.rect("concrete", (-W / 2, -H / 2), (W / 2, H / 2))
        v.rect("concrete", (u0, v0), (u1, v1))
    plus, minus = (u1, W / 2), (-W / 2, u0)
    walls = {"land": plus, "sea": minus} if rm.get("land_side") == "+" else {"land": minus, "sea": plus}
    for name, lk in (rm.get("wall_links") or {}).items():
        phi = lk.get("diameter_mm")
        if phi and name in walls:
            e = cover + phi / 2
            lo, hi = walls[name]
            v.rect(bar_key(phi), (lo + e, -H / 2 + e), (hi - e, H / 2 - e))
    for bar in rm["bars"]:
        v.bar(bar["diameter_mm"], (bar["y_mm"], bar["z_mm"]))
    v.caption.append(f"{_mm(u1 - u0)} x {_mm(v1 - v0)} room from {rm['start_m']:g} to {rm['end_m']:g} m")
    links = [
        f"{k} wall ø{_mm(lk['diameter_mm'])} @{_mm(lk['spacing_mm'] or 0)}"
        for k, lk in sorted((rm.get("wall_links") or {}).items())
        if lk.get("diameter_mm")
    ]
    if links:
        v.caption.append("Closed links: " + ", ".join(links))
    fl = rm.get("floor_per_metre") or {}
    wl = rm.get("walls_per_metre") or {}
    parts = [
        f"floor {f} ø{_mm(t['diameter_mm'])} @{_mm(t['spacing_mm'] or 0)}"
        for f, t in fl.items()
        if t.get("diameter_mm")
    ]
    if wl.get("diameter_mm"):
        parts.append(f"walls ø{_mm(wl['diameter_mm'])} @{_mm(wl['spacing_mm'] or 0)} each face")
    if parts:
        v.caption.append("Across: " + ", ".join(parts))
    if rm.get("diagonals"):
        v.caption.append(
            f"Wall top bars {_mm(rm.get('wall_top_bars_past_ends_mm') or 0)} past "
            f"each end; {rm['diagonals']}",
        )
    return v


# --- pile layout plan and beam elevations ------------------------------------------------------------

STOCK_MM = 12_000.0  # the longest stock bar: a longer run is lapped
# The widest a beam elevation is drawn (mm on paper, frame to frame): the drawing area of the office's A1
# sheet beside its notes column (SC-502: about 596 mm) less a margin. A longer beam is drawn in parts.
ELEVATION_SHEET_MM = 560.0
ELEVATION_SCALE = 50
LINK_STRETCH_MM = 2_000.0  # the links drawn at each end of a beam elevation (they run throughout)
LAYOUT_SMALL_MM = 25_000.0  # a plan within this each way is drawn at 1:100, else 1:200
CHAR_W = 0.8  # text width per character, x its height, as box() counts it (the real fonts are narrower)
GRID_TOL_MM = 300.0  # the piles within this of the first pile of a row are on its grid line
GRID_STEP_MM = (
    10.0  # a turned corner part's grid lines go on from its first by whole steps (the setting-out's)
)
BUBBLE_MM = 7.0  # a grid bubble across, on paper
PAST_END_MM = 5_000.0  # piles in line with a beam this far past its ends are named on its elevation
MATCH_CLEAR_MM = 1_500.0  # a beam elevation's match line stays this far from a pile's centre where it can


def _ctext(v: View, c: tuple[float, float], words: str, size: float = 1.0, rot: float = 0.0) -> None:
    """Text centred on ``c`` (by an estimate of its length); ``rot`` 90: reading upward."""
    h = TEXT_MM * size * v.scale
    w = 0.65 * h * len(words)
    if rot:
        v.text((c[0] + h / 2, c[1] - w / 2), words, size, rot)
    else:
        v.text((c[0] - w / 2, c[1] - h / 2), words, size)


def _tw(v: View, words: str, size: float = 1.0) -> float:
    """How long a text is on the view (mm), as box() counts it."""
    return CHAR_W * TEXT_MM * size * v.scale * len(words)


def _bubble(v: View, c: tuple[float, float], label: str) -> None:
    """A grid bubble: a circle with the grid's letter or number in it, a solid line (on the dimensions'
    layer: the grid layer draws chain lines)."""
    v.circle("dims", c, BUBBLE_MM / 2 * v.scale)
    _ctext(v, c, label, 1.2)


def _arrow(v: View, a: tuple[float, float], b: tuple[float, float], layer: str = "dims") -> None:
    """A line from a to b with an arrowhead at b (2.5 mm long on paper)."""
    length = math.dist(a, b)
    if length < 1.0:
        return
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    h, w = 2.5 * v.scale, 0.9 * v.scale
    v.line(layer, a, b)
    base = (b[0] - ux * h, b[1] - uy * h)
    for s in (1, -1):
        v.line(layer, b, (base[0] - uy * w * s, base[1] + ux * w * s))
    v.line(layer, (base[0] - uy * w, base[1] + ux * w), (base[0] + uy * w, base[1] - ux * w))


def _level_tag(v: View, at: tuple[float, float], level: str, words: str = "", side: int = 1) -> None:
    """A level mark as the office draws it: an open triangle on the level line at ``at``, a short line and
    the level ("+3.50") over it, ``words`` ("TOP OF BEAM") under it; to the right of the triangle (side 1)
    or to its left (-1)."""
    s = v.scale
    x, y = at
    v.line("zones", (x - 1.2 * s, y + 2.0 * s), (x + 1.2 * s, y + 2.0 * s))
    v.line("zones", (x - 1.2 * s, y + 2.0 * s), (x, y))
    v.line("zones", (x + 1.2 * s, y + 2.0 * s), (x, y))
    w = max(_tw(v, level), _tw(v, words) if words else 0.0)
    if side > 0:
        v.line("zones", (x - 1.5 * s, y), (x + 2.5 * s + w, y))
        tx = x + 2.0 * s
    else:
        v.line("zones", (x - 2.5 * s - w, y), (x + 1.5 * s, y))
        tx = x - 2.0 * s - w
    v.text((tx, y + 0.6 * s), level, 1.0)
    if words:
        v.text((tx, y - 3.2 * s), words, 1.0)


def _table(
    v: View, at: tuple[float, float], title: str, head: list[str], rows: list[list[str]], size: float = 1.0
) -> tuple[float, float]:
    """A table drawn with lines and text, its top left at ``at``: the title over it, a heading row and
    the rows. Returns its width and height (mm on the view)."""
    s = v.scale
    h = TEXT_MM * size * s
    row_h = h + 2.6 * s
    pad = 1.5 * s
    widths = [max(1.2 * _tw(v, str(r[i]), size) for r in [head, *rows]) + 2 * pad for i in range(len(head))]
    x0, y0 = at
    v.text((x0, y0 + 1.5 * s), title, 1.2)
    total = sum(widths)
    n = len(rows) + 1
    for k in range(n + 1):
        y = y0 - k * row_h
        v.line("zones", (x0, y), (x0 + total, y))
    v.line("zones", (x0, y0 - row_h + 0.4 * s), (x0 + total, y0 - row_h + 0.4 * s))  # under the heading
    x = x0
    for w in [*widths, 0.0]:
        v.line("zones", (x, y0), (x, y0 - n * row_h))
        x += w
    for k, r in enumerate([head, *rows]):
        x = x0
        for w, cell in zip(widths, r, strict=True):
            if str(cell).strip():  # an empty cell: no text (Revit makes no empty text note)
                v.text((x + pad, y0 - (k + 1) * row_h + (row_h - h) / 2), str(cell), size)
            x += w
    return total, n * row_h + 4 * s


def _text_box(it: dict[str, Any]) -> tuple[float, float, float, float]:
    """x0, y0, x1, y1 of a text item, as box() counts it."""
    w, h = CHAR_W * it["h"] * len(it["text"]), it["h"]
    x, y = it["at"]
    if abs(it.get("rot", 0) - 90) < 1:
        return (x - h, y, x, y + w)
    return (x, y, x + w, y + h)


def _taken(items: list[dict[str, Any]]) -> list[tuple[float, float, float, float]]:
    """The boxes (x0, y0, x1, y1) of the texts and circles among the items: what a new label keeps clear
    of."""
    out = [_text_box(t) for t in items if t["type"] == "text"]
    out += [_circle_box(i["c"], i["r"]) for i in items if i["type"] == "circle"]
    return out


def _circle_box(c: list[float], r: float) -> tuple[float, float, float, float]:
    return (c[0] - r, c[1] - r, c[0] + r, c[1] + r)


def _overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """The area two boxes (x0, y0, x1, y1) share; 0 when they are apart."""
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _turned_box(t: dict[str, Any]) -> tuple[float, float, float, float]:
    """x0, y0, x1, y1 round a text at any angle (its length as box() counts it)."""
    a = math.radians(t.get("rot", 0.0))
    w, h = CHAR_W * t["h"] * len(t["text"]), t["h"]
    (x, y), ca, sa = t["at"], math.cos(a), math.sin(a)
    cs = [(x + i * w * ca - j * h * sa, y + i * w * sa + j * h * ca) for i in (0, 1) for j in (0, 1)]
    return (min(c[0] for c in cs), min(c[1] for c in cs), max(c[0] for c in cs), max(c[1] for c in cs))


def _edges(items: list[dict[str, Any]], layers: Collection[str]) -> list[tuple[list[float], list[float]]]:
    """The straight lines (ends a, b) of the items on these layers, inside dimensions and families too."""
    out: list[tuple[list[float], list[float]]] = []
    for it in items:
        if "fallback" in it:
            out += _edges(it["fallback"], layers)
        elif it["layer"] in layers and it["type"] == "line":
            out.append((it["a"], it["b"]))
        elif it["layer"] in layers and it["type"] == "rect":
            (x0, y0), (x1, y1) = it["a"], it["b"]
            cs = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
            out += [(cs[k], cs[(k + 1) % 4]) for k in range(4)]
    return out


def _length_in(a: list[float], b: list[float], bb: tuple[float, float, float, float]) -> float:
    """How much of the line from a to b runs inside the box (x0, y0, x1, y1)."""
    if (
        max(a[0], b[0]) <= bb[0]
        or min(a[0], b[0]) >= bb[2]
        or max(a[1], b[1]) <= bb[1]
        or min(a[1], b[1]) >= bb[3]
    ):
        return 0.0
    t0, t1 = 0.0, 1.0
    dx, dy = b[0] - a[0], b[1] - a[1]
    for p, q in ((-dx, a[0] - bb[0]), (dx, bb[2] - a[0]), (-dy, a[1] - bb[1]), (dy, bb[3] - a[1])):
        if abs(p) < 1e-12:
            if q < 0:
                return 0.0
            continue
        t = q / p
        if p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
    return max(0.0, t1 - t0) * math.hypot(dx, dy)


def _wrap(words: str, chars: int) -> list[str]:
    """Words broken into lines of at most ``chars`` characters (a longer word on its own line)."""
    out: list[str] = []
    for w in words.split():
        if out and len(out[-1]) + 1 + len(w) <= chars:
            out[-1] += " " + w
        else:
            out.append(w)
    return out


def _pile_prefixes(piles: list[dict[str, Any]]) -> dict[tuple[str, str], str]:
    """The mark of each pile type on the layout plan: P<n> for piles (n from the element's name when the
    names number them, else in turn) and KP for the king piles of a combi wall (KP1, KP2 ... for more
    than one wall)."""
    bearing = [p for p in piles if p.get("part") != "infill"]
    kings = [p for p in piles if p.get("part") == "infill"]
    nums = [re.findall(r"\d+", p["element"]) for p in bearing]
    own = [n[-1].lstrip("0") or "0" for n in nums if n]
    use_own = len(own) == len(bearing) and len(set(own)) == len(own)
    out = {}
    for i, p in enumerate(bearing):
        out[(p["element"], p.get("part", "pile"))] = f"P{own[i] if use_own else i + 1}"
    for i, p in enumerate(kings):
        out[(p["element"], "infill")] = "KP" if len(kings) == 1 else f"KP{i + 1}"
    return out


def _pile_marks(
    piles: list[dict[str, Any]], hosts: list[tuple[Any, dict[str, Any] | None, int]] | None = None
) -> dict[tuple[str, str, int], str]:
    """Each pile's mark ("P1-01", "KP-03"), numbered along the berth (Y, then seaward first; on a corner
    berth part by part, each in its own axes), by its element, part and place in its ``positions``. The
    marks ``with_marks`` gave the piles, where they have them, so every drawing names a pile alike."""
    pre = _pile_prefixes(piles)
    out = {}
    for p in piles:
        pos = p.get("positions") or []
        key = (p["element"], p.get("part", "pile"))
        if pos and all(q.get("mark") for q in pos):
            out.update({(*key, i): q["mark"] for i, q in enumerate(pos)})
            continue

        def along(q: dict[str, Any]) -> tuple[int, float, float]:
            got = _host_of(hosts, q["x"], q["y"]) if hosts else None
            if got is None:
                return (0, round(q["y"], 3), -q["x"])
            _, fr, order = hosts[got[0]]
            xf, yf = turn(fr, q["x"], q["y"])
            return (order, round(yf, 3), -xf)

        order = sorted(range(len(pos)), key=lambda i: along(pos[i]))
        digits = max(2, len(str(len(pos))))
        for k, i in enumerate(order):
            out[(*key, i)] = f"{pre[key]}-{k + 1:0{digits}d}"
    return out


OUTSIDE_M = 2.0  # as design.edges: a pile head this far from every deck and beam is outside the structure


def _gap_mm(
    hosts: list[tuple[tuple[float, float, float, float], dict[str, Any] | None, int]], x: float, y: float
) -> float:
    """How far (mm) a pile at x, y (plan, m) stands outside the nearest deck or beam box (0 under one)."""
    out = math.inf
    for bb, fr, _ in hosts:
        xf, yf = turn_mm(fr, x * 1000, y * 1000)
        out = min(out, max(bb[0] - xf, xf - bb[1], bb[2] - yf, yf - bb[3], 0.0))
    return out


TWIN_M = 0.1  # m: positions of one pile type closer than this are one pile (the model's twin nodes)


def without_twins(data: dict[str, Any]) -> dict[str, Any]:
    """The bar file with the positions of a pile type closer than TWIN_M to an earlier one taken as that one
    pile (the same king pile read from two result sheets at Y 0.51 and 0.52: two tubes cannot stand 10 mm
    apart), drawn and counted once. The first is kept, with its connection; the others are listed on it
    (``twins``: x, y, how far, mm) for the drawings' notes, to be put right in the model. Counts, connection
    groups and a king pile's spacing follow the positions kept."""
    from .design.export import _spacing

    piles = []
    for p in data.get("piles") or []:
        pos = p.get("positions") or []
        keep: list[int] = []
        twins: dict[int, list[dict[str, Any]]] = {}
        for i, q in enumerate(pos):
            near = [k for k in keep if math.hypot(q["x"] - pos[k]["x"], q["y"] - pos[k]["y"]) < TWIN_M]
            if not near:
                keep.append(i)
                continue
            gap = math.hypot(q["x"] - pos[near[0]]["x"], q["y"] - pos[near[0]]["y"]) * 1000
            twins.setdefault(near[0], []).append({"x": q["x"], "y": q["y"], "gap_mm": round(gap)})
        if not twins:
            piles.append(p)
            continue
        new = {old: k for k, old in enumerate(keep)}
        groups = []
        for g in p.get("connections") or []:
            at = [new[i] for i in g.get("positions") or [] if i in new]
            if at:
                groups.append({**g, "positions": at, "count": len(at)})
        kept = [{**pos[i], "twins": twins[i]} if i in twins else pos[i] for i in keep]
        out = {**p, "positions": kept, "count": len(kept)}
        if "connections" in p:
            out["connections"] = groups
        if p.get("tube"):
            out["tube"] = {**p["tube"], "spacing_m": _spacing([(q["x"], q["y"]) for q in kept])}
        piles.append(out)
    return {**data, "piles": piles}


TWIN_WORDS = "twin positions in the design data drawn and counted as one pile (to be put right in the model)"


def _twin_words(p: dict[str, Any], i: int, where: bool = True) -> str:
    """A position's twins in the design data: its mark, where it is and where they are ("KP-04 at X ... Y ...
    also at X ... Y ... (10 mm away)"), or (``where`` False, in a part's own axes) only how far."""
    q = p["positions"][i]
    twins = q.get("twins") or []
    mark = q.get("mark") or p["element"]
    if not where:
        return f"{mark} (" + ", ".join(f"a twin {_mm(t['gap_mm'])} mm away" for t in twins) + ")"
    return f"{mark} at X {q['x']:+.3f} Y {q['y']:+.3f} also at " + ", ".join(
        f"X {t['x']:+.3f} Y {t['y']:+.3f} ({_mm(t['gap_mm'])} mm away)" for t in twins
    )


def with_marks(data: dict[str, Any]) -> dict[str, Any]:
    """The bar file with each pile position's mark on it (``mark``), so a corner part's drawings, which
    take the piles turned into its axes, name them as the layout plan does."""
    piles = [p for p in data.get("piles") or [] if p.get("positions")]
    hosts = (
        _hosts(data)
        if any(d.get("frame") for d in (data.get("beams") or []) + (data.get("slabs") or []))
        else None
    )
    marks = _pile_marks(piles, hosts)
    out = []
    for p in data.get("piles") or []:
        key = (p["element"], p.get("part", "pile"))
        pos = [
            {**q, "mark": marks[(*key, i)]} if (*key, i) in marks else q
            for i, q in enumerate(p.get("positions") or [])
        ]
        out.append({**p, "positions": pos})
    return {**data, "piles": out}


def _grid_lines(values: list[float], gap: float) -> list[float]:
    """Grid lines through rows of piles (``values``: one coordinate of each pile, mm): one through each
    group of piles within GRID_TOL_MM of the group's first, where two piles or more line up (every group
    when none do: a skewed or curved line of piles gets none); of two lines closer than ``gap`` (bubbles
    that would touch) the one through more piles."""
    groups: list[list[float]] = []
    for x in sorted(values):
        if groups and x - groups[-1][0] <= GRID_TOL_MM:
            groups[-1].append(x)
        else:
            groups.append([x])
    keep: list[float] = []
    for g in sorted([g for g in groups if len(g) > 1] or groups, key=lambda g: -len(g)):
        m = sum(g) / len(g)
        if all(abs(m - k) >= gap for k in keep):
            keep.append(m)
    return sorted(keep)


def _host_top(element: str, piles: list[dict[str, Any]]) -> float | None:
    """The top level (m) of a slab or beam as the piles' connections found it in the model."""
    for p in piles:
        for q in p.get("positions") or []:
            c = q.get("connection") or {}
            if c.get("host") == element and c.get("host_top_m") is not None:
                return float(c["host_top_m"])
    return None


def _beam_top(b: dict[str, Any], piles: list[dict[str, Any]]) -> float | None:
    """The beam's top level (m): from a pile's connection to it, else as the export placed it (``top_m``:
    the top of concrete level set on the beam, or from its plate with the section's Clashes settings), else
    its plate level plus half its depth (an older file)."""
    top = _host_top(b["element"], piles)
    if top is not None:
        return top
    if b.get("top_m") is not None:
        return float(b["top_m"])
    if b.get("level_m") is None:
        return None
    return float(b["level_m"]) + (b.get("depth_mm") or 0.0) / 2000


def _heads_below(piles: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str, float, float]]:
    """The pile types whose head is below the soffit of the deck or beam they connect to, as the model has
    them: (the pile type, that deck or beam, its soffit (m), the gap (mm))."""
    out = []
    for p in piles:
        head = p.get("head_level_m")
        conn = next(
            (
                q["connection"]
                for q in p.get("positions") or []
                if (q.get("connection") or {}).get("host_soffit_m") is not None
            ),
            None,
        )
        if head is None or conn is None:
            continue
        gap = (float(conn["host_soffit_m"]) - float(head)) * 1000
        if gap > 5.0:
            out.append((p, str(conn.get("host") or ""), float(conn["host_soffit_m"]), gap))
    return out


def _short_words(conn: dict[str, Any]) -> str:
    """The CHECK line for top bars that stop under the deck or beam's top bars short of the anchorage the
    pile design asks (straight bars into a beam: the connection's ``short_m``), per bar size: how far up they
    reach from where the pile meets the element (``up_m``) of the anchorage asked, and what is short. Then
    what would anchor them: the bars turned out as L bars under the top bars, anchor heads on their ends,
    the element deeper by the shortfall, or smaller bars that anchor straight in the room there is (the
    office's sizes, the anchorage in proportion to the bar and rounded up to 50 mm, as the design gives
    it), with the cage designed again. "" if none."""
    by: dict[float, list[Any]] = {}  # bar size: [count, short, reached, asked] (m)
    base = None  # where the anchorage is counted from (m)
    for r in conn.get("rows") or []:
        sh = float(r.get("short_m") or 0.0)
        if sh * 1000 < 0.5:
            continue
        up = r.get("up_m")
        up = float(up) if up is not None and up > 0 else None
        c = by.setdefault(float(r["diameter_mm"]), [0, 0.0, None, None])
        c[0] += r["count"]
        if sh >= c[1]:
            c[1:] = [sh, up, None if up is None else up + sh]
        if up is not None and r.get("bar_top_m") is not None:
            base = float(r["bar_top_m"]) - up
    if not by:
        return ""
    each = ", ".join(
        f"{n:.0f}ø{_mm(d)} "
        + (f"{_mm(up * 1000)} of {_mm(need * 1000)} above {_f(base)}, " if up and base is not None else "")
        + f"{_mm(sh * 1000)} short"
        for d, (n, sh, up, need) in sorted(by.items(), reverse=True)
    )
    fits = [  # per size short, the office sizes under it that anchor straight where it stops
        {s for s in SIZES if s < d and math.ceil(need / d * s / 0.05 - 1e-9) * 0.05 <= up + 1e-9}
        for d, (_, _, up, need) in by.items()
        if up and need
    ]
    small = max(set.intersection(*fits), default=None) if fits and len(fits) == len(by) else None
    kind = conn.get("host_kind") or "beam"
    return (
        f"CHECK: the top bars stop under the {conn.get('host')}'s top bars, short of the anchorage the pile"
        f" design asks: {each}. To anchor them: L bars turned out under the top bars, anchor heads on the bar"
        f" ends, a {kind} {_mm(max(c[1] for c in by.values()) * 1000)} deeper"
        + (f", or ø{_mm(small)} bars or smaller (the cage designed again)" if small else "")
    )


def _links_words(links: dict[str, Any]) -> str:
    return (
        f"LINKS ø{_mm(links['diameter_mm'])} @{_mm(links.get('spacing_mm') or 0)}"
        f" ({int(links.get('legs') or 2)} LEGS)"
    )


def _beam_groups(b: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The beam's longitudinal bars by face, as the office names them: per group ("top", "bottom",
    "sides") the bars, their layers ((z from mid-depth, bar size), top down) and the label ("24ø20 (TOP)",
    "48ø25 (BOTTOM, 2 LAYERS)", "2 x 11ø32 (SIDES)"). By the face the design gives each bar (an
    additional layer is its face's however far in it sits); an older bar file without: by z, the bars
    within 100 mm of the outermost top or bottom."""
    bars = b.get("bars") or []
    if not bars:
        return {}
    zt, zb = max(x["z_mm"] for x in bars), min(x["z_mm"] for x in bars)
    groups: dict[str, list[dict[str, Any]]] = {"top": [], "bottom": [], "sides": []}
    by_face = all(x.get("face") in ("top", "bottom", "side") for x in bars)
    for bar in bars:
        z = bar["z_mm"]
        if by_face:
            groups["sides" if bar["face"] == "side" else bar["face"]].append(bar)
            continue
        groups["top" if z > zt - 100 else "bottom" if z < zb + 100 else "sides"].append(bar)

    def count(bs: list[dict[str, Any]]) -> str:
        by: dict[float, int] = {}
        for x in bs:
            by[x["diameter_mm"]] = by.get(x["diameter_mm"], 0) + 1
        return "+".join(f"{n}ø{_mm(d)}" for d, n in sorted(by.items(), reverse=True))

    out = {}
    for g, bs in groups.items():
        if not bs:
            continue
        layers: dict[int, float] = {}
        for x in bs:
            z = int(round(x["z_mm"]))
            layers[z] = max(layers.get(z, 0.0), x["diameter_mm"])
        n = len(layers)
        if g == "sides":
            left, right = [x for x in bs if x["y_mm"] < 0], [x for x in bs if x["y_mm"] > 0]
            same = left and len(left) + len(right) == len(bs) and count(left) == count(right)
            label = (f"2 x {count(left)}" if same else count(bs)) + " (SIDES)"
        else:
            label = f"{count(bs)} ({g.upper()}" + (f", {n} LAYERS)" if n > 1 else ")")
        out[g] = {"bars": bs, "label": label, "layers": sorted(layers.items(), reverse=True)}
    return out


def _transverse_layers(
    b: dict[str, Any], groups: dict[str, dict[str, Any]]
) -> list[tuple[str, dict[str, Any], list[float]]]:
    """The beam's transverse bars, top and bottom: (the face, its bars as the export gives them, the z of
    each layer from mid-depth (mm), outermost first), where beams.transverse_design takes them: inside the
    face's first layer of longitudinal bars (as deep as the larger of the top and bottom bars), a further
    layer max(25 mm, ø) clear inside the one before. The face's bars set where its first layer starts (the
    cover and the link the design placed them with), else the cover and the links."""
    H, cover = b["depth_mm"], b.get("cover_mm") or 0.0
    link = (b.get("links") or {}).get("diameter_mm") or 0.0
    long_phi = max(
        [x["diameter_mm"] for g in ("top", "bottom") for x in (groups.get(g) or {}).get("bars") or []]
        or [0.0]
    )
    out = []
    for face, t in (b.get("transverse") or {}).items():
        d = t.get("diameter_mm")
        if face not in ("top", "bottom") or not d:
            continue
        up = 1.0 if face == "top" else -1.0
        own = (groups.get(face) or {}).get("bars") or []
        inner = max((up * x["z_mm"] + x["diameter_mm"] / 2 for x in own), default=H / 2 - cover - link)
        first = inner - long_phi - d / 2
        out.append(
            (face, t, [up * (first - k * (d + max(25.0, d))) for k in range(int(t.get("layers") or 1))])
        )
    return out


def _transverse_words(face: str, t: dict[str, Any]) -> str:
    """A label for the transverse bars of a face: "ø25 @100 TRANSVERSE (TOP, 2 LAYERS)"."""
    n = int(t.get("layers") or 1)
    return f"ø{_mm(t['diameter_mm'])} @{_mm(t.get('spacing_mm') or 0)} TRANSVERSE ({face.upper()}" + (
        f", {n} LAYERS)" if n > 1 else ")"
    )


def _bar_overlaps(bars: list[dict[str, Any]]) -> list[str]:
    """The beam's longitudinal bars that overlap in its section (closer, centre to centre, than half their
    sizes together): "ø25 (y ±2126, z -736) and ø20 (y ±2128, z -750)", a pair and its mirror image across
    the beam's centre line as one."""
    found: dict[tuple[tuple[float, int, int], ...], set[int]] = {}
    for i, a in enumerate(bars):
        for c in bars[i + 1 :]:
            gap = math.dist((a["y_mm"], a["z_mm"]), (c["y_mm"], c["z_mm"]))
            if gap < (a["diameter_mm"] + c["diameter_mm"]) / 2 - 0.5:
                pair = sorted(
                    [(x["diameter_mm"], abs(round(x["y_mm"])), round(x["z_mm"])) for x in (a, c)],
                    key=lambda k: (-k[2], k[1], k[0]),
                )
                found.setdefault(tuple(pair), set()).add(1 if a["y_mm"] + c["y_mm"] >= 0 else -1)
    out = []
    for pair, signs in found.items():
        pm = "±" if len(signs) > 1 else ("+" if 1 in signs else "-")
        out.append(" and ".join(f"ø{_mm(d)} (y {pm + str(y) if y else 0}, z {z:+d})" for d, y, z in pair))
    return out


def _beam_parts(b: dict[str, Any], n: int = 1, avoid: Collection[float] = ()) -> list[tuple[float, float]]:
    """The stretches (mm from the beam's start) its elevation is drawn in: ``n`` parts with match lines
    between, about equal; a match line that would pass within MATCH_CLEAR_MM of a pile (``avoid``, mm along
    the beam) moved to the middle of the gap between the piles, to 100 mm. None: the beam's ends are not
    known."""
    if b.get("along") not in ("X", "Y") or b.get("start_m") is None or b.get("end_m") is None:
        return []
    length = abs(b["end_m"] - b["start_m"]) * 1000
    if length < 1.0 or not b.get("depth_mm"):
        return []
    stops = sorted({0.0, length, *(u for u in avoid if 0.0 < u < length)})
    cuts = [0.0]
    for k in range(1, n):
        c = length * k / n
        if any(abs(c - u) < MATCH_CLEAR_MM for u in avoid):
            c = (max(u for u in stops if u < c) + min(u for u in stops if u >= c)) / 2
        c = round(c / 100) * 100
        if cuts[-1] + 100 <= c <= length - 100:
            cuts.append(c)
    cuts.append(length)
    return list(zip(cuts[:-1], cuts[1:], strict=True))


def _lap_zones(u0: float, u1: float, lap: float, first: float) -> list[tuple[float, float]]:
    """Where the bars of a run from u0 to u1 (mm) lap: stock bars of STOCK_MM, the first ``first`` long
    (a shorter first bar staggers the laps of the other half of the bars), each lap ``lap`` long."""
    out = []
    pos, length = u0, first
    while pos + length < u1 - 1.0:
        out.append((pos + length - lap, pos + length))
        pos, length = pos + length - lap, STOCK_MM
    return out


Under = list[tuple[float, dict[str, Any], int]]


def _piles_under(b: dict[str, Any], piles: list[dict[str, Any]]) -> tuple[Under, Under]:
    """The piles (and king piles) the beam sits on: (mm along the beam from its start, the pile type, its
    place in ``positions``), in order along the beam; and those in line with it past its ends (up to
    PAST_END_MM), which it does not reach. A corner part's beam (``mitres``: its corner planes in the plan,
    from_cages; the piles in its own axes) runs on to its corner's mitre as the layout plan draws it: a
    pile there is under it (one on the mitre, within MITRE_TOL_MM, under both parts' beams), and one past
    the mitre is the next part's, under that part's beam, not this one's to check."""
    along = b.get("along")
    s0, s1 = sorted((b["start_m"], b["end_m"]))
    c, w = (b.get("centre_m") or 0.0), (b.get("width_mm") or 0.0) / 1000
    cuts, fr = b.get("mitres") or [], b.get("frame")
    r0, r1 = s0, s1
    if cuts and fr:
        lo, hi = (c - w / 2) * 1000, (c + w / 2) * 1000
        bb = (lo, hi, s0 * 1000, s1 * 1000) if along == "Y" else (s0 * 1000, s1 * 1000, lo, hi)
        bb = _to_mitre(bb, fr, cuts)[0]
        r0, r1 = (bb[2] / 1000, bb[3] / 1000) if along == "Y" else (bb[0] / 1000, bb[1] / 1000)
    under: Under = []
    past: Under = []
    for p in piles:
        for i, q in enumerate(p.get("positions") or []):
            lat, s = (q["x"], q["y"]) if along == "Y" else (q["y"], q["x"])
            if abs(lat - c) >= w / 2 - 1e-6:  # its centre not under the beam's width
                continue
            if cuts and fr:
                at = turn_mm(fr, q["x"] * 1000, q["y"] * 1000, back=True)
                if any(_side(at, pl) / math.hypot(*pl[1]) < -MITRE_TOL_MM for pl in cuts):
                    continue  # past the corner: the next part's
            if r0 - 1e-6 <= s <= r1 + 1e-6:
                under.append(((s - s0) * 1000, p, i))
            elif s0 - PAST_END_MM / 1000 < s < s1 + PAST_END_MM / 1000:
                past.append(((s - s0) * 1000, p, i))
    return sorted(under, key=lambda t: t[0]), sorted(past, key=lambda t: t[0])


def _beam_elevation_views(b: dict[str, Any], piles: list[dict[str, Any]], st: DrawingSettings) -> list[View]:
    """The beam's elevation at 1:50, its axis (Y, or X) to the right (a beam in Y direction seen from the
    sea, as the plans run): the outline, every layer of top, bottom and side bars as a line with its laps
    (the lap factor x ø, staggered) past the 12 m stock bar, the links at their spacing over a typical
    stretch at each end, the piles under it as stubs with their marks and spacings (a head below the
    soffit drawn where it is, with the gap), rooms, construction joints, leaders to the bars, the levels,
    the length and the section mark A. A beam too long for ELEVATION_SHEET_MM on paper is drawn in as
    many parts as it takes (about equal, the match lines clear of the piles), views "... - elevation part
    1" ..."""
    whole = _beam_parts(b)
    if not whole:
        return []
    n = max(1, math.ceil(whole[0][1] / ELEVATION_SCALE / ELEVATION_SHEET_MM))
    while True:
        out = _elevation_parts(b, piles, st, _beam_parts(b, n, [u for u, _, _ in _piles_under(b, piles)[0]]))
        widest = 0.0
        for v in out:
            v.finish()
            x0, _, x1, _ = box(v.items)
            widest = max(widest, (x1 - x0) / v.scale)
        if widest <= ELEVATION_SHEET_MM or whole[0][1] / (n + 1) < 2 * LINK_STRETCH_MM:
            return out
        n += 1


def _elevation_parts(
    b: dict[str, Any], piles: list[dict[str, Any]], st: DrawingSettings, parts: list[tuple[float, float]]
) -> list[View]:
    """The beam's elevation drawn in these parts (mm from its start): a view each."""
    el = b["element"]
    W, H, cover = b.get("width_mm") or 0.0, b["depth_mm"], b.get("cover_mm") or 0.0
    length = parts[-1][1]
    s0 = min(b["start_m"], b["end_m"])
    along = b["along"]
    top = _beam_top(b, piles)
    links = b.get("links") or {}
    phi = links.get("diameter_mm") or 0.0
    sp = float(links.get("spacing_mm") or 0) if phi else 0.0
    groups = _beam_groups(b)
    marks = _pile_marks(piles)
    under, past = _piles_under(b, piles)
    lap_factor = st.lap_factor
    u0, u1 = cover, length - cover  # the bars stop at the cover from each end
    # Each layer of bars: its line (z from mid-depth), size, which way its laps are drawn off it (into the
    # beam) and where the bars lap: both halves of the bars, the second half staggered by half a stock bar.
    layers = []
    for g in ("top", "sides", "bottom"):
        for z, d in (groups.get(g) or {}).get("layers") or []:
            lap = _lap_mm(d, lap_factor)
            zones = []
            if u1 - u0 > STOCK_MM:  # one stock bar does not reach: lapped, half the bars staggered
                zones = _lap_zones(u0, u1, lap, STOCK_MM) + _lap_zones(u0, u1, lap, STOCK_MM / 2)
            layers.append((g, float(z), d, -1.0 if z > 0 else 1.0, sorted(zones), lap))
    lapped = any(zones for *_, zones, _lap in layers)

    def head_z(p: dict[str, Any]) -> float:
        """A pile's head (mm from mid-depth): in the beam, or below its soffit where the model has it so
        (at the soffit when a level is not known)."""
        if top is None or p.get("head_level_m") is None:
            return -H / 2
        return min(H / 2, H / 2 - (top - float(p["head_level_m"])) * 1000)

    stub = 1000.0
    below = min([-H / 2] + [head_z(p) for _, p, _ in under]) - stub  # the stubs' break lines
    # The section mark: in the middle of the widest stretch of the first part clear of piles and rooms
    # (section A-A is the full section), the one nearest the part's middle of those alike.
    a0, a1 = parts[0]
    rooms = [((r["start_m"] - s0) * 1000, (r["end_m"] - s0) * 1000) for r in b.get("rooms") or []]
    stops = sorted(
        {a0, a1} | {u for u, _, _ in under if a0 < u < a1} | {e for r in rooms for e in r if a0 < e < a1}
    )
    gaps = [
        g
        for g in zip(stops[:-1], stops[1:], strict=True)
        if not any(r0 - 1.0 <= (g[0] + g[1]) / 2 <= r1 + 1.0 for r0, r1 in rooms)
    ] or [(a0, a1)]
    gaps.sort(key=lambda g: (-round((g[1] - g[0]) / 100), abs(g[0] + g[1] - a0 - a1)))
    cut = (gaps[0][0] + gaps[0][1]) / 2
    low_heads = [
        (p, (top - H / 1000 - float(p["head_level_m"])) * 1000)
        for p in {id(p): p for _, p, _ in under}.values()
        if head_z(p) < -H / 2 - 1.0
    ]
    out = []
    n = len(parts)
    for k, (pa, pb) in enumerate(parts):
        title = f"{el}: elevation" + (f" (part {k + 1}/{n})" if n > 1 else "")
        name = f"{el} - elevation" + (f" part {k + 1}" if n > 1 else "")
        base_text = (
            f"the top of the beam at its start ({along} = {s0:+.2f} m)"
            if k == 0
            else f"the top of the beam at the match line, {pa / 1000:.2f} m from its start"
        )
        v = View(name, title, ELEVATION_SCALE, el, (pa, H / 2), base_text)
        v.group, v.stack = "beams", k > 0
        s = v.scale
        # The outline: its ends where the beam ends, match lines (chain lines) where the part does.
        v.line("concrete", (pa, H / 2), (pb, H / 2))
        v.line("concrete", (pa, -H / 2), (pb, -H / 2))
        for u, end, side in ((pa, pa < 1.0, -1), (pb, pb > length - 1.0, 1)):
            if end:
                v.line("concrete", (u, -H / 2), (u, H / 2))
            else:
                v.line("grid", (u, H / 2 + 8 * s), (u, below - 2 * s))
                other = k + (2 if side > 0 else 0)
                words = f"MATCH LINE - SEE PART {other}/{n}"
                tx = u + 1.5 * s if side > 0 else u - 1.5 * s - _tw(v, words)
                v.text((tx, H / 2 + 9 * s), words, 1.0)
        # The links at their spacing (the first 50 mm from the end) over a typical stretch at each end of
        # the part; the label says they run throughout.
        if sp:
            e = cover + phi / 2
            run = max(min(LINK_STRETCH_MM, (pb - pa) / 4), 2 * sp)
            u = 50.0
            while u <= length - 50.0 + 1e-6:
                if pa <= u <= pa + run or pb - run <= u <= pb:
                    v.line(bar_key(phi), (u, -H / 2 + e), (u, H / 2 - e))
                u += sp
        # The bars: each layer a line, each lap a second line beside it, into the beam, as long as the lap.
        off = 0.8 * s
        side_laps = max((z for g, z, *_ in layers if g == "sides"), default=None)
        for g, z, d, into, zones, _lap in layers:
            a, c = max(u0, pa), min(u1, pb)
            if c > a:
                v.line(bar_key(d), (a, z), (c, z))
            if g == "sides" and z != side_laps:
                continue  # the side bars' laps on the top one of them (typical), the rest left clear
            for za, zb in zones:
                a, c = max(za, pa), min(zb, pb)
                if c - a > 1.0:
                    v.line(bar_key(d), (a, z + into * off), (c, z + into * off))
        # The piles under the beam: a stub with a break line, up to the soffit (the part inside the beam
        # hidden, up to its head) or to its head where that is below the soffit (the gap dimensioned and
        # the head's level marked on the first of them), and its mark under it.
        gap_shown = False
        # (a corner part's beam: a pile on its mitre, past its designed end, drawn where it stands)
        drawn = [
            (u, p, i)
            for u, p, i in under
            if pa - 1.0 <= u <= pb + 1.0 or (k == 0 and u < pa) or (k == n - 1 and u > pb)
        ]
        gap_at = _gap_spot(v, drawn, head_z, H, below, (pa, pb, length), cut, top is not None)
        for u, p, i in drawn:
            r = p["diameter_mm"] / 2
            zh = head_z(p)
            zt = min(zh, -H / 2)
            v.line("concrete", (u - r, zt), (u - r, below))
            v.line("concrete", (u + r, zt), (u + r, below))
            zz = [(u - r, below), (u - r / 3, below + 0.8 * s), (u + r / 3, below - 0.8 * s), (u + r, below)]
            for q0, q1 in zip(zz[:-1], zz[1:], strict=True):
                v.line("concrete", q0, q1)
            if zh < -H / 2 - 1.0:
                v.line("concrete", (u - r, zh), (u + r, zh))
                if not gap_shown and gap_at is not None and abs(u - gap_at[0]) < 1e-6:
                    _, side, x_tag, t_side = gap_at  # side 1: the gap's dimension left of the stub
                    v.dim((u - side * r, -H / 2), (u - side * r, zh), -3 * s * side)
                    _level_tag(v, (x_tag, zh), f"{p['head_level_m']:+.2f}", "PILE HEAD (CHECK GAP)", t_side)
                    gap_shown = True
            elif zh > -H / 2 + 1.0:
                v.line("hidden", (u - r, -H / 2), (u - r, zh))
                v.line("hidden", (u + r, -H / 2), (u + r, zh))
                v.line("hidden", (u - r, zh), (u + r, zh))
            _ctext(v, (u, below - 3.5 * s), marks[(p["element"], p.get("part", "pile"), i)], 1.0)
        # The distances along the beam: the ends (or match lines) and the piles, under the marks.
        ys = below - 9 * s
        pts = [pa] + [u for u, _, _ in under if pa + 1.0 < u < pb - 1.0] + [pb]
        pts = [u for u, _, _ in under if k == 0 and u < pa - 50.0] + pts
        pts += [u for u, _, _ in under if k == n - 1 and u > pb + 50.0]
        for q0, q1 in zip(pts[:-1], pts[1:], strict=True) if len(pts) > 2 else []:
            v.dim((q0, ys + 3 * s), (q1, ys + 3 * s), -3 * s)  # an offset: a real Revit dimension
        v.dim(
            (pa, H / 2), (pb, H / 2), 16 * s, f"{_mm(pb - pa)}" + ("" if n == 1 else f" (OF {_mm(length)})")
        )
        # Rooms cut into the beam: hidden behind its side, named over the beam (their own sections).
        for rm in b.get("rooms") or []:
            ra, rb = (rm["start_m"] - s0) * 1000, (rm["end_m"] - s0) * 1000
            ra, rb = max(ra, pa), min(rb, pb)
            if rb - ra < 1.0 or len(rm.get("void_mm") or []) < 4:
                continue
            z0, z1 = rm["void_mm"][2], min(rm["void_mm"][3], H / 2)
            for q0, q1 in (
                ((ra, z0), (rb, z0)),
                ((ra, z0), (ra, z1)),
                ((rb, z0), (rb, z1)),
                ((ra, z1), (rb, z1)),
            ):
                v.line("hidden", q0, q1)
            _ctext(v, ((ra + rb) / 2, H / 2 + 4 * s), rm["name"].upper(), 1.0)
        # Construction joints: a stop end across the beam, a level joint along it.
        for j in b.get("construction_joints") or []:
            if j.get("at_m") is not None:
                u = (j["at_m"] - s0) * 1000
                if pa <= u <= pb:
                    v.line("zones", (u, H / 2 + 5 * s), (u, -H / 2 - 5 * s))
                    _ctext(v, (u, H / 2 + 7 * s), "C.J.", 1.0)
            h = j.get("height_above_soffit_mm")
            if h is not None and 0 < h < H:
                v.line("zones", (pa, -H / 2 + h), (pb, -H / 2 + h))
                v.text((pb + 2 * s, -H / 2 + h + 0.5 * s), "C.J.", 1.0)
        # Leaders: the labels in a column left of the part, top to bottom, each to its bars (or a link)
        # a little into the part; the laps (or "THROUGHOUT") on a second line under the label.
        rows: list[tuple[str, str, str]] = []
        for g in ("top", "links", "sides", "bottom"):
            if g == "links" and sp:
                rows.append((g, _links_words(links), "THROUGHOUT"))
            elif g in groups:
                d = max(dd for _, dd in groups[g]["layers"])
                rows.append((g, groups[g]["label"], f"LAPS {_mm(_lap_mm(d, lap_factor))}" if lapped else ""))
        x_end = pa - 6 * s
        first = _first_link_after(pa + 300.0, links) if sp else pa + 300.0
        # A label (and the line under it) clear of the next one down.
        pitch = max((H - 2.0 * s) / max(len(rows) - 1, 1), (7.0 if any(m for *_, m in rows) else 4.0) * s)
        for i, (g, words, more) in enumerate(rows):
            y = H / 2 - 1.0 * s - i * pitch
            if g == "links":
                tip = (first + 2 * sp, y - 3.0 * s)
            else:
                zs = [z for z, _ in groups[g]["layers"]]
                z = min(zs, key=lambda z: abs(z - y))
                tip = (first + sp / 2 + (0 if g != "sides" else sp), z)
            at = (x_end - _tw(v, words), y)
            v.leader(tip, at, words)
            if more:
                v.text((at[0], y - 3.6 * s), more, 1.0)
        if not sp and b.get("bars"):  # no links in the design: said where they would run
            words = "NO LINKS DESIGNED: CHECK"
            v.leader((first + 300.0, -H / 2 + cover), (x_end - _tw(v, words), -H / 2 - 6 * s), words, 1.0)
        # The levels, right of the part.
        if top is not None:
            x = pb + (6 if pb > length - 1.0 else 9) * s
            _level_tag(v, (x, H / 2), f"{top:+.2f}", "TOP OF BEAM")
            _level_tag(v, (x, -H / 2), f"{top - H / 1000:+.2f}", "SOFFIT")
        # The section mark A, looking along the beam.
        if pa <= cut <= pb:
            for y0, y1 in ((H / 2 + 1.5 * s, H / 2 + 7 * s), (-H / 2 - 1.5 * s, -H / 2 - 7 * s)):
                v.line("dims", (cut, y0), (cut, y1))
                _arrow(v, (cut, y1), (cut + 5 * s, y1))
                _ctext(v, (cut + 7.5 * s, y1), "A", 1.4)
        v.caption.append(
            f"{_mm(W)} x {_mm(H)}, {length / 1000:.2f} m long in {along} direction from {along} = {s0:+.2f} m"
            + (f", top of beam {top:+.2f}" if top is not None else "")
        )
        if lapped:
            v.caption.append(
                f"Bars lapped {lap_factor:g}ø past the {STOCK_MM / 1000:g} m stock length, staggered: half"
                f" the bars lap at every other mark ({STOCK_MM / 2000:g} m apart)"
            )
        if under:
            v.caption.append(
                "Under the beam: "
                + ", ".join(sorted({_type_words(p) for _, p, _ in under}))
                + " (pile layout plan)"
            )
        twin = [
            _twin_words(p, i, False)
            for u, p, i in under
            if pa - 1.0 <= u <= pb + 1.0 and p["positions"][i].get("twins")
        ]
        if twin:
            v.caption.append(f"CHECK: {TWIN_WORDS}: " + ", ".join(twin))
        if low_heads and top is not None:
            v.caption.append(
                f"Pile heads below the soffit ({top - H / 1000:+.2f}) as designed, to be checked: "
                + ", ".join(
                    f"{_pile_prefixes(piles)[(p['element'], p.get('part', 'pile'))]} {p['head_level_m']:+.2f}"
                    f" ({_mm(g)} below)"
                    for p, g in low_heads
                )
            )
        beyond = [(u, p, i) for u, p, i in under if u < -1.0 or u > length + 1.0]
        if beyond:
            v.caption.append(
                "On the corner's mitre past the beam's designed end (its end mitred on the pile layout plan),"
                " drawn where they stand: "
                + ", ".join(
                    f"{marks[(p['element'], p.get('part', 'pile'), i)]} ({along} {s0 + u / 1000:+.2f})"
                    for u, p, i in beyond
                )
            )
        if past:
            v.caption.append(
                "In line past the beam's ends, not drawn (pile layout plan, to be checked): "
                + ", ".join(
                    f"{marks[(p['element'], p.get('part', 'pile'), i)]} ({along} {s0 + u / 1000:+.2f})"
                    for u, p, i in past
                )
            )
        for j in b.get("construction_joints") or []:
            for words in [x["label"] for x in j.get("additional") or []] or ["no additional bars"]:
                v.caption.append(f"Construction joint, {j['where']}: {words}")
        out.append(v)
    return out


def _gap_spot(
    v: View,
    drawn: Under,
    head_z: Callable[[dict[str, Any]], float],
    H: float,
    below: float,
    ends: tuple[float, float, float],
    cut: float,
    levels: bool,
) -> tuple[float, int, float, int] | None:
    """Where a beam elevation's part dimensions the gap under the soffit to a pile head below it and marks
    the head's level: the pile (mm along the beam), the side of its stub the dimension goes (1: left, -1:
    right), and where the level mark goes (``_level_tag``'s point and side). The first of those piles (in
    order) and way round (the dimension and the level each side of the stub, else both on one side, the
    level past the dimension's words) whose words keep clear of the other stubs, the section mark A, the
    match lines, the bars' labels left of the part and the levels right of it; where none can, the first
    pile with the dimension left and the level right. None: no head below the soffit."""
    s = v.scale
    pa, pb, length = ends
    low = [(u, p) for u, p, _ in drawn if head_z(p) < -H / 2 - 1.0]
    if not low:
        return None
    big = 1e12
    blocks = [(u - p["diameter_mm"] / 2, below - s, u + p["diameter_mm"] / 2, -H / 2) for u, p, _ in drawn]
    if pa <= cut <= pb:
        blocks.append((cut - 0.5 * s, -H / 2 - 9 * s, cut + 9 * s, -H / 2 - 1.5 * s))
    blocks.append((-big, -H / 2 - 3 * s, pa - 1.0 * s, big))
    if levels:
        blocks.append((pb + 4 * s, -H / 2 - 3 * s, big, -H / 2 + 3 * s))
    blocks += [
        (x - 0.5 * s, -big, x + 0.5 * s, big) for x in (pa, pb) if 1.0 < x < length - 1.0
    ]  # match lines
    for u, p in low:
        r, zh = p["diameter_mm"] / 2, head_z(p)
        tag = max(_tw(v, f"{p['head_level_m']:+.2f}", 0.9), _tw(v, "PILE HEAD (CHECK GAP)", 0.7))
        gap = 0.8 * s + _tw(v, _mm(-H / 2 - zh), 0.9)
        others = [b for b in blocks if not (abs(b[0] - (u - r)) < 1e-6 and abs(b[2] - (u + r)) < 1e-6)]
        for d_side, t_side in ((1, 1), (-1, -1), (-1, 1), (1, -1)):  # 1: the dimension left, the level right
            x_dim = u - d_side * (r + 3 * s)
            dim = (x_dim - gap, zh, u - r, -H / 2) if d_side > 0 else (u + r, zh, x_dim + gap, -H / 2)
            # The level right of the stub (or left), past the dimension's words where they are that side.
            x_tag = (
                u + t_side * (r + 2 * s)
                if d_side == t_side
                else (dim[2] + 2 * s if t_side > 0 else dim[0] - 2 * s)
            )
            box = (
                (x_tag - 1.5 * s, zh - 2.6 * s, x_tag + 2.5 * s + tag, zh + 2.85 * s)
                if t_side > 0
                else (x_tag - 2.5 * s - tag, zh - 2.6 * s, x_tag + 1.5 * s, zh + 2.85 * s)
            )
            if not any(_hit(dim, b) or _hit(box, b) for b in others):
                return u, d_side, x_tag, t_side
    u, p = low[0]
    return u, 1, u + p["diameter_mm"] / 2 + 2 * s, 1


def _first_link_after(u: float, links: dict[str, Any]) -> float:
    """The first link at or past ``u`` (mm along the beam; the first link 50 mm from the start)."""
    sp = float(links.get("spacing_mm") or 0) or 1.0
    return 50.0 + math.ceil(max(u - 50.0, 0.0) / sp - 1e-9) * sp


def _lap_mm(d: float, lap_factor: float) -> float:
    """A lap (mm): the lap factor x Ø, up to 5 mm."""
    return math.ceil(lap_factor * d / 5 - 1e-9) * 5.0


def _type_words(p: dict[str, Any]) -> str:
    return ("king piles of the " if p.get("part") == "infill" else "") + p["element"]


def _sheet_angle(frame: dict[str, Any] | None) -> float:
    """The angle on the plan (degrees, reading left to right or upwards) of a part's own Y: along it."""
    a = -(frame or {}).get("rotation_deg", 0.0)  # plan_pt turns the model a quarter turn: Y runs across
    a = (a + 180.0) % 360.0 - 180.0
    return a + 180.0 if a <= -90.0 else a - 180.0 if a > 90.0 else a


def _part_grids(
    v: View,
    piles: list[dict[str, Any]],
    hosts: list[tuple[tuple[float, float, float, float], dict[str, Any] | None, int]],
    tight_mm: float,
) -> list[str]:
    """A corner berth's grid on its layout plan, part by part, each square to its part (in its own axes):
    a chain line through each row of piles (lettered from the sea, on from the last part's) and each
    column of the bearing piles (numbered on along the berth), the bubbles away from the corner (the
    first part's at its start, the others' at their ends), the rows' spacings by their bubbles and the
    columns' on the land side. The coordinates are not constant along a turned line: the setting-out is
    in the table. Returns what each part's grid is, for the notes."""
    s = v.scale
    r_b = BUBBLE_MM / 2 * s
    groups: dict[int, tuple[dict[str, Any] | None, list[tuple[tuple[float, float], dict[str, Any]]]]] = {}
    for p in piles:
        for q in p["positions"]:
            got = _host_of(hosts, q["x"], q["y"])
            if got is None:
                continue
            _, fr, order = hosts[got[0]]
            groups.setdefault(order, (fr, []))[1].append((turn_mm(fr, q["x"] * 1000, q["y"] * 1000), p))
    words = []
    letters = numbers = 0
    first = min(groups) if groups else 0
    for order in sorted(groups):
        fr, members = groups[order]
        hb = [bb for bb, _, o in hosts if o == order]
        hx0, hx1 = min(b[0] for b in hb), max(b[1] for b in hb)
        hy0, hy1 = min(b[2] for b in hb), max(b[3] for b in hb)

        def g(x: float, y: float, fr: dict[str, Any] | None = fr) -> tuple[float, float]:
            return plan_pt(*turn_mm(fr, x, y, back=True))

        rows = sorted(_grid_lines([xy[0] for xy, _ in members], tight_mm), reverse=True)
        bearing = [xy for xy, p in members if p.get("part") != "infill"] or [xy for xy, _ in members]
        cols = _grid_lines([xy[1] for xy in bearing], tight_mm)
        # A part turned other than by quarter turns has the plan's setting-out (to 10 mm) turned into its
        # axes with millimetres of noise: its lines go to whole GRID_STEP_MM apart.
        turned = abs(math.remainder((fr or {}).get("rotation_deg", 0.0), 90.0)) > 1e-6
        if turned:
            rows, cols = _snap_lines(rows), _snap_lines(cols)
        start = order == first
        y_b = hy0 - 16.5 * s if start else hy1 + 16.5 * s  # the rows' bubbles, away from the corner
        ys = [xy[1] for xy, _ in members]
        y_far = max(ys) + 3 * s if start else min(ys) - 3 * s  # the rows run past the part's own piles
        sgn = -1 if start else 1
        r_first = letters
        for x in rows:
            v.line("grid", g(x, y_b), g(x, y_far))
            _bubble(v, g(x, y_b + sgn * r_b), _letter(letters))
            letters += 1
        x_b = hx0 - 16.5 * s  # the columns' bubbles on the land side
        c_first = numbers
        for y in cols:
            v.line("grid", g(hx1, y), g(x_b, y))
            numbers += 1
            _bubble(v, g(x_b - r_b, y), str(numbers))
        y_d = hy0 - 6 * s if start else hy1 + 6 * s
        # The spacings' words along their lines, on the side of the bubbles (level words beside a turned or
        # upright line run into the next chain).
        away_r = (g(0.0, sgn * 1000.0)[0] - g(0.0, 0.0)[0], g(0.0, sgn * 1000.0)[1] - g(0.0, 0.0)[1])
        away_c = (g(-1000.0, 0.0)[0] - g(0.0, 0.0)[0], g(-1000.0, 0.0)[1] - g(0.0, 0.0)[1])
        for a, b in zip(rows[:-1], rows[1:], strict=True):
            _dim_along(v, g(a, y_d), g(b, y_d), away_r)
        for a, b in zip(cols[:-1], cols[1:], strict=True):
            _dim_along(v, g(hx0 - 6 * s, a), g(hx0 - 6 * s, b), away_c)
        if len(cols) > 2:
            _dim_along(v, g(hx0 - 11 * s, cols[0]), g(hx0 - 11 * s, cols[-1]), away_c)
        # The sea beyond the part's front, by the middle of its front (the outline furthest to sea).
        front = max(hb, key=lambda b: b[1])
        _ctext(v, g(hx1 + 8 * s, (front[2] + front[3]) / 2), "SEA", 1.4, _sheet_angle(fr))
        name = (fr or {}).get("part") or "the berth"
        got = []
        if rows:
            got.append(f"rows {_letter(r_first)}" + (f" to {_letter(letters - 1)}" if len(rows) > 1 else ""))
        if cols:
            got.append(f"lines {c_first + 1}" + (f" to {numbers}" if len(cols) > 1 else ""))
        if got:
            words.append(
                f"{' and '.join(got)} in {name.upper()}".upper()
                + (f" (SPACINGS TO {GRID_STEP_MM:.0f} mm, THE SETTING-OUT TABLE GOVERNS)" if turned else "")
            )
    return words


def _snap_lines(vals: list[float]) -> list[float]:
    """Grid lines (mm) each to the nearest of one set of lines GRID_STEP_MM apart, the set placed where
    the lines sit on the whole (the circular mean of their remainders): their spacings come out whole
    steps, the lines no more than half a step from where they were."""
    if not vals:
        return vals
    k = 2 * math.pi / GRID_STEP_MM
    o = math.atan2(sum(math.sin(k * x) for x in vals), sum(math.cos(k * x) for x in vals)) / k
    return [o + round((x - o) / GRID_STEP_MM) * GRID_STEP_MM for x in vals]


def _dim_along(v: View, a: tuple[float, float], b: tuple[float, float], out: tuple[float, float]) -> None:
    """A dimension from a to b (its line on a-b) with its words along the line, reading left to right or
    upward, on the side of it towards ``out`` (a direction on the view): View.dim writes them level, which
    beside a turned or upright line runs into the next chain of a corner part's grid."""
    v.dim(a, b, 0.0)
    if not v.items or v.items[-1]["type"] != "dim":
        return
    it = v.items[-1]
    t = next((x for x in it["fallback"] if x["type"] == "text"), None)
    length = math.dist(a, b)
    if t is None or length < 1.0:
        return
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    ang = math.degrees(math.atan2(uy, ux))
    ang = ang + 180.0 if ang <= -90.0 else ang - 180.0 if ang > 90.0 else ang
    ca, sa = math.cos(math.radians(ang)), math.sin(math.radians(ang))
    nx, ny = (-uy, ux) if -uy * out[0] + ux * out[1] >= 0 else (uy, -ux)
    h = t["h"]
    w = 0.65 * h * len(t["text"])  # as _ctext centres a text
    off = 0.6 * v.scale + h / 2
    cx, cy = (a[0] + b[0]) / 2 + nx * off, (a[1] + b[1]) / 2 + ny * off
    t["at"] = _pt((cx - ca * w / 2 + sa * h / 2, cy - sa * w / 2 - ca * h / 2))
    if abs(ang) > 1e-6:
        t["rot"] = round(ang, 3)
    else:
        t.pop("rot", None)


def _part_axes(v: View, at: tuple[float, float], frame: dict[str, Any]) -> float:
    """A corner part's own axes on its berth's layout plan, its top left at ``at``: an arrow each along the
    part's Y (along the berth) and X (to the sea) as they run on the sheet, their words beyond the tips and
    "PART n AXES" over them. Returns its right edge."""
    s = v.scale
    h = TEXT_MM * s
    a = math.radians(frame["rotation_deg"])
    # plan_pt of the part's Y, (sin, cos) in the plan, and of its X, (cos, -sin).
    dirs = [
        ((math.cos(a), -math.sin(a)), "Y (ALONG THE BERTH)"),
        ((-math.sin(a), -math.cos(a)), "X (TO THE SEA)"),
    ]
    for length in (12 * s, 18 * s, 24 * s):  # longer arrows where the words would meet
        boxes = []
        for (ux, uy), words in dirs:
            # The words off the tip the way the arrow points: after it, before it or centred on it, each way.
            tw = 0.65 * h * len(words)  # as _ctext centres a text
            tx, ty, g = ux * length, uy * length, 1.5 * s
            x0 = tx + g if ux > 0.38 else tx - g - tw if ux < -0.38 else tx - tw / 2
            y0 = ty + g if uy > 0.38 else ty - g - h if uy < -0.38 else ty - h / 2
            boxes.append((x0, y0, x0 + tw, y0 + h))
        if not _hit(boxes[0], boxes[1], s):
            break
    head = f"{frame.get('part') or 'part'} axes".upper()
    tips = [(ux * length, uy * length) for (ux, uy), _ in dirs]
    x0 = min([0.0] + [b[0] for b in boxes] + [t[0] for t in tips])
    x1 = max([x0 + _tw(v, head)] + [b[2] for b in boxes] + [t[0] for t in tips])
    y1 = max([0.0] + [b[3] for b in boxes] + [t[1] for t in tips])
    ox, oy = at[0] - x0, at[1] - y1 - 1.5 * s - h
    v.text((ox + x0, oy + y1 + 1.5 * s), head)
    for (tx, ty), b, (_, words) in zip(tips, boxes, dirs, strict=True):
        _arrow(v, (ox, oy), (ox + tx, oy + ty))
        v.text((ox + b[0], oy + b[1]), words)
    return ox + x1


def _name_along(
    v: View,
    taken: list[tuple[float, float, float, float]],
    words: str,
    frame: dict[str, Any] | None,
    x: float,
    offsets: list[float],
    y0: float,
    y1: float,
) -> None:
    """An element's name along it on a corner berth's layout plan (in its part's own axes: its line at
    ``x`` mm plus one of ``offsets``, from y0 to y1), where it is clearest of what is ``taken``."""
    s = v.scale
    h = TEXT_MM * s
    ang = _sheet_angle(frame)
    ux, uy = math.cos(math.radians(ang)), math.sin(math.radians(ang))
    nx, ny = -uy, ux
    tw = _tw(v, words)
    best = None
    k = 0
    for f in (0.5, 0.35, 0.65, 0.2, 0.8):
        for xo in offsets:
            cx, cy = plan_pt(*turn_mm(frame, x + xo, y0 + f * (y1 - y0), back=True))
            at = (cx - ux * tw / 2 - nx * h / 2, cy - uy * tw / 2 - ny * h / 2)
            cs = [
                (at[0] + a * ux * tw + b * nx * h, at[1] + a * uy * tw + b * ny * h)
                for a in (0, 1)
                for b in (0, 1)
            ]
            bb = (min(c[0] for c in cs), min(c[1] for c in cs), max(c[0] for c in cs), max(c[1] for c in cs))
            cost = sum(_overlap(bb, o) for o in taken)
            if best is None or (cost, k) < best[0]:
                best = ((cost, k), at, bb)
            k += 1
    if best is None:
        return
    v.text(best[1], words, 1.0, ang)
    taken.append(best[2])


def _layout_view(data: dict[str, Any], st: DrawingSettings) -> list[View]:
    """The section's general arrangement: one plan (1:200, 1:100 for a small section) drawn as the office
    draws plans (``plan_pt``: the berth left to right, the sea at the bottom): the deck and beam outlines,
    the front wall, every pile at its place with its mark, grid lines through the pile rows (lettered from
    the sea) and columns (numbered along the berth) with their bubbles, coordinates and spacings, the
    axes, and beside the plan a table of the pile types, notes (what the setting-out is measured from,
    pile heads below the soffit they connect to, piles outside the deck and beams) and the setting-out of
    every pile. A pile outside every deck and beam of the section is drawn dashed and marked *. None for
    a wall on its own."""
    piles = [p for p in data.get("piles") or [] if p.get("positions")]
    beams = [
        b
        for b in data.get("beams") or []
        if b.get("along") in ("X", "Y") and b.get("start_m") is not None and b.get("end_m") is not None
    ]
    slabs = [d for d in data.get("slabs") or [] if (d.get("box_m") or {}).get("X")]
    walls = [w for w in data.get("diaphragm_walls") or [] if w.get("line_m")]
    if not piles or not (slabs or beams or any(p.get("part") != "infill" for p in piles)):
        return []

    def beam_box(b: dict[str, Any], run_on: bool = True) -> tuple[float, float, float, float]:
        """x0, x1, y0, y1 (model mm; a corner part's in its own axes, run on to its corner's mitre)."""
        c, w = (b.get("centre_m") or 0.0) * 1000, b.get("width_mm") or 0.0
        s0, s1 = sorted((b["start_m"] * 1000, b["end_m"] * 1000))
        bb = (c - w / 2, c + w / 2, s0, s1) if b["along"] == "Y" else (s0, s1, c - w / 2, c + w / 2)
        return _to_mitre(bb, b.get("frame"), planes.get(_part_order(b), []))[0] if run_on else bb

    # Each deck and beam in its own axes with its part (a corner berth's parts are turned): beams first.
    hosts = _hosts({"beams": beams, "slabs": slabs})
    framed = any(fr for _, fr, _ in hosts)
    # The design leaves out the piles outside the model's deck and beams (design.edges; listed in the
    # notes). A design made before it did keeps them: those beyond the deck and beams' end trim and
    # OUTSIDE_M more are drawn dashed, marked * and noted. The piles in the end strips stand under the
    # real deck: drawn as any other.
    far = ((data.get("end_trim_m") or 0.0) + OUTSIDE_M) * 1000
    flagged = {
        (p["element"], p.get("part", "pile"), i)
        for p in piles
        for i, q in enumerate(p["positions"])
        if hosts and _gap_mm(hosts, q["x"], q["y"]) > far + 1.0
    }
    boxes = []
    for bb, fr, _ in hosts:  # in the plan's axes
        cs = [turn_mm(fr, x, y, back=True) for x in bb[:2] for y in bb[2:]]
        boxes.append(
            (min(c[0] for c in cs), max(c[0] for c in cs), min(c[1] for c in cs), max(c[1] for c in cs))
        )
    for p in piles:
        r = p["diameter_mm"] / 2
        boxes += [
            (q["x"] * 1000 - r, q["x"] * 1000 + r, q["y"] * 1000 - r, q["y"] * 1000 + r)
            for q in p["positions"]
        ]
    for w in walls:
        (xa, ya), (xb, yb) = w["line_m"][0], w["line_m"][-1]
        t = (w.get("thickness_mm") or 0.0) / 2
        boxes.append(
            (min(xa, xb) * 1000 - t, max(xa, xb) * 1000 + t, min(ya, yb) * 1000 - t, max(ya, yb) * 1000 + t)
        )
    X0, X1 = min(b[0] for b in boxes), max(b[1] for b in boxes)
    Y0, Y1 = min(b[2] for b in boxes), max(b[3] for b in boxes)
    scale = 100 if max(X1 - X0, Y1 - Y0) <= LAYOUT_SMALL_MM else 200
    section = data.get("section") or ""
    v = View(
        "Pile layout plan",
        f"{section}: pile layout plan" if section else "Pile layout plan",
        scale,
        "Pile layout",
        (0.0, 0.0),
        "the model origin (X = 0, Y = 0)",
    )
    v.group = "layout"
    s = scale
    h = TEXT_MM * s  # the plan's text: 2.5 mm on paper
    pt = plan_pt

    left, right, top, bottom = Y0, Y1, -X0, -X1  # the plan's edges on the sheet

    # The deck: its edges where no beam stands on them (a beam's outline stands for it there; the ends
    # run between the beams' inner faces); the beams; the walls.
    def gpt(fr: dict[str, Any] | None) -> Callable[[float, float], tuple[float, float]]:
        """A point in a part's own axes (mm) on the plan."""
        return lambda x, y: pt(*turn_mm(fr, x, y, back=True))

    # A corner berth's parts stop at the line halving the turn at each corner (their boxes run past it).
    planes = corner_planes({o: fr for _, fr, o in hosts if fr})

    def part_line(d: dict[str, Any]) -> Callable[[str, tuple[float, float], tuple[float, float]], None]:
        fr, cuts = d.get("frame"), planes.get(_part_order(d), [])

        def draw(layer: str, a: tuple[float, float], b: tuple[float, float]) -> None:
            got = clip_segment(turn_mm(fr, *a, back=True), turn_mm(fr, *b, back=True), cuts)
            if got and math.dist(*got) > 1.0:
                v.line(layer, pt(*got[0]), pt(*got[1]))

        return draw

    for d in slabs:
        fr, line = d.get("frame"), part_line(d)
        along_y = [beam_box(b) for b in beams if b["along"] == "Y" and _part_name(b) == _part_name(d)]
        (x0, x1), (y0, y1) = d["box_m"]["X"], d["box_m"]["Y"]
        x0, x1, y0, y1 = x0 * 1000, x1 * 1000, y0 * 1000, y1 * 1000
        (x0, x1, y0, y1), _ = _to_mitre((x0, x1, y0, y1), fr, planes.get(_part_order(d), []))
        for x in (x0, x1):
            on = sorted((bb[2], bb[3]) for bb in along_y if bb[0] - 500 <= x <= bb[1] + 500)
            free, at = [], y0
            for a, b in on:
                if a > at:
                    free.append((at, min(a, y1)))
                at = max(at, b)
            free.append((at, y1))
            for a, b in free:
                if b - a > 1.0:
                    line("concrete", (x, a), (x, b))
        for y in (y0, y1):
            ends = [bb for bb in along_y if bb[2] - 500 <= y <= bb[3] + 500]
            lo = max([x0] + [bb[1] for bb in ends if bb[0] - 500 <= x0 <= bb[1] + 500])
            hi = min([x1] + [bb[0] for bb in ends if bb[0] - 500 <= x1 <= bb[1] + 500])
            line("concrete", (lo, y), (hi, y))
    for b in beams:
        bb, fr = beam_box(b), b.get("frame")
        if not fr:
            v.rect("concrete", pt(bb[0], bb[2]), pt(bb[1], bb[3]))
            continue
        # A corner part's beam: its outline turned into the plan, mitred where the part stops.
        cs = [
            turn_mm(fr, x, y, back=True)
            for x, y in ((bb[0], bb[2]), (bb[1], bb[2]), (bb[1], bb[3]), (bb[0], bb[3]))
        ]
        cs = clip_polygon(cs, planes.get(_part_order(b), []))
        for c0, c1 in zip(cs, cs[1:] + cs[:1], strict=True):
            if math.dist(c0, c1) > 1.0:
                v.line("concrete", pt(*c0), pt(*c1))
    for w in walls:
        (xa, ya), (xb, yb) = w["line_m"][0], w["line_m"][-1]
        a, b = (xa * 1000, ya * 1000), (xb * 1000, yb * 1000)
        length = math.dist(a, b)
        if length > 1.0:
            t = (w.get("thickness_mm") or 0.0) / 2
            nx, ny = -(b[1] - a[1]) / length * t, (b[0] - a[0]) / length * t
            for sgn in (1, -1):
                v.line("concrete", pt(a[0] + sgn * nx, a[1] + sgn * ny), pt(b[0] + sgn * nx, b[1] + sgn * ny))
            for p0 in (a, b):
                v.line("concrete", pt(p0[0] + nx, p0[1] + ny), pt(p0[0] - nx, p0[1] - ny))
    # The piles (dashed where flagged); between the king piles of a combi wall its sheet piles (a double
    # trough each gap).
    for p in piles:
        r = p["diameter_mm"] / 2
        for i, q in enumerate(p["positions"]):
            out = (p["element"], p.get("part", "pile"), i) in flagged
            v.circle("hidden" if out else "concrete", pt(q["x"] * 1000, q["y"] * 1000), r)
        if p.get("part") != "infill":
            continue
        pos = sorted(p["positions"], key=lambda q: q["y"])
        for qa, qb in zip(pos[:-1], pos[1:], strict=True):
            xa, ya, xb, yb = qa["x"] * 1000, qa["y"] * 1000, qb["x"] * 1000, qb["y"] * 1000
            gap = yb - ya - 2 * r
            if abs(xb - xa) > 300 or not 300 < gap < 6000:
                continue
            dd = min(400.0, 0.25 * gap)
            ys = [ya + r + gap * f for f in (0.0, 0.15, 0.35, 0.65, 0.85, 1.0)]
            xs = [0.0, dd, dd, -dd, -dd, 0.0]
            line = [pt((xa + xb) / 2 + dx, y) for dx, y in zip(xs, ys, strict=True)]
            for c0, c1 in zip(line[:-1], line[1:], strict=True):
                v.line("concrete", c0, c1)
    # Grid: a line through each row of piles, lettered from the sea, and each column of the bearing
    # piles (the king piles' only where there are no others), numbered along the berth; a line through
    # two piles or more, none closer than one and a half bubbles. Each is a single chain line; its
    # coordinate (the setting-out's axes) is written at its bubble.
    tight_mm = 1.5 * BUBBLE_MM * s
    r_b = BUBBLE_MM / 2 * s
    grid_words: list[str] = []
    if not framed:
        xs_all = [q["x"] * 1000 for p in piles for q in p["positions"]]
        rows = sorted(_grid_lines(xs_all, tight_mm), reverse=True)
        bearing = [p for p in piles if p.get("part") != "infill"] or piles
        cols = _grid_lines([q["y"] * 1000 for p in bearing for q in p["positions"]], tight_mm)
        col_top = top + 16.5 * s
        row_left = left - 16.5 * s
        x_left = row_left - 2 * r_b
        for i, x in enumerate(rows):
            y = -x
            v.line("grid", (row_left, y), (right + 3 * s, y))
            _bubble(v, (row_left - r_b, y), _letter(i))
            words = f"X = {x / 1000:+.3f}"
            tx = row_left - 2 * r_b - 1.5 * s - _tw(v, words)
            v.text((tx, y - 0.4 * TEXT_MM * s), words, 1.0)
            x_left = min(x_left, tx)
        coord_top = col_top + 2 * r_b
        for j, y in enumerate(cols):
            v.line("grid", (y, bottom), (y, col_top))
            _bubble(v, (y, col_top + r_b), str(j + 1))
            words = f"Y = {y / 1000:+.3f}"
            v.text((y + 0.5 * TEXT_MM * s, col_top + 2 * r_b + 1.5 * s), words, 1.0, 90)
            coord_top = max(coord_top, col_top + 2 * r_b + 1.5 * s + _tw(v, words))
        for y0, y1 in zip(rows[:-1], rows[1:], strict=True):
            v.dim((left, -y0), (left, -y1), 6 * s)
        for x0, x1 in zip(cols[:-1], cols[1:], strict=True):
            v.dim((x0, top), (x1, top), 6 * s)
        if len(cols) > 2:
            v.dim((cols[0], top), (cols[-1], top), 11 * s)
    else:
        rows = []  # a corner berth: each part's grid square to that part, in its own axes
        grid_words = _part_grids(v, piles, hosts, tight_mm)
        bb_all = box(v.items)
        x_left, coord_top = bb_all[0], bb_all[3]
        bottom = min(bottom, bb_all[1])

    # Each pile's mark (with * where flagged): up and right of it, upright where its row is tight; the
    # king piles at the sea edge upright under the plan, with their spacings under the marks.
    marks = _pile_marks(piles)

    def mark(p: dict[str, Any], i: int) -> str:
        key = (p["element"], p.get("part", "pile"), i)
        return marks[key] + ("*" if key in flagged else "")

    low = bottom
    # Where a mark may go round its pile (bottom left of the text, its angle), the first clear of the
    # marks already placed and the piles taken (upright first in a tight row).
    taken = _taken(v.items)
    # ... and clear of the dimensions' words and of the outlines' and dimensions' lines where it can be.
    taken += [
        _turned_box(t) for it in v.items if it["type"] == "dim" for t in it["fallback"] if t["type"] == "text"
    ]
    edges = _edges(v.items, ("concrete", "dims"))
    rings = [(pt(q["x"] * 1000, q["y"] * 1000), p["diameter_mm"] / 2) for p in piles for q in p["positions"]]

    def nearer_other(bb: tuple[float, float, float, float], own: tuple[float, float], r: float) -> bool:
        """Whether a mark's box comes nearer another pile than its own (and would read as that one's)."""

        def gap(c: tuple[float, float], rc: float) -> float:
            dx, dy = max(bb[0] - c[0], 0.0, c[0] - bb[2]), max(bb[1] - c[1], 0.0, c[1] - bb[3])
            return math.hypot(dx, dy) - rc

        mine = gap(own, r)
        return any(gap(c, rc) < mine - 1.0 for c, rc in rings if math.dist(c, own) > 1.0)

    def spots(cx: float, cy: float, r: float, w: float, tight: bool) -> list[tuple[float, float, float]]:
        right, left = cx + 0.8 * r + 0.5 * s, cx - 0.8 * r - 0.5 * s - w
        out = [
            (right, cy + 0.55 * r, 0.0),
            (cx + 0.7 * r + h, cy + 0.7 * r, 90.0),
            (left, cy + 0.55 * r, 0.0),
            (right, cy - 0.55 * r - h, 0.0),
            (left, cy - 0.55 * r - h, 0.0),
            (cx - 0.7 * r, cy + 0.7 * r, 90.0),
            (cx - w / 2, cy + r + 0.5 * s, 0.0),
            (cx - w / 2, cy - r - 0.5 * s - h, 0.0),
        ]
        return [out[1], out[0], *out[2:]] if tight else out

    for p in piles:
        r = p["diameter_mm"] / 2
        pos = p["positions"]
        words = [mark(p, i) for i in range(len(pos))]
        w = max(_tw(v, m) for m in words)
        ys = sorted(q["y"] * 1000 for q in pos)
        tight = min([b - a for a, b in zip(ys[:-1], ys[1:], strict=True) if b - a > 300] or [1e9])
        at_sea = p.get("part") == "infill" and all(X1 - q["x"] * 1000 < 2000 + r for q in pos)
        for q, m in zip(pos, words, strict=True):
            cx, cy = pt(q["x"] * 1000, q["y"] * 1000)
            if at_sea:
                ytop = min(bottom, cy - r) - 1.5 * s
                v.text((cx + h / 2, ytop - _tw(v, m)), m, 1.0, 90)
                low = min(low, ytop - w)
                continue
            mw = _tw(v, m)
            best = None
            for k, (tx, ty, rot) in enumerate(spots(cx, cy, r, mw, tight < 0.75 * r + w + 2 * s)):
                bb = (tx - h, ty, tx, ty + mw) if rot else (tx, ty, tx + mw, ty + h)
                own = _circle_box(_pt((cx, cy)), round(r, 1))  # as its circle item has it
                cost = 4 * sum(_overlap(bb, o) for o in taken if o != own)  # words on words: the worst
                cost += h * sum(_length_in(e0, e1, bb) for e0, e1 in edges)
                if nearer_other(bb, (cx, cy), r):
                    cost += 2 * (bb[2] - bb[0]) * (bb[3] - bb[1])
                if best is None or (cost > 0, cost, k) < best[0]:
                    best = ((cost > 0, cost, k), (tx, ty), rot, bb)
                if cost == 0:
                    break
            assert best is not None
            v.text(best[1], m, 1.0, best[2])
            taken.append(best[3])
        if at_sea and len(ys) > 1:
            yd = low - 6 * s
            for a, b in zip(ys[:-1], ys[1:], strict=True):
                v.dim((a, yd + 3 * s), (b, yd + 3 * s), -3 * s)
            low = yd - 2 * s
    # The axes and the sea.
    o = (x_left, low - 8 * s)
    _arrow(v, o, (o[0] + 12 * s, o[1]))
    _arrow(v, o, (o[0], o[1] - 12 * s))
    # A corner berth's parts run their own ways: the model's axes plain, and beside them each part's own
    # (its Y along the berth, its X to the sea), as its deck and beam drawings take them.
    v.text((o[0] + 14 * s, o[1] - h / 2), "Y (ALONG THE BERTH)" if not framed else "Y")
    v.text((o[0] + 2 * s, o[1] - 12 * s - h), "X (TO THE SEA)" if not framed else "X")
    if framed:
        v.text((o[0], o[1] + 2 * s), "MODEL AXES")
        x_key = o[0] + max(14 * s + _tw(v, "Y"), _tw(v, "MODEL AXES")) + 12 * s
        for _, fr in sorted({k: fr for _, fr, k in hosts if fr}.items()):
            x_key = _part_axes(v, (x_key, o[1] + 2 * s + h), fr) + 12 * s
    if not framed:  # a corner berth's sea is written beyond each part's front, with its grid
        _ctext(v, ((left + right) / 2, low - 6 * s), "SEA", 1.4)
    # A beam across the quay: its name up its side, where it is clear of the marks and piles (between the
    # pile rows nearest its middle first).
    taken = _taken(v.items)
    for b in beams:
        if b["along"] == "Y" or b.get("frame"):
            continue
        x0, x1, y0, y1 = beam_box(b)
        words = b["element"].upper()
        tw = _tw(v, words)
        mids = sorted(
            [(r0 + r1) / 2 for r0, r1 in zip(rows[:-1], rows[1:], strict=True) if x0 < (r0 + r1) / 2 < x1],
            key=lambda x: abs(x - (x0 + x1) / 2),
        )
        steps = max(1, int((x1 - x0 - tw) / (tw / 4)))
        along = sorted(
            [x0 + tw / 2 + k * (x1 - x0 - tw) / steps for k in range(steps + 1)] if x1 - x0 > tw else [],
            key=lambda x: abs(x - (x0 + x1) / 2),
        )
        best = None
        for order, xm in enumerate(mids + along + [(x0 + x1) / 2]):
            for x_at, bx0 in ((y1 + 0.8 * s + h, y1 + 0.8 * s), (y0 - 0.8 * s, y0 - 0.8 * s - h)):
                bb = (bx0, -xm - tw / 2, bx0 + h, -xm + tw / 2)
                cost = sum(_overlap(bb, o) for o in taken)
                if best is None or (cost, order) < best[0]:
                    best = ((cost, order), x_at, bb)
        assert best is not None
        _, x_at, bb = best
        v.text((x_at, bb[1]), words, 1.0, 90)
        taken.append(bb)
    # What each outline along the berth is, right of the plan, level with it.
    tags: list[tuple[float, str]] = []
    for b in beams:
        if b.get("frame"):  # a corner part's beam: its name along it, clear of the marks
            x0, x1, y0, y1 = beam_box(b)
            off = (x1 - x0) / 2 + 0.8 * s + h / 2
            if b["along"] == "Y":
                _name_along(v, taken, b["element"].upper(), b["frame"], (x0 + x1) / 2, [off, -off], y0, y1)
            continue
        if b["along"] == "Y":
            x0, x1, _, _ = beam_box(b)
            tags.append((-(x0 + x1) / 2, b["element"].upper()))
    for d in slabs:
        (x0, x1) = d["box_m"]["X"]
        if d.get("frame"):
            (y0, y1) = d["box_m"]["Y"]
            w = (x1 - x0) * 1000
            _name_along(
                v,
                taken,
                d["element"].upper(),
                d["frame"],
                x0 * 1000,
                [w / 2, 0.25 * w, 0.75 * w],
                y0 * 1000,
                y1 * 1000,
            )
            continue
        tags.append((-(x0 + x1) * 500, d["element"].upper()))
    for p in piles:
        if p.get("part") == "infill" and not framed:  # a corner's wall: in the pile types table
            tags.append(
                (-sum(q["x"] for q in p["positions"]) / len(p["positions"]) * 1000, p["element"].upper())
            )
    for w in walls:
        tags.append((-(w["line_m"][0][0] + w["line_m"][-1][0]) * 500, w["element"].upper()))
    tags.sort(reverse=True)
    placed: list[float] = []
    right = box(v.items)[2]  # past the marks and grid lines that stand out of the plan
    for y, words in tags:
        if placed and placed[-1] - y < 1.8 * h:
            y = placed[-1] - 1.8 * h
        placed.append(y)
        v.text((right + 5 * s, y - h / 2), words)
    tag_w = max([_tw(v, words) for _, words in tags] or [0.0])
    # Beside the plan: the pile types, the notes, then the setting-out of every pile in blocks as tall as
    # the plan.
    x_tab = right + 5 * s + tag_w + 10 * s
    y_tab = coord_top
    pre = _pile_prefixes(piles)
    types = []
    for p in piles:
        key = (p["element"], p.get("part", "pile"))
        kind = f"{p['element'].upper()} (KING PILES)" if p.get("part") == "infill" else p["element"].upper()
        sheet = p["element"] + (" infill" if p.get("part") == "infill" else "")
        n_out = sum((*key, i) in flagged for i in range(len(p["positions"])))
        types.append(
            [
                kind,
                pre[key],
                f"ø{_mm(p['diameter_mm'])}",
                str(len(p["positions"])) + (f" ({n_out}*)" if n_out else ""),
                _f(p.get("head_level_m")),
                _f(p.get("toe_level_m")),
                f"{sheet.upper()} SHEET",
            ]
        )
    head = ["TYPE", "MARK", "DIA.", "No.", "HEAD (m)", "TOE (m)", "CAGE"]
    tab_w, th = _table(v, (x_tab, y_tab), "PILE TYPES", head, types, 1.0)
    notes = [
        "SETTING-OUT COORDINATES (m) IN THE MODEL'S AXES: X TO THE SEA, Y ALONG THE BERTH, AS WRITTEN AT"
        " THE GRID BUBBLES. LEVELS IN m."
        if not framed
        else "SETTING-OUT COORDINATES (m) IN THE MODEL'S AXES (X AND Y AS SHOWN), AS IN THE SETTING-OUT"
        " TABLE. LEVELS IN m. EACH PART'S DECK AND BEAM DRAWINGS ARE IN THAT PART'S OWN AXES, AS IN THE KEY."
    ]
    raised = data.get("raised_m") or 0.0  # the structure drawn this much higher than the model
    if data.get("plate_level") in ("top", "mid"):
        # The tops set on the elements: as entered (the model's levels) and, raised, as drawn.
        own = list(
            dict.fromkeys(
                (e["element"], float(e["top_level_m"]))
                for e in beams + slabs
                if e.get("top_level_m") is not None
            )
        )
        tops = (
            "; ".join(
                f"{name.upper()} {top - raised:+.2f} IN THE MODEL, DRAWN {top:+.2f}" for name, top in own
            )
            if raised
            else ", ".join(f"{name.upper()} {top:+.2f}" for name, top in own)
        )
        notes.append(
            "DECK AND BEAM LEVELS WITH THE PLAXIS PLATES AT THEIR "
            + ("TOP OF CONCRETE" if data["plate_level"] == "top" else "MID-DEPTH")
            + " (CLASHES TAB SETTING, UNLESS A TOP LEVEL IS GIVEN THERE FOR THE ELEMENT)."
            + (f" TOP OF CONCRETE SET ON THE ELEMENT: {tops}." if own else "")
        )
    if grid_words:
        notes.append(
            "THE GRID OF EACH PART OF THE CORNER IS SQUARE TO THAT PART: " + "; ".join(grid_words) + "."
        )
    # A corner part's deck or beam that stops well short of its corner's mitre (not run on to it).
    short = [
        (e["element"], _to_mitre(bb, e.get("frame"), planes.get(_part_order(e), []))[1])
        for e, bb in [(b, beam_box(b, False)) for b in beams]
        + [(d, tuple(v * 1000 for v in (*d["box_m"]["X"], *d["box_m"]["Y"]))) for d in slabs]
    ]
    if any(g > 0 for _, g in short):
        notes.append(
            "DRAWN AS DESIGNED, STOPPING SHORT OF THE LINE HALVING THE TURN AT THE CORNER (TO BE CHECKED): "
            + ", ".join(f"{e.upper()} BY {g / 1000:.2f} m" for e, g in short if g > 0)
            + "."
        )
    heads = _heads_below(piles)
    if heads:
        notes.append(
            "PILE HEADS BELOW THE SOFFIT OF THE DECK OR BEAM THEY CONNECT TO, AS DESIGNED (TO BE CHECKED): "
            + "; ".join(
                f"{pre[(p['element'], p.get('part', 'pile'))]} HEAD {p['head_level_m']:+.2f}, {host.upper()}"
                f" SOFFIT {soffit:+.2f} ({_mm(g)} BELOW)"
                for p, host, soffit, g in heads
            )
            + "."
        )
    if flagged:
        out_marks = [
            mark(p, i)[:-1] for p in piles for i in range(len(p["positions"])) if mark(p, i)[-1] == "*"
        ]
        notes.append(
            "PILES DRAWN DASHED AND MARKED * STAND OUTSIDE THE DECK AND BEAMS OF THIS SECTION; A NEW DESIGN"
            " LEAVES THEM OUT (TO BE CHECKED): " + ", ".join(out_marks) + "."
        )
    left = data.get("left_off") or []
    if left:
        by: dict[str, list[str]] = {}
        for q in left:
            name = pre.get((q["element"], q["part"])) or q["element"].upper()
            by.setdefault(name, []).append(f"X {q['x']:+.3f} Y {q['y']:+.3f}")
        notes.append(
            "PILES LEFT OUT OF THE DESIGN AND NOT DRAWN: IN THE MODEL THEY STAND OUTSIDE ITS DECK AND BEAMS,"
            " SO NO DESIGNED PART OF THE STRUCTURE STANDS ON THEM. "
            + "; ".join(f"{k} AT " + ", ".join(v) for k, v in by.items())
            + "."
        )
    twin = [_twin_words(p, i) for p in piles for i, q in enumerate(p["positions"]) if q.get("twins")]
    if twin:
        notes.append(f"{TWIN_WORDS}: {'; '.join(twin)}.".upper())
    chars = max(30, int(max(tab_w, 90 * s) / (CHAR_W * TEXT_MM * s)))
    y = y_tab - th - 8 * s
    v.text((x_tab, y + 1.5 * s), "NOTES", 1.2)
    y -= 1.0 * s
    for k, note in enumerate(notes):
        for m, line in enumerate(_wrap(note, chars - 4)):
            y -= TEXT_MM * s
            v.text((x_tab, y), (f"{k + 1}." if m == 0 else "").ljust(4) + line, 1.0)
            y -= 1.4 * s
        y -= 0.8 * s
    rows_out = []
    for p in piles:
        rows_out += sorted(
            [mark(p, i), f"{q['x']:+.3f}", f"{q['y']:+.3f}", _f(p.get("head_level_m"))]
            for i, q in enumerate(p["positions"])
        )
    y_set = y - 8 * s
    row_h = h + 2.6 * s
    fit = max(10, int((y_set - min(low, bottom) + 4 * s) / row_h) - 2)
    per = math.ceil(len(rows_out) / math.ceil(len(rows_out) / fit))
    x = x_tab
    for k in range(0, len(rows_out), per):
        title = "SETTING OUT" + (" (CONT.)" if k else "")
        w, _ = _table(
            v, (x, y_set), title, ["MARK", "X (m)", "Y (m)", "HEAD (m)"], rows_out[k : k + per], 1.0
        )
        x += w + 6 * s
    counts = ", ".join(f"{pre[(p['element'], p.get('part', 'pile'))]} {len(p['positions'])}" for p in piles)
    n = sum(len(p["positions"]) for p in piles)
    v.caption.append(
        f"{n} piles ({counts}); marks numbered along the berth"
        + (f"; {len(flagged)} outside the deck and beams (dashed, *)" if flagged else "")
        + (
            f"; {len(left)} left out of the design, outside the model's deck and beams (see the notes)"
            if left
            else ""
        )
    )
    levels = (
        f"levels (m) as issued, {raised:+.2f} above the model's (see the sheet notes)"
        if raised
        else "levels (m) as in the model"
    )
    v.caption.append(
        "Setting out (m) in the model's axes, X towards the sea and Y along the berth, as written at the grid"
        f" bubbles; {levels}"
        if not framed
        else "Setting out (m) in the model's axes, as in the table; each part of the corner drawn where it"
        f" stands, its grid square to it; {levels}"
    )
    sizes = []
    for b in beams:
        t = _beam_top(b, data.get("piles") or [])
        sizes.append(
            f"{b['element']} {_mm(b.get('width_mm') or 0)} x {_mm(b.get('depth_mm') or 0)}"
            + (f", top {t:+.2f}" if t is not None else "")
        )
    for d in slabs:
        t = _host_top(d["element"], data.get("piles") or [])
        if t is None:
            t = d.get("top_m")
        if t is None and d.get("level_m") is not None:
            t = d["level_m"] + (d.get("thickness_mm") or 0.0) / 2000
        sizes.append(
            f"{d['element']} {_mm(d.get('thickness_mm') or 0)} thick"
            + (f", top {t:+.2f}" if t is not None else "")
        )
    if sizes:
        v.caption.append("; ".join(sizes))
    return [v]


# --- slabs -------------------------------------------------------------------------------------------

STOCK_MAX_MM = 12000.0  # the longest stock bar: zones of one strip are merged into one bar up to this length
LABEL = 1.0  # the additional bars' labels on the slab plans (x 2.5 mm on paper)
NOTE = 1.0  # leaders and notes on the slab sections
FAMILY_WORDS = 1.0  # the RFT_ADD family's own words (x 2.5 mm; the sheets draw them as labels), kept clear
CHAR = 0.9  # a character's width over the text's height, laying out the slab drawings' words (with room)
LEADER_TRIES = 8  # spots tried for a leader's words before one whose leader crosses words is taken


def _text_box(it: dict[str, Any], char: float = 0.8) -> tuple[float, float, float, float]:
    """A text's box (x0, y0, x1, y1), by the estimate box() makes: ``char`` x its height a character."""
    (x, y), h = it["at"], it["h"]
    w = char * h * len(it["text"])
    if abs(it.get("rot", 0) - 90) < 1:  # reading upward: the letters stand to the left of ``at``
        return (x - h, y, x, y + w)
    return (x, y, x + w, y + h)


def text_boxes(
    items: list[dict[str, Any]], skip: Collection[str] = ("bp", "frame"), char: float = 0.8
) -> list[tuple[tuple[float, float, float, float], str]]:
    """Every text of a drawing (inside families and dimensions too, as AutoCAD draws them) with its box;
    items with a ``role`` in ``skip`` left out (the base point is for copying in CAD only)."""
    out = []
    for it in items:
        if it.get("role") in skip:
            continue
        if "fallback" in it:
            out += text_boxes(it["fallback"], skip, char)
        elif it["type"] == "text":
            out.append((_text_box(it, char), it["text"]))
    return out


def _hit(a: tuple[float, ...], b: tuple[float, ...], gap: float = 0.0) -> bool:
    """Whether two boxes overlap, or come closer than ``gap``."""
    e = 1e-6
    return a[0] < b[2] + gap - e and b[0] < a[2] + gap - e and a[1] < b[3] + gap - e and b[1] < a[3] + gap - e


def text_overlaps(items: list[dict[str, Any]], gap: float = 0.0) -> list[tuple[str, str]]:
    """The texts of a drawing that overlap (or come closer than ``gap`` mm): pairs of their words. Empty:
    every word can be read."""
    boxes = sorted(text_boxes(items), key=lambda b: b[0][0])
    out = []
    for i, (a, ta) in enumerate(boxes):
        for b, tb in boxes[i + 1 :]:
            if b[0] > a[2] + gap:
                break
            if _hit(a, b, gap):
                out.append((ta, tb))
    return out


def _crosses(
    p: tuple[float, float], q: tuple[float, float], boxes: list[tuple[float, float, float, float]]
) -> bool:
    """Whether the line from p to q runs through any of the boxes (its ends may touch them)."""
    x0, x1, y0, y1 = min(p[0], q[0]), max(p[0], q[0]), min(p[1], q[1]), max(p[1], q[1])
    boxes = [b for b in boxes if b[0] < x1 and x0 < b[2] and b[1] < y1 and y0 < b[3]]
    if not boxes:
        return False
    n = max(int(math.dist(p, q) // 20.0), 1)
    pts = [(p[0] + (q[0] - p[0]) * i / n, p[1] + (q[1] - p[1]) * i / n) for i in range(1, n)]
    return any(b[0] < x < b[2] and b[1] < y < b[3] for x, y in pts for b in boxes)


def _clear_spot(
    bb: tuple[float, float, float, float],
    taken: list[tuple[float, float, float, float]],
    region: tuple[float, float, float, float],
    prefer: tuple[float, float],
    step: float,
    gap: float = 0.0,
    also: Collection[tuple[tuple[float, float, float, float], list[tuple[float, float, float, float]]]] = (),
) -> tuple[float, float] | None:
    """How far to move a thing whose box is ``bb`` so it stays inside ``region``, clear of every box in
    ``taken`` by ``gap``: the move nearest to ``prefer`` on a grid of ``step``. ``also``: parts of the
    thing (a box, moved with it) that must be clear of more boxes (theirs). None: no room."""
    nx = int((region[2] - region[0] - (bb[2] - bb[0])) // step) + 1
    ny = int((region[3] - region[1] - (bb[3] - bb[1])) // step) + 1
    if nx <= 0 or ny <= 0:
        return None
    e = 1e-6
    ox, oy = region[0] - bb[0], region[1] - bb[1]  # the first move
    parts = []
    for b, boxes in ((bb, taken), *also):
        # Only the boxes the part can meet anywhere in the region.
        x0, x1 = b[0] + ox - gap, b[2] + ox + (nx - 1) * step + gap
        y0, y1 = b[1] + oy - gap, b[3] + oy + (ny - 1) * step + gap
        parts.append(
            (b, [t for t in boxes if t[0] < x1 - e and x0 < t[2] - e and t[1] < y1 - e and y0 < t[3] - e])
        )
    best: tuple[float, float, float] | None = None
    jp = (prefer[1] - oy) / step
    for i in range(nx):
        dx = ox + i * step
        # The moves up the grid in this column a box is met by: j from lo to hi (merged).
        spans = []
        for b, boxes in parts:
            for t in boxes:
                if b[0] + dx < t[2] + gap - e and t[0] < b[2] + dx + gap - e:
                    lo = math.floor((t[1] - gap + e - b[3] - oy) / step) + 1
                    hi = math.ceil((t[3] + gap - e - b[1] - oy) / step) - 1
                    if lo <= hi and hi >= 0 and lo < ny:
                        spans.append((max(lo, 0), min(hi, ny - 1)))
        spans.sort()
        merged: list[list[int]] = []
        for lo, hi in spans:
            if merged and lo <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], hi)
            else:
                merged.append([lo, hi])
        starts = [m[0] for m in merged]

        def free(
            j: int, way: int, merged: list[list[int]] = merged, starts: list[int] = starts
        ) -> int | None:
            """The free move nearest j going ``way`` (-1 down, +1 up), None past the grid."""
            k = bisect.bisect_right(starts, j) - 1
            if k >= 0 and merged[k][0] <= j <= merged[k][1]:
                j = merged[k][0] - 1 if way < 0 else merged[k][1] + 1
            return j if 0 <= j < ny else None

        for j in (free(min(math.floor(jp), ny - 1), -1), free(max(math.ceil(jp), 0), 1)):
            if j is None:
                continue
            m = (dx, oy + j * step)
            d = (m[0] - prefer[0]) ** 2 + (m[1] - prefer[1]) ** 2
            if best is None or d < best[0] or (d == best[0] and (i, j) < best[1:]):
                best = (d, i, j)
    if best is None:
        return None
    return ox + best[1] * step, oy + best[2] * step


def _manhole_view(d: dict[str, Any], m: dict[str, Any]) -> View:
    """A manhole in plan (mm from its centre; the berth left to right, the sea at the bottom, as every plan):
    the opening, the trimmer bars each side and the corner diagonals. Top and bottom trimmers are the same
    lines; the text gives both."""
    v = View(
        f"{d['element']} - {m['name']}",
        f"{d['element']}: {m['name']} in plan",
        20,
        d["element"],
        base_text="the opening's centre",
    )
    v.group = "slab"
    a, b = m["size_x_mm"] / 2, m["size_y_mm"] / 2  # half the opening in X and in Y
    v.rect("concrete", plan_pt(-a, -b), plan_pt(a, b))
    v.dim(plan_pt(a, -b), plan_pt(a, b), -3 * v.scale)
    v.dim(plan_pt(a, -b), plan_pt(-a, -b), 3 * v.scale)
    lines = []
    for along, faces in m["trimmers"].items():
        t = faces["top"] if faces["top"]["count"] >= faces["bottom"]["count"] else faces["bottom"]
        half = t["length_mm"] / 2
        gap = max(2.5 * t["phi"], 50.0)
        for side in (1, -1):
            for k in range(t["count"]):
                off = side * ((b if along == "X" else a) + 75 + k * gap)
                if along == "X":  # in X direction, beside the opening's sides along the berth
                    v.line(bar_key(t["phi"]), plan_pt(-half, off), plan_pt(half, off))
                else:
                    v.line(bar_key(t["phi"]), plan_pt(off, -half), plan_pt(off, half))
        lines.append(
            f"IN {along} DIRECTION: top {faces['top']['count']}ø{faces['top']['phi']}, bottom "
            f"{faces['bottom']['count']}ø{faces['bottom']['phi']} each side, L = {_mm(t['length_mm'])}"
        )
    dg = m.get("diagonals") or {}
    if dg.get("phi"):
        r = (dg.get("length_mm") or 0) / 2 / math.sqrt(2)
        for sx in (1, -1):
            for sy in (1, -1):
                cx, cy = sx * (a + 100), sy * (b + 100)
                # Square to the line from the opening's centre through the corner.
                v.line(
                    bar_key(dg["phi"]),
                    plan_pt(cx - r, cy + r * sx * sy),
                    plan_pt(cx + r, cy - r * sx * sy),
                )
    _axes_key(v, (box(v.items)[2] + 4 * v.scale, box(v.items)[1]))
    v.caption.append(
        f"Opening {_mm(2 * a)} (X) x {_mm(2 * b)} (Y) at X {m.get('x_m', 0):g}, Y {m.get('y_m', 0):g} m"
    )
    v.caption += lines + ([dg["diagonals"]] if dg.get("diagonals") else [])
    return v


def _grid(lo: float, hi: float, spacing: float, offset: float) -> list[float]:
    """Bar positions k*s + offset (mm, from the slab edge ``lo``) that fall inside [lo, hi]."""
    if spacing <= 0:
        return []
    out = []
    k = math.ceil((lo - offset) / spacing - 1e-9)
    while k * spacing + offset <= hi + 1e-6:
        out.append(k * spacing + offset)
        k += 1
    return out


def _add_length(span: float, phi: float, st: DrawingSettings) -> float:
    """An additional bar's length: its zone plus the lap factor x Ø past each end, up to 100 mm."""
    return math.ceil((span + 2 * st.lap_factor * phi) / 100.0 - 1e-9) * 100.0


# --- a corner part's slab: drawn on its own side of the corner ------------------------------------------
# A corner part's slab box runs past the corner; its drawings stop at the line halving the turn (its
# ``corner``: each such line in the part's own axes, and the part past it, from ``_part_slabs``). The bars
# that cross the line run the lap factor x Ø past it, into the next part, and stop there.


def _plane_in(pl: Plane, frame: dict[str, Any] | None) -> Plane:
    """A corner's line (plan mm, ``corner_planes``) in a part's own axes."""
    if not frame:
        return pl
    (cx, cy), (nx, ny), keep = pl
    a = math.radians(frame["rotation_deg"])
    c, s = math.cos(a), math.sin(a)
    return (turn_mm(frame, cx, cy), (c * nx - s * ny, s * nx + c * ny), keep)


def _mitre(d: dict[str, Any]) -> list[Plane]:
    """Where a corner part's slab stops (in its own axes, mm); empty for any other slab."""
    return [c["plane"] for c in d.get("corner") or []]


def _past(p: tuple[float, float], planes: list[Plane]) -> float:
    """How far (mm) a point in a part's own axes lies past its corner's line (0 on its own side)."""
    return max([-_side(p, pl) / (math.hypot(*pl[1]) or 1.0) for pl in planes] + [0.0])


def _slab_outline(d: dict[str, Any]) -> list[tuple[float, float]]:
    """The slab in its own axes (X, Y mm): its box, cut at a corner part's line."""
    (x0, x1), (y0, y1) = ([v * 1000 for v in d["box_m"][k]] for k in ("X", "Y"))
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return clip_polygon(pts, _mitre(d)) if _mitre(d) else pts


def _outline(v: View, pts: list[tuple[float, float]], layer: str = "concrete") -> None:
    """A polygon (model mm) on a plan: a rectangle as one, else its edges."""
    xs, ys = {round(p[0], 3) for p in pts}, {round(p[1], 3) for p in pts}
    if len(pts) == 4 and len(xs) == 2 and len(ys) == 2:
        v.rect(layer, plan_pt(min(xs), min(ys)), plan_pt(max(xs), max(ys)))
        return
    for i, a in enumerate(pts):
        v.line(layer, plan_pt(*a), plan_pt(*pts[(i + 1) % len(pts)]))


def _off_line(c: Sequence[float], p: Sequence[float], q: Sequence[float]) -> float:
    """How far the point c is from the line from p to q."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    n = dx * dx + dy * dy
    t = 0.0 if n == 0 else min(max(((c[0] - p[0]) * dx + (c[1] - p[1]) * dy) / n, 0.0), 1.0)
    return math.hypot(c[0] - p[0] - t * dx, c[1] - p[1] - t * dy)


def _segment_boxes(
    a: tuple[float, float] | list[float], b: tuple[float, float] | list[float], e: float
) -> list[tuple[float, float, float, float]]:
    """A line as boxes ``e`` about it (one if it is square to the sheet, else short pieces)."""
    square = abs(a[0] - b[0]) < 1e-6 or abs(a[1] - b[1]) < 1e-6
    n = 1 if square else max(int(math.dist(a, b) // (4 * e)), 1)
    out = []
    for i in range(n):
        p = (a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n)
        q = (a[0] + (b[0] - a[0]) * (i + 1) / n, a[1] + (b[1] - a[1]) * (i + 1) / n)
        out.append((min(p[0], q[0]) - e, min(p[1], q[1]) - e, max(p[0], q[0]) + e, max(p[1], q[1]) + e))
    return out


def _slab_edges(v: View, d: dict[str, Any]) -> None:
    """The slab's outline on its plan. A corner part's ends at the corner's line dash-dot (the slab goes on
    into the next part there), named on the far side."""
    corner = d.get("corner") or []
    pts = _slab_outline(d)
    if not corner:
        _outline(v, pts)
        return
    s = v.scale
    h = TEXT_MM * s
    for i, a in enumerate(pts):
        b = pts[(i + 1) % len(pts)]
        c = next(
            (
                c
                for c in corner
                if max(abs(_side(p, c["plane"])) for p in (a, b)) <= math.hypot(*c["plane"][1])
            ),
            None,
        )
        p, q = plan_pt(*a), plan_pt(*b)
        if c is None:
            v.line("concrete", p, q)
            continue
        v.line("zones", p, q)
        words = f"CORNER: {c['beyond'].upper()} PAST THIS LINE"
        w = CHAR_W * h * len(words)
        (nx, ny), keep = c["plane"][1], c["plane"][2]
        away = (-keep * ny, keep * nx)  # past the line, on the sheet (plan_pt turns (x, y) to (y, -x))
        m = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
        dx, dy = abs(q[0] - p[0]), abs(q[1] - p[1])
        if dx < dy:  # up the sheet: the words read upward beside it
            off = w / 2 * dx / dy + 0.5 * h
            x = m[0] - off if away[0] < 0 else m[0] + off + h
            v.text((x, m[1] - w / 2), words, 1.0, 90)
        else:
            off = w / 2 * dy / max(dx, 1e-9) + 0.5 * h
            y = m[1] - off - h if away[1] < 0 else m[1] + off
            v.text((m[0] - w / 2, y), words, 1.0)


def _past_boxes(
    d: dict[str, Any], step: float = 500.0, reach: float = 0.0
) -> list[tuple[float, float, float, float]]:
    """A corner part's plan past its corner's line as boxes on the sheet (rows ``step`` mm deep, on past
    the slab by ``reach``, over the beams and beside it): where the words and the mesh symbol do not go.
    Empty for any other slab."""
    planes = _mitre(d)
    if not planes:
        return []
    (x0, x1), (y0, y1) = ([v * 1000 for v in d["box_m"][k]] for k in ("X", "Y"))
    x0, x1, y0, y1 = x0 - reach, x1 + reach, y0 - reach, y1 + reach
    out = []
    x = x0
    while x < x1 - 1e-6:
        xb = min(x + step, x1)
        lo, hi = y0, y1  # this part's own stretch along the row, at both its edges
        for xx in (x, xb):
            got = clip_segment((xx, y0), (xx, y1), planes)
            if got is None:
                lo, hi = y1, y0
                break
            lo, hi = max(lo, min(got[0][1], got[1][1])), min(hi, max(got[0][1], got[1][1]))
        if lo >= hi:
            out.append((y0, -xb, y1, -x))
        else:
            if lo > y0 + 1.0:
                out.append((y0, -xb, lo, -x))
            if hi < y1 - 1.0:
                out.append((hi, -xb, y1, -x))
        x = xb
    return out


def _cut_at_corner(
    d: dict[str, Any], sets: list[dict[str, Any]], along: str, st: DrawingSettings
) -> list[dict[str, Any]]:
    """A corner part's sets of additional bars (``_bar_sets``) on its side of the corner's line: a set whose
    zone lies past it is left off (the next part's own bars are there); in a set the line crosses, each
    bar stops the lap factor x Ø past the line, into the next part, its length rounded up to 100 mm. Such
    a set's bars vary in length (``L_min`` to ``L``; ``cuts``: each bar's place across and its ends),
    ``across`` is spread over the bars left, ``strip_across`` the strip's, and its family's bar is the one
    in the middle (``mid_bar``, ``L_bar``). The stock bars left of a run are numbered again. Any other
    slab's sets as they are."""
    planes = _mitre(d)
    if not planes:
        return sets
    k = 0 if along == "X" else 1

    def pt(u: float, w: float) -> tuple[float, float]:
        return (u, w) if along == "X" else (w, u)

    out = []
    for x in sets:
        (p0, p1), (b0, b1), (a0, a1), sp = x["span"], x["bar"], x["across"], x["sp"]
        lap = st.lap_factor * x["phi"]
        bars, cut = [], False
        for w in _grid(a0, a1, sp, a0 + sp / 2):
            got = clip_segment(pt(p0, w), pt(p1, w), planes)
            if got is None or abs(got[1][k] - got[0][k]) < 1.0:
                cut = True
                continue
            q0, q1 = sorted((got[0][k], got[1][k]))
            lo, hi = q0 > p0 + 1.0, q1 < p1 - 1.0
            if not (lo or hi):
                bars.append((w, b0, b1, q0, q1))
                continue
            cut = True
            s, e = (max(b0, q0 - lap) if lo else b0), (min(b1, q1 + lap) if hi else b1)
            L = math.ceil((e - s) / 100.0 - 1e-9) * 100.0
            s, e = (e - L, e) if lo and not hi else (s, s + L)
            bars.append((w, s, e, q0, q1))
        if not cut:
            out.append(x)
            continue
        if not bars:
            continue  # wholly past the corner
        ws = [c[0] for c in bars]
        lengths = [round(e - s, 1) for _, s, e, _, _ in bars]
        n0, n1 = max(a0, min(ws) - sp / 2), min(a1, max(ws) + sp / 2)
        mid = min(bars, key=lambda c: abs(c[0] - (n0 + n1) / 2))
        out.append(
            {
                **x,
                "span": [min(c[3] for c in bars), max(c[4] for c in bars)],
                "bar": [min(c[1] for c in bars), max(c[2] for c in bars)],
                "across": [n0, n1],
                "strip_across": list(x["across"]),
                "L": max(lengths),
                "L_min": min(lengths),
                "L_bar": round(mid[2] - mid[1], 1),
                "mid_bar": [mid[1], mid[2]],
                "cuts": [(w, s, e) for w, s, e, _, _ in bars],
            }
        )
    runs: dict[int, list[dict[str, Any]]] = {}
    for x in out:
        runs.setdefault(x["run"], []).append(x)
    for g in runs.values():
        g.sort(key=lambda x: x["piece"])
        for i, x in enumerate(g):
            x["piece"], x["pieces"] = i, len(g)
    return out


def _cut_bar_at(x: dict[str, Any], w: float) -> tuple[float, float]:
    """Where a bar of a set runs (mm along it) at ``w`` across it: a set cut at a corner's line has bars
    of their own lengths (the nearest to ``w``); any other, its bar."""
    if not x.get("cuts"):
        return x["bar"][0], x["bar"][1]
    _, s, e = min(x["cuts"], key=lambda c: abs(c[0] - w))
    return s, e


def _strip_bands(d: dict[str, Any]) -> dict[str, list[tuple[float, float]]]:
    """The column and field strips (Y mm, each kind's strips that overlap or touch as one) of the slab's
    bars in X direction: the strips run from the front beam to the rear beam."""
    out: dict[str, list[tuple[float, float]]] = {"column": [], "field": []}
    for f in d.get("faces") or []:
        if f.get("bars_along") != "X":
            continue
        for z in f.get("zones") or []:
            if z.get("strip") in out:
                out[z["strip"]].append(tuple(sorted(v * 1000 for v in z["y_m"])))  # type: ignore[arg-type]
    for kind, spans in out.items():
        merged: list[tuple[float, float]] = []
        for a, b in sorted(spans):
            if merged and a <= merged[-1][1] + 1.0:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        out[kind] = merged
    return out


def _slab_heads(
    d: dict[str, Any], piles: list[dict[str, Any]], beams: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """The heads of the piles built into the slab (pile and position, in the slab's axes): those under it,
    on its own side of a corner, not under one of its beams (where they stand, not the connection the
    results give them: on a corner those were found against the parts' boxes in the plan's axes)."""
    pos = [(p, q) for p in piles if p.get("part") == "pile" for q in p.get("positions") or []]
    (x0, x1), (y0, y1) = ([v * 1000 for v in d["box_m"][k]] for k in ("X", "Y"))
    planes = _mitre(d)

    def in_beam(x: float, y: float) -> bool:
        for b in beams:
            c, w = (b.get("centre_m") or 0.0) * 1000, b.get("width_mm") or 0.0
            s0 = b["start_m"] * 1000 if b.get("start_m") is not None else -math.inf
            s1 = b["end_m"] * 1000 if b.get("end_m") is not None else math.inf
            u, t = (y, x) if b.get("along") == "Y" else (x, y)
            if w and abs(t - c) <= w / 2 and min(s0, s1) <= u <= max(s0, s1):
                return True
        return False

    out = []
    for p, q in pos:
        x, y = q["x"] * 1000, q["y"] * 1000
        if x0 - 1 <= x <= x1 + 1 and y0 - 1 <= y <= y1 + 1 and _past((x, y), planes) <= 1.0:
            if not in_beam(x, y):
                out.append((p, q))
    return out


def _part_slabs(data: dict[str, Any], st: DrawingSettings) -> list[dict[str, Any]]:
    """The bar file's slabs as their drawings take them: a corner part's with where it stops (``corner``:
    each line halving the turn at its corners, in the part's own axes, and the part past it), and every
    slab with where its bar marks start (``mark_from``: the numbers the slabs before it took, per face and
    direction, "BX" ...), so that a mark names one set in the whole section."""
    hosts = _hosts(data)
    frames = {o: fr for _, fr, o in hosts if fr}
    planes = corner_planes(frames)
    order = sorted(planes)
    out = [dict(d) for d in data.get("slabs") or []]
    for d in out:
        fr, o = d.get("frame"), _part_order(d)
        if not fr or not planes.get(o):
            continue
        corner = []
        for pl in planes[o]:
            i = order.index(o) + (1 if pl[2] < 0 else -1)
            beyond = (frames[order[i]].get("part") if 0 <= i < len(order) else None) or "the next part"
            corner.append({"plane": _plane_in(pl, fr), "beyond": beyond})
        d["corner"] = corner
    start: dict[str, int] = {}
    for d in sorted(out, key=_part_order):
        bx = d.get("box_m") or {}
        if not bx.get("X") or not bx.get("Y"):
            continue
        d["mark_from"] = dict(start)
        beams = [b for b in data.get("beams") or [] if _part_name(b) == _part_name(d)]
        for face, along in (("bottom", "X"), ("bottom", "Y"), ("top", "X"), ("top", "Y")):
            faces = [f for f in d.get("faces") or [] if f["face"] == face and f["bars_along"] == along]
            if faces:
                key = face[:1].upper() + along
                start[key] = start.get(key, 0) + len(_marked_sets(d, faces, along, beams, st))
    return out


def _free_edges(
    d: dict[str, Any], along: str, beams: list[dict[str, Any]]
) -> tuple[float | None, float | None]:
    """The slab's two ends in the bars' direction (mm), each None where a beam runs along it (the bars lap
    into the beam there) and its place where nothing does: a free edge, where a bar stops at the cover. A
    corner part's end past its corner's line is no free edge: the slab goes on into the next part."""
    lo, hi = (v * 1000 for v in d["box_m"][along])
    other = "Y" if along == "X" else "X"
    planes = _mitre(d)
    a0, a1 = (v * 1000 for v in d["box_m"][other])

    def held(e: float) -> bool:
        if planes and any(_past((e, a) if along == "X" else (a, e), planes) > 1.0 for a in (a0, a1)):
            return True
        return any(
            b.get("along") == other
            and b.get("width_mm")
            and abs((b.get("centre_m") or 0.0) * 1000 - e) <= b["width_mm"] / 2 + 1500
            for b in beams
        )

    return (None if held(lo) else lo), (None if held(hi) else hi)


def _bar_run(
    s0: float,
    s1: float,
    phi: float,
    st: DrawingSettings,
    free: tuple[float | None, float | None] = (None, None),
    cover: float = 50.0,
) -> tuple[float, float]:
    """Where a bar over the zone s0..s1 (mm along it) runs: the lap factor x Ø past each end, its length
    rounded up to 100 mm, centred on the zone. Never past a free edge of the slab (nothing to lap into):
    there it stops at the cover and the rounding goes to its other end."""
    lap = st.lap_factor * phi
    lo = None if free[0] is None else free[0] + cover
    hi = None if free[1] is None else free[1] - cover
    a, b = s0 - lap, s1 + lap
    at_lo, at_hi = lo is not None and a < lo, hi is not None and b > hi
    if not (at_lo or at_hi):
        L = _add_length(s1 - s0, phi, st)
        c = (s0 + s1) / 2
        return c - L / 2, c + L / 2
    a, b = (lo if at_lo else a), (hi if at_hi else b)
    L = math.ceil((b - a) / 100.0 - 1e-9) * 100.0
    if lo is not None and hi is not None:  # no longer than the slab holds between its covers
        L = min(L, math.floor((hi - lo) / 100.0 + 1e-9) * 100.0)
    if at_lo and at_hi:
        c = (a + b) / 2
        return c - L / 2, c + L / 2
    return (a, a + L) if at_lo else (b - L, b)


def _stock_bars(b0: float, b1: float, phi: float, st: DrawingSettings) -> list[tuple[float, float]]:
    """A run of bar from b0 to b1 (mm) as stock bars: itself if it is within the longest stock bar, else
    bars of one length, each lapped the lap factor x Ø with the next."""
    T = b1 - b0
    if T <= STOCK_MAX_MM + 1e-6:
        return [(b0, b1)]
    lap = st.lap_factor * phi
    n = math.ceil((T - lap) / (STOCK_MAX_MM - lap) - 1e-9)
    L = math.ceil((T + (n - 1) * lap) / n / 100.0 - 1e-9) * 100.0
    return [(min(b0 + k * (L - lap), b1 - L), min(b0 + k * (L - lap), b1 - L) + L) for k in range(n)]


def _drawn_zones(zones: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """With column and field strips, only the strips' zones (and the punching bars over the heads)."""
    if any(z.get("strip") for z in zones):
        return [z for z in zones if z.get("strip") or z.get("punching")]
    return zones


def _first_layer(zones: list[dict[str, Any]]) -> int:
    """A face's first layer of additional bars: its labels carry no layer name, the further layers do."""
    return min(
        (
            lay["layer"]
            for z in zones
            if not z.get("punching")
            for lay in z["layers"]
            for b in lay["bars"]
            if not (lay["layer"] == 1 and b["kind"] == "mesh")
        ),
        default=1,
    )


def _bar_sets(
    zones: list[dict[str, Any]],
    along: str,
    st: DrawingSettings,
    first: int | None = None,
    free: tuple[float | None, float | None] = (None, None),
    cover: float = 50.0,
) -> list[dict[str, Any]]:
    """The additional bars of a face, a set per zone, layer and bar (mm: ``span`` along the bars, ``across``
    them, ``bar`` where the bar runs, ``L`` its length). Within one strip (or zone row) zones that touch end
    to end with the same bars (layer, Ø, spacing) are one set, one longer bar, as long as it stays within
    the longest stock bar. A bar laps the lap factor x Ø past its zone, but not past a ``free`` edge of the
    slab (``_free_edges``): it stops at the ``cover`` there. A zone too long for one stock bar is lapped
    stock bars, a set each (``piece`` k of ``pieces``, one ``run``)."""
    if first is None:
        first = _first_layer(zones)
    raw = []
    for z in zones:
        xs = [x * 1000 for x in z["x_m"]]
        ys = [y * 1000 for y in z["y_m"]]
        span, across = (xs, ys) if along == "X" else (ys, xs)
        for lay in z["layers"]:
            for b in lay["bars"]:
                if lay["layer"] == 1 and b["kind"] == "mesh":
                    continue  # the mesh: drawn by hand
                raw.append(
                    {
                        "span": [min(span), max(span)],
                        "across": [min(across), max(across)],
                        "layer": lay["layer"],
                        "phi": b["diameter_mm"],
                        "sp": b["spacing_mm"] or 150.0,
                        "kind": b["kind"],
                        "strip": z.get("strip") or "",
                        "punching": bool(z.get("punching")),
                        "z": lay.get("above_soffit_mm"),
                    }
                )

    def run(s0: float, s1: float, phi: float) -> tuple[float, float]:
        return _bar_run(s0, s1, phi, st, free, cover)

    groups: dict[tuple, list[dict[str, Any]]] = {}
    for s in raw:
        key = (round(s["across"][0]), round(s["across"][1]), s["strip"], s["punching"])
        groups.setdefault(key + (s["layer"], s["phi"], s["sp"], s["kind"]), []).append(s)
    runs: list[dict[str, Any]] = []
    for g in groups.values():
        g.sort(key=lambda s: s["span"][0])
        cur: dict[str, Any] | None = None
        for s in g:
            if cur and abs(s["span"][0] - cur["span"][1]) < 1.0:
                b0, b1 = run(cur["span"][0], s["span"][1], s["phi"])
                if b1 - b0 <= STOCK_MAX_MM + 1e-6:
                    cur["span"][1] = s["span"][1]
                    cur["zones"] += 1
                    continue
            cur = {**s, "span": list(s["span"]), "zones": 1}
            runs.append(cur)
    out: list[dict[str, Any]] = []
    for i, r in enumerate(runs):
        (s0, s1), phi = r["span"], r["phi"]
        bars = _stock_bars(*run(s0, s1, phi), phi, st)
        for k, (b0, b1) in enumerate(bars):
            # The part of the zone this bar stands for: to the middle of its laps with its neighbours.
            p0 = s0 if k == 0 else max(s0, (b0 + bars[k - 1][1]) / 2)
            p1 = s1 if k == len(bars) - 1 else min(s1, (b1 + bars[k + 1][0]) / 2)
            out.append(
                {
                    **r,
                    "span": [p0, p1],
                    "bar": [b0, b1],
                    "L": round(b1 - b0, 1),
                    "run": i,
                    "piece": k,
                    "pieces": len(bars),
                    "zone_span": [s0, s1],
                }
            )
    for s in out:
        s["name"] = layer_name(s["layer"])
        s["suffix"] = "(PUNCHING)" if s["punching"] else (s["name"] if s["layer"] > first else "")
    out.sort(key=lambda s: (s["across"][0], s["span"][0], s["layer"]))
    return out


def _marked_sets(
    d: dict[str, Any],
    faces: list[dict[str, Any]],
    along: str,
    beams: list[dict[str, Any]],
    st: DrawingSettings,
) -> list[dict[str, Any]]:
    """The additional bars of a face and direction (``_bar_sets`` of each of its faces), each set with its
    mark: the face and direction and a number, in order across the slab, then along it, then by layer
    ("BX01", "TY03"), numbered on from the slabs before it in the section (``mark_from``, ``_part_slabs``):
    a corner's Part 2 goes on from Part 1's last. A corner part's sets stop at its corner's line
    (``_cut_at_corner``). The plans, the long sections and the bar marks table name a set by it."""
    sets: list[dict[str, Any]] = []
    free = _free_edges(d, along, beams)
    for f in faces:
        sets += _cut_at_corner(
            d,
            _bar_sets(
                _drawn_zones(f["zones"]), along, st, _first_layer(f["zones"]), free, f.get("cover_mm") or 50.0
            ),
            along,
            st,
        )
    face = (faces[0]["face"] if faces else "")[:1].upper()
    first = (d.get("mark_from") or {}).get(f"{face}{along}", 0)
    order = sorted(sets, key=lambda x: (round(x["across"][0]), round(x["bar"][0]), x["layer"], x["phi"]))
    for i, x in enumerate(order):
        x["mark"] = f"{face}{along}{first + i + 1:02d}"
    return sets


def _marks_view(d: dict[str, Any], beams: list[dict[str, Any]], st: DrawingSettings) -> View | None:
    """The slab's bar marks: a table per face and direction of every set of additional bars the plans and
    long sections mark, with its bars, length, layer, strip and where it runs (m, in the slab's axes), as
    the calculation's strips and zones give them. None without additional bars."""
    tables = []
    cut = False
    for face, along in (("bottom", "X"), ("bottom", "Y"), ("top", "X"), ("top", "Y")):
        faces = [f for f in d["faces"] if f["face"] == face and f["bars_along"] == along]
        sets = _marked_sets(d, faces, along, beams, st) if faces else []
        if not sets:
            continue
        rows = []
        for x in sorted(sets, key=lambda x: x["mark"]):
            (b0, b1), (a0, a1) = x["bar"], x["across"]
            (xs, ys) = ((b0, b1), (a0, a1)) if along == "X" else ((a0, a1), (b0, b1))
            strip = {"column": "C.S.", "field": "F.S."}.get(x["strip"], "")
            varies = x.get("L_min") is not None and x["L_min"] < x["L"] - 0.5
            cut = cut or varies
            rows.append(
                [
                    x["mark"],
                    f"ø{_mm(x['phi'])} @{_mm(x['sp'])}",
                    f"{_mm(x['L_min'])}-{_mm(x['L'])}" if varies else _mm(x["L"]),
                    x["name"],
                    "PUNCHING" if x["punching"] else strip,
                    f"{xs[0] / 1000:+.2f} TO {xs[1] / 1000:+.2f}",
                    f"{ys[0] / 1000:+.2f} TO {ys[1] / 1000:+.2f}",
                ]
            )
        words = f"{face.upper()} BARS IN {along} DIRECTION ({'M11' if along == 'X' else 'M22'})"
        tables.append((words, rows))
    if not tables:
        return None
    v = View(f"{d['element']} - bar marks", f"{d['element']}: additional bar marks", 100, d["element"], None)
    v.to_scale = False  # tables: no scale under the title
    s = v.scale
    head = ["MARK", "BARS", "L (mm)", "LAYER", "STRIP", "X (m)", "Y (m)"]
    x = 0.0
    tallest = 0.0
    for words, rows in tables:
        w, h = _table(v, (x, 0.0), words, head, rows, 1.0)
        x += w + 8 * s
        tallest = max(tallest, h)
    v.caption.append(
        "Each set of additional bars on the plans and long sections by its mark: B or T for bottom or top, X"
        " or Y for the bars' direction, then a number; X and Y (m) where the bars run, laps included, to"
        " compare with the calculation's strips and zones"
    )
    if cut:
        v.caption.append(
            "L shortest-longest: a set the corner's line crosses, its bars cut to stop "
            f"{st.lap_factor:g}ø past the line (see the plans)"
        )
    v.group = "slab"
    return v


def _add_words(s: dict[str, Any]) -> tuple[str, str, str]:
    """An additional bar's label as the office writes it, with its mark: two lines ("BX01 ø16 @150",
    "L = 4000 (ADD.)") and the same on one line, the layer named past the first ("BX02 ø32 @150 L = 7400
    (ADD.) L2")."""
    one = (f"{s['mark']} " if s.get("mark") else "") + f"ø{_mm(s['phi'])} @{_mm(s['sp'])}"
    two = f"L = {_mm(s['L'])} (ADD.)"
    if s.get("L_min") is not None and s["L_min"] < s["L"] - 0.5:  # cut at a corner's line: lengths vary
        two = f"L = {_mm(s['L_min'])}-{_mm(s['L'])} (ADD.)"
    tail = f" {s['suffix']}" if s["suffix"] else ""
    return one + tail, two, f"{one} {two}{tail}"


def _plan_context(
    v: View,
    box: tuple[float, float, float, float],
    piles: list[dict[str, Any]],
    beams: list[dict[str, Any]],
    planes: list[Plane] | None = None,
) -> tuple[list[float], list[float]]:
    """What the office shows under the bars of a slab plan, drawn as every plan (``plan_pt``: the berth
    left to right, the sea at the bottom): the piles with their grid lines (dash-dot in the office; the
    zones layer here) and the beams at the slab's edges (any whose face is near an edge, however wide),
    named. A corner part's (``planes``: its corner's lines) stop at its corner. Returns the grid lines' X
    and Y (mm)."""
    X0, Y0, X1, Y1 = box
    m, g = 1500.0, 1000.0  # piles this far past the slab are drawn; grid lines run this far past it
    planes = planes or []
    at_x: list[float] = []
    at_y: list[float] = []
    for p in piles:
        if p.get("part") != "pile":
            continue
        for q in p.get("positions") or []:
            x, y = q["x"] * 1000, q["y"] * 1000
            if planes and _past((x, y), planes) > p["diameter_mm"] / 2:
                continue  # the next part's, past the corner
            if X0 - m <= x <= X1 + m and Y0 - m <= y <= Y1 + m:
                v.circle("concrete", plan_pt(x, y), p["diameter_mm"] / 2)
                at_x.append(x)
                at_y.append(y)
    # A grid line through each row of two piles or more (a corner part's plan has the next part's piles
    # by the corner, skewed to it: they get none).
    xs = [round(x) for x in _grid_lines(at_x, GRID_TOL_MM)] if at_x else []
    ys = [round(y) for y in _grid_lines(at_y, GRID_TOL_MM)] if at_y else []
    for x in sorted(xs):  # a row of piles along the berth: across the sheet
        got = clip_segment((x, Y0 - g), (x, Y1 + g), planes)  # (a corner part's: to its corner's line)
        if got:
            v.line("zones", plan_pt(*got[0]), plan_pt(*got[1]))
    for y in sorted(ys):  # a line of piles across the quay: up the sheet
        got = clip_segment((X0 - g, y), (X1 + g, y), planes)
        if got:
            v.line("zones", plan_pt(*got[0]), plan_pt(*got[1]))
    s = v.scale
    for b in beams:
        c, w = (b.get("centre_m") or 0.0) * 1000, b.get("width_mm") or 0.0
        lo, hi = (Y0, Y1) if b.get("along") == "Y" else (X0, X1)
        s0 = b["start_m"] * 1000 if b.get("start_m") is not None else lo
        s1 = b["end_m"] * 1000 if b.get("end_m") is not None else hi
        s0, s1 = max(min(s0, s1), lo), min(max(s0, s1), hi)
        if not w or s1 <= s0:
            continue
        words = b["element"].upper()
        # A beam whose nearer face is within m of the slab (its centre may be further: a wide edge beam).
        t0, t1 = s0, s1  # where its name goes
        if planes:  # a corner part's beam stops at the corner's line, as the slab: its name on its side

            def on(u: float, b: dict[str, Any] = b, c: float = c) -> tuple[float, float]:
                return (c, u) if b.get("along") == "Y" else (u, c)

            k = 1 if b.get("along") == "Y" else 0
            line = clip_segment(on(-1e7), on(1e7), planes)  # its centre line, to the corner's line
            if line is None:
                continue
            u0, u1 = sorted((line[0][k], line[1][k]))
            # An end by the corner's line (within the beam's width) runs to it.
            s0 = u0 - w if u0 > -1e7 + 1 and abs(s0 - u0) <= w else s0
            s1 = u1 + w if u1 < 1e7 - 1 and abs(s1 - u1) <= w else s1
            t0, t1 = max(s0, u0), min(s1, u1)
            if t1 <= t0:
                continue
        if b.get("along") == "Y" and c - w / 2 <= X1 + m and c + w / 2 >= X0 - m:
            corners = [(c - w / 2, s0), (c + w / 2, s0), (c + w / 2, s1), (c - w / 2, s1)]
            _outline(v, clip_polygon(corners, planes) if planes else corners)
            h = TEXT_MM * s
            v.text((t0 + 0.2 * (t1 - t0), -c - h / 2), words, 1.0)
        elif b.get("along") == "X" and c - w / 2 <= Y1 + m and c + w / 2 >= Y0 - m:
            corners = [(s0, c - w / 2), (s1, c - w / 2), (s1, c + w / 2), (s0, c + w / 2)]
            _outline(v, clip_polygon(corners, planes) if planes else corners)
            h = TEXT_MM * s
            v.text((c + h / 2, -t1 + 0.2 * (t1 - t0)), words, 1.0, 90)
    return sorted(xs), sorted(ys)


def _mesh_symbol(v: View, at: tuple[float, float], phi: float, sp: float, face: str, along: str) -> None:
    """The office's mesh note: a circle hatched the way the bars run on the plan (bars in X direction
    run up the sheet) and "ø16 mm @ 150 (BOT)" / "IN X DIRECTION" under it."""
    r = 5 * v.scale
    cx, cy = at
    v.circle(bar_key(phi), at, r)
    for k in range(-4, 5):
        t = k * r / 5
        h = math.sqrt(max(r * r - t * t, 0.0))
        if along == "X":
            v.line(bar_key(phi), (cx + t, cy - h), (cx + t, cy + h))
        else:
            v.line(bar_key(phi), (cx - h, cy + t), (cx + h, cy + t))
    w1 = f"ø{_mm(phi)} mm @ {_mm(sp)} ({'BOT' if face == 'bottom' else 'TOP'})"
    w2 = f"IN {along} DIRECTION"
    for i, words in enumerate((w1, w2)):
        tw = CHAR * TEXT_MM * v.scale * len(words)
        v.text((cx - tw / 2, cy - r - (3.0 + 3.2 * i) * v.scale), words, 1.0)


def _arrow(v: View, a: tuple[float, float], b: tuple[float, float]) -> None:
    """A line from a with an arrow head at b."""
    v.line("zones", a, b)
    length = math.dist(a, b)
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    t = 1.5 * v.scale
    for sgn in (1, -1):
        v.line("zones", b, (b[0] - t * ux - sgn * 0.5 * t * uy, b[1] - t * uy + sgn * 0.5 * t * ux))


def _axes_key(v: View, at: tuple[float, float]) -> None:
    """The model axes as every plan has them, the key's corner at ``at`` (its top left): X down the sheet,
    towards the sea; Y to the right, along the berth."""
    s = v.scale
    o = (at[0] + 1.5 * s, at[1] - 1.5 * s)
    _arrow(v, o, (o[0] + 9 * s, o[1]))
    _arrow(v, o, (o[0], o[1] - 9 * s))
    v.circle("zones", o, 0.5 * s)
    v.text((o[0] + 10 * s, o[1] - 1.25 * s), "Y", 1.0)
    v.text((o[0] + 1.2 * s, o[1] - 10.5 * s), "X (SEA)", 1.0)


def _plan_frame(v: View, slab: tuple[float, float, float, float]) -> None:
    """Round a slab plan: the sea side marked under it, the slab's length and width dimensioned and the
    axes key at its bottom right."""
    X0, Y0, X1, Y1 = slab
    s = v.scale
    x0, yb, x1, _ = box(v.items)
    words = "SEA SIDE"
    v.text(((Y0 + Y1) / 2 - 0.4 * TEXT_MM * s * len(words), yb - 4.5 * s), words, 1.0)
    v.dim((Y0, yb - 6 * s), (Y1, yb - 6 * s), -4 * s)
    v.dim((x1 + 2 * s, -X1), (x1 + 2 * s, -X0), -3 * s)
    b = box(v.items)
    _axes_key(v, (b[2] - 14 * s, b[1] - 2 * s))


def _place_sets(
    v: View,
    sets: list[dict[str, Any]],
    vertical: bool,
    fam: str,
    face: str,
    avoid: Collection[float] = (),
    avoid_u: Collection[float] = (),
    inside: tuple[float, float, float, float] | None = None,
    clear: Collection[tuple[float, float, float, float]] = (),
    rather: Collection[tuple[float, float, float, float]] = (),
) -> list[tuple[float, float, float, float]]:
    """The additional bars of a plan as the office's RFT_ADD family draws them: per set one bar of its
    length where it runs, the strip's width it is spread over (a black line with ticks at the strip's edges
    and a ring where its own bar crosses it) and its label along the bar ("ø16 @150" one side, "L = 4000
    (ADD.)" the other).

    The first set of a strip (and of each group of sets whose zones overlap in it) is the family, centred
    on the strip, so its distribution line covers the strip in Revit too. The family cannot move its bar off
    the middle of its distribution line, so further layers sharing the zone are drawn beside it with lines
    and words, side by side across the strip with their words a text height clear of each other's and of
    the family's own words; with no room left, on the family's bar with a leader to a clear spot. Each
    set's distribution line has a place of its own along the bars, off the other sets' and the grid lines
    across them (``avoid_u``). ``vertical``: the bars run up the sheet (in X direction); ``avoid``: grid
    lines along the bars (their place across), kept out of the words; ``inside``: the slab on the sheet,
    where a leader's words would rather go; ``clear``: what else the words keep clear of (the piles, the
    outlines, a corner part's plan past its corner); ``rather``: what a leader's words keep clear of where
    they can (a corner part's corner on past the slab).

    A leader's words stay in its own strip, anywhere along it (on the slab, over a spread line there sooner
    than past the slab's ends; past its ends if they must, past its side for a strip at that side, and past
    a corner's line only sooner than have their leader cross words), not in another strip's: the office's
    two lines either side of a shoulder where they fit, else one line on it, a text height clear of other
    words and off the grid lines along the bars, and a leader from the shoulder to the bar that crosses no
    words (its own neither) nor pile circles, and where it can runs along no other leader. A strip's
    leaders keep its bars' lines on past the bars' ends clear (the way the farther leaders come in) where
    that leaves them room.
    A set cut at a corner's line (``_cut_at_corner``) is drawn by its middle bar. Returns the boxes the
    bars, lines and words take."""
    s = v.scale
    h = TEXT_MM * LABEL * s
    g = 0.3 * h  # words off their bar
    room = g + (FAMILY_WORDS * TEXT_MM * s if fam else h)  # beside a family's bar: its own words in Revit
    up = -1.0 if vertical else 1.0  # across: from a label's baseline to the top of its letters
    rot = 90.0 if vertical else 0.0

    def at(u: float, w: float) -> tuple[float, float]:
        """A point on the sheet from u along the bars and w across them."""
        return (w, u) if vertical else (u, w)

    def thin(u0: float, u1: float, w0: float, w1: float) -> tuple[float, float, float, float]:
        p, q, e = at(u0, w0), at(u1, w1), 0.3 * h
        return (min(p[0], q[0]) - e, min(p[1], q[1]) - e, max(p[0], q[0]) + e, max(p[1], q[1]) + e)

    def foot(form: str, wb: float) -> tuple[float, float]:
        """Across: where a label's words go for a bar at ``wb`` (two lines one each side, or one line)."""
        if form == "two":
            return (wb - g - h, wb + g + h)
        a, b = wb, wb + (up if form == "one" else -up) * (g + h)
        return (min(a, b), max(a, b))

    def lines_of(x: dict[str, Any], form: str) -> list[tuple[str, float]]:
        """A label's lines and their baselines across."""
        one, two, single = _add_words(x)
        wb = x["wbar"]
        if form == "two":
            return [(one, wb + up * g), (two, wb - up * (g + h))]
        return [(single, wb + up * g if form == "one" else wb - up * (g + h))]

    def gridded(lo: float, hi: float, wb: float) -> bool:
        """A grid line through the words (one on the bar itself is as the office draws it)."""
        return any(lo < a < hi and abs(a - wb) > 0.5 * g for a in avoid)

    for x in sets:
        (s0, s1), (a0, a1), (b0, b1) = x["span"], x["across"], x.get("mid_bar") or x["bar"]
        if vertical:
            x.update(u=(-s1, -s0), bu=(-b1, -b0), w=(a0, a1))
        else:
            x.update(u=(s0, s1), bu=(b0, b1), w=(-a1, -a0))
        x.update(lead=False, texts=[], spot=None, leader=None)
    # Across: per strip, the groups of sets overlapping along it; in each the first on the strip's middle.
    strips: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for x in sets:
        strips.setdefault((round(x["w"][0]), round(x["w"][1])), []).append(x)
    order: list[list[dict[str, Any]]] = []  # each strip's sets, group by group, the family first
    for key in sorted(strips):
        group = sorted(strips[key], key=lambda x: (x["u"][0], x["layer"]))
        w0, w1 = group[0]["w"]
        wc = (w0 + w1) / 2
        clusters: list[list[dict[str, Any]]] = []
        for x in group:
            if clusters and x["u"][0] < max(y["u"][1] for y in clusters[-1]) - 1.0:
                clusters[-1].append(x)
            else:
                clusters.append([x])
        row: list[dict[str, Any]] = []
        for cl in clusters:
            cl.sort(key=lambda x: (x["layer"], x["u"][0]))
            lead, others = cl[0], cl[1:]
            lead.update(lead=True, wbar=wc, form="leader")
            for form in ("two", "one", "down"):
                lo, hi = foot(form, wc)
                if w0 + 0.2 * h <= lo and hi <= w1 - 0.2 * h and not gridded(lo, hi, wc):
                    lead["form"] = form
                    break
            free = lead["form"] != "leader"

            def fits(
                form: str,
                wb: float,
                placed: list[tuple[float, float]],
                free: bool = free,
                w0: float = w0,
                w1: float = w1,
                wc: float = wc,
            ) -> bool:
                lo, hi = foot(form, wb)
                return (
                    free
                    and w0 + 0.2 * h <= lo
                    and hi <= w1 - 0.2 * h
                    and not (lo < wc + room + h and wc - room - h < hi)  # the family's words
                    and not any(lo < b + h and a - h < hi for a, b in placed)  # a text height apart
                    and not gridded(lo, hi, wb)
                )

            step = 0.1 * h
            spots = sorted(
                (w0 + k * step for k in range(int((w1 - w0) / step) + 1)), key=lambda w: abs(w - wc)
            )
            # Labels on one line only where they fit their zones between the spread lines.
            zone = min(x["u"][1] - x["u"][0] for x in cl) - (len(cl) * 1.2 + 1.0) * h
            one_line = all(CHAR * h * len(_add_words(x)[2]) <= zone for x in others)
            best: tuple[str, list[float]] = ("two", [])
            for form in ("two", "one") if one_line else ("two",):
                placed: list[tuple[float, float]] = []
                got: list[float] = []
                for wb in spots:
                    if len(got) < len(others) and fits(form, wb, placed):
                        placed.append(foot(form, wb))
                        got.append(wb)
                if len(got) > len(best[1]) or (len(got) == len(others) and form == "two"):
                    best = (form, got)
                if len(got) == len(others):
                    break
            for i, x in enumerate(others):
                if i < len(best[1]):
                    x.update(wbar=best[1][i], form=best[0])
                else:
                    x.update(wbar=wc, form="leader")  # on the family's bar (as the layers lie), a leader
            row += [lead] + sorted(others, key=lambda x: abs(x["wbar"] - wc))
        order.append(row)
        # Along: each set's distribution line near its zone's end, a place of its own (off the laps of
        # stock bars too).
        laps = [
            (min(a["bu"][1], b["bu"][1]), max(a["bu"][0], b["bu"][0]))
            for a in row
            for b in row
            if a is not b and a["run"] == b["run"] and a["piece"] + 1 == b["piece"]
        ]
        dists: list[float] = []
        for x in row:
            (u0, u1), (bu0, bu1) = x["u"], x["bu"]
            top, bottom = min(u1, bu1) - 0.5 * h, max(u0, bu0) + 0.5 * h
            cands = [top - k * 0.6 * h for k in range(max(int((top - bottom) // (0.6 * h)), 0) + 1)]
            ok = [
                c
                for c in cands
                if all(abs(c - d) >= 1.2 * h for d in dists)
                and all(abs(c - a) >= 0.6 * h for a in avoid_u)
                and not any(min(p, q) - 0.8 * h < c < max(p, q) + 0.8 * h for p, q in laps)
            ]
            x["dist_u"] = ok[0] if ok else top
            dists.append(x["dist_u"])
    # What the words keep clear of: the words already on the plan, the bars (but those on the line of its
    # own bar: the words stand beside that line) and the spread lines.
    keep_clear = list(clear)  # (the name is the check's below)
    taken = [b for b, _ in text_boxes(v.items, char=CHAR)] + keep_clear
    spreads = [thin(x["dist_u"], x["dist_u"], *x["w"]) for x in sets]
    bars = [(x["wbar"], thin(*x["bu"], x["wbar"], x["wbar"])) for x in sets]
    lines = spreads + [b for _, b in bars]
    # Beside a family's bar its own words in Revit: no other words there, ever.
    revit = (
        [thin(*x["bu"], x["wbar"] - room + 0.3 * h, x["wbar"] + room - 0.3 * h) for x in sets if x["lead"]]
        if fam
        else []
    )
    region = box(v.items)
    region = [region[0] - 30 * s, region[1] - 30 * s, region[2] + 30 * s, region[3] + 30 * s]

    def clear(x: dict[str, Any], texts: list[dict[str, Any]]) -> bool:
        keep = taken + spreads + [b for w, b in bars if abs(w - x["wbar"]) > 1.0]
        return not any(_hit(_text_box(t, CHAR), b, 0.2 * h) for t in texts for b in keep)

    def starts(x: dict[str, Any], length: float) -> list[float]:
        """Where a label may start along its bar: in its zone, nearest the middle, then on along the bar."""
        (u0, u1), (bu0, bu1) = x["u"], x["bu"]
        out = []
        for lo, hi in (
            (max(u0, bu0) + 0.5 * h, min(u1, bu1) - 0.5 * h),
            (bu0 + 0.5 * h, bu1 - 0.5 * h),
        ):
            if hi - lo < length:
                continue
            mid = (max(u0, bu0) + min(u1, bu1)) / 2 - length / 2
            n = int((hi - lo - length) // (0.5 * h))
            out += [min(max(mid, lo), hi - length)] + sorted(
                (lo + k * 0.5 * h for k in range(n + 1)), key=lambda u: abs(u - mid)
            )
        return out

    for row in order:
        for x in row:
            # The form it was given room for, else one line in that room.
            for form in {"two": ["two", "one", "down"], "one": ["one"], "down": ["down"]}.get(x["form"], []):
                words = lines_of(x, form)
                length = CHAR * h * max(len(t) for t, _ in words)
                for u in starts(x, length):
                    texts = [
                        {"type": "text", "at": list(at(u, b)), "text": t, "h": h, "rot": rot}
                        for t, b in words
                    ]
                    if clear(x, texts):
                        x["texts"] = texts
                        taken.extend(_text_box(t, CHAR) for t in texts)
                        break
                if x["texts"]:
                    break
    # The piles, which leaders do not cross; the words a leader's words keep a text height from (the
    # piles, lines and outlines half of one).
    rings = [(it["c"], it["r"]) for it in v.items if it["type"] == "circle" and it["layer"] == "concrete"]

    def heads(p: tuple[float, float], q: tuple[float, float]) -> list[tuple[float, float, float, float]]:
        """The boxes of the pile circles a line from p to q runs through."""
        return [_circle_box(c, r) for c, r in rings if _off_line(c, p, q) < r]

    said = [b for b, _ in text_boxes(v.items, char=CHAR)] + [
        _text_box(t, CHAR) for x in sets for t in x["texts"]
    ]

    def block(x: dict[str, Any], form: str) -> tuple[tuple[float, ...], list[tuple[str, float]], float]:
        """A leader's words as a block on the sheet from its shoulder's start (0, 0), the shoulder along
        the bars: "two" the office's two lines, "ø16 @150" one side of it and "L = 4000 (ADD.)" the other
        (as by a bar), "one" a line on it. Returns its box, its lines (words, their baseline across) and
        its length along the bars."""
        one, two, single = _add_words(x)
        if form == "two":
            tw = CHAR * h * max(len(one), len(two))
            lines = [(one, up * g), (two, -up * (g + h))]
            return ((-g - h, 0.0, g + h, tw) if vertical else (0.0, -g - h, tw, g + h)), lines, tw
        tw = CHAR * h * len(single)
        return ((-g - h, 0.0, 0.0, tw) if vertical else (0.0, 0.0, tw, g + h)), [(single, up * g)], tw

    drawn_from = len(spreads) + len(bars)  # in ``lines``: the leaders and shoulders drawn so far
    rules = [thin(-1e9, 1e9, a, a) for a in avoid]  # the grid lines along the bars, off the words

    def fair(
        p: tuple[float, float], q: tuple[float, float], own: list[tuple[float, ...]], apart: bool
    ) -> bool:
        """Whether a leader from p to q crosses no words (``own``: its label's, as drawn) nor piles, nor
        runs along a spread line (``apart``: nor along another leader)."""
        return (
            not heads(p, q)
            and not _crosses(p, q, said + own)
            and all(_length_in(p, q, b) <= 1.5 * h for b in spreads + (lines[drawn_from:] if apart else []))
        )

    def leader(x: dict[str, Any], via: bool) -> tuple[bool, bool, bool]:
        """A set with no room by its bar: its words (along the bars, as the labels) where they are clear,
        near it, on a shoulder, and a leader from the shoulder to the bar that crosses no words. In its own
        strip the office's two lines (or one line where they do not fit); elsewhere one line. ``via``: keep
        the lines of its strip's bars on past their ends clear where it can (the other leaders' way to
        their bars). Returns whether the words are in its strip, the leader crosses no words and the words
        are this side of a corner's line."""
        (u0, u1), (bu0, bu1) = x["u"], x["bu"]
        tip = at((max(u0, bu0) + min(u1, bu1)) / 2, x["wbar"])
        tips = [at(u, x["wbar"]) for u in _grid(bu0 + 0.5 * h, bu1 - 0.5 * h, 0.5 * h, bu0)] or [tip]
        # Its own strip across (the words between its spread line's ends), on the slab, then on past
        # its edges (a strip at the slab's side: past that side too, beside it and in no other strip);
        # anywhere only if the strip has no room at all.
        a0, a1 = x.get("strip_across") or x["across"]  # (a set cut at a corner: its whole strip)
        w0, w1 = (a0, a1) if vertical else (-a1, -a0)
        slab = inside or region
        k = 0 if vertical else 1
        mine = (
            *((max(w0, slab[0]), slab[1]) if vertical else (slab[0], max(w0, slab[1]))),
            *((min(w1, slab[2]), slab[3]) if vertical else (slab[2], min(w1, slab[3]))),
        )
        band = (w0, region[1], w1, region[3]) if vertical else (region[0], w0, region[2], w1)
        side0 = region[k] if inside and w0 <= inside[k] - s + 1.0 else w0
        side1 = region[k + 2] if inside and w1 >= inside[k + 2] + s - 1.0 else w1
        beside = (side0, region[1], side1, region[3]) if vertical else (region[0], side0, region[2], side1)
        apart = [(b[0] - 0.5 * h, b[1] - 0.5 * h, b[2] + 0.5 * h, b[3] + 0.5 * h) for b in said]
        hard = keep_clear + apart + revit
        fixed = hard + list(rather)
        way_in = [thin(-1e9, 1e9, y["wbar"], y["wbar"]) for y in sets if y["w"] == x["w"]] if via else []
        own, elsewhere = ("two", "one"), ("one",)
        ruled = lines + rules
        along = lines[len(spreads) :] + rules  # (words may cross a spread line)
        past = [(fixed + ruled, 1e9, beside, own), (fixed, 1e9, beside, own)] if beside != band else []
        got = None  # (spot, box, lines, length, leader)
        mine_strip = clean = False
        first = None  # in its strip, if no spot there has a clear leader: the first found
        for keep, r, within, forms in (
            (fixed + ruled + way_in, 30 * s, mine, own),
            (fixed + ruled + way_in, 60 * s, mine, own),
            (fixed + ruled + way_in, 60 * s, band, own),
            (fixed + along + way_in, 1e9, mine, own),
            (fixed + ruled + way_in, 1e9, band, own),
            *([(fixed + ruled, 1e9, band, own)] if via else []),
            (fixed, 1e9, band, own),
            *past,
            *([(hard, 1e9, band, own)] if rather else []),  # (past a corner rather than over words)
            (taken + revit + ruled, 30 * s, slab, elsewhere),
            (taken + revit + ruled, 30 * s, region, elsewhere),
            (taken + revit + ruled, 60 * s, region, elsewhere),
            (taken + revit, 30 * s, region, elsewhere),
            (taken + revit, 1e9, region, elsewhere),
        ):
            if forms is elsewhere and first is not None:
                got, mine_strip = first, True  # its own strip, a leader over words, not another strip
                break
            strip_pass = forms is own
            for form in forms:  # the office's two lines where they fit (the shorter), else one
                bb, words, tw = block(x, form)
                near = (tip[0] - r - tw, tip[1] - r - tw, tip[0] + r + tw, tip[1] + r + tw)
                where = (
                    *(max(a, b) for a, b in zip(near[:2], within[:2], strict=True)),
                    *(min(a, b) for a, b in zip(near[2:], within[2:], strict=True)),
                )
                prefer = (tip[0] + 3 * s, tip[1] - tw / 2) if vertical else (tip[0] - tw / 2, tip[1] + 3 * s)
                tried: list[tuple[float, float, float, float]] = []
                for _ in range(LEADER_TRIES):  # (spots whose leader would cross words left out)
                    move = _clear_spot(bb, keep + tried, where, prefer, 0.5 * s, 0.5 * h)
                    if move is None:
                        break
                    ax, ay = move
                    here = (bb[0] + ax, bb[1] + ay, bb[2] + ax, bb[3] + ay)
                    sl = tw * CHAR_W / CHAR  # the shoulder as long as the words are in CAD
                    ends = [(ax, ay), (ax, ay + sl)] if vertical else [(ax, ay), (ax + sl, ay)]
                    ways = sorted(((p, q) for p in ends for q in tips), key=lambda pq: math.dist(*pq))
                    drawn = [
                        _text_box(
                            {"at": [ax + b, ay] if vertical else [ax, ay + b], "text": t, "h": h, "rot": rot}
                        )
                        for t, b in words
                    ]
                    way = next((pq for pq in ways if fair(*pq, drawn, True)), None) or next(
                        (pq for pq in ways if fair(*pq, drawn, False)), None
                    )
                    if way is None and first is None:
                        first = (move, here, words, ends, ways[0])
                    if way is not None:
                        got, mine_strip, clean = (move, here, words, ends, way), strip_pass, True
                        break
                    # Not here, nor behind the words its leader would cross (seen from the bar).
                    tried.append(here)
                    k = 1 if vertical else 0
                    away = 1.0 if (here[k] + here[k + 2]) / 2 > tip[k] else -1.0
                    for b in [b for b in said if _crosses(*ways[0], [b])] + heads(*ways[0]):
                        if vertical:
                            tried.append((b[0], b[1], b[2], 1e9) if away > 0 else (b[0], -1e9, b[2], b[3]))
                        else:
                            tried.append((b[0], b[1], 1e9, b[3]) if away > 0 else (-1e9, b[1], b[2], b[3]))
                if got:
                    break
            if got:
                break
        if got is None:  # nowhere: past the plan's right
            bb, words, tw = block(x, "one")
            ax, ay = region[2], tip[1]
            sl = tw * CHAR_W / CHAR
            ends = [(ax, ay), (ax, ay + sl)] if vertical else [(ax, ay), (ax + sl, ay)]
            got = ((ax, ay), (bb[0] + ax, bb[1] + ay, bb[2] + ax, bb[3] + ay), words, ends, (ends[0], tip))
        (ax, ay), here, words, ends, (p, x["tip"]) = got
        here_side = not any(_overlap(here, b) > 0 for b in rather)
        x["spot"], x["leader"] = (ax, ay), (ends, p)
        x["leader_words"] = [((ax + b, ay) if vertical else (ax, ay + b), t) for t, b in words]
        taken.append(here)
        said.append(here)
        # Its shoulder and leader: no later words over them.
        lines.extend(_segment_boxes(*ends, 0.3 * h) + _segment_boxes(p, x["tip"], 0.3 * h))
        return mine_strip, clean, here_side

    # Strip by strip, its leaders laid out with the ways to the bars kept clear, else without; the better.
    for row in order:
        todo = [x for x in row if not x["texts"]]
        if not todo:
            continue
        mark = (len(taken), len(said), len(lines))
        best: tuple[tuple[int, ...], bool] | None = None
        for via in (True, False):
            done = [leader(x, via) for x in todo]
            score = tuple(sum(not d[i] for d in done) for i in range(3))
            if best is None or score < best[0]:
                best = (score, via)
            if score == (0, 0, 0):
                break
            del taken[mark[0] :], said[mark[1] :], lines[mark[2] :]
        else:
            for x in todo:
                leader(x, best[1])
    # Each set drawn as the family draws it (its fallback items), and the family for the first of a group.
    t = 0.6 * s
    for x in sets:
        L, phi, du, wb = x.get("L_bar", x["L"]), x["phi"], x["dist_u"], x["wbar"]
        (bu0, bu1), (w0, w1) = x["bu"], x["w"]
        k = bar_key(phi)
        fb = v.sub()
        fb.line(k, at(bu0, wb), at(bu1, wb))
        fb.line("dims", at(du, w0), at(du, w1))
        for w in (w0, w1):
            fb.line("dims", at(du - t, w), at(du + t, w))
        fb.circle("dims", at(du, wb), 0.4 * s)
        for it in x["texts"]:
            fb.text(tuple(it["at"]), it["text"], LABEL, rot)
        if x["spot"] is not None:
            ends, near = x["leader"]
            fb.line("dims", *ends)
            fb.line("dims", near, x["tip"])
            for p, words in x["leader_words"]:
                fb.text(p, words, LABEL, rot)
        strip = {"column": " C.S.", "field": " F.S."}.get(x["strip"], "")
        a0, a1 = x["across"]
        count = len(_grid(a0, a1, x["sp"], a0 + x["sp"] / 2))
        piece = f", bar {x['piece'] + 1} of {x['pieces']}" if x["pieces"] > 1 else ""
        if x.get("L_min") is not None and x["L_min"] < x["L"] - 0.5:
            piece += f", cut at the corner: L {_mm(x['L_min'])} to {_mm(x['L'])}"
        params = [
            P("L", mm=L),
            P("Spacing", mm=x["sp"]),
            P("Diameter", mm=phi),
            P("Distribution|Distribution Length", mm=w1 - w0),
            P("Top No.", n=x["layer"]),
            P("TOP REINF.", n=1 if face == "top" else 0),
            P(
                "Comments",
                text=f"{x['mark'] + ', ' if x.get('mark') else ''}{count} bars, {x['name']}{strip}{piece}",
            ),
            *({**P(n, n=0), "only": "yesno"} for n in HOOKS),
        ]
        v.family(
            fam if x["lead"] else "",
            at((bu0 + bu1) / 2, (w0 + w1) / 2),
            params,
            fb,
            align="center",
            expect=(w1 - w0, L) if vertical else (L, w1 - w0),
        )
        # Stock bars of one run lapped end to end: their ends marked across the bar, in Revit too.
        b0, b1 = x.get("mid_bar") or x["bar"]
        for e, on in ((b0, x["piece"] > 0), (b1, x["piece"] < x["pieces"] - 1)):
            if on:
                u = -e if vertical else e
                v.line(k, at(u, wb - t), at(u, wb + t))
    # (and the families' own words beside their bars in Revit)
    return (
        taken
        + lines
        + [thin(*x["bu"], x["wbar"] - room, x["wbar"] + room) for x in sets if x["lead"] and fam]
    )


def _slab_plan(
    d: dict[str, Any],
    face: str,
    along: str,
    faces: list[dict[str, Any]],
    piles: list[dict[str, Any]],
    beams: list[dict[str, Any]],
    st: DrawingSettings,
    base: tuple[float, float],
    base_text: str,
) -> View:
    """One face's bars in one direction, as SC-201's plans: the berth left to right and the sea at the
    bottom, so bars in X direction run up the sheet; the strips' widths along the top, the mesh by its
    symbol, each set of additional bars by the RFT_ADD family (HL horizontal on the plan, VL vertical)."""
    X0, X1 = (x * 1000 for x in d["box_m"]["X"])
    Y0, Y1 = (y * 1000 for y in d["box_m"]["Y"])
    m = "M11" if along == "X" else "M22"
    vertical = along == "X"
    v = View(
        f"{d['element']} - {face} plan {m}",
        f"{d['element']}: typical slab {face} reinforcement plan - {m} bars in {along} direction",
        100,
        d["element"],
        base,
        base_text,
    )
    s = v.scale
    _slab_edges(v, d)
    gx, gy = _plan_context(v, (X0, Y0, X1, Y1), piles, beams, _mitre(d))
    for j in d.get("construction_joints") or []:
        ln = j.get("line") or {}
        if ln.get("along") != along or ln.get("at_m") is None or not ln.get("range_m"):
            continue
        c = ln["at_m"] * 1000
        r0, r1 = (t * 1000 for t in ln["range_m"])

        def pt(a: float, b: float) -> tuple[float, float]:
            """A point a along the bars (model mm) and b across them."""
            return plan_pt(a, b) if along == "X" else plan_pt(b, a)

        v.line("zones", pt(c, r0), pt(c, r1))
        for x in j["additional"]:
            half = x.get("length_m", 0) * 500
            s0 = (x["from_m"] if x.get("from_m") is not None else ln["range_m"][0]) * 1000
            s1 = (x["to_m"] if x.get("to_m") is not None else ln["range_m"][1]) * 1000
            for g in _grid(s0, s1, x["spacing_mm"], s0 + x["spacing_mm"] / 4):
                v.line(bar_key(x["diameter_mm"]), pt(c - half, g), pt(c + half, g))
        words = "; ".join(x["label"] for x in j["additional"]) or "no additional bars"
        p = pt(c, min(r0, r1))
        v.text((p[0] + 2 * s, p[1] + 2 * s), f"Construction joint: {words}", 1.0)
    free = _free_edges(d, along, beams)
    sets = _marked_sets(d, faces, along, beams, st)
    # The strips' widths along the plan's top edge (or its left edge for bars across the sheet), as SC-201
    # (the strip's whole width where a corner's line cuts its bars short); strips that overlap (in an
    # older bar file) on a row of their own, further out.
    strips = sorted(
        {
            (round(a[0]), round(a[1]), x["strip"])
            for x in sets
            if x["strip"]
            for a in [x.get("strip_across") or x["across"]]
        }
    )
    bx = box(v.items)
    hd = TEXT_MM * s
    rows: list[list[tuple[float, float]]] = []
    for a0, a1, kind in strips:
        k = next(
            (i for i, r in enumerate(rows) if all(a1 <= b0 + 1 or a0 >= b1 - 1 for b0, b1 in r)), len(rows)
        )
        if k == len(rows):
            rows.append([])
        rows[k].append((a0, a1))
        tag = "C.S." if kind == "column" else "F.S."
        tw = CHAR * TEXT_MM * s * len(tag)
        if vertical:
            y = bx[3] + 1 * s + k * 8 * s
            v.dim((a0, y), (a1, y), 3 * s, _mm(a1 - a0))
            v.text(((a0 + a1) / 2 - tw / 2, y + 3.6 * s + hd + 0.6 * s), tag, 1.0)
        else:
            x0 = bx[0] - 1 * s - k * 22 * s
            v.dim((x0, -a1), (x0, -a0), 3 * s, _mm(a1 - a0))
            wd = CHAR * hd * len(_mm(a1 - a0))
            v.text((x0 - 3.8 * s - wd - 1.0 * s - tw, (-a1 - a0) / 2), tag, 1.0)
    fam = st.additional_bars_y_family if vertical else st.additional_bars_x_family
    corners = [plan_pt(*p) for p in _slab_outline(d)]  # the slab on the sheet, to a corner part's line
    sx0, sy0 = min(p[0] for p in corners), min(p[1] for p in corners)
    sx1, sy1 = max(p[0] for p in corners), max(p[1] for p in corners)
    inside = (min(sx0, sx1) + s, min(sy0, sy1) + s, max(sx0, sx1) - s, max(sy0, sy1) - s)
    # The words keep clear of the piles, the slab's and beams' outlines and a corner part's plan past its
    # corner, as of each other.
    e = 0.3 * TEXT_MM * s
    clear = [tuple(box([it])) for it in v.items if it["type"] == "circle" and it["layer"] == "concrete"]
    for it in v.items:
        if it["layer"] != "concrete" or it["type"] not in ("line", "rect"):
            continue
        if it["type"] == "line":
            clear += _segment_boxes(it["a"], it["b"], e)
        else:
            (ax, ay), (bx_, by_) = it["a"], it["b"]
            for p, q in (
                ((ax, ay), (bx_, ay)),
                ((bx_, ay), (bx_, by_)),
                ((bx_, by_), (ax, by_)),
                ((ax, by_), (ax, ay)),
            ):
                clear += _segment_boxes(p, q, e)
    clear += _past_boxes(d)
    taken = _place_sets(
        v,
        sets,
        vertical,
        fam,
        face,
        gy if vertical else [-x for x in gx],
        [-x for x in gx] if vertical else gy,
        inside,
        clear,
        _past_boxes(d, reach=20000.0),
    )
    taken += [tuple(box([it])) for it in v.items if it["type"] == "circle"]  # the piles
    e = 0.3 * TEXT_MM * s
    grid = [(-1e9, -x - e, 1e9, -x + e) for x in gx] + [(y - e, -1e9, y + e, 1e9) for y in gy]
    # The mesh's symbol on the slab where it is clear, off the grid lines; else its words over one (as
    # SC-201's are), the circle still off them; else its words over lines too (but clear of words, piles
    # and outlines), the circle clear of all; beside the plan only if the slab has no room at all.
    solid = [b for b, _ in text_boxes(v.items, char=CHAR)] + clear
    mesh_text = []
    for f in faces:
        sub = v.sub()
        _mesh_symbol(
            sub,
            (0.0, 0.0),
            f["mesh"].get("diameter_mm") or 0,
            f["mesh"].get("spacing_mm") or 150.0,
            face,
            along,
        )
        ring = tuple(box([it for it in sub.items if it["type"] != "text"]))
        bb = tuple(box(sub.items))
        for t, _ in text_boxes(sub.items, char=CHAR):  # its words as wide as the labels take them
            bb = (min(bb[0], t[0]), min(bb[1], t[1]), max(bb[2], t[2]), max(bb[3], t[3]))
        centre = ((inside[0] + inside[2]) / 2, (inside[1] + inside[3]) / 2)
        move = _clear_spot(bb, taken + grid, inside, centre, 2.5 * s, 1.0 * s)
        if move is None:
            move = _clear_spot(bb, taken, inside, centre, 2.5 * s, 1.0 * s, [(ring, grid)])
        if move is None:
            move = _clear_spot(bb, solid, inside, centre, 2.5 * s, 1.0 * s, [(ring, taken + grid)])
        if move is None:
            b = box(v.items)
            move = (b[2] + 8 * s - bb[0], centre[1])
        v.merge(sub, *move)
        taken.append((bb[0] + move[0], bb[1] + move[1], bb[2] + move[0], bb[3] + move[1]))
        solid.append(taken[-1])
        layers = " + ".join(f"{layer_name(lay['layer'])} {lay['text']}" for lay in f["mesh"]["layers"])
        mesh_text.append(f"Mesh in {along} direction ({m}): {layers}, cover {_mm(f.get('cover_mm') or 0)}")
    _plan_frame(v, (X0, Y0, X1, Y1))
    side = "VL, vertical" if vertical else "HL, horizontal"
    edges = [e for e in free if e is not None]
    v.caption += mesh_text + [
        f"Additional bars: the office RFT_ADD family ({side} on the plan), centred on its strip; further "
        "layers sharing a zone drawn beside it",
        f"Zones of a strip with the same bars are one bar (up to {STOCK_MAX_MM / 1000:g} m long): "
        f"L = length + 2 x {st.lap_factor:g}ø, rounded up to 100 mm; longer: stock bars lapped "
        f"{st.lap_factor:g}ø (ends marked)"
        + (
            f"; at the slab's free edge ({along} {', '.join(f'{e / 1000:+.2f}' for e in edges)} m) the bars "
            f"stop at the cover"
            if edges
            else ""
        ),
        "Mesh drawn by hand to suit the plan. X towards the sea (down the sheet), Y to the right (the berth)",
    ]
    for c in d.get("corner") or []:
        v.caption += [
            f"Corner: the part stops at the line halving the turn to {c['beyond']} (dash-dot); its bars and "
            f"mesh that cross the line run {st.lap_factor:g}ø past it",
            f"into {c['beyond']} and stop there (L shortest-longest where their lengths vary), lapping with "
            f"{c['beyond']}'s bars (see its plans)",
        ]
    return v


def _slab_views(
    d: dict[str, Any],
    piles: list[dict[str, Any]],
    st: DrawingSettings,
    beams: list[dict[str, Any]] | None = None,
) -> list[View]:
    """A slab's drawings: a plan per face and direction, the long sections at a piles strip and between
    piles strips, the connection to a pile and the shear links, all on the slab sheets."""
    bx = d.get("box_m") or {}
    if not bx.get("X") or not bx.get("Y"):
        return []
    beams = beams or []
    X0, X1 = (v * 1000 for v in bx["X"])
    Y0, Y1 = (v * 1000 for v in bx["Y"])
    fr = d.get("frame")
    inside = not fr and X0 <= 0 <= X1 and Y0 <= 0 <= Y1
    # The slab's corner on the sea side (a corner part's: where its sea edge meets the corner's line).
    sea = [p for p in _slab_outline(d) if abs(p[0] - X1) < 1.0] or [(X1, Y0)]
    cx, cy = min(sea, key=lambda p: p[1])
    base = (0.0, 0.0) if inside else plan_pt(cx, cy)
    gx, gy = turn_mm(fr, cx, cy, back=True)  # a corner part's own axes: its corner in the model's
    base_text = (
        "the model origin (X 0, Y 0)"
        if inside
        else f"the slab's corner on the sea side, X {round(gx) / 1000:g}, Y {round(gy) / 1000:g}"
    )
    views = []
    # One plan per face and moment direction, as Ahmed reads them: M11 bars in X direction, M22 in Y.
    for face, along in (("bottom", "X"), ("bottom", "Y"), ("top", "X"), ("top", "Y")):
        faces = [f for f in d["faces"] if f["face"] == face and f["bars_along"] == along]
        if faces:
            views.append(_slab_plan(d, face, along, faces, piles, beams, st, base, base_text))
    views += _slab_cuts(d, piles, beams, st)
    marks = _marks_view(d, beams, st)
    if marks:
        views.append(marks)
    views += _slab_pile_section(d, piles, st, beams)
    if d.get("links"):
        v = View(
            f"{d['element']} - shear links",
            f"{d['element']}: shear link zones",
            100,
            d["element"],
            base,
            base_text,
        )
        _slab_edges(v, d)
        _plan_context(v, (X0, Y0, X1, Y1), piles, beams, _mitre(d))
        for z in d["links"]:
            zx0, zx1 = (x * 1000 for x in z["x_m"])
            zy0, zy1 = (y * 1000 for y in z["y_m"])
            p, q = plan_pt(zx0, zy0), plan_pt(zx1, zy1)
            if _mitre(d):  # a corner part's zones to its corner's line
                zone = clip_polygon([(zx0, zy0), (zx1, zy0), (zx1, zy1), (zx0, zy1)], _mitre(d))
                if not zone:
                    continue
                _outline(v, zone, bar_key(z["diameter_mm"] or 10))
                sheet = [plan_pt(*c) for c in zone]
                p = (min(c[0] for c in sheet), min(c[1] for c in sheet))
                q = (max(c[0] for c in sheet), max(c[1] for c in sheet))
            else:
                v.rect(bar_key(z["diameter_mm"] or 10), p, q)
            words = (
                f"SHEAR LINKS ø{_mm(z['diameter_mm'] or 0)} @{_mm(z['sx_mm'] or 0)} (X)"
                f" x {_mm(z['sy_mm'] or 0)} (Y)"
            )
            h = TEXT_MM * v.scale
            w = CHAR * h * len(words)
            at = ((p[0] + q[0]) / 2 - w / 2, (p[1] + q[1]) / 2 - h / 2)
            # In the zone, clear of the piles and of the words already there (the middle when it can).
            region = (min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1]))
            move = _clear_spot(
                (at[0], at[1], at[0] + w, at[1] + h), _taken(v.items), region, (0.0, 0.0), h / 2, h / 2
            )
            if move is not None:
                at = (at[0] + move[0], at[1] + move[1])
            v.text(at, words, 1.0)
        _plan_frame(v, (X0, Y0, X1, Y1))
        v.caption.append(
            "Shear link zones in plan, spacing in X x spacing in Y; the links are drawn in the long sections."
        )
        v.shows = "shear"
        views.append(v)
    for v in views:
        v.group = "slab"
    return views


def _host_levels(piles: list[dict[str, Any]], host: str) -> tuple[float, float] | None:
    """The soffit and top (m) of a slab or beam as the piles' connections found them, if any did."""
    for p in piles:
        for q in p.get("positions") or []:
            c = (q or {}).get("connection") or {}
            if (
                c.get("host") == host
                and c.get("host_soffit_m") is not None
                and c.get("host_top_m") is not None
            ):
                return c["host_soffit_m"], c["host_top_m"]
    return None


def _note(
    lines: list[str],
    xs: list[float],
    prefer: float,
    y: Callable[[float], float] | float,
    side: int = 1,
) -> dict[str, Any]:
    """A leader to place: its words, where its tip may go (``xs``, along a bar or at its dots), the place it
    would rather, the tip's height (a function of x, or a number) and the side its words go (1: right)."""
    return {"lines": lines, "xs": list(xs), "prefer": prefer, "y": y, "side": side}


def _callouts(v: View, items: list[dict[str, Any]], y0: float, up: bool, size: float = NOTE) -> float:
    """Leaders as the office draws them on a section (``_note`` each), the words set in tiers above
    (``up``) or below the line ``y0``: each in the nearest tier, its tip nearest the place it would rather,
    where neither its words nor its leader cross another's. Returns the tiers' far edge."""
    s = v.scale
    h = TEXT_MM * size * s
    g = 0.4 * h
    step = 2 * 1.4 * h + 1.4 * h
    placed: list[tuple[int, float, float, float]] = []
    far = y0

    def clear(k: int, x: float, x0: float, x1: float) -> bool:
        return not any(
            (kk == k and a < x1 + 2 * h and x0 - 2 * h < b)  # words beside words
            or (kk > k and x0 - g < lx < x1 + g)  # a leader from further out through the words
            or (kk < k and a - g < x < b + g)  # the leader through nearer words
            or abs(x - lx) < 1.5 * h  # two leaders side by side
            for kk, a, b, lx in placed
        )

    for c in sorted(items, key=lambda c: (len(c["xs"]), c["prefer"])):
        if not c["xs"]:
            continue
        w = CHAR * h * max(len(t) for t in c["lines"])
        xs = sorted(c["xs"], key=lambda x: abs(x - c["prefer"]))

        def span(x: float, w: float = w, side: int = c["side"]) -> tuple[float, float]:
            return (x, x + g + w) if side > 0 else (x - g - w, x)

        where = next(
            ((k, x) for k in range(12) for x in xs if clear(k, x, *span(x))),
            (1 + max((p[0] for p in placed), default=-1), xs[0]),
        )
        k, x = where
        x0, x1 = span(x)
        placed.append((k, x0, x1, x))
        n = len(c["lines"])
        if up:
            yu = y0 + k * step
            bases = [yu + 0.4 * h + (n - 1 - i) * 1.4 * h for i in range(n)]
            far = max(far, bases[0] + h)
        else:
            bases = [y0 - k * step - h - i * 1.4 * h for i in range(n)]
            yu = bases[-1] - 0.4 * h
            far = min(far, yu)
        tip = (x, c["y"](x) if callable(c["y"]) else c["y"])
        v.line("dims", (x0, yu), (x1, yu))
        v.line("dims", (x, yu), tip)
        for words, yb in zip(c["lines"], bases, strict=True):
            tx = x + g if c["side"] > 0 else x0
            v.text((tx, yb), words, size)
    return far


def _break(v: View, x0: float, x1: float, y: float) -> None:
    """A break line across from x0 to x1 at y (a pile cut short)."""
    xm, t = (x0 + x1) / 2, 0.06 * (x1 - x0) + 0.5 * v.scale
    pts = [(x0 - t, y), (xm - t, y), (xm - t / 2, y + t), (xm + t / 2, y - t), (xm + t, y), (x1 + t, y)]
    for a, b in zip(pts[:-1], pts[1:], strict=True):
        v.line("concrete", a, b)


def _cut_bar(
    bottom: bool,
    z: float,
    phi: float,
    xa: float,
    xb: float,
    words: list[str],
    prefer: float,
    xs: list[float] | None = None,
) -> dict[str, Any]:
    """A bar a long section meets: along the cut from xa to xb at height z (or across it, dots at xs),
    its leader's words and where its tip would rather go."""
    return {
        "bottom": bottom,
        "z": z,
        "phi": phi,
        "xa": xa,
        "xb": xb,
        "words": words,
        "prefer": prefer,
        "xs": xs,
    }


def _long_section(
    d: dict[str, Any],
    piles: list[dict[str, Any]],
    beams: list[dict[str, Any]],
    st: DrawingSettings,
    yc: float,
    name: str,
    where: str,
) -> View:
    """A section of the slab cut in X direction at Y = ``yc`` (mm), as SC-201's long sections: the front
    beam on the left (x on the sheet = -X), heights from the slab's soffit; the beams' outlines, the pile
    heads cut, the mesh (bars in X direction as lines, in Y as dots), every additional bar of the strip at
    its layer with its real length and place, the shear links, each named by a leader."""
    el, h = d["element"], d["thickness_mm"]
    X0, X1 = (x * 1000 for x in d["box_m"]["X"])
    lv = _host_levels(piles, el)
    if lv is None and d.get("top_level_m") is not None:  # its own top of concrete level
        lv = (d["top_level_m"] - h / 1000, d["top_level_m"])
    if lv is None:
        lm = d.get("level_m")
        lv = (lm - h / 2000, lm + h / 2000) if lm is not None else (0.0, h / 1000)
    soffit = lv[0]
    base = (0.0, 0.0) if X0 - 3000 <= 0 <= X1 + 3000 else (-X1, 0.0)
    v = View(
        f"{el} - {name}",
        f"{el}: {name}",
        50,
        el,
        base,
        "model X 0 at the slab soffit"
        if base == (0.0, 0.0)
        else f"the slab's sea edge (X {X1 / 1000:g}) at its soffit",
    )
    s = v.scale
    into = st.pile_into_slab
    # The beams at the ends: (beam, centre X, width, soffit and top above the slab's soffit).
    ends: dict[str, tuple[dict[str, Any], float, float, float, float]] = {}
    for b in beams:
        w = b.get("width_mm") or 0.0
        if b.get("along") != "Y" or not w:
            continue
        lo = b["start_m"] if b.get("start_m") is not None else -math.inf
        hi = b["end_m"] if b.get("end_m") is not None else math.inf
        if not min(lo, hi) - 0.01 <= yc / 1000 <= max(lo, hi) + 0.01:
            continue
        c = (b.get("centre_m") or 0.0) * 1000
        kind = {"front_beam": "front", "rear_beam": "rear"}.get(b.get("kind") or "")
        kind = kind or ("front" if c > (X0 + X1) / 2 else "rear")
        edge = X1 if kind == "front" else X0
        if abs(c - edge) > w / 2 + 3000:
            continue
        depth = b.get("depth_mm") or h
        blv = _host_levels(piles, b["element"])
        if blv is None and b.get("top_level_m") is not None:  # its own top of concrete level
            blv = (b["top_level_m"] - depth / 1000, b["top_level_m"])
        if blv is None:
            lm = b.get("level_m") if b.get("level_m") is not None else d.get("level_m")
            blv = (lm - depth / 2000, lm + depth / 2000) if lm is not None else (lv[1] - depth / 1000, lv[1])
        ends.setdefault(kind, (b, c, w, (blv[0] - soffit) * 1000, (blv[1] - soffit) * 1000))
    x_sea = ends["front"][1] - ends["front"][2] / 2 if "front" in ends else X1
    x_land = ends["rear"][1] + ends["rear"][2] / 2 if "rear" in ends else X0
    # A corner part's cut that meets its corner's line ends there: the slab goes on into the next part.
    mitred: dict[str, str] = {}
    got = clip_segment((X0, yc), (X1, yc), _mitre(d)) if _mitre(d) else None
    if got:
        lo, hi = sorted((got[0][0], got[1][0]))
        for kind, past, at in (("front", hi < x_sea - 1.0, hi), ("rear", lo > x_land + 1.0, lo)):
            if past:
                c = min(d["corner"], key=lambda c: abs(_side((at, yc), c["plane"])))
                mitred[kind] = c["beyond"]
                ends.pop(kind, None)
                x_sea, x_land = (at, x_land) if kind == "front" else (x_sea, at)
    sx0, sx1 = -x_sea, -x_land  # the slab's ends on the sheet
    v.line("concrete", (sx0, 0.0), (sx1, 0.0))
    v.line("concrete", (sx0, h), (sx1, h))
    for kind, sx in (("front", sx0), ("rear", sx1)):
        if kind in mitred:  # dash-dot, beyond the bars' laps past it
            v.line("zones", (sx, -4 * s), (sx, h + 4 * s))
        elif kind not in ends:
            v.line("concrete", (sx, 0.0), (sx, h))
    for kind, (_, c, w, ys, yt) in ends.items():
        inner, outer = (-(c - w / 2), -(c + w / 2)) if kind == "front" else (-(c + w / 2), -(c - w / 2))
        v.line("concrete", (outer, ys), (outer, yt))
        v.line("concrete", (outer, yt), (inner, yt))
        v.line("concrete", (outer, ys), (inner, ys))
        if yt > h:
            v.line("concrete", (inner, h), (inner, yt))
        if ys < 0:
            v.line("concrete", (inner, ys), (inner, 0.0))
    # The piles the cut passes through, cut short under the slab or beam they are built into.
    heads: list[tuple[float, float]] = []  # under the slab: (x on the sheet, half its width in the cut)
    cut: list[tuple[float, float]] = []  # every pile drawn, the same way
    stub = 12 * s
    for p in piles:
        if p.get("part") not in ("pile", "infill"):
            continue
        r = p["diameter_mm"] / 2
        for q in p.get("positions") or []:
            dy = abs(q["y"] * 1000 - yc)
            if dy >= r:
                continue
            half, x = math.sqrt(r * r - dy * dy), q["x"] * 1000
            if x_land <= x <= x_sea:
                top = into
                heads.append((-x, half))
            else:
                host = next((e for e in ends.values() if abs(x - e[1]) <= e[2] / 2), None)
                if host is None:
                    continue
                top = host[3] + into
            px, yb = -x, top - into - stub
            cut.append((px, half))
            v.line("concrete", (px - half, yb), (px - half, top))
            v.line("concrete", (px + half, yb), (px + half, top))
            v.line("concrete", (px - half, top), (px + half, top))
            _break(v, px - half, px + half, yb)
    bottom_mesh = [
        (lay["above_soffit_mm"], lay)
        for f in d["faces"]
        if f["face"] == "bottom"
        for lay in f["mesh"]["layers"]
        if lay.get("above_soffit_mm") is not None
    ]
    top_mesh = [
        lay["above_soffit_mm"]
        for f in d["faces"]
        if f["face"] == "top"
        for lay in f["mesh"]["layers"]
        if lay.get("above_soffit_mm") is not None
    ]

    def reach(kind: str, phi: float) -> float:
        """How far a slab bar runs on past the slab's end into the beam there (to 50 short of it if none;
        the lap past a corner's line)."""
        if kind in mitred:
            return st.lap_factor * phi
        return min(st.lap_factor * phi, ends[kind][2] - 75.0) if kind in ends else -50.0

    length = sx1 - sx0
    hn = TEXT_MM * NOTE * s
    # Every bar of the cut, before any is drawn: lines along the cut (bars in X direction), dots across it.
    runs: list[dict[str, Any]] = []
    dots: list[dict[str, Any]] = []
    for f in d["faces"]:
        bottom = f["face"] == "bottom"
        for lay in f["mesh"]["layers"]:
            z = lay.get("above_soffit_mm")
            if z is None:
                continue
            for b in lay["bars"]:
                phi, sp = b["diameter_mm"], b["spacing_mm"] or 150.0
                words = [f"ø{_mm(phi)} mm @{_mm(sp)}"]
                if f["bars_along"] == "X":
                    xa, xb = sx0 - reach("front", phi), sx1 + reach("rear", phi)
                    runs.append(_cut_bar(bottom, z, phi, xa, xb, words, sx0 + 0.05 * length))
                else:
                    xs = _grid(sx0 + 50, sx1 - 50, sp, sx0 + sp / 2)
                    dots.append(_cut_bar(bottom, z, phi, 0, 0, words, sx0 + 0.55 * length, xs))
        # The additional bars as the plans have them (merged, lapped, stopped at free edges), those the cut
        # meets.
        along_x = f["bars_along"] == "X"
        # Marked as the plans mark them: all the faces of this face and direction at once, with the first.
        same = [g for g in d["faces"] if g["face"] == f["face"] and g["bars_along"] == f["bars_along"]]
        sets = [
            x
            for x in (_marked_sets(d, same, f["bars_along"], beams, st) if same[0] is f else [])
            if x["z"] is not None
            and (x["across"] if along_x else x["bar"])[0] - 1
            <= yc
            <= (x["across"] if along_x else x["bar"])[1] + 1
        ]
        groups: dict[tuple[int, int], list[dict[str, Any]]] = {}
        for x in sets:
            if along_x or not any(y["run"] == x["run"] for g in groups.values() for y in g):  # a lap: one row
                groups.setdefault((round(x["zone_span"][0]), round(x["zone_span"][1])), []).append(x)
        for group in groups.values():
            for j, x in enumerate(group):
                tail = f" {x['suffix']}" if x["suffix"] else ""
                b0, b1 = _cut_bar_at(x, yc) if along_x else x["bar"]  # a set cut at a corner: the bar here
                L = round(b1 - b0, 1) if x.get("cuts") and along_x else x["L"]
                words = [f"{x['mark']} ø{_mm(x['phi'])} mm @{_mm(x['sp'])}{tail}", f"L={_mm(L)}mm"]
                if along_x:  # along the cut: the bar at its length and place
                    xa, xb = -b1, -b0
                    va, vb = max(xa, sx0), min(xb, sx1)
                    prefer = va + (j + 1) / (len(group) + 1) * (vb - va)
                    runs.append(_cut_bar(bottom, x["z"], x["phi"], xa, xb, words, prefer))
                    runs[-1]["laps"] = [
                        e for e, on in ((xb, x["piece"] > 0), (xa, x["piece"] < x["pieces"] - 1)) if on
                    ]
                else:  # across the cut: dots over the width the bars are spread
                    a0, a1 = x["across"]
                    xs = _grid(max(-a1, sx0 - 1000), min(-a0, sx1 + 1000), x["sp"], -a1 + x["sp"] / 2)
                    if x.get("cuts"):  # cut at a corner's line: the bars that reach the cut
                        xs = [
                            -w
                            for w, b0, b1 in x["cuts"]
                            if b0 - 1 <= yc <= b1 + 1 and sx0 - 1000 <= -w <= sx1 + 1000
                        ]
                    if xs:
                        prefer = xs[(j + 1) * len(xs) // (len(group) + 1)]
                        dots.append(_cut_bar(bottom, x["z"], x["phi"], 0, 0, words, prefer, xs))
    # Over each pile head only the bottom bars that would meet it (CLEAR_OVER_PILE clear) are cranked up at
    # 1:6, each over the one cranked under it with their clear spacing. The layers that clear the head stay
    # where they are: if a cranked layer would come closer to one of them (or to the top bars) than the
    # spacing, there is no room, the bars are drawn where they are and the congestion is noted.
    need = into + CLEAR_OVER_PILE
    lifts: list[dict[float, float]] = []
    jams: list[tuple[float, int, float, str]] = []
    bottoms = [r for r in runs if r["bottom"]]
    bottom_dots = [r for r in dots if r["bottom"]]

    def meets(r: dict[str, Any], a: float, b: float) -> bool:
        """A bar of the cut in the part a..b of it: along it, or a dot of a bar across it."""
        return any(a < x < b for x in r["xs"]) if r["xs"] is not None else r["xa"] < b and r["xb"] > a

    for px, half in heads:
        flat = (px - half - 50, px + half + 50)
        low = min((r["z"] - r["phi"] / 2 for r in bottoms + bottom_dots if meets(r, *flat)), default=None)
        if low is None or low >= need:
            lifts.append({})
            continue
        far = half + 50 + CRANK_SLOPE * (need - low)
        zone = (px - far, px + far)
        # The layers there, bottom up, those in X direction and those in Y (dots) between them: bars whose
        # depths overlap (the same layer of two zones, lapped side by side) are one layer.
        levels: list[list[Any]] = []  # [underside, top, heights of its bars, largest Ø]
        for lo, hi, z, phi in sorted(
            (r["z"] - r["phi"] / 2, r["z"] + r["phi"] / 2, r["z"], r["phi"])
            for r in bottoms + bottom_dots
            if meets(r, *zone)
        ):
            if levels and lo < levels[-1][1]:
                levels[-1][1] = max(levels[-1][1], hi)
                levels[-1][2].add(z)
                levels[-1][3] = max(levels[-1][3], phi)
            else:
                levels.append([lo, hi, {z}, phi])

        def gap(i: int, levels: list[list[Any]] = levels) -> float:
            """The clear spacing layer i keeps over the one under it: theirs, at most the rule's."""
            (lo, _, _, phi), (_, hi, _, phi0) = levels[i], levels[i - 1]
            return min(max(lo - hi, 0.0), max(CLEAR_OVER_PILE, phi, phi0))

        out: dict[float, float] = {}
        top, n, into_what = 0.0, 0, ""
        for i, (lo, hi, zs, _) in enumerate(levels):
            if lo >= need:  # clears the head: stays, if the layer cranked under it keeps its spacing
                if i and n and top + gap(i) > lo:
                    into_what = f"the bottom layer at {_mm(min(zs))}"
                break
            new = max(need, top + gap(i)) if i else need
            out.update((z, new - lo) for z in zs)
            top, n = hi + new - lo, n + 1
        over = [r["z"] - r["phi"] / 2 for r in runs + dots if not r["bottom"] and meets(r, *zone)]
        if not into_what and over and top + CLEAR_OVER_PILE > min(over):
            into_what = f"the top bars from {_mm(min(over))}"
        if into_what:
            jams.append((px, n, top, into_what))
            out = {}
        lifts.append(out)

    def lift(x: float, z: float) -> float:
        """How much a bottom bar at height z is raised at x: over a pile head and down its cranks at 1:6."""
        up = 0.0
        for (px, half), lz in zip(heads, lifts, strict=True):
            dz = lz.get(z, 0.0)
            if dz > 0:
                run = CRANK_SLOPE * dz
                up = max(up, dz * min(1.0, max(0.0, (half + 50 + run - abs(x - px)) / run)))
        return up

    top_notes: list[dict[str, Any]] = []
    bottom_notes: list[dict[str, Any]] = []

    def along(a: float, b: float) -> list[float]:
        """Where a leader's tip may go on a bar from a to b (the part in the slab, clear of its ends)."""
        a, b = max(a, sx0), min(b, sx1)
        a, b = a + min(0.1 * (b - a), 3 * hn), b - min(0.1 * (b - a), 3 * hn)
        n = max(int((b - a) // hn), 0)
        return [a + i * (b - a) / n for i in range(n + 1)] if n else [(a + b) / 2]

    for r in runs:
        z, phi, bottom = r["z"], r["phi"], r["bottom"]
        xs = {r["xa"], r["xb"]}
        if bottom:
            for (px, half), lz in zip(heads, lifts, strict=True):
                if lz.get(z, 0.0) > 0:
                    for e in (half + 50, half + 50 + CRANK_SLOPE * lz[z]):
                        xs |= {x for x in (px - e, px + e) if r["xa"] < x < r["xb"]}
        pts = [(x, z + (lift(x, z) if bottom else 0.0)) for x in sorted(xs)]
        for a, b in zip(pts[:-1], pts[1:], strict=True):
            v.line(bar_key(phi), a, b)
        for e in r.get("laps", []):  # stock bars lapped: their ends marked
            ze = z + (lift(e, z) if bottom else 0.0)
            v.line(bar_key(phi), (e, ze - 0.6 * s), (e, ze + 0.6 * s))

        def height(x: float, z: float = z, bottom: bool = bottom) -> float:
            return z + (lift(x, z) if bottom else 0.0)

        (bottom_notes if bottom else top_notes).append(
            _note(r["words"], along(r["xa"], r["xb"]), r["prefer"], height)
        )
    for r in dots:
        z, bottom = r["z"], r["bottom"]
        for x in r["xs"]:
            v.bar(r["phi"], (x, z + (lift(x, z) if bottom else 0.0)))

        def height(x: float, z: float = z, bottom: bool = bottom) -> float:
            return z + (lift(x, z) if bottom else 0.0)

        (bottom_notes if bottom else top_notes).append(_note(r["words"], r["xs"], r["prefer"], height))
    for px, *_ in jams:
        bottom_notes.append(
            _note(["CONGESTED: BOTTOM BARS NOT", "CRANKED OVER THE PILE HEAD"], [px], px, into)
        )
    # The shear links of the strip, straight between the outer bars, past the pile heads.
    zt = max(top_mesh, default=h - 50.0)
    zb = min((z for z, _ in bottom_mesh), default=50.0)
    links = []
    for lz in d.get("links") or []:
        if not (lz["y_m"][0] * 1000 - 1 <= yc <= lz["y_m"][1] * 1000 + 1) or not lz.get("diameter_mm"):
            continue
        sx = lz.get("sx_mm") or 0.0
        a0, a1 = (x * 1000 for x in lz["x_m"])
        xa, xb = max(-a1, sx0), min(-a0, sx1)
        if sx <= 0 or xb <= xa:
            continue
        for x in _grid(xa, xb, sx, xa + sx / 2):
            if not any(abs(x - px) < half + 50 for px, half in heads):
                v.line(bar_key(lz["diameter_mm"]), (x, zb + lift(x, zb)), (x, zt))
        links.append((xa, xb, lz))
    # Bars in X and in Y direction of one face whose depths overlap as the calculation gives them (its
    # directions' layers are stacked each on its own): they cannot both be built so, a CHECK each face.
    clash: dict[tuple[bool, float, float, float, float], list[float]] = {}
    for r in runs:
        for t in dots:
            o = min(r["z"] + r["phi"] / 2, t["z"] + t["phi"] / 2) - max(
                r["z"] - r["phi"] / 2, t["z"] - t["phi"] / 2
            )
            xs = [x for x in t["xs"] if max(r["xa"], sx0) < x < min(r["xb"], sx1)]
            if r["bottom"] == t["bottom"] and o > 1.0 and xs:
                clash.setdefault((r["bottom"], r["z"], r["phi"], t["z"], t["phi"]), []).extend(xs)
    check_notes: dict[bool, list[dict[str, Any]]] = {True: [], False: []}
    for (bottom, *_, zd, _phid), xs in clash.items():
        if check_notes[bottom]:
            continue
        flat = [x for x in xs if not (bottom and lift(x, zd) > 0)] or xs
        xm = flat[len(flat) // 2]
        check_notes[bottom].append(
            _note(
                ["CHECK: BARS IN X AND Y DIRECTION", "AT OVERLAPPING DEPTHS (SEE NOTE)"],
                [xm],
                xm,
                zd + (lift(xm, zd) if bottom else 0.0),
            )
        )
    # The words: the top bars' above, the bottom bars' below, the links' spread under them, the beams' notes.
    top_y = max([h] + [e[4] for e in ends.values()]) + 4 * s
    _callouts(v, top_notes, top_y, True)
    far = _callouts(v, bottom_notes, box(v.items)[1] - 3 * s, False)
    yl = far - 4 * s
    used: list[tuple[int, float, float]] = []
    for xa, xb, lz in links:
        sx, sy = lz.get("sx_mm") or 0.0, lz.get("sy_mm") or 0.0
        w1 = f"ø{_mm(lz['diameter_mm'])} @{_mm(sx)}" + (f" @{_mm(sy)}" if sy and abs(sy - sx) > 0.5 else "")
        w2 = f"DISTRIBUTION = {_mm(xb - xa)}mm"
        tw = CHAR * hn * max(len(w1), len(w2))
        xm = (xa + xb) / 2
        k = 0
        while any(kk == k and a < xm + tw / 2 + hn and xm - tw / 2 - hn < b for kk, a, b in used):
            k += 1
        used.append((k, xm - tw / 2, xm + tw / 2))
        y = yl - k * 4.2 * hn
        v.line("dims", (xa, y), (xb, y))
        t = 0.6 * s
        for x in (xa, xb):
            v.line("dims", (x - t, y - t), (x + t, y + t))
        v.text((xm - CHAR / 2 * hn * len(w1), y + 0.5 * s), w1, NOTE)
        v.text((xm - CHAR / 2 * hn * len(w2), y - 0.5 * s - hn), w2, NOTE)
    beam_notes = []
    for kind, (_, c, w, ys, _) in ends.items():
        # The leader to the beam's soffit, clear of the piles under it, near its outer face.
        outer = -(c + w / 2) if kind == "front" else -(c - w / 2)
        xs = [
            x
            for x in (-c + (i / 10 - 0.5) * 0.8 * w for i in range(11))
            if not any(abs(x - px) < half + hn for px, half in cut)
        ] or [-c]
        beam_notes.append(
            _note(
                [f"FOR {kind.upper()} BEAM DETAILS", "SEE THE BEAMS SHEETS"],
                xs,
                outer,
                ys,
                1 if kind == "front" else -1,
            )
        )
    _callouts(v, beam_notes, box(v.items)[1] - 3 * s, False)
    if check_notes[True]:
        _callouts(v, check_notes[True], box(v.items)[1] - 3 * s, False, 1.0)
    corner_notes = [
        _note(
            [f"CORNER: {mitred[kind].upper()} PAST THIS LINE"],
            [sx],
            sx,
            h + 4 * s,
            1 if kind == "front" else -1,
        )
        for kind, sx in (("front", sx0), ("rear", sx1))
        if kind in mitred
    ]
    if check_notes[False] or corner_notes:
        _callouts(v, check_notes[False] + corner_notes, box(v.items)[3] + 3 * s, True, 1.0)
    v.caption += [
        f"Cut in X direction {where}; front beam (sea side) on the left, rear beam on the right",
        f"{_mm(h)} slab, soffit {_f(lv[0])}, top {_f(lv[1])}; additional bars at their layers with "
        f"their lengths (L = zone + 2 x {st.lap_factor:g}ø, up to 100 mm, as the plans)",
    ]
    if any(lz for lz in lifts):
        v.caption.append(
            f"Bottom bars that would meet a pile head ({_mm(into)} into the slab, {_mm(CLEAR_OVER_PILE)} "
            f"clear) cranked 1:{CRANK_SLOPE:g} over it, keeping their clear spacing; the layers that clear "
            "it stay"
        )
    for px, n, top, into_what in jams:
        v.caption.append(
            f"CONGESTION at the pile head at X {-px / 1000:+.2f} m: its {n} lowest bottom layers, cranked "
            f"clear of it, would reach {_mm(top)} above the soffit, into {into_what}; drawn uncranked, to be "
            "rearranged"
        )
    v.caption.append("Shear links drawn straight, no hooks: ø @ spacing in X (@ spacing in Y)")
    v.shows = "shear"  # its links: a note when the shear could not be checked
    for kind, beyond in mitred.items():
        x = x_sea if kind == "front" else x_land
        v.caption.append(
            f"At X {x / 1000:+.2f} m the cut meets the line halving the corner's turn (dash-dot): the slab "
            f"goes on into {beyond}; the bars run {st.lap_factor:g}ø past the line"
        )
    if clash:
        v.caption.append(
            "CHECK: bars in X and in Y direction at overlapping depths (above the soffit, as the calculation "
            "gives their layers), which cannot both be built so:"
        )
    for (bottom, z, phi, zd, phid), _ in sorted(
        clash.items(), key=lambda kv: (not kv[0][0], kv[0][1], kv[0][3])
    ):
        o = min(z + phi / 2, zd + phid / 2) - max(z - phi / 2, zd - phid / 2)
        v.caption.append(
            f"{'bottom' if bottom else 'top'}: in X direction ø{_mm(phi)} at {_mm(z)} and in Y direction "
            f"ø{_mm(phid)} at {_mm(zd)}, {_mm(o)} mm overlap: the design's layer depths to be checked"
        )
    return v


def _slab_cuts(
    d: dict[str, Any],
    piles: list[dict[str, Any]],
    beams: list[dict[str, Any]],
    st: DrawingSettings,
) -> list[View]:
    """The long sections of SC-201, cut in X direction from the front beam to the rear beam: "SLAB
    REINFORCEMENT AT PILES STRIP" on the line of the slab's own piles (``_slab_heads``: not a beam's, nor
    the next part's) nearest the middle of the slab, in a column strip where the slab has them, and "SLAB
    REINFORCEMENT BETWEEN PILES STRIPS" through the middle of the field strip next to it (midway to the
    next line without strips); one section in the middle if no piles are built into the slab. The words
    say a strip only where the cut is in one."""
    bx = d.get("box_m") or {}
    if not d.get("thickness_mm") or not bx.get("X") or not bx.get("Y"):
        return []
    Y0, Y1 = (y * 1000 for y in bx["Y"])
    X0, X1 = (x * 1000 for x in bx["X"])
    planes = _mitre(d)

    def meets(y: float) -> bool:
        """The cut at Y = y runs through the slab (on a corner part's own side)."""
        return Y0 - 1 <= y <= Y1 + 1 and (not planes or clip_segment((X0, y), (X1, y), planes) is not None)

    lines = sorted({round(q["y"] * 1000) for _, q in _slab_heads(d, piles, beams) if meets(q["y"] * 1000)})
    outline = _slab_outline(d)
    mid = (min(p[1] for p in outline) + max(p[1] for p in outline)) / 2
    if not lines:
        return [
            _long_section(
                d, piles, beams, st, mid, "slab reinforcement in X direction", f"at Y {mid / 1000:+.2f} m"
            )
        ]
    bands = _strip_bands(d)

    def within(y: float, kind: str) -> bool:
        return any(a - 1 <= y <= b + 1 for a, b in bands[kind])

    at = min([y for y in lines if within(y, "column")] or lines, key=lambda y: abs(y - mid))
    out = [
        _long_section(
            d,
            piles,
            beams,
            st,
            at,
            "slab reinforcement at piles strip",
            ("through the column strip " if within(at, "column") else "")
            + f"on the pile line Y {at / 1000:+.2f} m",
        )
    ]
    yc = None
    field = [(a + b) / 2 for a, b in bands["field"] if meets((a + b) / 2)]
    if field:  # the middle of the field strip next to the cut at piles (the nearer the slab's middle)
        yc = min(field, key=lambda y: (abs(y - at), abs(y - mid)))
    else:
        i = lines.index(at)
        near = [lines[j] for j in (i - 1, i + 1) if 0 <= j < len(lines)]
        if near:
            other = min(near, key=lambda y: abs((y + at) / 2 - mid))
            yc = (at + other) / 2
    if yc is not None:
        below = [y for y in lines if y < yc - 1]
        above = [y for y in lines if y > yc + 1]
        if below and above:
            between = f", between the pile lines Y {max(below) / 1000:+.2f} and {min(above) / 1000:+.2f} m"
        elif below or above:
            between = f", beside the pile line Y {(max(below) if below else min(above)) / 1000:+.2f} m"
        else:
            between = ""
        v = _long_section(
            d,
            piles,
            beams,
            st,
            yc,
            "slab reinforcement between piles strips",
            ("through the field strip " if within(yc, "field") else "") + f"at Y {yc / 1000:+.2f} m{between}",
        )
        v.stack = True
        out.append(v)
    return out


def _slab_pile_section(
    d: dict[str, Any],
    piles: list[dict[str, Any]],
    st: DrawingSettings,
    beams: list[dict[str, Any]] | None = None,
) -> list[View]:
    """The office's typical connection between the slab and the piles: a section across X through the head
    of the largest pile built into the slab (``_slab_heads``; of those with a connection to it, the
    largest), x from the pile's axis, y up from the soffit: bottom bars cranked over the pile head where it
    sits above them, top bars, bars in Y direction cut as dots, the slab's shear links as lines, the
    pile's top bars into the slab and its spiral. A pile with no connection to the slab in the bar file
    is drawn without its bars, and said so."""
    h = d.get("thickness_mm") or 0
    hosted = _slab_heads(d, piles, beams or [])
    under: list[dict[str, Any]] = []
    for p, _ in hosted:
        if not any(p is u for u in under):
            under.append(p)
    if not h or not under:
        return []

    def joined(p: dict[str, Any]) -> bool:
        return any(
            ((q or {}).get("connection") or {}).get("host") == d["element"] and q["connection"].get("rows")
            for pp, q in hosted
            if pp is p
        )

    pile = max([p for p in under if joined(p)] or under, key=lambda p: p["diameter_mm"])
    D = pile["diameter_mm"]
    into = st.pile_into_slab
    half = D / 2 + 1500
    v = View(
        f"{d['element']} - section at {pile['element']}",
        f"{d['element']}: typical connection between slab and piles",
        25,
        d["element"],
        (0.0, 0.0),
        "the pile's axis at the slab soffit",
    )
    s = v.scale
    v.line("concrete", (-half, 0), (half, 0))
    v.line("concrete", (-half, h), (half, h))
    for x in (-half, half):  # the slab broken off each side
        ym = h / 2
        v.line("concrete", (x, 0), (x, ym - 0.12 * h))
        v.line("concrete", (x, ym - 0.12 * h), (x + 0.15 * h, ym - 0.04 * h))
        v.line("concrete", (x + 0.15 * h, ym - 0.04 * h), (x - 0.15 * h, ym + 0.04 * h))
        v.line("concrete", (x - 0.15 * h, ym + 0.04 * h), (x, ym + 0.12 * h))
        v.line("concrete", (x, ym + 0.12 * h), (x, h))
    v.line("concrete", (-D / 2, -1200), (-D / 2, into))
    v.line("concrete", (D / 2, -1200), (D / 2, into))
    v.line("concrete", (-D / 2, into), (D / 2, into))
    _break(v, -D / 2, D / 2, -1200)
    v.dim((-D / 2, -1200), (D / 2, -1200), -6 * s, f"ø{_mm(D)}")
    v.dim((-half, h), (-half, 0), -6 * s)
    if into > 0:
        v.dim((D / 2, 0), (D / 2, into), -3 * s)

    def face(name: str) -> list[tuple[str, dict[str, Any], float]]:
        out = []
        for f in d["faces"]:
            if f["face"] != name:
                continue
            for lay in f["mesh"]["layers"]:
                z = lay.get("above_soffit_mm")
                if z is not None:
                    out.append((f["bars_along"], lay, z))
        return out

    bottom, top = face("bottom"), face("top")
    lowest = min(
        (z - max(b["diameter_mm"] for b in lay["bars"]) / 2 for _, lay, z in bottom),
        default=None,
    )
    shift = max(0.0, into + CLEAR_OVER_PILE - lowest) if lowest is not None else 0.0
    x_crank = D / 2 + 50  # the bars are up over the pile and 50 mm past its face
    run = CRANK_SLOPE * shift  # the crank at 1:6

    def raised(x: float) -> float:
        """How much a bottom bar is lifted at x: all of it over the pile, sloping down along the crank."""
        if run <= 0:
            return 0.0
        return shift * min(1.0, max(0.0, (x_crank + run - abs(x)) / run))

    for rows, lift in ((bottom, shift), (top, 0.0)):
        for along, lay, z in rows:
            for b in lay["bars"]:
                phi = b["diameter_mm"]
                if along == "X":  # along the cut: a line, cranked over the pile
                    if lift > 0:
                        k = bar_key(phi)
                        pts = [
                            (-half + 50, z),
                            (-x_crank - run, z),
                            (-x_crank, z + lift),
                            (x_crank, z + lift),
                            (x_crank + run, z),
                            (half - 50, z),
                        ]
                        for a, c in zip(pts[:-1], pts[1:], strict=True):
                            v.line(k, a, c)
                    else:
                        v.line(bar_key(phi), (-half + 50, z), (half - 50, z))
                else:  # across the cut: dots at their spacing
                    sp = b["spacing_mm"] or 150.0
                    for c in _grid(-half + 50, half - 50, sp, sp / 2):
                        v.bar(phi, (c, z + (raised(c) if lift > 0 else 0.0)))
    # The pile's top bars into the slab (the outer ring as seen, L legs turned outwards) and its spiral.
    conn = next(
        (
            q["connection"]
            for pp, q in hosted
            if pp is pile and (q or {}).get("connection") and q["connection"].get("host") == d["element"]
        ),
        None,
    )
    runs = pile.get("runs") or []
    rows = runs[0]["rows"] if runs else []
    bars_shown = bool(conn and rows and conn.get("host_soffit_m") is not None and conn.get("rows"))
    if conn and rows and conn.get("host_soffit_m") is not None and conn.get("rows"):
        row, c = rows[0], conn["rows"][0]
        y_top = (c["bar_top_m"] - conn["host_soffit_m"]) * 1000
        n = row["count"]
        xs = sorted(
            {
                round(row["radius_mm"] * math.cos(math.radians(row["first_bar_angle_deg"] + 360.0 * i / n)))
                for i in range(n)
            }
        )
        leg = (c.get("leg_m") or 0.0) * 1000
        k = bar_key(row["diameter_mm"])
        for x in xs:
            v.line(k, (x, -1200 + 50), (x, y_top))
        if leg:
            for x in (xs[0], xs[-1]):
                v.line(k, (x, y_top), (x + math.copysign(leg, x), y_top))
        link, cover = pile.get("link_diameter_mm") or 0, pile.get("cover_mm") or 75.0
        z = _links_in(pile, None, None)
        pitch = z["spacing_mm"] if z else 0
        r = D / 2 - cover - link / 2
        if link and pitch:
            y = -50.0
            while y - pitch >= -1200:
                v.line(bar_key(link), (-r, y), (r, y - pitch / 2))
                v.line(bar_key(link), (r, y - pitch / 2), (-r, y - pitch))
                y -= pitch
    # The shear links where this pile's heads are (the zone holding most of them; the heavier if even).
    links = [z for z in d.get("links") or [] if z.get("diameter_mm") and z.get("sx_mm")]
    heads = [(q["x"], q["y"]) for pp, q in hosted if pp is pile]

    def holds(z: dict[str, Any]) -> int:
        return sum(
            1 for x, y in heads if min(z["x_m"]) <= x <= max(z["x_m"]) and min(z["y_m"]) <= y <= max(z["y_m"])
        )

    lk = max(
        links,
        key=lambda z: (holds(z), z["diameter_mm"] ** 2 / z["sx_mm"] / (z.get("sy_mm") or z["sx_mm"])),
        default=None,
    )
    link_note = []
    if lk and bottom and top:
        z0 = min(z for _, _, z in bottom)
        z1 = max(z for _, _, z in top)
        phi, sx, sy = lk["diameter_mm"], lk["sx_mm"], lk.get("sy_mm") or lk["sx_mm"]
        xs = []
        for sgn in (-1, 1):
            k = 1
            while x_crank + run + (k - 0.5) * sx < half - 100 and k <= 6:
                xs.append(sgn * (x_crank + run + (k - 0.5) * sx))  # past the crank, round the bottom bars
                k += 1
                v.line(bar_key(phi), (xs[-1], z0), (xs[-1], z1))  # straight, no hooks drawn
        words = f"SHEAR LINKS ø{_mm(phi)} @{_mm(sx)}" + (f" x {_mm(sy)}" if abs(sy - sx) > 0.5 else "")
        right = sorted(x for x in xs if x > 0)
        if right:
            link_note = [_note([words], right[-1:], right[-1], (z0 + z1) / 2)]
        v.caption.append(
            f"Shear links ø{_mm(phi)} @ {_mm(sx)} (X) x {_mm(sy)} (Y), the zone at {pile['element']}'s "
            "heads, drawn as straight lines round the pile head"
        )
    # The office's notes.
    if top:
        zt = max(z for _, _, z in top)
        notes = [_note(["SLAB TOP REINFORCEMENT"], [0.25 * D], 0.25 * D, zt)] + link_note
        _callouts(v, notes, h + 4 * s, True)
    if bottom:
        zb = min(z for _, _, z in bottom)
        x = x_crank + run + 0.4 * (half - x_crank - run)
        notes = [_note(["SLAB BOTTOM REINFORCEMENT"], [x], x, zb)]
        if shift > 0:
            xc = -x_crank - run / 2
            notes.append(_note([f"SLOPE 1:{CRANK_SLOPE:g} MAX"], [xc], xc, zb + shift / 2, -1))
        _callouts(v, notes, -4 * s, False)
    if not bars_shown:  # no pile of this slab has its connection in the bar file: no bars made up
        _callouts(
            v,
            [
                _note(
                    ["CHECK: NO CONNECTION OF THE PILES TO", "THIS SLAB: PILE BARS NOT SHOWN"],
                    [D / 4],
                    D / 4,
                    -600.0,
                )
            ],
            box(v.items)[1] - 3 * s,
            False,
            1.0,
        )
        v.caption.append(
            f"CHECK: no pile under {d['element']} has its connection to it in the results (the Clashes "
            f"check finds the slab or beam over each head): {pile['element']}'s bars into the slab not shown"
        )
    if shift > 0:
        v.caption.append(
            f"Pile head {_mm(into)} into the slab: bottom bars cranked up {_mm(shift)} over it "
            f"({_mm(CLEAR_OVER_PILE)} clear), cranks at 1:{CRANK_SLOPE:g} from 50 mm past the pile face"
        )
    else:
        v.caption.append(f"Pile head {_mm(into)} into the slab: the bottom bars clear it, not cranked")
    v.caption.append(f"{_mm(h)} slab, basic mesh only (additional bars: see the plans and long sections)")
    return [v]


# --- approach slab and ledge -------------------------------------------------------------------------


def _bar_of(text: str | None) -> tuple[int, float] | None:
    m = re.search(r"Ø(\d+) @ ([\d.]+)", text or "")
    return (int(m.group(1)), float(m.group(2))) if m else None


def _approach_views(a: dict[str, Any]) -> list[View]:
    """A section along the approach slab through the rear beam's ledge: slab and ledge outlines, the
    joint and bearing strip, main bars as lines, distribution bars cut, the ledge's U tie and hangers."""
    led = a.get("ledge") or {}
    v = View(
        f"{a['element']} - section",
        f"{a['element']}: section on the ledge",
        25,
        a["element"],
        (0.0, 0.0),
        "the top of the rear beam at its face",
    )
    h, L = a["thickness_mm"], a["length_m"] * 1000
    joint = a.get("joint_mm") or 0
    P, D = led.get("projection_mm") or 0, led.get("depth_mm") or 0
    drop = led.get("top_below_beam_top_mm") or h
    beam = 800  # mm of the rear beam drawn
    # Rear beam face at x = 0; beam top at y = 0; the slab's top is level with it.
    v.line("concrete", (-beam, 0), (0, 0))
    v.line("concrete", (0, 0), (0, -drop))
    v.rect("concrete", (0, -drop - D), (P, -drop))
    v.line("concrete", (-beam, -drop - D - 400), (0, -drop - D - 400))
    v.line("concrete", (0, -drop - D), (0, -drop - D - 400))
    bt = led.get("bearing_thickness_mm") or 0
    bw = led.get("bearing_width_mm") or 0
    bx = P - (led.get("edge_distance_mm") or 0) - bw
    v.rect("zones", (bx, -drop), (bx + bw, -drop + bt))
    slab_bottom = -drop + bt
    x0 = joint
    v.rect("concrete", (x0, slab_bottom), (x0 + L, slab_bottom + h))
    # The dimensions, and the words clear to the right of them (past the dimension lines and figures).
    v.dim((x0 + L, slab_bottom + h), (x0 + L, slab_bottom), 6 * v.scale)
    x_words = box(v.items[-1:])[2] + 2 * v.scale
    x_ledge = P + 100
    if P and D:
        v.dim((0, -drop - D), (P, -drop - D), -3 * v.scale)
        v.dim((P, -drop), (P, -drop - D), 3 * v.scale)
        x_ledge = box(v.items[-1:])[2] + 2 * v.scale

    def up(words: str) -> str:  # in capitals as the other views, bars as the office writes them ("ø12 @150")
        return re.sub(r"Ø(\d+) @ ([\d.]+)", r"Ø\1 @\2", words).upper().replace("Ø", "ø")

    # Main bars along the slab.
    for face, y, cover in (
        ("bottom", slab_bottom, a.get("cover_bottom_mm") or 75),
        ("top", slab_bottom + h, -(a.get("cover_top_mm") or 50)),
    ):
        bar = _bar_of((a.get(face) or {}).get("bars"))
        if not bar:
            continue
        yb = y + cover + (bar[0] / 2 if face == "bottom" else -bar[0] / 2)
        v.line(bar_key(bar[0]), (x0 + 50, yb), (x0 + L - 50, yb))
        dist = _bar_of((a.get("distribution") or {}).get(face))
        if dist:
            yd = yb + (1 if face == "bottom" else -1) * (bar[0] + dist[0]) / 2
            for xk in _grid(x0 + 50, x0 + L - 50, dist[1], dist[1] / 2):
                v.bar(dist[0], (xk, yd))
        v.text(
            (x_words, yb - 40),
            f"{face.upper()} ø{bar[0]} @{bar[1]:.0f} IN X DIRECTION"
            + (f", ø{dist[0]} @{dist[1]:.0f} IN Y DIRECTION" if dist else ""),
        )
    # Ledge tie: a U-bar from the beam, round the tip, back into the beam.
    tie = _bar_of(led.get("tie"))
    c = led.get("cover_mm") or 50
    if tie:
        k = bar_key(tie[0])
        yt, yl = -drop - c - tie[0] / 2, -drop - D + c + tie[0] / 2
        anchor = 45 * tie[0]
        v.line(k, (-anchor, yt), (P - c, yt))
        v.line(k, (P - c, yt), (P - c, yl))
        v.line(k, (P - c, yl), (-anchor / 2, yl))
        v.text((x_ledge, -drop - D / 2), up(f"Ledge tie U-bars {led['tie']}, 45Ø into the beam"))
    links = led.get("links")
    if links:
        v.text((x_ledge, -drop - D / 2 - 6 * v.scale), up(f"Ledge links: {links}"))
    hang = _bar_of(led.get("hanger"))
    if hang:
        kh = bar_key(hang[0])
        xh = -(led.get("cover_mm") or 50) - hang[0] / 2 - 60
        v.line(kh, (xh, -60), (xh, -drop - D - 300))
        v.text((-beam, -drop - D - 400 - 12 * v.scale), up(f"Hanger bars in the rear beam: {led['hanger']}"))
    v.caption.append(
        f"Slab {_mm(h)} thick, {a['length_m']:g} m to the slab on grade; "
        "bars in X direction lie in this section, in Y direction parallel to the rear beam; "
        f"joint {_mm(joint)} at the rear beam; "
        f"ledge {_mm(P)} x {_mm(D)}"
        + (
            f"; shear links {a['links']:.0f} mm²/m² over {a.get('links_zone_m') or 0:g} m"
            if a.get("links")
            else ""
        ),
    )
    return [v]


# --- diaphragm walls ---------------------------------------------------------------------------------

LAYER_CLEAR_MM = 32.0  # clear gap between two layers of vertical bars (the slabs' minimum clear spacing)


def _dwall_zone_view(w: dict[str, Any], i: int, z: dict[str, Any], st: DrawingSettings) -> View:
    """A plan section through one panel's cage in one zone: the front (sea) face at the bottom, the
    horizontal bars outermost, the vertical bars inside them layer by layer, the links across."""
    W, T, c = w["panel_width_mm"], w["thickness_mm"], w["cover_mm"] or 75.0
    end = w.get("end_clear_mm") or 100.0
    v = View(
        f"{w['element']} - zone {i + 1} plan",
        f"{w['element']}: zone {i + 1} plan section",
        25,
        w["element"],
        (0.0, -T / 2),
        "the front (sea) face at the middle of the panel",
    )
    v.rect("concrete", (-W / 2, -T / 2), (W / 2, T / 2))
    sc = v.scale
    for face, sgn in (("front", -1.0), ("back", 1.0)):
        hz = z["horizontal"][face]
        phi_h = hz["diameter_mm"] or 0.0
        y_h = sgn * (T / 2 - c - phi_h / 2)
        if phi_h:
            v.line(bar_key(phi_h), (-W / 2 + c, y_h), (W / 2 - c, y_h))
        f = z[face]
        phi = f["diameter_mm"]
        layers = max(int(f.get("layers") or 1), 1)
        n = max(int((f.get("per_cage") or 2) / layers), 2)
        xs = [-W / 2 + end + k * (W - 2 * end) / (n - 1) for k in range(n)]
        gap = phi + max(phi, LAYER_CLEAR_MM)
        for k in range(layers):
            y = sgn * (T / 2 - c - phi_h - phi / 2 - k * gap)
            for x in xs:
                v.bar(phi, (x, y))
        tip = (xs[-1], sgn * (T / 2 - c - phi_h - phi / 2))
        words = f"{f.get('per_cage')}ø{_mm(phi)} ({f['bars']}) {face.upper()} FACE"
        v.leader(tip, (W / 2 + 6 * sc, tip[1] + sgn * 6 * sc), words, 1.0)
        v.leader(
            (-W / 2 + c + 2 * sc, y_h),
            (
                -W / 2 - 10 * sc - 0.8 * TEXT_MM * sc * len(hz["bars"] + " HORIZONTAL"),
                y_h + sgn * 6 * sc,
            ),
            f"{hz['bars']} HORIZONTAL",
            1.0,
        )
    lk = z.get("links")
    if lk:
        phi_l = lk["diameter_mm"]
        e = c + phi_l / 2
        legs = max(int(round((W - 2 * end) / lk["leg_spacing_mm"])) + 1, 2)
        for k in range(legs):
            x = -W / 2 + end + k * (W - 2 * end) / (legs - 1)
            v.line(bar_key(phi_l), (x, -T / 2 + e), (x, T / 2 - e))
        v.caption.append(f"Links {lk['label']} (shear), hooked round the vertical bars of both faces")
    v.text((-W / 2, -T / 2 - 9 * sc), "SEA (FRONT) FACE", 1.0)
    v.text((-W / 2, T / 2 + 3 * sc), "SOIL (BACK) FACE", 1.0)
    v.dim((-W / 2, -T / 2), (W / 2, -T / 2), -14 * sc)
    v.dim((-W / 2, T / 2), (-W / 2, -T / 2), -6 * sc)
    v.caption.append(
        f"Zone {i + 1}, {_f(z['top_m'])} to {_f(z['bottom_m'])} m: panel {_mm(W)} x {_mm(T)}, "
        f"cover {_mm(c)} to the horizontal bars"
    )
    v.caption.append(
        f"Vertical bars from {_mm(end)} of each end of the cage; front face in tension under "
        f"{w.get('front_face') or 'positive'} M_11"
    )
    return v


def _dwall_section_view(w: dict[str, Any], st: DrawingSettings) -> View:
    """A section down the wall (thickness across, level up, 1:100): the vertical bars of both faces zone
    by zone with their laps, the zone limits and levels, each zone's bars named at the side."""
    T, c = w["thickness_mm"], w["cover_mm"] or 75.0
    top, toe = w["top_level_m"], w["toe_level_m"]
    v = View(
        f"{w['element']} - section",
        f"{w['element']}: wall section",
        100,
        w["element"],
        (0.0, 0.0),
        "the wall's top level on its sea face",
    )
    sc = v.scale

    def y(level: float) -> float:
        return (level - top) * 1000

    v.rect("concrete", (0.0, y(toe)), (T, y(top)))
    zones = w["zones"]
    for i, z in enumerate(zones):
        y0, y1 = y(z["bottom_m"]), y(z["top_m"])
        for face in ("front", "back"):
            f = z[face]
            phi = f["diameter_mm"]
            phi_h = z["horizontal"][face]["diameter_mm"] or 0.0
            x = (c + phi_h + phi / 2) if face == "front" else (T - c - phi_h - phi / 2)
            lap = 45 * phi if i + 1 < len(zones) else 0.0  # lapped with the zone below
            top_bar = y1 - c if i == 0 else y1
            v.line(bar_key(phi), (x, max(y0 - lap, y(toe) + c)), (x, top_bar))
        if i:
            v.line("zones", (-6 * sc, y1), (T + 6 * sc, y1))
        v.text((-6 * sc - 0.8 * TEXT_MM * sc * 8, y1 - 3.5 * sc), f"{z['top_m']:+.2f}", 1.0)
        lk = z.get("links")
        words = (
            f"ZONE {i + 1}: FRONT {z['front']['bars']}, BACK {z['back']['bars']}, "
            f"HOR. {z['horizontal']['front']['bars']} / {z['horizontal']['back']['bars']}"
            + (f", LINKS {lk['label']}" if lk else "")
        )
        v.text((T + 8 * sc, (y0 + y1) / 2), words, 1.0)
    v.text((-6 * sc - 0.8 * TEXT_MM * sc * 8, y(toe) - 3.5 * sc), f"{toe:+.2f}", 1.0)
    v.text((-2 * sc, y(toe) - 9 * sc), "SEA", 1.0)
    v.text((T - 2 * sc, y(toe) - 9 * sc), "SOIL", 1.0)
    v.dim((0.0, y(toe)), (T, y(toe)), -14 * sc)
    v.caption.append(
        f"{w.get('count') or ''} panels {_mm(w['panel_width_mm'])} x {_mm(T)}, top {_f(top)} m, "
        f"toe {_f(toe)} m; vertical bars lap 45ø into the zone below"
    )
    line = w.get("line_m")
    if line:
        v.caption.append(
            f"Line from ({line[0][0]:.2f}, {line[0][1]:.2f}) to "
            f"({line[1][0]:.2f}, {line[1][1]:.2f}) m (Plaxis)"
        )
    by = w.get("raised_m") or 0.0  # its top drawn this much higher than the model (``raised_note``)
    if by > 0:
        _over(v, [_raised_check(by)])
        bars = "the zone 1 bars and links run" if zones and zones[0].get("links") else "the zone 1 bars run"
        v.caption.append(
            f"CHECK: drawn {_mm(by * 1000)} longer at its top than analysed (the structure raised {_f(by)}"
            f" after the analysis): {bars} up to the raised top; the extra length of wall above the seabed"
            " is not covered by the design"
        )
    return v


def _dwall_views(w: dict[str, Any], st: DrawingSettings) -> list[View]:
    return [_dwall_section_view(w, st)] + [_dwall_zone_view(w, i, z, st) for i, z in enumerate(w["zones"])]


def layer_names(settings: DrawingSettings, keys: set[str]) -> dict[str, dict[str, Any]]:
    """What each layer key is called in AutoCAD and Revit."""
    by_d = {b.diameter: b for b in settings.bars}
    out: dict[str, dict[str, Any]] = {}
    for k in sorted(keys):
        if k.startswith("bar-"):
            d = int(k[4:])
            b = by_d.get(d)
            office = OFFICE_LINE_STYLE.format(d=d)
            out[k] = {
                "diameter_mm": d,
                "cad_layer": (b.cad_layer if b else "") or office,
                "revit_line_style": (b.revit_line_style if b else "") or office,
                "revit_section_type": (b.revit_section_type if b else "") or settings.cut_bar_family,
                "revit_line_type": b.revit_line_type if b else "",
            }
        elif k == "concrete":
            out[k] = {
                "cad_layer": settings.concrete_cad_layer,
                "revit_line_style": settings.concrete_revit_line_style,
            }
        elif k == "spiral":  # the pile elevations' spiral, fine lines behind the bars (any link size)
            out[k] = {"cad_layer": "SPIRAL", "revit_line_style": "TRITON-SPIRAL"}
        elif k in ("zones", "dims"):
            out[k] = {
                "cad_layer": settings.zones_cad_layer if k == "zones" else settings.text_cad_layer,
                "revit_line_style": settings.zones_revit_line_style,
            }
            if k == "dims":
                out[k]["revit_dimension_type"] = settings.revit_dimension_type
        elif k == "text":
            out[k] = {"cad_layer": settings.text_cad_layer, "revit_text_type": settings.revit_text_type}
        elif k in ("grid", "hidden"):  # chain lines (grid and match lines) and hidden lines, one line each
            name = "TRITON-GRID" if k == "grid" else "TRITON-HIDDEN"
            out[k] = {
                "cad_layer": name,
                "revit_line_style": name,
                "revit_line_pattern": "Center|Centre|Dash dot" if k == "grid" else "Hidden|Dash|Dashed",
            }
    return out


def _layers_of(items: list[dict[str, Any]]) -> set[str]:
    out = set()
    for it in items:
        out.add(it["layer"])
        out |= _layers_of(it.get("fallback") or [])
    return out


def _flagged(views: list[View], e: dict[str, Any] | None, what: str = "") -> list[View]:
    """The views of an element whose design did not pass or lacks bars (``design.export``'s ``passed`` and
    ``failing``), drawn as designed, with a CHECK note over each drawing (wrapped to its width): why in
    full in the first view's caption, the others' notes pointing to it. A check the design could not make
    (``not_checked``: a deck's shear when its section's results hold no piles and its design found none)
    is no failure: its note, in full, goes over the first drawing and over the drawing of what it checks
    (``View.shows``)."""
    import textwrap

    failed = bool(e) and (e.get("passed") is False or bool(e.get("failing")))
    unchecked = [c for c in (e or {}).get("not_checked") or [] if c.get("why")]
    if not views or not (failed or unchecked):
        return views
    u = e.get("utilisation")
    over = f", utilisation {u:.2f}" if isinstance(u, (int, float)) and u > 1 else ""
    state = " ".join(
        f"{what} {'design not passed' if e.get('passed') is False else 'design incomplete'}".split()
    )
    why = "; ".join(str(x).rstrip(". ") for x in e.get("failing") or []) or "see the design report"
    full = f"CHECK: {state}{over}: {why}. Drawn as designed: to be resolved before construction"

    def unframed(v: View) -> None:
        if v._done:  # framed already (a beam elevation, sized to its sheet): framed again with the note
            v.items, v._done = [i for i in v.items if "role" not in i], False

    if failed:  # a note over every drawing
        for v in views:
            unframed(v)
    first = next((v for v in views if v.items), None)
    if first is None:
        return views
    for v in views:
        notes = []
        if failed:
            where = "below" if v is first else f"under {first.heading.replace(': ', ' - ')}"
            notes.append(f"CHECK: {state}{over} - see note {where}".upper())
        notes += [f"CHECK: {c['why']}".upper() for c in unchecked if v is first or v.shows == c.get("check")]
        if notes:
            unframed(v)
        if not notes or not v.items:
            continue
        s = v.scale
        x0, _, x1, y1 = box(v.items)
        width = (x1 - x0) / s  # on paper (mm)
        lines = [ln for n in notes for ln in textwrap.wrap(n, max(24, int(width / (CHAR_W * TEXT_MM))))]
        for i, words in enumerate(lines):
            v.text((x0, y1 + 2 * s + (len(lines) - 1 - i) * 1.4 * TEXT_MM * s), words, 1.0)
        if v is first and failed:
            room = max(width + 10, 0.8 * TEXT_MM * 1.6 * len(v.heading))
            v.caption += textwrap.wrap(full, max(30, int(room / (0.8 * TEXT_MM * 0.9))))
    return views


def drawings(
    project_name: str,
    results: dict[str, Any],
    settings: DrawingSettings,
    section: str = "",
    element: str | Collection[str] | None = None,
    clashes: Any = None,
    piles_in_section: bool | None = None,
    raise_m: float | None = None,
) -> dict[str, Any]:
    """Every drawing of a designed section (or of the elements named), with the names to draw them on.
    ``clashes``: the section's Clashes settings (where the plates sit in the deck and beams);
    ``piles_in_section``: whether the section's results hold piles (``design.export.pile_cages``);
    ``raise_m``: the section's "Drawings raised by" (m): the structure drawn that much higher than the
    model (``design.export.pile_cages``), with the notes saying so; None: at the model's levels."""
    from .furniture_report import bollard_views

    cages = pile_cages(project_name, results, section, clashes, piles_in_section, raise_m)
    return from_cages(cages, settings, element, extra=bollard_views(results))


def from_cages(
    data: dict[str, Any],
    settings: DrawingSettings,
    element: str | Collection[str] | None = None,
    extra: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The drawings of the bars in a Revit bar file (``design.export.pile_cages``); ``element``: only
    these elements (one name or several; empty: all). ``extra``: finished views to add (the bollards).
    A file raised above the model (``raised_m``) says so: its ``raised_m`` is kept for the sheets' note
    (``raised_note``), with ``raised_walls`` when the file has diaphragm walls (their tops raised too)."""
    data = with_marks(without_twins(data))
    views: list[View] = _layout_view(data, settings)
    # A corner part's beams stop at its corner's mitre (the piles on it under both parts' beams).
    planes = corner_planes(
        {_part_order(e): e["frame"] for e in data["beams"] + data["slabs"] if e.get("frame")}
    )
    for p in data["piles"]:
        views += _flagged(_pile_views(p, settings), p)
        # a combi wall's king pile, after its infill's sheet (none for a pile)
        views += _flagged(_combi_views(p), p.get("tube"), "steel tube")
    for w in data.get("diaphragm_walls") or []:
        views += _dwall_views(w, settings)
    for b in data["beams"]:
        # A corner part's beam (and deck) in its own axes, with the piles turned into them.
        local = piles_in(data["piles"], b.get("frame"))
        cut = {**b, "mitres": planes[_part_order(b)]} if b.get("frame") and planes.get(_part_order(b)) else b
        own = _flagged(_beam_elevation_views(cut, local, settings) + _beam_views(b, settings, local), b)
        if b.get("frame"):
            for v in own:
                v.caption.append(_frame_words(b["frame"]))
        views += own
    for d in _part_slabs(data, settings):  # (a corner part's with where it stops; marks numbered on)
        local = piles_in(data["piles"], d.get("frame"))
        slab = _flagged(
            _slab_views(d, local, settings, [b for b in data["beams"] if _part_name(b) == _part_name(d)]), d
        )
        if d.get("frame"):
            for v in slab:
                v.caption.append(_frame_words(d["frame"]))
        slab += [_manhole_view(d, m) for m in d.get("manholes") or []]
        slab += [
            _room_view(
                {
                    "element": d["element"],
                    "width_mm": c["strip_mm"],
                    "depth_mm": c["depth_mm"],
                    "cover_mm": c["cover_mm"],
                },
                c,
            )
            for c in d.get("channels") or []
        ]
        for v in slab:
            v.group = "slab"
        views += slab
    for a in data.get("approach") or []:
        views += _flagged(_approach_views(a), a)
    out = [v.as_dict() for v in views]
    # The bollard sections go after their beam's section.
    for x in extra or []:
        at = max((i for i, v in enumerate(out) if v["element"] == x["element"]), default=len(out) - 1)
        out.insert(at + 1, x)
    if element:
        wanted = {element} if isinstance(element, str) else set(element)
        out = [v for v in out if v["element"] in wanted]
    layout(out)
    keys = set().union(*(_layers_of(v["items"]) for v in out)) if out else set()
    # Raised above the model: for the sheets' note (none: files as before).
    raised = {"raised_m": data["raised_m"]} if data.get("raised_m") else {}
    if raised and data.get("diaphragm_walls"):
        raised["raised_walls"] = True
    return {
        "format": FORMAT,
        "project": data.get("project"),
        "section": data.get("section"),
        "run_at": data.get("run_at"),
        **raised,
        "units": "mm",
        "view_prefix": settings.revit_view_prefix,
        "view_scale": settings.revit_view_scale,
        "bar_param": BAR_PARAM,
        "families": {
            "cut_bar": settings.cut_bar_family,
            "pile_section": settings.pile_section_family,
            "stirrup": settings.stirrup_family,
            "additional_x": settings.additional_bars_x_family,
            "additional_y": settings.additional_bars_y_family,
        },
        "layers": layer_names(settings, keys),
        "views": out,
    }


def safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._ -]+", "_", text).strip() or "drawing"
