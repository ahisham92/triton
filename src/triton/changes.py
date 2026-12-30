"""What a new workbook changed: each element's utilisation and steel before and after it.

A new workbook deletes the section's results, as they no longer match it. Their main numbers are kept
beside them until the next workbook, so designing the elements again, all or a few at a time, fills
the comparison in."""

from __future__ import annotations

from typing import Any

from .fresh import KINDS

SMALL = 0.005  # a utilisation change under this shows as no change


def snapshot(results: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Utilisation, verdict and steel of every element (and each part of a corner berth's)."""
    out: dict[str, dict[str, Any]] = {}
    for kind in KINDS:
        for e in (results or {}).get(kind) or []:
            own = e.get("design") or e
            shear = (e.get("shear") or {}).get("utilisation") if kind == "slabs" else None
            wk = (e.get("cracks") or {}) if kind == "piles" else {}  # a pile's own figure is N–M alone
            crack = wk["wk_mm"] / wk["limit_mm"] if wk.get("wk_mm") and wk.get("limit_mm") else None
            used = [u for u in (e.get("utilisation"), own.get("uf"), shear, crack) if u is not None]
            steel = e.get("steel") or (e.get("infill") or {}).get("steel") or {}
            out[e.get("key") or e["element"]] = {
                "element": e["element"],
                "utilisation": round(max(used), 3) if used else None,
                "passed": e.get("passed", own.get("ok")),
                "kg_per_m3": steel.get("kg_per_m3"),
            }
    return out


def keep(earlier: dict[str, Any] | None, results: dict[str, Any] | None) -> dict[str, Any] | None:
    """What to remember when a new workbook deletes ``results``: their numbers, and those ``earlier``
    ones remember for elements that were not designed since."""
    now = snapshot(results)
    if not now:
        return earlier
    done = {e["element"] for e in now.values()}
    old = {k: e for k, e in ((earlier or {}).get("elements") or {}).items() if e["element"] not in done}
    return {"run_at": (results or {}).get("run_at"), "elements": {**old, **now}}


def compare(before: dict[str, Any] | None, results: dict[str, Any]) -> dict[str, Any] | None:
    """The comparison shown on the Design tab: a row per element designed since the new workbook, the
    ones that now fail first, then the largest rise in utilisation."""
    if not before:
        return None
    was, now = before["elements"], snapshot(results)
    done = {e["element"] for e in now.values()}
    rows = []
    for key in [*was, *(k for k in now if k not in was)]:
        a, b = was.get(key), now.get(key)
        if (a or b)["element"] not in done:
            continue
        ua, ub = (x["utilisation"] if x else None for x in (a, b))
        rows.append(
            {
                "name": key,
                "before": a,
                "after": b,
                "change": round(ub - ua, 3) if ua is not None and ub is not None else None,
                "verdict": "new"
                if a is None
                else "gone"
                if b is None
                else "now fails"
                if a["passed"] and not b["passed"]
                else "now passes"
                if b["passed"] and not a["passed"]
                else "same",
            }
        )
    if not rows:
        return None
    rows.sort(key=lambda r: (r["verdict"] != "now fails", -(r["change"] or 0)))
    return {"run_at": before["run_at"], "rows": rows, "small": SMALL}
