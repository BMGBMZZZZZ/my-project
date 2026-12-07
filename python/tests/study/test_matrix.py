"""The generic rows x columns x judge structure."""

from __future__ import annotations

from perunit_study.matrix import Cell, Matrix, Verdict, cell_from_verdicts


def test_rows_columns_and_judge_are_whatever_the_caller_gives():
    # Step 7-8 of the framework: modes in the rows, setting groups in the columns.
    judge = lambda mode, group: Cell(len(mode) >= group, None, float(len(mode) - group))
    m = Matrix(["a", "bbb"], [1, 2, 3], judge).evaluate()
    assert m.counts() == {"rows": 2, "columns": 3, "cells": 6, "passed": 4, "rows_covered": 2}
    assert m.cell("a", 2).passed is False and m.cell("bbb", 3).margin == 0.0

    other = Matrix(["a", "bbb"], [1, 2, 3], lambda r, c: Cell(False, "never", None)).evaluate()
    assert other.counts()["passed"] == 0 and not other.row_covered("a")


def test_pairs_that_do_not_apply_have_no_cell():
    m = Matrix([1, 2], [1, 2], lambda r, c: Cell(True, None, None), applies=lambda r, c: r != c).evaluate()
    assert m.cell(1, 1) is None and m.cell(1, 2).passed
    assert m.counts()["cells"] == 2


def test_key_names_rows_and_columns():
    m = Matrix([{"id": "x"}], [{"id": "y"}], lambda r, c: Cell(True, None, None), key=lambda item: item["id"]).evaluate()
    assert list(m.cells) == [("x", "y")]


def test_progress_is_reported():
    seen = []
    Matrix([1], [1, 2], lambda r, c: Cell(True, None, None)).evaluate(lambda done, total: seen.append((done, total)))
    assert seen == [(1, 2), (2, 2)]


def test_a_cell_passes_only_if_every_evaluated_criterion_does():
    cell = cell_from_verdicts([Verdict("a", True, 0.2), Verdict("b", True, 0.05), Verdict("c", False, None, evaluated=False)])
    assert cell.passed and cell.binding is None and cell.margin == 0.05 and cell.failed == ()


def test_binding_is_the_structural_rule_first_then_the_smallest_margin():
    numeric = [Verdict("voltage", False, -0.01), Verdict("loading", False, -0.2), Verdict("capacity", True, 0.3)]
    assert cell_from_verdicts(numeric).binding == "loading"
    assert cell_from_verdicts(numeric).margin == -0.2
    with_rule = [*numeric, Verdict("supply", False), Verdict("interlock", False)]
    assert cell_from_verdicts(with_rule, ["interlock", "supply"]).binding == "interlock"
    assert cell_from_verdicts(with_rule, ["supply", "interlock"]).binding == "supply"
    assert cell_from_verdicts(with_rule).failed == ("voltage", "loading", "supply", "interlock")
