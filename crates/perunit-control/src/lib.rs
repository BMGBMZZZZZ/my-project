//! The controller layer of perunit.
//!
//! Controls that sit around the power flow: today the reactive limits of
//! generators and their return to voltage control
//! ([`solve_with_reactive_limits`]); tap changers and voltage regulation
//! later. Like the batch layer this is orchestration on top of
//! the compile and solve layers.
//!
//! Contract: may depend on every lower layer; nothing depends on it except
//! the batch layer and the API layer. It hands the solve layer nothing but
//! numeric problems.

use perunit_numeric::{BusType, Complex64, PfProblem};
use perunit_solve::linear::SparseLu;
use perunit_solve::newton::{NewtonError, NewtonOptions, NewtonReport, NewtonSolver};

/// A row whose machines are held at a reactive limit.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Limited {
    /// The row of the problem.
    pub row: usize,
    /// The reactive power its machines are held at, per unit.
    pub q_pu: f64,
    /// Whether that is their highest reactive power; otherwise their lowest.
    pub at_highest: bool,
}

/// What becomes of a row that has given up its voltage at a reactive limit.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum HeldRows {
    /// It takes its voltage back when the limit is no longer what keeps it
    /// from holding it: at the highest reactive power with the voltage above
    /// the setpoint, or at the lowest with the voltage below. That is what a
    /// voltage controller does.
    #[default]
    Return,
    /// It stays at the limit whatever the others do later, as in pandapower.
    /// The result can then have machines that take in reactive power at a
    /// voltage below their setpoint.
    Stay,
}

/// A power flow with reactive limits.
#[derive(Debug, Clone, PartialEq)]
pub struct LimitedSolution {
    /// The voltages, per unit. Those of the last solve if it did not converge.
    pub voltages: Vec<Complex64>,
    /// The report of the last solve.
    pub report: NewtonReport,
    /// Newton steps of all solves together.
    pub iterations: usize,
    /// The rows held at a limit in the end, in the order they reached it.
    pub limited: Vec<Limited>,
    /// Those among them whose voltage is on the wrong side of the setpoint
    /// for the limit they are held at. With [`HeldRows::Return`] there are
    /// none unless the network has no solution, or none that was found, in
    /// which they hold their voltage; not looked for with
    /// [`HeldRows::Stay`].
    pub against_setpoint: Vec<usize>,
    /// How many solves before the last did not converge and were followed
    /// by another all the same, because rows exceeded limits at the voltages
    /// they stopped at.
    pub unconverged_rounds: usize,
}

/// The reactive power counted as taken at a row when its machines are held
/// against their limits, where that is not what the problem schedules there:
/// `q_pu + q_per_v2_pu * |V|^2`, per unit.
///
/// It exists for pandapower's reading of voltage-dependent loads, in which
/// the reactive power written for a generator, and tested against its
/// limits, is the one for the demand at rated voltage.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CountedDemand {
    /// The part that does not follow the voltage.
    pub q_pu: f64,
    /// The part that follows the square of the voltage magnitude.
    pub q_per_v2_pu: f64,
}

/// By how much a voltage has to be beyond its setpoint, per unit, for a row
/// held at a limit to take it back: more than the solution is uncertain by.
const BEYOND_SETPOINT_PU: f64 = 1e-7;

/// How often a row can take its voltage back. A row that needs it more often
/// is going round in circles with others.
const RETURNS: u32 = 5;

/// Solves `problem`, holding the reactive power that the machines of every
/// voltage-controlled row feed in within `limits`.
///
/// `limits[row]` is the lowest and the highest reactive power, per unit,
/// that the machines at that row can feed in together, or `None` for a row
/// without limits. Limits at reference rows are not enforced: something has
/// to balance the network. `counted` is empty, or has for every row `None`
/// or the reactive demand to count there in place of the scheduled one
/// ([`CountedDemand`]).
///
/// The power flow is solved; every voltage-controlled row whose machines
/// would have to exceed a limit gives up its voltage and feeds in the limit
/// instead; the power flow is solved again from the voltages just found,
/// until no row exceeds a limit. A row is held as soon as it is beyond a
/// limit at all, by however little.
///
/// All rows beyond a limit are held at once, so some are held only because
/// others were still asking for what they do not have. With
/// [`HeldRows::Return`] the one whose voltage is furthest on the wrong side
/// of its setpoint is then let go and all of this is done again, until there
/// is none. The result meets, at every row, one of three conditions: the
/// voltage is at the setpoint and the reactive power within the limits; the
/// reactive power is at its highest and the voltage not above the setpoint;
/// or it is at its lowest and the voltage not below.
///
/// A solve on the way that does not converge does not end this, as long as
/// rows exceed limits at the voltages it stopped at: those rows are held and
/// the next solve starts from there. pandapower does the same, and a network
/// that has no solution with all its voltages held may have one without
/// some. Such rounds are counted in `unconverged_rounds`; whether the result
/// is a solution is what the last solve's `report.converged` says. A row that
/// was let go and leads to no solution is held again for good and named in
/// `against_setpoint`. `problem` itself is
/// not changed: its schedule stays the one without limits, so that what the
/// machines feed in can be read from the voltages returned.
///
/// # Errors
///
/// Whatever the Newton solver reports. Not converging is not an error; see
/// `report.converged`.
///
/// # Panics
///
/// Panics if `limits` does not have one entry per row, or `counted` is
/// neither empty nor has one.
pub fn solve_with_reactive_limits<L: SparseLu>(
    problem: &PfProblem,
    limits: &[Option<(f64, f64)>],
    counted: &[Option<CountedDemand>],
    held_rows: HeldRows,
    options: &NewtonOptions,
) -> Result<LimitedSolution, NewtonError> {
    let n = problem.n_bus();
    assert_eq!(limits.len(), n, "one entry per row");
    assert!(
        counted.is_empty() || counted.len() == n,
        "no entries or one per row"
    );
    let mut rounds = Rounds {
        problem,
        limits,
        counted,
        options,
        current: problem.clone(),
        iterations: 0,
        unconverged: 0,
    };
    let mut returns = vec![0u32; n];
    // The last state in which no row exceeds a limit, and the row that was
    // let go to get away from it.
    let mut settled: Option<(Settled, usize)> = None;
    loop {
        let limited = match &settled {
            Some((state, let_go)) => {
                let still = state.limited.iter().filter(|held| held.row != *let_go);
                rounds.start_from(&state.voltages, still.copied())
            }
            None => Vec::new(),
        };
        let state = match (rounds.until_none_exceeds::<L>(limited), settled) {
            (Ok(state), _) if state.report.converged => state,
            (Ok(state), None) => return Ok(rounds.done(state, Vec::new())),
            (Err(error), None) => return Err(error),
            // without a solution: the row that was let go is held again for good
            (_, Some((state, let_go))) => {
                returns[let_go] = RETURNS;
                state
            }
        };
        if held_rows == HeldRows::Stay {
            return Ok(rounds.done(state, Vec::new()));
        }
        let beyond = |held: &Limited| {
            let above = state.voltages[held.row].norm() - problem.v_start[held.row].norm();
            if held.at_highest { above } else { -above }
        };
        let against: Vec<&Limited> = state
            .limited
            .iter()
            .filter(|held| beyond(held) > BEYOND_SETPOINT_PU)
            .collect();
        let furthest = against
            .iter()
            .filter(|held| returns[held.row] < RETURNS)
            .max_by(|a, b| beyond(a).total_cmp(&beyond(b)));
        let Some(let_go) = furthest.map(|held| held.row) else {
            let against = against.iter().map(|held| held.row).collect();
            return Ok(rounds.done(state, against));
        };
        returns[let_go] += 1;
        settled = Some((state, let_go));
    }
}

/// Voltages and what is held at them.
struct Settled {
    voltages: Vec<Complex64>,
    report: NewtonReport,
    limited: Vec<Limited>,
}

/// The solves of one power flow with reactive limits.
struct Rounds<'a> {
    problem: &'a PfProblem,
    limits: &'a [Option<(f64, f64)>],
    counted: &'a [Option<CountedDemand>],
    options: &'a NewtonOptions,
    /// The problem with the rows held that are held now.
    current: PfProblem,
    iterations: usize,
    unconverged: usize,
}

impl Rounds<'_> {
    /// Gives a row up its voltage and has it feed in its limit.
    fn hold(&mut self, held: Limited) {
        self.current.bus_types[held.row] = BusType::Pq;
        self.current.s_sched[held.row].im = self.problem.s_sched[held.row].im + held.q_pu;
    }

    /// Makes `limited` the rows that are held, all others hold their
    /// voltage, and `voltages` the start.
    fn start_from(
        &mut self,
        voltages: &[Complex64],
        limited: impl Iterator<Item = Limited>,
    ) -> Vec<Limited> {
        let limited: Vec<Limited> = limited.collect();
        self.current.bus_types.clone_from(&self.problem.bus_types);
        self.current.s_sched.clone_from(&self.problem.s_sched);
        limited.iter().for_each(|&held| self.hold(held));
        self.current.v_start.copy_from_slice(voltages);
        for (row, v) in self.current.v_start.iter_mut().enumerate() {
            if self.current.bus_types[row] == BusType::Pv {
                *v = Complex64::from_polar(self.problem.v_start[row].norm(), v.arg());
            }
        }
        limited
    }

    /// Solves, holds every row that exceeds a limit, and solves again until
    /// none does.
    fn until_none_exceeds<L: SparseLu>(
        &mut self,
        mut limited: Vec<Limited>,
    ) -> Result<Settled, NewtonError> {
        loop {
            let mut solver: NewtonSolver<L> = NewtonSolver::new(&self.current)?;
            let report = solver.solve(&self.current, self.options)?;
            self.iterations += report.iterations;
            let voltages = solver.voltages().to_vec();
            let exceeding = self.exceeding(&voltages);
            if exceeding.is_empty() {
                return Ok(Settled {
                    voltages,
                    report,
                    limited,
                });
            }
            for held in exceeding {
                self.hold(held);
                limited.push(held);
            }
            if !report.converged {
                self.unconverged += 1;
            }
            self.current.v_start = voltages;
        }
    }

    /// The rows that hold their voltage and whose machines feed in more than
    /// their limits allow, with the limit each exceeds.
    fn exceeding(&self, voltages: &[Complex64]) -> Vec<Limited> {
        // What the machines of a row feed in: what the network takes there
        // less what is scheduled there.
        let mut flows = vec![Complex64::ZERO; voltages.len()];
        self.current.ybus.mul_vec_into(voltages, &mut flows);
        let mut out = Vec::new();
        for (row, (&v, flow)) in voltages.iter().zip(&flows).enumerate() {
            let (BusType::Pv, Some((lowest, highest))) =
                (self.current.bus_types[row], self.limits[row])
            else {
                continue;
            };
            let taken = match self.counted.get(row).copied().flatten() {
                Some(demand) => demand.q_pu + demand.q_per_v2_pu * v.norm_sqr(),
                None => {
                    let mut scheduled = self.current.s_sched[row].im;
                    if let Some(per_volt) = self.current.i_sched.get(row) {
                        scheduled += per_volt.im * v.norm();
                    }
                    -scheduled
                }
            };
            let q = (v * flow.conj()).im + taken;
            if q > highest || q < lowest {
                let at_highest = q > highest;
                out.push(Limited {
                    row,
                    q_pu: if at_highest { highest } else { lowest },
                    at_highest,
                });
            }
        }
        out
    }

    fn done(self, state: Settled, against_setpoint: Vec<usize>) -> LimitedSolution {
        LimitedSolution {
            voltages: state.voltages,
            report: state.report,
            iterations: self.iterations,
            limited: state.limited,
            against_setpoint,
            unconverged_rounds: self.unconverged,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use perunit_numeric::CscMatrix;
    use perunit_solve::linear::DefaultLu;

    /// A reference bus, a load bus and a generator bus in a row.
    fn chain(load: Complex64) -> PfProblem {
        let y = Complex64::new(1.0, -10.0);
        PfProblem {
            base_mva: 100.0,
            ybus: CscMatrix::from_triplets(
                3,
                3,
                &[
                    (0, 0, y),
                    (0, 1, -y),
                    (1, 0, -y),
                    (1, 1, y + y),
                    (1, 2, -y),
                    (2, 1, -y),
                    (2, 2, y),
                ],
            ),
            bus_types: vec![BusType::Ref, BusType::Pq, BusType::Pv],
            s_sched: vec![Complex64::ZERO, -load, Complex64::new(0.2, 0.0)],
            v_start: vec![Complex64::ONE, Complex64::ONE, Complex64::new(1.03, 0.0)],
            i_sched: Vec::new(),
        }
    }

    fn fed_in(problem: &PfProblem, v: &[Complex64], row: usize) -> Complex64 {
        let mut flows = vec![Complex64::ZERO; v.len()];
        problem.ybus.mul_vec_into(v, &mut flows);
        v[row] * flows[row].conj()
    }

    #[test]
    fn a_generator_within_its_limits_holds_its_voltage() {
        let problem = chain(Complex64::new(0.5, 0.2));
        let limits = [None, None, Some((-1.0, 1.0))];
        let solved = solve_with_reactive_limits::<DefaultLu>(
            &problem,
            &limits,
            &[],
            HeldRows::Return,
            &NewtonOptions::default(),
        )
        .unwrap();
        assert!(solved.report.converged && solved.limited.is_empty());
        assert!((solved.voltages[2].norm() - 1.03).abs() < 1e-12);
    }

    #[test]
    fn a_generator_at_its_limit_gives_up_its_voltage() {
        let problem = chain(Complex64::new(0.5, 0.2));
        let free = solve_with_reactive_limits::<DefaultLu>(
            &problem,
            &[None; 3],
            &[],
            HeldRows::Return,
            &NewtonOptions::default(),
        )
        .unwrap();
        let wanted = fed_in(&problem, &free.voltages, 2).im;
        assert!(wanted > 0.1);

        let limits = [None, None, Some((-0.05, 0.05))];
        let solved = solve_with_reactive_limits::<DefaultLu>(
            &problem,
            &limits,
            &[],
            HeldRows::Return,
            &NewtonOptions::default(),
        )
        .unwrap();
        assert!(solved.report.converged);
        assert_eq!(
            solved.limited,
            [Limited {
                row: 2,
                q_pu: 0.05,
                at_highest: true
            }]
        );
        assert!(solved.voltages[2].norm() < 1.03);
        let s = fed_in(&problem, &solved.voltages, 2);
        assert!((s.im - 0.05).abs() < 1e-8 && (s.re - 0.2).abs() < 1e-8);
        assert!(solved.iterations > solved.report.iterations);

        // exactly on a limit is within it: nothing is held
        let limits = [None, None, Some((-1.0, wanted))];
        let solved = solve_with_reactive_limits::<DefaultLu>(
            &problem,
            &limits,
            &[],
            HeldRows::Return,
            &NewtonOptions::default(),
        )
        .unwrap();
        assert!(solved.limited.is_empty());

        // a limit at the reference row is not enforced
        let limits = [Some((0.0, 0.0)), None, None];
        let solved = solve_with_reactive_limits::<DefaultLu>(
            &problem,
            &limits,
            &[],
            HeldRows::Return,
            &NewtonOptions::default(),
        )
        .unwrap();
        assert!(solved.limited.is_empty());
    }

    /// Numbers that look random and are the same in every run.
    struct Draw(u64);

    impl Draw {
        /// Between `low` and `high`.
        fn between(&mut self, low: f64, high: f64) -> f64 {
            self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
            let mut z = self.0;
            z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
            low + (high - low) * ((z ^ (z >> 31)) >> 11) as f64 / (1u64 << 53) as f64
        }

        /// One of `0..n`.
        fn below(&mut self, n: usize) -> usize {
            (self.between(0.0, n as f64) as usize).min(n - 1)
        }
    }

    /// A medium-voltage network of 6 to 11 buses at a strong or weak source:
    /// a tree of cables, sometimes a ring, loads, and two to four machines
    /// that hold a voltage within symmetric reactive limits. On 10 MVA.
    fn microgrid(seed: u64) -> (PfProblem, Vec<Option<(f64, f64)>>) {
        let mut draw = Draw(seed);
        let n = 6 + draw.below(6);
        let mut entries = Vec::new();
        let mut branch = |f: usize, t: usize, z: Complex64| {
            let y = Complex64::ONE / z;
            entries.extend([(f, f, y), (t, t, y), (f, t, -y), (t, f, -y)]);
        };
        branch(0, 1, Complex64::new(0.1, 1.0) * draw.between(0.02, 0.1));
        for row in 2..n {
            let from = 1 + draw.below(row - 1);
            let km = draw.between(0.5, 6.0);
            let per_km = Complex64::new(draw.between(0.002, 0.008), draw.between(0.0025, 0.009));
            branch(from, row, per_km * km);
        }
        if draw.between(0.0, 1.0) < 0.4 {
            branch(1, n - 1, Complex64::new(0.01, 0.012));
        }
        let mut s_sched = vec![Complex64::ZERO; n];
        for s in &mut s_sched[1..] {
            if draw.between(0.0, 1.0) < 0.7 {
                let p = draw.between(0.02, 0.3);
                *s = -Complex64::new(p, p * draw.between(0.1, 0.5));
            }
        }
        let mut bus_types = vec![BusType::Pq; n];
        bus_types[0] = BusType::Ref;
        let mut v_start = vec![Complex64::ONE; n];
        v_start[0] = Complex64::new(1.0 + 0.01 * draw.below(3) as f64, 0.0);
        let mut limits = vec![None; n];
        for _ in 0..2 + draw.below(3) {
            let row = 1 + draw.below(n - 1);
            let q = draw.between(0.02, 0.25);
            s_sched[row].re += draw.between(0.05, 0.4);
            bus_types[row] = BusType::Pv;
            v_start[row] = Complex64::new(draw.between(0.98, 1.05), 0.0);
            limits[row] = Some((-q, q));
        }
        let problem = PfProblem {
            base_mva: 10.0,
            ybus: CscMatrix::from_triplets(n, n, &entries),
            bus_types,
            s_sched,
            v_start,
            i_sched: Vec::new(),
        };
        (problem, limits)
    }

    /// Whether every machine does what its voltage controller would: holds
    /// the voltage within its limits, or stands at a limit on that side of
    /// the setpoint where the limit is what keeps it from holding it.
    fn as_controllers_have_it(
        problem: &PfProblem,
        limits: &[Option<(f64, f64)>],
        v: &[Complex64],
    ) -> bool {
        (0..v.len()).all(|row| {
            let Some((lowest, highest)) = limits[row] else {
                return true;
            };
            let q = fed_in(problem, v, row).im - problem.s_sched[row].im;
            let above = v[row].norm() - problem.v_start[row].norm();
            let near = |a: f64, b: f64| (a - b).abs() < 1e-6;
            near(above, 0.0) && q > lowest - 1e-6 && q < highest + 1e-6
                || near(q, highest) && above < 1e-6
                || near(q, lowest) && above > -1e-6
        })
    }

    /// All solutions of that kind, found by trying every combination of
    /// machines that hold their voltage or stand at either limit.
    fn all_solutions(problem: &PfProblem, limits: &[Option<(f64, f64)>]) -> Vec<Vec<Complex64>> {
        let machines: Vec<usize> = (0..limits.len()).filter(|&r| limits[r].is_some()).collect();
        let mut found: Vec<Vec<Complex64>> = Vec::new();
        for combination in 0..3usize.pow(machines.len() as u32) {
            let mut tried = problem.clone();
            for (k, &row) in machines.iter().enumerate() {
                let (lowest, highest) = limits[row].unwrap();
                let held = match combination / 3usize.pow(k as u32) % 3 {
                    0 => continue,
                    1 => lowest,
                    _ => highest,
                };
                tried.bus_types[row] = BusType::Pq;
                tried.s_sched[row].im += held;
            }
            let mut solver: NewtonSolver<DefaultLu> = NewtonSolver::new(&tried).unwrap();
            let Ok(report) = solver.solve(&tried, &NewtonOptions::default()) else {
                continue;
            };
            let v = solver.voltages();
            let new = found
                .iter()
                .all(|other| largest_difference(other, v) > 1e-6);
            if report.converged
                && v.iter().all(|v| v.norm() > 0.6)
                && as_controllers_have_it(problem, limits, v)
                && new
            {
                found.push(v.to_vec());
            }
        }
        found
    }

    fn largest_difference(a: &[Complex64], b: &[Complex64]) -> f64 {
        a.iter()
            .zip(b)
            .map(|(a, b)| (a - b).norm())
            .fold(0.0, f64::max)
    }

    #[test]
    fn machines_end_where_their_controllers_would_have_them() {
        let options = NewtonOptions::default();
        let (mut otherwise, mut most_steps) = (0, 0);
        for seed in 0..200 {
            let (problem, limits) = microgrid(seed);
            let solutions = all_solutions(&problem, &limits);
            let [only] = solutions.as_slice() else {
                panic!("network {seed} has {} solutions", solutions.len());
            };
            let solve = |held_rows| {
                solve_with_reactive_limits::<DefaultLu>(&problem, &limits, &[], held_rows, &options)
                    .unwrap()
            };
            let ours = solve(HeldRows::Return);
            assert!(ours.report.converged && ours.against_setpoint.is_empty());
            assert!(
                largest_difference(&ours.voltages, only) < 1e-6,
                "network {seed}"
            );
            most_steps = most_steps.max(ours.iterations);
            // what is held is said, with the limit it is held at
            for held in &ours.limited {
                let (lowest, highest) = limits[held.row].unwrap();
                assert_eq!(held.q_pu, if held.at_highest { highest } else { lowest });
                let q = fed_in(&problem, &ours.voltages, held.row).im;
                assert!((q - problem.s_sched[held.row].im - held.q_pu).abs() < 1e-6);
            }
            // without a way back, many end where no controller would leave them
            let stayed = solve(HeldRows::Stay);
            assert!(stayed.report.converged);
            if !as_controllers_have_it(&problem, &limits, &stayed.voltages) {
                otherwise += 1;
            } else {
                assert!(largest_difference(&stayed.voltages, only) < 1e-6);
            }
        }
        // the numbers the M2 report gives (difference 19)
        assert_eq!((otherwise, most_steps), (130, 22));
    }

    #[test]
    fn a_row_that_finds_no_solution_with_its_voltage_stays_held_and_is_named() {
        // few steps allowed: some solves end before they converge
        let (mut converged, mut named) = (0, 0);
        for seed in 0..200 {
            let (problem, limits) = microgrid(seed);
            for max_iterations in 1..=4 {
                let options = NewtonOptions {
                    max_iterations,
                    ..NewtonOptions::default()
                };
                let solved = solve_with_reactive_limits::<DefaultLu>(
                    &problem,
                    &limits,
                    &[],
                    HeldRows::Return,
                    &options,
                )
                .unwrap();
                if !solved.report.converged {
                    continue;
                }
                converged += 1;
                named += usize::from(!solved.against_setpoint.is_empty());
                let expected = solved.against_setpoint.is_empty();
                assert_eq!(
                    as_controllers_have_it(&problem, &limits, &solved.voltages),
                    expected,
                    "network {seed}, {max_iterations} steps"
                );
            }
        }
        assert!(named > 0 && named < converged);
    }
}
