"""The generic rows x columns x judge structure (framework 8.4).

Steps 3 to 8 of the workflow share one shape: a set of rows, a set of
columns, a function that judges one (row, column) pair. Step 3-4 puts
scenarios in the rows and operating modes in the columns; later steps put
other things there. Nothing in this module knows what a row or a column is.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Generic, Hashable, Iterable, Mapping, Sequence, TypeVar

R = TypeVar("R")
C = TypeVar("C")


@dataclass(frozen=True)
class Verdict:
    """What one criterion says about one cell.

    ``margin`` is the distance to the limit in the criterion's own
    normalised unit, positive on the passing side; ``None`` where a
    criterion has no such number (a structural rule) or was not evaluated.
    """

    criterion: str
    passed: bool
    margin: float | None = None
    detail: str = ""
    evaluated: bool = True


@dataclass(frozen=True)
class Cell:
    """The outcome for one (row, column) pair."""

    passed: bool
    binding: str | None  # the criterion that decides a failing cell
    margin: float | None  # smallest margin of the numeric criteria
    verdicts: tuple[Verdict, ...] = ()
    record: Mapping[str, Any] = field(default_factory=dict)  # recorded, not judged

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(v.criterion for v in self.verdicts if v.evaluated and not v.passed)


def cell_from_verdicts(verdicts: Sequence[Verdict], structural_order: Sequence[str] = (), record: Mapping[str, Any] | None = None) -> Cell:
    """Combine verdicts into a cell.

    A cell passes if every evaluated criterion passes. The binding criterion
    of a failing cell is the first failed one of ``structural_order`` (rules
    without a margin, in the order given); if none of those failed, the
    failed criterion with the smallest margin.
    """
    failed = [v for v in verdicts if v.evaluated and not v.passed]
    margins = [v.margin for v in verdicts if v.evaluated and v.margin is not None]
    binding = None
    if failed:
        by_name = {v.criterion: v for v in failed}
        binding = next((name for name in structural_order if name in by_name), None)
        if binding is None:
            numeric = [v for v in failed if v.margin is not None]
            binding = min(numeric, key=lambda v: v.margin).criterion if numeric else failed[0].criterion
    return Cell(not failed, binding, min(margins) if margins else None, tuple(verdicts), dict(record or {}))


class Matrix(Generic[R, C]):
    """Rows, columns and a judge, all three replaceable.

    ``judge(row, column)`` returns a :class:`Cell`. ``applies(row, column)``
    says whether the pair is to be judged at all; a pair it rejects has no
    cell. ``key`` names a row or a column in the output.
    """

    def __init__(
        self,
        rows: Iterable[R],
        columns: Iterable[C],
        judge: Callable[[R, C], Cell],
        *,
        applies: Callable[[R, C], bool] = lambda row, column: True,
        key: Callable[[Any], Hashable] = lambda item: item,
    ) -> None:
        self.rows = list(rows)
        self.columns = list(columns)
        self.judge = judge
        self.applies = applies
        self.key = key
        self.cells: dict[tuple[Hashable, Hashable], Cell] = {}

    def pairs(self) -> list[tuple[R, C]]:
        return [(r, c) for r in self.rows for c in self.columns if self.applies(r, c)]

    def evaluate(self, progress: Callable[[int, int], None] | None = None) -> "Matrix[R, C]":
        pairs = self.pairs()
        for done, (row, column) in enumerate(pairs, 1):
            self.cells[self.key(row), self.key(column)] = self.judge(row, column)
            if progress is not None:
                progress(done, len(pairs))
        return self

    def cell(self, row: R, column: C) -> Cell | None:
        return self.cells.get((self.key(row), self.key(column)))

    def row_covered(self, row: R) -> bool:
        """Whether at least one column passes for this row."""
        return any((cell := self.cell(row, c)) is not None and cell.passed for c in self.columns)

    def counts(self) -> dict[str, int]:
        cells = list(self.cells.values())
        return {
            "rows": len(self.rows),
            "columns": len(self.columns),
            "cells": len(cells),
            "passed": sum(c.passed for c in cells),
            "rows_covered": sum(self.row_covered(r) for r in self.rows),
        }
