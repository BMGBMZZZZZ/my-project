//! Compile-level conformance (ADR-0003): what perunit compiles from a
//! pandapower network file against what pandapower handed to its own Newton
//! kernel for the same network, entry by entry.

#![cfg(any(feature = "faer", feature = "klu"))]

use perunit::compile::{CompileOptions, Compiled, Decoupling, compile_with};
use perunit::io::pandapower::read_file;
use perunit::numeric::{BusType, Complex64, CscMatrix};
use perunit::solve::dc::solve_dc;
use perunit::solve::decoupled::solve_decoupled;
use perunit::solve::linear::DefaultLu;
use perunit::solve::newton::{NewtonOptions, NewtonSolver};
use perunit_testkit::{ReferenceCase, VoltageDeviation, load_case, reference_dir};

/// The reference cases whose rows correspond to pandapower's one to one.
/// `example_multivoltage` is not among them: perunit and pandapower order the
/// rows that are not buses (star points of three-winding transformers,
/// voltage sources of extended wards) differently. It is compared end to end
/// (`results_conformance.rs`).
const CASES: [&str; 7] = [
    "case9",
    "case14",
    "case30",
    "case118",
    "case300",
    "case1354pegase",
    "mv_oberrhein",
];

/// The stopping rule the reference was generated with (`validation/generate_reference.py`).
const OPTIONS: NewtonOptions = NewtonOptions {
    tolerance_pu: 1e-10,
    max_iterations: 30,
};

/// Entries may differ by this much, relative to the larger of the two and to 1.
const TOLERANCE: f64 = 1e-10;

fn compiled(case: &str) -> (Compiled, ReferenceCase) {
    let (net, report) = read_file(reference_dir().join(case).join("net.json"))
        .unwrap_or_else(|error| panic!("{case}: {error}"));
    report
        .check_supported()
        .unwrap_or_else(|error| panic!("{case}: {error}"));
    (
        compile_with(&net, &CompileOptions::pandapower())
            .unwrap_or_else(|error| panic!("{case}: {error}")),
        load_case(case),
    )
}

fn close(a: Complex64, b: Complex64) -> bool {
    (a - b).norm() <= TOLERANCE * a.norm().max(b.norm()).max(1.0)
}

/// The largest difference between two matrices over the union of their patterns.
fn assert_same_matrix(ours: &CscMatrix<Complex64>, theirs: &CscMatrix<Complex64>, case: &str) {
    assert_eq!(
        (ours.nrows(), ours.ncols()),
        (theirs.nrows(), theirs.ncols()),
        "{case}: shape of Ybus"
    );
    let mut compared = 0;
    for col in 0..ours.ncols() {
        let mut rows: Vec<usize> = ours.row_idx()[ours.col_range(col)].to_vec();
        rows.extend_from_slice(&theirs.row_idx()[theirs.col_range(col)]);
        rows.sort_unstable();
        rows.dedup();
        for row in rows {
            let a = ours
                .position(row, col)
                .map_or(Complex64::ZERO, |p| ours.values()[p]);
            let b = theirs
                .position(row, col)
                .map_or(Complex64::ZERO, |p| theirs.values()[p]);
            assert!(
                close(a, b),
                "{case}: Ybus[{row}, {col}] is {a}, pandapower has {b}"
            );
            compared += 1;
        }
    }
    assert!(
        compared >= theirs.nnz(),
        "{case}: compared {compared} entries of {}",
        theirs.nnz()
    );
}

#[test]
fn rows_bus_types_and_injections_are_pandapowers() {
    for case in CASES {
        let (ours, reference) = compiled(case);
        let theirs = &reference.problem;
        assert_eq!(ours.problem.base_mva, theirs.base_mva, "{case}");
        // One row per bus, in table order; then the open ends of branches
        // behind open switches, for which pandapower adds buses of its own.
        let buses = ours.problem.n_bus() - ours.provenance.internal_rows;
        assert_eq!(
            ours.provenance.bus_of_row[..buses],
            reference.bus_index,
            "{case}: one row per bus, in table order"
        );
        assert_eq!(ours.problem.n_bus(), theirs.n_bus(), "{case}: rows");
        assert_eq!(ours.problem.bus_types, theirs.bus_types, "{case}");
        for row in 0..theirs.n_bus() {
            // The entry of a reference bus is not used by the equations;
            // pandapower leaves the slack power of its DC start there.
            if theirs.bus_types[row] == BusType::Ref {
                continue;
            }
            let (a, b) = (ours.problem.s_sched[row], theirs.s_sched[row]);
            assert!(
                close(a, b),
                "{case}: Sbus[{row}] is {a}, pandapower has {b}"
            );
        }
    }
}

#[test]
fn the_admittance_matrix_is_pandapowers() {
    for case in CASES {
        let (ours, reference) = compiled(case);
        assert_same_matrix(&ours.problem.ybus, &reference.problem.ybus, case);
    }
}

#[test]
fn the_dc_start_is_pandapowers() {
    for case in CASES {
        let (mut ours, reference) = compiled(case);
        let angles = solve_dc::<DefaultLu>(&ours.dc_problem().unwrap())
            .unwrap_or_else(|error| panic!("{case}: {error}"));
        ours.set_start_angles(&angles);
        for row in 0..reference.problem.n_bus() {
            let (a, b) = (ours.problem.v_start[row], reference.problem.v_start[row]);
            assert!(close(a, b), "{case}: V0[{row}] is {a}, pandapower has {b}");
        }
    }
}

#[test]
fn the_power_flow_on_what_was_compiled_gives_pandapowers_voltages() {
    for case in CASES {
        let (mut ours, reference) = compiled(case);
        let angles = solve_dc::<DefaultLu>(&ours.dc_problem().unwrap()).unwrap();
        ours.set_start_angles(&angles);
        let mut solver: NewtonSolver =
            NewtonSolver::new(&ours.problem).unwrap_or_else(|error| panic!("{case}: {error}"));
        let report = solver
            .solve(&ours.problem, &OPTIONS)
            .unwrap_or_else(|error| panic!("{case}: {error}"));
        assert!(report.converged, "{case}");
        assert_eq!(
            report.iterations, reference.iterations,
            "{case}: Newton steps"
        );
        VoltageDeviation::between(solver.voltages(), &reference.v_ref)
            .assert_within_tolerance(case);
    }
}

#[test]
fn every_branch_and_every_row_leads_back_to_its_elements() {
    let (ours, _) = compiled("case118");
    // 173 lines and 13 transformers, each between the rows of its buses.
    assert_eq!(ours.branches.len(), 186);
    let first_trafo = ours
        .branches
        .iter()
        .find(|b| b.element.to_string() == "trafo[0]")
        .unwrap();
    assert_eq!(
        (
            ours.provenance.bus_of_row[first_trafo.from],
            ours.provenance.bus_of_row[first_trafo.to]
        ),
        (7, 4)
    );
    assert_eq!(ours.provenance.row_of_bus(68), Some(68));
    let at_reference: Vec<String> = ours.provenance.at_row[68]
        .iter()
        .map(ToString::to_string)
        .collect();
    assert!(
        at_reference.contains(&"ext_grid[0]".to_owned()),
        "{at_reference:?}"
    );
    assert!(ours.provenance.dropped.is_empty());
}

#[test]
fn the_fast_decoupled_power_flow_reaches_the_same_voltages() {
    // more iterations than Newton steps, and a linear rate: the tolerance is
    // reached, and the voltages agree to a little less than with Newton
    let options = NewtonOptions {
        tolerance_pu: 1e-10,
        max_iterations: 200,
    };
    for case in CASES {
        for variant in [Decoupling::Xb, Decoupling::Bx] {
            let (mut ours, reference) = compiled(case);
            let angles = solve_dc::<DefaultLu>(&ours.dc_problem().unwrap()).unwrap();
            ours.set_start_angles(&angles);
            let matrices = ours.decoupled_matrices(variant).unwrap();
            let solved = solve_decoupled::<DefaultLu>(&ours.problem, &matrices, &options)
                .unwrap_or_else(|error| panic!("{case} {variant:?}: {error}"));
            eprintln!(
                "{case} {variant:?}: {} iterations, mismatch {:.1e}",
                solved.report.iterations, solved.report.mismatch_pu
            );
            assert!(solved.report.converged, "{case} {variant:?}");
            VoltageDeviation::between(&solved.voltages, &reference.v_ref)
                .assert_within_tolerance(case);
        }
    }
}
