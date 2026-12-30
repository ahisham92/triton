"""Issue sheets: the drawings of a section on framed sheets with the office's title column.

A drawings file (``drawings.from_cages``) holds views, each in model mm at its own scale. Here they go on
sheets in paper mm (1 unit = 1 mm on the printed sheet; origin at the sheet's bottom left):

* views are grouped as the office issues them (``view["group"]``: pile layout, slab, piles, beams; any
  other view by its element: bollards with their beam, furniture, approach slab, diaphragm wall), a group
  on sheets of its own, in the office's sheet number order (layout 1xx, slab 2xx, piles 4xx, beams 5xx);
* each view keeps its scale (never shrunk): its items divided by the scale, without the frame and base
  point it carries for CAD (``role``), with its title and caption. Views go left to right in shelves; a
  view with ``stack`` goes under the one before it, in the same column (beside it when that one is a
  tall narrow elevation: a pile's sections make a column beside its elevation);
* a sheet is A1 landscape (or the size picked on the Project tab); a view too big for it gets an A0
  sheet, and one too big for that a longer sheet;
* every sheet has a frame and a right-hand title column: notes, the section's tidal levels, the project,
  the design stage stamp, scale and names, sheet title and sheet number (no revisions, no logos).

``compose`` lays the sheets out (what the .crm carries for Revit: number, title, size and where each
view goes); ``paper_items`` gives everything on one sheet as plain items in paper mm, for the PDF
(``pdfsheets``) and the DXF's sheet layout (``dxf``).
"""

from __future__ import annotations

import math
from typing import Any

from .drawings import GROUPS
from .project import DrawingSettings, ProjectInfo

SIZES = {"A1": (841.0, 594.0), "A0": (1189.0, 841.0)}
LEFT, RIGHT, BOTTOM, TOP = 20.0, 10.0, 10.0, 10.0  # the frame inside the paper edge (binding at the left)
COLUMN_MM = 180.0  # the title column, at the right inside the frame
PAD = 10.0  # the views keep this clear of the frame and the title column
GAP = 20.0  # between views
FONT = 1.2  # Helvetica's size for a text of height h (its capitals ~0.86 h, as CAD text reads)
DROP = ("frame", "bp")  # items for CAD only: the frame round a view and its base point
TALL = 2.5  # a view this many times taller than wide (an elevation) has the views stacked after it beside it

# Sheet groups beyond the ones the drawings name (drawings.GROUPS), and the sheet number blocks.
GROUP_TITLES = {
    **GROUPS,
    "dwall": "DIAPHRAGM WALL REINFORCEMENT DETAILS",
    "approach": "APPROACH SLAB REINFORCEMENT DETAILS",
    "furniture": "QUAY FURNITURE DETAILS",
    "other": "REINFORCEMENT DETAILS",
}
BLOCKS = {
    "layout": 100,
    "slab": 200,
    "dwall": 300,
    "piles": 400,
    "beams": 500,
    "approach": 600,
    "furniture": 700,
    "other": 800,
}
# The results' element lists and the sheet group their drawings go on.
KINDS = {
    "piles": "piles",
    "combi_walls": "piles",
    "beams": "beams",
    "slabs": "slab",
    "diaphragm_walls": "dwall",
    "approach_slabs": "approach",
}
TIDE_NAMES = {
    "HAT": "HIGHEST ASTRONOMICAL TIDE",
    "MHWS": "MEAN HIGH WATER SPRINGS",
    "MHWN": "MEAN HIGH WATER NEAPS",
    "MSL": "MEAN SEA LEVEL",
    "MLWN": "MEAN LOW WATER NEAPS",
    "MLWS": "MEAN LOW WATER SPRINGS",
    "LAT": "LOWEST ASTRONOMICAL TIDE",
    "CD": "CHART DATUM",
}
MONTHS = "JANUARY FEBRUARY MARCH APRIL MAY JUNE JULY AUGUST SEPTEMBER OCTOBER NOVEMBER DECEMBER".split()


# --- grouping -----------------------------------------------------------------------------------------


def kinds_of(results: dict[str, Any] | None) -> dict[str, str]:
    """Each designed element's sheet group, from a section's results."""
    out: dict[str, str] = {}
    for key, group in KINDS.items():
        for e in (results or {}).get(key) or []:
            if isinstance(e, dict) and e.get("element"):
                out.setdefault(e["element"], group)
    return out


def group_of(view: dict[str, Any], kinds: dict[str, str] | None = None) -> str:
    """The sheet group of a view: its own when the drawings name one, else by its element and name."""
    g = view.get("group") or ""
    if g in GROUP_TITLES:
        return g
    el = view.get("element") or ""
    low, name, title = el.lower(), (view.get("name") or "").lower(), (view.get("title") or "").lower()
    if name.endswith(" bollard"):
        return "beams"  # the bollard sections go with the beams, as on the office's 5xx sheets
    if low == "furniture" or "furniture" in name:
        return "furniture"
    if kinds and el in kinds:
        return kinds[el]
    if "approach" in low or "on the ledge" in title:
        return "approach"
    if "diaphragm" in low or "d-wall" in low or "wall section" in title or "plan section" in title:
        return "dwall"
    if "pile sheet" in name or "pile" in low or "combi" in low:
        return "piles"
    if any(w in name for w in (" plan m11", " plan m22", "mesh cut", "shear links")):
        return "slab"
    if "slab" in low or "deck" in low:
        return "slab"
    if "beam" in low:
        return "beams"
    return "other"


# --- boxes and paper items ----------------------------------------------------------------------------


def text_width(text: str, h: float, bold: bool = False) -> float:
    """A text's length on paper (Helvetica, as the PDF writes it), h its height."""
    from reportlab.pdfbase.pdfmetrics import stringWidth

    return stringWidth(pdf_text(text), "Helvetica-Bold" if bold else "Helvetica", FONT * h)


_SWAP = {"φ": "ø", "Φ": "Ø", "≥": ">=", "≤": "<=", "−": "-", "≈": "~", "Δ": "D", "√": "sqrt", "→": "->"}


def pdf_text(text: str) -> str:
    """Text as Helvetica's WinAnsi encoding writes it (ø, Ø, °, ×, ² stay; others spelled out)."""
    t = "".join(_SWAP.get(c, c) for c in str(text))
    return t.encode("cp1252", "replace").decode("cp1252")


def _corners(it: dict[str, Any]) -> list[tuple[float, float]]:
    t = it["type"]
    if t in ("family", "dim"):
        return [p for f in it.get("fallback") or [] for p in _corners(f)]
    if t in ("line", "rect"):
        return [tuple(it["a"]), tuple(it["b"])]
    if t in ("circle", "bar"):
        r = it.get("r", it.get("d", 0) / 2)
        (cx, cy) = it["c"]
        return [(cx - r, cy - r), (cx + r, cy + r)]
    if t == "text":
        h = float(it["h"])
        w = 0.8 * h * len(it["text"])
        if it.get("align") == "center":
            x0 = -w / 2
        elif it.get("align") == "right":
            x0 = -w
        else:
            x0 = 0.0
        a = math.radians(it.get("rot") or 0.0)
        ca, sa = math.cos(a), math.sin(a)
        (x, y) = it["at"]
        return [(x + u * ca - v * sa, y + u * sa + v * ca) for u in (x0, x0 + w) for v in (0.0, h)]
    return []


def box(items: list[dict[str, Any]]) -> list[float] | None:
    """[x0, y0, x1, y1] round the items (text by an estimate of its length, at any angle); None: empty."""
    pts = [p for it in items for p in _corners(it)]
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return [min(xs), min(ys), max(xs), max(ys)]


def _dropped(it: dict[str, Any]) -> bool:
    """For CAD only: a view's frame, its base point and the caption line that says where that is."""
    if it.get("role") in DROP:
        return True
    return it.get("role") == "caption" and it["type"] == "text" and str(it["text"]).startswith("BP = ")


def kept(view: dict[str, Any]) -> list[dict[str, Any]]:
    """A view's items that go on a sheet: all but its CAD frame and base point."""
    return [it for it in view["items"] if not _dropped(it)]


def paper_box(view: dict[str, Any]) -> list[float] | None:
    """A view's extents on paper (mm, about its own origin), without its frame and base point."""
    b = box(kept(view))
    if b is None:
        return None
    s = float(view.get("scale") or 1)
    return [b[0] / s, b[1] / s, b[2] / s, b[3] / s]


def to_paper(items: list[dict[str, Any]], scale: float, ox: float, oy: float) -> list[dict[str, Any]]:
    """Items in model mm at 1:scale as plain items in paper mm, the view's origin at (ox, oy): families
    and dimensions by the plain items they carry, the CAD frame and base point left out."""
    out = []
    s = float(scale or 1)
    for it in items:
        if _dropped(it):
            continue
        if "fallback" in it:
            out += to_paper(it["fallback"], s, ox, oy)
            continue
        n = dict(it)
        for k in ("a", "b", "c", "at"):
            if k in n:
                n[k] = [n[k][0] / s + ox, n[k][1] / s + oy]
        if "r" in n:
            n["r"] = n["r"] / s
        if n["type"] == "bar":
            n["d"] = float(n["d"]) / s
        if n["type"] == "text":
            n["h"] = float(n["h"]) / s
        out.append(n)
    return out


# --- packing ------------------------------------------------------------------------------------------


def area(width: float, height: float) -> tuple[float, float, float, float]:
    """The drawing area of a sheet: x0, y0, x1, y1 in paper mm."""
    return (LEFT + PAD, BOTTOM + PAD, width - RIGHT - COLUMN_MM - PAD, height - TOP - PAD)


def _fits(w: float, h: float, size: tuple[float, float]) -> bool:
    x0, y0, x1, y1 = area(*size)
    return w <= x1 - x0 + 1e-6 and h <= y1 - y0 + 1e-6


def _size_for(w: float, h: float, ladder: list[str]) -> tuple[str, tuple[float, float]]:
    """The smallest sheet a view of w x h mm fits; too big for all: a longer (and taller) sheet."""
    for name in ladder:
        if _fits(w, h, SIZES[name]):
            return name, SIZES[name]
    base = next((SIZES[n] for n in ladder if _fits(1.0, h, SIZES[n])), SIZES[ladder[-1]])
    need_w = w + LEFT + RIGHT + COLUMN_MM + 2 * PAD
    need_h = h + BOTTOM + TOP + 2 * PAD
    return "custom", (max(base[0], math.ceil(need_w / 10) * 10), max(base[1], math.ceil(need_h / 10) * 10))


class _Sheet:
    def __init__(self, size: str, dims: tuple[float, float]) -> None:
        self.size, (self.width, self.height) = size, dims
        self.x0, self.y0, self.x1, self.y1 = area(*dims)
        self.placed: list[tuple[int, float, float, float, float]] = []  # view, left, top, w, h
        self.shelf_top = self.y1
        self.shelf_h = 0.0
        self.cursor = self.x0  # next column's left
        self.col: list[float] | None = None  # current column: left, bottom, width
        self.members: list[tuple[int, float, float, bool]] = []  # view, w, h, stack: as added

    def put(self, i: int, x: float, top: float, w: float, h: float, new_col: bool) -> None:
        self.placed.append((i, x, top, w, h))
        if new_col:
            self.col = [x, top - h, w]
        else:
            assert self.col is not None
            self.col[1], self.col[2] = top - h, max(self.col[2], w)
        self.cursor = max(self.cursor, self.col[0] + self.col[2] + GAP)
        self.shelf_h = max(self.shelf_h, self.shelf_top - (top - h))

    def stack(self, i: int, w: float, h: float) -> bool:
        """Under the view before it, in its column (or a new column beside it when the column is full)."""
        if self.col is None:
            return False
        x, bottom, _ = self.col
        top = bottom - GAP
        if top - h >= self.y0 - 1e-6 and x + w <= self.x1 + 1e-6:
            self.put(i, x, top, w, h, False)
            return True
        return self.beside(i, w, h)

    def beside(self, i: int, w: float, h: float) -> bool:
        """A new column in the current shelf."""
        if self.cursor + w <= self.x1 + 1e-6 and self.shelf_top - h >= self.y0 - 1e-6:
            self.put(i, self.cursor, self.shelf_top, w, h, True)
            return True
        return False

    def below(self, i: int, w: float, h: float) -> bool:
        """A new shelf under the current one."""
        if not self.placed:
            return False
        top = self.shelf_top - self.shelf_h - GAP
        if top - h >= self.y0 - 1e-6 and self.x0 + w <= self.x1 + 1e-6:
            self.shelf_top, self.shelf_h, self.cursor = top, 0.0, self.x0
            self.put(i, self.x0, top, w, h, True)
            return True
        return False

    def add(self, i: int, w: float, h: float, stack: bool) -> bool:
        """The view on this sheet where it goes next, if it fits there. Nothing is stacked under a tall
        narrow view (an elevation): the views stacked after it make a column beside it, as a pile's
        sections sit beside its elevation."""
        if stack and self.members and self.members[-1][2] >= TALL * self.members[-1][1]:
            stack = False
        if not self.placed:
            if not _fits(w, h, (self.width, self.height)):
                return False
            self.put(i, self.x0, self.y1, w, h, True)
        elif not (
            (stack and self.stack(i, w, h)) or (not stack and self.beside(i, w, h)) or self.below(i, w, h)
        ):
            return False
        self.members.append((i, w, h, stack))
        return True


def pack(sizes: list[tuple[float, float, bool]], ladder: list[str] | None = None) -> list[_Sheet]:
    """Views (paper width, height, stack) on sheets: shelves left to right, a stacked view under the one
    before it. A sheet is the smallest in ``ladder`` its views fit: a view too big for the sheet being
    filled makes it the size that view needs, when all of them fit on it; else it starts its own."""
    ladder = ladder or ["A1", "A0"]
    out: list[_Sheet] = []
    for i, (w, h, stack) in enumerate(sizes):
        cur = out[-1] if out else None
        if cur is not None and cur.add(i, w, h, stack):
            continue
        size, dims = _size_for(w, h, ladder)
        if cur is not None and dims[0] * dims[1] > cur.width * cur.height:
            bigger = _Sheet(size, dims)
            if all(bigger.add(*m) for m in [*cur.members, (i, w, h, stack)]):
                out[-1] = bigger
                continue
        new = _Sheet(size, dims)
        new.add(i, w, h, stack)
        out.append(new)
    return out


# --- composing ----------------------------------------------------------------------------------------


def _month(run_at: str | None) -> str:
    """The stamp's month and year: the design's (the drawings show it), else this month."""
    try:
        y, m = int(str(run_at)[:4]), int(str(run_at)[5:7])
        if not 1 <= m <= 12:
            raise ValueError(run_at)
        return f"{MONTHS[m - 1]} {y}"
    except (ValueError, IndexError):
        from . import clock

        now = clock.now()
        return f"{MONTHS[now.month - 1]} {now.year}"


def prefix(info: ProjectInfo, settings: DrawingSettings) -> str:
    """What every sheet number starts with: the Project tab's, else the project number and -SC-."""
    if settings.sheet_prefix.strip():
        return settings.sheet_prefix.strip()
    return f"{info.number.strip()}-SC-" if info.number.strip() else "SC-"


def compose(
    data: dict[str, Any],
    info: ProjectInfo | None = None,
    settings: DrawingSettings | None = None,
    section: str | None = None,
    levels: list[tuple[str, float]] | None = None,
    kinds: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """The sheets of a drawings file: per sheet its number, title, size, where each view goes on it
    (``at``: the view's origin on the paper, mm from the sheet's bottom left; ``box``: its extents) and
    what its title column says (``block``)."""
    info = info or ProjectInfo()
    settings = settings or DrawingSettings()
    section = (data.get("section") or "") if section is None else section
    views = data.get("views") or []
    groups: dict[str, list[int]] = {}
    for i, v in enumerate(views):
        if paper_box(v) is not None:
            groups.setdefault(group_of(v, kinds), []).append(i)
    order = sorted(groups, key=lambda g: (BLOCKS.get(g, 900), groups[g][0]))
    ladder = ["A0"] if settings.sheet_size == "A0" else ["A1", "A0"]
    block = {
        "notes": [n.strip() for n in settings.sheet_notes if n and n.strip()],
        "legend": [[str(n), float(lv)] for n, lv in (levels or [])],
        "project": info.name,
        "project_number": info.number,
        "client": info.client,
        "location": info.location,
        "stage": settings.design_stage,
        "date": _month(data.get("run_at")),
        "scale": "As indicated",
        "drawn": info.designer,
        "designed": info.designer,
        "checked": info.checker,
        "approved": info.approver,
    }
    first = prefix(info, settings)
    out = []
    for g in order:
        idx = groups[g]
        boxes = [paper_box(views[i]) for i in idx]
        sizes = [
            (b[2] - b[0], b[3] - b[1], bool(views[i].get("stack"))) for i, b in zip(idx, boxes, strict=True)
        ]
        sheets = pack(sizes, ladder)
        for n, sh in enumerate(sheets, 1):
            placed = []
            for k, x, top, w, h in sh.placed:
                v, b = views[idx[k]], boxes[k]
                ox, oy = x - b[0], top - b[3]  # the view's top left at (x, top)
                placed.append(
                    {
                        "name": v["name"],
                        "index": idx[k],
                        "scale": v.get("scale"),
                        "at": [round(ox, 2), round(oy, 2)],
                        "box": [round(x, 2), round(top - h, 2), round(x + w, 2), round(top, 2)],
                    }
                )
            title = (
                ["STRUCTURAL"]
                + ([section.upper()] if section else [])
                + [f"{GROUP_TITLES.get(g, g.upper())} - {n}"]
            )
            out.append(
                {
                    "number": f"{first}{BLOCKS.get(g, 900) + n}",
                    "group": g,
                    "title": title,
                    "size": sh.size,
                    "width_mm": sh.width,
                    "height_mm": sh.height,
                    "views": placed,
                    "block": block,
                }
            )
    return out


def paper_items(data: dict[str, Any], sheet: dict[str, Any]) -> list[dict[str, Any]]:
    """Everything on a sheet as plain items in paper mm: the frame and title column, then each view."""
    out = chrome(sheet)
    views = data.get("views") or []
    by_name = {v["name"]: v for v in views}
    for p in sheet["views"]:
        i = p.get("index")
        v = (
            views[i]
            if isinstance(i, int) and i < len(views) and views[i]["name"] == p["name"]
            else by_name.get(p["name"])
        )
        if v is not None:
            out += to_paper(v["items"], v.get("scale") or 1, p["at"][0], p["at"][1])
    return out


# --- the frame and the title column -------------------------------------------------------------------


class _Ink:
    """Items in paper mm on the sheet's layers: "frame" (the frame and the column's rules), "title"
    (its text and thin rules) and "tide" (the tidal bar's level ticks)."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []

    def line(self, a: tuple[float, float], b: tuple[float, float], layer: str = "title") -> None:
        self.items.append({"type": "line", "layer": layer, "a": [a[0], a[1]], "b": [b[0], b[1]]})

    def rect(self, a: tuple[float, float], b: tuple[float, float], layer: str = "title") -> None:
        self.items.append({"type": "rect", "layer": layer, "a": [a[0], a[1]], "b": [b[0], b[1]]})

    def text(
        self, at: tuple[float, float], words: str, h: float, bold: bool = False, align: str = ""
    ) -> None:
        it: dict[str, Any] = {"type": "text", "layer": "title", "at": [at[0], at[1]], "text": words, "h": h}
        if bold:
            it["bold"] = True
        if align:
            it["align"] = align
        self.items.append(it)

    def heading(self, at: tuple[float, float], words: str, h: float = 2.5) -> None:
        """A heading of the column, bold and underlined, as the office's "Notes:"."""
        self.text(at, words, h, bold=True)
        self.line((at[0], at[1] - 0.8), (at[0] + text_width(words, h, True), at[1] - 0.8))


def wrap(words: str, h: float, width: float) -> list[str]:
    """The words in lines no longer than ``width`` mm at text height h."""
    lines: list[str] = []
    cur = ""
    for w in words.split():
        t = f"{cur} {w}".strip()
        if cur and text_width(t, h) > width:
            lines.append(cur)
            cur = w
        else:
            cur = t
    return lines + ([cur] if cur else [])


def _level(v: float) -> str:
    return "0.000" if abs(v) < 5e-4 else f"{v:+.3f}"


def chrome(sheet: dict[str, Any]) -> list[dict[str, Any]]:
    """The sheet's frame and its title column, in paper mm."""
    W, H = float(sheet["width_mm"]), float(sheet["height_mm"])
    b = sheet.get("block") or {}
    ink = _Ink()
    fx0, fy0, fx1, fy1 = LEFT, BOTTOM, W - RIGHT, H - TOP
    ink.rect((0.0, 0.0), (W, H), "title")  # the paper's edge (trim line)
    ink.rect((fx0, fy0), (fx1, fy1), "frame")
    cx0, cx1 = fx1 - COLUMN_MM, fx1
    ink.line((cx0, fy0), (cx0, fy1), "frame")
    x, xr, mid = cx0 + 4.0, cx1 - 4.0, (cx0 + cx1) / 2
    inner = xr - x

    # From the bottom: sheet number, sheet title, scale and names, stamp, project.
    y = fy0
    top = y + 24.0
    ink.heading((x, top - 6.0), "Sheet No.")
    ink.text((mid, y + 7.0), sheet["number"], 4.5, align="center")
    y = top
    ink.line((cx0, y), (cx1, y), "frame")
    lines = sheet.get("title") or []
    top = y + 14.0 + 7.0 * len(lines)
    ink.heading((x, top - 6.0), "Sheet Title")
    for k, words in enumerate(lines):
        ink.text((mid, top - 15.0 - 7.0 * k), words, 4.0, align="center")
    y = top
    ink.line((cx0, y), (cx1, y), "frame")
    rows = [
        ("SCALE:", b.get("scale") or "As indicated"),
        ("DRAWN BY:", b.get("drawn") or ""),
        ("DESIGNED BY:", b.get("designed") or ""),
        ("CHECKED BY:", b.get("checked") or ""),
        ("APPROVED BY:", b.get("approved") or ""),
    ]
    rh = 7.0
    t0 = y + 5.0
    t1 = t0 + rh * len(rows)
    ink.rect((x, t0), (xr, t1))
    for k, (label, value) in enumerate(rows):
        ry = t1 - rh * (k + 1)
        if k:
            ink.line((x, ry + rh), (xr, ry + rh))
        ink.text((x + 2.0, ry + 2.3), label, 2.2)
        ink.text((x + 36.0, ry + 2.3), value, 2.2)
    ink.line((x + 34.0, t0), (x + 34.0, t1))
    y = t1 + 5.0
    # The stamp: the design stage and the month.
    sw, sh = 120.0, 26.0
    ink.rect((mid - sw / 2, y), (mid + sw / 2, y + sh))
    ink.text((mid, y + sh - 11.0), b.get("stage") or "", 5.0, align="center")
    ink.text((mid, y + 6.0), b.get("date") or "", 3.0, align="center")
    y += sh + 6.0
    ink.line((cx0, y), (cx1, y), "frame")
    # The project.
    proj: list[tuple[str, float]] = []
    for words in wrap(b.get("project") or "", 3.5, inner)[:4]:
        proj.append((words, 3.5))
    extra = [(f"Client: {b['client']}", 2.5)] if b.get("client") else []
    extra += [(f"Location: {b['location']}", 2.5)] if b.get("location") else []
    num = b.get("project_number") or ""
    height = 12.0 + 5.5 * len(proj) + (10.0 if num else 0.0) + 4.5 * len(extra) + 3.0
    top = y + height
    ink.heading((x, top - 6.0), "Project:")
    ty = top - 13.0
    for words, h in proj:
        ink.text((mid, ty), words, h, align="center")
        ty -= 5.5
    if num:
        ty -= 3.0
        ink.rect((x, ty - 2.5), (xr, ty + 4.5))
        ink.line((x + 34.0, ty - 2.5), (x + 34.0, ty + 4.5))
        ink.text((x + 2.0, ty), "Project No.:", 2.2)
        ink.text((x + 36.0, ty), num, 2.2)
        ty -= 7.0
    for words, h in extra:
        ty -= 1.0
        for part in wrap(words, h, inner):
            ink.text((x, ty), part, h)
            ty -= 4.0
    y = top
    ink.line((cx0, y), (cx1, y), "frame")
    floor = y + 4.0  # the notes and the legend stay above this

    # From the top: notes, then the legend.
    ty = fy1 - 7.0
    notes = b.get("notes") or []
    if notes:
        ink.heading((x, ty), "Notes:")
        ty -= 7.0
        nh, pitch = 2.0, 3.3
        for k, note in enumerate(notes, 1):
            parts = wrap(note, nh, inner - 9.0)
            if ty - pitch * (len(parts) - 1) < floor:
                break
            ink.text((x + 1.0, ty), f"{k}.", nh)
            for part in parts:
                ink.text((x + 9.0, ty), part, nh)
                ty -= pitch
            ty -= 1.4
        ty -= 3.0
    legend = b.get("legend") or []
    if legend:
        ink.items += _legend(legend, x, cx0, cx1, ty, floor)
    return ink.items


def _legend(
    levels: list[list[Any]], x: float, cx0: float, cx1: float, top: float, floor: float
) -> list[dict[str, Any]]:
    """The section's tidal levels as the office's tidal bar: a tick at each level, its name to the left
    and the level to the right, the names spelled out under it. Nothing when it does not fit."""
    ink = _Ink()
    lv = sorted(((str(n), float(v)) for n, v in levels), key=lambda t: -t[1])
    keys = [f"{n}: {TIDE_NAMES[n.upper()]}" for n, _ in lv if n.upper() in TIDE_NAMES]
    th, pitch = 2.0, 3.4
    bar = max(24.0, pitch * (len(lv) - 1))
    need = 10.0 + bar + 9.0 + 3.0 * len(keys) + 2.0
    if top - need < floor:
        return []
    ink.line((cx0, top + 3.0), (cx1, top + 3.0), "frame")
    ty = top - 4.0
    ink.heading((x, ty), "Legend:")
    ax = cx0 + 60.0
    y0 = ty - 8.0  # the highest level
    hi, lo = lv[0][1], lv[-1][1]
    span = (hi - lo) or 1.0
    ticks = [y0 - bar * (hi - v) / span for _, v in lv]
    # Label middles a pitch apart at least, as near their tick as that allows (spread both ways).
    mids = list(ticks)
    for _ in range(len(mids)):
        for k in range(1, len(mids)):
            short = pitch - (mids[k - 1] - mids[k])
            if short > 1e-6:
                mids[k - 1] += short / 2
                mids[k] -= short / 2
    ink.line((ax, y0 + 3.0), (ax, y0 - bar - 3.0))
    for (name, v), t, m in zip(lv, ticks, mids, strict=True):
        ink.line((ax - 6.0, t), (ax + 6.0, t), "tide")
        ink.line((ax - 6.0, t), (ax - 9.0, m))
        ink.line((ax + 6.0, t), (ax + 9.0, m))
        base = m - 0.43 * th  # the capitals' middle on the connector
        ink.text((ax - 10.0, base), name, th, align="right")
        ink.text((ax + 10.0, base), _level(v), th)
    ty = y0 - bar - 7.0
    ink.text((ax, ty), "TIDAL BAR (m CD)", th, align="center")
    ty -= 5.0
    for words in keys:
        ink.text((x, ty), words, 1.8)
        ty -= 3.0
    return ink.items
