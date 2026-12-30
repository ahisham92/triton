"""A drawing's entry started from the design Triton has, so only what differs needs typing."""

from __future__ import annotations

import math
from typing import Any

from .drawn_inputs import LAYERS, DrawnBeam, DrawnPile, DrawnSlab, DrawnWall


def pile_from(design: dict[str, Any]) -> DrawnPile | None:
    """The cage and links of a pile's (or an infill's) design, each run of bars with its real ends."""
    a = design.get("arrangement") or {}
    if not a.get("rings"):
        return None
    runs = (design.get("curtailment") or {}).get("runs") or []
    bars = []
    if runs:
        for k, r in enumerate(runs):
            for i, g in enumerate(r["cage"]["rings"]):
                lap = r["lap_below_m"][i] if i < len(r["lap_below_m"]) else 0.0
                bars.append(
                    {
                        "row": i + 1,
                        "count": g["count"],
                        "diameter": g["diameter"],
                        "top": None if k == 0 else round(r["top"], 2),
                        "bottom": None if k == len(runs) - 1 else round(r["bottom"] - lap, 2),
                    }
                )
    else:
        bars = [
            {"row": i + 1, "count": g["count"], "diameter": g["diameter"]} for i, g in enumerate(a["rings"])
        ]
    sh = design.get("shear") or {}
    zones = sh.get("zones") or []
    links = [
        {
            "top": None if k == 0 else z["top"],
            "bottom": None if k == len(zones) - 1 else z["bottom"],
            "diameter": z.get("diameter_mm") or sh["link_diameter_mm"],
            "spacing": z["spacing_mm"],
        }
        for k, z in enumerate(zones)
    ]
    if not links:
        links = [{"diameter": (design.get("section") or {}).get("link_diameter_mm") or 10, "spacing": 200}]
    couplers = (design.get("curtailment") or {}).get("splice") == "coupler"
    return DrawnPile(bars=bars, links=links, couplers=couplers)


def beam_from(design: dict[str, Any]) -> DrawnBeam | None:
    """The bars and links of a beam's design, over its whole length."""
    cage, links = design.get("cage"), (design.get("shear") or {}).get("link")
    if not cage or not links:
        return None

    def layers(f: dict) -> list[dict]:
        per = f.get("per_layer") or f["count"]
        counts = [per] * (f.get("full_layers") or 1) + list(f.get("extra_layers") or [])
        return [{"layer": k + 1, "count": n, "diameter": f["phi"]} for k, n in enumerate(counts) if n]

    def mesh(m: dict) -> dict:
        return {"diameter": m["phi"], "spacing": m["spacing_mm"], "layers": m.get("layers") or 1}

    across = design["transverse"]
    return DrawnBeam(
        zones=[
            {
                "top": layers(cage["top"]),
                "bottom": layers(cage["bottom"]),
                "side": {"count": cage["side"]["count"], "diameter": cage["side"]["phi"]},
                "links": {"diameter": links["phi"], "legs": links["legs"], "spacing": links["spacing_mm"]},
                "across_top": mesh(across["top"]),
                "across_bottom": mesh(across["bottom"]),
            }
        ]
    )


def slab_from(design: dict[str, Any]) -> DrawnSlab | None:
    """The mesh, additional bars, shear links and punching links of a deck's design. Triton's bars are
    needed in full over their station or zone, so each is drawn an anchorage length longer at each end."""
    from .design.drawn_slabs import anchorage
    from .materials import concrete

    layers, box = design.get("layers"), design.get("box")
    if not layers or not box:
        return None
    sd = design.get("strip_design") or {}
    along = sd.get("along") or "X"
    other = "Y" if along == "X" else "X"
    # Without strips the check measures from the same place: the design says where, else the sea edge.
    origin, sign = sd.get("origin", box[along][1]), sd.get("sign", -1.0)
    ends = sorted(round((v - origin) * sign, 2) for v in box[along])
    conc = concrete(design["concrete"])
    mesh = {
        k: {
            "diameter": layers[k]["basic"]["phi"],
            "spacing": layers[k]["basic"]["spacing_mm"],
            "layers": layers[k]["basic"]["layers"],
        }
        for k in LAYERS
    }

    def longer(phi: float, top: bool) -> float:
        lb = anchorage(phi, top, design["thickness_mm"], conc.fck, 0.7 * conc.fctm, 500 / 1.15, 1.5)
        return math.ceil(20 * lb) / 20

    def ends_of(lo: float, hi: float, first: float, last: float, more: float) -> list[float | None]:
        lo, hi = lo - more, hi + more
        return [
            None if lo <= first + 0.05 else round(lo, 2),
            None if hi >= last - 0.05 else round(hi, 2),
        ]

    def sets(spec: list, n: int):
        for i, p in enumerate(spec or []):
            if p:
                yield (0 if i == 0 else i - n + 1), float(p[0]), float(p[1])

    bars: list[dict] = []
    rows = sd.get("rows") or []
    open_runs: dict[tuple, list[float]] = {}
    for r in sorted((r for r in rows if r["strip"] != "all"), key=lambda r: r["station"][0]):
        for level, phi, s in sets(r.get("spec"), mesh[r["layer"]]["layers"]):
            key = (r["layer"], r["strip"], level, phi, s)
            run = open_runs.get(key)
            if run and abs(run[1] - r["station"][0]) < 1e-6:
                run[1] = r["station"][1]
                continue
            open_runs[key] = run = list(r["station"])
            bars.append({"key": key, "run": run})
    out = []
    for q in bars:
        layer, strip, level, phi, s = q["key"]
        lo, hi = ends_of(*q["run"], *ends, longer(phi, layer.startswith("top")))
        out.append(
            {
                "layer": layer,
                "strip": strip,
                "level": level,
                "diameter": phi,
                "spacing": s,
                "from_sea": lo,
                "to_sea": hi,
            }
        )
    for layer in LAYERS:
        if layers[layer].get("strips"):
            continue
        for z in layers[layer].get("zones") or []:
            for rows_ in z.get("bar_layers") or []:
                for b in rows_["bars"]:
                    if b["kind"] == "mesh":
                        continue
                    level = 0 if b["kind"] != "added" else rows_["layer"] - mesh[layer]["layers"]
                    more = longer(b["diameter_mm"], layer.startswith("top"))
                    same = layer.split("_")[1].upper() == along
                    s_ = sorted((v - origin) * sign for v in z[along.lower()])
                    c_ = z[other.lower()]
                    from_sea, to_sea = ends_of(*s_, *ends, more if same else 0.0)
                    b0, b1 = ends_of(*c_, *box[other], 0.0 if same else more)
                    out.append(
                        {
                            "layer": layer,
                            "level": level,
                            "diameter": b["diameter_mm"],
                            "spacing": b["spacing_mm"],
                            "from_sea": from_sea,
                            "to_sea": to_sea,
                            "berth_from": b0,
                            "berth_to": b1,
                        }
                    )
    links = []
    for q in (design.get("shear") or {}).get("links") or []:
        s_ = sorted((v - origin) * sign for v in q[along.lower()])
        from_sea, to_sea = ends_of(*s_, *ends, 0.0)
        b0, b1 = ends_of(*q[other.lower()], *box[other], 0.0)
        links.append(
            {
                "diameter": q["phi"],
                "spacing_x": q["sx_mm"],
                "spacing_y": q["sy_mm"],
                "from_sea": from_sea,
                "to_sea": to_sea,
                "berth_from": b0,
                "berth_to": b1,
            }
        )
    punching = []
    for q in design.get("punching_types") or []:
        if not q.get("needs_reinforcement") or not q.get("perimeters"):
            continue
        d, sr = q["d_mm"], math.floor(0.75 * q["d_mm"] / 10) * 10
        first = math.floor(0.5 * d / 10) * 10
        n = max(2, 1 + math.ceil((q["reinforced_to_mm"] - first) / sr))
        last = q["D_mm"] / 2 + first + (n - 1) * sr
        for phi in (12, 16, 20, 25):
            legs = max(
                math.ceil(q["asw_mm2_per_perimeter"] / (math.pi * phi**2 / 4)),
                math.ceil(2 * math.pi * last / (1.5 * d)),
            )
            if legs <= 60:
                break
        punching.append(
            {
                "pile": q["pile"],
                "diameter": phi,
                "legs": legs,
                "perimeters": n,
                "first": first,
                "spacing": sr,
            }
        )
    return DrawnSlab(mesh=mesh, bars=out, links=links, punching=punching)


def wall_from(design: dict[str, Any]) -> DrawnWall | None:
    """The bars and links of a diaphragm wall's design, level by level."""

    def mesh(f: dict) -> dict:
        return {"diameter": f["phi"], "spacing": f["spacing"], "layers": f.get("layers") or 1}

    zones = design.get("zones") or []
    out = []
    for k, z in enumerate(zones):
        lk = z["shear"].get("links") or {}
        out.append(
            {
                "top": None if k == 0 else z["top"],
                "bottom": None if k == len(zones) - 1 else z["bottom"],
                "front": mesh(z["front"]),
                "back": mesh(z["back"]),
                "horizontal": mesh(z["horizontal"]["front"]),
                "horizontal_back": mesh(z["horizontal"]["back"]),
                "links": {
                    "diameter": lk["phi"],
                    "spacing": lk["spacing"],
                    "leg_spacing": lk["leg_spacing"],
                }
                if lk.get("found")
                else None,
            }
        )
    return DrawnWall(zones=out) if out else None


def entry_from(results: dict[str, Any], key: str) -> DrawnPile | DrawnBeam | DrawnSlab | DrawnWall | None:
    """The entry for ``key`` from a section's results, whichever kind of element it is."""

    def named(kind: str) -> dict | None:
        rows = results.get(kind) or []
        return next((r for r in rows if (r.get("key") or r["element"]) == key), None) or next(
            (r for r in rows if r["element"] == key), None
        )

    if (r := named("piles")) is not None:
        return pile_from(r)
    if (r := named("combi_walls")) is not None:
        return pile_from(r.get("infill") or {})
    if (r := named("beams")) is not None:
        return beam_from(r)
    if (r := named("slabs")) is not None:
        return slab_from(r)
    if (r := named("diaphragm_walls")) is not None:
        return wall_from(r.get("design") or {})
    return None
