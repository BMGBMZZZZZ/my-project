//! Reaching a solution by raising the load: a continuation in the load level.
//!
//! All scheduled injections are scaled by a level between 0 and 1. At level
//! 0 nothing is injected and the network is easy to solve: it is linear, but
//! for the angles of the buses that hold a voltage magnitude. Each solution is
//! the start of the next level. Where a direct solve fails for want of a
//! good start this arrives; where the network has no solution at full load
//! it tells how far it has one. And of two solutions it leads to the one that
//! the network comes to when all injections rise together. That is nearly
//! always the one with the smaller losses. In low-voltage networks that lose
//! most of their real power it need not be.

use perunit_numeric::{BusType, Complex64, CscMatrix, PfProblem};

use crate::beyond::Usual;
use crate::fault::ComplexLu;
use crate::linear::SparseLu;
use crate::newton::{NewtonError, NewtonOptions, NewtonSolver};

/// How far a continuation got.
#[derive(Debug, Clone, PartialEq)]
pub struct Continuation {
    /// The highest level, between 0 and 1, at which the power flow was
    /// solved; NaN if it was not solved at any to begin with. It is the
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
    /// Whether they are [beyond](crate::beyond) a limit that lies on the way
    /// there.
    pub is_beyond: bool,
}

impl Continuation {
    /// Whether the problem itself was solved.
    pub fn reached(&self) -> bool {
        self.level >= 1.0
    }
}

/// The problem with its scheduled injections at `level`.
pub(crate) fn at_level(problem: &PfProblem, level: f64, start: &[Complex64]) -> PfProblem {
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

/// The voltages of a network with nothing in it but its reference buses:
/// without injections, and without anything that holds a voltage elsewhere.
pub(crate) fn without_machines<L: SparseLu>(problem: &PfProblem) -> Option<Vec<Complex64>> {
    let mut passive = problem.clone();
    for bus_type in &mut passive.bus_types {
        if *bus_type == BusType::Pv {
            *bus_type = BusType::Pq;
        }
    }
    Unloaded::<L>::new(&passive)?.voltages()
}

/// The levels of one continuation.
struct Levels<'a, L: SparseLu> {
    problem: &'a PfProblem,
    options: &'a NewtonOptions,
    solver: NewtonSolver<L>,
    reached: Continuation,
    /// What the magnitudes that are held rise from, if they do so with the
    /// injections.
    rising_from: Option<Vec<Complex64>>,
    /// Whether a solution beyond a limit counts.
    goes_past_limits: bool,
    /// Whether there was one.
    met_a_limit: bool,
    usual: Usual,
}

impl<L: SparseLu> Levels<'_, L> {
    /// Solves the problem at `level` from such voltages. If that is done, it
    /// is the level reached.
    fn solve(&mut self, level: f64, start: &[Complex64]) -> Result<bool, NewtonError> {
        let trial = at_level(self.problem, level, start);
        self.reached.solves += 1;
        let report = self.solver.solve_damped(&trial, self.options)?;
        let is_beyond = report.converged && {
            let turned = self.solver.turned(&trial).unwrap_or_default();
            !self.usual.without::<L>(turned, self.problem).is_empty()
        };
        self.met_a_limit |= is_beyond;
        let is_solved = report.converged && (self.goes_past_limits || !is_beyond);
        let out = &mut self.reached;
        out.iterations += report.iterations;
        if is_solved {
            out.level = level;
            out.voltages.copy_from_slice(self.solver.voltages());
            out.is_beyond = is_beyond;
        }
        if is_solved || out.level.is_nan() {
            out.mismatch_pu = report.mismatch_pu;
        }
        Ok(is_solved)
    }

    /// The same at a level above nothing, where a failure of the linear solver
    /// is no error.
    fn get_to(&mut self, level: f64, start: &[Complex64]) -> Result<bool, NewtonError> {
        match self.solve(level, start) {
            Err(NewtonError::Linear { .. } | NewtonError::Diverged { .. }) => Ok(false),
            other => other,
        }
    }

    /// Goes on from the level reached, if there is one, as far as it gets.
    fn rise(&mut self) -> Result<(), NewtonError> {
        let mut step = 0.25;
        while self.reached.level < 1.0 && step >= 1.0 / 1024.0 {
            let level = (self.reached.level + step).min(1.0);
            let mut start = self.reached.voltages.clone();
            if let Some(from) = &self.rising_from {
                let rows = start.iter_mut().zip(from).zip(&self.problem.v_start);
                for (((v, from), to), bus_type) in rows.zip(&self.problem.bus_types) {
                    if *bus_type == BusType::Pv {
                        let held = (1.0 - level) * from.norm() + level * to.norm();
                        *v = Complex64::from_polar(held, v.arg());
                    }
                }
            }
            step = match self.get_to(level, &start)? {
                true => (2.0 * step).min(1.0),
                false => 0.5 * step,
            };
        }
        Ok(())
    }

    /// The whole way with magnitudes that rise with the injections, from those
    /// that the buses have without machines: there no current flows but into
    /// shunts, so that it is always solved. Whether it arrives; if it does not
    /// no level is reached.
    fn rises_with_the_voltages(&mut self) -> Result<bool, NewtonError> {
        // beside a resonance there is nothing to begin with
        let is_usual = |v: &Complex64| (0.5..=1.5).contains(&v.norm());
        let from = without_machines::<L>(self.problem);
        let Some(from) = from.filter(|from| from.iter().all(is_usual)) else {
            return Ok(false);
        };
        if self.get_to(0.0, &from)? {
            self.rising_from = Some(from);
            self.rise()?;
            self.rising_from = None;
        }
        if !self.reached.reached() {
            self.reached.level = f64::NAN;
            self.reached.voltages.clone_from(&self.problem.v_start);
            self.reached.is_beyond = false;
        }
        Ok(self.reached.reached())
    }
}

/// Solves `problem` by raising its scheduled injections from nothing to
/// their full value, each level starting from the solution of the one
/// before.
///
/// If the network without injections is not solved from the start of the
/// problem, it is from the voltages of a linear network. It can be without a
/// solution where the problem has one: behind much resistance some voltages
/// can be held only with the real power that a machine feeds in. Then these
/// rise with the injections, from what they are without machines. If that does
/// not arrive the first level is a sixteenth or a quarter, from the start of
/// the problem and with the voltages as they are to be.
///
/// The step in the level starts at a quarter, is halved after a level that
/// could not be solved and doubled after one that could; below `1/1024` the
/// continuation stops and returns the highest level it solved. Every level
/// is solved with the damped Newton iteration and `options`.
///
/// A step that is wide enough can lead past a [limit](crate::beyond) of the
/// network, at which a machine falls out of step or a voltage collapses. What
/// is beyond it does not count, unless nothing before it is a solution for all
/// of the injections: then the continuation goes on past limits, and says so.
///
/// # Errors
///
/// A problem that is not well formed, or a failure of the linear solver at
/// level 0 if no other level is there to begin with. Failures at higher levels
/// are not errors: they end the continuation.
pub fn solve_by_continuation<L: SparseLu>(
    problem: &PfProblem,
    options: &NewtonOptions,
) -> Result<Continuation, NewtonError> {
    let (before, met_a_limit) = raise::<L>(problem, options, false)?;
    if before.reached() || !met_a_limit {
        return Ok(before);
    }
    let (past, _) = raise::<L>(problem, options, true)?;
    let solves = before.solves + past.solves;
    let iterations = before.iterations + past.iterations;
    let found = if past.reached() { past } else { before };
    Ok(Continuation {
        solves,
        iterations,
        ..found
    })
}

/// The same, but it does not go past a limit whatever comes of it. How far it
/// gets is how far all injections of the network can rise together.
///
/// # Errors
///
/// As for [`solve_by_continuation`].
pub fn solve_up_to_a_limit<L: SparseLu>(
    problem: &PfProblem,
    options: &NewtonOptions,
) -> Result<Continuation, NewtonError> {
    raise::<L>(problem, options, false).map(|(reached, _)| reached)
}

/// One continuation, and whether it met a limit.
fn raise<L: SparseLu>(
    problem: &PfProblem,
    options: &NewtonOptions,
    goes_past_limits: bool,
) -> Result<(Continuation, bool), NewtonError> {
    let mut levels = Levels::<L> {
        problem,
        options,
        solver: NewtonSolver::new(problem)?,
        reached: Continuation {
            level: f64::NAN,
            voltages: problem.v_start.clone(),
            solves: 0,
            iterations: 0,
            mismatch_pu: f64::NAN,
            is_beyond: false,
        },
        rising_from: None,
        goes_past_limits,
        met_a_limit: false,
        usual: Usual::default(),
    };
    let mut first = levels.solve(0.0, &problem.v_start);
    if matches!(first, Ok(false))
        && let Some(start) = Unloaded::<L>::new(problem).and_then(|mut it| it.voltages())
    {
        first = levels.solve(0.0, &start);
    }
    if !matches!(first, Ok(true)) && levels.rises_with_the_voltages()? {
        first = Ok(true);
    }
    for level in [0.0625, 0.25] {
        if !matches!(first, Ok(true)) && levels.get_to(level, &problem.v_start)? {
            first = Ok(true);
        }
    }
    if first? {
        levels.rise()?;
    }
    Ok((levels.reached, levels.met_a_limit))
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
    fn a_voltage_that_only_real_power_holds_is_reached() {
        // A machine that holds V behind y = |y| exp(-j zeta) and 1 p.u. feeds
        // in P = |y| (V^2 cos(zeta) - V cos(angle + zeta)): two angles, of
        // which the larger one has the smaller losses, and none without real
        // power if V cos(zeta) > 1. A resistance of 1 and a reactance of 0.1
        // are such, for 1.02 p.u.
        let (y, v, p) = (Complex64::new(1.0, 0.1).inv(), 1.02, 0.4);
        let entries = [(0, 0, y), (1, 0, -y), (0, 1, -y), (1, 1, y)];
        let mut problem = feeder(0.0);
        problem.ybus = CscMatrix::from_triplets(2, 2, &entries);
        problem.bus_types[1] = BusType::Pv;
        problem.s_sched[1].re = p;
        problem.v_start[1] = Complex64::new(v, 0.0);
        let (size, zeta) = (y.norm(), -y.arg());
        assert!(v * zeta.cos() > 1.0);
        let angle = ((v * v * zeta.cos() - p / size) / v).acos() - zeta;
        // as a flat start and one from a DC power flow have it, and far ahead
        for start in [0.0, 0.04, 0.5] {
            problem.v_start[1] = Complex64::from_polar(v, start);
            let reached = solve_by_continuation::<DefaultLu>(&problem, &NewtonOptions::default());
            let reached = reached.unwrap();
            assert!(reached.reached(), "{reached:?}");
            let found = reached.voltages[1];
            assert!(
                (found.arg() - angle).abs() < 1e-7,
                "{start}: {found}, {angle}"
            );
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
