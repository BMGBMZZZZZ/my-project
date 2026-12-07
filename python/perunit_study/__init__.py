"""perunit_study: the study layer on top of the perunit kernel.

Batch runs, automatic actions and pass/fail criteria for the TR4 topology
study (docs/study/FRAMEWORK.md). The layer reaches the kernel through the
three entries of :mod:`perunit_study.kernel` (build a network, solve a power
flow, compute short-circuit currents) and through nothing else.

Delivered so far: E1 (:mod:`perunit_study.e1`) and E2
(:mod:`perunit_study.e2`). What later stages add is declared, and refused,
in :mod:`perunit_study.interfaces`.
"""

from .matrix import Cell, Matrix, Verdict
from .state import State

__all__ = ["Cell", "Matrix", "State", "Verdict"]
