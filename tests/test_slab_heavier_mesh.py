"""A heavier mesh where the lightest one cannot pass the final check, and the choice of mesh spacing."""

import pytest

from triton.design import slabs
from triton.project import DesignSettings, SlabInput

LAYERS = ("bottom_x", "bottom_y", "top_x", "top_y")


def fake(needs: dict, ratio: float = 3.0, own: tuple = (), calls: list | None = None):
    """A design_slab whose top_x strip passes once its mesh bars reach ``needs['top_x']``."""

    def run(name, slab, settings, *args, base_mesh=None, **kw):
        phi = {k: (base_mesh or {}).get(k, 16) for k in LAYERS}
        if calls is not None:
            calls.append(phi["top_x"])
        u = 0.9 if phi["top_x"] >= needs["top_x"] else 1.2
        row = {"layer": "top_x", "strip": "column", "user_set": False}
        return {
            "layers": {
                k: {
                    "basic": {
                        "phi": p,
                        "label": f"Ø{p} @ 150",
                        "set_by": "user" if k in own else "least steel",
                    },
                    "mode": "mesh_and_additional",
                }
                for k, p in phi.items()
            },
            "strip_design": {"rows": [{**row, "ratio": 0.8, "wk_mm": 0.2 * u, "wk_limit_mm": 0.2}]},
            "utilisation": u,
            "shear": {"utilisation": 0.5},
            "steel": {"max_ratio_pct": ratio},
            "notes": [],
        }

    return run


def heavier(monkeypatch, *a, **k):
    monkeypatch.setattr(slabs, "design_slab", fake(*a, **k))
    return slabs.with_heavier_mesh("Deck", SlabInput(), DesignSettings(), ())


def test_the_least_heavier_mesh_that_passes_is_used(monkeypatch):
    d = heavier(monkeypatch, {"top_x": 25})
    assert d["layers"]["top_x"]["basic"]["phi"] == 25 and d["utilisation"] == 0.9
    assert d["layers"]["bottom_x"]["basic"]["phi"] == 16  # only the layer that fails
    assert "Heavier mesh than the least steel one: Ø25 @ 150" in d["notes"][-1]


def test_a_mesh_over_4_percent_is_told_not_used(monkeypatch):
    d = heavier(monkeypatch, {"top_x": 25}, ratio=4.6)
    assert d["layers"]["top_x"]["basic"]["phi"] == 16 and d["utilisation"] == 1.2
    assert "4.6% steel" in d["notes"][-1] and "couplers" in d["notes"][-1]


def test_no_more_runs_when_it_passes_is_your_mesh_or_nothing_helps(monkeypatch):
    for needs, own, runs in (({"top_x": 16}, (), 1), ({"top_x": 25}, ("top_x",), 1), ({"top_x": 99}, (), 2)):
        calls: list = []
        d = heavier(monkeypatch, needs, own=own, calls=calls)
        assert len(calls) == runs and d["layers"]["top_x"]["basic"]["phi"] == 16 and d["notes"] == []


@pytest.mark.parametrize(
    "by_spacing, chosen",
    [
        ({150.0: (0.9, 0.9, 250), 200.0: (0.9, 1.01, 200)}, 150.0),  # the lighter one fails in shear
        ({150.0: (1.1, 0.9, 250), 200.0: (1.5, 0.9, 200)}, 150.0),  # neither: the one nearer to passing
        ({150.0: (0.9, 0.9, 250), 200.0: (0.95, 0.9, 200)}, 200.0),  # both pass: the lighter
    ],
)
def test_mesh_spacing_picked(monkeypatch, by_spacing, chosen):
    def run(name, slab, settings, args):
        u, v, kg = by_spacing[settings.reinforcement.slab_spacings[0]]
        return {"steel": {"kg_per_m3": kg}, "utilisation": u, "passed": u <= 1 and v <= 1,
                "shear": {"utilisation": v}, "notes": []}  # fmt: skip

    monkeypatch.setattr(slabs, "with_heavier_mesh", run)
    monkeypatch.setattr(slabs, "_with_openings", lambda d, *a: d)
    d = slabs.design_slab_meshes("Deck", SlabInput(), DesignSettings(), {}, [], {}, None, {})
    assert d["mesh_choice"]["chosen_mm"] == chosen
