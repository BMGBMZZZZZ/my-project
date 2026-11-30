"""The Python kernel entry point against the pandapower reference data."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

import perunit

sp = pytest.importorskip("scipy.sparse")

REFERENCE = Path(__file__).resolve().parents[2] / "validation" / "reference"
CASES = json.loads((REFERENCE / "index.json").read_text())["cases"]

VM_TOLERANCE_PU = 1e-6
VA_TOLERANCE_DEGREE = 1e-4


def load(name: str) -> dict:
    kernel = json.loads((REFERENCE / name / "kernel.json").read_text())
    n = kernel["n_bus"]
    y = kernel["ybus"]
    cplx = lambda a: np.array(a["re"]) + 1j * np.array(a["im"])  # noqa: E731
    return {
        "ybus": sp.csc_matrix((cplx(y), y["indices"], y["indptr"]), shape=(n, n)),
        "sbus": cplx(kernel["sbus"]),
        "v0": cplx(kernel["v0"]),
        "v": cplx(kernel["v"]),
        "ref": kernel["ref"],
        "pv": kernel["pv"],
        "pq": kernel["pq"],
    }


def solve(case: dict, **options):
    return perunit.newton_pf(
        case["ybus"], case["sbus"], case["v0"], case["ref"], case["pv"], case["pq"], **options
    )


def test_version_is_exposed():
    assert isinstance(perunit.__version__, str) and perunit.__version__


@pytest.mark.parametrize("name", CASES)
def test_agrees_with_pandapower(name: str):
    case = load(name)
    result = solve(case, tolerance_pu=1e-10, max_iterations=30)
    assert result.converged
    assert result.mismatch_pu < 1e-10
    assert np.abs(np.abs(result.v) - np.abs(case["v"])).max() < VM_TOLERANCE_PU
    assert np.abs(np.degrees(np.angle(result.v / case["v"]))).max() < VA_TOLERANCE_DEGREE


def test_accepts_other_sparse_formats_and_unsorted_input():
    case = load("case14")
    expected = solve(case).v
    for convert in (sp.csr_matrix, sp.coo_matrix, sp.lil_matrix):
        got = perunit.newton_pf(
            convert(case["ybus"]), list(case["sbus"]), case["v0"], case["ref"], case["pv"], case["pq"]
        )
        assert got.converged
        np.testing.assert_allclose(got.v, expected, rtol=0, atol=1e-12)


def test_running_out_of_iterations_is_reported_not_raised():
    result = solve(load("case118"), tolerance_pu=1e-10, max_iterations=1)
    assert not result.converged
    assert result.iterations == 1
    assert result.mismatch_pu > 1e-10


def test_invalid_input_raises_value_error():
    case = load("case9")
    with pytest.raises(ValueError, match="more than once"):
        perunit.newton_pf(case["ybus"], case["sbus"], case["v0"], case["ref"], case["pv"], case["pq"] + [0])
    with pytest.raises(ValueError, match="none of ref/pv/pq"):
        perunit.newton_pf(case["ybus"], case["sbus"], case["v0"], case["ref"], case["pv"], case["pq"][:-1])
    with pytest.raises(ValueError, match="only 9 buses"):
        perunit.newton_pf(case["ybus"], case["sbus"], case["v0"], case["ref"], case["pv"] + [99], case["pq"])
    with pytest.raises(ValueError, match="no reference bus"):
        everything_pq = sorted(case["ref"] + case["pv"] + case["pq"])
        perunit.newton_pf(case["ybus"], case["sbus"], case["v0"], [], [], everything_pq)
    with pytest.raises(ValueError):
        perunit.newton_pf(case["ybus"][:, :-1], case["sbus"], case["v0"], case["ref"], case["pv"], case["pq"])
    with pytest.raises(TypeError):
        perunit.newton_pf(case["ybus"].toarray(), case["sbus"], case["v0"], case["ref"], case["pv"], case["pq"])


def test_island_without_reference_is_bad_input():
    # Bus 0 is the reference but nothing connects it to buses 1 and 2, which
    # form an island of their own: its angles are undetermined.
    y = -10j
    ybus = sp.csc_matrix(np.array([[1.0 + 0j, 0, 0], [0, y, -y], [0, -y, y]]))
    sbus = np.array([0, -0.1, 0.1], dtype=complex)
    with pytest.raises(ValueError, match="island of 2 buses without a reference bus"):
        perunit.newton_pf(ybus, sbus, np.ones(3), [0], [], [1, 2])
    # Even when the start vector happens to satisfy the island's equations.
    with pytest.raises(ValueError, match="without a reference bus"):
        perunit.newton_pf(ybus, np.zeros(3), np.ones(3), [0], [], [1, 2])


def test_singular_jacobian_raises_solver_error():
    # A lossless feeder started at |V| = 0.5 and zero angle has the Jacobian
    # diag(b |V|, b (2 |V| - 1)), which is exactly singular.
    y = -10j
    ybus = sp.csc_matrix(np.array([[y, -y], [-y, y]]))
    with pytest.raises(perunit.SolverError, match="singular"):
        perunit.newton_pf(ybus, np.array([0, -0.1]), np.array([1.0, 0.5]), [0], [], [1])


def test_iteration_limit_can_be_huge():
    result = solve(load("case14"), max_iterations=2**62)
    assert result.converged
