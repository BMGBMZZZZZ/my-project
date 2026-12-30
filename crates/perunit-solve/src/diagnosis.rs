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

use crate::continuation::{Unloaded, solve_by_continuation};
use crate::linear::SparseLu;
use crate::newton::{NewtonError, NewtonOptions, NewtonSolver};

/// The steps the iteration with step control is given, unless the options
/// allow more.
const STEPS: usize = 40;

/// The iterations a continuation is given at every level.
pub const ITERATIONS: usize = 10;

/// A bus and the mismatch there.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Miss {
    /// Position of the bus.
    pub bus: usize,
    /// The larger of its active and reactive mismatch, per unit, as in
    /// [`NewtonReport::mismatch_pu`](crate::newton::NewtonReport::mismatch_pu).
    pub mismatch_pu: f64,
}

/// What other ways of solving a problem make of it.
#[derive(Debug, Clone, PartialEq)]
pub struct Diagnosis {
    /// How many steps an iteration with step control took to a solution;
    /// `None` if it found none.
    pub solved_in: Option<usize>,
    /// Whether a continuation in the load level arrives where step control
    /// does not.
    pub by_continuation: bool,
    /// The voltages of the solution that either found, or those where step
    /// control stopped, per unit.
    pub voltages: Vec<Complex64>,
    /// The bus with the largest mismatch where step control stopped.
    pub stuck_at: Option<Miss>,
    /// The bus with the largest mismatch at the start.
    pub at_start: Option<Miss>,
    /// Whether the voltage at [`stuck_at`](Self::stuck_at) went to nothing,
    /// and loads of a constant current can take all of it: what these draw,
    /// times the impedances that a current at this bus and at theirs has in
    /// common, is as much as the voltage without them. For a load alone that
    /// is the current of a short circuit in its place. If there is less at
    /// every bus with such loads there is a solution, their injections being
    /// all there are.
    pub out_of_reach: bool,
}

/// Looks for the place where `problem`, which was not solved, does not fit:
/// from its start, with step control, to `options.tolerance_pu`. Where that
/// finds no solution a continuation in the load level is tried, with
/// [`ITERATIONS`] a level, unless it `was_continued` to begin with.
///
/// `None` if the problem cannot be started on at all.
pub fn diagnose<L: SparseLu>(
    problem: &PfProblem,
    options: &NewtonOptions,
    was_continued: bool,
) -> Option<Diagnosis> {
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
    let mut out = Diagnosis {
        solved_in,
        by_continuation: false,
        voltages: solver.voltages().to_vec(),
        stuck_at,
        at_start,
        out_of_reach: false,
    };
    if solved_in.is_some() {
        return Some(out);
    }
    // What a constant current takes goes down with the voltage, to nothing if
    // the network cannot bring it.
    if let Some(Miss { bus, .. }) = stuck_at
        && out.voltages[bus].norm() < 1e-6
    {
        out.out_of_reach = take_all::<L>(problem, bus).unwrap_or(false);
    }
    let levels = NewtonOptions {
        max_iterations: ITERATIONS,
        ..*options
    };
    if !was_continued
        && let Ok(found) = solve_by_continuation::<L>(problem, &levels)
        && found.reached()
    {
        out.by_continuation = true;
        out.voltages = found.voltages;
    }
    Some(out)
}

/// Whether the loads of a constant current can take all of the voltage at a
/// bus: see [`Diagnosis::out_of_reach`].
fn take_all<L: SparseLu>(problem: &PfProblem, bus: usize) -> Option<bool> {
    if *problem.i_sched.get(bus)? == Complex64::ZERO {
        return None;
    }
    let mut unloaded = Unloaded::<L>::new(problem)?;
    let without = unloaded.voltages()?[bus].norm();
    let each = unloaded.impedances(bus)?.into_iter().zip(&problem.i_sched);
    Some(each.map(|(z, i)| z.norm() * i.norm()).sum::<f64>() >= without)
}

fn largest<L: SparseLu>(solver: &NewtonSolver<L>) -> Option<Miss> {
    (0..solver.voltages().len())
        .filter(|&bus| solver.angle_unknown(bus).is_some())
        .map(|bus| Miss {
            bus,
            mismatch_pu: solver.missing(bus),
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
            let found = diagnose::<DefaultLu>(&chain(&z, &loads), &NewtonOptions::default(), false);
            let found = found.unwrap();
            assert_eq!(found.solved_in, None);
            assert_eq!(found.stuck_at.unwrap().bus, wrong + 1);
        }
    }

    #[test]
    fn what_step_control_solves_is_solved() {
        let z = [Complex64::new(0.01, 0.03); 6];
        let found = diagnose::<DefaultLu>(&chain(&z, &[0.05; 6]), &NewtonOptions::default(), false);
        let found = found.unwrap();
        assert!(found.solved_in.is_some_and(|steps| steps < 6));
        assert!(found.stuck_at.unwrap().mismatch_pu < 1e-8);
        // nothing flows at the start, so the mismatch there is the load
        assert!((found.at_start.unwrap().mismatch_pu - 0.05).abs() < 1e-12);
    }

    #[test]
    fn loads_of_a_constant_current_can_take_more_than_there_is() {
        // Lines of 0.25: a short circuit at the end of `n` of them draws
        // `4 / n`, and every load takes its current of all before it.
        let taken = |loads: &[f64]| {
            let mut problem = chain(&vec![Complex64::new(0.25, 0.0); loads.len()], loads);
            problem.i_sched = std::mem::take(&mut problem.s_sched);
            problem.s_sched = vec![Complex64::ZERO; loads.len() + 1];
            let found = diagnose::<DefaultLu>(&problem, &NewtonOptions::default(), false).unwrap();
            (found.solved_in.is_some(), found.out_of_reach)
        };
        for (loads, enough) in [
            (vec![3.9], true),
            (vec![4.1], false),
            (vec![0.0, 1.9], true),
            (vec![0.0, 2.1], false),
            (vec![1.5, 1.2], true),
            // each of the two alone would be served
            (vec![1.5, 1.5], false),
        ] {
            assert_eq!(taken(&loads), (enough, !enough), "{loads:?}");
        }
    }

    #[test]
    fn a_continuation_finds_what_step_control_does_not() {
        // 400 km of cable at 20 kV on 1 MVA, and 2 kW of a constant current
        let (z, half) = (Complex64::new(0.125, 0.11), Complex64::new(0.0, 7.539_822));
        let mut problem = chain(&[z], &[0.0]);
        let own = z.inv() + half;
        let entries = [(0, 0, own), (1, 1, own), (0, 1, -z.inv()), (1, 0, -z.inv())];
        problem.ybus = CscMatrix::from_triplets(2, 2, &entries);
        problem.i_sched = vec![Complex64::ZERO, Complex64::new(-0.002, -0.0004)];
        let options = NewtonOptions::default();
        let found = diagnose::<DefaultLu>(&problem, &options, false).unwrap();
        assert_eq!((found.solved_in, found.out_of_reach), (None, false));
        assert!(found.by_continuation);
        assert!((found.voltages[1].norm() - 1.0438).abs() < 1e-4);
        assert_eq!(found.stuck_at.unwrap().bus, 1);
        // which is not tried again where it has been
        let found = diagnose::<DefaultLu>(&problem, &options, true).unwrap();
        assert!(!found.by_continuation && found.voltages[1].norm() < 1e-6);
    }

    #[test]
    fn a_problem_that_cannot_be_started_on_has_no_diagnosis() {
        let mut problem = chain(&[Complex64::new(0.01, 0.03)], &[0.5]);
        problem.v_start[1] = Complex64::new(f64::NAN, 0.0);
        assert_eq!(
            diagnose::<DefaultLu>(&problem, &NewtonOptions::default(), false),
            None
        );
    }
}
