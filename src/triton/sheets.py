"""Issue sheets: the drawings of a section on framed sheets with the office's title column.

A drawings file (``drawings.from_cages``) holds views, each in model mm at its own scale. Here they go on
sheets in paper mm (1 unit = 1 mm on the printed sheet; origin at the sheet's bottom left):

* views are grouped as the office issues them (``view["group"]``: pile layout, slab, piles, beams; any
  other view by its element: bollards with their beam, furniture, approach slab, diaphragm wall), a group
  on sheets of its own, in the office's sheet number order (layout 1xx, slab 2xx, piles 4xx, beams 5xx);
* each view keeps its scale (never shrunk): its items divided by the scale, without the frame and base
  point it carries for CAD (``role``), with its title and caption;
* a view and the views stacked after it (``stack``) stay together on one sheet: each under the one before
  it, or in a column beside it when it is wider than that one or that one is a tall narrow elevation,
  a new column when the column is full; on the pile sheets the sections always make a column beside
  their elevation, as on the office's SC-401;
* views go on the first sheet of their group with room for them, top left first, filling the space left
  beside and under the views already there; then the views of each sheet are spread over its drawing area
  (rows and columns kept) and centred;
* a sheet is A1 landscape (or the size picked on the Project tab); a view too big for it gets an A0 sheet,
  and one too big for that a longer sheet. A group goes on A0 sheets when that takes less paper;
* every sheet has a frame and a right-hand title column: notes, the section's tidal levels, the project,
  the design stage stamp, scale and names, sheet title and sheet number (no revisions, no logos).

Text is measured as both writers draw it: Helvetica with its capitals at the text's height, condensed
(the PDF), and AutoCAD's txt font at the DXF's width factor; a box or a line of the title column takes
the wider of the two.

``compose`` lays the sheets out (what the .crm carries for Revit: number, title, size and where each
view goes); ``paper_items`` gives everything on one sheet as plain items in paper mm, for the PDF
(``pdfsheets``) and the DXF's sheet layout (``dxf``).
"""

from __future__ import annotations

import copy
import math
import re
from typing import Any

from .drawings import GROUPS
from .dxf import TEXT_WIDTH
from .project import DrawingSettings, ProjectInfo

SIZES = {"A1": (841.0, 594.0), "A0": (1189.0, 841.0)}
LEFT, RIGHT, BOTTOM, TOP = 20.0, 10.0, 10.0, 10.0  # the frame inside the paper edge (binding at the left)
COLUMN_MM = 180.0  # the title column, at the right inside the frame
PAD = 10.0  # the views keep this clear of the frame and the title column
GAP = 20.0  # between views
MARGIN = 10.0  # spread views keep this much more clear of the drawing area's edges
SPREAD = 3.0  # spreading moves views at most this many times further apart
FONT = 1 / 0.718  # Helvetica's size for a text of height h: its capitals h high, as CAD text reads
CONDENSE = 0.86  # and its width (the PDF's horizontal scale): about AutoCAD's txt at the DXF's width
CAD_CHAR = 1.0  # AutoCAD's txt font: a character about as wide as the text is high (at width factor 1)
DROP = ("frame", "bp")  # items for CAD only: the frame round a view and its base point
TALL = 2.5  # a view this many times taller than wide (an elevation) has the views stacked after it beside it
WIDER = 1.1  # a stacked view this much wider than the one before it goes beside it, not under it
BESIDE = {"piles"}  # groups whose views stacked after a taller first one make a column beside it (SC-401)
TOGETHER = {"slab"}  # groups whose views of one element (a corner's part) stay together, in order (_pack)
EPS = 1e-6
ROW_MM = 40.0  # spots this much lower (at most half the view's height) still read as the same row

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


# --- text, boxes and paper items ----------------------------------------------------------------------

_SWAP = {"φ": "ø", "Φ": "Ø", "≥": ">=", "≤": "<=", "−": "-", "≈": "~", "Δ": "D", "√": "sqrt", "→": "->"}


def pdf_text(text: str) -> str:
    """Text as Helvetica's WinAnsi encoding writes it (ø, Ø, °, ×, ² stay; others spelled out)."""
    t = "".join(_SWAP.get(c, c) for c in str(text))
    return t.encode("cp1252", "replace").decode("cp1252")


def pdf_width(text: str, h: float, bold: bool = False) -> float:
    """A text's length in the PDF: Helvetica, capitals h high, condensed."""
    from reportlab.pdfbase.pdfmetrics import stringWidth

    return CONDENSE * stringWidth(pdf_text(text), "Helvetica-Bold" if bold else "Helvetica", FONT * h)


def cad_width(text: str, h: float) -> float:
    """A text's length in the DXF: AutoCAD's txt font at the width factor the DXF writes."""
    return CAD_CHAR * TEXT_WIDTH * h * len(pdf_text(text))


def text_width(text: str, h: float, bold: bool = False) -> float:
    """A text's length on paper, h its height: the wider of the PDF's and the DXF's."""
    return max(pdf_width(text, h, bold), cad_width(text, h))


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
        w = text_width(it["text"], h, bool(it.get("bold")))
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
    """[x0, y0, x1, y1] round the items (text as wide as the wider writer draws it, at any angle);
    None: empty."""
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


def _inside(a: list[float], b: list[float]) -> bool:
    return a[0] >= b[0] - EPS and a[1] >= b[1] - EPS and a[2] <= b[2] + EPS and a[3] <= b[3] + EPS


Member = tuple[int, float, float, bool]  # view, paper width, height, stack


class _Sheet:
    """A sheet being filled: the views on it (``placed``: view, left, top, width, height), the views in
    the order they came (``members``: a view and the ones stacked after it) and the free space left.

    The free space is the largest empty rectangles of the drawing area (MaxRects), each view taking its
    rectangle and the gap at its right and under it; the area is a gap wider and lower for that."""

    def __init__(self, size: str, dims: tuple[float, float], beside: bool = False) -> None:
        self.size, (self.width, self.height) = size, dims
        self.beside = beside  # a block's second view beside its first when that is taller (an elevation)
        self.x0, self.y0, self.x1, self.y1 = area(*dims)
        self.free: list[list[float]] = [[self.x0, self.y0 - GAP, self.x1 + GAP, self.y1]]
        self.placed: list[tuple[int, float, float, float, float]] = []
        self.members: list[list[Member]] = []
        self.heads: list[tuple[float, float]] = []  # each block's first view: its left and top

    def fits(self, x: float, top: float, w: float, h: float) -> bool:
        r = [x, top - h - GAP, x + w + GAP, top]
        return any(_inside(r, f) for f in self.free)

    def spots(self, w: float, h: float) -> list[tuple[float, float]]:
        """Where a view of w x h can go (its top left): first where it lines up with a row (its top with
        the top of the area or of a block on the sheet) or a column (its left with theirs), then
        anywhere free; each top first, then left first."""
        tops = [self.y1] + [t for _, t in self.heads]
        lefts = [self.x0] + [x for x, _ in self.heads]
        need_w, need_h = w + GAP - EPS, h + GAP - EPS
        found: set[tuple[float, float]] = set()
        for f in self.free:
            if f[2] - f[0] < need_w or f[3] - f[1] < need_h:
                continue
            found.add((f[0], f[3]))
            found.update((f[0], t) for t in tops if t <= f[3] + EPS and t - need_h >= f[1])
            found.update((x, f[3]) for x in lefts if x >= f[0] - EPS and x + need_w <= f[2])
        spots = {(round(x, 6), round(t, 6)) for x, t in found}

        def level(p: tuple[float, float]) -> bool:
            return any(abs(p[1] - t) < 1e-3 for t in tops)

        def lined(p: tuple[float, float]) -> bool:
            return level(p) or any(abs(p[0] - x) < 1e-3 for x in lefts)

        out: list[tuple[float, float]] = []
        tol = min(0.5 * h, ROW_MM)
        for part in ([p for p in spots if lined(p)], [p for p in spots if not lined(p)]):
            while part:  # reading order: the top one, or one left of it about as high (level with a row)
                t = max(p[1] for p in part)
                p = min((p for p in part if p[1] >= t - tol), key=lambda p: (p[0], not level(p), -p[1]))
                out.append(p)
                part.remove(p)
        return out

    def put(self, i: int, x: float, top: float, w: float, h: float) -> None:
        r = [x, top - h - GAP, x + w + GAP, top]
        cut: list[list[float]] = []
        for f in self.free:
            if r[0] >= f[2] - EPS or r[2] <= f[0] + EPS or r[1] >= f[3] - EPS or r[3] <= f[1] + EPS:
                cut.append(f)
                continue
            if r[0] > f[0] + EPS:
                cut.append([f[0], f[1], r[0], f[3]])
            if r[2] < f[2] - EPS:
                cut.append([r[2], f[1], f[2], f[3]])
            if r[1] > f[1] + EPS:
                cut.append([f[0], f[1], f[2], r[1]])
            if r[3] < f[3] - EPS:
                cut.append([f[0], r[3], f[2], f[3]])
        self.free = [
            f
            for k, f in enumerate(cut)
            if not any(j != k and _inside(f, g) and (j < k or not _inside(g, f)) for j, g in enumerate(cut))
        ]
        self.placed.append((i, x, top, w, h))

    def add(self, members: list[Member]) -> bool:
        """A view and the views stacked after it, all on this sheet (or none): the first where it goes
        first (top left), each next one under the one before it, beside it or in the column's next."""
        i0, w0, h0, _ = members[0]
        for x, top in self.spots(w0, h0):
            trial = copy.deepcopy(self)
            trial.put(i0, x, top, w0, h0)
            if trial._stacked(members[1:], (x, top, w0, h0)):
                self.free, self.placed = trial.free, trial.placed
                self.members.append(list(members))
                self.heads.append((x, top))
                return True
        return False

    def _stacked(self, rest: list[Member], head: tuple[float, float, float, float]) -> bool:
        prev = head
        ctop, cright = head[1], head[0] + head[2]  # the column: its top and right
        for i, w, h, _ in rest:
            px, ptop, pw, ph = prev
            if (self.beside and prev is head and ph > 1.5 * h) or ph >= TALL * pw or w > WIDER * pw:
                tries = [(px + pw + GAP, ptop, True)]  # a column beside it, level with its top
            else:
                tries = [(px, ptop - ph - GAP, False)]  # under it
            tries.append((cright + GAP, ctop, True))  # the column is full: the next one
            got = next(((x, t, new) for x, t, new in tries if self.fits(x, t, w, h)), None)
            if got is None:
                spots = self.spots(w, h)
                if not spots:
                    return False
                got = (spots[0][0], spots[0][1], True)
            x, top, new = got
            self.put(i, x, top, w, h)
            if new:
                ctop, cright = top, x + w
            else:
                cright = max(cright, x + w)
            prev = (x, top, w, h)
        return True

    def spread(self) -> None:
        """The views over the drawing area: each view with the ones stacked after it as one block, the
        blocks' distances from the top left grown alike (rows and columns stay lined up) until the gaps
        between neighbours are as wide as the margins left (at most ``SPREAD`` times), the whole
        centred."""
        at = {i: [x, top, w, h] for i, x, top, w, h in self.placed}
        blocks = [[m[0] for m in ms if m[0] in at] for ms in self.members]
        blocks = [b for b in blocks if b]
        if not blocks:
            return

        def extent(ids: list[int], pos: dict[int, list[float]]) -> list[float]:
            return [
                min(pos[i][0] for i in ids),
                min(pos[i][1] - pos[i][3] for i in ids),
                max(pos[i][0] + pos[i][2] for i in ids),
                max(pos[i][1] for i in ids),
            ]

        boxes = [extent(b, at) for b in blocks]
        left, top = min(b[0] for b in boxes), max(b[3] for b in boxes)
        across = [(b[0] - left, b[2] - left) for b in boxes]  # from the left
        down = [(top - b[3], top - b[1]) for b in boxes]  # from the top
        kx = _balanced(across, down, self.x1 - self.x0)
        ky = _balanced(down, across, self.y1 - self.y0)
        owner = {i: k for k, b in enumerate(blocks) for i in b}
        for t in (1.0, 0.75, 0.5, 0.25, 0.0):  # less where a block would come too near another
            fx, fy = 1 + (kx - 1) * t, 1 + (ky - 1) * t
            moves = [((b[0] - left) * (fx - 1), -(top - b[3]) * (fy - 1)) for b in boxes]
            pos = {
                i: [p[0] + moves[owner[i]][0], p[1] + moves[owner[i]][1], p[2], p[3]] for i, p in at.items()
            }
            if t and not self._apart(pos, owner):
                continue
            x0, y0, x1, y1 = extent(list(pos), pos)
            dx = (self.x0 + self.x1) / 2 - (x0 + x1) / 2
            dy = (self.y0 + self.y1) / 2 - (y0 + y1) / 2
            self.placed = [(i, x + dx, tp + dy, w, h) for i, (x, tp, w, h) in pos.items()]
            return

    @staticmethod
    def _apart(pos: dict[int, list[float]], owner: dict[int, int]) -> bool:
        ids = list(pos)
        for k, i in enumerate(ids):
            xi, ti, wi, hi = pos[i]
            for j in ids[k + 1 :]:
                if owner[i] == owner[j]:
                    continue
                xj, tj, wj, hj = pos[j]
                if (
                    xi < xj + wj + GAP - EPS
                    and xj < xi + wi + GAP - EPS
                    and ti - hi < tj + GAP - EPS
                    and tj - hj < ti + GAP - EPS
                ):
                    return False
        return True


def _balanced(along: list[tuple[float, float]], across: list[tuple[float, float]], room: float) -> float:
    """How many times further from the start the blocks go along one axis (``along``: each block's
    start and end from the composition's start; ``across``: on the other axis): until the widest gap
    between neighbours (side by side along it) is as wide as the margins left in ``room``, the
    composition at least ``MARGIN`` clear, at most ``SPREAD`` times."""
    n = len(along)
    pairs = []
    for a in range(n):
        after = [
            b
            for b in range(n)
            if b != a
            and along[b][0] >= along[a][1] - EPS
            and across[b][0] < across[a][1] - EPS
            and across[a][0] < across[b][1] - EPS
        ]
        if after:
            pairs.append((a, min(after, key=lambda b: along[b][0])))
    if not pairs:
        return 1.0
    top = SPREAD
    for s, e in along:
        if s > EPS:
            top = min(top, (room - 2 * MARGIN - (e - s)) / s)
    if top <= 1.0:
        return 1.0

    def even(k: float) -> bool:
        gap = max(k * along[b][0] - k * along[a][0] - (along[a][1] - along[a][0]) for a, b in pairs)
        return gap <= (room - max(k * s + e - s for s, e in along)) / 2

    if even(top):
        return top
    lo, hi = 1.0, top
    for _ in range(30):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if even(mid) else (lo, mid)
    return lo


def _blocks(sizes: list[tuple[float, float, bool]]) -> list[list[Member]]:
    """The views as blocks: each with the views stacked after it."""
    out: list[list[Member]] = []
    for i, (w, h, stack) in enumerate(sizes):
        if stack and out:
            out[-1].append((i, w, h, True))
        else:
            out.append([(i, w, h, False)])
    return out


def _size_for(members: list[Member], ladder: list[str], beside: bool) -> tuple[str, tuple[float, float]]:
    """The smallest sheet a block fits on; too big for all: a longer (and taller) one."""
    for name in ladder:
        if _Sheet(name, SIZES[name], beside).add(members):
            return name, SIZES[name]
    tall = max(h for _, _, h, _ in members)
    base = next((SIZES[n] for n in ladder if area(*SIZES[n])[3] - area(*SIZES[n])[1] >= tall - EPS), None)
    height = base[1] if base else math.ceil((tall + BOTTOM + TOP + 2 * PAD) / 10) * 10
    width = (base or SIZES[ladder[-1]])[0]
    wide = _Sheet("custom", (1e6, height), beside)
    wide.add(members)
    right = max(x + w for _, x, _, w, _ in wide.placed)
    width = max(width, math.ceil((right + PAD + COLUMN_MM + RIGHT) / 10) * 10)
    return "custom", (float(width), float(height))


def _pack(
    blocks: list[list[Member]], ladder: list[str], beside: bool, keys: list[str] | None = None
) -> list[_Sheet]:
    """``keys``: each view's element (a corner's part). A block goes on an earlier sheet only beside views
    of its own element; an element starts on the last sheet only when all its blocks still fit there (or
    there grown to the largest size), else on a new sheet, so one part's plans, sections and marks table
    stay together, in order. Without keys: every block on the first sheet with room for it."""
    out: list[_Sheet] = []

    def key(members: list[Member]) -> str:
        return keys[members[0][0]] if keys else ""

    def holds(sh: _Sheet, k: str) -> bool:
        return any(key(ms) == k for ms in sh.members)

    def fits_all(sh: _Sheet, ms: list[list[Member]]) -> bool:
        """Whether the blocks all fit on the sheet, tried on a copy of it."""
        trial = copy.deepcopy(sh)
        return all(trial.add(m) for m in ms)

    def room(sh: _Sheet, ms: list[list[Member]]) -> bool:
        """Whether the blocks all fit on the sheet, or on it grown to the largest size (as a block needing
        a bigger sheet takes the last one with it)."""
        big = ladder[-1]
        return fits_all(sh, ms) or (
            sh.size in SIZES
            and SIZES[big][0] * SIZES[big][1] > sh.width * sh.height
            and fits_all(_Sheet(big, SIZES[big], beside), [*sh.members, *ms])
        )

    for n, members in enumerate(blocks):
        k = key(members)
        run = [members]  # this block and the ones after it of the same element
        for m in blocks[n + 1 :]:
            if key(m) != k:
                break
            run.append(m)
        if any(sh.add(members) for sh in out if holds(sh, k) or (sh is out[-1] and room(sh, run))):
            continue  # on the first sheet with room for it: its element's, or the last for a new element
        size, dims = _size_for(members, ladder, beside)
        if out and size in SIZES and dims[0] * dims[1] > out[-1].width * out[-1].height:
            # A block needing a bigger sheet takes the last one with it, when all of them fit on it (a new
            # element: with all its blocks).
            bigger = _Sheet(size, dims, beside)
            if (holds(out[-1], k) or fits_all(_Sheet(size, dims, beside), [*out[-1].members, *run])) and all(
                bigger.add(m) for m in [*out[-1].members, members]
            ):
                out[-1] = bigger
                continue
        new = _Sheet(size, dims, beside)
        new.add(members)
        out.append(new)
    return out


def pack(
    sizes: list[tuple[float, float, bool]],
    ladder: list[str] | None = None,
    beside: bool = False,
    keys: list[str] | None = None,
) -> list[_Sheet]:
    """Views (paper width, height, stack) on sheets, spread over each. A view and the views stacked after
    it go together on the first sheet with room for them; a sheet is the smallest in ``ladder`` its views
    fit, and the group goes on sheets of the largest size where that takes less paper (each then the
    smallest its views fit). ``beside``: the views stacked after a first one 1.5 times as tall make a
    column beside it (a pile's sections beside its elevation, whatever their widths). ``keys``: each
    view's element, whose views are kept together (``_pack``)."""
    ladder = ladder or ["A1", "A0"]
    blocks = _blocks(sizes)
    best = _pack(blocks, ladder, beside, keys)
    if len(ladder) > 1:
        big = _pack(blocks, ladder[-1:], beside, keys)
        if sum(s.width * s.height for s in big) < sum(s.width * s.height for s in best) - EPS:
            best = big
    for k, sh in enumerate(best):  # a sheet whose views fit a smaller size: that size
        for name in ladder[: ladder.index(sh.size)] if sh.size in ladder else []:
            small = _Sheet(name, SIZES[name], beside)
            if all(small.add(m) for m in sh.members):
                best[k] = small
                break
    for sh in best:
        sh.spread()
    return best


# --- composing ----------------------------------------------------------------------------------------


def _month() -> str:
    """The stamp's month and year: the issue's (this month)."""
    from . import clock

    now = clock.now()
    return f"{MONTHS[now.month - 1]} {now.year}"


def section_code(name: str | None) -> str:
    """A section's code in its sheet numbers: its name in capitals without the word "Section"
    ("Section 01a": 01A), whole words up to 20 characters."""
    words = re.sub(r"[^A-Z0-9]+", " ", (name or "").upper()).split()
    if len(words) > 1 and words[0] in ("SECTION", "SECT", "SEC", "S"):
        words = words[1:]
    code = words[0][:20] if words else ""
    for w in words[1:]:  # whole words, up to 20 characters
        if len(code) + 1 + len(w) > 20:
            break
        code += "-" + w
    return code


def prefix(info: ProjectInfo, settings: DrawingSettings, section: str | None = None) -> str:
    """What every sheet number starts with: the Project tab's ({number}: the project number, {section}:
    the section's code), else the project number, the section's code and -SC-."""
    code, number = section_code(section), info.number.strip()
    own = settings.sheet_prefix.strip()
    if own:
        return own.replace("{number}", number).replace("{section}", code)
    return "-".join(x for x in (number, code, "SC-") if x)


def compose(
    data: dict[str, Any],
    info: ProjectInfo | None = None,
    settings: DrawingSettings | None = None,
    section: str | None = None,
    levels: list[tuple[str, float]] | None = None,
    kinds: dict[str, str] | None = None,
    like: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The sheets of a drawings file: per sheet its number, title, size, where each view goes on it
    (``at``: the view's origin on the paper, mm from the sheet's bottom left; ``box``: its extents on the
    sheet; ``view_box``: with the frame and base point its Revit drafting view still draws) and what its
    title column says (``block``).

    ``like``: the sheets of the section's whole set, for a set of some of its elements: each view goes
    on the sheet it has there, with that sheet's number and title (a sheet number is the same sheet
    whichever elements are exported)."""
    info = info or ProjectInfo()
    settings = settings or DrawingSettings()
    section = (data.get("section") or "") if section is None else section
    views = data.get("views") or []
    block = {
        "notes": [n.strip() for n in settings.sheet_notes if n and n.strip()],
        "legend": [[str(n), float(lv)] for n, lv in (levels or [])] if settings.sheet_tides else [],
        "project": info.name,
        "project_number": info.number,
        "client": info.client,
        "location": info.location,
        "stage": settings.design_stage,
        "date": _month(),
        "scale": "As indicated",
        "drawn": info.designer,
        "designed": info.designer,
        "checked": info.checker,
        "approved": info.approver,
    }
    ladder = ["A0"] if settings.sheet_size == "A0" else ["A1", "A0"]
    boxes = {i: b for i, v in enumerate(views) if (b := paper_box(v)) is not None}
    if like:
        return _like(views, boxes, like, ladder, block)
    groups: dict[str, list[int]] = {}
    for i in boxes:
        groups.setdefault(group_of(views[i], kinds), []).append(i)
    order = sorted(groups, key=lambda g: (BLOCKS.get(g, 900), groups[g][0]))
    numbers = dict(BLOCKS)
    for g in order:  # groups the office does not number: the hundreds after its own
        numbers.setdefault(g, max(numbers.values()) + 100)
    first = prefix(info, settings, section)
    out = []
    for g in order:
        packed = _sheets(groups[g], views, boxes, ladder, g)
        for n, sh in enumerate(packed, 1):
            name = GROUP_TITLES.get(g, g.upper()) + (f" - {n}" if len(packed) > 1 else "")
            out.append(_sheet(sh, views, boxes, f"{first}{numbers[g] + n}", g, _title(section, name), block))
    return out


def _title(section: str | None, name: str) -> list[str]:
    return ["STRUCTURAL", *([section.upper()] if section else []), name]


def _sheets(
    idx: list[int], views: list[dict[str, Any]], boxes: dict[int, list[float]], ladder: list[str], group: str
) -> list[_Sheet]:
    sizes = [(boxes[i][2] - boxes[i][0], boxes[i][3] - boxes[i][1], bool(views[i].get("stack"))) for i in idx]
    keys = [str(views[i].get("element") or "") for i in idx] if group in TOGETHER else None
    packed = pack(sizes, ladder, group in BESIDE, keys)
    for sh in packed:
        sh.placed = [(idx[k], x, top, w, h) for k, x, top, w, h in sh.placed]
    return packed


def _sheet(
    sh: _Sheet,
    views: list[dict[str, Any]],
    boxes: dict[int, list[float]],
    number: str,
    group: str,
    title: list[str],
    block: dict[str, Any],
) -> dict[str, Any]:
    placed = []
    for i, x, top, w, h in sorted(sh.placed, key=lambda p: p[0]):
        v, b = views[i], boxes[i]
        ox, oy = x - b[0], top - b[3]  # the view's top left at (x, top)
        s = float(v.get("scale") or 1)
        whole = box(v["items"]) or [0.0, 0.0, 0.0, 0.0]
        placed.append(
            {
                "name": v["name"],
                "index": i,
                "scale": v.get("scale"),
                "at": [round(ox, 2), round(oy, 2)],
                "box": [round(x, 2), round(top - h, 2), round(x + w, 2), round(top, 2)],
                "view_box": [round(whole[k] / s + (ox, oy)[k % 2], 2) for k in range(4)],
            }
        )
    return {
        "number": number,
        "group": group,
        "title": title,
        "size": sh.size,
        "width_mm": sh.width,
        "height_mm": sh.height,
        "views": placed,
        "block": block,
    }


def _like(
    views: list[dict[str, Any]],
    boxes: dict[int, list[float]],
    like: list[dict[str, Any]],
    ladder: list[str],
    block: dict[str, Any],
) -> list[dict[str, Any]]:
    """Some elements' views on the whole set's sheets they sit on (numbers and titles kept); a view the
    whole set lacks on a sheet after its group's."""
    where = {p["name"]: k for k, s in enumerate(like) for p in s["views"]}
    on: dict[int, list[int]] = {}
    for i in boxes:
        on.setdefault(where.get(views[i]["name"], -1), []).append(i)
    out = []
    for k in sorted(on):
        if k < 0:
            continue
        s = like[k]
        own = [s["size"]] if s["size"] in SIZES else []
        packed = _sheets(on[k], views, boxes, own + [x for x in ladder if x not in own], s["group"])
        for j, sh in enumerate(packed):
            number = s["number"] + ("" if not j else chr(64 + j))  # a second sheet (views grown): A, B
            out.append(
                _sheet(sh, views, boxes, number, s["group"], s["title"], dict(s.get("block") or block))
            )
    if -1 in on:  # not in the whole set (it never happens): after its last sheet
        last = like[-1]
        for j, sh in enumerate(_sheets(on[-1], views, boxes, ladder, last["group"]), 1):
            number = f"{last['number']}X{j}"
            out.append(_sheet(sh, views, boxes, number, last["group"], last["title"], block))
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
    """The words in lines no longer than ``width`` mm at text height h (a word longer than that is cut)."""
    lines: list[str] = []
    cur = ""
    for w in words.split():
        while text_width(w, h) > width and len(w) > 1:  # a word wider than the line: cut it
            k = max(1, int(len(w) * width / text_width(w, h)))
            while k > 1 and text_width(w[:k], h) > width:
                k -= 1
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(w[:k])
            w = w[k:]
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
    for cx, cy, sx, sy in ((0.0, 0.0, 1, 1), (W, 0.0, -1, 1), (W, H, -1, -1), (0.0, H, 1, -1)):
        # The paper's corners as crop marks (the DXF's; a PDF page is the paper).
        ink.line((cx, cy), (cx + 10.0 * sx, cy))
        ink.line((cx, cy), (cx, cy + 10.0 * sy))
    for it in ink.items:
        it["role"] = "trim"
    ink.rect((fx0, fy0), (fx1, fy1), "frame")
    cx0, cx1 = fx1 - COLUMN_MM, fx1
    ink.line((cx0, fy0), (cx0, fy1), "frame")
    x, xr, mid = cx0 + 4.0, cx1 - 4.0, (cx0 + cx1) / 2
    inner = xr - x

    # From the bottom: sheet number, sheet title, scale and names, stamp, project.
    y = fy0
    nh = 4.5
    while nh > 2.5 and text_width(sheet["number"], nh) > inner:
        nh -= 0.5
    top = y + 24.0
    ink.heading((x, top - 6.0), "Sheet No.")
    ink.text((mid, y + 7.0), sheet["number"], nh, align="center")
    y = top
    ink.line((cx0, y), (cx1, y), "frame")
    lines = [part for words in sheet.get("title") or [] for part in wrap(words, 4.0, inner)]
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
        ink.text((x + 36.0, ry + 2.3), (wrap(value, 2.2, inner - 38.0) or [""])[0], 2.2)
    ink.line((x + 34.0, t0), (x + 34.0, t1))
    y = t1 + 5.0
    # The stamp: the design stage and the month.
    sw, sh = 120.0, 26.0
    ink.rect((mid - sw / 2, y), (mid + sw / 2, y + sh))
    stage = b.get("stage") or ""
    stage_h = 5.0
    while stage_h > 2.5 and text_width(stage, stage_h) > sw - 6.0:
        stage_h -= 0.5
    ink.text((mid, y + sh - 11.0), (wrap(stage, stage_h, sw - 6.0) or [""])[0], stage_h, align="center")
    ink.text((mid, y + 6.0), b.get("date") or "", 3.0, align="center")
    y += sh + 6.0
    ink.line((cx0, y), (cx1, y), "frame")
    # The project.
    proj = [(words, 3.5) for words in wrap(b.get("project") or "", 3.5, inner)]
    extra = [f"Client: {b['client']}"] if b.get("client") else []
    extra += [f"Location: {b['location']}"] if b.get("location") else []
    extra_lines = [part for words in extra for part in wrap(words, 2.5, inner)]
    num = b.get("project_number") or ""
    height = 12.0 + 5.5 * len(proj) + (10.0 if num else 0.0) + 4.0 * len(extra_lines) + 4.0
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
        ink.text((x + 36.0, ty), (wrap(num, 2.2, inner - 38.0) or [""])[0], 2.2)
        ty -= 7.0
    ty -= 1.0
    for part in extra_lines:
        ink.text((x, ty), part, 2.5)
        ty -= 4.0
    y = top
    ink.line((cx0, y), (cx1, y), "frame")
    floor = y + 4.0  # the notes and the legend stay above this

    # From the top: notes, then the legend (left out first when both do not fit).
    ink.items += _notes(b.get("notes") or [], b.get("legend") or [], x, cx0, cx1, fy1, inner, floor)
    return ink.items


def _notes(
    notes: list[str],
    legend: list[list[Any]],
    x: float,
    cx0: float,
    cx1: float,
    top: float,
    inner: float,
    floor: float,
) -> list[dict[str, Any]]:
    """The numbered notes from the top of the column, then the tidal bar. Too many for the room: the
    tidal levels go in a line or two of text instead of the bar, the notes get smaller (to 1.6 mm), and
    the notes that still do not fit are named in a last line: nothing is left out unsaid."""
    tide_h = _legend_height(legend) + 3.0 if legend else 0.0

    def lay(nh: float) -> list[list[str]]:
        return [wrap(n, nh, inner - 9.0) for n in notes]

    def need(parts: list[list[str]], nh: float) -> float:
        return 10.0 + sum(1.65 * nh * len(p) + 0.7 * nh for p in parts) if parts else 0.0

    def levels_text(nh: float) -> list[str]:
        lv = sorted(((str(n), float(v)) for n, v in legend), key=lambda t: -t[1])
        return wrap("TIDAL LEVELS (m CD): " + ", ".join(f"{n} {_level(v)}" for n, v in lv), nh, inner)

    room = top - 7.0 - floor
    nh = 2.0
    parts = lay(nh)
    short: list[str] = []  # the tidal levels as text, when the bar does not fit
    if legend and need(parts, nh) + tide_h > room:
        while nh > 1.6 + EPS and need(parts, nh) + 1.65 * nh * len(levels_text(nh)) + 4.0 > room:
            nh = round(nh - 0.2, 2)
            parts = lay(nh)
        if need(parts, nh) + tide_h > room:
            short = levels_text(nh)
    elif need(parts, nh) > room:
        while nh > 1.6 + EPS and need(parts, nh) > room:
            nh = round(nh - 0.2, 2)
            parts = lay(nh)
    pitch = 1.65 * nh
    low = floor + (pitch * len(short) + 4.0 if short else 0.0)  # the notes stay above the levels' text
    ink = _Ink()
    ty = top - 7.0
    if notes:
        ink.heading((x, ty), "Notes:")
        ty -= 7.0
        for k, lines in enumerate(parts, 1):
            after = ty - pitch * len(lines) - 0.7 * nh  # room is kept for a last line after it
            if (after if k < len(parts) else ty - pitch * (len(lines) - 1)) < low:
                ink.text((x + 1.0, ty), f"NOTES {k} TO {len(parts)}: SEE THE GENERAL NOTES DRAWINGS.", nh)
                ty -= pitch
                break
            ink.text((x + 1.0, ty), f"{k}.", nh)
            for part in lines:
                ink.text((x + 9.0, ty), part, nh)
                ty -= pitch
            ty -= 0.7 * nh
        ty -= 3.0
    if short:
        ty -= 1.0
        for part in short:
            ink.text((x, ty), part, nh)
            ty -= pitch
    elif legend:
        ink.items += _legend(legend, x, cx0, cx1, ty, floor)
    return ink.items


def _legend_height(levels: list[list[Any]]) -> float:
    """The tidal bar's height in the column."""
    keys = [n for n, _ in levels if str(n).upper() in TIDE_NAMES]
    return 10.0 + max(24.0, 3.4 * (len(levels) - 1)) + 9.0 + 3.0 * len(keys) + 2.0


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
    if top - _legend_height(levels) < floor:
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
        base = m - th / 2  # the capitals' middle on the connector
        ink.text((ax - 10.0, base), (wrap(name, th, ax - 10.0 - x) or [""])[0], th, align="right")
        ink.text((ax + 10.0, base), _level(v), th)
    ty = y0 - bar - 7.0
    ink.text((ax, ty), "TIDAL BAR (m CD)", th, align="center")
    ty -= 5.0
    for words in keys:
        ink.text((x, ty), words, 1.8)
        ty -= 3.0
    return ink.items
