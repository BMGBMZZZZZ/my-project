//! Where to look when a power flow is not solved.
//!
//! The bus with the largest mismatch at the voltages Newton's method stops
//! at is a poor guide: the iterates of a run that does not converge wander.
//! Two other places say more. One is the bus with the largest mismatch where
//! an iteration with step control gets no further; that is where a load
//! entered a thousand times too large shows, or a setpoint in kV where a
//! per-unit value belongs. The other is the bus with the largest mismatch at
//! the start; that is where a line a thousand times too long shows, or a
//! transformer connected the wrong way round, which the start does not know
//! about. `python/tests/test_failures.py` counts how often either is a bus
//! of the element with the error.

use perunit_numeric::{Complex64, PfProblem};

use crate::linear::SparseLu;
use crate::newton::{NewtonError, NewtonOptions, NewtonSolver};
use crate::round_off::RoundOff;

/// The steps the iteration with step control is given, unless the options
/// allow more.
const STEPS: usize = 40;

/// A bus and the mismatch there.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Miss {
    /// Position of the bus.
    pub bus: usize,
    /// The larger of its active and reactive mismatch, per unit.
    pub mismatch_pu: f64,
}

/// What an iteration with step control makes of a problem.
#[derive(Debug, Clone, PartialEq)]
pub struct Diagnosis {
    /// How many steps it took to a solution; `None` if it found none.
    pub solved_in: Option<usize>,
    /// The voltages where it stopped, per unit.
    pub voltages: Vec<Complex64>,
    /// The bus with the largest mismatch where it stopped.
    pub stuck_at: Option<Miss>,
    /// The bus with the largest mismatch at the start.
    pub at_start: Option<Miss>,
    /// Whether rounding explains the largest mismatch where it stopped,
    /// though it is more than passes for a solution
    /// ([`round_off`](crate::round_off)): an impedance at that bus is as
    /// good as zero.
    pub rounding: bool,
}

/// Looks for the place where `problem`, which was not solved, does not fit:
/// from its start, with step control, to `options.tolerance_pu`.
///
/// `None` if the problem cannot be started on at all.
pub fn diagnose<L: SparseLu>(problem: &PfProblem, options: &NewtonOptions) -> Option<Diagnosis> {
    let mut solver: NewtonSolver<L> = NewtonSolver::new(problem).ok()?;
    let none = NewtonOptions {
        max_iterations: 0,
        ..*options
    };
    solver.solve(problem, &none).ok()?;
    let at_start = largest(&solver);
    let steps = NewtonOptions {
        max_iterations: options.max_iterations.max(STEPS),
        ..*options
    };
    let solved_in = match solver.solve_damped(problem, &steps) {
        Ok(report) => report.converged.then_some(report.iterations),
        Err(NewtonError::Linear { .. }) => None,
        Err(_) => return None,
    };
    let stuck_at = largest(&solver);
    let rounding = solved_in.is_none()
        && stuck_at.is_some_and(|miss| {
            let left = |bus: usize| {
                if bus == miss.bus {
                    miss.mismatch_pu
                } else {
                    0.0
                }
            };
            RoundOff::new(&problem.ybus).explains(problem, solver.voltages(), left, f64::INFINITY)
        });
    Some(Diagnosis {
        solved_in,
        voltages: solver.voltages().to_vec(),
        stuck_at,
        at_start,
        rounding,
    })
}

/// The mismatch at a bus at the solver's voltages.
fn miss_at<L: SparseLu>(solver: &NewtonSolver<L>, bus: usize) -> f64 {
    let at = |unknown: Option<usize>| unknown.map_or(0.0, |k| solver.mismatch()[k].abs());
    at(solver.angle_unknown(bus)).max(at(solver.magnitude_unknown(bus)))
}

fn largest<L: SparseLu>(solver: &NewtonSolver<L>) -> Option<Miss> {
    (0..solver.voltages().len())
        .filter(|&bus| solver.angle_unknown(bus).is_some())
        .map(|bus| Miss {
            bus,
            mismatch_pu: miss_at(solver, bus),
        })
        .max_by(|a, b| a.mismatch_pu.total_cmp(&b.mismatch_pu))
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
mod tests {
    use super::*;
    use crate::linear::DefaultLu;
    use perunit_numeric::{BusType, Complex64, CscMatrix};

    /// A reference bus and `loads.len()` buses behind it in a row, with a
    /// line of `z[k]` before the load `loads[k]`.
    fn chain(z: &[Complex64], loads: &[f64]) -> PfProblem {
        let n = loads.len() + 1;
        let mut entries = Vec::new();
        for (k, z) in z.iter().enumerate() {
            let y = z.inv();
            entries.extend([(k, k, y), (k + 1, k + 1, y), (k, k + 1, -y), (k + 1, k, -y)]);
        }
        let mut bus_types = vec![BusType::Pq; n];
        bus_types[0] = BusType::Ref;
        let loads = loads.iter().map(|&load| Complex64::new(-load, 0.0));
        PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(n, n, &entries),
            bus_types,
            s_sched: std::iter::once(Complex64::ZERO).chain(loads).collect(),
            v_start: vec![Complex64::ONE; n],
            i_sched: Vec::new(),
        }
    }

    #[test]
    fn a_load_a_thousand_times_too_large_is_found() {
        let z = [Complex64::new(0.01, 0.03); 6];
        for wrong in 0..6 {
            let mut loads = [0.05; 6];
            loads[wrong] *= 1000.0;
            let found = diagnose::<DefaultLu>(&chain(&z, &loads), &NewtonOptions::default());
            let found = found.unwrap();
            assert_eq!((found.solved_in, found.rounding), (None, false));
            assert_eq!(found.stuck_at.unwrap().bus, wrong + 1);
        }
    }

    #[test]
    fn what_step_control_solves_is_solved() {
        let z = [Complex64::new(0.01, 0.03); 6];
        let found = diagnose::<DefaultLu>(&chain(&z, &[0.05; 6]), &NewtonOptions::default());
        let found = found.unwrap();
        assert!(found.solved_in.is_some_and(|steps| steps < 6));
        assert!(found.stuck_at.unwrap().mismatch_pu < 1e-8);
        // nothing flows at the start, so the mismatch there is the load
        assert!((found.at_start.unwrap().mismatch_pu - 0.05).abs() < 1e-12);
    }

    #[test]
    fn rounding_is_told_from_a_problem_without_a_solution() {
        // 1e-13 p.u. between two buses: rounding leaves a kilowatt
        let line = Complex64::new(0.01, 0.03);
        let z = [line, Complex64::new(0.6e-13, 0.8e-13), line];
        let found = diagnose::<DefaultLu>(&chain(&z, &[0.5, 0.5, 0.5]), &NewtonOptions::default());
        let found = found.unwrap();
        assert!(found.solved_in.is_none() && found.rounding, "{found:?}");
        assert!([1, 2].contains(&found.stuck_at.unwrap().bus));
        let found = diagnose::<DefaultLu>(&chain(&[line], &[50.0]), &NewtonOptions::default());
        assert!(!found.unwrap().rounding);
    }

    #[test]
    fn a_problem_that_cannot_be_started_on_has_no_diagnosis() {
        let mut problem = chain(&[Complex64::new(0.01, 0.03)], &[0.5]);
        problem.v_start[1] = Complex64::new(f64::NAN, 0.0);
        assert_eq!(
            diagnose::<DefaultLu>(&problem, &NewtonOptions::default()),
            None
        );
    }
}
