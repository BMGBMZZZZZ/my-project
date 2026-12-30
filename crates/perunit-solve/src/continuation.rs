//! Reaching a solution by raising the load: a continuation in the load level.
//!
//! All scheduled injections are scaled by a level between 0 and 1. At level
//! 0 nothing is injected and the network is easy to solve: it is linear, but
//! for the angles of the buses that hold a voltage magnitude. Each solution is
//! the start of the next level. Where a direct solve fails for want of a
//! good start this arrives; where the network has no solution at full load
//! it tells how far it has one.

use perunit_numeric::{BusType, Complex64, CscMatrix, PfProblem};

use crate::fault::ComplexLu;
use crate::linear::SparseLu;
use crate::newton::{NewtonError, NewtonOptions, NewtonSolver};

/// How far a continuation got.
#[derive(Debug, Clone, PartialEq)]
pub struct Continuation {
    /// The highest level, between 0 and 1, at which the power flow was
    /// solved; NaN if it was not solved even without injections. It is the
    /// level the iteration reached with the steps it was allowed: with few
    /// iterations per level it is lower than the network's limit.
    pub level: f64,
    /// The voltages at that level, per unit.
    pub voltages: Vec<Complex64>,
    /// Number of power flows solved or tried.
    pub solves: usize,
    /// Newton steps of all of them together.
    pub iterations: usize,
    /// Infinity norm of the mismatch at `voltages`, at that level, per unit.
    pub mismatch_pu: f64,
}

impl Continuation {
    /// Whether the problem itself was solved.
    pub fn reached(&self) -> bool {
        self.level >= 1.0
    }
}

/// The problem with its scheduled injections at `level`.
fn at_level(problem: &PfProblem, level: f64, start: &[Complex64]) -> PfProblem {
    let mut scaled = problem.clone();
    for s in &mut scaled.s_sched {
        *s *= level;
    }
    for s in &mut scaled.i_sched {
        *s *= level;
    }
    scaled.v_start.copy_from_slice(start);
    scaled
}

/// A network without injections, in which the buses that hold a voltage
/// magnitude have the voltages of the start: a linear one.
pub(crate) struct Unloaded<L> {
    lu: ComplexLu<L>,
    /// The voltages that are held, and zero elsewhere.
    held: Vec<Complex64>,
}

impl<L: SparseLu> Unloaded<L> {
    /// `None` if there is no such network, its matrix being singular.
    pub(crate) fn new(problem: &PfProblem) -> Option<Self> {
        let (ybus, n) = (&problem.ybus, problem.n_bus());
        let holds = |row: usize| problem.bus_types[row] != BusType::Pq;
        let mut entries = Vec::with_capacity(ybus.nnz());
        for column in 0..n {
            for p in ybus.col_range(column) {
                let row = ybus.row_idx()[p];
                if !holds(row) {
                    entries.push((row, column, ybus.values()[p]));
                }
            }
            if holds(column) {
                entries.push((column, column, Complex64::ONE));
            }
        }
        let start = problem.v_start.iter().enumerate();
        Some(Self {
            lu: ComplexLu::new(&CscMatrix::from_triplets(n, n, &entries)).ok()?,
            held: start
                .map(|(row, &v)| if holds(row) { v } else { Complex64::ZERO })
                .collect(),
        })
    }

    /// The voltages, `None` if one of them cannot be the start of an iteration.
    pub(crate) fn voltages(&mut self) -> Option<Vec<Complex64>> {
        let mut v = self.held.clone();
        self.lu.solve_in_place(&mut v).ok()?;
        PfProblem::first_invalid_voltage(&v).is_none().then_some(v)
    }

    /// What a current into every row changes of the voltage at `row`, which
    /// is not one that is held, as far as the matrix is symmetric: a phase
    /// shifter turns some of these and leaves their magnitudes.
    pub(crate) fn impedances(&mut self, row: usize) -> Option<Vec<Complex64>> {
        let mut z = vec![Complex64::ZERO; self.held.len()];
        z[row] = Complex64::ONE;
        self.lu.solve_in_place(&mut z).ok()?;
        Some(z)
    }
}

/// Solves `problem` by raising its scheduled injections from nothing to
/// their full value, each level starting from the solution of the one
/// before.
///
/// If the network without injections is not solved from the start of the
/// problem, it is from the voltages of a linear network.
///
/// The step in the level starts at a quarter, is halved after a level that
/// could not be solved and doubled after one that could; below `1/1024` the
/// continuation stops and returns the highest level it solved. Every level
/// is solved with the damped Newton iteration and `options`.
///
/// # Errors
///
/// A problem that is not well formed, or a failure of the linear solver at
/// level 0. Failures at higher levels are not errors: they end the
/// continuation.
pub fn solve_by_continuation<L: SparseLu>(
    problem: &PfProblem,
    options: &NewtonOptions,
) -> Result<Continuation, NewtonError> {
    let mut solver: NewtonSolver<L> = NewtonSolver::new(problem)?;
    let mut first = at_level(problem, 0.0, &problem.v_start);
    let mut report = solver.solve_damped(&first, options)?;
    let (mut solves, mut iterations) = (1, report.iterations);
    if !report.converged
        && let Some(start) = Unloaded::<L>::new(&first).and_then(|mut unloaded| unloaded.voltages())
    {
        first.v_start = start;
        report = solver.solve_damped(&first, options)?;
        solves += 1;
        iterations += report.iterations;
    }
    let mut out = Continuation {
        level: 0.0,
        voltages: solver.voltages().to_vec(),
        solves,
        iterations,
        mismatch_pu: report.mismatch_pu,
    };
    if !report.converged {
        // not even without injections: the start is as good as any
        out.voltages.copy_from_slice(&problem.v_start);
        out.level = f64::NAN;
        return Ok(out);
    }
    let mut step = 0.25;
    while out.level < 1.0 && step >= 1.0 / 1024.0 {
        let level = (out.level + step).min(1.0);
        let trial = at_level(problem, level, &out.voltages);
        out.solves += 1;
        match solver.solve_damped(&trial, options) {
            Ok(report) => {
                out.iterations += report.iterations;
                if report.converged {
                    out.level = level;
                    out.voltages.copy_from_slice(solver.voltages());
                    out.mismatch_pu = report.mismatch_pu;
                    step = (2.0 * step).min(1.0);
                } else {
                    step *= 0.5;
                }
            }
            Err(NewtonError::Linear { .. } | NewtonError::Diverged { .. }) => step *= 0.5,
            Err(other) => return Err(other),
        }
    }
    Ok(out)
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
mod tests {
    use super::*;
    use crate::linear::DefaultLu;
    use perunit_numeric::{BusType, CscMatrix};

    /// A reference bus feeding a load over a reactance of 0.1 p.u.: it can
    /// carry a real power of 5 p.u. at most (at unity power factor).
    fn feeder(load: f64) -> PfProblem {
        let ys = Complex64::new(0.0, -10.0);
        PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(
                2,
                2,
                &[(0, 0, ys), (1, 0, -ys), (0, 1, -ys), (1, 1, ys)],
            ),
            bus_types: vec![BusType::Ref, BusType::Pq],
            s_sched: vec![Complex64::ZERO, Complex64::new(-load, 0.0)],
            v_start: vec![Complex64::ONE; 2],
            i_sched: Vec::new(),
        }
    }

    #[test]
    fn a_voltage_the_other_way_round_is_found_without_injections() {
        // Beyond its resonance the open end of a line has the voltage the
        // other way round: 0.1 p.u. in series and 30 p.u. to earth leave
        // -10 / (30 - 10) of the source's. From 1 p.u. Newton's method ends at
        // no voltage there, where no power is missing either.
        let ys = Complex64::new(0.0, -10.0);
        let shunt = Complex64::new(0.0, 30.0);
        let entries = [(0, 0, ys), (1, 0, -ys), (0, 1, -ys), (1, 1, ys + shunt)];
        let mut problem = feeder(0.0);
        problem.ybus = CscMatrix::from_triplets(2, 2, &entries);
        let options = NewtonOptions::default();
        let mut solver: NewtonSolver<DefaultLu> = NewtonSolver::new(&problem).unwrap();
        assert!(!solver.solve_damped(&problem, &options).unwrap().converged);
        let reached = solve_by_continuation::<DefaultLu>(&problem, &options).unwrap();
        assert!(reached.reached(), "{reached:?}");
        assert!((reached.voltages[1] + 0.5).norm() < 1e-9, "{reached:?}");
        assert_eq!(reached.solves, 5); // twice without injections, then at 0.25, 0.75 and 1
    }

    #[test]
    fn a_problem_with_a_solution_is_reached() {
        let options = NewtonOptions::default();
        let reached = solve_by_continuation::<DefaultLu>(&feeder(3.0), &options).unwrap();
        assert!(reached.reached() && reached.mismatch_pu < 1e-8);
        let mut solver: NewtonSolver<DefaultLu> = NewtonSolver::new(&feeder(3.0)).unwrap();
        assert!(solver.solve(&feeder(3.0), &options).unwrap().converged);
        for (a, b) in reached.voltages.iter().zip(solver.voltages()) {
            assert!((a - b).norm() < 1e-7);
        }
    }

    #[test]
    fn beyond_what_the_network_can_carry_it_says_how_far_it_got() {
        // twice the largest load the line can carry
        let reached =
            solve_by_continuation::<DefaultLu>(&feeder(10.0), &NewtonOptions::default()).unwrap();
        assert!(!reached.reached());
        assert!(
            (reached.level - 0.5).abs() < 0.01,
            "level {}",
            reached.level
        );
        // the voltages are a solution at that level
        assert!(reached.mismatch_pu < 1e-8);
    }

    #[test]
    fn the_damped_iteration_takes_the_same_steps_where_the_plain_one_converges() {
        let problem = feeder(3.0);
        let options = NewtonOptions::default();
        let mut plain: NewtonSolver<DefaultLu> = NewtonSolver::new(&problem).unwrap();
        let mut damped: NewtonSolver<DefaultLu> = NewtonSolver::new(&problem).unwrap();
        let a = plain.solve(&problem, &options).unwrap();
        let b = damped.solve_damped(&problem, &options).unwrap();
        assert_eq!(a, b);
        assert_eq!(plain.voltages(), damped.voltages());

        // without a solution it stops instead of wandering
        let problem = feeder(10.0);
        let report = damped
            .solve_damped(
                &problem,
                &NewtonOptions {
                    max_iterations: 200,
                    ..options
                },
            )
            .unwrap();
        assert!(!report.converged && report.iterations < 200);
        // a step that was taken back is not counted: the voltages are those
        // after `iterations` steps, one mismatch in the history for each
        assert_eq!(damped.mismatch_history().len(), report.iterations + 2);
        let history = damped.mismatch_history();
        assert_eq!(history[history.len() - 1], history[history.len() - 2]);
    }
}
