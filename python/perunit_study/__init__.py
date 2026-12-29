"""perunit_study: the study layer on top of the perunit kernel.

Batch runs, automatic actions and pass/fail criteria for the TR4 topology
study (docs/study/FRAMEWORK.md). The layer reaches the kernel through the
three entries of :mod:`perunit_study.kernel` (build a network, solve a power
flow, compute short-circuit currents) and through nothing else.

The stages and what each has delivered are listed in ``docs/study/README.md``;
what is agreed and not there is declared, and refused, in
:mod:`perunit_study.interfaces`.
"""

from .matrix import Cell, Matrix, Verdict
from .state import State

__all__ = ["Cell", "Matrix", "State", "Verdict"]
