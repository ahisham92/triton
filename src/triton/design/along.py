"""What the calculation report's diagrams need from a design, kept with its results: the design actions
along the member and the N–M curves of its sections. Display only: nothing is designed from them, so an
older result without them only leaves those diagrams out until the element is designed again."""

from __future__ import annotations

import numpy as np
import pandas as pd

CURVE_POINTS = 90
MAX_POINTS = 1500  # results kept for a beam's or wall's N–M diagram


def envelope(f: pd.DataFrame, by: str, step: float, actions: dict[str, str]) -> list[dict]:
    """The largest and smallest of each action (output name -> column) in every ``step`` m along ``by``,
    in ascending order of place. The nodes of different members rarely share a level, so each member
    (its combination and plan position) is also read between its own nodes: without that the envelope
    dips wherever the governing member happens to have no node."""
    if f is None or f.empty or by not in f.columns:
        return []
    cols = {k: c for k, c in actions.items() if c in f.columns}
    names = list(dict.fromkeys(cols.values()))
    if not names:
        return []
    at = f[by].to_numpy(float)
    values = f[names].to_numpy(float)
    bins = np.round(at / step).astype(int)
    first = bins.min()
    grid = np.arange(first, bins.max() + 1) * step
    hi = np.full((len(grid), len(names)), -np.inf)
    lo = np.full((len(grid), len(names)), np.inf)
    np.fmax.at(hi, bins - first, values)
    np.fmin.at(lo, bins - first, values)
    if {"combination", "X", "Y"} <= set(f.columns) and by == "Z":
        member = f.groupby([f["combination"].astype(str), f["X"].round(2), f["Y"].round(2)]).ngroup()
        order = np.lexsort((at, member.to_numpy()))
        ends = np.flatnonzero(np.diff(member.to_numpy()[order])) + 1
        for own in np.split(order, ends):
            z = at[own]
            inside = (grid >= z[0]) & (grid <= z[-1])
            if len(own) < 2 or not inside.any():
                continue
            level, start = np.unique(z, return_index=True)
            for k in range(len(names)):  # a node shared by two elements has a value from each
                v = values[own, k]
                top = np.interp(grid[inside], level, np.maximum.reduceat(v, start))
                low = np.interp(grid[inside], level, np.minimum.reduceat(v, start))
                hi[inside, k] = np.fmax(hi[inside, k], top)
                lo[inside, k] = np.fmin(lo[inside, k], low)
    return [
        {
            "at": round(float(g), 3),
            **{
                k: [round(float(lo[i, names.index(c)]), 1), round(float(hi[i, names.index(c)]), 1)]
                for k, c in cols.items()
            },
        }
        for i, g in enumerate(grid)
        if np.isfinite(hi[i]).all() and np.isfinite(lo[i]).all()
    ]


def thin_curve(curve: np.ndarray, points: int = CURVE_POINTS) -> list[list[float]]:
    """An N–M curve with about ``points`` of its rows, even along its drawn length, both ends and the
    largest moment kept."""
    c = np.asarray(curve, float)
    if len(c) > points:
        span = np.maximum(np.ptp(c, axis=0), 1e-9)
        run = np.concatenate([[0.0], np.cumsum(np.hypot(*(np.diff(c, axis=0) / span).T))])
        at = np.searchsorted(run, np.linspace(0, run[-1], points)).clip(0, len(c) - 1)
        c = c[np.unique(np.concatenate([at, [0, len(c) - 1, int(np.argmax(np.abs(c[:, 1])))]]))]
    return np.round(c, 1).tolist()


def thin_points(util: np.ndarray, extremes: list[np.ndarray], limit: int = MAX_POINTS) -> np.ndarray:
    """Which results to keep for a diagram: all of them up to ``limit``, else the most utilised, the
    ends of every action in ``extremes`` and an even pick of the rest."""
    n = len(util)
    if n <= limit:
        return np.arange(n)
    top = np.argsort(-util)[: limit // 2]
    ends = [i for e in extremes for i in (int(np.argmin(e)), int(np.argmax(e)))]
    rest = np.linspace(0, n - 1, limit // 2).astype(int)
    return np.unique(np.concatenate([top, ends, rest]))
