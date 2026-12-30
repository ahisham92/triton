"""Diagrams of the detailed calculation report, drawn as PNG with Pillow: the N–M interaction diagrams
with the design points, the design actions along each member, and the sections with their bars.

Each function takes an element's stored results and returns the picture, or None when the results
(an older design's) do not carry what it needs. Nothing here changes or repeats a design."""

from __future__ import annotations

import functools
import io
import math
from typing import Any

from PIL import Image, ImageDraw

from .elements import CombinationType, combination_type
from .figures import _ufont

W = 1600  # px across the page
S = 2  # drawn this much larger, then reduced, for smooth lines
INK, MUTED, GRID = (25, 25, 25), (102, 102, 102), (228, 230, 233)
BLUE, ORANGE, RED = (37, 125, 224), (222, 95, 28), (200, 38, 38)
BAND, CAPACITY = (220, 234, 250), (242, 246, 251)
CONCRETE, STEEL, SUPPORT = (238, 236, 232), (96, 110, 130), (232, 232, 232)
TEXT, SMALL = 25, 21
UTIL_AXIS = 2.0  # utilisation axes stop here; a larger value is written, not drawn to scale


@functools.lru_cache(maxsize=1)
def _palette() -> Image.Image:
    """The colours drawn and their steps to white (smoothed edges): a fifth of the file size of full
    colour, with every colour kept exact."""
    colours = [(255, 255, 255)]
    for c in (INK, MUTED, BLUE, ORANGE, RED, STEEL, GRID, BAND, CAPACITY, CONCRETE, SUPPORT):
        for k in range(20 if c is INK else 12):
            t = k / (20 if c is INK else 12)
            tint = tuple(round(v + (255 - v) * t) for v in c)
            if min(tint) < 248:  # nearer to white than this, Pillow would paint the paper with it
                colours.append(tint)
    p = Image.new("P", (1, 1))
    p.putpalette([v for c in colours for v in c])
    return p


class Canvas:
    """Drawing in page pixels, whatever the oversampling."""

    def __init__(self, w: float, h: float):
        self.w, self.h = int(w), int(h)
        self.img = Image.new("RGB", (self.w * S, self.h * S), "white")
        self.d = ImageDraw.Draw(self.img)
        self.fonts: dict[int, tuple] = {}

    @staticmethod
    def _xy(pts) -> list[tuple[float, float]]:
        return [(x * S, y * S) for x, y in pts]

    def line(self, pts, fill=INK, width: float = 2, dash: float = 0) -> None:
        if len(pts) < 2:
            return
        w = max(1, round(width * S))
        if not dash:
            self.d.line(self._xy(pts), fill=fill, width=w, joint="curve")
            return
        left, on = dash, True
        for (x0, y0), (x1, y1) in zip(pts, pts[1:], strict=False):
            run, at = math.hypot(x1 - x0, y1 - y0), 0.0
            while run - at > 1e-6:
                step = min(left, run - at)
                if on:
                    p = [(x0 + (x1 - x0) * t / run, y0 + (y1 - y0) * t / run) for t in (at, at + step)]
                    self.d.line(self._xy(p), fill=fill, width=w)
                at, left = at + step, left - step
                if left <= 1e-6:
                    left, on = dash, not on

    def poly(self, pts, fill=None, outline=None, width: float = 1) -> None:
        if len(pts) > 2:
            self.d.polygon(self._xy(pts), fill=fill)
            if outline:
                self.line([*pts, pts[0]], outline, width)

    def rect(self, x0, y0, x1, y1, fill=None, outline=None, width: float = 1, radius: float = 0) -> None:
        box = [min(x0, x1) * S, min(y0, y1) * S, max(x0, x1) * S, max(y0, y1) * S]
        self.d.rounded_rectangle(box, radius * S, fill=fill, outline=outline, width=max(1, round(width * S)))

    def dot(self, x, y, r, fill=None, outline=None, width: float = 1) -> None:
        self.d.ellipse(
            [(x - r) * S, (y - r) * S, (x + r) * S, (y + r) * S],
            fill=fill,
            outline=outline,
            width=max(1, round(width * S)),
        )

    def _font(self, size: int):
        if size not in self.fonts:
            self.fonts[size] = _ufont(size * S)
        return self.fonts[size]

    def _say(self, t: str, size: int):
        f, unicode = self._font(size)
        if not unicode:
            for a, b in (("Ø", "dia "), ("–", "-"), ("−", "-"), ("·", ",")):
                t = t.replace(a, b)
        return t, f

    def width(self, t: str, size: int = SMALL) -> float:
        t, f = self._say(t, size)
        return self.d.textlength(t, font=f) / S

    def text(self, x, y, t: str, fill=INK, size: int = SMALL, anchor: str = "lm", halo: bool = False) -> None:
        t, f = self._say(t, size)
        extra = {"stroke_width": 3 * S, "stroke_fill": "white"} if halo else {}
        self.d.text((x * S, y * S), t, fill=fill, font=f, anchor=anchor, **extra)

    def fitted(self, x, y, t: str, room: float, size: int = TEXT) -> None:
        """Text made smaller until it fits ``room``."""
        while size > 14 and self.width(t, size) > room:
            size -= 1
        self.text(x, y, t, size=size)

    def clipped(self, x0, y0, x1, y1) -> Canvas:
        """A canvas of the same size; ``paste`` puts only this box of it back."""
        c = Canvas(self.w, self.h)
        c.img.paste(self.img)
        c.box = tuple(round(v * S) for v in (x0, y0, x1, y1))
        return c

    def paste(self, c: Canvas) -> None:
        self.img.paste(c.img.crop(c.box), c.box[:2])

    def png(self) -> bytes:
        out = io.BytesIO()
        img = self.img.reduce(S).quantize(palette=_palette(), dither=Image.Dither.NONE)
        img.save(out, "PNG", optimize=True)
        return out.getvalue()


def _ticks(lo: float, hi: float, n: int = 5) -> list[float]:
    span = (hi - lo) or 1.0
    raw = span / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(k * mag for k in (1, 2, 2.5, 5, 10) if k * mag >= raw - 1e-12)
    k, out = math.ceil(lo / step - 1e-9), []
    while k * step <= hi + 1e-9 * span:
        out.append(round(k * step, 10) + 0.0)
        k += 1
    return out


def _num(v: float, step: float = 1.0) -> str:
    digits = 0 if step >= 1 else min(3, math.ceil(-math.log10(step) - 1e-9))
    return f"{v:,.{digits}f}".replace("-", "−")


def _val(v: float) -> str:
    return _num(v, 1 if abs(v) >= 10 else 0.1 if abs(v) >= 1 else 0.01)


def _axis_labels(ticks: list[float]) -> list[str]:
    """The ticks with just the decimals they need (2.5 apart: one)."""
    digits = next((n for n in range(3) if all(abs(t - round(t, n)) < 1e-6 for t in ticks)), 3)
    return [_num(t, 10.0**-digits) for t in ticks]


# --- N–M interaction --------------------------------------------------------------------------------


def _special(combination: Any) -> bool:
    """A seismic or accidental result: its own partial factors, so a larger capacity than drawn."""
    return combination_type(str(combination)) in (CombinationType.SEISMIC, CombinationType.ACCIDENTAL)


def _m_at(curve: list[list[float]], n: float) -> list[float]:
    return [
        a[1] + (n - a[0]) / (b[0] - a[0]) * (b[1] - a[1])
        for a, b in zip(curve, curve[1:], strict=False)
        if a[0] != b[0] and (a[0] - n) * (b[0] - n) <= 0
    ]


def _nm_panel(
    c: Canvas,
    box: tuple[float, float, float, float],
    title: str,
    curve: list[list[float]],
    points: list[tuple[float, float, float | None, bool]],
    whole: bool,
    m_name: str = "M",
    size: float = 3,
) -> None:
    """One N–M diagram in ``box``: ``curve`` closed ([N, M] round it), ``points`` (N, M, utilisation,
    seismic or accidental). ``whole``: the full curve, else the window round the points."""
    x0, y0, x1, y1 = box
    top, bottom = y0 + 74, y1 - 62
    c.fitted(x0 + 6, y0 + 16, title, x1 - x0 - 12)
    ns, ms = [q[0] for q in curve], [q[1] for q in curve]
    full = (min(ns), max(ns))
    lo, hi = full
    if not whole and points:
        a, b = min(q[0] for q in points), max(q[0] for q in points)
        pad = max(0.3 * (b - a), 0.04 * (hi - lo))
        lo, hi = a - pad, b + pad
        lo, hi = (
            max(lo, full[0] - 0.02 * (full[1] - full[0])),
            min(hi, full[1] + 0.02 * (full[1] - full[0])),
        )
    else:
        lo, hi = lo - 0.05 * (hi - lo), hi + 0.05 * (hi - lo)
    # Points beyond the curve still belong in the picture.
    if points:
        lo, hi = min(lo, *(q[0] for q in points)), max(hi, *(q[0] for q in points))
    inside = [m for n, m in curve if lo <= n <= hi] + _m_at(curve, lo) + _m_at(curve, hi)
    reach = 1.08 * max([abs(m) for m in (inside or ms)] + [abs(q[1]) for q in points] + [1.0])

    xt, yt = _ticks(-reach, reach, 4), _ticks(lo, hi, 6)
    left = x0 + 18 + max(c.width(t) for t in _axis_labels(yt))

    def X(m: float) -> float:
        return left + (m + reach) / (2 * reach) * (x1 - 14 - left)

    def Y(n: float) -> float:
        return bottom - (n - lo) / (hi - lo) * (bottom - top)

    p = c.clipped(left, top, x1 - 14, bottom)
    p.poly([(X(m), Y(n)) for n, m in curve], fill=CAPACITY)
    for t in xt:
        p.line([(X(t), top), (X(t), bottom)], GRID, 1.2)
    for t in yt:
        p.line([(left, Y(t)), (x1, Y(t))], GRID, 1.2)
    p.line([(X(0), top), (X(0), bottom)], MUTED, 1.4)
    p.line([(left, Y(0)), (x1, Y(0))], MUTED, 1.4)
    for n, m, _, special in points:
        p.dot(X(m), Y(n), size, fill=ORANGE if special else BLUE)
    p.line([(X(m), Y(n)) for n, m in [*curve, curve[0]]], INK, 2.6)
    if whole and points:
        a, b = min(q[0] for q in points), max(q[0] for q in points)
        r = max(abs(q[1]) for q in points)
        p.rect(X(-r) - 6, Y(b) - 6, X(r) + 6, Y(a) + 6, outline=MUTED, width=1.4)
    c.paste(p)
    c.rect(left, top, x1 - 14, bottom, outline=MUTED, width=1.2)
    judged = [q for q in points if q[2] is not None]
    if judged:
        n, m, u, _ = max(judged, key=lambda q: q[2])
        c.dot(X(m), Y(n), 9, outline=RED, width=3)
        say = f"governs, {u:.2f}"
        on_left = X(m) + 16 + c.width(say) > x1 - 18
        below = Y(n) - 22 < top + 12
        c.text(
            X(m) + (-14 if on_left else 14),
            Y(n) + (22 if below else -22),
            say,
            fill=RED,
            anchor="rm" if on_left else "lm",
            halo=True,
        )
    for t, s in zip(xt, _axis_labels(xt), strict=True):
        c.text(X(t), bottom + 18, s, MUTED, anchor="mm")
    for t, s in zip(yt, _axis_labels(yt), strict=True):
        c.text(left - 9, Y(t), s, MUTED, anchor="rm")
    c.text(left, top - 16, "N (kN, compression +)", MUTED)
    c.text((left + x1 - 14) / 2, bottom + 46, f"{m_name} (kNm)", MUTED, anchor="mm")


def _nm_key(c: Canvas, y: float, special: bool, sets: bool = False) -> None:
    x = 24.0
    items = [("line", INK, "NRd–MRd of the section"), ("dot", BLUE, "ULS result")]
    if special:
        items.append(("dot", ORANGE, "seismic or accidental result"))
    items.append(("ring", RED, "governing, with its utilisation"))
    for kind, colour, label in items:
        if kind == "line":
            c.line([(x, y), (x + 36, y)], colour, 3)
        elif kind == "dot":
            c.dot(x + 18, y, 5, fill=colour)
        else:
            c.dot(x + 18, y, 9, outline=colour, width=3)
        c.text(x + 46, y, label, MUTED)
        x += 46 + c.width(label) + 40


def _closed(half: list[list[float]]) -> list[list[float]]:
    return [*half, *([n, -m] for n, m in reversed(half))]


def _signed(a: float, b: float) -> float:
    """The resultant of two moments, on the side of the sign of the larger."""
    return math.copysign(math.hypot(a, b), a if abs(a) >= abs(b) else b)


def pile_nm(p: dict[str, Any]) -> bytes | None:
    """The head cage with every ULS result (whole, and round the loads), then each cage below it with
    the governing sets of its own length."""
    if len(p.get("curve") or []) < 3:
        return None
    pts = [(q[1], q[4] if len(q) > 4 else q[2], q[3], _special(q[0])) for q in p.get("points") or []]
    runs = (p.get("curtailment") or {}).get("runs") or []
    lower = []
    sets = p.get("governing_sets") or []
    for r in runs[1:]:
        st = next((s for s in sets if abs(s["top"] - r["top"]) < 0.02), None)
        if r.get("curve") and st and st.get("uls"):
            own = [
                (
                    x["N_kN"],
                    _signed(x["M3_kNm"], x["M2_kNm"]),
                    x.get("utilisation"),
                    _special(x.get("combination")),
                )
                for x in st["uls"]
                if x.get("N_kN") is not None
            ]
            lower.append((r, own))
    across = 2 if len(lower) in (2, 4) else 3
    rows = math.ceil(len(lower) / across)
    c = Canvas(W, 640 + 520 * rows + 44)
    name = "Head cage" if len(runs) > 1 else "Cage"
    label = (p.get("arrangement") or {}).get("label", "")
    _nm_panel(c, (0, 0, 700, 640), f"{name} {label}: whole curve", _closed(p["curve"]), pts, True)
    _nm_panel(c, (720, 0, W, 640), "Round the loads", _closed(p["curve"]), pts, False)
    for i, (r, own) in enumerate(lower):
        w = W / across
        x, y = (i % across) * w, 640 + 520 * (i // across)
        title = f"{_num(r['top'], 0.01)} to {_num(r['bottom'], 0.01)} m: {r['cage']['label']}"
        _nm_panel(c, (x, y, x + w - 14, y + 520), title, _closed(r["curve"]), own, False, size=6)
    _nm_key(c, c.h - 22, any(q[3] for q in pts))
    return c.png()


def beam_nm(b: dict[str, Any]) -> bytes | None:
    bend = b.get("bending") or {}
    cv, pts = bend.get("curves"), bend.get("points")
    if not cv or not pts:
        return None

    def ring(a: str) -> list[list[float]]:
        return [*cv[f"{a}+"], *reversed(cv[f"{a}-"])]

    v = [(q[1], q[2], q[4], _special(q[0])) for q in pts]
    h = [(q[1], q[3], q[4], _special(q[0])) for q in pts]
    c = Canvas(W, 644)
    third = W / 3
    boxes = [(i * third, 0, (i + 1) * third - 14, 600) for i in range(3)]
    _nm_panel(c, boxes[0], "Vertical bending: whole curve", ring("v"), v, True, "Mv, sagging +")
    _nm_panel(c, boxes[1], "Vertical, round the loads", ring("v"), v, False, "Mv, sagging +")
    _nm_panel(c, boxes[2], "Horizontal, round the loads", ring("h"), h, False, "Mh")
    _nm_key(c, c.h - 22, any(q[3] for q in v))
    return c.png()


def wall_nm(d: dict[str, Any]) -> bytes | None:
    """A diaphragm wall's zones of largest bending utilisation (up to three), each with its results."""
    zones = [z for z in d.get("zones") or [] if z.get("curves") and z.get("points")]
    if not zones:
        return None
    worst = sorted(zones, key=lambda z: -z["util"]["bending"])[:3]
    worst.sort(key=lambda z: -z["top"])
    c = Canvas(W, 644)
    w = W / len(worst)
    for i, z in enumerate(worst):
        at = z.get("bending_at") or {}
        pts = [(q[2], q[3], None, _special(q[0])) for q in z["points"]]
        if at:
            pts.append(
                (at["N_kN_per_m"], at["M_kNm_per_m"], z["util"]["bending"], _special(at["combination"]))
            )
        ring = [*z["curves"]["+"], *reversed(z["curves"]["-"])]
        title = f"{_num(z['top'], 0.01)} to {_num(z['bottom'], 0.01)} m"
        _nm_panel(c, (i * w, 0, (i + 1) * w - 14, 600), title, ring, pts, False, "M per metre, front +")
    _nm_key(c, c.h - 22, any(_special(q[0]) for z in worst for q in z["points"]))
    return c.png()


# --- Actions along the member -----------------------------------------------------------------------


class Panel:
    """One action: ``env`` [(place, low, high)] shaded, ``lines`` [(colour, dash, [(place, value)])],
    ``limit`` a line at a value, ``steps`` lines drawn as they are given."""

    def __init__(self, title, env=(), lines=(), limit=None, util=False):
        self.title, self.env, self.limit, self.util = title, sorted(env), limit, util
        self.lines = [(colour, dash, pts) for colour, dash, pts in lines if pts]

    @property
    def empty(self) -> bool:
        return not self.env and not self.lines

    def values(self) -> list[float]:
        return [v for _, a, b in self.env for v in (a, b)] + [v for *_, p in self.lines for _, v in p]

    def range(self) -> tuple[float, float]:
        v = [*self.values(), 0.0] + ([self.limit] if self.limit is not None else [])
        if self.util:
            return 0.0, min(max(1.15, 1.08 * max(v)), UTIL_AXIS)
        lo, hi = min(v), max(v)
        pad = 0.1 * ((hi - lo) or 1.0)
        return lo - pad if lo < 0 else 0.0, hi + pad if hi > 0 else 0.0

    def extremes(self) -> list[tuple[float, float]]:
        """(place, value) of the largest and smallest, to write on the diagram."""
        pts = [(s, v) for s, a, b in self.env for v in (a, b)]
        if not pts:  # the first colour's lines
            pts = [q for colour, _, line in self.lines if colour == self.lines[0][0] for q in line]
        big, small = max(pts, key=lambda q: q[1]), min(pts, key=lambda q: q[1])
        span = (big[1] - small[1]) or 1.0
        out = [q for q in (big, small) if abs(q[1]) > 0.02 * span]
        lo, hi = self.range()
        if big[0] == small[0] and big[1] - small[1] < 0.3 * (hi - lo):
            out = [max(big, small, key=lambda q: abs(q[1]))]  # written beside each other they would overlap
        return out[:1] if self.util or len(out) == 2 and out[0] == out[1] else out


def _worst(pts: list[tuple[float, float]], pick, marks: list[float] = ()) -> list[tuple[float, float]]:
    """Each value replaced by the worst (``pick``: max or min) within 0.5 m of it, never across a mark:
    the nodes of different members fall at different levels, so the raw line jumps from one to another."""

    def zone(z: float) -> int:
        return sum(z < m for m in marks)

    return [(z, pick(v for y, v in pts if abs(y - z) <= 0.5 + 1e-6 and zone(y) == zone(z))) for z, _ in pts]


def _env(rows: list[dict] | None, key: str) -> list[tuple[float, float, float]]:
    return [(r["at"], *r[key]) for r in rows or [] if r.get(key)]


def _down(panels: list[Panel], marks: list[float] = ()) -> bytes | None:
    """The panels side by side against level, for a pile or a wall. ``marks``: levels to rule across."""
    panels = [p for p in panels if not p.empty]
    if not panels:
        return None
    places = [s for p in panels for s in [q[0] for q in p.env] + [q[0] for *_, pts in p.lines for q in pts]]
    z0, z1 = min(places), max(places)
    pad = 0.02 * ((z1 - z0) or 1.0)
    z0, z1 = z0 - pad, z1 + pad
    c = Canvas(W, 900)
    left, top, bottom, gap = 92, 62, 852, 26
    w = (W - left - 8 - gap * (len(panels) - 1)) / len(panels)

    def Y(z: float) -> float:
        return top + (z1 - z) / (z1 - z0) * (bottom - top)

    zt = _ticks(z0, z1, 8)
    for t, s in zip(zt, _axis_labels(zt), strict=True):
        c.text(left - 9, Y(t), s, MUTED, anchor="rm")
    c.text(4, 20, "Level", MUTED)
    c.text(4, 44, "(m)", MUTED)
    for i, p in enumerate(panels):
        a = left + i * (w + gap)
        lo, hi = p.range()

        def X(v: float, a=a, lo=lo, hi=hi) -> float:
            return a + (min(max(v, lo), hi) - lo) / ((hi - lo) or 1.0) * w

        c.text(a + w / 2, 30, p.title, size=TEXT, anchor="mm")
        for t in zt:
            c.line([(a, Y(t)), (a + w, Y(t))], GRID, 1.2)
        xt = _ticks(lo, hi, 2 if w < 320 else 4)
        for t, s in zip(xt, _axis_labels(xt), strict=True):
            c.line([(X(t), top), (X(t), bottom)], GRID, 1.2)
            c.text(
                min(max(X(t), a + c.width(s) / 2), a + w - c.width(s) / 2), bottom + 20, s, MUTED, anchor="mm"
            )
        if p.env:
            c.poly([(X(h), Y(s)) for s, _, h in p.env] + [(X(q), Y(s)) for s, q, _ in reversed(p.env)], BAND)
            for k in (1, 2):
                c.line([(X(q[k]), Y(q[0])) for q in p.env], BLUE, 2.6)
        for z in marks:
            if z0 < z < z1:
                c.line([(a, Y(z)), (a + w, Y(z))], MUTED, 1.4, dash=6)
        c.line([(X(0), top), (X(0), bottom)], MUTED, 1.6)
        for colour, dash, pts in p.lines:
            c.line([(X(v), Y(s)) for s, v in pts], colour, 2.6, dash)
        if p.limit is not None:
            c.line([(X(p.limit), top), (X(p.limit), bottom)], RED, 2.2, dash=8)
        c.rect(a, top, a + w, bottom, outline=MUTED, width=1.2)
        for s, v in p.extremes():
            _mark(c, X(v), Y(s), _said(p, v), (a, top, a + w, bottom))
    return c.png()


def _said(p: Panel, v: float) -> str:
    return ("over 10" if v > 10 else f"{v:.2f}") if p.util else _val(v)


def _mark(c: Canvas, x: float, y: float, t: str, box: tuple[float, float, float, float]) -> None:
    """A dot on an extreme with its value beside it, kept inside the panel."""
    a, top, b, bottom = box
    c.dot(x, y, 5, fill=INK)
    w = c.width(t)
    right = x + 12 + w <= b - 4
    tx = x + 12 if right else max(x - 12 - w, a + 4)
    c.text(tx, min(max(y, top + 16), bottom - 16), t, halo=True)


def _across(panels: list[Panel], supports: list[tuple[float, float]] = (), x_name: str = "") -> bytes | None:
    """The panels one above the other against the distance along, for a beam or a deck strip."""
    panels = [p for p in panels if not p.empty]
    if not panels:
        return None
    places = [s for p in panels for s in [q[0] for q in p.env] + [q[0] for *_, pts in p.lines for q in pts]]
    s0, s1 = min(places), max(places)
    each, left, right = 250, 118, W - 16
    c = Canvas(W, each * len(panels) + 66)

    def X(s: float) -> float:
        return left + (s - s0) / ((s1 - s0) or 1.0) * (right - left)

    xt = _ticks(s0, s1, 10)
    for i, p in enumerate(panels):
        top, bottom = i * each + 40, (i + 1) * each - 8
        lo, hi = p.range()

        def Y(v: float, bottom=bottom, top=top, lo=lo, hi=hi) -> float:
            return bottom - (min(max(v, lo), hi) - lo) / ((hi - lo) or 1.0) * (bottom - top)

        for a, b in supports:
            if b > s0 and a < s1:
                c.rect(X(max(a, s0)), top, X(min(b, s1)), bottom, fill=SUPPORT)
        c.text(left, top - 19, p.title, size=TEXT)
        for t in xt:
            c.line([(X(t), top), (X(t), bottom)], GRID, 1.2)
        yt = _ticks(lo, hi, 4)
        for t, s in zip(yt, _axis_labels(yt), strict=True):
            c.line([(left, Y(t)), (right, Y(t))], GRID, 1.2)
            c.text(left - 9, Y(t), s, MUTED, anchor="rm")
        if p.env:
            c.poly([(X(s), Y(h)) for s, _, h in p.env] + [(X(s), Y(q)) for s, q, _ in reversed(p.env)], BAND)
            for k in (1, 2):
                c.line([(X(q[0]), Y(q[k])) for q in p.env], BLUE, 2.6)
        c.line([(left, Y(0)), (right, Y(0))], MUTED, 1.6)
        for colour, dash, pts in p.lines:
            c.line([(X(s), Y(v)) for s, v in pts], colour, 2.6, dash)
        if p.limit is not None:
            c.line([(left, Y(p.limit)), (right, Y(p.limit))], RED, 2.2, dash=8)
        c.rect(left, top, right, bottom, outline=MUTED, width=1.2)
        for s, v in p.extremes():
            _mark(c, X(s), Y(v), _said(p, v), (left, top, right, bottom))
    bottom = each * len(panels) - 8
    for t, s in zip(xt, _axis_labels(xt), strict=True):
        c.text(X(t), bottom + 20, s, MUTED, anchor="mm")
    c.text((left + right) / 2, bottom + 50, x_name, MUTED, anchor="mm")
    return c.png()


def pile_actions(p: dict[str, Any]) -> bytes | None:
    rows = p.get("actions")
    shear = (p.get("shear") or {}).get("profile") or []
    vrdc = [(q["z"], q["VRd_c"]) for q in shear if q.get("VRd_c") is not None]
    util = [(q["z"], q["util"]) for q in p.get("profile") or [] if q.get("util") is not None]
    qp = [(q["z"], q["M_kNm"]) for q in p.get("moments_qp") or []]
    marks = [r["top"] for r in ((p.get("curtailment") or {}).get("runs") or [])[1:]]
    v_lines = [(ORANGE, 0, _worst(vrdc, min, marks))]
    util = _worst(util, max, marks)
    if rows:
        panels = [
            Panel("N (kN)", _env(rows, "N")),
            Panel("M2 (kNm)", _env(rows, "M2")),
            Panel("M3 (kNm)", _env(rows, "M3")),
            Panel("V (kN)", [(z, 0.0, hi) for z, _, hi in _env(rows, "V")], v_lines),
        ]
    else:  # designed before Triton kept N, M2 and M3 at each level
        most = [(q["z"], 0.0, q["M_kNm"]) for q in p.get("moments") or []]
        panels = [
            Panel("M (kNm)", most, [(ORANGE, 0, qp)]),
            Panel("V (kN)", [(q["z"], 0.0, q["V"]) for q in shear], v_lines),
        ]
    panels.append(Panel("N–M utilisation", lines=[(BLUE, 0, util)], limit=1.0, util=True))
    return _down(panels, marks)


def tube_actions(t: dict[str, Any], infill_bottom: float | None) -> bytes | None:
    rows = t.get("actions")
    util = [(q["z"], q["util"]) for q in t.get("profile") or [] if q.get("util") is not None]
    panels = [Panel(f"{k} ({u})", _env(rows, k)) for k, u in (("N", "kN"), ("M2", "kNm"), ("M3", "kNm"))]
    panels.append(Panel("V (kN)", [(z, 0.0, hi) for z, _, hi in _env(rows, "V")]))
    marks = [] if infill_bottom is None else [infill_bottom]
    panels.append(Panel("Utilisation", lines=[(BLUE, 0, _worst(util, max, marks))], limit=1.0, util=True))
    return _down(panels, marks)


def wall_actions(d: dict[str, Any], profile: list | None, marks: list[float] = ()) -> bytes | None:
    """A sheet pile or diaphragm wall, per metre."""
    rows = d.get("actions")
    panels = [Panel("N (kN/m)", _env(rows, "N")), Panel("M vertical (kNm/m)", _env(rows, "M"))]
    panels.append(Panel("V (kN/m)", _env(rows, "V")))
    panels.append(Panel("M horizontal (kNm/m)", _env(rows, "Mh")))
    util = [(z, u) for z, u in profile or [] if u is not None]
    panels.append(Panel("Utilisation", lines=[(BLUE, 0, _worst(util, max, marks))], limit=1.0, util=True))
    return _down(panels, marks)


def beam_actions(b: dict[str, Any]) -> bytes | None:
    rows, prof, qp = b.get("actions"), b.get("profile") or [], b.get("profile_qp") or []
    qp_lines = [(ORANGE, 0, [(q["s"], q[k]) for q in qp]) for k in ("Mv_max", "Mv_min")]
    mv = _env(rows, "Mv") or [(q["s"], q["Mv_min"], q["Mv_max"]) for q in prof]
    util = [(q["s"], q["u"]) for q in prof if q.get("u") is not None]
    return _across(
        [
            Panel("Mv, vertical bending, sagging + (kNm)", mv, qp_lines),
            Panel("V, vertical shear (kN)", _env(rows, "V")),
            Panel("T, torsion (kNm)", _env(rows, "T")),
            Panel("N, compression + (kN)", _env(rows, "N")),
            Panel("Utilisation, N with biaxial bending", lines=[(BLUE, 0, util)], limit=1.0, util=True),
        ],
        [(q["s"] - q["r"], q["s"] + q["r"]) for q in b.get("supports") or []],
        f"Position along the beam (m, global {b.get('along', '')})"
        if not b.get("line")
        else "Distance along the beam's line (m)",
    )


def _steps(rows: list[dict], key: str, face: str) -> list[tuple[float, float]]:
    """A value held over each station as a stepped line, the top (hogging) face below zero."""
    s = 1.0 if face == "bottom" else -1.0
    out = []
    for r in sorted(rows, key=lambda r: r["station"][0]):
        if r.get(key) is not None:
            v = s * abs(r[key])
            out += [(r["station"][0], v), (r["station"][1], v)]
    return out


def slab_moments(s: dict[str, Any]) -> bytes | None:
    """A deck's design moment against its capacity station by station on the column and field strips,
    and the moment envelope across them; a uniform deck: the envelopes from the sea side back."""
    sd = s.get("strip_design")
    if sd:
        rows = [r for r in sd.get("rows") or [] if r.get("station") and r.get("strip") in ("column", "field")]
        panels = []
        for strip in ("column", "field"):
            own = {f: [r for r in rows if r["strip"] == strip and r["face"] == f] for f in ("bottom", "top")}
            name = next((r["moment"] for r in rows if r["strip"] == strip), "M")
            lines = [(BLUE, 0, _steps(own[f], "M_kNm_per_m", f)) for f in own]
            lines += [(INK, 0, _steps(own[f], "MRd_kNm_per_m", f)) for f in own]
            panels.append(Panel(f"{strip.capitalize()} strips: {name}, sagging + (kNm/m)", lines=lines))
        return _across(panels, x_name=f"Station (m from the {sd['from']})")
    mc = s.get("moment_cells") or {}
    if not mc.get("cells"):
        return None
    names = mc["names"]
    by: dict[int, list] = {}
    for q in mc["cells"]:
        by.setdefault(q[0], []).append(q)
    x = {i: mc["x0"] + (i + 0.5) * mc["size"] for i in by}
    env = [
        [(x[i], min(q[k + 1] for q in cs), max(q[k] for q in cs)) for i, cs in sorted(by.items())]
        for k in (2, 4)
    ]
    return _across(
        [Panel(f"{names[k]}, sagging + (kNm/m)", e) for k, e in zip(("x", "y"), env, strict=True)],
        x_name="Global X (m)",
    )


# --- Sections with their bars -----------------------------------------------------------------------


def _dim(c: Canvas, x0, y0, x1, y1, t: str) -> None:
    """A dimension line with ticks, its text over it (level) or beside it (upright)."""
    c.line([(x0, y0), (x1, y1)], MUTED, 1.4)
    level = abs(y1 - y0) < 1e-6
    for x, y in ((x0, y0), (x1, y1)):
        c.line([(x - 6, y + 6), (x + 6, y - 6)], MUTED, 2)
    if level:
        c.text((x0 + x1) / 2, y0 - 16, t, anchor="mm")
    else:
        c.text(x0 - 12, (y0 + y1) / 2, t, anchor="rm")


def pile_sections(p: dict[str, Any], tube: dict[str, Any] | None = None) -> bytes | None:
    """Each cage down the pile in its section, to one scale; ``tube``: the king pile's tube round it."""
    sec = p.get("section") or {}
    a = p.get("arrangement") or {}
    if not a.get("rings") or not sec.get("diameter_mm"):
        return None
    link = (p.get("shear") or {}).get("link_diameter_mm") or sec.get("link_diameter_mm") or 0
    runs = (p.get("curtailment") or {}).get("runs") or [
        {"top": sec.get("head_level_m"), "bottom": sec.get("toe_level_m"), "cage": a}
    ]
    shown: list[dict] = []
    for r in runs:  # the same bars one length after the other are one section
        if shown and shown[-1]["cage"]["rings"] == r["cage"]["rings"]:
            shown[-1] = {**shown[-1], "bottom": r["bottom"]}
        else:
            shown.append(r)
    across = min(max(len(shown), 2), 4)
    w = W / across
    rows = math.ceil(len(shown) / across)
    size = min(w - 60, 520)
    each = size + 170
    c = Canvas(W if len(shown) > 1 else w, rows * each)
    D = sec["diameter_mm"]
    outer = (tube or {}).get("diameter_mm") or D
    k = size / outer
    for i, r in enumerate(shown):
        cx, cy = (i % across + 0.5) * w, (i // across) * each + 60 + size / 2
        R = D / 2 * k
        if tube:
            c.dot(cx, cy, outer / 2 * k, fill=STEEL)
        c.dot(cx, cy, R, fill=CONCRETE, outline=INK, width=2.5)
        lr = (D / 2 - sec["cover_mm"]) * k
        c.dot(cx, cy, lr, outline=STEEL, width=max(link * k, 1.6))
        for g in r["cage"]["rings"]:
            for j in range(g["count"]):
                t = -math.pi / 2 + 2 * math.pi * j / g["count"]
                at = g["radius"] * k
                c.dot(cx + at * math.cos(t), cy + at * math.sin(t), max(g["diameter"] / 2 * k, 2.4), fill=INK)
        _dim(c, cx - outer / 2 * k, cy - size / 2 - 14, cx + outer / 2 * k, cy - size / 2 - 14, f"Ø{outer:g}")
        y = cy + size / 2 + 26
        c.text(cx, y, r["cage"]["label"], size=TEXT, anchor="mm")
        if r.get("top") is not None and r.get("bottom") is not None:
            c.text(cx, y + 30, f"{_num(r['top'], 0.01)} to {_num(r['bottom'], 0.01)} m", anchor="mm")
        c.text(cx, y + 58, f"links Ø{link:g}, cover {sec['cover_mm']:g} mm", MUTED, anchor="mm")
    return c.png()


def beam_section(b: dict[str, Any]) -> bytes | None:
    cage = b.get("cage") or {}
    if not cage.get("bars"):
        return None
    bw, h, cover = b["width_mm"], b["depth_mm"], b["cover_mm"]
    link = cage.get("link_diameter_mm") or 0
    k = min(1240 / bw, 760 / h)
    w, d = bw * k, h * k
    x0, y0 = 150.0, 100.0
    labels = [t.strip() for t in str(cage.get("label", "")).split("·") if t.strip()]
    links = ((b.get("shear") or {}).get("link") or {}).get("label")
    trans = b.get("transverse") or {}
    lines = [" · ".join(labels)] + ([links] if links else [])
    if trans.get("top"):
        lines.append(f"Transverse: top {trans['top']['label']}, bottom {trans['bottom']['label']}")
    c = Canvas(
        max(x0 + w + 20, 40 + max(Canvas(8, 8).width(t, TEXT) for t in lines)), y0 + d + 34 * len(lines) + 26
    )
    c.rect(x0, y0, x0 + w, y0 + d, fill=CONCRETE, outline=INK, width=2.5)
    e = (cover + link / 2) * k
    c.rect(
        x0 + e,
        y0 + e,
        x0 + w - e,
        y0 + d - e,
        outline=STEEL,
        width=max(link * k, 1.6),
        radius=max(4 * link * k / 2, 4),
    )
    for u, v, phi in cage["bars"]:
        c.dot(x0 + w / 2 + u * k, y0 + d / 2 - v * k, max(phi / 2 * k, 2.4), fill=INK)
    _dim(c, x0, y0 - 24, x0 + w, y0 - 24, f"{bw:g}")
    _dim(c, x0 - 24, y0, x0 - 24, y0 + d, f"{h:g}")
    for i, t in enumerate(lines):
        c.text(20, y0 + d + 34 * (i + 1), t, size=TEXT if i == 0 else SMALL, fill=INK if i == 0 else MUTED)
    return c.png()


def _strip(c: Canvas, x0: float, y0: float, k: float, h: float, faces: dict[str, list[dict]], lines) -> None:
    """A metre of slab or wall: ``faces`` top/bottom -> layers with bars end-on, ``lines`` the crossing
    mesh [(depth from the top, Ø)]."""
    c.rect(x0, y0, x0 + 1000 * k, y0 + h * k, fill=CONCRETE)
    for y in (y0, y0 + h * k):
        c.line([(x0, y), (x0 + 1000 * k, y)], INK, 2.5)
    for x in (x0, x0 + 1000 * k):
        c.line([(x, y0 - 10), (x, y0 + h * k + 10)], MUTED, 1.4, dash=8)
    for depth, phi in lines:
        c.line([(x0, y0 + depth * k), (x0 + 1000 * k, y0 + depth * k)], STEEL, max(phi * k, 2))
    for face, layers in faces.items():
        for q in layers:
            y = q["from_face_mm"] if face == "top" else h - q["from_face_mm"]
            for b in q["bars"]:
                step = b["spacing_mm"]
                x = step / 2 if step <= 200 else step / 4
                while x < 1000:
                    colour = INK if b.get("kind") == "mesh" else RED
                    c.dot(x0 + x * k, y0 + y * k, max(b["diameter_mm"] / 2 * k, 2.4), fill=colour)
                    x += step


def slab_section(s: dict[str, Any]) -> tuple[bytes, str] | None:
    """A metre of deck at its most utilised station (strips) or with the heaviest zone of each face
    (uniform), and what it shows, in words."""
    layers = s.get("layers") or {}
    sd = s.get("strip_design")
    faces: dict[str, list[dict]] = {}
    says: list[str] = []
    h = s.get("thickness_mm")
    if sd:
        rows = [r for r in sd.get("rows") or [] if r.get("station") and r.get("bar_layers")]
        rows = [r for r in rows if r.get("strip") in ("column", "field")]
        if not rows:
            return None
        g = max(rows, key=lambda r: r.get("ratio") or 0.0)
        axis = g["layer"].rsplit("_", 1)[1]
        h = g.get("thickness_mm") or h
        for f in ("top", "bottom"):
            r = next(
                (
                    r
                    for r in rows
                    if r["face"] == f and (r["strip"], r["station"]) == (g["strip"], g["station"])
                ),
                None,
            )
            if r:
                faces[f] = r["bar_layers"]
                says.append(f"{f.capitalize()}: {r['bars']}")
        where = f"{g['strip']} strip, station {g['station'][0]:g} to {g['station'][1]:g} m, the most utilised"
    else:
        axis = "x"
        for f in ("top", "bottom"):
            lay = layers.get(f"{f}_x") or {}
            zones = [z for z in lay.get("zones") or [] if z.get("bar_layers")]
            if zones:
                z = max(zones, key=lambda z: z.get("as_mm2_per_m") or 0)
                faces[f] = z["bar_layers"]
                says.append(f"{f.capitalize()}: {lay['basic']['label']} + {z['label']}")
            elif lay.get("mesh_bar_layers"):
                faces[f] = lay["mesh_bar_layers"]
                says.append(f"{f.capitalize()}: {lay['basic']['label']}")
        where = "with the heaviest zone of each face"
    if not faces or not h:
        return None
    cross = []
    other = "y" if axis == "x" else "x"
    for f in ("top", "bottom"):
        mesh = (layers.get(f"{f}_{other}") or {}).get("mesh_bar_layers") or []
        for q in mesh:
            at = q["from_face_mm"]
            cross.append((at if f == "top" else h - at, q["bars"][0]["diameter_mm"]))
    k = 1.0  # px per mm
    c = Canvas(1180, 70 + h * k + 34 * len(says) + 40)
    _strip(c, 140, 60, k, h, faces, cross)
    _dim(c, 140, 32, 140 + 1000 * k, 32, "1000")
    _dim(c, 116, 60, 116, 60 + h * k, f"{h:g}")
    for i, t in enumerate(says):
        c.text(20, 60 + h * k + 34 * (i + 1) + 6, t, size=TEXT)
    return c.png(), f"bars in {axis.upper()} direction seen end-on, {where}"


def wall_section(d: dict[str, Any]) -> tuple[bytes, str] | None:
    """A metre of diaphragm wall in plan at its governing zone, the front face at the bottom."""
    zones = d.get("zones") or []
    h = d.get("thickness")
    if not zones or not h or not zones[0]["front"].get("d_mm"):
        return None
    z = max(zones, key=lambda z: z["uf"])
    faces, cross, says = {}, [], []
    phi_h = max(q["horizontal"][f]["phi"] for q in zones for f in ("front", "back"))
    for face, side in (("back", "top"), ("front", "bottom")):
        q, hz = z[face], z["horizontal"][face]
        phi, n = q["phi"], int(q.get("layers") or 1)
        first = d["cover"] + phi_h + phi / 2
        pitch = 2 * (h - q["d_mm"] - first) / (n - 1) if n > 1 else 0.0  # the bars' centroid is at d
        faces[side] = [
            {
                "from_face_mm": first + i * pitch,
                "bars": [{"diameter_mm": phi, "spacing_mm": q["spacing"], "kind": "mesh"}],
            }
            for i in range(n)
        ]
        at = d["cover"] + hz["phi"] / 2
        cross.append((at if side == "top" else h - at, hz["phi"]))
        says.append(f"{face.capitalize()}: vertical {q['bars']}, horizontal {hz['bars']}")
    k = min(1.0, 900 / h)
    c = Canvas(180 + 1000 * k, 70 + h * k + 74 + 40)
    c = Canvas(max(c.w, 40 + max(c.width(t, TEXT) for t in says)), c.h)
    _strip(c, 140, 60, k, h, faces, cross)
    _dim(c, 140, 32, 140 + 1000 * k, 32, "1000")
    _dim(c, 116, 60, 116, 60 + h * k, f"{h:g}")
    for i, t in enumerate(says):
        c.text(20, 60 + h * k + 34 * (i + 1) + 6, t, size=TEXT)
    return (
        c.png(),
        f"{z['top']:g} to {z['bottom']:g} m, the governing zone, in plan with the sea face at the bottom",
    )
