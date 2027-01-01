"""Part 2: the handover package (hourly curves, reference-cell selection, the written package against its inputs)."""

from __future__ import annotations

import json
import math

import pytest

import pf_fixtures as fx
from perunit_study.pf import handover, hourly, tables


@pytest.fixture(scope="module")
def texts():
    return fx.texts()


@pytest.fixture(scope="module")
def inp(cases_root, sections_root):
    from perunit_study import config as config_module
    from perunit_study.pf import common

    return common.load(cases_root, sections_root, fx.RESULTS, config_module.load())


def _num(v):
    return None if v == "NA" else float(v)


# ---------------------------------------------------------------- without the inputs

def test_manifest_lists_every_file_with_its_hash(texts):
    m = json.loads(texts["manifest.json"])
    assert set(m["files"]) == set(texts) - {"manifest.json"}
    assert "未在 PowerFactory 中运行过" in json.dumps(m, ensure_ascii=False)
    for name in ("units", "sign_convention", "bases", "rules", "sources"):
        assert m[name], name


def test_reference_cells_follow_the_three_rules(texts):
    cells = fx.rows(texts["reference/cells.csv"])
    assert 0 < len(cells) <= handover.MAX_REFERENCE_CELLS
    reasons = [w for c in cells for w in c["selected_by"].split(";")]
    cover = {r["mode_id"] for r in fx.rows(texts["reference/sc_max.csv"])}
    assert {w.split(":")[1].split("(")[0] for w in reasons if w.startswith("mode:")} == cover
    with_margin = {c for c in handover.MARGIN_CRITERIA
                   if any(_num(r[f"margin_{c}"]) is not None for r in fx.rows(texts["reference/adopted_margins.csv"]) if r["stored_text"].startswith("P"))}
    assert {w.split(":")[1] for w in reasons if w.startswith("criterion:")} == with_margin
    classes = {r["category"] for r in fx.rows(texts["contingencies.csv"]) if r["set"] == "formal"}
    assert {w.split(":")[1] for w in reasons if w.startswith("event_class:")} <= classes
    for c in cells:
        assert c["verdict"] == "P"


def test_criterion_cells_have_the_smallest_passing_margin(texts):
    adopted = [r for r in fx.rows(texts["reference/adopted_margins.csv"]) if r["stored_text"].startswith("P")]
    cells = fx.rows(texts["reference/cells.csv"])
    for c in cells:
        for w in c["selected_by"].split(";"):
            if not w.startswith("criterion:"):
                continue
            crit = w.split(":")[1]
            smallest = min(_num(r[f"margin_{crit}"]) for r in adopted if _num(r[f"margin_{crit}"]) is not None)
            mine = next(_num(r[f"margin_{crit}"]) for r in adopted if r["cell_id"] == c["cell_id"])
            assert mine == smallest, crit


def test_fallback_for_modes_without_a_passing_cell_is_labelled(texts):
    for c in fx.rows(texts["reference/cells.csv"]):
        for w in c["selected_by"].split(";"):
            if w.startswith("mode:") and c["event"] != "NONE":
                assert "(no_passing_cell_without_contingency)" in w


def test_hourly_year_is_complete_and_signed(texts):
    rows = fx.rows(texts["hourly/element_p_y0001.csv"])
    assert len(rows) == 8760
    for r in rows:
        for e in ("LOAD_I_IMPORTANT", "LOAD_II_IMPORTANT", "LOAD_I_GENERAL", "LOAD_II_GENERAL", "MOTOR_I", "MOTOR_II"):
            assert float(r[f"{e}_p_mw"]) <= 0
        assert r["mode_id"] == {"G": "T4-M19", "I": "T4-M21"}[r["state"]]


def test_hourly_reproduces_the_y0001_sections(texts):
    """Every section of group Y0001 is its own hour of the year file, element by element.

    The sections of step 2 are written with six decimals (MW), the year file is not rounded: they agree to half a unit of the sixth decimal.
    """
    year = fx.rows(texts["hourly/element_p_y0001.csv"])
    n = 0
    for s in fx.rows(texts["sections.csv"]):
        if s["group"] != hourly.GROUP:
            continue
        h = year[int(s["hour"])]
        assert h["state"] == s["state"]
        for col in s:
            if col.endswith("_p_mw"):
                assert math.isclose(float(h[col]), float(s[col]), abs_tol=5e-7 + 1e-12), (s["section_id"], col)
        n += 1
    assert n > 0


def test_hourly_energy_balance_per_hour(texts):
    """Generation positive, load negative: each hour's element powers sum to zero (the step-1 type curves are balanced)."""
    worst = 0.0
    for r in fx.rows(texts["hourly/element_p_y0001.csv"]):
        worst = max(worst, abs(sum(float(v) for k, v in r.items() if k.endswith("_p_mw"))))
    assert worst < 2e-6  # the type curves of step 1 are balanced to their written precision (1e-6 MW per column)


# ---------------------------------------------------------------- with the inputs

def test_tables_regenerate_to_the_written_package(texts, inp):
    """The tables that need no load flow, rebuilt from the inputs, are byte for byte the written ones."""
    from perunit_study.pf.common import csv_text

    by_name = {n: f(inp) for n, f in tables.BUILD_TABLES.items()}
    built = {f"build/{n}.csv": t for n, t in by_name.items()}
    built["build_checklist.csv"] = tables.checklist(inp, by_name)
    built["modes.csv"] = tables.mode_table(inp)
    built["contingencies.csv"] = tables.contingency_table(inp)
    built["post_actions.csv"] = tables.post_action_table(inp)
    built["sections.csv"] = tables.section_table(inp)
    built["motor_start_states.csv"] = tables.motor_start_table(inp)
    built["limits.csv"] = tables.limit_table(inp)
    built["sc_generator_choices.csv"] = tables.sc_choice_table(inp)
    hcols, hrows, _ = hourly.year(inp, tables.ELEMENTS)
    built["hourly/element_p_y0001.csv"] = (hcols, hrows)
    for path, (cols, rows) in built.items():
        assert csv_text(cols, rows) == texts[path], path


def test_selection_rerun_on_the_written_margins(texts, inp):
    """select() on the adopted margins as written gives the written reference cells and reasons."""
    adopted = {}
    for r in fx.rows(texts["reference/adopted_margins.csv"]):
        m = {c: _num(r[f"margin_{c}"]) for c in handover.MARGIN_CRITERIA}
        adopted[r["cell_id"]] = (r["stored_text"], {k: v for k, v in m.items() if v is not None}, {})
    picked = handover.select(inp, handover.stored_matrix(inp), adopted)
    written = {r["cell_id"]: r["selected_by"] for r in fx.rows(texts["reference/cells.csv"])}
    assert {k.id: ";".join(w) for k, w in picked} == written
    # cells that tie are not told apart by the last bits of their margins
    nudged = {cid: (text, {k: v * (1 - i % 2 * 1e-14) for k, v in m.items()}, rest) for i, (cid, (text, m, rest)) in enumerate(reversed(adopted.items()))}
    assert {k.id: ";".join(w) for k, w in handover.select(inp, handover.stored_matrix(inp), nudged)} == written
