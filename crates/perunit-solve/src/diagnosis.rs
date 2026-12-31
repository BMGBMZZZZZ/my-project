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
//!
//! Where a network falls apart at its reference buses
//! ([`parts`](crate::parts)) it is mostly one part that is not solved, and the
//! others have nothing to do with it. They stop where the step that all have in
//! common leaves them, though, and the largest mismatch at the start is at the
//! largest load of all. So both are looked for in the part that is not solved,
//! by itself.

use std::cmp::Ordering;

use perunit_numeric::{Complex64, PfProblem};

use crate::continuation::{Unloaded, solve_by_continuation};
use crate::linear::SparseLu;
use crate::newton::{NewtonError, NewtonOptions, NewtonSolver};
use crate::parts::Part;

/// The steps the iteration with step control is given, unless the options
/// allow more.
pub const STEPS: usize = 40;

/// The iterations a continuation is given at every level.
pub const ITERATIONS: usize = 10;

/// A bus and the mismatch there.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Miss {
    /// Position of the bus in the problem.
    pub bus: usize,
    /// The larger of its active and reactive mismatch, per unit, as in
    /// [`NewtonReport::mismatch_pu`](crate::newton::NewtonReport::mismatch_pu).
    pub mismatch_pu: f64,
}

/// What other ways of solving a problem make of it.
#[derive(Debug, Clone, PartialEq)]
pub struct Diagnosis {
    /// The rows of which this is said, in ascending order: all, or those of
    /// the one part that is told of, without the reference rows it hangs on.
    pub rows: Vec<usize>,
    /// How many steps an iteration with step control took to a solution;
    /// `None` if it found none.
    pub solved_in: Option<usize>,
    /// Whether a continuation in the load level arrives where step control
    /// does not.
    pub by_continuation: bool,
    /// The voltages of the solution that either found, or those where step
    /// control stopped, per unit. At the other rows they are those of the
    /// start.
    pub voltages: Vec<Complex64>,
    /// The bus with the largest mismatch where step control stopped, which is
    /// at the start if that overflows there: then it is not a finite number.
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
/// Of a network of several parts those that are not solved are to be given as
/// `unsolved`. Each of them is looked at by itself, and it is the hardest one
/// that is told of, which is one that neither way solves if there is any.
/// Without any the problem is looked at as a whole.
///
/// `None` if there is nothing that can be started on.
pub fn diagnose<L: SparseLu>(
    problem: &PfProblem,
    unsolved: &[Part],
    options: &NewtonOptions,
    was_continued: bool,
) -> Option<Diagnosis> {
    let by_itself = |problem: &PfProblem| {
        let found = with_step_control::<L>(problem, options)?;
        Some(match was_continued {
            true => found,
            false => found.or_continued::<L>(problem, options),
        })
    };
    if unsolved.is_empty() {
        return by_itself(problem);
    }
    let found = (unsolved.iter()).filter_map(|part| Some((part, by_itself(&part.problem)?)));
    let (part, hardest) = found.max_by(|(_, a), (_, b)| a.hardness_against(b))?;
    Some(hardest.within(problem, part))
}

/// What an iteration with step control makes of a problem. `None` if the
/// problem cannot be started on.
fn with_step_control<L: SparseLu>(
    problem: &PfProblem,
    options: &NewtonOptions,
) -> Option<Diagnosis> {
    let mut solver: NewtonSolver<L> = NewtonSolver::new(problem).ok()?;
    let none = NewtonOptions {
        max_iterations: 0,
        ..*options
    };
    match solver.solve(problem, &none) {
        // numbers that overflow at the start are as far as it gets
        Ok(_) | Err(NewtonError::Diverged { .. }) => {}
        Err(_) => return None,
    }
    let at_start = largest(&solver);
    let steps = NewtonOptions {
        max_iterations: options.max_iterations.max(STEPS),
        ..*options
    };
    let solved_in = match solver.solve_damped(problem, &steps) {
        Ok(report) => report.converged.then_some(report.iterations),
        Err(NewtonError::Linear { .. } | NewtonError::Diverged { .. }) => None,
        Err(_) => return None,
    };
    let voltages = solver.voltages().to_vec();
    let stuck_at = largest(&solver);
    // What a constant current takes goes down with the voltage, to nothing if
    // the network cannot bring it.
    let went_to_nothing = |miss: &Miss| solved_in.is_none() && voltages[miss.bus].norm() < 1e-6;
    let out_of_reach = stuck_at
        .filter(went_to_nothing)
        .and_then(|miss| take_all::<L>(problem, miss.bus))
        .unwrap_or(false);
    Some(Diagnosis {
        rows: (0..problem.n_bus()).collect(),
        solved_in,
        by_continuation: false,
        voltages,
        stuck_at,
        at_start,
        out_of_reach,
    })
}

impl Diagnosis {
    /// With the outcome of a continuation in the load level, if step control
    /// found no solution.
    fn or_continued<L: SparseLu>(mut self, problem: &PfProblem, options: &NewtonOptions) -> Self {
        let levels = NewtonOptions {
            max_iterations: ITERATIONS,
            ..*options
        };
        if self.solved_in.is_none()
            && let Ok(found) = solve_by_continuation::<L>(problem, &levels)
            && found.reached()
        {
            self.by_continuation = true;
            self.voltages = found.voltages;
        }
        self
    }

    /// Whether it was harder to solve than another one: what nothing solves is
    /// the hardest, then comes what only a continuation does, and then what
    /// takes step control more steps. The mismatch that it was left with tells
    /// one from the other of those that it does not solve.
    fn hardness_against(&self, other: &Self) -> Ordering {
        let of = |found: &Self| {
            let by_steps = found.solved_in.is_some();
            (
                !by_steps,
                !by_steps && !found.by_continuation,
                found.solved_in,
            )
        };
        let left_pu = |found: &Self| found.stuck_at.map_or(0.0, |miss| miss.mismatch_pu);
        of(self)
            .cmp(&of(other))
            .then(left_pu(self).total_cmp(&left_pu(other)))
    }

    /// What was found out about a part, said of the network it is one of.
    fn within(self, problem: &PfProblem, part: &Part) -> Self {
        let mut voltages = problem.v_start.clone();
        for (&row, v) in part.rows.iter().zip(self.voltages) {
            voltages[row] = v;
        }
        let there = |miss: Miss| Miss {
            bus: part.rows[miss.bus],
            ..miss
        };
        Self {
            rows: part.its_own(),
            voltages,
            stuck_at: self.stuck_at.map(there),
            at_start: self.at_start.map(there),
            ..self
        }
    }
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
    use crate::parts::parts;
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

    /// Chains from the same reference bus. The rows of the first come first.
    fn from_one_busbar(chains: &[PfProblem]) -> PfProblem {
        let mut all = chain(&[], &[]);
        all.i_sched = vec![Complex64::ZERO];
        let mut entries = Vec::new();
        for chain in chains {
            let before = all.bus_types.len() - 1;
            let row = |row: usize| if row == 0 { 0 } else { before + row };
            let of_chain = chain.ybus.entries();
            entries.extend(of_chain.map(|(at, col, y)| (row(at), row(col), y)));
            for k in 1..chain.n_bus() {
                all.bus_types.push(chain.bus_types[k]);
                all.s_sched.push(chain.s_sched[k]);
                all.v_start.push(chain.v_start[k]);
                let current = chain.i_sched.get(k);
                all.i_sched.push(current.copied().unwrap_or_default());
            }
        }
        let n = all.bus_types.len();
        all.ybus = CscMatrix::from_triplets(n, n, &entries);
        all
    }

    /// What is told if none of its parts were solved.
    fn of(problem: &PfProblem) -> Diagnosis {
        of_those(problem, &parts(problem))
    }

    fn of_those(problem: &PfProblem, unsolved: &[Part]) -> Diagnosis {
        diagnose::<DefaultLu>(problem, unsolved, &NewtonOptions::default(), false).unwrap()
    }

    #[test]
    fn a_load_a_thousand_times_too_large_is_found() {
        let z = [Complex64::new(0.01, 0.03); 6];
        for wrong in 0..6 {
            let mut loads = [0.05; 6];
            loads[wrong] *= 1000.0;
            let found = of(&chain(&z, &loads));
            assert_eq!(found.solved_in, None);
            assert_eq!(found.stuck_at.unwrap().bus, wrong + 1);
            assert_eq!(found.rows, [0, 1, 2, 3, 4, 5, 6]);
        }
    }

    #[test]
    fn it_is_the_part_that_is_not_solved_that_is_told_of() {
        // a load of 1 / (2 (|z| + r)) is the most: 1.2013 for the weak line,
        // and 12.013 for the strong one
        let (weak, strong) = (Complex64::new(0.1, 0.3), Complex64::new(0.01, 0.03));
        let feeders = [
            chain(&[strong], &[11.9]),
            chain(&[weak, weak], &[0.0, 0.602]),
            chain(&[weak], &[1.2]),
        ];
        let whole = from_one_busbar(&feeders);
        let found = of(&whole);
        assert_eq!((found.solved_in, found.by_continuation), (None, false));
        // without the reference row, at which the others are too
        assert_eq!(found.rows, [2, 3]);
        assert_eq!(found.stuck_at.unwrap().bus, 3);
        // which is not where the largest load of all is
        assert_eq!(found.at_start.unwrap().bus, 3);
        // the same as alone, and nothing is said of the others
        let alone = of(&feeders[1]);
        assert_eq!(
            found.stuck_at.unwrap().mismatch_pu,
            alone.stuck_at.unwrap().mismatch_pu
        );
        assert_eq!(found.voltages[2..4], alone.voltages[1..]);
        assert_eq!([found.voltages[1], found.voltages[4]], [Complex64::ONE; 2]);
        // if it is known to be another one it is that one
        let all = parts(&whole);
        assert_eq!(all.len(), 3);
        for (part, row) in [(0, 1), (2, 4)] {
            let found = of_those(&whole, &all[part..=part]);
            assert!(found.solved_in.is_some());
            assert_eq!(found.rows, [row]);
            assert_eq!(found.at_start.unwrap().bus, row);
            assert!(found.voltages[row].norm() < 0.8);
        }
        // and if it is not known which it is, all of them are looked at in one
        // iteration, which ends where the weakest of them gets no further
        let found = of_those(&whole, &[]);
        assert_eq!((found.solved_in, found.by_continuation), (None, false));
        assert_eq!(found.rows, [0, 1, 2, 3, 4]);
    }

    #[test]
    fn of_two_parts_that_are_not_solved_it_is_the_one_that_nothing_solves() {
        // which is left with less than the cable that a continuation solves
        let weak = Complex64::new(0.1, 0.3);
        let (cable, overloaded) = (long_cable(), chain(&[weak], &[1.2014]));
        for feeders in [[&cable, &overloaded], [&overloaded, &cable]] {
            let found = of(&from_one_busbar(&feeders.map(Clone::clone)));
            let row = if *feeders[0] == cable { 2 } else { 1 };
            assert_eq!(found.rows, [row]);
            assert_eq!(found.stuck_at.unwrap().bus, row);
            assert_eq!((found.solved_in, found.by_continuation), (None, false));
        }
        // if nothing solves either, the one that is left with more
        for (loads, row) in [([1.3, 1.4], 2), ([1.4, 1.3], 1)] {
            let found = of(&from_one_busbar(&loads.map(|load| chain(&[weak], &[load]))));
            assert_eq!(found.stuck_at.unwrap().bus, row);
        }
    }

    #[test]
    fn of_parts_known_not_to_be_solved_it_is_the_hardest() {
        // the last one is solved in the fewest steps
        let (weak, strong) = (Complex64::new(0.1, 0.3), Complex64::new(0.01, 0.03));
        let feeders = [
            chain(&[weak], &[1.2014]),
            long_cable(),
            chain(&[weak], &[1.2]),
            chain(&[strong], &[6.0]),
        ];
        for backwards in [false, true] {
            let mut feeders = feeders.clone();
            let mut rows = [1, 2, 3, 4];
            if backwards {
                feeders.reverse();
                rows.reverse();
            }
            let whole = from_one_busbar(&feeders);
            let mut unsolved = parts(&whole);
            let mut steps = Vec::new();
            for row in rows {
                let found = of_those(&whole, &unsolved);
                assert_eq!(found.rows, [row]);
                assert_eq!(found.by_continuation, row == rows[1]);
                steps.push(found.solved_in);
                unsolved.retain(|part| !part.rows.contains(&row));
            }
            assert_eq!(steps[..2], [None; 2]);
            assert!(steps[3].is_some() && steps[2] > steps[3]);
        }
    }

    #[test]
    fn what_overflows_at_the_start_is_the_hardest() {
        // a constant power and a constant current, each of which is a number
        let weak = Complex64::new(0.1, 0.3);
        let mut too_much = chain(&[weak], &[1.7e308]);
        too_much.i_sched = vec![Complex64::ZERO, Complex64::new(-1.7e308, 0.0)];
        let overloaded = chain(&[weak], &[60.0]);
        for (feeders, row) in [([&too_much, &overloaded], 1), ([&overloaded, &too_much], 2)] {
            let found = of(&from_one_busbar(&feeders.map(Clone::clone)));
            assert_eq!(found.rows, [row]);
            for miss in [found.stuck_at, found.at_start] {
                let bus = row;
                let mismatch_pu = f64::INFINITY;
                assert_eq!(miss, Some(Miss { bus, mismatch_pu }));
            }
            assert_eq!(found.voltages, [Complex64::ONE; 3]);
            assert_eq!((found.solved_in, found.by_continuation), (None, false));
            assert!(!found.out_of_reach);
        }
    }

    #[test]
    fn what_is_told_of_a_part_is_what_solves_it() {
        let (strong, options) = (Complex64::new(0.01, 0.03), NewtonOptions::default());
        // at the start the most is missing at the load of 11.9
        let both = from_one_busbar(&[chain(&[strong], &[11.9]), long_cable()]);
        let found = of(&both);
        assert_eq!((found.solved_in, found.by_continuation), (None, true));
        assert_eq!(found.rows, [2]);
        assert!((found.voltages[2].norm() - 1.0438).abs() < 1e-4);
        let at = |found: &Diagnosis| [found.stuck_at, found.at_start].map(|miss| miss.unwrap().bus);
        assert_eq!(at(&found), [2, 2]);
        // if a continuation of both was what failed it is not told
        let found = diagnose::<DefaultLu>(&both, &parts(&both), &options, true).unwrap();
        assert!(!found.by_continuation);
        assert_eq!(at(&found), [2, 2]);
    }

    #[test]
    fn what_step_control_solves_is_solved() {
        let z = [Complex64::new(0.01, 0.03); 6];
        let found = of(&chain(&z, &[0.05; 6]));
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
            let found = of(&problem);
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

    /// 400 km of cable at 20 kV on 1 MVA, and 2 kW of a constant current.
    fn long_cable() -> PfProblem {
        let (z, half) = (Complex64::new(0.125, 0.11), Complex64::new(0.0, 7.539_822));
        let mut problem = chain(&[z], &[0.0]);
        let own = z.inv() + half;
        let entries = [(0, 0, own), (1, 1, own), (0, 1, -z.inv()), (1, 0, -z.inv())];
        problem.ybus = CscMatrix::from_triplets(2, 2, &entries);
        problem.i_sched = vec![Complex64::ZERO, Complex64::new(-0.002, -0.0004)];
        problem
    }

    #[test]
    fn a_continuation_finds_what_step_control_does_not() {
        let problem = long_cable();
        let found = of(&problem);
        assert_eq!((found.solved_in, found.out_of_reach), (None, false));
        assert!(found.by_continuation);
        assert!((found.voltages[1].norm() - 1.0438).abs() < 1e-4);
        assert_eq!(found.stuck_at.unwrap().bus, 1);
        // which is not tried again where it has been
        let options = NewtonOptions::default();
        let found = diagnose::<DefaultLu>(&problem, &[], &options, true).unwrap();
        assert!(!found.by_continuation && found.voltages[1].norm() < 1e-6);
    }

    #[test]
    fn a_problem_that_cannot_be_started_on_has_no_diagnosis() {
        let mut problem = chain(&[Complex64::new(0.01, 0.03)], &[0.5]);
        problem.v_start[1] = Complex64::new(f64::NAN, 0.0);
        assert_eq!(
            diagnose::<DefaultLu>(&problem, &[], &NewtonOptions::default(), false),
            None
        );
    }
}
