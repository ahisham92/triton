"""A drawing's entry started from the design Triton has, so only what differs needs typing."""

from __future__ import annotations

from typing import Any

from .drawn_inputs import DrawnPile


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
