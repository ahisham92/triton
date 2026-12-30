"""The detailed report's diagrams: what the design keeps for them, and the pictures themselves."""

import io

import numpy as np
import pandas as pd
import pytest
from PIL import Image
from test_beams import beam_rows, uniform
from test_dwall import _design as dwall
from test_slabs import deck_workbook

from triton import calc_figures as fig
from triton.design.along import envelope, thin_curve, thin_points
from triton.design.beams import design_beam
from triton.design.runner import run_section
from triton.project import BeamInput, DesignSettings, PileInput, Project, Section, SlabInput
from triton.report import RENDERERS, build_report
from triton.validation import import_sheets


def is_picture(png):
    return png is not None and Image.open(io.BytesIO(png)).width > 300


@pytest.fixture(scope="module")
def designed():
    section = Section(
        name="S", elements={"Deck": SlabInput(thickness=800), "Pile(1)": PileInput(head_level=2.7)}
    )
    results = run_section(DesignSettings(), section, deck_workbook())
    results["run_at"] = "2026-12-30T10:00"
    return Project(sections=[section]), section, results


def test_envelope_reads_each_member_between_its_own_nodes():
    # The governing pile has no node at -1: the envelope still carries its line there.
    f = pd.DataFrame(
        {
            "combination": "A",
            "X": [0, 0, 5, 5, 5],
            "Y": 0.0,
            "Z": [0.0, -2.0, 0.0, -1.0, -2.0],
            "M": [100.0, 200.0, 1.0, 2.0, 3.0],
        }
    )
    rows = {r["at"]: r["M"] for r in envelope(f, "Z", 1.0, {"M": "M", "V": "absent"})}
    assert rows == {0.0: [1.0, 100.0], -1.0: [2.0, 150.0], -2.0: [3.0, 200.0]}
    assert envelope(f.iloc[:0], "Z", 1.0, {"M": "M"}) == []


def test_envelope_keeps_a_peak_between_the_steps_and_both_values_of_a_shared_node():
    f = pd.DataFrame(
        {"combination": "A", "X": 0.0, "Y": 0.0, "Z": [0.0, -0.6, -0.6, -2.0], "V": [1.0, 9.0, -7.0, 1.0]}
    )
    rows = envelope(f, "Z", 1.0, {"V": "V"})
    assert max(r["V"][1] for r in rows) == 9.0 and min(r["V"][0] for r in rows) == -7.0


def test_thinning_keeps_what_governs():
    c = np.column_stack([np.linspace(9, -3, 400), np.sin(np.linspace(0, np.pi, 400))])
    t = np.array(thin_curve(c))
    assert len(t) <= 95 and t[0].tolist() == [9, 0] and t[-1][0] == -3 and t[:, 1].max() == 1.0
    u = np.arange(5000) / 5000
    keep = thin_points(u, [-u])
    assert len(keep) <= 1502 and 4999 in keep and 0 in keep


def test_pile_keeps_its_actions_and_a_curve_for_each_cage(designed):
    p = designed[2]["piles"][0]
    assert max(r["M"][1] for r in p["actions"]) == pytest.approx(
        max(q["M_kNm"] for q in p["moments"]), abs=0.1
    )
    for r in p["curtailment"]["runs"]:
        assert len(r["curve"]) > 20
    # The drawn curve of the head cage is the designed one.
    head = np.array(p["curtailment"]["runs"][0]["curve"])
    assert head[:, 1].max() == pytest.approx(np.array(p["curve"])[:, 1].max(), rel=1e-3)
    for draw in (fig.pile_sections, fig.pile_nm, fig.pile_actions):
        assert is_picture(draw(p))


def test_detailed_report_has_the_figures_numbered_and_the_summary_none(designed):
    project, section, results = designed
    rep = build_report(project, section, results, "detailed")
    heads = [b.text for b in rep.blocks if b.kind == "caption" and b.text.startswith("Figure A-")]
    assert [h.split(":")[0] for h in heads] == [f"Figure A-{i + 1}" for i in range(len(heads))]
    for want in ("Pile(1): section", "Pile(1): N–M", "Pile(1): ULS design actions", "Deck: one metre"):
        assert any(want in h for h in heads), want
    assert not any("Not shown" in b.text for b in rep.blocks)
    for render, _ in RENDERERS.values():
        assert len(render(rep)) > 10_000
    short = build_report(project, section, results, "summary")
    assert not any(b.text.startswith("Figure A-") for b in short.blocks)


def test_an_older_design_draws_what_it_has_and_says_what_is_missing(designed):
    project, section, results = designed
    old = {k: v for k, v in results["piles"][0].items() if k != "actions"}
    runs = [{k: v for k, v in r.items() if k != "curve"} for r in old["curtailment"]["runs"]]
    old["curtailment"] = {**old["curtailment"], "runs": runs}
    assert is_picture(fig.pile_nm(old)) and is_picture(fig.pile_actions(old))
    rep = build_report(project, section, {**results, "piles": [old]}, "detailed")
    assert any("N, M2 and M3 against level" in b.text for b in rep.blocks if b.kind == "note")


def test_beam_figures():
    raw = {
        "Front Beam-PT-B-Apron": beam_rows(uniform(m22=100.0, q23=30.0)),
        "Front Beam-PT-C-Apron": beam_rows(uniform(m22=-80.0, q23=-20.0)),
        "Front Beam-QP": beam_rows(uniform(m22=60.0)),
    }
    sheets = import_sheets(raw).elements()["Front Beam"]
    beam = BeamInput(kind="front_beam", width=2000, depth=1600)
    b = design_beam("Front Beam", beam, DesignSettings(), sheets, [], {}, None)
    cv = b["bending"]["curves"]
    assert max(m for _, m in cv["v+"]) > 0 > min(m for _, m in cv["v-"])
    # The most utilised result is among those drawn, and Mv along the beam reaches the extremes.
    assert max(q[4] for q in b["bending"]["points"]) == pytest.approx(b["bending"]["utilisation"], abs=1e-3)
    ex = b["bending"]["extremes"]["Mv"]
    assert max(r["Mv"][1] for r in b["actions"]) == ex["max"]
    assert min(r["Mv"][0] for r in b["actions"]) == ex["min"]
    for draw in (fig.beam_section, fig.beam_nm, fig.beam_actions):
        assert is_picture(draw(b))
    old = {**b, "bending": {k: v for k, v in b["bending"].items() if k != "curves"}, "actions": None}
    assert fig.beam_nm(old) is None and is_picture(fig.beam_actions(old))


def test_diaphragm_wall_figures():
    d = dwall()
    assert max(r["M"][1] for r in d["actions"]) == max(z["M_max"] for z in d["zones"])
    assert is_picture(fig.wall_nm(d)) and is_picture(fig.wall_section(d)[0])
    assert is_picture(fig.wall_actions(d, d["profile"]))


def test_axis_labels_show_the_decimals_they_need():
    assert fig._axis_labels([-5.0, -2.5, 0.0]) == ["−5.0", "−2.5", "0.0"]
    assert fig._axis_labels([0.0, 1000.0]) == ["0", "1,000"]
    assert fig._axis_labels([0.0, 0.25]) == ["0.00", "0.25"]


def test_paper_stays_white_and_the_colours_exact():
    canvas = fig.Canvas(400, 200)
    canvas.d.rectangle((200, 100, 400, 300), fill=fig.RED)
    img = Image.open(io.BytesIO(canvas.png())).convert("RGB")
    assert img.getpixel((2, 2)) == (255, 255, 255)
    assert img.getpixel((150, 100)) == fig.RED
