"""Reinforcement entered exactly as an issued drawing shows it, for Triton to check and not to design.

One entry per element (``Section.drawn``), by the element's name, or its part's in a corner berth
("Front Beam · Part 2"). While an entry is in use Triton chooses nothing for that element: no bar,
link or level is changed, rounded or added, even where it breaks Triton's own bar rules (even
counts, the listed spacings, layers). Every check runs on it and the result says where the drawing
fails and by how much. Concrete sizes and covers are not repeated here: they are the element's own.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

LAYERS = ("bottom_x", "bottom_y", "top_x", "top_y")
Strip = Literal["all", "column", "field"]


# A whole number reads as one (Ø32, not Ø32.0); 12.7 stays 12.7.
Size = Annotated[float, AfterValidator(lambda v: int(v) if v == int(v) else v)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


def _bar(title: str = "Bar", default: float = 32) -> Field:
    return Field(default, title=title, gt=0, le=60, json_schema_extra={"unit": "mm"})


def _mm(title: str, default: float | None = None, **kw) -> Field:
    return Field(default, title=title, json_schema_extra={"unit": "mm"}, **kw)


def _m(title: str, default: float | None = None, **kw) -> Field:
    return Field(default, title=title, json_schema_extra={"unit": "m"}, **kw)


def _ordered(a: float | None, b: float | None, what: str) -> None:
    if a is not None and b is not None and b <= a:
        raise ValueError(f"{what}: the end must be past the start.")


class _Drawn(_Model):
    use: bool = Field(
        True,
        title="Check what's on the drawing",
        description="Off: Triton designs the element; what was entered is kept.",
    )
    drawing: str = Field("", title="Drawing", description="Its number and revision, for the report.")


# --- Piles and combi wall infill -------------------------------------------------------------------


class DrawnBars(_Model):
    """One set of pile bars: the bars of one row with the same size, top and bottom."""

    row: int = Field(1, title="Row", ge=1, le=6, description="1: the outer row.")
    count: int = Field(26, title="Bars", ge=1, le=200)
    diameter: Size = _bar()
    top: float | None = _m(
        "Top level", None, description="Empty: runs into the slab or beam over the pile (its anchorage)."
    )
    bottom: float | None = _m("Bottom level", None, description="Empty: down to the toe.")

    @model_validator(mode="after")
    def _levels(self) -> DrawnBars:
        _ordered(self.bottom, self.top, f"{self.count}Ø{self.diameter:g} (top above bottom)")
        return self


class DrawnLinks(_Model):
    """Links of one size and spacing over a length of the pile."""

    top: float | None = _m("From level", None, description="Empty: the pile head.")
    bottom: float | None = _m("To level", None, description="Empty: the toe.")
    diameter: Size = _bar("Link", 10)
    spacing: Size = _mm("Spacing", 200, gt=0, le=2000)

    @model_validator(mode="after")
    def _levels(self) -> DrawnLinks:
        _ordered(self.bottom, self.top, f"Links Ø{self.diameter:g} (top above bottom)")
        return self


class DrawnPile(_Drawn):
    kind: Literal["pile"] = "pile"
    bars: list[DrawnBars] = Field(default_factory=list, title="Bars", min_length=1)
    links: list[DrawnLinks] = Field(default_factory=list, title="Links or spiral", min_length=1)
    row_gap: float | None = _mm(
        "Clear gap between rows",
        None,
        ge=0,
        description="As drawn; 0 when the rows touch. Empty: the pile settings' gap.",
    )
    couplers: bool = Field(
        False,
        title="Spliced with couplers",
        description="Bars that follow each other are joined by couplers, so no lap length is asked for.",
    )


# --- Beams -----------------------------------------------------------------------------------------


class DrawnLayer(_Model):
    """Bars of one size in one layer. Two entries with the same layer number share that layer."""

    layer: int = Field(1, title="Layer", ge=1, le=8, description="1: next to the links.")
    count: int = Field(10, title="Bars", ge=1, le=400)
    diameter: Size = _bar(default=25)


class DrawnSide(_Model):
    count: int = Field(0, title="Bars on each side", ge=0, le=200)
    diameter: Size = _bar(default=20)


class DrawnBeamLinks(_Model):
    diameter: Size = _bar("Link", 16)
    legs: int = Field(2, title="Vertical legs across the width", ge=2, le=100)
    spacing: Size = _mm("Spacing along the beam", 150, gt=0, le=2000)


class DrawnMesh(_Model):
    diameter: Size = _bar(default=20)
    spacing: Size = _mm("Spacing", 150, gt=0, le=2000)
    layers: int = Field(1, title="Layers", ge=1, le=4)


class DrawnBeamZone(_Model):
    """The beam's bars over a length of it (the whole beam when no ends are given)."""

    start: float | None = _m(
        "From", None, description="Along the beam, as Triton's stations. Empty: its start."
    )
    end: float | None = _m("To", None, description="Empty: the beam's end.")
    top: list[DrawnLayer] = Field(default_factory=list, title="Top bars", min_length=1)
    bottom: list[DrawnLayer] = Field(default_factory=list, title="Bottom bars", min_length=1)
    side: DrawnSide = Field(default_factory=DrawnSide, title="Side bars")
    links: DrawnBeamLinks = Field(default_factory=DrawnBeamLinks, title="Links")
    across_top: DrawnMesh | None = Field(
        None,
        title="Bars across the beam, top",
        description="Empty: the links' own top legs are the only bars across the beam.",
    )
    across_bottom: DrawnMesh | None = Field(None, title="Bars across the beam, bottom")

    @model_validator(mode="after")
    def _ends(self) -> DrawnBeamZone:
        _ordered(self.start, self.end, "Length of beam")
        for face, bars in (("top", self.top), ("bottom", self.bottom)):
            used = sorted({b.layer for b in bars})
            if used != list(range(1, len(used) + 1)):
                raise ValueError(f"The {face} layers must be numbered 1, 2, 3, ... from the links.")
        return self


class DrawnBeam(_Drawn):
    kind: Literal["beam"] = "beam"
    zones: list[DrawnBeamZone] = Field(default_factory=list, title="Lengths of the beam", min_length=1)


# --- Slabs -----------------------------------------------------------------------------------------


class DrawnSlabBars(_Model):
    """Additional bars in one direction over an area of the deck."""

    layer: Literal["bottom_x", "bottom_y", "top_x", "top_y"] = Field("bottom_x", title="Face and direction")
    diameter: Size = _bar(default=25)
    spacing: Size = _mm("Spacing", 150, gt=0, le=2000)
    level: int = Field(
        1,
        title="Position",
        ge=0,
        le=4,
        description="0: between the mesh bars, at their level. 1, 2, ...: own layers inside the mesh.",
    )
    from_sea: float | None = _m("From", None, description="From the front wall line. Empty: the edge.")
    to_sea: float | None = _m("To", None, description="From the front wall line. Empty: the land edge.")
    strip: Strip = Field("all", title="Over", description="Column strips, field strips or the full width.")
    berth_from: float | None = _m("Along the berth, from", None, description="Empty: all of it.")
    berth_to: float | None = _m("Along the berth, to", None)

    @model_validator(mode="after")
    def _area(self) -> DrawnSlabBars:
        _ordered(self.from_sea, self.to_sea, "Distance from the sea side")
        _ordered(self.berth_from, self.berth_to, "Length along the berth")
        return self


class DrawnSlabLinks(_Model):
    """Vertical shear links over an area of the deck, e.g. Ø12 @ 150 @ 150."""

    diameter: Size = _bar("Link", 12)
    spacing_x: Size = _mm("Spacing in X", 150, gt=0, le=2000)
    spacing_y: Size = _mm("Spacing in Y", 150, gt=0, le=2000)
    from_sea: float | None = _m("From", None, description="From the front wall line. Empty: the edge.")
    to_sea: float | None = _m("To", None)
    strip: Strip = Field("all", title="Over")
    berth_from: float | None = _m("Along the berth, from", None)
    berth_to: float | None = _m("Along the berth, to", None)

    @model_validator(mode="after")
    def _area(self) -> DrawnSlabLinks:
        _ordered(self.from_sea, self.to_sea, "Distance from the sea side")
        _ordered(self.berth_from, self.berth_to, "Length along the berth")
        return self


class DrawnPunching(_Model):
    """Punching links round every pile of one element."""

    pile: str = Field("", title="Pile", description="e.g. Pile(1). Empty: every pile without its own.")
    diameter: Size = _bar("Link", 12)
    legs: int = Field(12, title="Legs on each perimeter", ge=1, le=400)
    perimeters: int = Field(3, title="Perimeters", ge=1, le=60)
    first: float = _mm("First perimeter from the pile face", 200, ge=0, le=5000)
    spacing: Size = _mm("Between perimeters", 200, gt=0, le=5000)


class DrawnSlab(_Drawn):
    kind: Literal["slab"] = "slab"
    mesh: dict[Literal["bottom_x", "bottom_y", "top_x", "top_y"], DrawnMesh] = Field(
        default_factory=dict, title="Mesh"
    )
    bars: list[DrawnSlabBars] = Field(default_factory=list, title="Additional bars")
    links: list[DrawnSlabLinks] = Field(default_factory=list, title="Shear links")
    punching: list[DrawnPunching] = Field(default_factory=list, title="Punching links")
    check_ends: bool = Field(
        True,
        title="Check where the additional bars stop",
        description="On: also says where the deck fails until the bars are anchored, an anchorage length "
        "(EN 1992-1-1 8.4.3) inside each end drawn. Off: they count to their very ends and nothing is said.",
    )

    @model_validator(mode="after")
    def _all_meshes(self) -> DrawnSlab:
        missing = [k for k in LAYERS if k not in self.mesh]
        if missing:
            names = ", ".join(k.replace("_x", " in X").replace("_y", " in Y") for k in missing)
            raise ValueError(f"Give the mesh of every face and direction (missing: {names}).")
        return self


# --- Diaphragm wall --------------------------------------------------------------------------------


class DrawnWallLinks(_Model):
    """Links through the wall between its two faces."""

    diameter: Size = _bar("Link", 12)
    spacing: Size = _mm("Spacing up the wall", 200, gt=0, le=2000)
    leg_spacing: Size = _mm("Spacing of the legs along the wall", 300, gt=0, le=4000)


class DrawnWallZone(_Model):
    """The wall's bars between two levels."""

    top: float | None = _m("From level", None, description="Empty: the top of the wall.")
    bottom: float | None = _m("To level", None, description="Empty: the toe.")
    front: DrawnMesh = Field(default_factory=DrawnMesh, title="Vertical bars, sea side")
    back: DrawnMesh = Field(default_factory=DrawnMesh, title="Vertical bars, land side")
    horizontal: DrawnMesh = Field(
        default_factory=lambda: DrawnMesh(diameter=16, spacing=200), title="Horizontal bars, sea side"
    )
    horizontal_back: DrawnMesh | None = Field(
        None, title="Horizontal bars, land side", description="Empty: the same as the sea side."
    )
    links: DrawnWallLinks | None = Field(None, title="Links")

    @model_validator(mode="after")
    def _levels(self) -> DrawnWallZone:
        _ordered(self.bottom, self.top, "Levels (top above bottom)")
        return self


class DrawnWall(_Drawn):
    kind: Literal["wall"] = "wall"
    zones: list[DrawnWallZone] = Field(default_factory=list, title="Lengths of the wall", min_length=1)


DrawnElement = Annotated[DrawnPile | DrawnBeam | DrawnSlab | DrawnWall, Field(discriminator="kind")]


def in_use(drawn: dict | None, key: str, name: str | None = None):
    """The entry checked for ``key``, or None when Triton designs it. ``name``: the element a part's key
    belongs to; what is entered for the whole element holds for every part without its own."""
    for k in (key, name):
        d = (drawn or {}).get(k) if k else None
        if d is not None:
            return d if d.use else None
    return None
