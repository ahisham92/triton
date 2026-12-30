"""Findings of a check of reinforcement entered as drawn: where the drawing fails and by how much.

A finding is one row: what was checked, where, what the drawing has, the limit, how far past it it is,
and the clause. ``fails`` False marks a remark: the drawing breaks one of the project's own settings
(or needs a word) but no rule of EN 1992-1-1, so it does not fail the element.
"""

from __future__ import annotations

import math
from typing import Any


def number(v: float) -> str:
    """A value as an engineer writes it: thousands apart, no more figures than it is worth."""
    if v is None or not math.isfinite(v):
        return "none"
    a = abs(v)
    if a < 0.005:
        return "0"
    return f"{v:,.0f}" if a >= 100 or abs(v - round(v)) < 1e-9 else f"{v:.1f}" if a >= 10 else f"{v:.2f}"


def finding(
    check: str,
    where: str,
    has: float,
    limit: float,
    unit: str = "",
    ref: str = "",
    fails: bool = True,
    least: bool = False,
    text: str | None = None,
) -> dict[str, Any]:
    """A limit the drawing breaks. ``least``: the limit is a minimum (the drawing has too little)."""
    past = (limit - has) if least else (has - limit)
    by = 100 * past / limit if limit and math.isfinite(has) else None
    u = f" {unit}" if unit and unit != "%" else unit
    if text is None:
        size = "" if by is None else f" ({number(by)}% {'short' if least else 'over'})"
        text = f"{number(has)}{u} against {'at least' if least else 'at most'} {number(limit)}{u}{size}"
    return {
        "check": check,
        "where": where,
        "has": None if not math.isfinite(has) else round(float(has), 3),
        "limit": round(float(limit), 3),
        "unit": unit,
        "least": least,
        "by_pct": None if by is None else round(by, 1),
        "ref": ref,
        "fails": fails,
        "text": text,
    }


def remark(check: str, where: str, text: str, ref: str = "", fails: bool = False) -> dict[str, Any]:
    """Something to say with no limit to measure it by."""
    return {
        "check": check,
        "where": where,
        "has": None,
        "limit": None,
        "unit": "",
        "least": False,
        "by_pct": None,
        "ref": ref,
        "fails": fails,
        "text": text,
    }


def capacity(check: str, where: str, utilisation: float | None, ref: str = "") -> dict[str, Any] | None:
    """The finding of a utilisation over 1, or None when it is within it."""
    if utilisation is not None and utilisation <= 1 + 1e-6:
        return None
    if utilisation is None or not math.isfinite(utilisation) or utilisation > 10:
        return remark(check, where, "utilisation over 10: unsafe by far", ref, fails=True)
    return finding(
        check,
        where,
        utilisation,
        1.0,
        "",
        ref,
        text=f"utilisation {utilisation:.2f} ({number(100 * (utilisation - 1))}% over)",
    )


def summary(findings: list[dict[str, Any]], entered: dict[str, Any], drawing: str = "") -> dict[str, Any]:
    """What the result carries: the findings, the worst first, and what was entered."""
    order = sorted(
        findings, key=lambda f: (not f["fails"], -(math.inf if f["by_pct"] is None else f["by_pct"]))
    )
    return {
        "drawing": drawing,
        "fails": sum(1 for f in findings if f["fails"]),
        "findings": order,
        "entered": entered,
    }


def sentences(findings: list[dict[str, Any]]) -> list[str]:
    """Each failing finding as a sentence, for the card's list of why it fails and the report."""
    return [f"{f['check']}, {f['where']}: {f['text']}." for f in findings if f["fails"]]
