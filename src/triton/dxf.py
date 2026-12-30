"""Triton drawings as an AutoCAD DXF (R12, ASCII): opens in any AutoCAD, and in Revit with Import CAD.

Two layouts:

* ``sheets`` (the drawings route's default): the issue sheets (``sheets.compose``) side by side in model
  space, in paper mm (1 unit = 1 mm on the printed sheet), each with its frame and title column and its
  views at their own scales, as the PDF has them;
* ``model``: each view where the drawings file puts it (``at``: a row per element), at 1:1 in mm, with the
  frame and base point it carries for copying.

Every bar size has its own layer (named on the Project tab); cut bars are filled dots (a donut), bars
and links along the view are lines, circles or closed polylines. Office Revit families and dimensions
are drawn as the plain items they carry (``fallback``). Grid lines are drawn CENTER and hidden lines
DASHED (R12 has no line weights: thin and thick read by colour).
"""

from __future__ import annotations

from typing import Any

GAP_MM = 3000.0
ROW_WIDTH_MM = 120_000.0  # start a new row of views past this width

SHEET_GAP_MM = 100.0  # between sheets in the sheet layout (paper mm)

# AutoCAD colour per bar size, so the sizes read apart at a glance.
_COLOURS = {8: 8, 10: 30, 12: 40, 14: 50, 16: 3, 20: 4, 25: 5, 28: 6, 32: 1, 40: 200}
# Colour of the other layer keys (any other key: 7, white).
KEY_COLOURS = {
    "concrete": 7,
    "zones": 9,
    "spiral": 8,
    "grid": 8,
    "hidden": 7,
    "title": 7,
    "frame": 7,
    "tide": 1,
}
LINETYPES = {"grid": "CENTER", "hidden": "DASHED"}
# Layer names of the sheet's own keys, where the Project tab names none.
SHEET_LAYERS = {"frame": "TRITON-SHEET", "title": "TRITON-TITLE", "tide": "TRITON-TIDE"}
# R12 line patterns (paper mm; the model layout scales them by $LTSCALE).
_PATTERNS = {
    "DASHED": ("Dashed __ __ __", [4.0, -2.0]),
    "CENTER": ("Center ____ _ ____ _", [12.0, -2.0, 2.0, -2.0]),
}


def _pairs(out: list[str], *codes: tuple[int, Any]) -> None:
    for code, value in codes:
        if isinstance(value, float):
            value = f"{value:.3f}"
        out.append(f"{code:>3}")
        out.append(str(value))


def _cad_text(text: str) -> str:
    """Text as AutoCAD R12 reads it: Ø as %%c, other non-ASCII spelled out."""
    t = (
        text[:250]
        .replace("Ø", "%%c")
        .replace("ø", "%%c")
        .replace("×", "x")
        .replace("·", "-")
        .replace("–", "-")
        .replace("°", "%%d")
    )
    return t.encode("ascii", "replace").decode("ascii")


def _cad_name(name: str) -> str:
    """A layer name R12 accepts: letters, digits, $ - _ only, upper case, at most 31 characters (a space
    in a name, as in "T32-Reinforcement Section", stops AutoCAD reading the file)."""
    out = "".join(c if c.isascii() and (c.isalnum() or c in "$-_") else "_" for c in name.strip().upper())
    return out[:31] or "0"


def placements(views: list[dict[str, Any]]) -> list[tuple[float, float]]:
    """Where each view's own origin goes in model space: its ``at``, else views side by side, rows
    downward."""
    if views and all(v.get("at") for v in views):
        return [(v["at"][0], v["at"][1]) for v in views]
    out = []
    x = 0.0
    y = 0.0
    row_h = 0.0
    for v in views:
        x0, y0, x1, y1 = v["box"]
        w, h = x1 - x0, y1 - y0
        if x > 0 and x + w > ROW_WIDTH_MM:
            x, y, row_h = 0.0, y - row_h - GAP_MM * 2, 0.0
        out.append((x - x0, y - y1))  # the view's top left at (x, y)
        x += w + GAP_MM
        row_h = max(row_h, h)
    return out


def _keys(items: list[dict[str, Any]], out: set[str]) -> set[str]:
    for it in items:
        out.add(it["layer"])
        _keys(it.get("fallback") or [], out)
    return out


def to_dxf(data: dict[str, Any], layout: str = "model") -> str:
    """The drawings as DXF text: ``layout`` "model" (each view 1:1 in mm where the file puts it) or
    "sheets" (the issue sheets side by side in paper mm)."""
    if layout == "sheets":
        from . import sheets as sheets_mod

        placed: list[tuple[list[dict[str, Any]], float, float]] = []
        x = 0.0
        for sh in data.get("sheets") or sheets_mod.compose(data):
            placed.append((sheets_mod.paper_items(data, sh), x, 0.0))
            x += float(sh["width_mm"]) + SHEET_GAP_MM
        ltscale = 1.0
    else:
        placed = [
            (v["items"], dx, dy) for v, (dx, dy) in zip(data["views"], placements(data["views"]), strict=True)
        ]
        ltscale = float(data.get("view_scale") or 50)
    known = data.get("layers") or {}
    keys = set(known)
    for items, _, _ in placed:
        _keys(items, keys)
    layers: dict[str, str] = {}
    table: dict[str, tuple[int, str]] = {}  # layer name: colour, line type
    for k in sorted(keys):
        v = known.get(k) or {}
        name = _cad_name(v.get("cad_layer") or SHEET_LAYERS.get(k) or k)
        layers[k] = name
        if k.startswith("bar-"):
            d = v.get("diameter_mm")
            if d is None:
                try:
                    d = int(k[4:])
                except ValueError:
                    d = None
            colour = _COLOURS.get(d, 2)
        else:
            colour = KEY_COLOURS.get(k, 7)
        table.setdefault(name, (colour, LINETYPES.get(k, "CONTINUOUS")))
    out: list[str] = []
    _pairs(out, (0, "SECTION"), (2, "HEADER"), (9, "$ACADVER"), (1, "AC1009"), (9, "$LTSCALE"), (40, ltscale))
    _pairs(out, (0, "ENDSEC"))
    _pairs(out, (0, "SECTION"), (2, "TABLES"))
    _pairs(out, (0, "TABLE"), (2, "LTYPE"), (70, 1 + len(_PATTERNS)))
    _pairs(out, (0, "LTYPE"), (2, "CONTINUOUS"), (70, 0), (3, "Solid line"), (72, 65), (73, 0), (40, 0.0))
    for lt, (words, dashes) in _PATTERNS.items():
        _pairs(
            out,
            (0, "LTYPE"),
            (2, lt),
            (70, 0),
            (3, words),
            (72, 65),
            (73, len(dashes)),
            (40, float(sum(abs(d) for d in dashes))),
            *[(49, float(d)) for d in dashes],
        )
    _pairs(out, (0, "ENDTAB"))
    _pairs(out, (0, "TABLE"), (2, "LAYER"), (70, len(table) + 1))
    _pairs(out, (0, "LAYER"), (2, "0"), (70, 0), (62, 7), (6, "CONTINUOUS"))
    for name, (colour, lt) in table.items():
        if name != "0":
            _pairs(out, (0, "LAYER"), (2, name), (70, 0), (62, colour), (6, lt))
    _pairs(out, (0, "ENDTAB"))
    _pairs(out, (0, "TABLE"), (2, "STYLE"), (70, 1))
    _pairs(
        out,
        (0, "STYLE"),
        (2, "STANDARD"),
        (70, 0),
        (40, 0.0),
        (41, 1.0),
        (50, 0.0),
        (71, 0),
        (42, 2.5),
        (3, "txt"),
        (4, ""),
    )
    _pairs(out, (0, "ENDTAB"))
    _pairs(out, (0, "ENDSEC"))
    _pairs(out, (0, "SECTION"), (2, "ENTITIES"))
    for items, dx, dy in placed:
        _entities(out, items, layers, dx, dy)
    _pairs(out, (0, "ENDSEC"), (0, "EOF"))
    return "\r\n".join(out) + "\r\n"


def _entities(
    out: list[str], items: list[dict[str, Any]], layers: dict[str, str], dx: float, dy: float
) -> None:
    for it in items:
        if "fallback" in it:
            _entities(out, it["fallback"], layers, dx, dy)
        else:
            _entity(out, it, layers.get(it["layer"], _cad_name(it["layer"])), dx, dy)


def _entity(out: list[str], it: dict[str, Any], layer: str, dx: float, dy: float) -> None:
    t = it["type"]
    if t == "line":
        (ax, ay), (bx, by) = it["a"], it["b"]
        _pairs(
            out,
            (0, "LINE"),
            (8, layer),
            (10, ax + dx),
            (20, ay + dy),
            (30, 0.0),
            (11, bx + dx),
            (21, by + dy),
            (31, 0.0),
        )
    elif t == "circle":
        (cx, cy), r = it["c"], it["r"]
        _pairs(out, (0, "CIRCLE"), (8, layer), (10, cx + dx), (20, cy + dy), (30, 0.0), (40, float(r)))
    elif t == "rect":
        (ax, ay), (bx, by) = it["a"], it["b"]
        _polyline(
            out,
            layer,
            [(ax + dx, ay + dy), (bx + dx, ay + dy), (bx + dx, by + dy), (ax + dx, by + dy)],
            0.0,
            0.0,
        )
    elif t == "bar":
        # A filled dot as AutoCAD's DONUT draws it: two half circles of width r about radius r/2.
        (cx, cy), d = it["c"], float(it["d"])
        r = d / 2
        _polyline(out, layer, [(cx + dx - r / 2, cy + dy), (cx + dx + r / 2, cy + dy)], r, 1.0)
    elif t == "text":
        (x, y) = it["at"]
        align = {"center": 1, "right": 2}.get(it.get("align") or "", 0)
        _pairs(
            out,
            (0, "TEXT"),
            (8, layer),
            (10, x + dx),
            (20, y + dy),
            (30, 0.0),
            (40, float(it["h"])),
            (1, _cad_text(it["text"])),
            *([(50, float(it["rot"]))] if it.get("rot") else []),
            *([(72, align), (11, x + dx), (21, y + dy), (31, 0.0)] if align else []),
        )


def _polyline(out: list[str], layer: str, pts: list[tuple[float, float]], width: float, bulge: float) -> None:
    _pairs(out, (0, "POLYLINE"), (8, layer), (66, 1), (10, 0.0), (20, 0.0), (30, 0.0), (70, 1))
    if width:
        _pairs(out, (40, width), (41, width))
    for x, y in pts:
        _pairs(out, (0, "VERTEX"), (8, layer), (10, x), (20, y), (30, 0.0))
        if bulge:
            _pairs(out, (42, bulge))
    _pairs(out, (0, "SEQEND"), (8, layer))
