"""Minimum cover by exact enumeration, and its tie-breaks (README v1.6, 5.4)."""

from __future__ import annotations

from itertools import combinations

from perunit_study.cover import greedy_assignment, minimum_cover


def table(spec: dict[str, str]) -> tuple[list[str], list[str], dict]:
    """``{"A": "1100"}``: column A covers rows r0 and r1."""
    columns = list(spec)
    rows = [f"r{i}" for i in range(len(next(iter(spec.values()))))]
    return rows, columns, {(r, c): spec[c][i] == "1" for c in columns for i, r in enumerate(rows)}


def test_the_smallest_set_not_the_greedy_one():
    # greedy takes A first (4 rows) and then needs B and C; B and C alone cover everything
    rows, columns, passes = table({"A": "011110", "B": "111000", "C": "000111"})
    cover = minimum_cover(rows, columns, passes)
    assert set(cover.columns) == {"B", "C"} and cover.optimal_sets == 1 and len(cover.covered) == 6


def test_rows_nobody_covers_are_left_out_and_reported_by_absence():
    rows, columns, passes = table({"A": "1100", "B": "0100"})
    cover = minimum_cover(rows, columns, passes)
    assert cover.columns == ("A",) and cover.covered == frozenset({"r0", "r1"})  # r2, r3: the inherent gap


def test_agrees_with_brute_force_on_a_larger_table():
    spec = {"A": "1100000011", "B": "0011000000", "C": "0000110000", "D": "0000001100", "E": "1010101010", "F": "0101010101", "G": "0000000001"}
    rows, columns, passes = table(spec)
    cover = minimum_cover(rows, columns, passes)
    everything = {r for r in rows if any(passes[(r, c)] for c in columns)}
    smallest = next(
        k for k in range(1, len(columns) + 1)
        if any({r for r in rows if any(passes[(r, c)] for c in pick)} == everything for pick in combinations(columns, k))
    )
    assert len(cover.columns) == smallest == 2 and set(cover.columns) == {"E", "F"}


def test_tie_break_base_column_then_switches_then_margin():
    # {A, B} and {A, C} and {D, C} all cover; D covers fewer normal rows than A
    rows, columns, passes = table({"A": "1110", "B": "0001", "C": "0001", "D": "1110"})
    normal = frozenset({"r0", "r1"})
    passes[("r1", "D")] = False
    passes[("r1", "B")] = True  # keep everything coverable without D holding r1
    distance = lambda a, b: {("A", "B"): 3, ("A", "C"): 1}.get((a, b), 2)  # noqa: E731
    cover = minimum_cover(rows, columns, passes, normal_rows=normal, distance=distance)
    assert cover.base == "A" and cover.columns == ("A", "C") and cover.switch_count == 1 and cover.base_normal_rows == 2
    assert cover.optimal_sets == 3

    # equal on both counts: the larger margin decides
    rows, columns, passes = table({"A": "110", "B": "001", "C": "001"})
    margins = {(r, c): 0.01 for r in rows for c in columns}
    margins[("r2", "C")] = 0.05
    cover = minimum_cover(rows, columns, passes, normal_rows=frozenset({"r0"}), margins=margins)
    assert cover.columns == ("A", "C") and cover.margin == (0.01 + 0.01 + 0.05) / 3


def test_an_empty_matrix_has_an_empty_cover():
    rows, columns, passes = table({"A": "00", "B": "00"})
    cover = minimum_cover(rows, columns, passes)
    assert cover.columns == () and cover.base is None and cover.covered == frozenset()


def test_the_column_that_covers_most_takes_its_rows_first():
    rows, columns, passes = table({"A": "1100", "B": "0111"})
    assert greedy_assignment(rows, ["A", "B"], passes) == [("B", ["r1", "r2", "r3"]), ("A", ["r0"])]
    # a tie goes to the column named first
    rows, columns, passes = table({"A": "110", "B": "011"})
    assert greedy_assignment(rows, ["A", "B"], passes) == [("A", ["r0", "r1"]), ("B", ["r2"])]
    assert greedy_assignment(rows, [], passes) == []


def test_a_base_column_for_every_group_of_rows():
    # rows r0, r1 with a grid, r2, r3 without; I serves everything, G only the rows with a grid
    rows, columns, passes = table({"I": "1111", "G": "1100", "J": "0001"})
    normal = frozenset({"r0", "r2"})
    groups = [("with", frozenset({"r0", "r1"}), frozenset({"G"})), ("without", frozenset({"r2", "r3"}), frozenset({"I", "J"}))]
    alone = minimum_cover(rows, columns, passes, normal_rows=normal)
    assert alone.columns == ("I",)
    # I alone covers every row, but it may not be the base where there is a grid: G comes in
    cover = minimum_cover(rows, columns, passes, normal_rows=normal, groups=groups, distance=lambda a, b: 2)
    assert set(cover.columns) == {"G", "I"} and dict(cover.bases) == {"with": "G", "without": "I"}
    assert cover.base == "G" and cover.columns[0] == "G"
    assert dict(cover.switches_by_group) == {"with": 2, "without": 0} and cover.switch_count == 2  # G covers no row without a grid


def test_a_group_nobody_can_serve_in_normal_operation_has_no_base():
    rows, columns, passes = table({"G": "1100", "J": "0001"})
    groups = [("with", frozenset({"r0", "r1"}), frozenset({"G"})), ("without", frozenset({"r2", "r3"}), frozenset({"J"}))]
    cover = minimum_cover(rows, columns, passes, normal_rows=frozenset({"r0", "r2"}), groups=groups)
    assert dict(cover.bases) == {"with": "G", "without": None} and set(cover.columns) == {"G", "J"}
