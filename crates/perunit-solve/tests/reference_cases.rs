//! Solver-level conformance against pandapower.
//!
//! Every reference case holds the numeric problem pandapower handed to its own
//! Newton kernel, the start vector it used and the voltages it got back. Here
//! our kernel solves the same problem from the same start with the same
//! stopping rule; the voltages have to agree.
#![cfg(any(feature = "faer", feature = "klu"))]

use perunit_solve::linear::SparseLu;
use perunit_solve::newton::{NewtonOptions, NewtonSolver};
use perunit_testkit::{VoltageDeviation, load_all};

/// The stopping rule the reference was generated with
/// (`validation/generate_reference.py`).
const OPTIONS: NewtonOptions = NewtonOptions {
    tolerance_pu: 1e-10,
    max_iterations: 30,
};

fn agrees_with_pandapower<L: SparseLu>() {
    let cases = load_all();
    assert!(!cases.is_empty());
    for case in cases {
        let context = format!("{} [{}]", case.name, L::NAME);
        let mut solver =
            NewtonSolver::<L>::new(&case.problem).unwrap_or_else(|err| panic!("{context}: {err}"));
        let report = solver
            .solve(&case.problem, &OPTIONS)
            .unwrap_or_else(|err| panic!("{context}: {err}"));
        assert!(report.converged, "{context}: not converged: {report:?}");

        let deviation = VoltageDeviation::between(solver.voltages(), &case.v_ref);
        deviation.assert_within_tolerance(&context);
        // Both sides solved the same numbers, so the agreement should be far
        // better than the public thresholds. A regression that eats this
        // margin deserves a look even while the thresholds still hold.
        assert!(
            deviation.vm_pu < 1e-8 && deviation.va_degree < 1e-6,
            "{context}: within tolerance but unexpectedly far from pandapower: {deviation:?}"
        );
        // Same start, same rule, so the step count agrees unless the mismatch
        // lands right at the tolerance, where round-off decides and one step
        // more or less is possible. This holds for the committed cases, whose
        // round-off floor is well below the tolerance; a case whose floor
        // reaches it would need a looser comparison.
        assert!(
            report.iterations.abs_diff(case.iterations) <= 1,
            "{context}: {} Newton steps, pandapower took {}",
            report.iterations,
            case.iterations
        );
    }
}

#[cfg(feature = "faer")]
#[test]
fn faer_backend_agrees_with_pandapower() {
    agrees_with_pandapower::<perunit_solve::linear::FaerLu>();
}

#[cfg(feature = "klu")]
#[test]
fn klu_backend_agrees_with_pandapower() {
    agrees_with_pandapower::<perunit_solve::linear::KluLu>();
}

/// pandapower starts from a DC solution; a flat start is the harder test.
///
/// A flat start is only meaningful where the solution's angles are moderate.
/// mv_oberrhein and example_multivoltage have transformers with a 150 degree
/// vector-group shift, so the buses behind them sit about 150 degrees away
/// from the reference bus and a start at zero degrees is nowhere near the
/// solution:
/// plain Newton does not converge from there. That is expected, it is why the
/// start vector has to account for phase shifts (as pandapower's DC start
/// does), and it is asserted here so that a change in this behaviour shows.
#[cfg(any(feature = "faer", feature = "klu"))]
#[test]
fn flat_start_reaches_the_same_solution() {
    use perunit_numeric::BusType;
    use perunit_solve::linear::DefaultLu;

    let options = NewtonOptions {
        tolerance_pu: 1e-10,
        max_iterations: 30,
    };
    let (mut solved, mut across_a_phase_shift) = (Vec::new(), Vec::new());
    for case in load_all() {
        let reference = case
            .problem
            .bus_types
            .iter()
            .position(|&t| t == BusType::Ref)
            .unwrap();
        let widest_angle = case
            .v_ref
            .iter()
            .map(|v| (v / case.v_ref[reference]).arg().to_degrees().abs())
            .fold(0.0, f64::max);

        let problem = case.with_flat_start();
        let mut solver = NewtonSolver::<DefaultLu>::new(&problem).unwrap();
        let outcome = solver.solve(&problem, &options);
        if widest_angle > 90.0 {
            assert!(
                !matches!(outcome, Ok(report) if report.converged),
                "{}: converged from a flat start {widest_angle:.0} degrees away from the solution",
                case.name
            );
            across_a_phase_shift.push(case.name);
            continue;
        }
        let report = outcome.unwrap();
        assert!(
            report.converged,
            "{}: flat start did not converge: {report:?}",
            case.name
        );
        VoltageDeviation::between(solver.voltages(), &case.v_ref)
            .assert_within_tolerance(&format!("{} (flat start)", case.name));
        solved.push(case.name);
    }
    assert_eq!(
        solved,
        [
            "case9",
            "case14",
            "case30",
            "case118",
            "case300",
            "case1354pegase"
        ]
    );
    assert_eq!(
        across_a_phase_shift,
        ["mv_oberrhein", "example_multivoltage"]
    );
}
