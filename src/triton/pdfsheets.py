"""The issue sheets as a PDF: one page per sheet (``sheets.compose``), vector, at the sheet's true size.

Opens on a phone or prints to scale. Line weights go by layer as the office plots them (frame 0.5 mm,
concrete 0.35, bars 0.25, dimensions, zones, grid and spiral 0.13 in grey), each bar size in its own
colour (as the DXF's layers), cut bars as filled dots, text in Helvetica with its capitals at the text's
height on paper, condensed to the length the drawings reckon (as the DXF's text).
"""

from __future__ import annotations

import io
from typing import Any

from . import sheets as sheets_mod

# Bar colours as the DXF's AutoCAD colours (dxf._COLOURS), darkened where they would not read on white.
ACI_RGB = {
    1: (0.88, 0.0, 0.0),  # red
    2: (0.62, 0.52, 0.0),  # yellow
    3: (0.0, 0.58, 0.0),  # green
    4: (0.0, 0.58, 0.72),  # cyan
    5: (0.0, 0.0, 0.95),  # blue
    6: (0.75, 0.0, 0.75),  # magenta
    7: (0.0, 0.0, 0.0),  # white: black on paper
    8: (0.45, 0.45, 0.45),
    9: (0.6, 0.6, 0.6),
    30: (0.95, 0.45, 0.0),  # orange
    40: (0.8, 0.58, 0.0),  # gold
    50: (0.65, 0.6, 0.0),  # yellow
    200: (0.5, 0.0, 0.75),  # purple
}
GREY = (0.45, 0.45, 0.45)
LIGHT = (0.62, 0.62, 0.62)
BLACK = (0.0, 0.0, 0.0)
# Layer key: colour, line weight (mm), dash pattern (mm).
STYLES: dict[str, tuple[tuple[float, float, float], float, list[float] | None]] = {
    "frame": (BLACK, 0.5, None),
    "title": (BLACK, 0.18, None),
    "tide": (ACI_RGB[1], 0.35, None),
    "concrete": (BLACK, 0.35, None),
    "zones": (GREY, 0.13, None),
    "dims": (GREY, 0.13, None),
    "grid": (GREY, 0.13, [8.0, 1.5, 1.5, 1.5]),
    "spiral": (LIGHT, 0.13, None),
    "hidden": (GREY, 0.18, [2.0, 1.0]),
    "text": (BLACK, 0.13, None),
    "furniture": ((0.1, 0.25, 0.6), 0.25, None),
    "anchors": ((0.6, 0.1, 0.1), 0.25, None),
}
DEFAULT = (BLACK, 0.18, None)
SOLID_CIRCLES = {"grid"}  # the grid's bubbles are solid, its lines dash-dot
MIN_DOT_MM = 0.35  # a cut bar's dot is never smaller than this on paper


def bar_colour(key: str) -> tuple[float, float, float]:
    from .dxf import _COLOURS

    try:
        d = int(key[4:])
    except ValueError:
        return ACI_RGB[2]
    return ACI_RGB.get(_COLOURS.get(d, 2), ACI_RGB[2])


def style(key: str, kind: str = "line") -> tuple[tuple[float, float, float], float, list[float] | None]:
    """A layer's pen: colour, line weight (mm) and dashes; a circle on the grid (a bubble) solid."""
    if key.startswith("bar-"):
        return bar_colour(key), 0.25, None
    colour, width, dash = STYLES.get(key, DEFAULT)
    if kind == "circle" and key in SOLID_CIRCLES:
        dash = None
    return colour, width, dash


def to_pdf(data: dict[str, Any], sheets: list[dict[str, Any]] | None = None) -> bytes:
    """Every sheet of a drawings file as a page of one PDF."""
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    sheets = sheets if sheets is not None else (data.get("sheets") or sheets_mod.compose(data))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pageCompression=1)
    title = " - ".join(str(x) for x in (data.get("project"), data.get("section")) if x) or "Triton"
    c.setTitle(f"{title}: reinforcement drawings")
    c.setAuthor("Triton")
    c.setCreator("Triton")
    if not sheets:
        c.setPageSize((420 * mm, 297 * mm))
        c.setFont("Helvetica", 12)
        c.drawString(20 * mm, 270 * mm, "Nothing to draw.")
        c.showPage()
    for k, sh in enumerate(sheets):
        c.setPageSize((float(sh["width_mm"]) * mm, float(sh["height_mm"]) * mm))
        c.saveState()
        c.scale(mm, mm)  # everything below in paper mm
        c.setLineCap(1)
        c.setLineJoin(1)
        _draw(c, sheets_mod.paper_items(data, sh))
        c.restoreState()
        c.bookmarkPage(f"sheet{k}")
        c.addOutlineEntry(f"{sh['number']}  {sh['title'][-1]}", f"sheet{k}", level=0)
        c.showPage()
    c.save()
    return buf.getvalue()


def _draw(c: Any, items: list[dict[str, Any]]) -> None:
    cur: tuple[Any, ...] | None = None

    def pen(key: str, kind: str = "line") -> tuple[float, float, float]:
        nonlocal cur
        colour, width, dash = style(key, kind)
        want = (colour, width, tuple(dash or ()))
        if want != cur:
            c.setStrokeColorRGB(*colour)
            c.setLineWidth(width)
            c.setDash(list(dash) if dash else [])
            cur = want
        return colour

    for it in items:
        t = it["type"]
        key = it.get("layer") or ""
        if it.get("role") == "trim":
            continue  # the paper's corners: a PDF page is the paper
        if t == "line":
            pen(key)
            (ax, ay), (bx, by) = it["a"], it["b"]
            c.line(ax, ay, bx, by)
        elif t == "rect":
            pen(key)
            (ax, ay), (bx, by) = it["a"], it["b"]
            c.rect(min(ax, bx), min(ay, by), abs(bx - ax), abs(by - ay), stroke=1, fill=0)
        elif t == "circle":
            pen(key, "circle")
            (cx, cy) = it["c"]
            c.circle(cx, cy, float(it["r"]), stroke=1, fill=0)
        elif t == "bar":
            colour = pen(key)
            c.setFillColorRGB(*colour)
            (cx, cy) = it["c"]
            c.circle(cx, cy, max(float(it["d"]), MIN_DOT_MM) / 2, stroke=0, fill=1)
        elif t == "text":
            _text(c, it)


def _text(c: Any, it: dict[str, Any]) -> None:
    from reportlab.pdfbase.pdfmetrics import stringWidth

    words = sheets_mod.pdf_text(it["text"])
    if not words.strip():
        return
    h = float(it["h"])
    colour = style(it.get("layer") or "text")[0] if it.get("layer") == "tide" else BLACK
    font = "Helvetica-Bold" if it.get("bold") else "Helvetica"
    size = sheets_mod.FONT * h  # the capitals h high
    width = sheets_mod.CONDENSE * stringWidth(words, font, size)
    x0 = {"center": -width / 2, "right": -width}.get(it.get("align") or "", 0.0)
    (x, y) = it["at"]
    c.saveState()
    c.translate(x, y)
    if it.get("rot"):
        c.rotate(float(it["rot"]))
    t = c.beginText(x0, 0.0)
    t.setFont(font, size)
    t.setHorizScale(100.0 * sheets_mod.CONDENSE)
    t.setFillColorRGB(*colour)
    t.textOut(words)
    c.drawText(t)
    c.restoreState()
