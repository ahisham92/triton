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
from collections.abc import Collection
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
    if "sides" in groups:
        right = [x for x in groups["sides"]["bars"] if x["y_mm"] > 0] or groups["sides"]["bars"]
        tip = min(right, key=lambda x: (abs(x["z_mm"] + H / 8), -x["y_mm"]))
        v.leader((tip["y_mm"], tip["z_mm"]), (x_lab, tip["z_mm"] + 1.5 * sc), groups["sides"]["label"])
    if "bottom" in groups:
        g = groups["bottom"]
        tip = max(g["bars"], key=lambda x: (x["y_mm"], -x["z_mm"]))
        v.leader((tip["y_mm"], tip["z_mm"]), (x_lab, -H / 2 - 6 * sc), g["label"])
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
    w = max(_tw(v, level, 0.9), _tw(v, words, 0.7) if words else 0.0)
    if side > 0:
        v.line("zones", (x - 1.5 * s, y), (x + 2.5 * s + w, y))
        tx = x + 2.0 * s
    else:
        v.line("zones", (x - 2.5 * s - w, y), (x + 1.5 * s, y))
        tx = x - 2.0 * s - w
    v.text((tx, y + 0.6 * s), level, 0.9)
    if words:
        v.text((tx, y - 2.6 * s), words, 0.7)


def _table(
    v: View, at: tuple[float, float], title: str, head: list[str], rows: list[list[str]], size: float = 0.9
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


def _pile_marks(piles: list[dict[str, Any]]) -> dict[tuple[str, str, int], str]:
    """Each pile's mark ("P1-01", "KP-03"), numbered along the berth (Y, then seaward first), by its
    element, part and place in its ``positions``."""
    pre = _pile_prefixes(piles)
    out = {}
    for p in piles:
        pos = p.get("positions") or []
        key = (p["element"], p.get("part", "pile"))
        order = sorted(range(len(pos)), key=lambda i: (round(pos[i]["y"], 3), -pos[i]["x"]))
        digits = max(2, len(str(len(pos))))
        for k, i in enumerate(order):
            out[(*key, i)] = f"{pre[key]}-{k + 1:0{digits}d}"
    return out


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
    """The beam's top level (m): from a pile's connection to it, else its plate level plus half its depth
    (the plate at mid-depth)."""
    top = _host_top(b["element"], piles)
    if top is not None:
        return top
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


def _links_words(links: dict[str, Any]) -> str:
    return (
        f"LINKS ø{_mm(links['diameter_mm'])} @{_mm(links.get('spacing_mm') or 0)}"
        f" ({int(links.get('legs') or 2)} LEGS)"
    )


def _beam_groups(b: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The beam's longitudinal bars by face, as the office names them: per group ("top", "bottom",
    "sides") the bars, their layers ((z from mid-depth, bar size), top down) and the label ("24ø20 (TOP)",
    "48ø25 (BOTTOM, 2 LAYERS)", "2 x 11ø32 (SIDES)")."""
    bars = b.get("bars") or []
    if not bars:
        return {}
    zt, zb = max(x["z_mm"] for x in bars), min(x["z_mm"] for x in bars)
    groups: dict[str, list[dict[str, Any]]] = {"top": [], "bottom": [], "sides": []}
    for bar in bars:
        z = bar["z_mm"]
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
    PAST_END_MM), which it does not reach."""
    along = b.get("along")
    s0, s1 = sorted((b["start_m"], b["end_m"]))
    c, w = (b.get("centre_m") or 0.0), (b.get("width_mm") or 0.0) / 1000
    under: Under = []
    past: Under = []
    for p in piles:
        for i, q in enumerate(p.get("positions") or []):
            lat, s = (q["x"], q["y"]) if along == "Y" else (q["y"], q["x"])
            if abs(lat - c) >= w / 2 - 1e-6:  # its centre not under the beam's width
                continue
            if s0 - 1e-6 <= s <= s1 + 1e-6:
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
                tx = u + 1.5 * s if side > 0 else u - 1.5 * s - _tw(v, words, 0.8)
                v.text((tx, H / 2 + 9 * s), words, 0.8)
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
        for u, p, i in under:
            if not pa - 1.0 <= u <= pb + 1.0:
                continue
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
                if not gap_shown:
                    v.dim((u - r, -H / 2), (u - r, zh), -3 * s)
                    _level_tag(v, (u + r + 2 * s, zh), f"{p['head_level_m']:+.2f}", "PILE HEAD (CHECK GAP)")
                    gap_shown = True
            elif zh > -H / 2 + 1.0:
                v.line("hidden", (u - r, -H / 2), (u - r, zh))
                v.line("hidden", (u + r, -H / 2), (u + r, zh))
                v.line("hidden", (u - r, zh), (u + r, zh))
            _ctext(v, (u, below - 3.5 * s), marks[(p["element"], p.get("part", "pile"), i)], 0.9)
        # The distances along the beam: the ends (or match lines) and the piles, under the marks.
        ys = below - 9 * s
        pts = [pa] + [u for u, _, _ in under if pa + 1.0 < u < pb - 1.0] + [pb]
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
            _ctext(v, ((ra + rb) / 2, H / 2 + 4 * s), rm["name"].upper(), 0.9)
        # Construction joints: a stop end across the beam, a level joint along it.
        for j in b.get("construction_joints") or []:
            if j.get("at_m") is not None:
                u = (j["at_m"] - s0) * 1000
                if pa <= u <= pb:
                    v.line("zones", (u, H / 2 + 5 * s), (u, -H / 2 - 5 * s))
                    _ctext(v, (u, H / 2 + 7 * s), "C.J.", 0.9)
            h = j.get("height_above_soffit_mm")
            if h is not None and 0 < h < H:
                v.line("zones", (pa, -H / 2 + h), (pb, -H / 2 + h))
                v.text((pb + 2 * s, -H / 2 + h + 0.5 * s), "C.J.", 0.9)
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
        for i, (g, words, more) in enumerate(rows):
            y = H / 2 - 1.0 * s - i * (H - 2.0 * s) / max(len(rows) - 1, 1)
            if g == "links":
                tip = (first + 2 * sp, y - 3.0 * s)
            else:
                zs = [z for z, _ in groups[g]["layers"]]
                z = min(zs, key=lambda z: abs(z - y))
                tip = (first + sp / 2 + (0 if g != "sides" else sp), z)
            at = (x_end - _tw(v, words, 0.9), y)
            v.leader(tip, at, words)
            if more:
                v.text((at[0], y - 3.2 * s), more, 0.8)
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
        if low_heads and top is not None:
            v.caption.append(
                f"Pile heads below the soffit ({top - H / 1000:+.2f}) as designed, to be checked: "
                + ", ".join(
                    f"{_pile_prefixes(piles)[(p['element'], p.get('part', 'pile'))]} {p['head_level_m']:+.2f}"
                    f" ({_mm(g)} below)"
                    for p, g in low_heads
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


def _first_link_after(u: float, links: dict[str, Any]) -> float:
    """The first link at or past ``u`` (mm along the beam; the first link 50 mm from the start)."""
    sp = float(links.get("spacing_mm") or 0) or 1.0
    return 50.0 + math.ceil(max(u - 50.0, 0.0) / sp - 1e-9) * sp


def _lap_mm(d: float, lap_factor: float) -> float:
    """A lap (mm): the lap factor x Ø, up to 5 mm."""
    return math.ceil(lap_factor * d / 5 - 1e-9) * 5.0


def _type_words(p: dict[str, Any]) -> str:
    return ("king piles of the " if p.get("part") == "infill" else "") + p["element"]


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

    def beam_box(b: dict[str, Any]) -> tuple[float, float, float, float]:
        """x0, x1, y0, y1 (model mm)."""
        c, w = (b.get("centre_m") or 0.0) * 1000, b.get("width_mm") or 0.0
        s0, s1 = sorted((b["start_m"] * 1000, b["end_m"] * 1000))
        return (c - w / 2, c + w / 2, s0, s1) if b["along"] == "Y" else (s0, s1, c - w / 2, c + w / 2)

    hosts = [beam_box(b) for b in beams]
    for d in slabs:
        (x0, x1), (y0, y1) = d["box_m"]["X"], d["box_m"]["Y"]
        hosts.append((x0 * 1000, x1 * 1000, y0 * 1000, y1 * 1000))
    # The piles outside every deck and beam of the section (as the model assigns them: they may belong to
    # the next section, or the deck stops short): drawn dashed, marked * and noted, to be checked.
    flagged = {
        (p["element"], p.get("part", "pile"), i)
        for p in piles
        for i, q in enumerate(p["positions"])
        if hosts
        and not any(
            h[0] - 1.0 <= q["x"] * 1000 <= h[1] + 1.0 and h[2] - 1.0 <= q["y"] * 1000 <= h[3] + 1.0
            for h in hosts
        )
    }
    boxes = list(hosts)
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
    along_y = [beam_box(b) for b in beams if b["along"] == "Y"]
    for d in slabs:
        (x0, x1), (y0, y1) = d["box_m"]["X"], d["box_m"]["Y"]
        x0, x1, y0, y1 = x0 * 1000, x1 * 1000, y0 * 1000, y1 * 1000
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
                    v.line("concrete", pt(x, a), pt(x, b))
        for y in (y0, y1):
            ends = [bb for bb in along_y if bb[2] - 500 <= y <= bb[3] + 500]
            lo = max([x0] + [bb[1] for bb in ends if bb[0] - 500 <= x0 <= bb[1] + 500])
            hi = min([x1] + [bb[0] for bb in ends if bb[0] - 500 <= x1 <= bb[1] + 500])
            v.line("concrete", pt(lo, y), pt(hi, y))
    for bb in hosts[: len(beams)]:
        v.rect("concrete", pt(bb[0], bb[2]), pt(bb[1], bb[3]))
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
    rows = sorted(_grid_lines([q["x"] * 1000 for p in piles for q in p["positions"]], tight_mm), reverse=True)
    bearing = [p for p in piles if p.get("part") != "infill"] or piles
    cols = _grid_lines([q["y"] * 1000 for p in bearing for q in p["positions"]], tight_mm)
    r_b = BUBBLE_MM / 2 * s
    col_top = top + 16.5 * s
    row_left = left - 16.5 * s
    x_left = row_left - 2 * r_b
    for i, x in enumerate(rows):
        y = -x
        v.line("grid", (row_left, y), (right + 3 * s, y))
        _bubble(v, (row_left - r_b, y), _letter(i))
        words = f"X = {x / 1000:+.3f}"
        tx = row_left - 2 * r_b - 1.5 * s - _tw(v, words, 0.8)
        v.text((tx, y - 0.4 * TEXT_MM * 0.8 * s), words, 0.8)
        x_left = min(x_left, tx)
    coord_top = col_top + 2 * r_b
    for j, y in enumerate(cols):
        v.line("grid", (y, bottom), (y, col_top))
        _bubble(v, (y, col_top + r_b), str(j + 1))
        words = f"Y = {y / 1000:+.3f}"
        v.text((y + 0.5 * TEXT_MM * 0.8 * s, col_top + 2 * r_b + 1.5 * s), words, 0.8, 90)
        coord_top = max(coord_top, col_top + 2 * r_b + 1.5 * s + _tw(v, words, 0.8))
    for y0, y1 in zip(rows[:-1], rows[1:], strict=True):
        v.dim((left, -y0), (left, -y1), 6 * s)
    for x0, x1 in zip(cols[:-1], cols[1:], strict=True):
        v.dim((x0, top), (x1, top), 6 * s)
    if len(cols) > 2:
        v.dim((cols[0], top), (cols[-1], top), 11 * s)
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
                cost = sum(_overlap(bb, o) for o in taken if o != own)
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
    v.text((o[0] + 14 * s, o[1] - h / 2), "Y (ALONG THE BERTH)")
    v.text((o[0] + 2 * s, o[1] - 12 * s - h), "X (TO THE SEA)")
    _ctext(v, ((left + right) / 2, low - 6 * s), "SEA", 1.4)
    # A beam across the quay: its name up its side, where it is clear of the marks and piles (between the
    # pile rows nearest its middle first).
    taken = _taken(v.items)
    for b in beams:
        if b["along"] == "Y":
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
        if b["along"] == "Y":
            x0, x1, _, _ = beam_box(b)
            tags.append((-(x0 + x1) / 2, b["element"].upper()))
    for d in slabs:
        (x0, x1) = d["box_m"]["X"]
        tags.append((-(x0 + x1) * 500, d["element"].upper()))
    for p in piles:
        if p.get("part") == "infill":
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
    ]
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
            "PILES DRAWN DASHED AND MARKED * ARE OUTSIDE THE DECK AND BEAMS OF THIS SECTION (TO BE CHECKED): "
            + ", ".join(out_marks)
            + "."
        )
    chars = max(30, int(max(tab_w, 90 * s) / (CHAR_W * TEXT_MM * 0.9 * s)))
    y = y_tab - th - 8 * s
    v.text((x_tab, y + 1.5 * s), "NOTES", 1.2)
    y -= 1.0 * s
    for k, note in enumerate(notes):
        for m, line in enumerate(_wrap(note, chars - 4)):
            y -= TEXT_MM * 0.9 * s
            v.text((x_tab, y), (f"{k + 1}." if m == 0 else "").ljust(4) + line, 0.9)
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
    )
    v.caption.append(
        "Setting out (m) in the model's axes, X towards the sea and Y along the berth, as written at the grid"
        " bubbles; levels (m) as in the model"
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


def _manhole_view(d: dict[str, Any], m: dict[str, Any]) -> View:
    """A manhole in plan (mm from its centre): the opening, the trimmer bars each side and the corner
    diagonals. Top and bottom trimmers are the same lines; the text gives both."""
    v = View(
        f"{d['element']} - {m['name']}",
        f"{d['element']}: {m['name']} in plan",
        20,
        d["element"],
        base_text="the opening's centre",
    )
    a, b = m["size_x_mm"] / 2, m["size_y_mm"] / 2
    v.rect("concrete", (-a, -b), (a, b))
    v.dim((-a, -b), (a, -b), -3 * v.scale)
    v.dim((-a, b), (-a, -b), -3 * v.scale)
    lines = []
    for along, faces in m["trimmers"].items():
        t = faces["top"] if faces["top"]["count"] >= faces["bottom"]["count"] else faces["bottom"]
        half = t["length_mm"] / 2
        gap = max(2.5 * t["phi"], 50.0)
        for side in (1, -1):
            for k in range(t["count"]):
                off = side * ((b if along == "X" else a) + 75 + k * gap)
                if along == "X":
                    v.line(bar_key(t["phi"]), (-half, off), (half, off))
                else:
                    v.line(bar_key(t["phi"]), (off, -half), (off, half))
        lines.append(
            f"Along {along}: top {faces['top']['count']}Ø{faces['top']['phi']}, bottom "
            f"{faces['bottom']['count']}Ø{faces['bottom']['phi']} each side, {_mm(t['length_mm'])} long"
        )
    dg = m.get("diagonals") or {}
    if dg.get("phi"):
        r = (dg.get("length_mm") or 0) / 2 / math.sqrt(2)
        for sx in (1, -1):
            for sy in (1, -1):
                cx, cy = sx * (a + 100), sy * (b + 100)
                # Square to the line from the opening's centre through the corner.
                v.line(bar_key(dg["phi"]), (cx - r, cy + r * sx * sy), (cx + r, cy - r * sx * sy))
    v.caption.append(f"Opening {_mm(2 * a)} x {_mm(2 * b)} at X {m.get('x_m', 0):g}, Y {m.get('y_m', 0):g} m")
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


def _plan_context(
    v: View,
    box: tuple[float, float, float, float],
    piles: list[dict[str, Any]],
    beams: list[dict[str, Any]],
) -> None:
    """What the office shows under the bars of a slab plan: the piles with their grid lines (dash-dot in
    the office; the zones layer here) and the beams at the slab's edges."""
    X0, Y0, X1, Y1 = box
    m = 1500.0
    xs: set[float] = set()
    ys: set[float] = set()
    for p in piles:
        if p.get("part") != "pile":
            continue
        for q in p.get("positions") or []:
            x, y = q["x"] * 1000, q["y"] * 1000
            if X0 - m <= x <= X1 + m and Y0 - m <= y <= Y1 + m:
                v.circle("concrete", (x, y), p["diameter_mm"] / 2)
                xs.add(round(x))
                ys.add(round(y))
    for x in sorted(xs):
        v.line("zones", (x, Y0 - m), (x, Y1 + m))
    for y in sorted(ys):
        v.line("zones", (X0 - m, y), (X1 + m, y))
    for b in beams:
        c, w = (b.get("centre_m") or 0.0) * 1000, b.get("width_mm") or 0.0
        s0, s1 = (b.get("start_m") or 0.0) * 1000, (b.get("end_m") or 0.0) * 1000
        if b.get("along") == "Y" and X0 - m <= c <= X1 + m:
            v.rect("concrete", (c - w / 2, max(s0, Y0)), (c + w / 2, min(s1, Y1)))
            v.text((c - w / 2 + v.scale, (Y0 + Y1) / 2), b["element"].upper(), 0.8, 90)
        elif b.get("along") == "X" and Y0 - m <= c <= Y1 + m:
            v.rect("concrete", (max(s0, X0), c - w / 2), (min(s1, X1), c + w / 2))
            v.text(((X0 + X1) / 2, c - w / 2 + v.scale), b["element"].upper(), 0.8)


def _mesh_symbol(v: View, at: tuple[float, float], phi: float, sp: float, face: str, along: str) -> None:
    """The office's mesh note: a hatched circle (lines the way the bars run) and "ø16 mm @ 150 (BOT)"."""
    r = 5 * v.scale
    cx, cy = at
    v.circle(bar_key(phi), at, r)
    for k in range(-4, 5):
        t = k * r / 5
        h = math.sqrt(max(r * r - t * t, 0.0))
        if along == "X":
            v.line(bar_key(phi), (cx - h, cy + t), (cx + h, cy + t))
        else:
            v.line(bar_key(phi), (cx + t, cy - h), (cx + t, cy + h))
    w1 = f"ø{_mm(phi)} mm @ {_mm(sp)} ({'BOT' if face == 'bottom' else 'TOP'})"
    w2 = f"IN {along} DIRECTION"
    for i, words in enumerate((w1, w2)):
        tw = 0.8 * TEXT_MM * 0.9 * v.scale * len(words)
        v.text((cx - tw / 2, cy - r - (2.8 + 2.8 * i) * v.scale), words, 0.9)


def _slab_views(
    d: dict[str, Any],
    piles: list[dict[str, Any]],
    st: DrawingSettings,
    beams: list[dict[str, Any]] | None = None,
) -> list[View]:
    bx = d.get("box_m") or {}
    if not bx.get("X") or not bx.get("Y"):
        return []
    X0, X1 = (v * 1000 for v in bx["X"])
    Y0, Y1 = (v * 1000 for v in bx["Y"])
    inside = X0 <= 0 <= X1 and Y0 <= 0 <= Y1
    base = (0.0, 0.0) if inside else (X0, Y0)
    base_text = (
        "the model origin (X 0, Y 0)" if inside else f"the slab corner X {X0 / 1000:g}, Y {Y0 / 1000:g}"
    )
    views = []
    # One plan per face and moment direction, as Ahmed reads them: M11 bars run along X, M22 along Y.
    for face, bars_along in (("bottom", "X"), ("bottom", "Y"), ("top", "X"), ("top", "Y")):
        faces = [f for f in d["faces"] if f["face"] == face and f["bars_along"] == bars_along]
        if not faces:
            continue
        m = "M11" if bars_along == "X" else "M22"
        v = View(
            f"{d['element']} - {face} plan {m}",
            f"{d['element']}: {face} reinforcement plan - {m} bars (along {bars_along})",
            100,
            d["element"],
            base,
            base_text,
        )
        v.rect("concrete", (X0, Y0), (X1, Y1))
        _plan_context(v, (X0, Y0, X1, Y1), piles, beams or [])
        mesh_text = []
        for i, f in enumerate(faces):
            along = f["bars_along"]  # the direction the bars run
            s_mesh = f["mesh"].get("spacing_mm") or 150.0
            lo = Y0 if along == "X" else X0

            def draw(
                w: View,
                phi: float,
                spacing: float,
                offset: float,
                span: tuple[float, float],
                across: tuple[float, float],
                lo: float = lo,
                along: str = along,
            ) -> None:
                for c in _grid(across[0], across[1], spacing, lo + offset):
                    p, q = (span[0], c), (span[1], c)
                    w.line(bar_key(phi), p if along == "X" else p[::-1], q if along == "X" else q[::-1])

            layers = " + ".join(f"{layer_name(lay['layer'])} {lay['text']}" for lay in f["mesh"]["layers"])
            mesh_text.append(f"Mesh along {along}: {layers}, cover {_mm(f.get('cover_mm') or 0)}")
            fam = st.additional_bars_x_family if along == "X" else st.additional_bars_y_family
            _mesh_symbol(
                v,
                (X0 + (X1 - X0) * (0.3 + 0.4 * i), Y0 + (Y1 - Y0) * (0.62 - 0.24 * i)),
                f["mesh"].get("diameter_mm") or 0,
                s_mesh,
                face,
                along,
            )
            # With column and field strips, only the strips' bars (and any punching bars over the heads):
            # the strips' widths dimensioned along the plan's edge, "C.S." / "F.S." beside them.
            zones = f["zones"]
            if any(z.get("strip") for z in zones):
                zones = [z for z in zones if z.get("strip") or z.get("punching")]
                strips = sorted(
                    {
                        (tuple(z["y_m"] if along == "X" else z["x_m"]), z["strip"])
                        for z in zones
                        if z.get("strip")
                    }
                )
                for (t0, t1), kind in strips:
                    a, b = t0 * 1000, t1 * 1000
                    tag = "C.S." if kind == "column" else "F.S."
                    if along == "X":
                        v.dim((X0, b), (X0, a), -14 * v.scale, _mm(b - a))
                        v.text((X0 - 30 * v.scale, (a + b) / 2), tag, 0.8)
                    else:
                        v.dim((a, Y1), (b, Y1), 14 * v.scale, _mm(b - a))
                        v.text(((a + b) / 2, Y1 + 20 * v.scale), tag, 0.8)
            for z in zones:
                zx0, zx1 = (x * 1000 for x in z["x_m"])
                zy0, zy1 = (y * 1000 for y in z["y_m"])
                span = (zx0, zx1) if along == "X" else (zy0, zy1)
                across = (zy0, zy1) if along == "X" else (zx0, zx1)
                strip = {"column": " C.S.", "field": " F.S."}.get(z.get("strip") or "", "")
                k = 0
                shown = sum(
                    1 for lay in z["layers"] for b in lay["bars"] if lay["layer"] > 1 or b["kind"] != "mesh"
                )
                for lay in z["layers"]:
                    for b in lay["bars"]:
                        if lay["layer"] == 1 and b["kind"] == "mesh":
                            continue  # the mesh: drawn by hand
                        # Added layers sit behind the mesh bars (bars between them only in
                        # designs from before that was dropped).
                        off = s_mesh / 2 + (s_mesh / 2 if b["kind"] == "between the mesh bars" else 0)
                        if lay["layer"] > 1:
                            off += 2 * b["diameter_mm"]  # beside the layer under it, to be seen
                        phi, sp = b["diameter_mm"], b["spacing_mm"]
                        count = len(_grid(across[0], across[1], sp, lo + off))
                        length = _add_length(span[1] - span[0], phi, st)
                        name = layer_name(lay["layer"])
                        # As the office's RFT_ADD family draws it: one bar of its length through the
                        # zone, the width it is spread over with ticks, "ø25 @150 L=4000 (ADD.)".
                        fb = v.sub()
                        cx, cy = (zx0 + zx1) / 2, (zy0 + zy1) / 2
                        # Bars sharing a zone sit 6 mm apart on paper, so their labels do not overlap.
                        k_off = (k - (shown - 1) / 2) * 6 * v.scale
                        w1 = f"ø{_mm(phi)} @{_mm(sp)}" + ("" if lay["layer"] == 1 else f" {name}")
                        w2 = f"L={_mm(length)} (ADD.){strip}"
                        tw = 0.8 * TEXT_MM * 0.7 * v.scale * max(len(w1), len(w2))
                        th = TEXT_MM * 0.7 * v.scale
                        if along == "X":
                            yb = cy + k_off
                            fb.line(bar_key(phi), (cx - length / 2, yb), (cx + length / 2, yb))
                            xd = cx + k_off
                            fb.line("zones", (xd, zy0), (xd, zy1))
                            for yy in (zy0, zy1):
                                fb.line("zones", (xd - 0.8 * v.scale, yy), (xd + 0.8 * v.scale, yy))
                            fb.text((cx - tw / 2, yb + 0.5 * v.scale), w1, 0.7)
                            fb.text((cx - tw / 2, yb - 0.5 * v.scale - th), w2, 0.7)
                        else:
                            xb = cx + k_off
                            fb.line(bar_key(phi), (xb, cy - length / 2), (xb, cy + length / 2))
                            yd = cy + k_off
                            fb.line("zones", (zx0, yd), (zx1, yd))
                            for xx in (zx0, zx1):
                                fb.line("zones", (xx, yd - 0.8 * v.scale), (xx, yd + 0.8 * v.scale))
                            fb.text((xb - 0.5 * v.scale, cy - tw / 2), w1, 0.7, 90)
                            fb.text((xb + 0.5 * v.scale + th, cy - tw / 2), w2, 0.7, 90)
                        k += 1
                        params = [
                            P("L", mm=length),
                            P("Spacing", mm=sp),
                            P("Diameter", mm=phi),
                            P("Distribution|Distribution Length", mm=across[1] - across[0]),
                            P("Top No.", n=lay["layer"]),
                            P("TOP REINF.", n=1 if face == "top" else 0),
                            P("Comments", text=f"{count} bars, {name}{strip}"),
                            *({**P(h, n=0), "only": "yesno"} for h in HOOKS),
                        ]
                        dist = across[1] - across[0]
                        v.family(
                            fam,
                            (cx, cy + k_off) if along == "X" else (cx + k_off, cy),
                            params,
                            fb,
                            align="center",
                            expect=(length, dist) if along == "X" else (dist, length),
                        )
            for j in d.get("construction_joints") or []:
                ln = j.get("line") or {}
                if ln.get("along") != along or ln.get("at_m") is None or not ln.get("range_m"):
                    continue
                c = ln["at_m"] * 1000
                r0, r1 = (t * 1000 for t in ln["range_m"])
                p, q = (c, r0), (c, r1)
                v.line("zones", p if along == "X" else p[::-1], q if along == "X" else q[::-1])
                for x in j["additional"]:
                    half = x.get("length_m", 0) * 500
                    s0 = (x["from_m"] if x.get("from_m") is not None else ln["range_m"][0]) * 1000
                    s1 = (x["to_m"] if x.get("to_m") is not None else ln["range_m"][1]) * 1000
                    draw(
                        v,
                        x["diameter_mm"],
                        x["spacing_mm"],
                        x["spacing_mm"] / 4,
                        (c - half, c + half),
                        (s0, s1),
                    )
                words = "; ".join(x["label"] for x in j["additional"]) or "no additional bars"
                at = (
                    (c + 2 * v.scale, r0 + 2 * v.scale)
                    if along == "X"
                    else (r0 + 2 * v.scale, c + 2 * v.scale)
                )
                v.text(at, f"Construction joint: {words}", 0.8)
        v.dim((X0, Y0), (X1, Y0), -6 * v.scale)
        v.dim((X0, Y1), (X0, Y0), -6 * v.scale)
        v.caption += mesh_text + [
            "Mesh drawn by hand to suit the plan. Additional bars: one family per zone and direction, "
            f"L = zone + 2 x {st.lap_factor:g}Ø, rounded up to 100 mm. Model X to the right, Y up."
        ]
        views.append(v)
    views += _slab_cuts(d)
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
        v.rect("concrete", (X0, Y0), (X1, Y1))
        for z in d["links"]:
            zx0, zx1 = (x * 1000 for x in z["x_m"])
            zy0, zy1 = (y * 1000 for y in z["y_m"])
            v.rect(bar_key(z["diameter_mm"] or 10), (zx0, zy0), (zx1, zy1))
            v.text(
                ((zx0 + zx1) / 2 - 20 * v.scale, (zy0 + zy1) / 2),
                f"Links Ø{z['diameter_mm']} @ {_mm(z['sx_mm'] or 0)} x {_mm(z['sy_mm'] or 0)}",
            )
        v.caption.append("Shear link zones in plan; the links are drawn as lines in the section at a pile.")
        views.append(v)
    return views


def _slab_pile_section(d: dict[str, Any], piles: list[dict[str, Any]], st: DrawingSettings) -> list[View]:
    """A section across X through the head of the largest pile under the slab (x from the pile's axis,
    y up from the soffit): bottom bars cranked over the pile head where it sits above them, top bars,
    bars along Y cut as dots, the slab's shear links as lines."""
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
        f"{d['element']}: section across X at a {pile['element']} head",
        20,
        d["element"],
        (0.0, 0.0),
        "the pile's axis at the slab soffit",
    )
    v.rect("concrete", (-half, 0), (half, h))
    v.line("concrete", (-D / 2, -1200), (-D / 2, into))
    v.line("concrete", (D / 2, -1200), (D / 2, into))
    v.line("concrete", (-D / 2, into), (D / 2, into))
    v.dim((-D / 2, -1200), (D / 2, -1200), -4 * v.scale, f"Ø{_mm(D)}")
    v.dim((-half, h), (-half, 0), -6 * v.scale)
    if into > 0:
        v.dim((D / 2, 0), (D / 2, into), -3 * v.scale)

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
        v.caption.append(f"Shear links Ø{phi} @ {_mm(sx)} drawn as straight lines round the pile head")
    if shift > 0:
        v.caption.append(
            f"Pile head {_mm(into)} into the slab: bottom bars cranked up {_mm(shift)} over it "
            f"({_mm(CLEAR_OVER_PILE)} clear), cranks at 1:{CRANK_SLOPE:g} from 50 mm past the pile face"
        )
    else:
        v.caption.append(f"Pile head {_mm(into)} into the slab: the bottom bars clear it, not cranked")
    v.caption.append(f"{_mm(h)} slab, basic mesh only (added bars in zones: see the plans)")
    return [v]


def _slab_cuts(d: dict[str, Any]) -> list[View]:
    """A 1 m cut of the basic mesh, across X and across Y: the bars cut as dots, the others as lines."""
    h = d.get("thickness_mm") or 0
    views = []
    for cut in ("X", "Y"):
        v = View(
            f"{d['element']} - mesh cut across {cut}",
            f"{d['element']}: 1 m cut across {cut}, basic mesh",
            20,
            d["element"],
            (0.0, 0.0),
            "the soffit at the start of the metre",
        )
        v.rect("concrete", (0, 0), (1000, h))
        labels: list[tuple[str, str]] = []
        for f in d["faces"]:
            s = f["mesh"].get("spacing_mm") or 150.0
            for lay in f["mesh"]["layers"]:
                z = lay.get("above_soffit_mm")
                if z is None:
                    continue
                for b in lay["bars"]:
                    if f["bars_along"] == cut:  # runs through the cut: dots
                        off = s / 2 + (s / 2 if b["kind"] == "between the mesh bars" else 0)
                        for c in _grid(0, 1000, b["spacing_mm"], off):
                            v.bar(b["diameter_mm"], (c, z))
                    else:
                        v.line(bar_key(b["diameter_mm"]), (0, z), (1000, z))
                labels.append((f["face"], f"{f['face']} {f['bars_along']}: {lay['text']}"))
        for face, step in (("top", -1), ("bottom", 1)):
            rows = [t for fc, t in labels if fc == face]
            z = h - 3 * v.scale if face == "top" else 0
            for k, t in enumerate(rows if face == "top" else rows[::-1]):
                v.text((1000 + 5 * v.scale, z + step * 4 * v.scale * k), t, 0.8)
        other = "Y" if cut == "X" else "X"
        v.dim((0, h), (0, 0), -4 * v.scale)
        v.caption.append(f"{_mm(h)} thick; horizontal = model {other}. Added bars in zones: see the plans.")
        views.append(v)
    return views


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
    views: list[View] = _layout_view(data, settings)
    for p in data["piles"]:
        views += _pile_views(p, settings)
    for w in data.get("diaphragm_walls") or []:
        views += _dwall_views(w, settings)
    for b in data["beams"]:
        views += _beam_elevation_views(b, data["piles"], settings)
        views += _beam_views(b, settings, data["piles"])
    for d in data["slabs"]:
        views += _slab_views(d, data["piles"], settings, data["beams"])
        views += [_manhole_view(d, m) for m in d.get("manholes") or []]
        views += [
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
