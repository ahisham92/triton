"""Check loads issued in a calculation against the section's own Plaxis results.

A calculation types its design loads by hand (N, M and V of a pile, a beam or a wall). Each typed row is
looked for among the element's results: the node whose values are closest, as typed (misfit), and the
node that matches once all its values are scaled by one factor (an implied width or multiplier). So a
typed load that is a per-metre plate value left unmultiplied shows up as a factor equal to the width, a
load from another pile or another Plaxis run shows as a large misfit, and a load from the right node shows
as a misfit near zero. Magnitudes are compared, as sign rules differ between programs (AdSec is the
inverse of Plaxis).
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

SCALED_MIN_COLUMNS = 3  # with fewer, some node always fits once scaled
FACTOR_RANGE = (0.2, 20.0)


def check(sheets: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """For each typed row ({column: value}, optional "combination"): the closest node as typed and the
    closest once scaled, each with its place, combination, values and misfit (largest relative difference
    of the typed values)."""
    frames = {c: s.frame for c, s in (sheets or {}).items() if {"X", "Y", "Z"} <= set(s.frame.columns)}
    out = []
    for row in rows:
        want = {
            k: float(v)
            for k, v in row.items()
            if k != "combination" and v is not None and math.isfinite(float(v)) and abs(float(v)) > 0
        }
        combos = [row["combination"]] if row.get("combination") in frames else list(frames)
        cols = [k for k in want if all(k in frames[c].columns for c in combos)]
        missing = sorted(set(want) - set(cols))
        if not cols or not combos:
            out.append({"row": row, "error": "none of these columns are in the element's results"})
            continue
        b = np.abs(np.array([want[k] for k in cols]))
        best: dict[str, Any] = {"as_typed": None, "scaled": None}
        for c in combos:
            f = frames[c]
            a = np.abs(f[cols].to_numpy(float))
            ok = np.isfinite(a).all(axis=1)
            if not ok.any():
                continue
            raw = (np.abs(a - b) / b).max(axis=1)
            aa = (a * a).sum(axis=1)
            k = np.where(aa > 0, (a @ b) / np.where(aa > 0, aa, 1), np.nan)
            if len(cols) < SCALED_MIN_COLUMNS:
                k = np.full(len(a), np.nan)
            k = np.where((k >= FACTOR_RANGE[0]) & (k <= FACTOR_RANGE[1]), k, np.nan)
            sc = (np.abs(a * k[:, None] - b) / b).max(axis=1)
            for key, mis, scale in (("as_typed", raw, None), ("scaled", sc, k)):
                m = np.where(ok & np.isfinite(mis), mis, np.inf)
                i = int(np.argmin(m))
                if not math.isfinite(m[i]):
                    continue
                if best[key] is None or m[i] < best[key]["misfit"]:
                    r = f.iloc[i]
                    best[key] = {
                        "misfit": float(m[i]),
                        "combination": c,
                        "node": None if "Node" not in f.columns else _int(r["Node"]),
                        "x": round(float(r["X"]), 2),
                        "y": round(float(r["Y"]), 2),
                        "z": round(float(r["Z"]), 2),
                        "values": {q: round(float(r[q]), 1) for q in cols},
                        **({} if scale is None else {"factor": round(float(scale[i]), 3)}),
                    }
        for v in best.values():
            if v is not None:
                v["misfit_pct"] = round(100 * v.pop("misfit"), 1)
        out.append({"row": row, "columns": cols, "ignored": missing, **best, "verdict": _verdict(best)})
    return out


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _verdict(best: dict[str, Any]) -> str:
    t, s = best.get("as_typed"), best.get("scaled")
    if t is not None and t["misfit_pct"] <= 2:
        return "found: these are the results at this node"
    if s is not None and s["misfit_pct"] <= 2 and abs(s["factor"] - 1) > 0.02:
        return (
            f"found once scaled by {s['factor']:g}: per-metre results times a width or multiplier "
            "(check it is the one meant)"
        )
    if t is not None and t["misfit_pct"] <= 10:
        return "close to this node (within 10%), not exact: rounding, another node nearby or another run"
    return "no node matches: another Plaxis run, another element, or hand-edited values"
