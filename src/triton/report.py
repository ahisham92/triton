"""Calculation reports of a designed section: a summary or the detailed calculation, as Excel, Word or PDF.

The content is built once as a list of blocks (headings, paragraphs, key-value lists and tables)
from the stored design results, then written out by one renderer per format.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import Any

from . import calc_figures as fig
from . import clock
from .alignment import named_parts, part_designs
from .design import standard
from .design.combi import failing_parts, part_name
from .design.combi import parts as combi_parts
from .design.dwall_design import CHECK_TITLES as DWALL_CHECKS
from .design.dwall_design import fmt_uf as dwall_fmt
from .design.spw_design import fmt_uf
from .figures import deflected_shape, slab_bars, slab_stations
from .materials import STEEL_DENSITY
from .project import ANNEX_NAMES, DesignSettings, Project, Section


@dataclass
class Block:
    kind: str  # "h1", "h2", "h3", "p", "note", "caption", "bullets", "kv", "table", "image"
    text: str = ""
    rows: list[list[Any]] = field(default_factory=list)
    headers: list[str] = field(default_factory=list)
    image: bytes = b""  # PNG, for kind "image"
    share: float = 1.0  # of the page width, for kind "image"


@dataclass
class Report:
    title: str
    subtitle: str
    blocks: list[Block] = field(default_factory=list)

    def h(self, level: int, text: str) -> None:
        self.blocks.append(Block(f"h{level}", text))

    def p(self, text: str) -> None:
        if text:
            self.blocks.append(Block("p", text))

    def note(self, text: str) -> None:
        if text:
            self.blocks.append(Block("note", text))

    def image(self, png: bytes, caption: str, share: float = 1.0) -> None:
        self.blocks.append(Block("image", image=png, share=share))
        self.caption(caption)

    def figure(self, png: bytes | None, caption: str, share: float = 1.0) -> None:
        """A numbered figure of the appendix (Figure A-1, A-2, ...); nothing where there is no picture."""
        if png:
            n = 1 + sum(b.kind == "caption" and b.text.startswith("Figure A-") for b in self.blocks)
            self.image(png, f"Figure A-{n}: {caption}", share)

    def caption(self, text: str) -> None:
        self.blocks.append(Block("caption", text))

    def bullets(self, items: list[str]) -> None:
        if items:
            self.blocks.append(Block("bullets", rows=[[x] for x in items]))

    def kv(self, pairs: list[tuple[str, Any]]) -> None:
        rows = [[k, _fmt(v)] for k, v in pairs if v is not None and v != ""]
        if rows:
            self.blocks.append(Block("kv", rows=rows))

    def table(self, headers: list[str], rows: list[list[Any]]) -> None:
        if rows:
            self.blocks.append(Block("table", headers=headers, rows=[[_fmt(v) for v in r] for r in rows]))


def _fmt(v: Any, digits: int = 3) -> str:
    if v is None:
        return "–"
    if isinstance(v, bool):
        return "passes" if v else "fails"
    if isinstance(v, float):
        if abs(v) >= 100:
            return f"{v:,.0f}"
        if abs(v) >= 10:
            return f"{v:,.1f}"
        return f"{v:.{digits}g}"
    return str(v)


def _ok(passed: Any) -> str:
    return "passes" if passed else "fails"


KIND = {
    "front_beam": "Front beam",
    "rear_beam": "Rear beam",
    "transverse_beam": "Transverse beam",
    "slab": "Slab",
}


# --- Content ----------------------------------------------------------------------------------------


def build_report(project: Project, section: Section, results: dict, detail: str = "summary") -> Report:
    """The report on the layout of the office design reports (BS 6349 / Eurocode quay walls).

    1 Introduction, 2 Design criteria, 3 Design of sections for strength and serviceability
    (summary tables of moment, capacity, crack width and governing combination per element part,
    then shear, punching and steel quantities). The detailed report adds an appendix with the
    calculation of each element.
    """
    results = named_parts(results)  # a corner berth's parts by their own names
    info = project.info
    run_at = clock.show(results.get("run_at", ""))
    r = Report(
        f"{info.name}: {section.name}",
        f"{'Detailed structural calculations' if detail == 'detailed' else 'Structural design summary'}, "
        f"designed {run_at}",
    )
    r.kv(
        [
            ("Project", info.name),
            ("Project number", info.number),
            ("Client", info.client),
            ("Location", info.location),
            ("Section", section.name),
            ("Document number", info.document_number),
            ("Revision", info.revision),
            ("Prepared by", info.designer),
            ("Checked by", info.checker),
            ("Approved by", info.approver),
            ("Report printed", clock.now().strftime("%Y-%m-%d %H:%M")),
        ]
    )
    checks = _check_rows(section, results)
    if checks:
        r.p("Checking of each element:")
        r.table(["Element", "Status", "By", "Date", "Comment"], checks)
    if results.get("changed"):
        r.p(
            "OUT OF DATE: these results were designed before the following inputs changed: "
            + ", ".join(results["changed"])
            + ". Design the section again for results that match its inputs."
        )
    _introduction(r, project, section, results, detail)
    _criteria(r, project.design, section, results)
    _standard_overview(r, results)
    _as_drawn(r, results)
    _sections(r, section, results)
    _displacements(r, section)
    for a in results.get("approach_slabs", []):
        _approach_summary(r, a)
    _construction_joints(r, results, project.design.construction_joints.model_dump(mode="json"))
    _deflections(r, results.get("deflections"))
    _where(r, results)
    if detail == "detailed":
        r.h(1, "Appendix A. Calculations of each element")
        for p in results.get("piles", []):
            _pile(r, p)
            _joint_calcs(r, p)
        for w in results.get("combi_walls", []):
            _combi(r, w)
        for b in results.get("beams", []):
            _beam(r, b)
            _joint_calcs(r, b)
        for s in results.get("slabs", []):
            _slab(r, s)
            _joint_calcs(r, s)
        for w in results.get("sheet_pile_walls", []):
            _spw(r, w)
        for w in results.get("diaphragm_walls", []):
            _dwall(r, w)
        for a in results.get("approach_slabs", []):
            _approach(r, a)
    return r


def _as_drawn(r: Report, res: dict) -> None:
    """The elements whose bars were entered from a drawing: what fails, where and by how much."""
    checked = []
    for kind in ("piles", "combi_walls", "beams", "slabs", "diaphragm_walls"):
        for x in res.get(kind) or []:
            found = x.get("drawn") or (x.get("infill") or {}).get("drawn")
            if found:
                checked.append((x["element"], found))
    if not checked:
        return
    r.h(2, "Reinforcement checked as drawn")
    r.p(
        "The bars and links of these elements were entered from a drawing and checked exactly as entered: "
        "nothing was chosen, rounded or added. Each row is a check the drawing does not meet."
    )
    for name, found in checked:
        what = f"{name}, drawing {found['drawing']}" if found.get("drawing") else name
        bad = [f for f in found["findings"] if f["fails"]]
        r.p(f"{what}: {'passes every check.' if not bad else f'{len(bad)} not met.'}")
        if bad:
            r.table(
                ["Check", "Where", "Drawing against limit", "Clause"],
                [[f["check"], f["where"], f["text"], f.get("ref") or ""] for f in bad],
            )
        for f in found["findings"]:
            if not f["fails"]:
                r.note(f"{name}, {f['where']}: {f['check']}. {f['text']}")


def _saving(v: Any) -> str:
    if v is None:
        return "–"
    return "0" if v == 0 else (f"saves {_fmt(v)}" if v > 0 else f"costs {_fmt(-v)} more")


def build_trials_report(project: Project, section: Section, view: dict, element: str) -> Report:
    """Comparisons, one element at several sizes: each size's safety, reinforcement, links and cost."""
    info = project.info
    el = next(e for e in view["elements"] if e["element"] == element)
    cur = view.get("currency") or ""
    r = Report(f"{info.name}: {section.name}", f"{element}: sizes compared")
    r.kv(
        [
            ("Project", info.name),
            ("Section", section.name),
            ("Element", f"{element} (now {el['current_label']})"),
            ("Berth length", f"{view['berth_length_m']:g} m" if view.get("berth_length_m") else None),
            ("Report printed", clock.now().strftime("%Y-%m-%d %H:%M")),
        ]
    )
    r.p(
        "Each size is the element designed again with the section's other inputs, without the bars set by "
        f"hand for its current size. Costs are per metre of berth in {cur}, at the unit prices on the "
        "Project tab; savings are against the current size."
    )
    for n in view.get("notes") or []:
        r.note(n)
    slab = el["kind"] == "slabs"
    rows = []
    for t in el["rows"]:
        tag = " (current)" if t.get("current") else ""
        tag += " (cheapest safe)" if t.get("best") else ""
        if t.get("state") != "done":
            rows.append([t["label"] + tag, "not run", *[""] * (8 if slab else 6)])
            continue
        common = [
            t["label"] + tag,
            "yes" if t.get("passed") else "no",
            t.get("utilisation"),
            t.get("cost_per_m"),
            _saving(t.get("saving_per_m")),
            t.get("kg_per_m3"),
        ]
        if slab:
            common += [
                t.get("kg_per_m3_with_links"),
                f"{t.get('punching_need_links') or 0} of {t.get('punching_heads') or 0} heads",
            ]
        else:
            common += [t.get("links") or t.get("bars") or "–"]
        rows.append([*common, t.get("concrete_m3_per_m"), t.get("rebar_t_per_m")])
    head = ["Size (mm)", "Safe", "Utilisation", f"{cur}/m", "Against current, per m", "Bars kg/m³"]
    head += ["With links kg/m³", "Punching links"] if slab else ["Links / cage"]
    r.table([*head, "Concrete m³/m", "Rebar t/m"], rows)
    for t in el["rows"]:
        if t.get("state") == "done" and not t.get("passed") and t.get("why"):
            r.note(f"{t['label']}: {t['why']}")
    return r


def build_scenarios_report(project: Project, section: Section, view: dict, title: str) -> Report:
    """Comparisons, all elements (or Value engineering): the whole section per change, per element."""
    info = project.info
    cur = view.get("currency") or ""
    r = Report(f"{info.name}: {section.name}", title)
    r.kv(
        [
            ("Project", info.name),
            ("Section", section.name),
            ("Berth length", f"{view['berth_length_m']:g} m" if view.get("berth_length_m") else None),
            ("Report printed", clock.now().strftime("%Y-%m-%d %H:%M")),
        ]
    )
    r.p(
        "Each change is the whole section designed again with it, every element without the bars set by "
        f"hand, and costed per metre of berth in {cur} against the section as set."
    )
    cols = view.get("variants") or []
    r.table(
        [
            "Change",
            f"{cur}/m",
            "Against as set, per m",
            "Whole berth",
            "Concrete m³/m",
            "Rebar t/m",
            "Safe",
            "Not safe",
        ],
        [
            [
                c["label"],
                c.get("cost_per_m") if c.get("complete") else "not complete",
                _saving(c.get("saving_per_m")) if not c.get("base") else "–",
                _saving(c.get("saving")) if not c.get("base") and c.get("saving") is not None else "–",
                c.get("concrete_m3_per_m"),
                c.get("rebar_t_per_m"),
                c.get("safe_count"),
                ", ".join(c.get("unsafe") or []) or "–",
            ]
            for c in cols
        ],
    )
    names = view.get("elements") or []
    if names and cols:
        r.h(2, "Each element")
        rows = []
        for n in names:
            for c in cols:
                e = (c.get("elements") or {}).get(n) or {}
                if e.get("state") != "done":
                    rows.append([n, c["label"], e.get("state") or "not run", "", ""])
                    continue
                # A combi wall: its concrete infill and its steel, each as its own element.
                for x in e.get("parts") or [e]:
                    rows.append(
                        [
                            x.get("element", n),
                            c["label"],
                            "yes" if x.get("passed") else "no",
                            x.get("utilisation"),
                            x.get("cost_per_m"),
                        ]
                    )
        r.table(["Element", "Change", "Safe", "Utilisation", f"{cur}/m"], rows)
    return r


def _matrix_axes(view: dict) -> list[tuple[str, str, Any]]:
    """Each list of the option matrix: its key, its name in the report and how a value reads."""
    return [
        ("thickness", "Thicknesses (mm)", lambda t: f"{t:g}"),
        ("crack_width_limit", "Crack width limits (mm)", lambda t: f"{t:g}"),
        ("peaks", "Moments at the pile faces", lambda p: view["peaks"].get(p, p)),
        (
            "decks",
            "Deck types",
            lambda d: "solid" if d["type"] == "solid" else f"voids Ø{d['diameter']:g} @ {d['spacing']:g}",
        ),
        ("mesh", "Mesh spacings (mm)", lambda m: f"{m:g}"),
        ("punching_per", "Punching design", lambda p: (view.get("punching") or {}).get(p, p)),
    ]


def _axis(spec: dict, key: str, text: Any) -> str:
    if not (spec.get("use") or {}).get(key, True) or not spec.get(key):
        return "not compared (as set)"
    return ", ".join(text(v) for v in spec[key])


def build_matrix_report(project: Project, section: Section, view: dict, designs: dict[str, dict]) -> Report:
    """A deck's options compared (Comparisons tab, option matrix): the options set, a summary of every
    option, then each option's bars (as the design page draws them), governing sections, shear and
    punching. ``designs`` maps an option's key to its deck design."""
    info = project.info
    name = view["element"]
    cur = view.get("currency") or ""
    r = Report(f"{info.name}: {section.name}", f"{name}: options compared")
    spec = view["spec"]
    r.kv(
        [
            ("Project", info.name),
            ("Section", section.name),
            ("Deck", name),
            *[(label, _axis(spec, k, text)) for k, label, text in _matrix_axes(view)],
            ("Berth length", f"{view['berth_length_m']:g} m" if view.get("berth_length_m") else None),
            ("Report printed", clock.now().strftime("%Y-%m-%d %H:%M")),
        ]
    )
    r.p(
        "Every option is the whole section designed with the deck changed as listed: the crack width "
        "limit is the deck's own (top and bottom), bars set by hand are left out so each option picks "
        "its own, and the beams are designed with the deck's thickness. Costs are per metre of berth, "
        "at the unit prices on the Project tab, for the whole section and for the deck alone."
    )
    options = [o for o in view["options"] if o["key"] in designs]
    r.h(1, "1 Summary")
    rows = []
    for o in options:
        dk = o.get("deck") or {}
        punch = dk.get("punching") or []
        need = [p for p in punch if p["needs_links"]]
        rows.append(
            [
                o["label"] + (" (cheapest safe)" if o.get("best") else ""),
                "yes" if dk.get("passed") else "no",
                dk.get("utilisation"),
                dk.get("kg_per_m3"),
                dk.get("kg_per_m3_with_links"),
                (
                    ", ".join(f"{p['pile']} ({p['heads']})" for p in need)
                    if need
                    else ("none" if punch else "–")
                ),
                (dk.get("shear") or {}).get("cells_needing_links"),
                o.get("concrete_m3_per_m"),
                o.get("rebar_t_per_m"),
                o.get("deck_cost_per_m"),
                o.get("cost_per_m"),
                o.get("over_best_per_m"),
            ]
        )
    r.table(
        [
            "Option",
            "Deck safe",
            "Utilisation",
            "Bars kg/m³",
            "With links kg/m³",
            "Punching links (heads)",
            "Shear link cells",
            "Concrete m³/m",
            "Rebar t/m",
            f"Deck {cur}/m",
            f"Section {cur}/m",
            f"Over the cheapest safe, {cur}/m",
        ],
        rows,
    )
    best = next((o for o in options if o.get("best")), None)
    if best:
        r.p(
            f"Cheapest option with a safe deck: {best['label']}, {_fmt(best['cost_per_m'])} {cur}/m of berth."
        )
    unsafe = [o for o in options if not (o.get("deck") or {}).get("passed")]
    for o in unsafe:
        r.note(f"{o['label']}: not safe. {(o.get('deck') or {}).get('why') or ''}")
    others: dict[tuple, list[str]] = {}
    for o in options:
        if o.get("others_unsafe"):
            others.setdefault(tuple(o["others_unsafe"]), []).append(o["label"])
    for names, labels in others.items():
        who = "every option" if len(labels) == len(options) else ", ".join(labels)
        r.note(f"Other elements not safe with {who}: {', '.join(names)}.")
    r.h(2, "Bars of each option")
    r.table(
        ["Option", "Top X", "Bottom X", "Top Y", "Bottom Y", "Heaviest additional bars"],
        [
            [
                o["label"],
                *[
                    ((o.get("deck") or {}).get("meshes") or {}).get(k)
                    for k in ("top_x", "bottom_x", "top_y", "bottom_y")
                ],
                "; ".join(
                    f"{g['name']}: {g['heaviest_bars']}"
                    for g in (o.get("deck") or {}).get("governing") or []
                    if g.get("heaviest_as_mm2_per_m")
                    and g["heaviest_bars"] != ((o.get("deck") or {}).get("meshes") or {}).get(g["layer"])
                ),
            ]
            for o in options
        ],
    )
    r.h(1, "2 Each option")
    for n, o in enumerate(options, start=1):
        design = designs[o["key"]]
        dk = o.get("deck") or {}
        r.h(2, f"2.{n} {o['label']}")
        r.kv(
            [
                ("Deck", "safe" if dk.get("passed") else f"not safe: {dk.get('why') or ''}"),
                ("Utilisation (bending, cracks and shear)", dk.get("utilisation")),
                ("Bars", f"{_fmt(dk.get('kg_per_m3'))} kg/m³ ({_fmt(dk.get('bars_kg_per_m2'))} kg/m²)"),
                ("With shear and punching links", f"{_fmt(dk.get('kg_per_m3_with_links'))} kg/m³"),
                ("Mesh spacing", f"{_fmt(dk.get('mesh_mm'))} mm" if dk.get("mesh_mm") else None),
                (
                    "Cost of the deck",
                    f"{_fmt(o.get('deck_cost_per_m'))} {cur}/m" if o.get("deck_cost_per_m") else None,
                ),
                (
                    "Cost of the section",
                    f"{_fmt(o.get('cost_per_m'))} {cur}/m" if o.get("cost_per_m") else None,
                ),
            ]
        )
        views = [(part, d, v) for part, d in part_designs(design) for v in ("along", "across")]
        for letter, (part, d, view_) in zip("abcdefghijklmnop", views, strict=False):
            png = slab_bars(d, view_)
            if png:
                along = (d.get("strip_design") or {}).get("along") or "X"
                way = along if view_ == "along" else ("Y" if along == "X" else "X")
                r.image(
                    png,
                    f"Figure 2.{n}{letter}: {o['label']}{f', {part}' if part else ''}, "
                    f"reinforcement in {way} direction",
                )
        gov = dk.get("governing") or []
        if gov:
            r.p("Governing sections, per face and direction:")
            r.table(
                ["Face", "Where", "Bars", "M (kNm/m)", "Combination", "MEd/MRd", "wk / limit (mm)", "Set by"],
                [
                    [
                        g["name"],
                        g["where"],
                        g["bars"],
                        g["M_kNm_per_m"],
                        g["combination"],
                        g["ratio"],
                        f"{_fmt(g['wk_mm'])} / {_fmt(g['wk_limit_mm'])}"
                        if g.get("wk_mm") is not None
                        else "–",
                        g["set_by"],
                    ]
                    for g in gov
                ],
            )
        sh = dk.get("shear") or {}
        r.kv(
            [
                ("Shear utilisation", sh.get("utilisation")),
                ("Cells that need shear links", sh.get("cells_needing_links")),
                ("Heaviest shear links", sh.get("heaviest")),
                ("Governing shear", sh.get("governing")),
            ]
        )
        punch = dk.get("punching") or []
        if punch:
            r.p("Punching at the piles (one design per pile type, its worst head):")
            r.table(
                [
                    "Pile type",
                    "Heads",
                    "Utilisation (with links where needed)",
                    "Links needed",
                    "Links",
                    "Passes",
                ],
                [
                    [
                        p["pile"],
                        p["heads"],
                        p["utilisation"],
                        "yes" if p["needs_links"] else "no",
                        p["links"] or ("links alone cannot" if p["needs_links"] and not p["passed"] else "–"),
                        "yes" if p["passed"] else "no",
                    ]
                    for p in punch
                ],
            )
        for w in dk.get("ductility") or []:
            r.note(f"Over-reinforced: {w}")
    return r


def _standard_overview(r: Report, res: dict) -> None:
    """The elements designed in Standard mode: workable or not, utilisation, steel, what fails."""
    rows, why = [], []
    for kind in ("piles", "combi_walls", "beams", "slabs"):
        for e in res.get(kind) or []:
            if not standard.is_standard(e):
                continue
            if kind == "combi_walls":  # its two parts, each as its own element
                for o in standard.combi_parts(e):
                    rows.append(
                        [
                            o["element"],
                            "Yes" if o["workable"] else "NO",
                            _fmt(o["utilisation"]),
                            o["governs"] or "–",
                            "–" if o["kg_per_m3"] is None else f"{o['kg_per_m3']:.0f}",
                            "–" if o["ratio_pct"] is None else f"{o['ratio_pct']:.2f}",
                        ]
                    )
                    why += [f"{o['element']}: {w}" for w in o["why"]]
                continue
            o = e.get("standard") or standard.summary(kind, e)
            rows.append(
                [
                    e["element"],
                    "Yes" if o["workable"] else "NO",
                    _fmt(o["utilisation"]),
                    o["governs"] or "–",
                    "–" if o["kg_per_m3"] is None else f"{o['kg_per_m3']:.0f}",
                    "–" if o["ratio_pct"] is None else f"{o['ratio_pct']:.2f}",
                ]
            )
            why += [f"{e['element']}: {w}" for w in o["why"]]
    if not rows:
        return
    r.h(1, "Standard design (overview)")
    r.p(
        "These elements were designed in Standard mode: the same design as Detailed, with their bars and "
        "every check in this report, but without drawings, AdSec files or clash checks."
    )
    r.table(["Element", "Workable", "Utilisation", "Governed by", "Steel kg/m³", "Steel %"], rows)
    if why:
        r.p("Not workable: " + " ".join(why))


CHECK_STATUS = {
    "designed": "Designed, not yet checked",
    "comments": "Returned with comments",
    "checked": "Checked",
    "approved": "Approved",
}


def _check_rows(section: Section, res: dict) -> list[list[str]]:
    """Each designed element's checking status; a check given on an earlier design says so."""
    names = [
        x["element"]
        for k in (
            "piles",
            "combi_walls",
            "sheet_pile_walls",
            "diaphragm_walls",
            "beams",
            "slabs",
            "approach_slabs",
        )
        for x in res.get(k, [])
    ]
    if not section.checks:
        return []
    rows = []
    for name in dict.fromkeys(names):
        c = section.checks.get(name)
        if c is None:
            rows.append([name, CHECK_STATUS["designed"], "", "", ""])
            continue
        status = CHECK_STATUS[c.status]
        if c.status != "designed" and c.design_run_at and c.design_run_at != res.get("run_at"):
            status += " (on an earlier design)"
        rows.append([name, status, c.by, clock.show(c.at or "")[:10], c.comment])
    return rows


def _elements(res: dict) -> list[str]:
    out = [f"{p['element']} (bored pile)" for p in res.get("piles", [])]
    out += [
        f"{w['element']} (combi wall: steel tube king piles with concrete infill)"
        for w in res.get("combi_walls", [])
    ]
    out += [f"{b['element']} ({KIND.get(b.get('kind'), 'beam').lower()})" for b in res.get("beams", [])]
    out += [f"{s['element']} (deck slab)" for s in res.get("slabs", [])]
    out += [
        f"{a['element']} (approach slab to the slab on grade, on a ledge of the rear beam)"
        for a in res.get("approach_slabs", [])
    ]
    out += [
        f"{w['element']} (steel sheet pile wall"
        + (
            f", {w['design']['section']})"
            if (w.get("design") or {}).get("section")
            else ", straining actions only)"
        )
        for w in res.get("sheet_pile_walls", [])
    ]
    out += [
        f"{w['element']} (reinforced concrete diaphragm wall, {w['design']['thickness']:g} mm thick)"
        for w in res.get("diaphragm_walls", [])
        if w.get("design")
    ]
    return out


def _introduction(r: Report, project: Project, section: Section, res: dict, detail: str) -> None:
    r.h(1, "1. Introduction")
    r.h(2, "1.1 Purpose of the report")
    r.p(
        f"This report presents the structural {'calculations' if detail == 'detailed' else 'design results'} "
        f"of {section.name} of {project.info.name}. It documents the design assumptions and demonstrates that "
        "the reinforced concrete and steel elements of the section satisfy the Ultimate Limit State (ULS) and "
        "Serviceability Limit State (SLS) requirements, and gives the reinforcement of each element."
    )
    r.h(2, "1.2 Scope of work")
    r.p("The section comprises the following structural elements:")
    r.bullets(_elements(res))
    r.h(2, "1.3 Methodology overview")
    r.bullets(
        [
            "Straining actions: taken from the Plaxis 3D model of the section (node results per load "
            "combination), within the section's working zone, with the load multipliers of the section applied.",
            "Member design: limit state design to BS EN 1992-1-1 and BS EN 1993 with the partial factor approach "
            "of BS 6349. Concrete sections are designed for axial force with biaxial bending (N–M interaction "
            "as in Oasys AdSec), shear and crack width.",
            "Durability: concrete covers, crack width limits and steel corrosion allowances for the design life "
            "in a marine environment, to BS 6349-1-4.",
        ]
    )
    r.h(2, "1.4 Units and datum")
    r.p(
        "All units are SI units, unless stated otherwise. Levels (z) are those of the Plaxis model, in metres."
    )


def _criteria(r: Report, s: DesignSettings, section: Section, res: dict) -> None:
    pf, m, cr, d = s.partial_factors, s.materials, s.cracking, s.durability
    r.h(1, "2. Design criteria")
    r.h(2, "2.1 Design life and design standards")
    r.p(f"The structure is designed for a {s.design_life_years}-year design life, to:")
    r.bullets(
        [
            "BS 6349-1-1, BS 6349-1-2, BS 6349-1-4 and BS 6349-2: Maritime works.",
            "BS EN 1990: Basis of structural design.",
            "BS EN 1992-1-1: Design of concrete structures.",
            "BS EN 1993-1-1, BS EN 1993-1-6 and BS EN 1993-5: Design of steel structures, shells and piling.",
        ]
    )
    r.h(2, "2.2 Material specifications")
    r.kv(
        [
            ("Concrete (piles, slabs, beams)", m.concrete),
            ("Combi wall infill concrete", m.infill_concrete),
            ("Reinforcement", f"{s.reinforcement.grade} to BS 4449"),
            ("Tube and casing steel", m.structural_steel),
            ("Sheet pile steel", m.sheet_pile_steel),
            ("Bars used", ", ".join(f"Ø{x}" for x in s.reinforcement.bar_diameters)),
        ]
    )
    r.h(2, "2.3 Durability")
    r.h(3, "Crack width limits")
    limits = sorted(set().union(*(_limits(x) for x in section.elements.values())))
    r.p(
        "Crack widths are checked under the quasi-permanent (QP) combinations (BS EN 1990 6.5.3), limit "
        + (" / ".join(f"{v:g}" for v in limits) or "0.2")
        + " mm. No crack width check applies inside a steel casing or tube. Slabs and beams take their own "
        "limit on each face:"
    )
    rows = [
        [name, f"{e.crack_width_limit:g}", f"{getattr(e, 'crack_width_limit_bottom', e.crack_width_limit):g}"]
        for name, e in section.elements.items()
        if _limit(e) is not None
    ]
    if rows:
        r.table(["Element", "Top face / pile (mm)", "Bottom face (mm)"], rows)
    r.h(3, "Concrete cover")
    cv = d.covers
    r.kv(
        [
            (
                "Covers from",
                "BS 6349-1-4 (project values)" if d.cover_code == "bs6349" else "BS EN 1992-1-1 Table 4.4N",
            ),
            ("Piles", f"{cv.piles:g} mm"),
            ("Combi wall infill", f"{cv.combi_infill:g} mm"),
            ("Slab top / bottom", f"{cv.slab_top:g} / {cv.slab_bottom:g} mm"),
            ("Beams", f"{cv.beams:g} mm"),
        ]
    )
    r.h(3, "Corrosion allowance for structural steel")
    co = d.corrosion
    r.kv(
        [
            (
                "Allowances from",
                "BS 6349-1-4:2021 mean values" if d.corrosion_code == "bs6349" else "BS EN 1993-5 Table 4.2",
            ),
            ("Pile casing", f"{co.casing:g} mm over {s.design_life_years} years"),
            (
                "Combi wall tube",
                "by zone, in the table below"
                if any(
                    getattr(e, "corrosion_zones", None)
                    for e in section.elements.values()
                    if e.kind == "combi_wall"
                )
                else f"{co.combi_tube:g} mm over {s.design_life_years} years",
            ),
            ("Sheet piles, per face", f"{co.sheet_pile_per_face:g} mm over {s.design_life_years} years"),
        ]
    )
    n_tab = 0
    for name, el in section.elements.items():
        zones = getattr(el, "corrosion_zones", None)
        if not zones:
            continue
        top = "top"
        rows = []
        if el.kind == "combi_wall":
            for z in zones:
                rows.append(
                    [
                        f"{top} to {z.bottom_level:g}",
                        z.outside,
                        z.inside,
                        el.tube_thickness - z.outside - z.inside,
                    ]
                )
                top = f"{z.bottom_level:g}"
            n_tab += 1
            r.caption(
                f"Table 2-{n_tab}: Loss of thickness of the {name} tube, over {s.design_life_years} years"
            )
            r.table(["Level (m)", "Outside (mm)", "Inside (mm)", "Remaining wall (mm)"], rows)
            r.p("The last zone continues to the toe.")
        elif el.kind == "sheet_pile_wall":
            for z in zones:
                rows.append([f"{top} to {z.bottom_level:g}", z.front, z.back])
                top = f"{z.bottom_level:g}"
            n_tab += 1
            r.caption(f"Table 2-{n_tab}: Loss of thickness of the {name}, over {s.design_life_years} years")
            r.table(["Level (m)", "Front face (mm)", "Back face (mm)"], rows)
    r.h(2, "2.4 Partial factors and design assumptions")
    r.kv(
        [
            ("γc / γs", f"{pf.gamma_c:g} / {pf.gamma_s:g}"),
            ("γc / γs accidental and seismic", f"{pf.gamma_c_accidental:g} / {pf.gamma_s_accidental:g}"),
            ("γM0 / γM1", f"{pf.gamma_m0:g} / {pf.gamma_m1:g}"),
            ("National Annex to EN 1992-1-1", ANNEX_NAMES[pf.national_annex]),
            (
                "αcc",
                f"{pf.acc_bending:g}"
                if pf.acc_bending == pf.acc_other
                else f"{pf.acc_bending:g} in bending and axial load, {pf.acc_other:g} for the rest",
            ),
            ("Concrete area", "net of the bars" if pf.deduct_bar_area else "gross (as AdSec)"),
            (
                "Reinforcement curve",
                "B500B strain hardening, fyd to 1.08 fyd at 5%, bars to 4.5% (as AdSec)"
                if pf.steel_curve == "adsec"
                else "horizontal top branch at fyd",
            ),
            (
                "Plate moments",
                "positive read from the results (Auto; see each slab and beam)"
                if s.plate_positive_moment == "auto"
                else f"positive = {s.plate_positive_moment}",
            ),
            (
                "Shear checked at",
                f"{s.shear_check_distance} from the support face in beams; 2d from the pile faces in slabs",
            ),
            (
                "Beam bending and shear",
                "peak × beam width" if s.beam_actions == "peak_width" else "integrated over the model width",
            ),
            ("Creep coefficient φ (QP stresses)", f"{cr.creep_coefficient:g}"),
            (
                "Restraint: T1, T2, α, K1",
                f"{cr.early_age_drop:g} °C, {cr.seasonal_drop:g} °C, {cr.thermal_expansion:g} µε/°C, "
                f"{cr.creep_factor:g}",
            ),
        ]
    )
    r.h(2, "2.5 Limit states and load combinations")
    r.p(
        "The load combinations are those of the Plaxis workbook, one sheet per element and combination. ULS "
        "combinations design the sections; QP combinations are used for crack widths only. N is taken "
        "compression positive (Plaxis N × −1) for concrete elements and with the Plaxis sign for steel."
    )
    combos = sorted(_combinations(res))
    if combos:
        r.p("Combinations governing at least one element: " + ", ".join(combos) + ".")
    factors = getattr(section, "load_factors", None) or []
    if factors:
        r.table(
            ["Load multiplier", "Sheets"],
            [[f"× {f.factor:g}", ", ".join(f.sheets)] for f in factors if getattr(f, "sheets", None)],
        )
    _joints(r, s, res.get("joints"))


def _joints(r: Report, s: DesignSettings, j: dict | None) -> None:
    """2.6: where the expansion joints are and the segment lengths the restraint checks use."""
    if not j or not j.get("segments"):
        return
    rules = s.joints
    r.h(2, "2.6 Expansion joints")
    r.p(
        f"The berth ({j['berth_length_m']:.1f} m, from {j.get('runs_from', 'the inputs')}) is split by "
        f"{len(j['joints'])} expansion joints into segments of at most {rules.max_segment:g} m and at least "
        f"{rules.min_segment:g} m, as nearly equal as possible"
        + (
            ", mid-way between two rows of piles"
            if j.get("position") == "midway"
            else ", at a doubled row of piles"
            if j.get("position") == "at_row"
            else ""
        )
        + (
            f", at least {rules.furniture_clearance:g} m clear of the quay furniture"
            if rules.furniture_clearance and j.get("furniture")
            else ""
        )
        + (", with a joint at each corner" if rules.at_corners and len(j.get("runs") or []) > 1 else "")
        + "."
        + (
            " Each beam and slab's restraint check takes the longest segment of its part of the berth as the "
            "length between movement joints."
            if rules.use_in_restraint
            else ""
        )
    )
    r.table(
        ["Segment", "From (m)", "To (m)", "Length (m)"],
        [[g["name"], f"{g['start']:.1f}", f"{g['end']:.1f}", f"{g['length']:.1f}"] for g in j["segments"]],
    )
    for w in j.get("warnings") or []:
        r.note(w)


def _limit(element: Any) -> float | None:
    return getattr(element, "crack_width_limit", None)


def _limits(element: Any) -> set[float]:
    return {v for v in (_limit(element), getattr(element, "crack_width_limit_bottom", None)) if v is not None}


def _combinations(res: dict) -> set[str]:
    out: set[str] = set()

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            c = x.get("combination")
            if isinstance(c, str) and c and c != "no crack check":
                out.add(c)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk({k: v for k, v in res.items() if k != "skipped"})
    return out


def _sections(r: Report, section: Section, res: dict) -> None:
    r.h(1, "3. Design of sections for strength and serviceability")
    r.h(2, "3.1 General")
    r.p(
        "Reinforced concrete sections are designed to BS EN 1992-1-1 for ULS and SLS as defined in BS EN 1990. "
        "Piles and the combi wall infill are checked for N with biaxial bending with the N–M interaction of the "
        "circular section (parabola-rectangle concrete, bilinear steel), matching Oasys AdSec; each pile is "
        "divided into parts where its cage changes. The ratio below is the acting moment over the moment "
        "capacity at the same N."
    )
    rows = []
    for w in res.get("combi_walls", []):
        t = w.get("tube") or {}
        g = t.get("governing") or {}
        if t:
            zone = f", {g['zone']}" if g.get("zone") else ""
            m, mrd = (None if v is None else float(v) for v in (g.get("M_kNm"), g.get("M_Rd_kNm")))
            combo = _sheet(w["element"], g.get("combination"))
            if m is not None and mrd:
                # As the office tables: bending alone, then with the N–M (and buckling) interaction.
                rows.append(
                    [
                        f"{part_name(w['element'], 'steel')}{zone}",
                        "N.A",
                        round(abs(m) / mrd, 3),
                        m,
                        mrd,
                        combo,
                    ]
                )
            rows.append(
                [
                    f"{part_name(w['element'], 'steel')}{zone} (considering interaction between moment and normal)",
                    "N.A",
                    t.get("utilisation"),
                    m,
                    mrd,
                    combo,
                ]
            )
        rows += _part_rows(part_name(w["element"], "infill"), w.get("infill") or {}, w["element"])
    for p in res.get("piles", []):
        rows += _part_rows(p["element"], p)
        t = (p.get("casing") or {}).get("tube") or {}
        if t:
            g = t.get("governing") or {}
            m, mrd = (None if v is None else float(v) for v in (g.get("M_kNm"), g.get("M_Rd_kNm")))
            rows.append(
                [
                    f"{p['element']} – steel casing (considering interaction between moment and normal)",
                    "N.A",
                    t.get("utilisation"),
                    m,
                    mrd,
                    _sheet(p["element"], g.get("combination")),
                ]
            )
    for b in res.get("beams", []):
        g = (b.get("bending") or {}).get("governing") or {}
        cracks = [c.get("wk") for c in (b.get("cracks") or {}).values() if c.get("wk") is not None]
        rows.append(
            [
                b["element"],
                max(cracks) if cracks else "N.A",
                (b.get("bending") or {}).get("utilisation"),
                g.get("Mv_kNm"),
                g.get("MRd_v_kNm"),
                _sheet(b["element"], g.get("combination")),
            ]
        )
    r.caption(f"Table 3-1: Summary of design results for {section.name}")
    r.table(
        [
            "Element",
            "Crack width (mm)",
            "Ultimate moment / moment capacity",
            "Acting moment (kN.m)",
            "Moment capacity (kN.m)",
            "Governing load combination",
        ],
        rows,
    )
    r.note(
        "Beams: vertical bending with the horizontal moment and N (EN 1992-1-1 5.8.9); the ratio is the check."
    )
    for s in res.get("slabs", []):
        _slab_summary(r, s)
    for w in res.get("sheet_pile_walls", []):
        _spw_summary(r, w)
    for w in res.get("diaphragm_walls", []):
        _dwall_summary(r, w)
    _shear_summary(r, res)
    _punching_summary(r, res)
    _steel_summary(r, res)
    # A combi wall shows as its two parts, so the one that fails is named.
    failing = [
        name
        for k in ("piles", "combi_walls", "diaphragm_walls", "beams", "slabs", "approach_slabs")
        for x in res.get(k, [])
        if not x.get("passed")
        for name in (failing_parts(x) or [x["element"]] if k == "combi_walls" else [x["element"]])
    ]
    if failing:
        r.note("Not passing: " + ", ".join(failing) + ". See the notes of each element in the appendix.")
    for s in res.get("skipped", []):
        r.note(s)


def _sheet(element: str, combination: Any) -> Any:
    """The combination as the workbook's sheet name, e.g. Pile(1)-PT-C-Apron, as the office tables."""
    element = element.split(" · ")[0]  # a corner berth's part: the element's own sheets
    return f"{element}-{combination}" if isinstance(combination, str) and combination else combination


def _part_rows(name: str, p: dict, element: str | None = None) -> list[list[Any]]:
    """One row per station (part) of a pile: crack width, M/MRd, MEd, MRd and combination."""
    element = element or name
    stations = p.get("governing_sets") or []
    cracks = {(c["top"], c["bottom"]): c["wk_mm"] for c in (p.get("cracks") or {}).get("stations", [])}
    rows = []
    for k, st in enumerate(stations, 1):
        g = st.get("governing") or {}
        label = name if len(stations) == 1 else f"{name} – Part {k}"
        label += f" ({st['top']:g} to {st['bottom']:g} m, {st['cage']})"
        wk = cracks.get((st["top"], st["bottom"]))
        rows.append(
            [
                label,
                "N.A" if wk is None else wk,
                g.get("moment_ratio"),
                g.get("M_kNm"),
                g.get("M_Rd_kNm"),
                _sheet(element, g.get("combination")),
            ]
        )
    if not rows and p:
        g = p.get("governing") or {}
        rows.append(
            [
                name,
                (p.get("cracks") or {}).get("wk_mm"),
                p.get("utilisation"),
                g.get("M_kNm"),
                g.get("M_Rd_kNm"),
                _sheet(element, g.get("combination")),
            ]
        )
    return rows


def _strip_label(s: dict, row: dict) -> str:
    if row["strip"] == "all":  # bars over the whole deck (across the strips), or one of their zones
        return f"{s['element']} – {row['moment']} – {row['label']} – {row['face']}"
    a, b = row["station"]
    return f"{s['element']} – {row['moment']} – Station {a:g} to {b:g} – {row['strip'].capitalize()} Strip"


def _slab_summary(r: Report, s: dict) -> None:
    sd = s.get("strip_design")
    if sd and s.get("box"):
        r.image(slab_stations(sd, s["box"]), f"Figure 3-1: {s['element']} strips and stations")
    if sd:
        r.caption(
            f"Table 3-2: Summary of design results for {s['element']} ({s.get('thickness_mm', 0):g} mm)"
        )
        table = sd.get("table") or []
        r.table(
            [
                "Slab",
                "Crack width (mm)",
                "Ultimate moment / moment capacity",
                "Acting moment (kN.m/m)",
                "Moment capacity (kN.m/m)",
                "Governing load combination",
                "Bottom bars",
                "Top bars",
            ],
            [
                [
                    f"{x['moment']} – {x['label']}"
                    + ("" if x["strip"] == "all" else f" – {x['strip'].capitalize()} Strip")
                    + (" (bars set by the user)" if x.get("user_set") else ""),
                    x.get("wk_mm"),
                    x.get("ratio"),
                    x.get("M_kNm_per_m"),
                    x.get("MRd_kNm_per_m"),
                    _sheet(s["element"], x.get("combination")),
                    x["bars"].get("bottom", "–"),
                    x["bars"].get("top", "–"),
                ]
                for x in table
            ],
        )
        r.note(
            f"Stations are distances ({sd['along']}) from the {sd['from']}, on the sea side, increasing towards "
            f"the rear. Column strips are {sd['column_width_m']:g} m wide on the lines of piles, field strips "
            f"{sd['field_width_m']:g} m between them; moments are per metre, "
            + (
                "averaged across the strip"
                if sd.get("across") == "average"
                else "the largest node across the strip"
            )
            + ", and every "
            "column (field) strip along the berth is designed together. Bars along the strips are given per "
            "station; bars along the berth are one mesh over the whole deck, with zones of additional bars "
            "only where it needs more. Each row shows its worst face; Appendix A has both."
        )
        return
    rows = []
    rest = (s.get("restraint") or {}).get("layers") or {}
    for k, lay in (s.get("layers") or {}).items():
        zones = lay.get("zones") or []
        extra = ""
        if zones:
            by_area = sorted(zones, key=lambda z: z["as_mm2_per_m"])
            extra = f"{len(zones)} zones, + {by_area[0]['label']} to + {by_area[-1]['label']} (Appendix A)"
        rows.append(
            [
                f"{s['element']} – {MOMENT.get(k, k)}",
                lay["basic"]["label"],
                extra or ("mesh only" if lay.get("mode") == "mesh_only" else "none needed"),
                (rest.get(k) or {}).get("wk"),
                lay.get("utilisation"),
            ]
        )
    r.caption(f"Table 3-2: Summary of design results for {s['element']} ({s.get('thickness_mm', 0):g} mm)")
    r.table(["Slab", "Mesh", "Additional bars", "Crack width (mm)", "Utilisation"], rows)
    r.note(
        "M11 is the moment about the slab's local 1 axis (reinforcement in X direction), "
        "M22 about the 2 axis (reinforcement in Y direction). "
        "Crack widths are those of restrained temperature and shrinkage on the mesh."
    )


MOMENT = {
    "bottom_x": "M11 bottom (reinforcement in X direction)",
    "top_x": "M11 top (reinforcement in X direction)",
    "bottom_y": "M22 bottom (reinforcement in Y direction)",
    "top_y": "M22 top (reinforcement in Y direction)",
}


def _shear_summary(r: Report, res: dict) -> None:
    piles = [(p["element"], p.get("shear")) for p in res.get("piles", []) if p.get("shear")]
    piles += [
        (part_name(w["element"], "infill"), (w.get("infill") or {}).get("shear"))
        for w in res.get("combi_walls", [])
        if (w.get("infill") or {}).get("shear")
    ]
    beams = [b for b in res.get("beams", []) if (b.get("shear") or {}).get("link")]
    if not piles and not beams and not res.get("slabs"):
        return
    r.h(2, "3.2 Shear")
    if piles:
        rows = []
        for name, sh in piles:
            g = sh.get("governing") or {}
            links = ", ".join(dict.fromkeys(z["link"] for z in sh.get("zones", [])))
            rows.append([name, g.get("V_kN"), g.get("N_kN"), links, sh.get("utilisation")])
        r.caption("Table 3-3: Shear in the piles")
        r.table(["Pile", "Q (kN)", "Nu (kN)", "As (links)", "Utilisation"], rows)
    if beams:
        rows = []
        for b in beams:
            sh = b["shear"]
            g = sh.get("governing") or {}
            link = sh["link"]
            rows.append(
                [
                    b["element"],
                    g.get("V_kN"),
                    g.get("N_kN"),
                    f"Ø{link['phi']:g} @ {link['spacing_mm']:g}",
                    link.get("legs"),
                    sh.get("utilisation"),
                ]
            )
        r.caption("Table 3-4: Shear in the beams")
        r.table(["Beam", "Q (kN)", "Nu (kN)", "As", "Number of legs", "Utilisation"], rows)
    for s in res.get("slabs", []):
        sh = s.get("shear") or {}
        if not sh:
            continue
        g = sh.get("governing") or {}
        r.p(
            f"{s['element']}: one-way shear per metre, {sh.get('method', '')}. Largest {_fmt(g.get('V_kN_per_m'))} kN/m "
            f"({g.get('combination')}, X {g.get('x')}, Y {g.get('y')}) against VRd,c {_fmt(g.get('VRd_c_kN_per_m'))} kN/m; "
            f"links in {sh.get('cells_needing_links', 0)} cells"
            + (f", heaviest {sh['heaviest']['label']}." if sh.get("heaviest") else ".")
        )


def _punch_rows(s: dict) -> list[tuple[str, dict]]:
    """A slab's punching designs with their labels: one per pile type when unified (its worst head's
    design, used on every head of the type), else one per head."""
    types = [t for t in s.get("punching_types") or [] if t.get("unified")]
    if types:
        return [
            (
                f"{t['pile']}, all {t['heads']} heads (worst at {t['governing_x']:g}, {t['governing_y']:g})",
                t,
            )
            for t in types
        ]
    return [(f"{q['pile']} ({q['x']:g}, {q['y']:g})", q) for q in s.get("punching") or []]


def _punching_summary(r: Report, res: dict) -> None:
    rows = []
    unified = False
    for s in res.get("slabs", []):
        unified = unified or any(t.get("unified") for t in s.get("punching_types") or [])
        for label, q in _punch_rows(s):
            face = q["vEd_face_MPa"] / q["vRd_max_MPa"]
            if face > 1:
                links = f"FAILS at the pile face: vEd,0 {q['vEd_face_MPa']:.2f} > vRd,max {q['vRd_max_MPa']:.2f} MPa"
            elif q.get("kmax_ratio", 0) > 1 and q.get("needs_reinforcement"):
                links = "FAILS: over kmax · vRd,c, links cannot carry it"
            elif q.get("perimeters"):
                links = f"{q['perimeters']} perimeters @ {q['radial_spacing_mm']} mm, {q['asw_mm2_per_perimeter']} mm² each"
            else:
                links = "NO NEED FOR R.F.T"
            if q.get("added_bars"):
                links += f"; added {q['added_bars']}"
            rows.append(
                [
                    label,
                    q.get("utilisation_no_links", q.get("utilisation")),
                    q.get("utilisation_with_links")
                    if q.get("perimeters")
                    else (round(face, 3) if face > 1 else "-"),
                    links,
                    q.get("combination"),
                ]
            )
    if rows:
        r.h(2, "3.3 Punching")
        r.caption("Table 3-5: Punching of the slab over the piles (EN 1992-1-1 6.4)")
        if unified:
            r.p(
                "One punching design per pile type, as detailed on site: every head of a type takes the "
                "design of its worst head, with links enough for all of them."
            )
        r.table(
            [
                "Pile (X, Y)",
                "Punching utilisation, concrete only",
                "Punching utilisation, concrete and reinforcement",
                "Punching reinforcement",
                "Governing load combination",
            ],
            rows,
        )


def overall_ratio(steel: dict) -> float | None:
    """The main bars' volume over the element's concrete, in %; worked out for older results."""
    if steel.get("ratio_pct") is not None:
        return steel["ratio_pct"]
    if steel.get("longitudinal_kg") and steel.get("concrete_m3"):
        return round(100 * steel["longitudinal_kg"] / STEEL_DENSITY / steel["concrete_m3"], 2)
    return None


def _steel_summary(r: Report, res: dict) -> None:
    rows = []
    for p in res.get("piles", []):
        st = p.get("steel") or {}
        rows.append(
            [
                p["element"],
                overall_ratio(st),
                st.get("kg_per_m3", p.get("steel_ratio_kg_m3")),
                st.get("element_total_t"),
            ]
        )
    for w in res.get("combi_walls", []):
        st = (w.get("infill") or {}).get("steel") or {}
        rows.append(
            [
                part_name(w["element"], "infill"),
                overall_ratio(st),
                st.get("kg_per_m3"),
                st.get("element_total_t"),
            ]
        )
    for b in res.get("beams", []):
        st = b.get("steel") or {}
        rows.append(
            [
                b["element"],
                overall_ratio(st),
                st.get("kg_per_m3"),
                st.get("element_total_t", st.get("total_t")),
            ]
        )
    for s in res.get("slabs", []):
        st = s.get("steel") or {}
        rows.append([s["element"], overall_ratio(st), st.get("kg_per_m3"), st.get("total_t")])
    if rows:
        r.h(2, "3.4 Reinforcement quantities")
        r.caption("Table 3-6: Reinforcement per element")
        r.table(["Element", "Overall ρ, main bars (%)", "kg/m³ incl. links", "Total (t)"], rows)
        r.note(
            "Overall ρ is the main bars' volume over the whole element's concrete, laps included; the "
            "ratio at the pile head, where the cage is heaviest, is in each pile's calculation."
        )


def _approach_summary(r: Report, a: dict) -> None:
    """The approach slab and its ledge on the rear beam, per metre."""
    b = a.get("bending") or {}
    led = a.get("ledge") or {}
    r.h(2, "3.6 Approach slab and rear beam ledge")
    r.p(
        f"The approach slab ({a.get('length_m', 0):g} m long, {a.get('thickness_mm', 0):g} mm thick, "
        f"{a.get('concrete')}) links the quay to the existing slab on grade. It rests on an elastomeric bearing "
        f"strip on a ledge of the rear beam, with a {a.get('joint_mm', 0):g} mm expansion joint, and is designed per "
        "metre width to BS EN 1992-1-1; the ledge is designed as a nib by strut and tie (BS EN 1992-1-1 6.5 and "
        "Annex J.3), and its load and torque are added to the rear beam."
    )
    rows = []
    for face, label in (("bottom", "Bottom (sagging)"), ("top", "Top (hogging)")):
        f = b.get(face) or {}
        rows.append(
            [
                label,
                f.get("bars"),
                f.get("as_mm2_per_m"),
                f.get("M_Ed_kNm"),
                f.get("M_Rd_kNm"),
                f"{f.get('wk_mm')} / {f.get('wk_limit_mm')}",
                f.get("utilisation"),
            ]
        )
    r.caption("Table 3-8: Approach slab, per metre width")
    r.table(["Face", "Bars", "As (mm²/m)", "MEd (kNm/m)", "MRd (kNm/m)", "wk / limit (mm)", "Ratio"], rows)
    sh = a.get("shear") or {}
    r.p(
        f"Shear at d from the ledge: VEd {sh.get('V_Ed_kN')} kN/m against VRd,c {sh.get('V_Rd_c_kN')} kN/m"
        + (
            f"; links of {sh['links_mm2_per_m2']} mm² per m² are needed near the ledge."
            if sh.get("links_mm2_per_m2")
            else ", no links needed."
        )
    )
    u = led.get("utilisations") or {}
    r.caption("Table 3-9: Ledge on the rear beam, per metre")
    r.table(
        ["Check", "Value", "Ratio"],
        [
            [
                "Tie bars (top)",
                f"{(led.get('tie') or {}).get('bars')}, Ft {led.get('F_t_kN_per_m')} kN/m",
                u.get("tie"),
            ],
            ["Crack width (QP)", f"{(led.get('crack') or {}).get('wk_mm')} mm", u.get("crack")],
            ["Bearing node", f"{(led.get('bearing') or {}).get('sigma_MPa')} MPa", u.get("bearing")],
            ["Shear at the beam face", f"β = {(led.get('shear') or {}).get('beta')}", u.get("shear")],
            ["Compression node at the face", f"x = {led.get('x_node_mm')} mm", u.get("node")],
        ],
    )


def _approach(r: Report, a: dict) -> None:
    """Appendix: the approach slab and its ledge in full."""
    b = a.get("bending") or {}
    led = a.get("ledge") or {}
    rb = led.get("rear_beam") or {}
    r.h(1, f"{a['element']}: approach slab and rear beam ledge")
    r.kv(
        [
            ("Slab", f"{a.get('length_m')} m × {a.get('thickness_mm')} mm, {a.get('concrete')}"),
            ("Covers", f"top {a.get('cover_top_mm')} mm, bottom {a.get('cover_bottom_mm')} mm"),
            (
                "Span",
                f"{a.get('span_m')} m"
                + (
                    " (ledge to slab on grade)"
                    if a.get("far_support")
                    else " unsupported, then on the ground"
                ),
            ),
            (
                "Largest sagging moment",
                f"{(b.get('bottom') or {}).get('M_Ed_kNm')} kNm/m at {a.get('M_sag_at_m')} m",
            ),
            (
                "Largest hogging moment",
                f"{(b.get('top') or {}).get('M_Ed_kNm')} kNm/m at {a.get('M_hog_at_m')} m",
            ),
            ("Bottom bars", (b.get("bottom") or {}).get("bars")),
            ("Top bars", (b.get("top") or {}).get("bars")),
            (
                "Distribution bars",
                f"bottom {((a.get('distribution') or {}).get('bottom') or {}).get('bars')}, top {((a.get('distribution') or {}).get('top') or {}).get('bars')}",
            ),
            (
                "Reaction on the ledge",
                f"ULS {(a.get('reaction') or {}).get('uls_kN_per_m')} kN/m, QP {(a.get('reaction') or {}).get('qp_kN_per_m')} kN/m",
            ),
            ("Utilisation", a.get("utilisation")),
            ("Result", _ok(a.get("passed"))),
        ]
    )
    r.bullets(a.get("notes") or [])
    r.h(2, "Ledge (nib), strut and tie")
    r.kv(
        [
            (
                "Ledge",
                f"{led.get('projection_mm')} mm projection × {led.get('depth_mm')} mm deep, top {led.get('top_below_beam_top_mm')} mm below the beam top",
            ),
            (
                "Load F (ULS)",
                f"{led.get('F_Ed_kN_per_m')} kN/m at a_c = {led.get('a_F_mm')} mm, H = {led.get('H_Ed_kN_per_m')} kN/m",
            ),
            (
                "Lever arm",
                f"d = {led.get('d_mm')} mm, z = {led.get('z_mm')} mm, tan θ = {led.get('tan_theta')}",
            ),
            ("Tie force Ft", f"{led.get('F_t_kN_per_m')} kN/m"),
            (
                "Tie bars",
                f"{(led.get('tie') or {}).get('bars')} ({(led.get('tie') or {}).get('as_mm2_per_m')} / {(led.get('tie') or {}).get('as_req_mm2_per_m')} mm²/m); {(led.get('tie') or {}).get('detail')}",
            ),
            (
                "Links",
                f"{(led.get('links') or {}).get('bars') or 'none'}: {(led.get('links') or {}).get('rule')}",
            ),
            (
                "Bearing node",
                f"{(led.get('bearing') or {}).get('sigma_MPa')} ≤ {(led.get('bearing') or {}).get('sigma_Rd_MPa')} MPa",
            ),
            (
                "Shear at the face",
                f"β·VEd = {(led.get('shear') or {}).get('beta')} × {(led.get('shear') or {}).get('V_Ed_kN')} kN ≤ VRd,c {(led.get('shear') or {}).get('V_Rd_c_kN')} kN",
            ),
            (
                "Crack width (QP)",
                f"{(led.get('crack') or {}).get('wk_mm')} mm ≤ {(led.get('crack') or {}).get('limit_mm')} mm",
            ),
            (
                "Hanger bars in the rear beam",
                f"{(led.get('hanger') or {}).get('bars')} ({(led.get('hanger') or {}).get('as_req_mm2_per_m')} mm²/m), in addition to its links",
            ),
            (
                "On the rear beam",
                f"{rb.get('line_load_uls_kN_per_m')} kN/m and a {rb.get('wheel_uls_kN')} kN wheel (ULS), {rb.get('eccentricity_mm')} mm off its centre line",
            ),
            ("Utilisation", led.get("utilisation")),
            ("Result", _ok(led.get("passed"))),
        ]
    )
    r.bullets(led.get("notes") or [])


def _displacements(r: Report, section: Section) -> None:
    """The displacements typed in as received from the geotechnical team, against their limits."""
    rows = [
        [
            d.what,
            d.combination,
            d.value,
            "–" if d.limit is None else d.limit,
            "No limit" if d.passed is None else "OK" if d.passed else "NOT OK",
            d.source,
        ]
        for d in section.displacements
    ]
    if not rows:
        return
    r.h(2, "3.5 Displacements")
    r.p(
        "Displacements of the section as received from the geotechnical team, checked against their limits "
        "(the value's magnitude against the limit)."
    )
    r.caption("Table 3-7: Displacements")
    r.table(["What", "Combination or phase", "Displacement (mm)", "Limit (mm)", "Check", "Source"], rows)


WHERE_KINDS = ("piles", "combi_walls", "beams", "slabs", "sheet_pile_walls", "diaphragm_walls")


def where_rows(results: dict) -> list[list[Any]]:
    """One row per governing check (the AdSec sets left out): where its load was taken, so each can be
    traced to the Plaxis result it came from."""
    rows = []
    for kind in WHERE_KINDS:
        for d in results.get(kind) or []:
            for w in d.get("where") or []:
                if w["check"].startswith(("AdSec set", "Concrete infill: AdSec set")):
                    continue
                f = w.get("factor")
                rows.append(
                    [
                        d.get("element"),
                        w["check"],
                        (w.get("combination") or "–") + (f" (× {f:g})" if f and abs(f - 1) > 1e-9 else ""),
                        w["forces"].split(": ", 1)[-1],
                        f"{w['x']:.2f}",
                        f"{w['y']:.2f}",
                        f"{w['z']:.2f}",
                        "–" if w.get("width_mm") is None else f"{w['width_mm']:,} mm",
                    ]
                )
    return rows


def _where(r: Report, res: dict) -> None:
    rows = where_rows(res)
    if not rows:
        return
    r.h(2, "3.9 Where each governing load comes from")
    r.p(
        "Each governing load with the place it was taken from in the Plaxis results (X, Y, Z of the node, in "
        "the model's axes), its combination and the multiplier on that combination's sheet. For a beam, the "
        "width is the plate width its per-metre results were integrated over (results per metre × width). "
        "Every pile of an element, every king pile of a combi wall and every point of a wall or beam is "
        "checked; the row names the one that governs."
    )
    r.caption("Table 3-10: Where each governing load comes from")
    r.table(["Element", "Check", "Combination", "Forces", "X (m)", "Y (m)", "Z (m)", "Width"], rows)


def _joint_extra(j: dict) -> str:
    stretches = j.get("stretches") or []
    if stretches:
        return "; ".join(
            (s["bars"] or {}).get("label")
            or f"{s['additional_mm2_per_m']} mm²/m more from {s['from_m']:g} to {s['to_m']:g} m: no allowed bar fits"
            for s in stretches
        )
    if j.get("additional"):
        return j["additional"]["label"]
    return "None" if j.get("passed") else j.get("status") or "–"


def _construction_joints(r: Report, res: dict, rules: dict) -> None:
    """Every construction joint set on the elements: its check and the bars it needs there."""
    from .design.construction_joints import summary

    joints = summary(res)
    if not joints:
        return
    r.h(2, "3.7 Construction joints")
    r.p(
        "Each construction joint set on an element is checked with the Plaxis actions at it (ULS): shear "
        "across the joint to EN 1992-1-1 6.2.5: vEdi = β VEd / (z bi) with β = 1, vRdi = c fctd + μ σn + "
        "ρ fyd μ ≤ 0.5 ν fcd, c fctd = 0 when σn is tension, As = ρ b h. "
        + _joint_rules(rules)
        + " Where the bars crossing the joint are not enough, the additional bars at that joint are given."
    )
    r.caption("Table 3-8: Construction joints")
    rows = []
    for j in joints:
        unit = "mm²/m" if j.get("provided_mm2_per_m") is not None else "mm²"
        get = lambda k, j=j: j.get(f"{k}_mm2_per_m", j.get(f"{k}_mm2"))  # noqa: E731
        rows.append(
            [
                j["element"],
                j["where"] + (f" ({j['note']})" if j.get("note") else ""),
                j["surface"],
                (j.get("crossing") or {}).get("label", "–"),
                "–" if get("needed") is None else f"{get('needed')} / {get('provided')} {unit}",
                "–" if j.get("v_Edi_MPa") is None else f"{j['v_Edi_MPa']:.2f} / {j['v_Rdi_MPa']:.2f}",
                _fmt(j.get("utilisation")),
                _joint_extra(j),
                " ".join(j.get("laps") or []) or ("OK" if j.get("passed") else j.get("status", "")),
            ]
        )
    r.table(
        [
            "Element",
            "Joint",
            "Surface",
            "Bars crossing",
            "Needed / provided",
            "vEdi / vRdi (MPa)",
            "Utilisation",
            "Additional bars",
            "Check",
        ],
        rows,
    )


def _joint_rules(rules: dict) -> str:
    return (
        f"z = {rules['lever_arm']:g} d, d = "
        + ("h − cover" if rules["effective_depth"] == "cover" else "to the tension bars")
        + f", σn = N / (b {rules['sigma_n_area']})"
        + (
            ", the slab's largest shear at the joint"
            if rules["actions"] == "peak"
            else ", slab actions averaged over the strip width"
        )
        + (
            "; the joint bars are the shear-friction steel, N through σn, bending checked in the element design."
            if rules["tension"] == "separate"
            else "; the tension steel of N with M is added to the shear-friction steel."
        )
    )


def _joint_calcs(r: Report, d: dict) -> None:
    """The calculation of each construction joint of one element (detailed report)."""
    joints = d.get("construction_joints") or []
    if not joints:
        return
    r.h(2, f"{d.get('key') or d['element']}: construction joints")
    for j in joints:
        r.h(3, j["where"] + (f" ({j['note']})" if j.get("note") else ""))
        if j.get("v_Edi_MPa") is None:
            r.p(j.get("status", "Not checked."))
            continue
        f = j.get("forces") or {}
        per_m = j.get("provided_mm2_per_m") is not None
        unit = "mm²/m" if per_m else "mm²"
        get = lambda k, j=j: j.get(f"{k}_mm2_per_m", j.get(f"{k}_mm2"))  # noqa: E731
        pairs = [
            ("Surface", f"{j['surface']}: c = {j['c']}, μ = {j['mu']} (EN 1992-1-1 6.2.5(2))"),
            ("Governing actions", ", ".join(f"{k} {v}" for k, v in f.items() if v is not None)),
            ("Bars crossing", f"{(j.get('crossing') or {}).get('label', '–')}: {get('provided')} {unit}"),
            (
                "vEdi = V / (z bi)" + (" + torsion's shear flow" if f.get("T_kNm") else ""),
                f"{j['v_Edi_MPa']} MPa",
            ),
            ("σn (compression +)", f"{j.get('sigma_n_MPa')} MPa"),
            ("fctd, fyd", f"{j.get('fctd_MPa')} MPa, {j.get('fyd_MPa')} MPa"),
            ("ρ of the bars left after the tension", f"{j.get('rho_pct')}%"),
            ("vRdi (≤ 0.5 ν fcd)", f"{j['v_Rdi_MPa']} MPa (max {j['v_Rdi_max_MPa']} MPa)"),
            (
                "Steel for tension (N with M)",
                f"{get('tension')} {unit}"
                + (
                    ""
                    if j.get("tension_added", True)
                    else " (shown only: bending is checked in the element design)"
                ),
            ),
            ("Steel for shear friction", f"{get('shear')} {unit}"),
            (
                "Needed / provided",
                f"{get('needed')} / {get('provided')} {unit}: utilisation {_fmt(j.get('utilisation'))}",
            ),
            ("Additional bars at this joint", _joint_extra(j)),
            ("Result", j.get("status", "")),
        ]
        if j.get("method_note"):
            pairs.insert(1, ("Method", j["method_note"]))
        if j.get("averaged_over_m"):
            pairs.insert(
                1, ("Actions", f"mean over {j['averaged_over_m']:g} m along the joint, pile heads left out")
            )
        r.kv(pairs)
        for w in j.get("laps") or []:
            r.note(w)


TOE_WORDS = {
    "tied": "tied at the deck (every head under it moves the same, by the mean head movement of the piles "
    "fixed at their toes) and held at the toe or firm soil level, rotating about it",
    "fixed": "fixed at the toe (no displacement and no rotation), the member being deeply embedded",
    "firm_soil": "held at the toe and at the firm soil level (no displacement at either), the toe rotating",
}


def _deflections(r: Report, est: dict | None) -> None:
    """3.8: the displacements estimated from the straining actions (not a Plaxis displacement run)."""
    if not est or not (est.get("elements") or est.get("skipped")):
        return
    ds = est.get("settings") or {}
    stiffness = (
        "cracked where the moment passes the cracking moment (EN 1992-1-1 7.4.3 for the piles, 0.6 Ecm·Ic for "
        "the combi wall infill, EN 1994-1-1 6.7.3.3)"
        if ds.get("stiffness") == "cracked"
        else "gross (uncracked)"
    )
    r.h(2, "3.8 Estimated displacements from the straining actions")
    r.p(
        "ESTIMATE, not a Plaxis displacement result. Each member's curvature M / EI, from the moments in the "
        f"workbook, is integrated twice along it; piles and walls are {TOE_WORDS.get(ds.get('toe'), '')}, with "
        f"{stiffness} E·I{' and long-term concrete Ec,eff = Ecm / (1 + φ)' if ds.get('long_term') else ''}. "
        "Slabs and beams are a simple strip estimate relative to their supports. The estimate is the members' own "
        "bending: it leaves out the soil springs, the toe moving in the ground, axial shortening and "
        "second-order effects, and it is only as good as the Plaxis moments. Signs follow each member's local "
        "axes; the size and the shape are what it gives."
    )
    if est.get("deck"):
        r.p(est["deck"]["words"])
    base = next((e["baseline_note"] for e in est.get("elements") or [] if e.get("baseline_note")), "")
    r.p(
        f"Movement from: {base}."
        if base
        else "The moments in a Plaxis phase are the total since the model started, construction included, so "
        "this is the total movement. Measuring from the end of construction needs that phase in the workbook."
    )
    rows = [
        [
            e["element"],
            e["combination"],
            e["max_direction"],
            "–" if e.get("head_mm") is None else e["head_mm"],
            e["max_mm"],
            f"{e['max_at']:g} m {'level' if e.get('axis') == 'level' else 'along'}",
        ]
        for e in est.get("elements") or []
    ]
    if rows:
        r.caption("Table 3-10: Estimated displacements (from the straining actions)")
        r.table(["Element", "Combination", "Direction", "Head / top (mm)", "Largest (mm)", "At"], rows)
    r.bullets(
        [
            f"{e['element']}: {e['at']}. {e['boundary']} {e['stiffness']} Combination {e['combination']}: "
            f"{e['combination_note']}."
            for e in est.get("elements") or []
        ]
    )
    r.bullets(est.get("skipped") or [])
    n = 0
    for e in est.get("elements") or []:
        if e.get("axis") == "level":
            n += 1
            r.image(deflected_shape(e), f"Figure 3-{n + 1}: {e['element']}, estimated deflected shape")


def _sets(r: Report, sets: list[dict], title: str) -> None:
    for st in sets or []:
        head = f"{title}, {st.get('top', '')} to {st.get('bottom', '')} m, {st.get('cage', '')}"
        r.h(3, head)
        for key, name in (("uls", "ULS"), ("qp", "QP")):
            rows = [
                [
                    name,
                    x.get("case"),
                    x.get("N_kN"),
                    x.get("M2_kNm"),
                    x.get("M3_kNm"),
                    x.get("combination"),
                    x.get("z"),
                    x.get("utilisation"),
                ]
                for x in st.get(key) or []
            ]
            r.table(["", "Case", "N kN", "M2 kNm", "M3 kNm", "Combination", "z m", "Utilisation"], rows)


AGAIN = "Design it again to add them: this design was made before Triton kept them."


def _member_figures(r: Report, p: dict, tube: dict | None = None, name: str = "") -> None:
    """A pile's (or a king pile infill's) section, N–M diagrams and actions down its length."""
    if not p.get("arrangement"):
        return
    name = name or p["element"]
    what = "infill" if tube is not None or "infill" in name else "pile"
    runs = (p.get("curtailment") or {}).get("runs") or []
    r.h(3, "Diagrams")
    several = len({x["cage"]["label"] for x in runs}) > 1
    r.figure(
        fig.pile_sections(p, tube),
        f"{name}: section{'s with the cage of each length' if several else ' with its cage'}, bars to scale"
        + (", inside the corroded tube" if tube else ""),
        1.0 if several else 0.5,
    )
    special = any(fig._special(q[0]) for q in p.get("points") or [])
    curves = len(runs) > 1 and all(x.get("curve") for x in runs)
    r.figure(
        fig.pile_nm(p),
        f"{name}: N–M interaction of the head cage with every ULS result of the {what}, each at its "
        "resultant moment √(M2² + M3²) on the side of the larger component's sign"
        + (
            "; then each cage below it with the governing sets of its own length, against which those "
            "levels are designed"
            if curves
            else ""
        )
        + (
            ". The curve is with the persistent partial factors; seismic and accidental results are "
            "checked with their own, which give a larger capacity"
            if special
            else ""
        ),
    )
    r.figure(
        fig.pile_actions(p),
        f"{name}: "
        + (
            f"ULS design actions down the {what}, the largest and smallest of every combination in each "
            "0.5 m (N compression +)"
            if p.get("actions")
            else f"largest ULS resultant moment (orange: QP) and shear down the {what}"
        )
        + "; orange with V: VRd,c, above which links carry the shear; utilisation with the cage at each level. Both the worst within 0.5 m"
        + (". Dashed: where the cage changes" if len(runs) > 1 else ""),
    )
    missing = [
        *(["N, M2 and M3 against level"] if not p.get("actions") else []),
        *(["the N–M diagrams of the cages below the head"] if len(runs) > 1 and not curves else []),
    ]
    if missing:
        r.note(f"Not shown: {' and '.join(missing)}. {AGAIN}")


def _pile_body(r: Report, p: dict, tube: dict | None = None, name: str = "") -> None:
    a = p.get("arrangement") or {}
    sec = p.get("section") or {}
    g = p.get("governing") or {}
    r.kv(
        [
            ("Diameter", f"{sec.get('diameter_mm', 0):g} mm"),
            (
                "Cover to links / link Ø",
                f"{sec.get('cover_mm', 0):g} / {sec.get('link_diameter_mm', 0):g} mm",
            ),
            ("Top / toe level", f"{sec.get('head_level_m')} / {sec.get('toe_level_m')} m"),
            (
                "Cage at the head",
                f"{a.get('label')} (set by the user, checked)" if p.get("user_set") else a.get("label"),
            ),
            ("Steel area", f"{a.get('area_mm2', 0):,} mm² ({p.get('reinforcement_ratio_pct', 0):.2f}%)"),
            ("N–M utilisation", p.get("utilisation")),
            ("Result", _ok(p.get("passed"))),
        ]
    )
    if a.get("rings"):
        r.table(
            ["Row", "Bars", "Radius mm", "Clear spacing mm"],
            [
                [i + 1, f"{g_['count']}Ø{g_['diameter']}", g_["radius"], g_["clear_spacing_mm"]]
                for i, g_ in enumerate(a["rings"])
            ],
        )
    if g:
        r.p(
            f"Governing N–M: {g.get('combination')} at z {g.get('z')} m, NEd = {_fmt(g.get('N_kN'))} kN, "
            f"MEd = {_fmt(g.get('M_kNm'))} kNm, MRd at this N = {_fmt(g.get('M_Rd_kNm'))} kNm."
        )
    _member_figures(r, p, tube, name)
    runs = (p.get("curtailment") or {}).get("runs") or []
    if runs:
        r.h(3, "Reinforcement down the pile")
        r.table(
            ["From m", "To m", "Cage", "Bar lengths m", "Above head m", "Lap below m", "Utilisation"],
            [
                [
                    x["top"],
                    x["bottom"],
                    x["cage"]["label"],
                    ", ".join(f"{v:g}" for v in x.get("bar_lengths_m", [])),
                    ", ".join(f"{v:g}" for v in x.get("above_head_m", [])) or "-",
                    ", ".join(f"{v:g}" for v in x.get("lap_below_m", [])),
                    x.get("utilisation"),
                ]
                for x in runs
            ],
        )
    rules = p.get("code_rules") or {}
    if rules:
        shift, ecc = rules["shift_rule"], rules["min_eccentricity"]
        r.table(
            ["Rule", "Applied", "N–M utilisation with it"],
            [
                [
                    f"Shift rule, EN 1992-1-1 9.2.1.3 (al = {shift['length_m']:g} m)",
                    "yes" if shift["applied"] else "no",
                    shift["utilisation"],
                ],
                [
                    f"Minimum eccentricity, EN 1992-1-1 6.1(4) (e0 = {ecc['e0_mm']:g} mm)",
                    "yes" if ecc["applied"] else "no",
                    ecc["utilisation"],
                ],
            ],
        )
    sh = p.get("shear")
    if sh:
        r.h(3, "Shear")
        r.p(sh.get("method", ""))
        r.table(
            ["From m", "To m", "Links", "Reason"],
            [[z["top"], z["bottom"], z["link"], z.get("reason")] for z in sh.get("zones", [])],
        )
        sg = sh.get("governing") or {}
        if sg:
            r.p(
                f"Governing shear: {sg.get('combination')} at z {sg.get('z')} m, VEd = {_fmt(sg.get('V_kN'))} kN, "
                f"N = {_fmt(sg.get('N_kN'))} kN, VRd,c = {_fmt(sg.get('VRd_c_kN'))} kN, VRd,max = {_fmt(sg.get('VRd_max_kN'))} kN; "
                f"utilisation {_fmt(sh.get('utilisation'))}."
            )
    c = p.get("cracks")
    if c and c.get("wk_mm") is not None:
        cg = c.get("governing") or {}
        r.h(3, "Crack width (QP)")
        r.p(
            f"wk = {c['wk_mm']:.3f} mm against {c['limit_mm']:g} mm ({_ok(c.get('passed'))}), at z {cg.get('z')} m, "
            f"{cg.get('combination')}: N = {_fmt(cg.get('N_kN'))} kN, M = {_fmt(cg.get('M_kNm'))} kNm, "
            f"σs = {_fmt(cg.get('sigma_s_MPa'))} MPa, sr,max = {_fmt(cg.get('sr_max_mm'))} mm (EN 1992-1-1 7.3.4)."
        )
    if c and c.get("casing"):
        r.note(c["casing"])
    cas = p.get("casing")
    if cas and cas.get("tube"):
        t = cas["tube"]
        sc = t.get("section") or {}
        g = t.get("governing") or {}
        r.h(3, "Steel casing (structural)")
        r.p(cas["note"])
        r.kv(
            [
                (
                    "Casing",
                    f"Ø{_fmt(sc.get('diameter_mm'))} × {_fmt(sc.get('thickness_mm'))} mm {sc.get('grade', '')}",
                ),
                (
                    "Corroded",
                    f"Ø{_fmt(sc.get('corroded_diameter_mm'))} × {_fmt(sc.get('corroded_thickness_mm'))} mm",
                ),
                *[(k.replace("_", " "), v) for k, v in (t.get("resistances") or {}).items()],
                (
                    "Governing",
                    f"{g.get('combination')}, z {g.get('z')} m: N = {_fmt(g.get('N_kN'))} kN, "
                    f"M = {_fmt(g.get('M_kNm'))} kNm, V = {_fmt(g.get('V_kN'))} kN ({g.get('check')})",
                ),
                ("Utilisation", t.get("utilisation")),
                ("Result", _ok(t.get("passed"))),
            ]
        )
    con = p.get("connection")
    if con:
        r.h(3, "Casing connection")
        r.p(
            f"{con.get('bottom')} to {con.get('top')} m, welded {con.get('welded') or 'none'} with {con.get('cage')}: "
            f"utilisation {_fmt(con.get('utilisation'))}."
        )
    st = p.get("steel") or {}
    if st:
        r.kv(
            [
                ("Longitudinal bars (with laps)", f"{st.get('longitudinal_kg', 0):,.0f} kg"),
                (
                    "Links",
                    f"{st.get('links_kg', 0):,.0f} kg"
                    + (
                        f" (incl. {sh_['inner_links_kg']:,.0f} kg in {sh_['inner_rings']} inner ring(s))"
                        if (sh_ := p.get("shear") or {}).get("inner_rings")
                        else ""
                    ),
                ),
                ("Steel ratio", f"{st.get('kg_per_m3', 0):.0f} kg/m³"),
                ("Piles of this type", p.get("count")),
                (
                    "Steel for all of them",
                    f"{st['element_total_t']:.1f} t" if st.get("element_total_t") is not None else None,
                ),
            ]
        )
    for n in p.get("notes", []):
        r.note(n)
    _sets(r, p.get("governing_sets"), "Governing sets")


def _pile(r: Report, p: dict) -> None:
    r.h(1, f"{p['element']}: pile")
    r.p(
        "N–M interaction to EN 1992-1-1 (parabola-rectangle concrete, bilinear steel, 6.1 strain limits), "
        "the worst bar orientation, utilisation along the ray from the origin to each load."
    )
    _pile_body(r, p)


def _combi(r: Report, w: dict) -> None:
    r.h(1, f"{w['element']}: combi wall")
    r.kv(
        [
            ("King piles", w.get("count")),
            ("Infill bottom level", f"{w.get('infill_bottom_level')} m"),
            (
                "Share carried by the steel (E·I)",
                ", ".join(f"{z['zone'] or 'zone'} {z['share'] * 100:.0f}%" for z in w["steel_shares"])
                if len(w.get("steel_shares") or []) > 1
                else f"{w.get('steel_share', 0) * 100:.0f}%",
            ),
            (
                "Tube check",
                "office sheets: elastic, class 4 effective properties"
                if (w.get("tube") or {}).get("method") == "office"
                else "EN 1993: plastic where filled, shell buckling where empty",
            ),
            *(
                (f"{p['element']}", f"utilisation {_fmt(p['utilisation'])}, {_ok(p['passed']).lower()}")
                for p in combi_parts(w)
            ),
        ]
    )
    t = w.get("tube")
    if t:
        s = t["section"]
        r.h(2, f"{part_name(w['element'], 'steel')}: steel tube")
        r.kv(
            [
                ("Tube", f"Ø{s['diameter_mm']:g} × {s['thickness_mm']:g} mm {s.get('grade', '')}"),
                (
                    "Corroded",
                    f"Ø{s['corroded_diameter_mm']:g} × {s['corroded_thickness_mm']:g} mm (loss {s['corrosion_mm']:g} mm)",
                ),
                ("Class unfilled", s.get("class_unfilled")),
            ]
        )
        r.kv([(k.replace("_", " "), v) for k, v in (t.get("resistances") or {}).items()])
        zones = t.get("zones") or []
        if len(zones) > 1 or (zones and zones[0].get("inside_mm")):
            r.caption(f"Corrosion zones of the {w['element']} tube")
            r.table(
                [
                    "From (m)",
                    "To (m)",
                    "Outside (mm)",
                    "Inside (mm)",
                    "t (mm)",
                    "Class",
                    "Aeff (mm²)",
                    "Meff (kN.m)",
                ],
                [
                    [
                        "top" if z.get("top") is None else z["top"],
                        "toe" if z.get("bottom") is None else z["bottom"],
                        z.get("outside_mm"),
                        z.get("inside_mm"),
                        z.get("t_mm"),
                        z.get("class"),
                        z.get("A_eff_mm2"),
                        z.get("M_eff_kNm"),
                    ]
                    for z in zones
                ],
            )
        sheet = t.get("sheet")
        if sheet:
            r.h(3, "Tube check by zone (office sheet)")
            r.caption("Each zone takes its largest N, V and M together, as the office king pile sheet does.")
            rows = []
            for g in sheet["groups"]:
                rows.append([g["title"], ""] + [""] * len(sheet["columns"]))
                for row in g["rows"]:
                    vals = [
                        v
                        if v is None or isinstance(v, str)
                        else f"{v:.2f}%"
                        if row["format"] == "pct"
                        else f"{v:.2E}"
                        if row["format"] == "sci"
                        else v
                        for v in row["values"]
                    ]
                    rows.append([row["item"], row["unit"], *vals])
            r.table(["Item", "Unit", *sheet["columns"]], rows)
        col = t.get("column")
        if col:
            r.h(3, "Column buckling (composite, EN 1994-1-1 6.7.3)")
            r.kv(
                [
                    ("Length / buckling length", f"{col['length_m']} m / {col['buckling_length_m']} m"),
                    ("EI,eff = EaIa + 0.6·Ecm·Ic (average)", f"{_fmt(col['EI_eff_kNm2'])} kN.m²"),
                    ("Npl,Rk (average)", f"{_fmt(col['N_pl_Rk_kN'])} kN"),
                    ("Ncr", f"{_fmt(col['N_cr_kN'])} kN"),
                    ("λ̄ / curve / χ", f"{col['slenderness']} / {col['curve']} / {col['chi']}"),
                    ("Nb,Rd", f"{_fmt(col['N_b_Rd_kN'])} kN"),
                    ("NEd/Nb,Rd + kyy·MEd/Meff,Rd (Cmy 0.9)", col.get("utilisation")),
                ]
            )
        if t.get("buckling"):
            r.kv([(f"Shell buckling {k.replace('_', ' ')}", v) for k, v in t["buckling"].items()])
        g = t.get("governing") or {}
        r.p(
            f"Governing: {g.get('combination')} at z {g.get('z')} m ({g.get('zone')}), N = {_fmt(g.get('N_kN'))} kN; "
            f"utilisation {_fmt(t.get('utilisation'))}."
        )
        r.figure(
            fig.tube_actions(t, w.get("infill_bottom_level")),
            f"{part_name(w['element'], 'steel')}: "
            + (
                "the tube's share of the ULS actions down the king pile, the largest and smallest of every "
                "combination in each 0.5 m (N compression +), and its utilisation"
                if t.get("actions")
                else "utilisation down the king pile"
            )
            + ". Dashed: the bottom of the infill"
            + (
                ". The utilisation drawn is at each level's own actions; the office sheet above takes each "
                "zone's largest N, V and M together, which is what the tube is judged on"
                if t.get("sheet")
                else ""
            ),
            1.0 if t.get("actions") else 0.6,
        )
        if not t.get("actions"):
            r.note(f"Not shown: N, M and V down the tube. {AGAIN}")
        for n in t.get("notes", []):
            r.note(n)
        gs = t.get("governing_sets") or {}
        if gs.get("rows"):
            cols = list(gs.get("columns", {}).keys()) or ["N", "M2", "M3", "Q1", "Q2"]
            r.table(
                ["Case", *cols, "Combination", "z m"],
                [
                    [x.get("case"), *[x.get(c) for c in cols], x.get("combination"), x.get("z")]
                    for x in gs["rows"]
                ],
            )
    inf = w.get("infill")
    if inf:
        r.h(2, f"{part_name(w['element'], 'infill')}")
        # The tube round the infill, as corroded; none where corrosion leaves nothing of it.
        s = (t or {}).get("section") or {}
        ring = {"diameter_mm": s.get("corroded_diameter_mm")} if s.get("corroded_thickness_mm") else None
        _pile_body(r, inf, ring, part_name(w["element"], "infill"))
    for n in w.get("notes", []):
        r.note(n)


def _beam(r: Report, b: dict) -> None:
    r.h(1, f"{b['element']}: {KIND.get(b.get('kind'), 'beam').lower()}")
    c = b.get("cage") or {}
    r.kv(
        [
            (
                "Section",
                f"{b.get('width_mm', 0):g} × {b.get('depth_mm', 0):g} mm, {b.get('concrete')}, cover {b.get('cover_mm', 0):g} mm",
            ),
            ("Along", f"{b.get('along')} from {b.get('start_m')} to {b.get('end_m')} m"),
            (
                "Supports",
                ", ".join(f"{s.get('element')} at {s.get('s')} m" for s in b.get("supports", [])) or "none",
            ),
            ("Cage", c.get("label")),
            ("Steel area", f"{c.get('area_mm2', 0):,} mm² ({c.get('ratio_pct', 0):.2f}%)"),
            ("Utilisation (all checks)", b.get("utilisation")),
            ("Result", _ok(b.get("passed"))),
            *(
                [
                    (
                        "Ductility x/d (sagging / hogging)",
                        f"{b['ductility']['faces']['bottom']['x_d']} / {b['ductility']['faces']['top']['x_d']}"
                        + (
                            ": " + "; ".join(b["ductility"]["warnings"])
                            if b["ductility"]["warnings"]
                            else " (limit 0.45, bars yield)"
                        ),
                    )
                ]
                if b.get("ductility")
                else []
            ),
        ]
    )
    if b.get("cage"):
        r.h(3, "Diagrams")
        name = b["element"]
        r.figure(
            fig.beam_section(b),
            f"{name}: section with its bars to scale (outer link drawn; the inner link legs are not)",
            0.8,
        )
        r.figure(
            fig.beam_nm(b),
            f"{name}: N–M interaction with the ULS results along the beam. The utilisation written is N with "
            "both moments together (5.8.9), so it is larger than either diagram shows on its own",
        )
        r.figure(
            fig.beam_actions(b),
            f"{name}: ULS design actions along the beam, the largest and smallest of every combination"
            + ("; orange: the QP moments" if b.get("profile_qp") else "")
            + ("; grey: the supports" if b.get("supports") else ""),
        )
        if not b.get("actions"):
            r.note(f"Not shown: the N–M diagrams, and V, T and N along the beam. {AGAIN}")
    if b.get("spikes"):
        r.h(3, "Spikes removed from the Plaxis results")
        r.table(
            ["At (m)", "Action", "Combination", "Rule", "Plaxis", "Used"],
            [
                [
                    q["s"],
                    "Mv (kNm)" if q["what"] == "Mv" else "V (kN)",
                    q["combination"],
                    q["rule"],
                    _fmt(q["raw"]),
                    _fmt(q["used"]),
                ]
                for q in b["spikes"]
            ],
        )
    bend = b.get("bending") or {}
    g = bend.get("governing") or {}
    if g:
        r.h(3, "N with biaxial bending (EN 1992-1-1 5.8.9)")
        r.p(
            f"{g.get('combination')} at {g.get('s')} m: N = {_fmt(g.get('N_kN'))} kN, Mv = {_fmt(g.get('Mv_kNm'))} kNm "
            f"(MRd {_fmt(g.get('MRd_v_kNm'))}), Mh = {_fmt(g.get('Mh_kNm'))} kNm (MRd {_fmt(g.get('MRd_h_kNm'))}), "
            f"a = {_fmt(g.get('a'))}; utilisation {_fmt(bend.get('utilisation'))}."
        )
    ex = bend.get("extremes") or {}
    r.table(["Action", "Max", "Min"], [[k, v.get("max"), v.get("min")] for k, v in ex.items()])
    faces = b.get("faces") or []
    if faces:
        r.h(3, "What sets each face (mm² each check needs)")

        def need(f: dict, k: str) -> Any:
            v = (f.get("needs_mm2") or {}).get(k, "–")
            return "below minimum" if v == 0 else "more than any bars" if v is None else v

        keys = ["minimum", "bending", "crack", "restraint"] + (
            ["truss"] if any("truss" in (f.get("needs_mm2") or {}) for f in faces) else []
        )
        r.table(
            ["Face", "Minimum", "Bending (Plaxis)", "QP crack (Plaxis)", "Restraint", "Truss tie"][
                : len(keys) + 1
            ]
            + ["From Plaxis alone", "Final", "Governed by"],
            [
                [
                    f["face"],
                    *[need(f, k) for k in keys],
                    f.get("plaxis"),
                    f.get("final"),
                    f.get("governed_by"),
                ]
                for f in faces
            ],
        )
    cr = b.get("cracks") or {}
    rs = (b.get("restraint") or {}).get("faces") or {}
    rows = [
        ["QP load", f, x.get("wk"), x.get("limit"), x.get("sigma_s"), x.get("sr_max"), _ok(x.get("passed"))]
        for f, x in cr.items()
    ]
    rows += [
        ["Restraint", f, x.get("wk"), x.get("limit"), None, x.get("sr_max"), _ok(x.get("passed"))]
        for f, x in rs.items()
    ]
    if rows:
        r.h(3, "Crack widths")
        r.table(["Check", "Face", "wk mm", "Limit mm", "σs MPa", "sr,max mm", "Result"], rows)
    segs = (b.get("restraint") or {}).get("segments") or []
    if len(segs) > 1:
        r.p("Restraint crack width for each segment length between expansion joints the beam runs through:")
        r.table(
            ["Segment length m", "R", "Top wk mm", "Bottom wk mm", "Side wk mm"],
            [
                [
                    g["length_m"],
                    g["R"],
                    *[(g["faces"].get(f) or {}).get("wk") for f in ("top", "bottom", "side")],
                ]
                for g in segs
            ],
        )
    sh = b.get("shear") or {}
    if sh.get("link"):
        r.h(3, "Links")
        sg = sh.get("governing") or {}
        r.p(
            f"{sh['link']['label']} for the whole beam ({sh.get('method', '')}). Governing {sg.get('combination')} at "
            f"{sg.get('s')} m: V = {_fmt(sg.get('V_kN'))} kN, T = {_fmt(sg.get('T_kNm'))} kNm, N = {_fmt(sg.get('N_kN'))} kN; "
            f"utilisation {_fmt(sh.get('utilisation'))}. Torsion longitudinal steel {_fmt(sh.get('torsion_long_steel_mm2'))} mm²."
        )
    tr = b.get("transverse") or {}
    if tr.get("top"):
        r.h(3, "Transverse bars per metre")
        r.p(
            f"Top {tr['top']['label']}, bottom {tr['bottom']['label']}; utilisation {_fmt(tr.get('utilisation'))}."
        )
    st = b.get("steel") or {}
    r.kv(
        [
            ("Steel ratio", f"{st.get('kg_per_m3', 0):.0f} kg/m³"),
            ("Per metre", f"{st.get('kg_per_m', 0):.0f} kg/m"),
        ]
    )
    bo = b.get("bollard")
    if bo:
        r.h(3, "Bollard tie bars")
        r.p(bo["method"])
        r.table(
            ["Tie bars", "Plan angle (°)", "T_Rd (kN)", "Square to the quay (kN)", "Lap l0 needed (mm)"],
            [
                [t["bars"], t["angle_deg"], t["T_Rd_kN"], t["normal_kN"], lap["l0_mm"]]
                for t, lap in zip(bo["ties"], bo["laps"], strict=False)
            ],
        )
        r.kv(
            [
                (
                    "Bollard",
                    f"{bo['capacity_t']:g} t × {bo['load_factor']:g}: F_Ed = {_fmt(bo['F_Ed_kN'])} kN",
                ),
                ("Ties", f"{_fmt(bo['R_kN'])} kN, utilisation {bo['tie_utilisation']}"),
                ("Lap given", f"{bo['lap_length_mm']:g} mm, utilisation {bo['lap_utilisation']}"),
                ("Result", _ok(bo.get("passed"))),
            ]
        )
        bb = bo.get("beam_bars")
        if bb:
            r.h(3, "Extra bars in the front beam for the bollard")
            r.table(
                ["For", "Needs", "Bars"],
                [[x["what"], x["need"], x["bars"]] for x in bb["rows"]]
                + [["Top, in all", f"{bb['top_total_mm2']} mm²", bb["top_bars"]]],
            )
            r.kv(
                [
                    ("Torsion", f"T = {_fmt(bb['T_kNm'])} kNm, {_fmt(bb['T_Ed_kNm'])} kNm each side"),
                    ("Thin-walled section", f"tef {bb['tef_mm']} mm, Ak {bb['Ak_m2']} m², uk {bb['uk_m']} m"),
                    ("Struts", f"TRd,max {_fmt(bb['T_Rd_max_kNm'])} kNm, utilisation {bb['utilisation']}"),
                    (
                        "Uplift",
                        f"P {_fmt(bb['uplift_kN'])} kN over {bb['span_m']:g} m: M {_fmt(bb['M_uplift_kNm'])} kNm",
                    ),
                ]
            )
            r.note(bb["note"])
        th = bo.get("thickening")
        if th:
            r.h(3, "Thickened slab at the bollard to the slab")
            r.kv(
                [
                    (
                        "Step",
                        f"{th['thickening_mm']:g} mm to {th['slab_mm']:g} mm, {th['width_m']:g} m wide, {th['length_m']:g} m from the beam",
                    ),
                    (
                        "Tension at the step",
                        f"N {_fmt(th['N_kN'])} kN at e {th['e_mm']} mm: M {_fmt(th['M_kNm'])} kNm, z {th['z_mm']} mm",
                    ),
                    (
                        "Bottom",
                        f"needs {th['bottom']['need_mm2']} mm², ties give {th['bottom']['ties_mm2']} mm² (utilisation {th['bottom']['utilisation']})",
                    ),
                    ("Top", f"needs {th['top']['need_mm2']} mm², mesh {th['top']['mesh_mm2']} mm²"),
                    ("Shear", f"V {_fmt(th['V_kN'])} kN: {th['links_note']}"),
                    ("Bars past the step", f"{th['lap_past_step_mm']} mm (lap, EN 1992-1-1 8.7.3)"),
                    ("Result", _ok(th["passed"])),
                ]
            )
    tr = b.get("truss")
    if tr and tr.get("cases"):
        r.h(3, "Truss model between king piles")
        r.p(tr["method"])
        r.kv(
            [
                (
                    "King pile spacing",
                    f"{tr['spacing_m']:g} m ({'input' if tr['spacing_from'] == 'input' else 'from the workbook'})",
                ),
                ("Lever arm z", f"{_fmt(tr['lever_arm_mm'])} mm"),
                (
                    "θ = atan(z / (s/2))",
                    f"{tr['theta_deg']:g}°: F = {tr['strut_factor']:g} P, T = {tr['tie_factor']:g} P",
                ),
                ("Bottom bars", f"{_fmt(tr['As_provided_mm2'])} mm² at {tr['working_stress_MPa']:g} MPa"),
            ]
        )
        r.table(
            ["Case", "Slab (mm)", "P beam (kN)", "P slab (kN)", "P (kN)", "T (kN)", "As req (mm²)", "Ratio"],
            [
                [c["case"]]
                + [
                    float(c[k])
                    for k in ("slab_thickness_mm", "P_beam_kN", "P_slab_kN", "P_kN", "T_kN", "As_req_mm2")
                ]
                + [c["utilisation"]]
                for c in tr["cases"]
            ],
        )
        r.kv([("Result", _ok(tr.get("passed")))])
    elif tr:
        r.note(tr.get("note", ""))
    for rm in b.get("rooms") or []:
        _room(r, rm)
    for n in b.get("notes", []):
        r.note(n)
    _sets(r, b.get("governing_sets"), "Governing sets")


WALL = {"sea": "Sea-side wall", "land": "Land-side wall", "floor": "Floor", "roof": "Roof"}


def _room(r: Report, rm: dict, kind: str = "room") -> None:
    """A room cut into the beam (or a channel in the deck): its section, checks and extra bars."""
    if kind == "room":
        r.h(3, f"{rm['name']}: room in the beam from {rm['start_m']:g} to {rm['end_m']:g} m")
    else:
        r.h(
            3,
            f"{rm['name']}: channel along {rm.get('direction', '')} from {rm['start_m']:g} to {rm['end_m']:g} m, "
            f"centre line at {rm.get('at_m', 0):g} m",
        )
    x = rm.get("section")
    if not x:
        for n in rm.get("notes", []):
            r.note(n)
        r.kv([("Result", _ok(False))])
        return
    for w in rm.get("warnings") or []:
        r.note(w)
    bars = rm["bars"]
    fr = rm["frame"]
    g = rm["bending"].get("governing") or {}
    r.kv(
        [
            (
                kind.capitalize(),
                f"{x['width_mm']} × {x['height_mm']} mm"
                + (f" under a {x['top_mm']} mm roof" if x["top_mm"] else ", open at the top"),
            ),
            ("Concrete below", f"{x['bottom_mm']} mm"),
            (
                "Walls",
                f"{x['wall_sea_mm']} mm sea side, {x['wall_land_mm']} mm land side"
                if kind == "room"
                else f"{x['wall_sea_mm']} mm",
            ),
            ("Below the slab soffit", f"{rm['downstand_mm']} mm" if rm.get("downstand_mm") else None),
            (f"Stations along the {kind}", rm.get("stations")),
            (
                "N with biaxial bending",
                f"{rm['bending']['utilisation']} ({g.get('combination')} at {g.get('s')} m: N {g.get('N_kN')} kN, "
                f"Mv {g.get('Mv_kNm')} kNm of {g.get('MRd_v_kNm')}, Mh {g.get('Mh_kNm')} kNm of {g.get('MRd_h_kNm')})"
                if g
                else rm["bending"]["utilisation"],
            ),
        ]
    )
    r.table(
        ["Part", "V share", "T share", "V (kN)", "T (kNm)", "Links", "Utilisation"],
        [
            [
                WALL.get(k, k),
                s.get("V_share"),
                s.get("T_share"),
                (s.get("governing") or {}).get("V_kN"),
                (s.get("governing") or {}).get("T_kNm"),
                (s.get("link") or {}).get("label") or "not needed",
                s.get("utilisation"),
            ]
            for k, s in rm["shear"].items()
        ],
    )
    r.table(
        ["Crack (QP)", "wk (mm)", "Limit (mm)", "Result"],
        [
            ["Top of the walls" if f == "top" else "Bottom", c["wk"], c["limit"], _ok(c["passed"])]
            for f, c in rm["cracks"].items()
        ],
    )
    fl, wl = fr["floor"], fr["walls"]
    r.p(
        f"Across the room (per metre): M {fr['M_kNm_per_m']['max']} / {fr['M_kNm_per_m']['min']} kNm/m from the "
        f"plates, plus the floor's span of {fr['floor_load']['span_m']} m under {fr['floor_load']['uls_kPa']} kPa "
        "(ULS)."
    )
    r.table(
        ["Across, per metre", "Thickness (mm)", "Top / inside", "Bottom / outside", "Utilisation"],
        [
            ["Floor", fl["thickness_mm"], fl["top"]["label"], fl["bottom"]["label"], fl["utilisation"]],
            ["Walls", wl["thickness_mm"], wl["top"]["label"], wl["bottom"]["label"], wl["utilisation"]],
            [
                "Floor shear",
                fl["thickness_mm"],
                fr["floor_shear"].get("links") or "no links",
                "",
                fr["floor_shear"]["utilisation"],
            ],
        ],
    )
    r.kv(
        [
            (
                "Beam top bars cut",
                f"{bars['cut_top']['count']}Ø{bars['cut_top']['phi']} ({bars['cut_top']['area_mm2']} mm²)",
            ),
            (
                "Top of each wall",
                f"{bars['wall_top']['label']}, {rm['corners']['wall_top_bars_past_ends_mm']} mm past each end",
            ),
            ("Extra bottom bars", bars["bottom_extra"]["label"]),
            ("Inside faces of the walls", bars["inner_sides"]["label"]),
            ("Inside corners", fr["corner_bars"]["label"]),
            ("Corners of the opening", rm["corners"]["diagonals"]),
            ("Extra steel over the room", f"{rm['extra_steel_kg']} kg"),
            ("Utilisation (all checks)", rm.get("utilisation")),
            ("Result", _ok(rm.get("passed"))),
        ]
    )
    if rm.get("suggestion"):
        r.note(rm["suggestion"]["text"])
    for n in rm.get("notes", []):
        r.note(n)


LAYER = {"bottom_x": "bottom X", "bottom_y": "bottom Y", "top_x": "top X", "top_y": "top Y"}


def _mesh_choice(s: dict) -> list[tuple[str, str]]:
    mc = s.get("mesh_choice")
    if not mc:
        return []
    others = ", ".join(
        f"{o['spacing_mm']:g} mm gives {o['kg_per_m3']:g} kg/m³"
        for o in mc["options"]
        if o["spacing_mm"] != mc["chosen_mm"]
    )
    return [("Mesh spacing", f"{mc['chosen_mm']:g} mm ({others})")]


def _voids_kv(s: dict) -> list[tuple[str, str]]:
    v = s.get("voids")
    if not v or not v.get("positions"):
        return []
    return [
        (
            "Voids",
            f"{len(v['positions'])} × Ø{v['diameter_mm']:g} @ {v['spacing_mm']:g} mm along {v['along']}, "
            f"{v['run'][0]:g} to {v['run'][1]:g} m ({v['run_from']}), centre {v['centre_depth_mm']:g} mm below the "
            f"top; solid {v['flange_top_mm']:g} mm above / {v['flange_bottom_mm']:g} mm below, webs {v['web_mm']:g} mm; "
            f"{v['void_share_pct']:g}% of the concrete",
        ),
        (
            "Voided section",
            "bending with the compression block on the concrete left at each depth; crack widths with the voided "
            "compression zone; shear on the webs, links in the webs only; the voids stop short of the piles, so "
            "punching is on the solid slab",
        ),
    ]


def _slab(r: Report, s: dict) -> None:
    r.h(1, f"{s['element']}: slab")
    st = s.get("steel") or {}
    r.kv(
        [
            ("Thickness", f"{s.get('thickness_mm', 0):g} mm, {s.get('concrete')}"),
            ("Covers top / bottom", f"{s.get('cover_top_mm', 0):g} / {s.get('cover_bottom_mm', 0):g} mm"),
            ("Layout", "column and field strips" if s.get("strips") == "column_and_field" else "uniform"),
            *_voids_kv(s),
            *_mesh_choice(s),
            (
                "Steel",
                f"{st.get('kg_per_m3', 0):.0f} kg/m³, {st.get('kg_per_m2', 0):.1f} kg/m², {st.get('total_t', 0):.1f} t (links not included)",
            ),
            ("Utilisation", s.get("utilisation")),
            ("Result", _ok(s.get("passed"))),
            (
                "Ductility (x/d ≤ 0.45, bars yield, ≤ 4%)",
                f"{len(s['ductility'])} sections over-reinforced or short of ductility"
                if s.get("ductility")
                else "every strip and zone section passes",
            ),
        ]
    )
    if s.get("ductility"):
        r.bullets([f"{q['where']}: {q['bars']}. {'; '.join(q['warnings'])}." for q in s["ductility"]])
    sd = s.get("strip_design")
    r.h(3, "Diagrams")
    if cut := fig.slab_section(s):
        r.figure(cut[0], f"{s['element']}: one metre of the deck, {cut[1]}; red: additional bars", 0.7)
    r.figure(
        fig.slab_moments(s),
        f"{s['element']}: "
        + (
            "design moment MEd (blue) against the capacity MRd at its N (black) at each station; bottom "
            "bars above zero, top bars below"
            if sd
            else "ULS moments from the sea side back, the largest and smallest across the berth in each metre"
        ),
    )
    if sd:
        for view in ("along", "across"):
            if bars := slab_bars(s, view):
                axis = sd["along"] if view == "along" else ("Y" if sd["along"] == "X" else "X")
                r.figure(bars, f"{s['element']}: bars in {axis} direction, the mesh and the additional bars")
    if sd:
        r.h(3, "Column and field strips")
        r.p(
            f"Strips along {sd['along']} from the {sd['from']}: column strips {sd['column_width_m']:g} m wide on the "
            f"lines of piles at {sd['along'] == 'X' and 'Y' or 'X'} = "
            + ", ".join(f"{v:g}" for v in sd["lines"])
            + f" m, field strips {sd['field_width_m']:g} m between them. Stations: "
            + ", ".join(f"{v:g}" for v in sd["stations"])
            + " m. At every cut along a strip "
            + (
                "the moment and N are averaged across its width; the "
                if sd.get("across") == "average"
                else "the moment is the largest node's across its width, with its own N; the "
            )
            + "worst cut of any column (field) strip in a station sets that station's bars, and the QP crack width "
            "is checked the same way. As AdSec: MRd by strain compatibility with every bar of both faces at its "
            "own strain (parabola-rectangle concrete); the crack width at the outermost bar, from a cracked "
            "section of every bar, with that bar's own effective area and k2 from the strains."
        )
        r.table(
            [
                "Strip",
                "Face",
                "MEd kN.m/m",
                "NEd kN/m",
                "Combination",
                "Bars",
                "MRd kN.m/m",
                "M/MRd",
                "wk mm",
            ],
            [
                [
                    _strip_label(s, x),
                    x["face"],
                    x["M_kNm_per_m"],
                    x["N_kN_per_m"],
                    x["combination"],
                    x["bars"],
                    x["MRd_kNm_per_m"],
                    x["ratio"],
                    x["wk_mm"],
                ]
                for x in sd["rows"]
            ],
        )
    r.h(3, "Bars per metre")
    r.p(
        "Wood–Armer moments with the in-plane N; a mesh everywhere and, where needed, additional bars in layers of "
        "their own above the bottom mesh or below the top mesh (L1, L2…), behind its bars."
    )
    rows = []
    for k, lay in (s.get("layers") or {}).items():
        rows.append(
            [
                LAYER.get(k, k),
                f"{lay['basic']['label']} ({lay['basic']['as_mm2_per_m']:,} mm²/m)",
                "mesh only" if lay.get("mode") == "mesh_only" else f"{len(lay.get('zones', []))} zones",
                lay.get("utilisation"),
                lay.get("d_mm"),
            ]
        )
    r.table(["Layer", "Mesh", "Additional bars", "Utilisation", "d mm"], rows)
    for k, lay in (s.get("layers") or {}).items():
        if lay.get("zones"):
            r.h(3, f"Additional bars, {LAYER.get(k, k)}")
            r.table(
                ["X from", "X to", "Y from", "Y to", "Additional", "Total mm²/m"],
                [
                    [z["x"][0], z["x"][1], z["y"][0], z["y"][1], z["label"], z["as_mm2_per_m"]]
                    for z in lay["zones"]
                ],
            )
    punch = s.get("punching") or []
    unified = [t for t in s.get("punching_types") or [] if t.get("unified")]
    if unified:
        r.h(3, "Punching (EN 1992-1-1 6.4), one design per pile type")
        r.p(
            "Every head of a pile type takes the design of its worst head, with links enough for all of "
            "them; each head's own check follows."
        )
        r.table(
            [
                "Pile type",
                "Heads",
                "Worst head X, Y",
                "h mm",
                "VEd kN",
                "β",
                "vEd / vRd,c MPa",
                "Face / vRd,max MPa",
                "Links on every head",
                "Result",
            ],
            [
                [
                    t["pile"],
                    t["heads"],
                    f"{t['governing_x']:g}, {t['governing_y']:g}",
                    t.get("thickness_mm"),
                    t.get("V_kN"),
                    t.get("beta"),
                    f"{t['vEd_MPa']:.3f} / {t['vRd_c_MPa']:.3f}",
                    f"{t['vEd_face_MPa']:.2f} / {t['vRd_max_MPa']:.2f}",
                    f"{t['perimeters']} perimeters @ {t['radial_spacing_mm']} mm, {t['asw_mm2_per_perimeter']} mm² each"
                    if t.get("perimeters")
                    else ("needed" if t.get("needs_reinforcement") else "none")
                    + (f"; added {t['added_bars']}" if t.get("added_bars") else ""),
                    _ok(t.get("passed")),
                ]
                for t in unified
            ],
        )
        punch = [{**q, **q.get("own", {})} for q in punch]
    if punch:
        r.h(3, "Punching (EN 1992-1-1 6.4)" + (", each head on its own" if unified else ""))
        r.table(
            [
                "Pile",
                "X, Y",
                "h mm",
                "VEd kN",
                "β",
                "vEd / vRd,c MPa",
                "Face / vRd,max MPa",
                "Links",
                "Result",
            ],
            [
                [
                    q["pile"],
                    f"{q['x']:g}, {q['y']:g}",
                    q.get("thickness_mm"),
                    q.get("V_kN"),
                    q.get("beta"),
                    f"{q['vEd_MPa']:.3f} / {q['vRd_c_MPa']:.3f}",
                    f"{q['vEd_face_MPa']:.2f} / {q['vRd_max_MPa']:.2f}",
                    f"{q['perimeters']} perimeters @ {q['radial_spacing_mm']} mm, {q['asw_mm2_per_perimeter']} mm² each"
                    if q.get("perimeters")
                    else ("needed" if q.get("needs_reinforcement") else "none"),
                    _ok(q.get("passed")),
                ]
                for q in punch
            ],
        )
    sh = s.get("shear") or {}
    if sh:
        r.h(3, "Shear per metre")
        g = sh.get("governing") or {}
        r.p(
            f"{sh.get('method', '')}. Largest: {g.get('combination')} at X {g.get('x')}, Y {g.get('y')}: v = {_fmt(g.get('V_kN_per_m'))} kN/m, "
            f"VRd,c = {_fmt(g.get('VRd_c_kN_per_m'))} kN/m, VRd,max = {_fmt(g.get('VRd_max_kN_per_m'))} kN/m. "
            f"Links in {sh.get('cells_needing_links', 0)} cells"
            + (f", heaviest {sh['heaviest']['label']}." if sh.get("heaviest") else ".")
        )
    rest = s.get("restraint") or {}
    if rest.get("layers"):
        r.h(3, "Temperature and shrinkage restraint")
        r.table(
            ["Layer", "wk mm", "Limit mm", "εr µε", "sr,max mm", "Result"],
            [
                [
                    LAYER.get(k, k),
                    x.get("wk"),
                    x.get("limit"),
                    x.get("eps_r"),
                    x.get("sr_max"),
                    _ok(x.get("passed")),
                ]
                for k, x in rest["layers"].items()
            ],
        )
        r.p(f"{rest.get('length_m')} m between joints, R = {rest.get('R')} ({rest.get('R_from')}).")
    op = s.get("openings") or {}
    for m in op.get("manholes") or []:
        _manhole(r, m)
    for c in op.get("channels") or []:
        _room(r, c, "channel")
    for n in s.get("notes", []):
        r.note(n)


def _manhole(r: Report, m: dict) -> None:
    """A manhole or pit in the deck: the strips beside it and their trimmer bars."""
    r.h(3, f"{m['name']}: opening in the deck")
    if not m.get("directions"):
        for n in m.get("notes", []):
            r.note(n)
        r.kv([("Result", _ok(False))])
        return
    r.kv(
        [
            (
                "Opening",
                f"{m['size_x_mm']} × {m['size_y_mm']} mm at X {m['x']:g}, Y {m['y']:g}"
                + ("" if m["through"] else f", a pit {m['depth_mm']:g} mm deep"),
            ),
        ]
    )
    r.table(
        [
            "Bars along",
            "Cut over (mm)",
            "Strip (mm)",
            "Factor",
            "Strips need top / bottom",
            "Trimmers top",
            "Trimmers bottom",
            "Utilisation",
            "Shear",
        ],
        [
            [
                k,
                d["cut_width_mm"],
                d["strip_mm"],
                d["factor"],
                f"{d['strip']['top']['label']} / {d['strip']['bottom']['label']}",
                d["trimmers"]["top"]["label"],
                d["trimmers"]["bottom"]["label"],
                d["strip"]["utilisation"],
                d["shear"]["utilisation"],
            ]
            for k, d in m["directions"].items()
        ],
    )
    pairs = [("Corners", m["corners"]["diagonals"])]
    for p in m.get("piles") or []:
        pairs.append(
            (
                f"Punching, {p['pile']}",
                f"{round(100 * p['share'])}% of the perimeter lost: {p['utilisation_before']} → {p['utilisation']}",
            )
        )
    if m.get("pit"):
        pit = m["pit"]
        pairs.append(
            (
                "Pit floor",
                f"{pit['thickness_mm']} mm: top {pit['top']['label']}, bottom "
                f"{pit['bottom']['label']}, utilisation {pit['utilisation']}",
            )
        )
    pairs += [("Utilisation", m.get("utilisation")), ("Result", _ok(m.get("passed")))]
    r.kv(pairs)
    if m.get("suggestion"):
        r.note(m["suggestion"]["text"])
    for n in m.get("notes", []):
        r.note(n)


def _spw_summary(r: Report, w: dict) -> None:
    d = w.get("design")
    if not d or d.get("error"):
        r.p(f"{w['element']}: {d['error'] if d else 'no sheet pile design (no results)'}")
        return
    t = d["check_titles"]
    g = d["designed"]["governing"]
    r.p(
        f"{w['element']}: {d['section']}, fy {d['steel']['fy']:g} MPa, checked to EN 1993-5 as ArcelorMittal "
        f"Durability 4.2.1 at every Plaxis result: Uf = {fmt_uf(d['uf'])} ({t[g['governs']].lower()}, "
        f"{g['combination']}, z {g['z']:.2f} m), {'passes' if d['ok'] else 'FAILS'}."
    )
    if d["adjusted"]:
        p = d["as_plaxis"]
        left = "; ".join(
            f"{' and '.join(x for x, on in (('N', i['ignore_n']), ('Q', i['ignore_q'])) if on)} left out in "
            f"{i['combination'].lower() if i['combination'] == 'All combinations' else i['combination']}"
            for i in d["ignored"]
        )
        r.note(
            f"{w['element']}: {left}, as the Plaxis values there are not taken as sheet pile actions. With every "
            f"Plaxis action Uf = {fmt_uf(p['uf'])} ({t[p['governing']['governs']].lower()})."
        )


def _spw(r: Report, w: dict) -> None:
    r.h(1, f"{w['element']}: sheet pile wall")
    d = w.get("design")
    if d and not d.get("error"):
        t = d["check_titles"]
        pr, st = d["properties"], d["settings"]
        r.p(
            f"{d['section']} ({pr['h']:g} mm high, tf {pr['tf']:g} mm, tw {pr['tw']:g} mm; A {pr['area']:g} cm²/m, "
            f"I {pr['inertia']:g} cm⁴/m, Wel {pr['wel']:g} cm³/m, Wpl {pr['wpl']:g} cm³/m), fy {d['steel']['fy']:g} "
            f"MPa, γM0 {st['gamma_m0']:g}, γM1 {st['gamma_m1']:g}, buckling length {st['buckling_length']:g} m"
            f"{'' if st['buckling_length_given'] else ' (assumed)'}. Flange b {pr['flange']:g} mm"
            f"{'' if pr['flange_given'] or pr.get('flange_known') else ' (estimated)'}, web angle {pr['angle']:g}°"
            f"{'' if pr['angle_given'] or pr.get('flange_known') else ' (estimated)'}. Checked at {d['points']} Plaxis points with M = |M_11| "
            f"+ |N| e, V = |{st['shear']}|, N = −N_1 (compression +); corrosion (front + back) taken off every plate."
        )
        r.table(
            ["Zone", "Down to m", "Front mm", "Back mm", "Total mm"],
            [[z["zone"], z["bottom"], z["front"], z["back"], z["total"]] for z in d["zones"]],
        )
        for key, title in (("designed", "Results by zone" + (" (as designed)" if d["adjusted"] else "")),) + (
            (("as_plaxis", "Results by zone with every Plaxis action"),) if d["adjusted"] else ()
        ):
            res = d[key]
            r.h(2, title)
            r.table(
                ["Zone", "z m", "Combination", "M kNm/m", "V kN/m", "N kN/m", "Loss mm", "Class"]
                + [t[c] for c in t]
                + ["Uf"],
                [
                    [
                        z["zone"],
                        z["z"],
                        z["combination"],
                        z["M"],
                        z["V"],
                        z["N"],
                        z["loss"],
                        z["values"]["class"],
                    ]
                    + [fmt_uf(z["checks"][c]) for c in t]
                    + [fmt_uf(z["uf"])]
                    for z in res["zones"]
                ],
            )
        g = d["designed"]["governing"]
        v = g["values"]
        r.h(2, "Governing point")
        r.bullets(
            [
                f"{g['combination']}, z {g['z']:.2f} m, corrosion {g['loss']:g} mm: tf {v['tf']:.2f} mm, tw "
                f"{v['tw']:.2f} mm, A {v['area']:.1f} cm²/m, I {v['inertia']:.0f} cm⁴/m, Wel {v['wel']:.0f}, Wpl "
                f"{v['wpl']:.0f} cm³/m; (b / tf) / ε = {v['slender']:.1f}, class {v['class']:g}"
                + (f" taken as 3 with fy,red {v['fy_used']:.1f} MPa" if v["class"] == 4 else ""),
                f"MEd {g['M']:.1f} kNm/m, Mc,Rd {v['Mc']:.1f} kNm/m; VEd {g['V']:.1f} kN/m, Vpl,Rd {v['Vpl']:.1f} kN/m"
                + (f", Vb,Rd {v['Vb']:.1f} kN/m" if v.get("Vb") is not None else "")
                + f"; NEd {g['N']:.1f} kN/m, Npl,Rd {v['Npl']:.0f} kN/m, Ncr {v['Ncr']:.0f} kN/m, χ {v['chi']:.3f}",
                f"Uf = {fmt_uf(g['uf'])} ({t[g['governs']].lower()})",
            ]
        )
        r.figure(
            fig.wall_actions(d, d["designed"].get("profile"), [z["bottom"] for z in d["zones"][:-1]]),
            f"{w['element']}: "
            + (
                "ULS actions per metre down the wall as designed, the largest and smallest of every "
                "combination in each 0.5 m (N compression +), and the utilisation"
                if d.get("actions")
                else "utilisation down the wall"
            )
            + ". Dashed: the corrosion zones. The utilisation axis stops at 2",
            1.0 if d.get("actions") else 0.6,
        )
        if not d.get("actions"):
            r.note(f"Not shown: N, M and V down the wall. {AGAIN}")
        for n in [*(w.get("notes") or []), *d["notes"]]:
            r.note(n)
    r.p("Governing straining actions (Plaxis sign, multipliers applied), for Durability:")
    gs = w.get("governing_sets") or {}
    cols = list((gs.get("columns") or {}).keys())
    r.table(
        ["Case", *cols, "Combination", "z m"],
        [
            [x.get("case"), *[x.get(c) for c in cols], x.get("combination"), x.get("z")]
            for x in gs.get("rows", [])
        ],
    )


def _dwall_summary(r: Report, w: dict) -> None:
    d = w["design"]
    g = d["governing"]
    r.p(
        f"{w['element']}: reinforced concrete diaphragm wall {d['thickness']:g} mm thick, {d['concrete']['grade']}, "
        f"from {d['top']:.2f} to {d['toe']:.2f} m, designed per metre run to EN 1992-1-1 at every Plaxis result: "
        f"Uf = {dwall_fmt(d['uf'])} ({DWALL_CHECKS[g['governs']].lower()}, {g['zone'][0]:g} to {g['zone'][1]:g} m), "
        f"{'passes' if d['ok'] else 'FAILS'}. Bars {d['steel']['kg_per_m']:.0f} kg per metre of wall "
        f"({d['steel']['kg_per_m3'] or 0:.0f} kg/m³)."
    )


def _dwall(r: Report, w: dict) -> None:
    r.h(1, f"{w['element']}: diaphragm wall")
    d = w["design"]
    r.p(
        f"{d['thickness']:g} mm thick, panels {d['panel_width']:g} mm long, {d['concrete']['grade']} (fck "
        f"{d['concrete']['fck']:g} MPa), bars fyk {d['fyk']:g} MPa, cover {d['cover']:g} mm to the horizontal bars "
        f"(the outer layer; the vertical bars inside them). Designed per metre run at {d['points']} ULS and "
        f"{d['qp_points']} QP Plaxis points: M_v = M_11, N_v = −N_1 (compression +), V = |Q|, M_h = M_22, "
        f"N_h = −N_2. The front (sea) face is in tension under {d['front_sign']} M_11. Vertical bars per face: "
        "ULS tension steel, the minimum of 9.2.1.1 and 9.6.2, and the QP crack width 7.3.4; bending with N "
        "checked on the whole section (N–M curve). Horizontal bars: M_22 with N_2, at least 25% of the "
        "vertical bars and 0.001·Ac (9.6.3). Shear 6.2.2, links 6.2.3 where VEd > VRd,c."
    )
    r.h(2, "Reinforcement by zone")
    r.table(
        ["From m", "To m", "Front vertical", "Back vertical", "Front horizontal", "Back horizontal", "Links"],
        [
            [
                z["top"],
                z["bottom"],
                z["front"]["bars"],
                z["back"]["bars"],
                z["horizontal"]["front"]["bars"],
                z["horizontal"]["back"]["bars"],
                ((z["shear"]["links"] or {}).get("label") or "–") if z["shear"]["links"] else "none needed",
            ]
            for z in d["zones"]
        ],
    )
    r.h(2, "Checks by zone")
    r.table(
        [
            "From m",
            "To m",
            "M max kNm/m",
            "M min kNm/m",
            "As front req/prov",
            "As back req/prov",
            "wk front mm",
            "wk back mm",
            "V kN/m",
            "VRd,c kN/m",
            *[DWALL_CHECKS[k] for k in DWALL_CHECKS],
            "Uf",
        ],
        [
            [
                z["top"],
                z["bottom"],
                z["M_max"],
                z["M_min"],
                f"{z['front']['least_mm2_per_m']}/{z['front']['area_mm2_per_m']}",
                f"{z['back']['least_mm2_per_m']}/{z['back']['area_mm2_per_m']}",
                z["front"]["wk_mm"],
                z["back"]["wk_mm"],
                z["shear"].get("V_kN_per_m"),
                z["shear"].get("VRd_c_kN_per_m"),
                *[dwall_fmt(z["util"].get(k)) for k in DWALL_CHECKS],
                dwall_fmt(z["uf"]),
            ]
            for z in d["zones"]
        ],
    )
    r.h(2, "Diagrams")
    if cut := fig.wall_section(d):
        r.figure(cut[0], f"{w['element']}: one metre of the wall, {cut[1]}", 0.7)
    r.figure(
        fig.wall_nm(d),
        f"{w['element']}: N–M interaction per metre of the zones of largest bending utilisation, with the ULS "
        "results in each",
    )
    r.figure(
        fig.wall_actions(d, d.get("profile"), [z["bottom"] for z in d["zones"][:-1]]),
        f"{w['element']}: ULS actions per metre down the wall, the largest and smallest of every combination in "
        "each 0.5 m (N compression +), and the N–M utilisation. Dashed: where the bars change",
    )
    if not d.get("actions"):
        r.note(f"Not shown: the N–M diagrams, and N, M and V down the wall. {AGAIN}")
    st = d["steel"]
    r.bullets(
        [
            f"Bars per metre of wall: vertical {st['vertical_kg_per_m']:.0f} kg (laps and anchorage into the capping "
            f"beam counted), horizontal {st['horizontal_kg_per_m']:.0f} kg, links {st['links_kg_per_m']:.0f} kg; "
            f"{st['kg_per_m']:.0f} kg/m, {st['kg_per_m3'] or 0:.0f} kg/m³; one {d['panel_width']:g} mm cage "
            f"{st['total_kg']:.0f} kg.",
            f"Uf = {dwall_fmt(d['uf'])} ({DWALL_CHECKS[d['governing']['governs']].lower()}).",
        ]
    )
    for n in [*(w.get("notes") or []), *d["notes"]]:
        r.note(n)


# --- Renderers --------------------------------------------------------------------------------------


def to_xlsx(rep: Report) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    bold, head = Font(bold=True), PatternFill("solid", fgColor="E8EEF4")
    row = 1

    def sheet_for(title: str):
        name = "".join(ch for ch in title.split(":")[0] if ch not in "[]:*?/\\")[:31] or "Element"
        base, k = name, 2
        while name in wb.sheetnames:
            name = f"{base[:28]} {k}"
            k += 1
        return wb.create_sheet(name)

    ws.cell(row, 1, rep.title).font = Font(bold=True, size=14)
    ws.cell(row + 1, 1, rep.subtitle)
    row += 3
    for b in rep.blocks:
        if b.kind == "h1" and b.text.startswith("Appendix"):
            row += 1
        elif b.kind == "h1" and not b.text[:1].isdigit():
            ws = sheet_for(b.text)
            row = 1
        if b.kind.startswith("h"):
            ws.cell(row, 1, b.text).font = Font(bold=True, size={"h1": 13, "h2": 12}.get(b.kind, 11))
            row += 1
        elif b.kind == "caption":
            ws.cell(row, 1, b.text).font = Font(bold=True, italic=True)
            row += 1
        elif b.kind == "image":
            from openpyxl.drawing.image import Image as XlImage

            pic = XlImage(io.BytesIO(b.image))
            pic.width, pic.height = pic.width * 0.5 * b.share, pic.height * 0.5 * b.share
            ws.add_image(pic, f"A{row}")
            row += int(pic.height / 20) + 2
        elif b.kind == "bullets":
            for x in b.rows:
                ws.cell(row, 1, "• " + x[0])
                row += 1
        elif b.kind in ("p", "note"):
            c = ws.cell(row, 1, b.text)
            c.alignment = Alignment(wrap_text=False)
            if b.kind == "note":
                c.font = Font(italic=True, color="666666")
            row += 1
        elif b.kind == "kv":
            for k, v in b.rows:
                ws.cell(row, 1, k).font = bold
                ws.cell(row, 2, v)
                row += 1
            row += 1
        elif b.kind == "table":
            for j, h in enumerate(b.headers, 1):
                c = ws.cell(row, j, h)
                c.font, c.fill = bold, head
            row += 1
            for rr in b.rows:
                for j, v in enumerate(rr, 1):
                    ws.cell(row, j, _number(v))
                row += 1
            row += 1
    for s in wb.worksheets:
        s.column_dimensions["A"].width = 30
        for col in "BCDEFGHI":
            s.column_dimensions[col].width = 18
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _number(v: str) -> Any:
    try:
        return (
            float(v.replace(",", ""))
            if isinstance(v, str) and v.replace(",", "").replace(".", "", 1).lstrip("-").isdigit()
            else v
        )
    except ValueError:
        return v


def to_docx(rep: Report) -> bytes:
    """A4 portrait Word report: title, headings, captions above tables, grid tables."""
    from docx import Document
    from docx.shared import Cm, Pt, RGBColor

    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    for side in ("left_margin", "right_margin"):
        setattr(sec, side, Cm(2.0))
    for side in ("top_margin", "bottom_margin"):
        setattr(sec, side, Cm(2.0))
    doc.styles["Normal"].font.size = Pt(10)
    footer = sec.footer.paragraphs[0]
    footer.text = f"{rep.title} · {rep.subtitle}"
    footer.runs[0].font.size = Pt(7)
    doc.add_heading(rep.title, 0)
    doc.add_paragraph(rep.subtitle)
    for b in rep.blocks:
        if b.kind.startswith("h"):
            doc.add_heading(b.text, int(b.kind[1]))
        elif b.kind == "p":
            doc.add_paragraph(b.text)
        elif b.kind == "image":
            doc.add_picture(io.BytesIO(b.image), width=Cm(16 * b.share))
            doc.paragraphs[-1].paragraph_format.keep_with_next = True  # its caption
        elif b.kind == "caption":
            doc.add_paragraph(b.text, style="Caption")
        elif b.kind == "bullets":
            for x in b.rows:
                doc.add_paragraph(x[0], style="List Bullet")
        elif b.kind == "note":
            run = doc.add_paragraph().add_run(b.text)
            run.italic = True
            run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
        elif b.kind in ("kv", "table"):
            headers = b.headers if b.kind == "table" else []
            t = doc.add_table(rows=0, cols=len(b.rows[0]) if b.rows else len(headers))
            t.style = "Table Grid"
            small = Pt(8 if len(headers) > 5 else 9)
            if headers:
                cells = t.add_row().cells
                for c, h in zip(cells, headers, strict=True):
                    c.text = h
                    run = c.paragraphs[0].runs[0]
                    run.bold, run.font.size = True, small
            for rr in b.rows:
                cells = t.add_row().cells
                for j, (c, v) in enumerate(zip(cells, rr, strict=True)):
                    c.text = str(v)
                    run = c.paragraphs[0].runs[0] if c.paragraphs[0].runs else None
                    if run is not None:
                        run.font.size = small
                        run.bold = b.kind == "kv" and j == 0
            doc.add_paragraph()
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def to_pdf(rep: Report) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Image as PdfImage
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    font, bold = _pdf_fonts(pdfmetrics, TTFont)
    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["Normal"], fontName=font, fontSize=8.5, leading=11)
    note = ParagraphStyle("n", parent=body, textColor=colors.HexColor("#555555"), fontName=font)
    cell = ParagraphStyle("c", parent=body, fontSize=7.5, leading=9)
    cellb = ParagraphStyle("cb", parent=cell, fontName=bold)
    caption = ParagraphStyle("cap", parent=body, fontName=bold, fontSize=8, spaceBefore=4, spaceAfter=2)
    heads = {
        "h0": ParagraphStyle("h0", parent=ss["Title"], fontName=bold, fontSize=16),
        "h1": ParagraphStyle("h1", parent=ss["Heading1"], fontName=bold, fontSize=13, spaceBefore=10),
        "h2": ParagraphStyle("h2", parent=ss["Heading2"], fontName=bold, fontSize=11, keepWithNext=1),
        "h3": ParagraphStyle("h3", parent=ss["Heading3"], fontName=bold, fontSize=9.5, keepWithNext=1),
    }
    esc = lambda t: str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
    headings = [heads["h2"], heads["h3"]]
    flow = [Paragraph(esc(rep.title), heads["h0"]), Paragraph(esc(rep.subtitle), body), Spacer(1, 4 * mm)]
    width = A4[0] - 30 * mm
    for b in rep.blocks:
        if b.kind.startswith("h"):
            flow.append(Paragraph(esc(b.text), heads[b.kind]))
        elif b.kind == "p":
            flow.append(Paragraph(esc(b.text), body))
        elif b.kind == "note":
            flow.append(Paragraph(esc(b.text), note))
        elif b.kind == "image":
            from reportlab.lib.utils import ImageReader

            iw, ih = ImageReader(io.BytesIO(b.image)).getSize()
            w = width * b.share
            picture = PdfImage(io.BytesIO(b.image), width=w, height=w * ih / iw)
            picture.hAlign = "LEFT"
            flow.append(picture)
        elif b.kind == "caption":
            para = Paragraph(esc(b.text), caption)
            under = flow and isinstance(flow[-1], PdfImage)
            if under:
                kept = [flow.pop(), para]
                # A heading goes in the same block: reportlab does not keep one with a block of its own.
                while flow and isinstance(flow[-1], Paragraph) and flow[-1].style in headings:
                    kept.insert(0, flow.pop())
                para = KeepTogether(kept)
            flow.append(para)
        elif b.kind == "bullets":
            flow += [Paragraph("• " + esc(x[0]), body) for x in b.rows]
        else:
            data = ([[Paragraph(esc(h), cellb) for h in b.headers]] if b.headers else []) + [
                [Paragraph(esc(v), cellb if b.kind == "kv" and j == 0 else cell) for j, v in enumerate(rr)]
                for rr in b.rows
            ]
            widths = [width * 0.3, width * 0.7] if b.kind == "kv" else [width * f for f in _shares(b)]
            t = Table(data, colWidths=widths, repeatRows=1 if b.headers else 0, hAlign="LEFT")
            style = [
                ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#bbbbbb")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
            if b.headers:
                style.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef4")))
            t.setStyle(TableStyle(style))
            flow += [t, Spacer(1, 3 * mm)]
    out = io.BytesIO()

    def footer(canvas, doc):
        canvas.setFont(font, 7)
        canvas.drawString(15 * mm, 8 * mm, f"{rep.title} · {rep.subtitle}")
        canvas.drawRightString(A4[0] - 15 * mm, 8 * mm, f"Page {doc.page}")

    SimpleDocTemplate(
        out,
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=12 * mm,
        bottomMargin=14 * mm,
        title=rep.title,
    ).build(flow, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()


def _shares(b: Block) -> list[float]:
    """Column widths as shares of the page: by the longest text in each column, within limits."""
    table = ([b.headers] if b.headers else []) + b.rows
    longest = [max(len(str(v)) for v in col) for col in zip(*table, strict=False)]
    weights = [min(max(x, 6), 45) for x in longest]
    total = sum(weights)
    return [w / total for w in weights]


def _pdf_fonts(pdfmetrics, TTFont) -> tuple[str, str]:
    """A Unicode font for Ø, γ, σ and the like: DejaVu when the system has it, else Helvetica."""
    import os

    for folder in (
        "/usr/share/fonts/truetype/dejavu",
        "/usr/share/fonts/dejavu",
        "/Library/Fonts",
        "C:/Windows/Fonts",
    ):
        regular, bold = os.path.join(folder, "DejaVuSans.ttf"), os.path.join(folder, "DejaVuSans-Bold.ttf")
        if os.path.exists(regular) and os.path.exists(bold):
            if "DejaVu" not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont("DejaVu", regular))
                pdfmetrics.registerFont(TTFont("DejaVu-Bold", bold))
            return "DejaVu", "DejaVu-Bold"
    for folder in ("C:/Windows/Fonts",):
        regular, bold = os.path.join(folder, "arial.ttf"), os.path.join(folder, "arialbd.ttf")
        if os.path.exists(regular):
            if "Arial" not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont("Arial", regular))
                pdfmetrics.registerFont(TTFont("Arial-Bold", bold))
            return "Arial", "Arial-Bold"
    return "Helvetica", "Helvetica-Bold"


RENDERERS = {
    "xlsx": (to_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "docx": (to_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "pdf": (to_pdf, "application/pdf"),
}
