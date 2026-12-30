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

import math
import re
from collections.abc import Callable, Collection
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
        self.text((at[0], at[1] - 3.2 * s), f"SCALE: 1 : {scale or s}", 0.7)

    def leader(
        self, tip: tuple[float, float], at: tuple[float, float], words: str, size: float = 0.9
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
        h = TEXT_MM * 0.9 * self.scale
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
        fb.text(at, words, 0.9)
        self.items.append(
            {
                "type": "dim",
                "layer": "dims",
                "a": _pt(a),
                "b": _pt(b),
                "off": round(off, 1),
                "text": words,
                "fallback": fb.items,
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
            self.text((bx + 2 * r, by + r), "BP", 0.8)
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
        n1 = len(self.items)
        lines = [(c, 0.9) for c in self.caption]
        if self.base is not None:
            lines.append(
                (f"BP = base point to copy from: {self.base_text or 'the origin of this drawing'}", 0.8)
            )
        y = y0 - 11 * s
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
    """A cage's section centred at ``c``: the office Round Col family (pile, spiral, up to four rings of
    bars and its own labels), inner hoops and any further rings as items, the labels by leaders."""
    D, cover, link = p["diameter_mm"], p["cover_mm"], p["link_diameter_mm"]
    cx, cy = c
    s = v.scale
    z = _links_in(p, run["top_m"], run["bottom_m"])
    pitch = z["spacing_mm"] if z else None
    rows = run["rows"]
    r_link = D / 2 - cover - link / 2

    def ring(w: View, row: dict[str, Any]) -> None:
        n = row["count"]
        for k in range(n):
            a = math.radians(row["first_bar_angle_deg"] + 360.0 * k / n)
            w.bar(
                row["diameter_mm"], (cx + row["radius_mm"] * math.cos(a), cy + row["radius_mm"] * math.sin(a))
            )

    in_family = rows[:4]
    fb = v.sub()
    fb.circle("concrete", c, D / 2)
    fb.circle(bar_key(link), c, r_link)
    for row in in_family:
        ring(fb, row)
    # The family writes these itself; drawn with lines, leaders say them.
    a = math.radians(135)
    fb.leader(
        (cx + r_link * math.cos(a), cy + r_link * math.sin(a)),
        (cx - D / 2 - 2 * s, cy + D / 2 + 3 * s),
        _spiral_label(link, pitch),
        0.8,
    )
    if rows:
        r0 = rows[0]["radius_mm"]
        a = math.radians(20)
        fb.leader(
            (cx + r0 * math.cos(a), cy + r0 * math.sin(a)),
            (cx + D / 2 + 3 * s, cy + D / 2 * 0.55),
            _ring_label(in_family),
            0.8,
        )
    a = math.radians(25)
    diam = fb.sub()  # the diameter across, drawn as lines under the family's own
    diam.dim(
        (cx - D / 2 * math.cos(a), cy - D / 2 * math.sin(a)),
        (cx + D / 2 * math.cos(a), cy + D / 2 * math.sin(a)),
        0.0,
        f"ø {_mm(D)}",
    )
    fb.items += diam.items[0]["fallback"] if diam.items else []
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
        r = rows[4]["radius_mm"]
        v.leader((cx + r, cy), (cx + D / 2 + 3 * s, cy - D / 4), _ring_label(rows[4:]) + " (INNER)", 0.8)


def _pile_views(p: dict[str, Any], st: DrawingSettings) -> list[View]:
    """One sheet per pile, as the office draws it: the elevation at true levels (the cap, the bars of each
    cage with their laps and lengths, the spiral at its pitch, section marks and levels) and, to its
    right at the level of its mark, the section of each cage."""
    el = p["element"] + (" infill" if p["part"] == "infill" else "")
    EL = el.upper()
    code = re.sub(r"[^A-Z0-9]+", "", EL)[:6] or "P"
    D, cover, link = p["diameter_mm"], p["cover_mm"], p["link_diameter_mm"]
    head, toe = p["head_level_m"], p["toe_level_m"]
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
            }
            for r, c in zip(runs[0]["rows"], conn["rows"], strict=True)
        ]
        runs = [{**runs[0], "rows": top_rows}] + runs[1:]
    else:
        conn = None
    bar_top = max((r["bar_top_m"] for run in runs for r in run["rows"]), default=head)
    tops = [r["top_m"] for r in runs] + [head, bar_top]
    top = max(t for t in tops if t is not None)
    bottom = toe if toe is not None else min(r["bottom_m"] for r in runs)
    y_head = (head if head is not None else top) * 1000
    v = View(
        f"{el} - pile sheet",
        f"{el} - reinforcement details",
        50,
        p["element"],
        (0.0, y_head),
        f"the pile's axis at its head ({_f(head if head is not None else top)})",
    )
    s = v.scale
    # The cap the pile is built into, broken off at the sides.
    soffit = y_head - st.pile_into_slab
    cap_top = max(bar_top * 1000 + 150, soffit + 1500)
    host = "CAPPING BEAM / DECK (SEE ITS SECTION)"
    if conn and conn.get("host_soffit_m") is not None and conn.get("host_top_m") is not None:
        soffit, cap_top = conn["host_soffit_m"] * 1000, conn["host_top_m"] * 1000
        host = f"{conn['host'].upper()} (SEE ITS {'PLAN' if conn.get('host_kind') == 'slab' else 'SECTION'})"
    w = D / 2 + 900
    v.line("concrete", (-w, soffit), (-D / 2, soffit))
    v.line("concrete", (D / 2, soffit), (w, soffit))
    v.line("concrete", (-w, cap_top), (w, cap_top))
    for sx in (-1, 1):  # break lines
        x = sx * w
        ym = (soffit + cap_top) / 2
        v.line("concrete", (x, soffit), (x, ym - 150))
        v.line("concrete", (x, ym - 150), (x + sx * 120, ym - 50))
        v.line("concrete", (x + sx * 120, ym - 50), (x - sx * 120, ym + 50))
        v.line("concrete", (x - sx * 120, ym + 50), (x, ym + 150))
        v.line("concrete", (x, ym + 150), (x, cap_top))
    v.text((-w, cap_top + 1.0 * s), host, 0.7)
    # The pile.
    v.line("concrete", (-D / 2, bottom * 1000), (-D / 2, soffit))
    v.line("concrete", (D / 2, bottom * 1000), (D / 2, soffit))
    v.line("concrete", (-D / 2, bottom * 1000), (D / 2, bottom * 1000))
    # Bars as seen: every bar of a ring projected on the plane of the drawing; alternate cages set in by
    # two bar sizes so the laps show side by side.
    marks_x = D / 2 + 4 * s
    for j, run in enumerate(runs):
        shift = (j % 2) * 2 * max((r["diameter_mm"] for r in run["rows"]), default=0)
        for row in run["rows"]:
            xs = sorted(
                {
                    round(
                        (row["radius_mm"] - shift)
                        * math.cos(math.radians(row["first_bar_angle_deg"] + 360.0 * i / row["count"]))
                    )
                    for i in range(row["count"])
                }
            )
            leg = (row.get("leg_m") or 0.0) * 1000
            rr = row["radius_mm"] - shift
            for x in xs:
                yt = row["bar_top_m"] * 1000
                v.line(bar_key(row["diameter_mm"]), (x, row["bar_bottom_m"] * 1000), (x, yt))
                if leg and rr > 0:  # the L leg turned outwards, as seen: its length x cos of the bar's angle
                    v.line(bar_key(row["diameter_mm"]), (x, yt), (x * (1 + leg / rr), yt))
        # The run of each size of bar, as the office marks it: a line over its length, "26ø32 L= 8000".
        by_d: dict[float, list[dict[str, Any]]] = {}
        for row in run["rows"]:
            by_d.setdefault(row["diameter_mm"], []).append(row)
        for k, (d, rs) in enumerate(sorted(by_d.items(), reverse=True)):
            x = marks_x + ((j % 2) * len(by_d) + k) * 7 * s
            y0, y1 = min(r["bar_bottom_m"] for r in rs) * 1000, max(r["bar_top_m"] for r in rs) * 1000
            v.line(bar_key(d), (x, y0), (x, y1))
            n = sum(r["count"] for r in rs)
            length = max(r["bar_length_m"] for r in rs) * 1000
            v.text((x - 0.4 * s, (y0 + y1) / 2 - 8 * s), f"{n}ø{_mm(d)}", 0.7, 90)
            legs = max((r.get("leg_m") or 0.0) for r in rs) * 1000
            words = f"L= {_mm(length)}" + (f" (L-BAR, LEG {_mm(legs)})" if legs else "")
            v.text((x + 2.2 * s, (y0 + y1) / 2 - 8 * s), words, 0.7, 90)
    # The spiral: a zigzag across the cage at the pitch of each link zone.
    r = D / 2 - cover - link / 2
    lines = 0
    for zn in p.get("link_zones") or []:
        sp, zt, zb = zn.get("spacing_mm"), zn.get("top_m"), zn.get("bottom_m")
        if not sp or zt is None or zb is None or zt <= zb:
            continue
        y, yb = zt * 1000, zb * 1000
        while y - sp / 2 >= yb - 1e-6 and lines < 4000:
            v.line(bar_key(link), (-r, y), (r, y - sp / 2))
            v.line(bar_key(link), (r, y - sp / 2), (-r, y - sp))
            y -= sp
            lines += 2
        v.leader(
            (-r, (zt + zb) / 2 * 1000),
            (-D / 2 - 45 * s, (zt + zb) / 2 * 1000 - 6 * s),
            _spiral_label(link, sp),
            0.7,
        )
    # Levels on the left.
    levels = {head: "PILE HEAD", bottom: "PILE TOE"}
    for j in p.get("construction_joints") or []:
        if j.get("level_m") is not None:
            levels.setdefault(j["level_m"], "CONSTRUCTION JOINT")
    for level, what in levels.items():
        if level is None:
            continue
        y = level * 1000
        x = -w - 3 * s  # clear of the host drawn round the head
        v.line("zones", (x - 14 * s, y), (-D / 2, y))
        v.line("zones", (x, y), (x - 0.8 * s, y + 1.2 * s))
        v.line("zones", (x - 0.8 * s, y + 1.2 * s), (x + 0.8 * s, y + 1.2 * s))
        v.line("zones", (x + 0.8 * s, y + 1.2 * s), (x, y))
        v.text((x - 14 * s, y + 0.5 * s), f"{level:+.2f}", 0.8)
        v.text((x - 14 * s, y - 1.8 * s), what, 0.6)
    for j in p.get("construction_joints") or []:
        if j.get("level_m") is None:
            continue
        y = j["level_m"] * 1000
        v.line("zones", (-D / 2, y), (D / 2, y))
        for x in j["additional"]:
            rr, half = x.get("radius_mm"), x.get("length_m", 0) * 500
            if rr:
                for sx in (-1, 1):
                    v.line(bar_key(x["diameter_mm"]), (sx * rr, y - half), (sx * rr, y + half))
        words = "; ".join(x["label"] for x in j["additional"]) or "no additional bars"
        v.text((-D / 2 - 17 * s, y - 4 * s), f"CONSTRUCTION JOINT {j['level_m']:+.2f}: {words}", 0.6)
    # Sections to the right, each at the level of its mark (moved down where they would meet).
    x_sec = (
        marks_x
        + 2 * max(len({r["diameter_mm"] for r in run["rows"]}) for run in runs) * 7 * s
        + 20 * s
        + D / 2
    )
    x_sec = max(x_sec, D / 2 + 30 * s + D / 2)
    room = D + 22 * s
    last = None
    for j, run in enumerate(runs):
        cut = _letter(j)
        y_mark = min(run["top_m"] * 1000 - 0.25 * (run["top_m"] - run["bottom_m"]) * 1000, soffit - 3 * s)
        y_c = y_mark if last is None else min(y_mark, last - room)
        last = y_c
        # The mark: its name on the left, a line across the pile, a thick end on the right.
        x0 = -D / 2 - 18 * s
        v.line("zones", (x0, y_mark), (marks_x - 1 * s, y_mark))
        v.rect("zones", (marks_x - 1 * s, y_mark - 0.4 * s), (marks_x + 2 * s, y_mark + 0.4 * s))
        v.line("zones", (x0 + 6 * s, y_mark), (x0 + 6 * s, y_mark + 2.5 * s))
        v.line("zones", (x0 + 5.3 * s, y_mark + 1.5 * s), (x0 + 6 * s, y_mark + 2.5 * s))
        v.line("zones", (x0 + 6.7 * s, y_mark + 1.5 * s), (x0 + 6 * s, y_mark + 2.5 * s))
        v.text((x0, y_mark + 0.5 * s), f"{code}-{cut}", 1.0)
        _pile_section(v, p, run, (x_sec, y_c), st)
        v.title((x_sec - D / 2 - 6 * s, y_c - D / 2 - 6 * s), f"{EL} - SECTION {cut}")
        v.text(
            (x_sec - D / 2 - 6 * s, y_c - D / 2 - 11 * s),
            f"{run['label']}; BARS {_f(run['top_m'])} TO {_f(run['bottom_m'])}",
            0.6,
        )
    # Lengths: the pile on the left, each cage on the right of the marks.
    v.dim((-D / 2, y_head), (-D / 2, bottom * 1000), -20 * s)
    v.dim((-D / 2, bottom * 1000), (D / 2, bottom * 1000), -4 * s, f"ø {_mm(D)}")
    v.title((-D / 2 - 18 * s, bottom * 1000 - 10 * s), f"{EL} - ELEVATION")
    n = p.get("count") or 1
    v.caption += [
        f"{n} No. ø{_mm(D)} piles, head {_f(head)}, toe {_f(toe)}, cover {_mm(cover)}",
        "Bars drawn at their levels, laps side by side; sections are at their marks on the elevation",
    ]
    if conn:
        v.caption.append(
            f"Top bars into the {conn['host']}: "
            + ("L bars, legs turned outwards under its top bars" if conn.get("shape") == "L" else "straight")
            + (f" ({groups[0]['count']} of the piles)" if len(groups) > 1 else "")
        )
        for g in groups[1:]:
            ls = ", ".join(
                f"{r['count']}ø{r['diameter_mm']} L={_mm(r['bar_length_m'] * 1000)}" for r in g["rows"]
            )
            v.caption.append(f"{g['count']} piles into the {g['host']} ({g['shape']}): top bars {ls}")
    return [v]


# --- beams -------------------------------------------------------------------------------------------


def _beam_views(b: dict[str, Any], st: DrawingSettings) -> list[View]:
    W, H, cover = b["width_mm"], b["depth_mm"], b["cover_mm"] or 0
    v = View(
        f"{b['element']} - section",
        f"{b['element']}: section",
        20,
        b["element"],
        (0.0, H / 2),
        "the top of the beam on its centre line",
    )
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
    if phi:
        e = cover + phi / 2
        words = f"ø{_mm(phi)} @ {_mm(links.get('spacing_mm') or 0)} ({legs} LEGS)"
        v.leader(
            (-W / 2 + e, -H / 2 + H * 0.3),
            (-W / 2 - 8 * sc - 0.8 * TEXT_MM * 0.8 * sc * len(words), -H / 2 + H * 0.3 - 4 * sc),
            words,
            0.8,
        )
    # Each group of bars named by a leader, as the office labels them: "19ø25".
    groups: dict[str, list[dict[str, Any]]] = {"top": [], "bottom": [], "sides": []}
    if b["bars"]:
        zt, zb = max(x["z_mm"] for x in b["bars"]), min(x["z_mm"] for x in b["bars"])
        for bar in b["bars"]:
            z = bar["z_mm"]
            groups["top" if z > zt - 100 else "bottom" if z < zb + 100 else "sides"].append(bar)
    for g, bars in groups.items():
        if not bars:
            continue
        by: dict[float, int] = {}
        for bar in bars:
            by[bar["diameter_mm"]] = by.get(bar["diameter_mm"], 0) + 1
        words = "+".join(f"{n}ø{_mm(d)}" for d, n in sorted(by.items(), reverse=True))
        if g == "sides":
            words += " (SIDES)"
        tip = max(bars, key=lambda x: (x["y_mm"], x["z_mm"] * (1 if g == "top" else -1)))
        dy = {"top": 5, "bottom": -6, "sides": 2}[g] * sc
        v.leader((tip["y_mm"], tip["z_mm"]), (W / 2 + 6 * sc, tip["z_mm"] + dy), words, 0.8)
    v.dim((-W / 2, -H / 2), (W / 2, -H / 2), -6 * v.scale)
    v.dim((-W / 2, H / 2), (-W / 2, -H / 2), -6 * v.scale)
    v.caption.append(f"{_mm(W)} x {_mm(H)}, {b.get('label') or ''}")
    if phi:
        v.caption.append(
            f"Links Ø{_mm(phi)}, {links.get('legs')} legs @ {_mm(links.get('spacing_mm') or 0)}"
            f" (outer link {_mm(W - 2 * cover)} x {_mm(H - 2 * cover)} outside)"
        )
    tr = [
        f"{face} Ø{t['diameter_mm']} @ {_mm(t['spacing_mm'] or 0)}"
        + (f" in {t['layers']} layers" if t.get("layers", 1) > 1 else "")
        for face, t in (b.get("transverse") or {}).items()
        if t.get("diameter_mm")
    ]
    if tr:
        v.caption.append("Transverse bars: " + ", ".join(tr))
    along = b.get("along") or ""
    v.caption.append(
        f"Along {along} from {_f(b.get('start_m'))} to {_f(b.get('end_m'))} m, top at {_f(b.get('level_m'))}"
    )
    for j in b.get("construction_joints") or []:
        h = j.get("height_above_soffit_mm")
        if h is not None and 0 < h < H:
            v.line("zones", (-W / 2 - 4 * v.scale, -H / 2 + h), (W / 2 + 4 * v.scale, -H / 2 + h))
        for words in [x["label"] for x in j["additional"]] or ["no additional bars"]:
            v.caption.append(f"Construction joint, {j['where']}: {words}")
    return [v] + [_room_view(b, rm) for rm in b.get("rooms") or []]


def _room_view(b: dict[str, Any], rm: dict[str, Any]) -> View:
    """A section through a room cut into the beam: the concrete left, the room and its bars."""
    W, H, cover = b["width_mm"], b["depth_mm"], b["cover_mm"] or 0
    u0, u1, v0, v1 = rm["void_mm"]
    v = View(
        f"{b['element']} - {rm['name']}",
        f"{b['element']}: section through {rm['name']}",
        20,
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
        f"{k} wall Ø{_mm(lk['diameter_mm'])} @ {_mm(lk['spacing_mm'] or 0)}"
        for k, lk in sorted((rm.get("wall_links") or {}).items())
        if lk.get("diameter_mm")
    ]
    if links:
        v.caption.append("Closed links: " + ", ".join(links))
    fl = rm.get("floor_per_metre") or {}
    wl = rm.get("walls_per_metre") or {}
    parts = [
        f"floor {f} Ø{_mm(t['diameter_mm'])} @ {_mm(t['spacing_mm'] or 0)}"
        for f, t in fl.items()
        if t.get("diameter_mm")
    ]
    if wl.get("diameter_mm"):
        parts.append(f"walls Ø{_mm(wl['diameter_mm'])} @ {_mm(wl['spacing_mm'] or 0)} each face")
    if parts:
        v.caption.append("Across: " + ", ".join(parts))
    if rm.get("diagonals"):
        v.caption.append(
            f"Wall top bars {_mm(rm.get('wall_top_bars_past_ends_mm') or 0)} past "
            f"each end; {rm['diagonals']}",
        )
    return v


# --- slabs -------------------------------------------------------------------------------------------

STOCK_MAX_MM = 12000.0  # the longest stock bar: zones of one strip are merged into one bar up to this length
LABEL = 0.7  # the additional bars' labels on the slab plans (x 2.5 mm on paper)
NOTE = 0.8  # leaders and notes on the slab sections
CHAR = 0.9  # a character's width over the text's height, laying out the slab drawings' words (with room)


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


def _clear_spot(
    bb: tuple[float, float, float, float],
    taken: list[tuple[float, float, float, float]],
    region: tuple[float, float, float, float],
    prefer: tuple[float, float],
    step: float,
    gap: float = 0.0,
) -> tuple[float, float] | None:
    """How far to move a thing whose box is ``bb`` so it stays inside ``region``, clear of every box in
    ``taken`` by ``gap``: the move nearest to ``prefer`` on a grid of ``step``. None: no room."""
    nx = int((region[2] - region[0] - (bb[2] - bb[0])) // step) + 1
    ny = int((region[3] - region[1] - (bb[3] - bb[1])) // step) + 1
    if nx <= 0 or ny <= 0:
        return None
    moves = [
        (region[0] - bb[0] + i * step, region[1] - bb[1] + j * step) for i in range(nx) for j in range(ny)
    ]
    moves.sort(key=lambda m: (m[0] - prefer[0]) ** 2 + (m[1] - prefer[1]) ** 2)
    for dx, dy in moves:
        b = (bb[0] + dx, bb[1] + dy, bb[2] + dx, bb[3] + dy)
        if not any(_hit(b, t, gap) for t in taken):
            return dx, dy
    return None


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
    zones: list[dict[str, Any]], along: str, st: DrawingSettings, first: int | None = None
) -> list[dict[str, Any]]:
    """The additional bars of a face, a set per zone, layer and bar (mm: ``span`` along the bars,
    ``across`` them). Within one strip (or zone row) zones that touch end to end with the same bars (layer,
    Ø, spacing) are one set, one longer bar, as long as it stays within the longest stock bar."""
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
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for s in raw:
        key = (round(s["across"][0]), round(s["across"][1]), s["strip"], s["punching"])
        groups.setdefault(key + (s["layer"], s["phi"], s["sp"], s["kind"]), []).append(s)
    out: list[dict[str, Any]] = []
    for g in groups.values():
        g.sort(key=lambda s: s["span"][0])
        cur: dict[str, Any] | None = None
        for s in g:
            if (
                cur
                and abs(s["span"][0] - cur["span"][1]) < 1.0
                and _add_length(s["span"][1] - cur["span"][0], s["phi"], st) <= STOCK_MAX_MM
            ):
                cur["span"][1] = s["span"][1]
                cur["zones"] += 1
            else:
                cur = {**s, "span": list(s["span"]), "zones": 1}
                out.append(cur)
    for s in out:
        s["L"] = _add_length(s["span"][1] - s["span"][0], s["phi"], st)
        s["name"] = layer_name(s["layer"])
        s["suffix"] = "(PUNCHING)" if s["punching"] else (s["name"] if s["layer"] > first else "")
    out.sort(key=lambda s: (s["across"][0], s["span"][0], s["layer"]))
    return out


def _add_words(s: dict[str, Any]) -> tuple[str, str, str]:
    """An additional bar's label as the office writes it: two lines ("ø16 @150", "L = 4000 (ADD.)") and
    the same on one line, the layer named past the first ("ø32 @150 L = 7400 (ADD.) L2")."""
    one = f"ø{_mm(s['phi'])} @{_mm(s['sp'])}"
    two = f"L = {_mm(s['L'])} (ADD.)"
    tail = f" {s['suffix']}" if s["suffix"] else ""
    return one + tail, two, f"{one} {two}{tail}"


def _plan_context(
    v: View,
    box: tuple[float, float, float, float],
    piles: list[dict[str, Any]],
    beams: list[dict[str, Any]],
) -> tuple[list[float], list[float]]:
    """What the office shows under the bars of a slab plan, drawn as every plan (``plan_pt``: the berth
    left to right, the sea at the bottom): the piles with their grid lines (dash-dot in the office; the
    zones layer here) and the beams at the slab's edges, named. Returns the grid lines' X and Y (mm)."""
    X0, Y0, X1, Y1 = box
    m, g = 1500.0, 1000.0  # piles this far past the slab are drawn; grid lines run this far past it
    xs: set[float] = set()
    ys: set[float] = set()
    for p in piles:
        if p.get("part") != "pile":
            continue
        for q in p.get("positions") or []:
            x, y = q["x"] * 1000, q["y"] * 1000
            if X0 - m <= x <= X1 + m and Y0 - m <= y <= Y1 + m:
                v.circle("concrete", plan_pt(x, y), p["diameter_mm"] / 2)
                xs.add(round(x))
                ys.add(round(y))
    for x in sorted(xs):  # a row of piles along the berth: across the sheet
        v.line("zones", plan_pt(x, Y0 - g), plan_pt(x, Y1 + g))
    for y in sorted(ys):  # a line of piles across the quay: up the sheet
        v.line("zones", plan_pt(X0 - g, y), plan_pt(X1 + g, y))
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
        if b.get("along") == "Y" and X0 - m <= c <= X1 + m:
            v.rect("concrete", plan_pt(c - w / 2, s0), plan_pt(c + w / 2, s1))
            h = TEXT_MM * 0.9 * s
            v.text((s0 + 0.2 * (s1 - s0), -c - h / 2), words, 0.9)
        elif b.get("along") == "X" and Y0 - m <= c <= Y1 + m:
            v.rect("concrete", plan_pt(s0, c - w / 2), plan_pt(s1, c + w / 2))
            h = TEXT_MM * 0.9 * s
            v.text((c + h / 2, -s1 + 0.2 * (s1 - s0)), words, 0.9, 90)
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
        tw = CHAR * TEXT_MM * 0.9 * v.scale * len(words)
        v.text((cx - tw / 2, cy - r - (3.0 + 2.8 * i) * v.scale), words, 0.9)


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
    v.text((o[0] + 10 * s, o[1] - 1.0 * s), "Y", 0.9)
    v.text((o[0] + 1.2 * s, o[1] - 10.5 * s), "X (SEA)", 0.9)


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
) -> list[tuple[float, float, float, float]]:
    """The additional bars of a plan, as the office's RFT_ADD family draws them: per set one bar of its
    length through its zone, the strip's width it is spread over (a line with ticks) and its label along
    the bar. Sets whose lengths overlap in a strip sit side by side across it, each in its own share; a
    label too long for its zone runs on along its bar where that is clear, and one that finds no room
    goes to a clear spot with a leader. ``vertical``: the bars run up the sheet (in X direction);
    ``avoid``: grid lines along the bars (their place across), kept off the bar and its words. Returns the
    boxes the bars and labels take."""
    s = v.scale
    h = TEXT_MM * LABEL * s
    up = -1.0 if vertical else 1.0  # where a label's letters stand from its baseline, across the bar
    rot = 90.0 if vertical else 0.0

    def at(u: float, w: float) -> tuple[float, float]:
        """A point on the sheet from u along the bars and w across them."""
        return (w, u) if vertical else (u, w)

    def thin(p: tuple[float, float], q: tuple[float, float]) -> tuple[float, float, float, float]:
        e = 0.3 * h
        return (min(p[0], q[0]) - e, min(p[1], q[1]) - e, max(p[0], q[0]) + e, max(p[1], q[1]) + e)

    def words_at(x: dict[str, Any], label: list[str], start: float) -> list[dict[str, Any]]:
        """A label's lines from ``start`` along the bar, the last line next to it."""
        w_bar = x["w_bar"](label)
        return [
            {
                "type": "text",
                "at": list(at(start, w_bar + up * (0.4 + 1.4 * j) * h)),
                "text": t,
                "h": h,
                "rot": rot,
            }
            for j, t in enumerate(reversed(label))
        ]

    def clear_of(texts: list[dict[str, Any]]) -> bool:
        return not any(_hit(_text_box(t, CHAR), b, 0.2 * h) for t in texts for b in taken)

    def put(x: dict[str, Any], label: list[str], texts: list[dict[str, Any]], dist_u: float) -> None:
        x.update(label=label, texts=texts, dist_u=dist_u, mode="put")
        taken.extend(_text_box(t, CHAR) for t in texts)

    taken = [b for b, _ in text_boxes(v.items, char=CHAR)]
    region = box(v.items)
    region = [region[0] - 30 * s, region[1] - 30 * s, region[2] + 30 * s, region[3] + 30 * s]
    # Across: each set's share of its strip, the bar and its words in it clear of the grid lines.
    strips: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for x in sets:
        (s0, s1), (a0, a1) = x["span"], x["across"]
        x["u"], x["w"] = ((-s1, -s0), (a0, a1)) if vertical else ((s0, s1), (-a1, -a0))
        strips.setdefault((round(x["w"][0]), round(x["w"][1])), []).append(x)
    for key in sorted(strips):
        group = sorted(strips[key], key=lambda x: (x["u"][0], x["layer"]))
        w0, w1 = group[0]["w"]
        clusters: list[list[dict[str, Any]]] = []
        for x in group:
            if clusters and x["u"][0] < max(y["u"][1] for y in clusters[-1]) - 1.0:
                clusters[-1].append(x)
            else:
                clusters.append([x])
        for cl in clusters:
            slots: list[list[dict[str, Any]]] = []
            for x in sorted(cl, key=lambda x: (x["layer"], x["u"][0])):
                k = next(
                    (
                        i
                        for i, sl in enumerate(slots)
                        if all(x["u"][0] >= y["u"][1] - 1.0 or x["u"][1] <= y["u"][0] + 1.0 for y in sl)
                    ),
                    len(slots),
                )
                if k == len(slots):
                    slots.append([])
                slots[k].append(x)
                x["slot"] = k
            cell = (w1 - w0) / len(slots)
            room = 2 if cell >= 3.6 * h else 1 if cell >= 2.2 * h else 0  # label lines side by side
            for x in cl:
                one, two, single = _add_words(x)
                mid = w0 + (x["slot"] + 0.5) * cell
                share = (w0 + x["slot"] * cell, w0 + (x["slot"] + 1) * cell)

                def w_bar(label: list[str], mid: float = mid, share: tuple = share) -> float:
                    """Where the bar goes across: it and its words mid share, off the grid lines."""
                    c = 1.4 * h * len(label)

                    def clear(dw: float) -> bool:
                        lo, hi = mid + dw - c / 2 - 0.4 * h, mid + dw + c / 2 + 0.4 * h
                        return share[0] <= lo and hi <= share[1] and not any(lo < a < hi for a in avoid)

                    moves = [0.0] + sorted(
                        (
                            d
                            for a in avoid
                            for d in (a + 0.4 * h - (mid - c / 2), a - 0.4 * h - (mid + c / 2))
                        ),
                        key=abs,
                    )
                    return mid + next((d for d in moves if clear(d)), 0.0) - up * c / 2

                x.update(
                    mid=mid,
                    w_bar=w_bar,
                    uc=sum(x["u"]) / 2,
                    labels=[[one, two], [single]][2 - room :] if room else [],
                    label=[single],
                    texts=[],
                    dist_u=x["u"][1] - 0.5 * h,
                    mode="",
                )
    # Along: the labels that fit their zone first (two lines, else one), then those that run on along
    # their bar past the zone's end, then leaders to a clear spot.
    for x in sets:
        u0, u1 = x["u"]
        lo, hi = u0 + 0.5 * h, u1 - 1.0 * h  # clear of the bar's end and its spread line
        for label in x["labels"]:
            tl = CHAR * h * max(len(t) for t in label)
            texts = words_at(x, label, (lo + hi) / 2 - tl / 2)
            if tl <= hi - lo and clear_of(texts):
                put(x, label, texts, u1 - 0.5 * h)
                break
    for x in sets:
        if x["mode"]:
            continue
        (u0, u1), b0, b1 = x["u"], x["uc"] - x["L"] / 2 + 0.5 * h, x["uc"] + x["L"] / 2 - 0.5 * h
        for label in x["labels"]:
            tl = CHAR * h * max(len(t) for t in label)
            for start, dist_u in ((u0 + 1.0 * h, u0 + 0.4 * h), (u1 - 1.0 * h - tl, u1 - 0.4 * h)):
                texts = words_at(x, label, start)
                if b0 <= start and start + tl <= b1 and clear_of(texts):
                    put(x, label, texts, dist_u)
                    break
            if x["mode"]:
                break
    for x in sets:
        if x["mode"]:
            continue
        x["mode"] = "leader"  # no room by the bar: the words where they are clear, a leader to the bar
        tip = at(x["uc"], x["w_bar"]([]))
        tw = CHAR * h * len(x["label"][0])
        bb = (0.0, -0.6 * s, tw, h)
        move = _clear_spot(bb, taken, tuple(region), (tip[0] + 2 * s, tip[1] + 2 * s), 1.5 * s, h)
        x["spot"] = move if move is not None else (region[2], tip[1])
        taken.append((x["spot"][0], x["spot"][1] - 0.6 * s, x["spot"][0] + tw, x["spot"][1] + h))
    # Each set drawn as the family draws it (its fallback), and the family.
    lines: list[tuple[float, float, float, float]] = []
    for x in sets:
        L, phi, uc, ud = x["L"], x["phi"], x["uc"], x["dist_u"]
        w_bar = x["w_bar"](x["label"] if x["mode"] == "put" else [])
        w0, w1 = x["w"]
        fb = v.sub()
        fb.line(bar_key(phi), at(uc - L / 2, w_bar), at(uc + L / 2, w_bar))
        fb.line("zones", at(ud, w0), at(ud, w1))
        t = 0.6 * s
        for w in (w0, w1):
            fb.line("zones", at(ud - t, w - t), at(ud + t, w + t))
        lines += [thin(at(uc - L / 2, w_bar), at(uc + L / 2, w_bar)), thin(at(ud, w0), at(ud, w1))]
        for it in x["texts"]:
            fb.text(tuple(it["at"]), it["text"], LABEL, rot)
        if x["mode"] == "leader":
            fb.leader(at(uc, w_bar), x["spot"], x["label"][0], LABEL)
        strip = {"column": " C.S.", "field": " F.S."}.get(x["strip"], "")
        a0, a1 = x["across"]
        count = len(_grid(a0, a1, x["sp"], a0 + x["sp"] / 2))
        dist = w1 - w0
        params = [
            P("L", mm=L),
            P("Spacing", mm=x["sp"]),
            P("Diameter", mm=phi),
            P("Distribution|Distribution Length", mm=dist),
            P("Top No.", n=x["layer"]),
            P("TOP REINF.", n=1 if face == "top" else 0),
            P("Comments", text=f"{count} bars, {x['name']}{strip}"),
            *({**P(k, n=0), "only": "yesno"} for k in HOOKS),
        ]
        v.family(
            fam,
            at(uc, x["mid"]),
            params,
            fb,
            align="center",
            expect=(dist, L) if vertical else (L, dist),
        )
    return taken + lines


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
    v.rect("concrete", plan_pt(X0, Y0), plan_pt(X1, Y1))
    gx, gy = _plan_context(v, (X0, Y0, X1, Y1), piles, beams)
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
        v.text((p[0] + 2 * s, p[1] + 2 * s), f"Construction joint: {words}", 0.8)
    sets: list[dict[str, Any]] = []
    for f in faces:
        sets += _bar_sets(_drawn_zones(f["zones"]), along, st, _first_layer(f["zones"]))
    # The strips' widths along the plan's top edge (or its left edge for bars across the sheet), as SC-201.
    strips = sorted({(round(x["across"][0]), round(x["across"][1]), x["strip"]) for x in sets if x["strip"]})
    bx = box(v.items)
    hd = TEXT_MM * 0.9 * s
    for a0, a1, kind in strips:
        tag = "C.S." if kind == "column" else "F.S."
        tw = CHAR * TEXT_MM * 0.8 * s * len(tag)
        if vertical:
            y = bx[3] + 1 * s
            v.dim((a0, y), (a1, y), 3 * s, _mm(a1 - a0))
            v.text(((a0 + a1) / 2 - tw / 2, y + 3.6 * s + hd + 0.6 * s), tag, 0.8)
        else:
            x0 = bx[0] - 1 * s
            v.dim((x0, -a1), (x0, -a0), 3 * s, _mm(a1 - a0))
            wd = CHAR * hd * len(_mm(a1 - a0))
            v.text((x0 - 3.8 * s - wd - 1.0 * s - tw, (-a1 - a0) / 2), tag, 0.8)
    fam = st.additional_bars_y_family if vertical else st.additional_bars_x_family
    taken = _place_sets(v, sets, vertical, fam, face, gy if vertical else [-x for x in gx])
    taken += [tuple(box([it])) for it in v.items if it["type"] == "circle"]  # the piles
    e = 0.3 * TEXT_MM * s
    taken += [(-1e9, -x - e, 1e9, -x + e) for x in gx] + [(y - e, -1e9, y + e, 1e9) for y in gy]  # grid
    # The mesh's symbol where the plan is clear (beside it if it is not).
    sx0, sy0 = plan_pt(X1, Y0)
    sx1, sy1 = plan_pt(X0, Y1)
    inside = (min(sx0, sx1) + s, min(sy0, sy1) + s, max(sx0, sx1) - s, max(sy0, sy1) - s)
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
        bb = tuple(box(sub.items))
        centre = ((inside[0] + inside[2]) / 2, (inside[1] + inside[3]) / 2)
        move = _clear_spot(bb, taken, inside, centre, 2.5 * s, 1.0 * s)
        if move is None:
            b = box(v.items)
            move = (b[2] + 8 * s - bb[0], centre[1])
        v.merge(sub, *move)
        taken.append((bb[0] + move[0], bb[1] + move[1], bb[2] + move[0], bb[3] + move[1]))
        layers = " + ".join(f"{layer_name(lay['layer'])} {lay['text']}" for lay in f["mesh"]["layers"])
        mesh_text.append(f"Mesh in {along} direction ({m}): {layers}, cover {_mm(f.get('cover_mm') or 0)}")
    _plan_frame(v, (X0, Y0, X1, Y1))
    side = "VL, vertical" if vertical else "HL, horizontal"
    v.caption += mesh_text + [
        f"Additional bars: the office RFT_ADD family ({side} on the plan), one per strip and bar set",
        f"Zones of a strip with the same bars are one bar (up to {STOCK_MAX_MM / 1000:g} m long): "
        f"L = length + 2 x {st.lap_factor:g}ø, rounded up to 100 mm",
        "Mesh drawn by hand to suit the plan. X towards the sea (down the sheet), Y to the right (the berth)",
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
    inside = X0 <= 0 <= X1 and Y0 <= 0 <= Y1
    base = (0.0, 0.0) if inside else plan_pt(X1, Y0)
    base_text = (
        "the model origin (X 0, Y 0)"
        if inside
        else f"the slab's corner on the sea side, X {X1 / 1000:g}, Y {Y0 / 1000:g}"
    )
    views = []
    # One plan per face and moment direction, as Ahmed reads them: M11 bars in X direction, M22 in Y.
    for face, along in (("bottom", "X"), ("bottom", "Y"), ("top", "X"), ("top", "Y")):
        faces = [f for f in d["faces"] if f["face"] == face and f["bars_along"] == along]
        if faces:
            views.append(_slab_plan(d, face, along, faces, piles, beams, st, base, base_text))
    views += _slab_cuts(d, piles, beams, st)
    views += _slab_pile_section(d, piles, st)
    if d.get("links"):
        v = View(
            f"{d['element']} - shear links",
            f"{d['element']}: shear link zones",
            100,
            d["element"],
            base,
            base_text,
        )
        v.rect("concrete", plan_pt(X0, Y0), plan_pt(X1, Y1))
        _plan_context(v, (X0, Y0, X1, Y1), piles, beams)
        for z in d["links"]:
            zx0, zx1 = (x * 1000 for x in z["x_m"])
            zy0, zy1 = (y * 1000 for y in z["y_m"])
            p, q = plan_pt(zx0, zy0), plan_pt(zx1, zy1)
            v.rect(bar_key(z["diameter_mm"] or 10), p, q)
            words = (
                f"SHEAR LINKS ø{_mm(z['diameter_mm'] or 0)} @{_mm(z['sx_mm'] or 0)} (X)"
                f" x {_mm(z['sy_mm'] or 0)} (Y)"
            )
            h = TEXT_MM * 0.8 * v.scale
            v.text(((p[0] + q[0]) / 2 - CHAR / 2 * h * len(words), (p[1] + q[1]) / 2 - h / 2), words, 0.8)
        _plan_frame(v, (X0, Y0, X1, Y1))
        v.caption.append(
            "Shear link zones in plan, spacing in X x spacing in Y; the links are drawn in the long sections."
        )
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
        if blv is None:
            lm = b.get("level_m") if b.get("level_m") is not None else d.get("level_m")
            blv = (lm - depth / 2000, lm + depth / 2000) if lm is not None else (lv[1] - depth / 1000, lv[1])
        ends.setdefault(kind, (b, c, w, (blv[0] - soffit) * 1000, (blv[1] - soffit) * 1000))
    x_sea = ends["front"][1] - ends["front"][2] / 2 if "front" in ends else X1
    x_land = ends["rear"][1] + ends["rear"][2] / 2 if "rear" in ends else X0
    sx0, sx1 = -x_sea, -x_land  # the slab's ends on the sheet
    v.line("concrete", (sx0, 0.0), (sx1, 0.0))
    v.line("concrete", (sx0, h), (sx1, h))
    for kind, sx in (("front", sx0), ("rear", sx1)):
        if kind not in ends:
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
    lowest = min((z - max(b["diameter_mm"] for b in lay["bars"]) / 2 for z, lay in bottom_mesh), default=None)
    shift = max(0.0, into + CLEAR_OVER_PILE - lowest) if lowest is not None and heads else 0.0
    run = CRANK_SLOPE * shift

    def lift(x: float) -> float:
        """How much the bottom bars are raised at x: over a pile head and down its cranks at 1:6."""
        if run <= 0:
            return 0.0
        return max(shift * min(1.0, max(0.0, (half + 50 + run - abs(x - px)) / run)) for px, half in heads)

    def bar(phi: float, xa: float, xb: float, z: float, bottom: bool) -> None:
        xs = {xa, xb}
        if bottom and run > 0:
            for px, half in heads:
                for e in (half + 50, half + 50 + run):
                    xs |= {x for x in (px - e, px + e) if xa < x < xb}
        pts = [(x, z + (lift(x) if bottom else 0.0)) for x in sorted(xs)]
        for a, b in zip(pts[:-1], pts[1:], strict=True):
            v.line(bar_key(phi), a, b)

    def reach(kind: str, phi: float) -> float:
        """How far a slab bar runs on past the slab's end into the beam there (to 50 short of it if none)."""
        return min(st.lap_factor * phi, ends[kind][2] - 75.0) if kind in ends else -50.0

    top_notes: list[dict[str, Any]] = []
    bottom_notes: list[dict[str, Any]] = []
    length = sx1 - sx0
    hn = TEXT_MM * NOTE * s

    def along(a: float, b: float) -> list[float]:
        """Where a leader's tip may go on a bar from a to b (the part in the slab, clear of its ends)."""
        a, b = max(a, sx0), min(b, sx1)
        a, b = a + min(0.1 * (b - a), 3 * hn), b - min(0.1 * (b - a), 3 * hn)
        n = max(int((b - a) // hn), 0)
        return [a + i * (b - a) / n for i in range(n + 1)] if n else [(a + b) / 2]

    for f in d["faces"]:
        bottom = f["face"] == "bottom"
        notes = bottom_notes if bottom else top_notes
        for lay in f["mesh"]["layers"]:
            z = lay.get("above_soffit_mm")
            if z is None:
                continue

            def height(x: float, z: float = z, bottom: bool = bottom) -> float:
                return z + (lift(x) if bottom else 0.0)

            for b in lay["bars"]:
                phi, sp = b["diameter_mm"], b["spacing_mm"] or 150.0
                words = [f"ø{_mm(phi)} mm @{_mm(sp)}"]
                if f["bars_along"] == "X":
                    bar(phi, sx0 - reach("front", phi), sx1 + reach("rear", phi), z, bottom)
                    notes.append(_note(words, along(sx0, sx1), sx0 + 0.05 * length, height))
                else:
                    xs = _grid(sx0 + 50, sx1 - 50, sp, sx0 + sp / 2)
                    for x in xs:
                        v.bar(phi, (x, height(x)))
                    notes.append(_note(words, xs, sx0 + 0.55 * length, height))
        zones = [
            z for z in _drawn_zones(f["zones"]) if z["y_m"][0] * 1000 - 1 <= yc <= z["y_m"][1] * 1000 + 1
        ]
        sets = [
            x for x in _bar_sets(zones, f["bars_along"], st, _first_layer(f["zones"])) if x["z"] is not None
        ]
        spans: dict[tuple[int, int], list[dict[str, Any]]] = {}
        for x in sets:
            spans.setdefault((round(x["span"][0]), round(x["span"][1])), []).append(x)
        for group in spans.values():
            for j, x in enumerate(group):

                def height(x: float, z: float = x["z"], bottom: bool = bottom) -> float:
                    return z + (lift(x) if bottom else 0.0)

                tail = f" {x['suffix']}" if x["suffix"] else ""
                words = [f"ø{_mm(x['phi'])} mm @{_mm(x['sp'])}{tail}", f"L={_mm(x['L'])}mm"]
                if f["bars_along"] == "X":  # along the cut: the bar at its length and place
                    c = (x["span"][0] + x["span"][1]) / 2
                    xa, xb = -(c + x["L"] / 2), -(c - x["L"] / 2)
                    bar(x["phi"], xa, xb, x["z"], bottom)
                    va, vb = max(xa, sx0), min(xb, sx1)
                    notes.append(
                        _note(words, along(xa, xb), va + (j + 1) / (len(group) + 1) * (vb - va), height)
                    )
                else:  # across the cut: dots over the width the bars are spread
                    a0, a1 = x["across"]
                    xs = _grid(max(-a1, sx0 - 1000), min(-a0, sx1 + 1000), x["sp"], -a1 + x["sp"] / 2)
                    for xx in xs:
                        v.bar(x["phi"], (xx, height(xx)))
                    if xs:
                        notes.append(_note(words, xs, xs[(j + 1) * len(xs) // (len(group) + 1)], height))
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
                v.line(bar_key(lz["diameter_mm"]), (x, zb + lift(x)), (x, zt))
        links.append((xa, xb, lz))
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
    v.caption += [
        f"Cut in X direction {where}; front beam (sea side) on the left, rear beam on the right",
        f"{_mm(h)} slab, soffit {_f(lv[0])}, top {_f(lv[1])}; additional bars at their layers with their "
        f"lengths (L = zone + 2 x {st.lap_factor:g}ø, up to 100 mm)"
        + (f"; bottom bars cranked 1:{CRANK_SLOPE:g} over the pile heads" if shift > 0 else ""),
        "Shear links drawn straight, no hooks: ø @ spacing in X (@ spacing in Y)",
    ]
    return v


def _slab_cuts(
    d: dict[str, Any],
    piles: list[dict[str, Any]],
    beams: list[dict[str, Any]],
    st: DrawingSettings,
) -> list[View]:
    """The long sections of SC-201, cut in X direction from the front beam to the rear beam: "SLAB
    REINFORCEMENT AT PILES STRIP" on the pile line nearest the middle of the slab and "SLAB REINFORCEMENT
    BETWEEN PILES STRIPS" midway to the next line (one section in the middle if no piles are under it)."""
    bx = d.get("box_m") or {}
    if not d.get("thickness_mm") or not bx.get("X") or not bx.get("Y"):
        return []
    Y0, Y1 = (y * 1000 for y in bx["Y"])
    X0, X1 = (x * 1000 for x in bx["X"])
    lines = sorted(
        {
            round(q["y"] * 1000)
            for p in piles
            if p.get("part") == "pile"
            for q in p.get("positions") or []
            if Y0 <= q["y"] * 1000 <= Y1 and X0 - 1500 <= q["x"] * 1000 <= X1 + 1500
        }
    )
    mid = (Y0 + Y1) / 2
    if not lines:
        return [
            _long_section(
                d, piles, beams, st, mid, "slab reinforcement in X direction", f"at Y {mid / 1000:+.2f} m"
            )
        ]
    at = min(lines, key=lambda y: abs(y - mid))
    out = [
        _long_section(
            d,
            piles,
            beams,
            st,
            at,
            "slab reinforcement at piles strip",
            f"through the column strip on the pile line Y {at / 1000:+.2f} m",
        )
    ]
    i = lines.index(at)
    near = [lines[j] for j in (i - 1, i + 1) if 0 <= j < len(lines)]
    if near:
        other = min(near, key=lambda y: abs((y + at) / 2 - mid))
        yc = (at + other) / 2
        v = _long_section(
            d,
            piles,
            beams,
            st,
            yc,
            "slab reinforcement between piles strips",
            f"through the field strip at Y {yc / 1000:+.2f} m, between the pile lines Y "
            f"{min(at, other) / 1000:+.2f} and {max(at, other) / 1000:+.2f} m",
        )
        v.stack = True
        out.append(v)
    return out


def _slab_pile_section(d: dict[str, Any], piles: list[dict[str, Any]], st: DrawingSettings) -> list[View]:
    """The office's typical connection between the slab and the piles: a section across X through the head
    of the largest pile under the slab (x from the pile's axis, y up from the soffit): bottom bars cranked
    over the pile head where it sits above them, top bars, bars in Y direction cut as dots, the slab's
    shear links as lines, the pile's top bars into the slab and its spiral."""
    h = d.get("thickness_mm") or 0
    under = [p for p in piles if p.get("part") == "pile"]
    if not h or not under:
        return []
    pile = max(under, key=lambda p: p["diameter_mm"])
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
            for q in pile.get("positions") or []
            if (q or {}).get("connection") and q["connection"].get("host") == d["element"]
        ),
        None,
    )
    runs = pile.get("runs") or []
    rows = runs[0]["rows"] if runs else []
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
    links = d.get("links") or []
    if links and bottom and top:
        z0 = min(z for _, _, z in bottom)
        z1 = max(z for _, _, z in top)
        lk = links[0]
        phi, sx = lk.get("diameter_mm") or 12, lk.get("sx_mm") or 300.0
        for sgn in (-1, 1):
            k = 1
            while x_crank + run + (k - 0.5) * sx < half - 100 and k <= 6:
                x = sgn * (x_crank + run + (k - 0.5) * sx)  # past the crank, round the bottom bars
                k += 1
                v.line(bar_key(phi), (x, z0), (x, z1))  # straight, no hooks drawn
        v.caption.append(f"Shear links ø{phi} @ {_mm(sx)} drawn as straight lines round the pile head")
    # The office's notes.
    if top:
        zt = max(z for _, _, z in top)
        _callouts(v, [_note(["SLAB TOP REINFORCEMENT"], [0.25 * D], 0.25 * D, zt)], h + 4 * s, True)
    if bottom:
        zb = min(z for _, _, z in bottom)
        x = x_crank + run + 0.4 * (half - x_crank - run)
        notes = [_note(["SLAB BOTTOM REINFORCEMENT"], [x], x, zb)]
        if shift > 0:
            xc = -x_crank - run / 2
            notes.append(_note([f"SLOPE 1:{CRANK_SLOPE:g} MAX"], [xc], xc, zb + shift / 2, -1))
        _callouts(v, notes, -4 * s, False)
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
            (x0 + L + 100, yb - 40),
            f"{face.capitalize()} Ø{bar[0]} @ {bar[1]:.0f} (main), "
            f"{(a.get('distribution') or {}).get(face) or ''} across",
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
        v.text((P + 100, -drop - D / 2), f"Ledge tie U-bars {led['tie']}, 45Ø into the beam")
    links = led.get("links")
    if links:
        v.text((P + 100, -drop - D / 2 - 6 * v.scale), f"Ledge links: {links}")
    hang = _bar_of(led.get("hanger"))
    if hang:
        kh = bar_key(hang[0])
        xh = -(led.get("cover_mm") or 50) - hang[0] / 2 - 60
        v.line(kh, (xh, -60), (xh, -drop - D - 300))
        v.text((-beam, -drop - D - 400 - 12 * v.scale), f"Hanger bars in the rear beam: {led['hanger']}")
    v.dim((x0 + L, slab_bottom + h), (x0 + L, slab_bottom), 6 * v.scale)
    if P and D:
        v.dim((0, -drop - D), (P, -drop - D), -3 * v.scale)
        v.dim((P, -drop), (P, -drop - D), 3 * v.scale)
    v.caption.append(
        f"Slab {_mm(h)} thick, {a['length_m']:g} m to the slab on grade; "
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
        v.leader(tip, (W / 2 + 6 * sc, tip[1] + sgn * 6 * sc), words, 0.8)
        v.leader(
            (-W / 2 + c + 2 * sc, y_h),
            (
                -W / 2 - 10 * sc - 0.8 * TEXT_MM * 0.8 * sc * len(hz["bars"] + " HORIZONTAL"),
                y_h + sgn * 6 * sc,
            ),
            f"{hz['bars']} HORIZONTAL",
            0.8,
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
    v.text((-W / 2, -T / 2 - 9 * sc), "SEA (FRONT) FACE", 0.9)
    v.text((-W / 2, T / 2 + 3 * sc), "SOIL (BACK) FACE", 0.9)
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
        v.text((-6 * sc - 0.8 * TEXT_MM * 0.8 * sc * 8, y1 - 3 * sc), f"{z['top_m']:+.2f}", 0.8)
        lk = z.get("links")
        words = (
            f"ZONE {i + 1}: FRONT {z['front']['bars']}, BACK {z['back']['bars']}, "
            f"HOR. {z['horizontal']['front']['bars']} / {z['horizontal']['back']['bars']}"
            + (f", LINKS {lk['label']}" if lk else "")
        )
        v.text((T + 8 * sc, (y0 + y1) / 2), words, 0.8)
    v.text((-6 * sc - 0.8 * TEXT_MM * 0.8 * sc * 8, y(toe) - 3 * sc), f"{toe:+.2f}", 0.8)
    v.text((-2 * sc, y(toe) - 9 * sc), "SEA", 0.9)
    v.text((T - 2 * sc, y(toe) - 9 * sc), "SOIL", 0.9)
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
        elif k in ("zones", "dims"):
            out[k] = {
                "cad_layer": settings.zones_cad_layer if k == "zones" else settings.text_cad_layer,
                "revit_line_style": settings.zones_revit_line_style,
            }
            if k == "dims":
                out[k]["revit_dimension_type"] = settings.revit_dimension_type
        elif k == "text":
            out[k] = {"cad_layer": settings.text_cad_layer, "revit_text_type": settings.revit_text_type}
    return out


def _layers_of(items: list[dict[str, Any]]) -> set[str]:
    out = set()
    for it in items:
        out.add(it["layer"])
        out |= _layers_of(it.get("fallback") or [])
    return out


def drawings(
    project_name: str,
    results: dict[str, Any],
    settings: DrawingSettings,
    section: str = "",
    element: str | Collection[str] | None = None,
) -> dict[str, Any]:
    """Every drawing of a designed section (or of the elements named), with the names to draw them on."""
    from .furniture_report import bollard_views

    return from_cages(
        pile_cages(project_name, results, section), settings, element, extra=bollard_views(results)
    )


def from_cages(
    data: dict[str, Any],
    settings: DrawingSettings,
    element: str | Collection[str] | None = None,
    extra: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The drawings of the bars in a Revit bar file (``design.export.pile_cages``); ``element``: only
    these elements (one name or several; empty: all). ``extra``: finished views to add (the bollards)."""
    views: list[View] = []
    for p in data["piles"]:
        views += _pile_views(p, settings)
    for w in data.get("diaphragm_walls") or []:
        views += _dwall_views(w, settings)
    for b in data["beams"]:
        views += _beam_views(b, settings)
    for d in data["slabs"]:
        slab = _slab_views(d, data["piles"], settings, data["beams"])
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
        views += _approach_views(a)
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
    return {
        "format": FORMAT,
        "project": data.get("project"),
        "section": data.get("section"),
        "run_at": data.get("run_at"),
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
