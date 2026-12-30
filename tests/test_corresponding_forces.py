"""N, V, M and T checked together act at one place in one combination (never each one's own largest)."""

import math

import numpy as np
import pandas as pd
import pytest

from triton.design.beams import Cage, Face, Geometry, _link_design, torsion_share
from triton.design.bollard import in_beam
from triton.design.circular import ConcreteLaw, SteelLaw
from triton.design.construction_joints import _least_shares
from triton.design.rect import Bars, RectSection, torsion_bending
from triton.project import BeamInput, Bollard, DesignSettings


def _beam(rows):
    beam = BeamInput(width=2000, depth=1500, concrete="C40/50")
    f = pd.DataFrame(rows, columns=["N", "V", "Vh", "T", "Nv"]).assign(
        combination="ULS", s=0.0, Mv=0.0, Mh=0.0
    )
    face = Face(12, 25, 1)
    return beam, f, Geometry(2000, 1500, 50, 16, 20), Cage(face, face, Face(5, 16, 1))


def _links(rows):
    beam, f, g, cage = _beam(rows)
    return _link_design(beam, DesignSettings(), g, cage, f, pd.DataFrame(), None)


def test_links_take_the_shear_and_torsion_that_act_together():
    v, t = (0.0, 5000.0, 0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 3000.0, 0.0)
    apart, both = _links([v, t]), _links([(0.0, 5000.0, 0.0, 3000.0, 0.0)])
    alone = [_links([v]), _links([t])]
    # The two apart need what the worse one needs, not their sum.
    kg = [q["link"]["kg_per_m"] for q in (apart, both, *alone)]
    assert kg[0] == pytest.approx(max(kg[2:])) and kg[0] < kg[1]


def test_shear_reads_the_axial_force_of_its_own_node():
    # Compression with the shear, tension only with the peak moment: the concrete still helps.
    own, other = _links([(-500.0, 900.0, 0.0, 0.0, 500.0)]), _links([(500.0, 900.0, 0.0, 0.0, -500.0)])
    assert own["governing"]["VRd_c_kN"] > 0 and other["governing"]["VRd_c_kN"] == 0


def test_bending_loses_only_its_own_torsion_steel():
    def section(k):
        a = np.full(8, 3000.0 * (1 - 0.5 * k))
        u = np.tile(np.linspace(-800, 800, 4), 2)
        return RectSection(
            2000, 1500, Bars(u, np.repeat([650.0, -650.0], 4), a), ConcreteLaw(40.0), SteelLaw(435.0)
        )

    n, mh = np.zeros(2), np.zeros(2)
    mv = np.array([5000.0, 1000.0])  # the large moment has no torsion, the small one all of it
    u, sec = torsion_bending(section, np.array([0.0, 1.0]), n, mv, mh)
    assert u[0] == pytest.approx(section(0).utilisation(n[:1], mv[:1], mh[:1])[0])
    assert u[1] == pytest.approx(section(1).utilisation(n[1:], mv[1:], mh[1:])[0])
    assert sec.bars.total == pytest.approx(section(0).bars.total)
    # Together at one place it is the old answer.
    assert torsion_bending(section, np.ones(2), n, mv, mh)[0][0] == pytest.approx(
        section(1).utilisation(n[:1], mv[:1], mh[:1])[0]
    )


def test_torsion_share_follows_each_results_own_torsion():
    beam, f, g, cage = _beam([(0.0, 100.0, 0.0, 2000.0, 0.0), (0.0, 100.0, 0.0, 500.0, 0.0), (0.0,) * 5])
    asl = _link_design(beam, DesignSettings(), g, cage, f, pd.DataFrame(), None)["torsion_long_steel_mm2"]
    assert torsion_share(beam, DesignSettings(), g, cage, f, asl) == pytest.approx([1, 0.25, 0], abs=0.01)


def test_least_share_of_each_result():
    m = np.array([0.5, 1.0, 2.0, 9.0])  # util = m / (0.8 + k)
    k = _least_shares(lambda k: m / (0.8 + k), 4)
    assert k[:3] == pytest.approx([0, 0.2, 1.2], abs=0.01) and k[1] >= 0.2 - 1e-12
    assert math.isinf(k[3])


def test_one_bollard_pull_has_one_direction():
    b = Bollard()
    out = in_beam(b, 1500.0, "C40/50", 435.0, (2000.0, 1500.0, 50.0, 16.0), 3.2)
    along = 1500e3 / 435
    lift = math.radians(b.max_line_angle)
    L, d = b.span or 3.2, 1500 - (50 + 16 + b.extra_bar / 2)
    up = 1500 * L / 4 * 1e6 / (0.9 * d * 435)
    tef = max(2000 * 1500 / 7000, 2 * (50 + 16 + b.extra_bar / 2))
    ak, uk = (2000 - tef) * (1500 - tef), 2 * (3500 - 2 * tef)
    ted = 1500 * (b.line_height + 0.75) / 2
    share = ted * 1e6 * uk / (2 * ak * 435) * 2000 / 7000
    # The closed-form largest over all level directions, then over the lift.
    level = math.hypot(along, share)
    phi = min(math.atan2(up, level), lift)
    assert out["top_total_mm2"] == pytest.approx(level * math.cos(phi) + up * math.sin(phi), rel=2e-3)
    assert out["top_total_mm2"] < along + up * math.sin(lift) + share
