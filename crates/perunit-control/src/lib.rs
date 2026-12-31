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

use std::cell::RefCell;
use std::cmp::{Ordering, Reverse};
use std::collections::{HashMap, HashSet};

use perunit_numeric::{BusType, Complex64, DcProblem, PfProblem};
use perunit_solve::continuation::solve_by_continuation;
use perunit_solve::dc::solve_dc;
use perunit_solve::linear::SparseLu;
use perunit_solve::newton::{self, NewtonError, NewtonOptions, NewtonReport, NewtonSolver};
use perunit_solve::parts::{Part, parts};
use perunit_solve::round_off;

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

/// What there is to know of the machines of a network, besides its
/// [`PfProblem`], to keep them within their reactive limits.
#[derive(Debug, Clone, Copy)]
pub struct ReactiveLimits<'a> {
    /// For every row the lowest and the highest reactive power, per unit,
    /// that the machines there can feed in together, or `None` for a row
    /// without limits. Limits at reference rows are not enforced: something
    /// has to balance the network.
    pub ranges: &'a [Option<(f64, f64)>],
    /// Empty, or for every row `None` or the reactive demand to count there
    /// in place of the scheduled one.
    pub counted: &'a [Option<CountedDemand>],
    /// The linear problem whose solution is the voltage magnitudes a network
    /// has between the rows that hold theirs, as long as nothing is taken
    /// from it. Every solve after a change starts from it: without it only
    /// the row that takes its voltage back starts at the setpoint, and a
    /// neighbour a few metres of cable away where it was.
    pub magnitudes: Option<&'a DcProblem>,
}

/// What there is to say of voltages that solve a power flow.
#[derive(Debug, Clone, PartialEq)]
pub struct Appraisal {
    /// The rows at which they are such that no network is operated at them, in
    /// ascending order: far below the nominal one, or with more than a quarter
    /// of a turn across a branch that ends there. The equations have such
    /// solutions too, beside the one that a network goes to. Far above it goes
    /// where more is fed in than the lines are made for.
    pub odd_rows: Vec<usize>,
    /// The real power lost in the branches, per unit. A line can bring the
    /// same power to its end with little current or with much, and a network
    /// is operated with little.
    pub losses_pu: f64,
    /// The real power fed into the branches at the rows at which more goes in
    /// than comes out, per unit.
    pub fed_in_pu: f64,
}

impl Appraisal {
    /// Whether a network is operated at these voltages.
    pub fn is_normal(&self) -> bool {
        self.odd_rows.is_empty()
    }
}

/// Gives the [`Appraisal`] of voltages, as far as some rows go, which it takes
/// in ascending order: their own voltages, and the branches that end at one of
/// them. The layers below know the branches and what is far.
pub type Appraise<'a> = &'a dyn Fn(&[Complex64], &[usize]) -> Appraisal;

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
    /// The voltages, per unit. Those of the last solve if it did not converge,
    /// or those of the start if its numbers overflowed.
    pub voltages: Vec<Complex64>,
    /// The report of the last solve. With several parts that share nothing but
    /// reference rows it has converged if those of all did, and has the most
    /// steps and the largest mismatch of all, or of those that did not.
    pub report: NewtonReport,
    /// If it did not converge: the parts that are not solved, of a network of
    /// several.
    pub unsolved: Vec<Part>,
    /// Newton steps of all solves together: with several parts that share
    /// nothing but reference rows, of the one that took the most, among those
    /// that are not solved if there are any.
    pub iterations: usize,
    /// How many power flows were solved, or tried, for all parts together.
    pub solves: usize,
    /// Whether it may be a solution that the network is not operated at
    /// ([`NewtonSolver::is_in_doubt`]).
    pub in_doubt: bool,
    /// The rows held at a limit in the end.
    pub limited: Vec<Limited>,
    /// Those among them whose voltage is on the wrong side of the setpoint
    /// for the limit they are held at. With [`HeldRows::Return`] there are
    /// none unless the network has no solution, or none that was found, in
    /// which they hold their voltage; not looked for with
    /// [`HeldRows::Stay`].
    pub against_setpoint: Vec<usize>,
}

impl LimitedSolution {
    /// The power flow that this is a solution of, with the rows that are held at
    /// a limit feeding that in and leaving their voltage to the others.
    pub fn of_problem(&self, problem: &PfProblem) -> PfProblem {
        let mut held = problem.clone();
        for limited in &self.limited {
            held.bus_types[limited.row] = BusType::Pq;
            held.s_sched[limited.row].im += limited.q_pu;
        }
        held
    }
}

/// By how much a voltage has to be beyond its setpoint, per unit, for a row
/// held at a limit to take it back whatever that means for its reactive
/// power. One that is closer takes it back if that changes its reactive power
/// by more than the solution is uncertain by ([`Solves::changes_much`]).
const BEYOND_SETPOINT_PU: f64 = 1e-7;

/// The share of the real power fed in that a network in operation does not
/// lose in its branches.
const MUCH_LOST: f64 = 0.1;

/// Of how many machines at most it is asked whether their voltages rise with
/// their reactive power. Every one takes a solution of the linear equations,
/// so that all the thousands of a large network would take longer than its
/// power flow.
const MOST_SLOPES: usize = 300;

/// How often in a row a change of all rows that are astray may leave no fewer
/// astray than the best state so far, before single rows are changed.
const PATIENCE: usize = 3;

/// After how many solves the search for a state every controller would leave
/// ends, and after how many in a row that left no fewer rows astray.
const SOLVES: usize = 100;
const WITHOUT_PROGRESS: usize = 30;

/// Solves `problem`, holding the reactive power that the machines of every
/// voltage-controlled row feed in within `limits`.
///
/// The power flow is solved; every voltage-controlled row whose machines
/// would have to exceed a limit gives up its voltage and feeds in the limit
/// instead; the power flow is solved again, until no row exceeds a limit. A
/// row is held as soon as it is beyond a limit at all, by however little, if
/// it is by more than rounding ([`perunit_solve::round_off`]). That is all
/// with [`HeldRows::Stay`].
///
/// All rows beyond a limit are held at once, so some are held only because
/// others were still asking for what they do not have. With
/// [`HeldRows::Return`] a row whose voltage is on the wrong side of its
/// setpoint for the limit it is held at takes its voltage back, and the
/// result meets, at every row, one of three conditions: the voltage is at the
/// setpoint and the reactive power within the limits; the reactive power is
/// at its highest and the voltage not above the setpoint; or it is at its
/// lowest and the voltage not below. A voltage is at the setpoint if it is
/// within 1e-7 per unit of it and to have it there exactly would change the
/// reactive power by no more than the solution is uncertain by: over a bus
/// coupler of 0.1 milliohm at 380 kV that voltage drives 140 MVA.
///
/// This is a complementarity problem, and what looks for its solution is
/// block principal pivoting (J. J. Júdice and F. M. Pires, Computers &
/// Operations Research 21, 1994, 587-596), with a power flow where they
/// solve a linear system. After every solve all rows that are astray, beyond
/// a limit or on the wrong side of the setpoint, change at once. If that
/// leaves no fewer of them astray for a while, or leads to no solution, half
/// of them change, and so on down to a single one. No set of held rows is
/// solved twice, so this ends.
///
/// The search begins with all voltages held. If they cannot be, or if nothing
/// is found from there, it begins with none held, and machines go to a limit
/// that some of them may be able to do without; where that has no solution,
/// they hold their voltage instead. Then with all machines at their highest
/// reactive power, which is what a network near the most its lines can carry
/// needs, and with all at their lowest. At last all of them follow their
/// voltage: they feed in the more the further it is below the setpoint, and
/// take in the more the further it is above. That leads to states in which
/// one machine holds its voltage only because the next one takes in its most.
///
/// A limit can be a number that nobody means: in many tables 9999 Mvar stand
/// for none. One that the branches at the row cannot carry at voltages at
/// which a network is operated is not taken for a limit here, only where a
/// machine is found beyond it.
///
/// The voltage of a reference row is given, so that what hangs on it on one
/// side does not act on the other. So every part of the network that shares
/// nothing but reference rows with the rest is a power flow of its own, and
/// has the state that it has alone. In one search for all of them a beginning
/// that leads nowhere for one part would lead nowhere for the others, and what
/// a weak feeder loses would not be seen beside a large network.
///
/// If no beginning leads to a state at which a network is operated, the
/// injections are raised step by step in each of them
/// ([`solve_by_continuation`]), and the search goes on from there, until one
/// leads to a state that no controller would leave. That takes many solves, so
/// it is the last that is tried. It arrives where a load of constant current
/// behind a long cable takes its voltage to nothing from every start.
///
/// Near the most that lines can carry a power flow has two solutions, and a
/// network is operated at the one with the smaller losses. So from the second
/// beginning on each solution is compared with the one from another start, and
/// the solver controls its steps ([`NewtonSolver::solve_damped`]). A solution
/// at which no network is operated ([`Appraisal::is_normal`]) is gone past like
/// one that some controller would leave. That does not count rows at which the
/// voltages are odd before anything is taken from the network: there it is the
/// data that make them so. A solution [beyond](perunit_solve::beyond) a limit
/// of the network itself, at which a machine falls out of step or a voltage
/// collapses, is gone past too.
///
/// More than one state can meet the conditions. Along lines with much more
/// resistance than reactance the voltage at the end rises with the reactive
/// power fed in there up to a point, and falls beyond it: there the losses
/// take more than the reactive power gives. So a machine that would hold its
/// voltage with little reactive power can be found at its highest with the
/// voltage far below the setpoint, and one that holds it can do so with much
/// more than it needs. The search ends only at a state that is beyond doubt:
/// the voltages at the machines at a limit, and at those that were at one on
/// the way, rise with their reactive power, whatever the others among them do.
/// For that it is enough that the symmetric part of the matrix of the slopes,
/// of all these voltages against all these reactive powers, is positive
/// definite. If it is not, the search goes on with those at which the voltage
/// falls: they hold it, or begin again with the least that they can feed in.
/// Where more than a tenth of the real power is lost the voltages at all
/// machines have to rise so; of more than 300 machines that is asked of the
/// 300 furthest from their setpoints. Of all states that were found in the end
/// the result is the one with the smallest losses, be it in doubt or not. A
/// power flow whose voltages can all be held within the limits is its own
/// result, whatever they do, if a network is operated at it.
///
/// Two solutions with little and with much reactive power there can also be
/// for the same machines at a limit, where another one holds its voltage. So
/// if voltages fall, or more than that tenth is lost, what a continuation in
/// the load level comes to ([`solve_by_continuation`]) is compared with the
/// solution, and the one with the smaller losses goes on. With that one a
/// machine can be beyond a limit where the other one meets the conditions. So
/// the other one is kept, and is the result if no better state is found.
///
/// Losses do not always tell. At the end of a line a machine can feed in the
/// same real power at two angles, with the same voltage and other losses, and
/// where two of them are past the top of their power-angle curves these can be
/// the smaller ones. So every solution beyond a limit of the network is
/// compared with the continuation too, and one that no controller would leave
/// if a machine is past the top of its own curve
/// ([`NewtonSolver::past_the_top`]). If the continuation comes to another one
/// before any limit of the network, that one goes on, whatever its losses are.
///
/// If no state is found that meets the conditions at every row and is normal,
/// the result is the best that the search came past in which no row is beyond a
/// reactive limit: a normal one if there was any, or else one before any limit
/// of the network, or else one beyond it, of which `in_doubt` tells. Of several
/// it is the one in which the voltages that are on the wrong side of their
/// setpoint are so by the least, all together. Their rows are named in
/// `against_setpoint`. What it came to from all machines at one end of their
/// range does not count: there is nearly always such a solution, and it says
/// nothing. If there was none the power flow is not solved.
///
/// `problem` itself is not changed: its schedule stays the one without
/// limits, so that what the machines feed in can be read from the voltages
/// returned.
///
/// # Errors
///
/// Whatever the Newton solver reports. Not converging is not an error; see
/// `report.converged`.
///
/// # Panics
///
/// Panics if `limits.ranges` does not have one entry per row, or
/// `limits.counted` is neither empty nor has one.
pub fn solve_with_reactive_limits<L: SparseLu>(
    problem: &PfProblem,
    limits: &ReactiveLimits<'_>,
    held_rows: HeldRows,
    options: &NewtonOptions,
    appraise: Appraise<'_>,
) -> Result<LimitedSolution, NewtonError> {
    let n = problem.n_bus();
    assert_eq!(limits.ranges.len(), n, "one entry per row");
    assert!(
        limits.counted.is_empty() || limits.counted.len() == n,
        "no entries or one per row"
    );
    newton::check(problem)?;
    let together = || Solves::new(problem, limits, options, appraise).end::<L>(held_rows);
    let by_parts = || {
        let parts = parts(problem);
        (parts.len() > 1).then(|| {
            part_by_part::<L>(
                parts,
                &problem.v_start,
                limits,
                held_rows,
                options,
                appraise,
            )
        })
    };
    match held_rows {
        HeldRows::Return => by_parts().unwrap_or_else(together),
        // pandapower solves the network as a whole
        HeldRows::Stay => {
            let mut found = together()?;
            if !found.report.converged
                && let Some(Ok(each)) = by_parts()
            {
                found.unsolved = each.unsolved;
            }
            Ok(found)
        }
    }
}

/// What the parts of a network come to, each by itself. If the power flow of
/// one of them is not solved that of the network is not.
fn part_by_part<L: SparseLu>(
    parts: Vec<Part>,
    v_start: &[Complex64],
    limits: &ReactiveLimits<'_>,
    held_rows: HeldRows,
    options: &NewtonOptions,
    appraise: Appraise<'_>,
) -> Result<LimitedSolution, NewtonError> {
    let mut all = LimitedSolution {
        voltages: v_start.to_vec(),
        report: NewtonReport {
            converged: true,
            iterations: 0,
            mismatch_pu: 0.0,
        },
        unsolved: Vec::new(),
        iterations: 0,
        solves: 0,
        in_doubt: false,
        limited: Vec::new(),
        against_setpoint: Vec::new(),
    };
    let whole = RefCell::new(v_start.to_vec());
    for part in parts {
        let its_own = part.its_own();
        let of_part = |v: &[Complex64], _: &[usize]| {
            let mut whole = whole.borrow_mut();
            for (&row, &v) in part.rows.iter().zip(v) {
                whole[row] = v;
            }
            let mut there = appraise(&whole, &its_own);
            for row in &mut there.odd_rows {
                *row = (part.rows.binary_search(row)).expect("it is asked about its own rows");
            }
            there
        };
        let magnitudes = limits.magnitudes.map(|whole| DcProblem {
            b: part.of_matrix(&whole.b),
            p: part.of_rows(&whole.p),
            reference: part.of_rows(&whole.reference),
        });
        let limits = ReactiveLimits {
            ranges: &part.of_rows(limits.ranges),
            counted: &part.of_rows(limits.counted),
            magnitudes: magnitudes.as_ref(),
        };
        let found = Solves::new(&part.problem, &limits, options, &of_part).end::<L>(held_rows);
        let found = found.map_err(|err| err.at(|row| part.rows[row]))?;
        for (&row, v) in part.rows.iter().zip(found.voltages) {
            all.voltages[row] = v;
        }
        all.solves += found.solves;
        all.in_doubt |= found.in_doubt;
        let held = found.limited.into_iter();
        all.limited.extend(held.map(|limited| Limited {
            row: part.rows[limited.row],
            ..limited
        }));
        let against = found.against_setpoint.into_iter();
        all.against_setpoint
            .extend(against.map(|row| part.rows[row]));
        let (report, of_part) = (&mut all.report, found.report);
        if report.converged && !of_part.converged {
            // how far it came is for those to say that are not solved
            (*report, all.iterations) = (of_part, found.iterations);
        } else if report.converged == of_part.converged {
            report.iterations = report.iterations.max(of_part.iterations);
            report.mismatch_pu = report.mismatch_pu.max(of_part.mismatch_pu);
            all.iterations = all.iterations.max(found.iterations);
        }
        if !of_part.converged {
            all.unsolved.push(part);
        }
    }
    all.limited.sort_unstable_by_key(|limited| limited.row);
    Ok(all)
}

/// What the machines of a row do.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
enum Does {
    /// They hold their voltage, or there are none that could.
    Hold,
    /// They feed in their lowest reactive power.
    Lowest,
    /// They feed in their highest reactive power.
    Highest,
    /// They feed in what is nearest to nothing in their range: something to
    /// begin with, where no solution is found with all voltages held.
    Least,
    /// They feed in the more the further their voltage is below the setpoint,
    /// and take in the more the further it is above ([`Solves::droop`]):
    /// something to begin with too. What they come to feed in tells which of
    /// them can hold their voltage, and which end at one limit or the other.
    Droop,
}

/// Voltages that solve a power flow.
#[derive(Debug, Clone)]
struct Solution {
    voltages: Vec<Complex64>,
    report: NewtonReport,
    appraisal: Appraisal,
    /// Whether it is [beyond](perunit_solve::beyond) a limit of the network
    /// with the machines doing what they do.
    is_beyond: bool,
    /// Whether a machine that holds its voltage is past the top of its own
    /// power-angle curve ([`NewtonSolver::past_the_top`]), and it is not known
    /// yet where a continuation leads to ([`Solves::continued`]).
    is_past_a_top: bool,
}

impl Solution {
    /// Whether a network is operated at it, as far as can be told from it alone.
    fn is_normal(&self) -> bool {
        self.appraisal.is_normal() && !self.is_beyond
    }

    /// What counts before the losses: whether a network is operated at it, and
    /// if not, whether it comes to it at least before any limit.
    fn standing(&self) -> (bool, bool) {
        (self.is_normal(), !self.is_beyond)
    }

    /// Whether a network is operated at it rather than at the other one.
    fn is_better_than(&self, other: &Self) -> bool {
        let of = |solution: &Self| (solution.standing(), -solution.appraisal.losses_pu);
        of(self) > of(other)
    }

    /// Whether it is another solution than this one, and not the same at the
    /// other end of the tolerance.
    fn is_not(&self, other: &Self) -> bool {
        const APART_PU: f64 = 3e-3;
        let mut pairs = self.voltages.iter().zip(&other.voltages);
        pairs.any(|(a, b)| (a - b).norm() > APART_PU)
    }

    /// Whether it is another solution than this one, with the smaller losses.
    fn loses_less_than(&self, other: &Self) -> bool {
        let [less, more] = [self, other].map(|solution| solution.appraisal.losses_pu);
        more - less > 1e-6 * more.abs()
    }

    /// Whether more of the real power is lost than in a network in operation.
    fn loses_much(&self) -> bool {
        self.appraisal.losses_pu > MUCH_LOST * self.appraisal.fed_in_pu
    }
}

/// A solution, and the rows at which a voltage controller would not leave it.
#[derive(Debug)]
struct State {
    /// What the machines do, for every row.
    does: Vec<Does>,
    solution: Solution,
    /// The rows furthest from where they would be first.
    astray: Vec<Astray>,
    /// If there are none: those that may do with less reactive power, or
    /// come nearer to their setpoint with it ([`Solves::falling`]).
    falling: Vec<Astray>,
}

/// A row that does not stay with what it does: one beyond a limit, or held at
/// one with the voltage on the wrong side.
#[derive(Debug, Clone, Copy)]
struct Astray {
    row: usize,
    /// What its machines would do.
    would: Does,
    /// What else they can do, where that leads no further.
    or_else: Does,
    /// By how much it is off, as a voltage per unit.
    by_pu: f64,
}

impl Astray {
    /// One with nothing else to do.
    fn new(row: usize, would: Does, by_pu: f64) -> Self {
        Self {
            row,
            would,
            or_else: would,
            by_pu,
        }
    }
}

impl State {
    /// What is done when some of the rows do something else.
    fn changed(&self, rows: &[Astray], to: impl Fn(&Astray) -> Does) -> Vec<Does> {
        let mut does = self.does.clone();
        for astray in rows {
            does[astray.row] = to(astray);
        }
        does
    }

    /// Whether every row holds its voltage or is held at a limit, and none
    /// is beyond one.
    fn within_limits(&self) -> bool {
        let is_to_begin_with = |does: &Does| matches!(does, Does::Least | Does::Droop);
        !self.does.iter().any(is_to_begin_with)
            && self.astray.iter().all(|astray| astray.would == Does::Hold)
    }

    /// Whether this is what is looked for: no controller would leave it, and
    /// a network is operated at its voltages, or would be but for its data.
    fn suits(&self) -> bool {
        self.astray.is_empty() && self.solution.is_normal()
    }

    /// By how much the rows are astray, all together.
    fn off_by(&self) -> f64 {
        self.astray.iter().map(|astray| astray.by_pu).sum()
    }
}

/// The solves of one power flow with reactive limits.
struct Solves<'a> {
    problem: &'a PfProblem,
    limits: &'a ReactiveLimits<'a>,
    options: &'a NewtonOptions,
    appraise: Appraise<'a>,
    /// Every row.
    everywhere: Vec<usize>,
    /// The rows at which the data make the voltages odd, once that was asked
    /// for ([`Solves::odd_without_load`]).
    odd_without_load: Option<Vec<usize>>,
    /// The problem with the rows held that are held now.
    current: PfProblem,
    /// [`ReactiveLimits::magnitudes`], for the rows that hold their voltage
    /// now.
    spread: Option<DcProblem>,
    iterations: usize,
    count: usize,
    /// Whether the solutions from all starts are compared: if nothing was
    /// found from the first beginning, or a state that may not be the right
    /// one.
    is_hard: bool,
    /// The rows whose machines were at a limit since the search began.
    were_at_limit: Vec<bool>,
    /// What a continuation came to, where one was made, by what the machines
    /// do ([`Solves::continued`]).
    continued: HashMap<Vec<Does>, Option<Solution>>,
    /// The best state that was gone past although no controller would leave
    /// it: there is another solution for what its machines do, with smaller
    /// losses, but with that one a machine can be beyond a limit. So it is a
    /// result if nothing better is found.
    aside: Option<State>,
    /// For every row the sum of the magnitudes of its admittances.
    admittances: Vec<f64>,
}

impl<'a> Solves<'a> {
    fn new(
        problem: &'a PfProblem,
        limits: &'a ReactiveLimits<'a>,
        options: &'a NewtonOptions,
        appraise: Appraise<'a>,
    ) -> Self {
        let mut admittances = vec![0.0; problem.n_bus()];
        for (&row, y) in problem.ybus.row_idx().iter().zip(problem.ybus.values()) {
            admittances[row] += y.norm();
        }
        Self {
            problem,
            limits,
            options,
            appraise,
            everywhere: (0..problem.n_bus()).collect(),
            odd_without_load: None,
            current: problem.clone(),
            spread: limits.magnitudes.cloned(),
            iterations: 0,
            count: 0,
            is_hard: false,
            were_at_limit: vec![false; problem.n_bus()],
            continued: HashMap::new(),
            aside: None,
            admittances,
        }
    }

    fn solve<L: SparseLu>(&mut self) -> Result<(NewtonSolver<L>, NewtonReport), NewtonError> {
        self.count += 1;
        let mut solver: NewtonSolver<L> = NewtonSolver::new(&self.current)?;
        let report = if self.is_hard {
            solver.solve_damped(&self.current, self.options)?
        } else {
            solver.solve(&self.current, self.options)?
        };
        self.iterations += report.iterations;
        Ok((solver, report))
    }

    /// What such a solve ended at.
    fn ended<L: SparseLu>(&mut self, solver: &NewtonSolver<L>, report: NewtonReport) -> Solution {
        Solution {
            appraisal: self.appraisal::<L>(solver.voltages()),
            voltages: solver.voltages().to_vec(),
            report,
            is_beyond: solver.is_beyond_a_limit(&self.current),
            is_past_a_top: !solver.past_the_top(&self.current).is_empty(),
        }
    }

    /// The [`Appraisal`] of voltages. Rows at which they are odd before
    /// anything is taken from the network do not count as such: there is
    /// nothing else to look for.
    fn appraisal<L: SparseLu>(&mut self, voltages: &[Complex64]) -> Appraisal {
        let mut there = (self.appraise)(voltages, &self.everywhere);
        if !there.is_normal() {
            let by_data = self.odd_without_load::<L>();
            (there.odd_rows).retain(|row| by_data.binary_search(row).is_err());
        }
        there
    }

    /// The rows at which no network is operated before anything is taken from
    /// it. The data make them so, the nominal voltage of a bus, say.
    fn odd_without_load<L: SparseLu>(&mut self) -> &[usize] {
        if self.odd_without_load.is_none() {
            let problem = self.problem;
            let now = self.current.bus_types.clone();
            self.current.bus_types.clone_from(&problem.bus_types);
            let magnitudes = self.spread::<L>(|row| problem.v_start[row].norm());
            self.current.bus_types = now;
            let mut v = problem.v_start.clone();
            for (v, magnitude) in v.iter_mut().zip(magnitudes.into_iter().flatten()) {
                *v = Complex64::from_polar(magnitude, v.arg());
            }
            self.odd_without_load = Some((self.appraise)(&v, &self.everywhere).odd_rows);
        }
        self.odd_without_load.as_deref().unwrap_or_default()
    }

    /// Has the machines of a row give up their voltage and feed in `q_pu`.
    fn hold(&mut self, row: usize, q_pu: f64) {
        self.current.bus_types[row] = BusType::Pq;
        self.current.s_sched[row].im = self.problem.s_sched[row].im + q_pu;
    }

    /// The limits of a row that holds a voltage as long as they let it.
    fn range(&self, row: usize) -> Option<(f64, f64)> {
        self.limits.ranges[row].filter(|_| self.problem.bus_types[row] == BusType::Pv)
    }

    /// What the machines of a row feed in per unit, unless they hold their
    /// voltage or follow it.
    fn fed_in(&self, row: usize, does: Does) -> Option<f64> {
        let (low, high) = self.range(row)?;
        match does {
            Does::Hold | Does::Droop => None,
            Does::Lowest => Some(low),
            Does::Highest => Some(high),
            Does::Least => Some(high.min(low.max(0.0))),
        }
    }

    /// With a droop: how much less the machines of a row feed in if the
    /// voltage there is higher, per unit of both. It is all that their limits
    /// let them at 5 % beside the setpoint, but no more than what the branches
    /// there take for it, and that where the limits are out of reach.
    fn droop(&self, row: usize) -> f64 {
        const ALL_AT_PU: f64 = 0.05;
        let (low, high) = self.range(row).unwrap_or_default();
        let limits = [low, high].into_iter();
        let limits = limits.filter(|&q_pu| self.is_in_reach(row, q_pu));
        let largest = limits.map(f64::abs).fold(0.0, f64::max);
        let stiffness = self.admittances[row];
        if largest > 0.0 {
            stiffness.min(largest / ALL_AT_PU)
        } else {
            stiffness
        }
    }

    /// What the power flow comes to. One whose numbers overflowed did not
    /// converge.
    fn end<L: SparseLu>(mut self, held_rows: HeldRows) -> Result<LimitedSolution, NewtonError> {
        let state = match held_rows {
            HeldRows::Return => self.until_none_is_astray::<L>(),
            HeldRows::Stay => self.until_none_exceeds::<L>(),
        };
        match state {
            Err(NewtonError::Diverged { iteration }) => Ok(LimitedSolution {
                voltages: self.problem.v_start.clone(),
                report: NewtonReport {
                    converged: false,
                    iterations: iteration,
                    mismatch_pu: f64::INFINITY,
                },
                unsolved: Vec::new(),
                iterations: self.iterations + iteration,
                solves: self.count,
                in_doubt: false,
                limited: Vec::new(),
                against_setpoint: Vec::new(),
            }),
            state => Ok(self.end_with(state?)),
        }
    }

    /// What there is to tell of a search that ended with this state.
    fn end_with(&self, state: State) -> LimitedSolution {
        LimitedSolution {
            report: state.solution.report,
            unsolved: Vec::new(),
            iterations: self.iterations,
            solves: self.count,
            in_doubt: state.solution.is_beyond || state.solution.is_past_a_top,
            limited: self.limited(&state.does),
            against_setpoint: state.astray.iter().map(|astray| astray.row).collect(),
            voltages: state.solution.voltages,
        }
    }

    /// The rows held at a limit.
    fn limited(&self, does: &[Does]) -> Vec<Limited> {
        let held = |(row, &does): (usize, &Does)| {
            self.fed_in(row, does).map(|q_pu| Limited {
                row,
                q_pu,
                at_highest: does == Does::Highest,
            })
        };
        does.iter().enumerate().filter_map(held).collect()
    }

    /// Solves, holds every row that exceeds a limit, and solves again from
    /// the voltages just found, whether that is a solution or not, until none
    /// does. This is pandapower's way. What may be astray in the end is not
    /// looked for.
    fn until_none_exceeds<L: SparseLu>(&mut self) -> Result<State, NewtonError> {
        self.current.clone_from(self.problem);
        let mut does = vec![Does::Hold; self.problem.n_bus()];
        loop {
            let (solver, report) = self.solve::<L>()?;
            let exceeding = self.exceeding(&does, solver.voltages());
            if exceeding.is_empty() {
                return Ok(State {
                    does,
                    solution: self.ended(&solver, report),
                    astray: Vec::new(),
                    falling: Vec::new(),
                });
            }
            for (row, limit, _) in exceeding {
                does[row] = limit;
                let q_pu = self.fed_in(row, limit).expect("it has limits");
                self.hold(row, q_pu);
            }
            self.current.v_start = solver.voltages().to_vec();
        }
    }

    fn until_none_is_astray<L: SparseLu>(&mut self) -> Result<State, NewtonError> {
        let mut seen = HashSet::new();
        let mut beginnings: Vec<(Does, Vec<Does>)> = Vec::new();
        for all in [
            Does::Hold,
            Does::Least,
            Does::Highest,
            Does::Lowest,
            Does::Droop,
        ] {
            let does = self.all_do(all);
            if beginnings.iter().all(|(_, other)| *other != does) {
                beginnings.push((all, does));
            }
        }
        let from_a_start = beginnings.iter().map(|beginning| (false, beginning));
        let by_raising = beginnings.iter().map(|beginning| (true, beginning));
        // the best that can stand for a result
        let mut best: Option<State> = None;
        for (at, (is_raised, (all, does))) in from_a_start.chain(by_raising).enumerate() {
            // Raising takes many solves. It is not begun if a network is
            // operated at the best that there is, whether that suits the
            // controllers or not, and goes on until something does.
            let is_first = at == beginnings.len();
            let is_enough = |state: &State| state.suits() || is_first && state.solution.is_normal();
            if is_raised && (best.iter().chain(&self.aside)).any(is_enough) {
                break;
            }
            if at > 0 {
                self.compare_starts(&mut seen);
            }
            let first = if is_raised {
                let solution = self.raised::<L>(does);
                solution.map(|solution| self.state_with::<L>(does.clone(), solution))
            } else {
                self.state::<L>(does.clone(), None)
            };
            let Some(first) = first else {
                continue;
            };
            // With all machines at a limit that many of them would leave there
            // is nearly always a solution. It is a way to look for a state
            // that none would leave, and no result.
            let counts = !matches!(all, Does::Highest | Does::Lowest);
            let found = self.search::<L>(first, &mut seen);
            let is_beyond_doubt =
                (found.as_ref()).is_some_and(|found| found.falling.is_empty() && found.suits());
            best = better(
                best,
                found.filter(|found| counts || found.astray.is_empty()),
            );
            if is_beyond_doubt {
                break;
            }
        }
        if let Some(best) = better(best, self.aside.take()) {
            return Ok(best);
        }
        let mut last = self.until_none_exceeds::<L>()?;
        if !last.solution.report.converged {
            return Ok(last);
        }
        last.astray = self.astray::<L>(&last.does, &last.solution);
        let found = self.search::<L>(last, &mut seen);
        Ok(found.expect("no row was beyond a limit in the first state"))
    }

    /// From now on the solutions from all starts are compared, also of what
    /// was solved from one of them only.
    fn compare_starts(&mut self, seen: &mut HashSet<Vec<Does>>) {
        if !self.is_hard {
            self.is_hard = true;
            seen.clear();
        }
    }

    /// Whether the branches at a row can carry what is left of this reactive
    /// power of its machines, at voltages at which a network is operated. If
    /// not, there is no such state with the machines at it.
    fn is_in_reach(&self, row: usize, q_pu: f64) -> bool {
        /// Voltages above this are none to reckon with.
        const HIGHEST_PU: f64 = 1.5;
        let per_volt = (self.problem.i_sched.get(row)).map_or(0.0, |per_volt| per_volt.im.abs());
        let left = (self.problem.s_sched[row].im + q_pu).abs();
        left <= HIGHEST_PU * (HIGHEST_PU * self.admittances[row] + per_volt)
    }

    /// Every machine with limits does the same.
    fn all_do(&self, does: Does) -> Vec<Does> {
        let does_it = |row| match self.range(row) {
            // nothing to hold a voltage with
            Some((low, high)) if low >= high => Does::Highest,
            // no limit to be at
            Some((_, high)) if does == Does::Highest && !self.is_in_reach(row, high) => Does::Hold,
            Some((low, _)) if does == Does::Lowest && !self.is_in_reach(row, low) => Does::Hold,
            Some(_) => does,
            None => Does::Hold,
        };
        (0..self.problem.n_bus()).map(does_it).collect()
    }

    /// Looks for a state that no controller would leave, from `first` on, and
    /// gives that, or else the best that can stand for a result.
    fn search<L: SparseLu>(
        &mut self,
        first: State,
        seen: &mut HashSet<Vec<Does>>,
    ) -> Option<State> {
        seen.insert(first.does.clone());
        self.were_at_limit.fill(false);
        let begun = self.count;
        let (mut fewest, mut patience, mut enough) = (usize::MAX, PATIENCE, 0);
        let mut is_doubtful = false;
        // From another beginning there may be another solution for what was
        // done at voltages at which no network is operated.
        let mut odd = Vec::new();
        // the states on the way, each with some rows changed in the one before
        let mut way = vec![first];
        let mut best: Option<State> = None;
        let found = loop {
            let Some(state) = way.last_mut() else {
                break best;
            };
            // Beyond a limit of the network it is no use to see what the
            // machines would do.
            let mut is_in_doubt =
                state.solution.is_beyond || state.astray.is_empty() && state.solution.is_past_a_top;
            if state.suits() {
                state.falling = self.falling::<L>(state);
                is_in_doubt |= !state.falling.is_empty()
                    || self.any_at_a_limit(&state.does) && state.solution.loses_much();
            }
            if is_in_doubt && let Some(better) = self.continued::<L>(state) {
                let before = std::mem::replace(state, better);
                self.put_aside(before);
                continue;
            }
            if state.suits() {
                if state.falling.is_empty() {
                    break way.pop();
                }
                if !is_doubtful {
                    is_doubtful = true;
                    fewest = usize::MAX;
                    self.compare_starts(seen);
                    seen.insert(state.does.clone());
                }
            }
            if !state.solution.is_normal() {
                odd.push(state.does.clone());
            }
            let left = state.astray.len().max(state.falling.len());
            if (1..fewest).contains(&left) {
                (fewest, patience) = (left, PATIENCE);
                enough = (begun + SOLVES).min(self.count + WITHOUT_PROGRESS);
            } else {
                patience = patience.saturating_sub(1);
            }
            if self.count >= enough {
                break way.into_iter().map(Some).fold(best, better);
            }
            match self.next::<L>(state, patience > 0, seen, enough) {
                Some(next) => way.push(next),
                // back to the one before, which may have other ways on
                None => best = better(best, way.pop()),
            }
        };
        for does in &odd {
            seen.remove(does);
        }
        found
    }

    /// Keeps a state that the search goes past, if no controller would leave
    /// it and a network is operated at it.
    fn put_aside(&mut self, state: State) {
        if state.suits() && state.within_limits() {
            self.aside = better(self.aside.take(), Some(state));
        }
    }

    /// A state in which some of the rows that are astray in `state`, or at
    /// which the voltage falls if none is, do what they would: all of them if
    /// `together`, else half of them, and so on down to a single one. `None`
    /// if that leads to none that was not there before, with `enough` solves
    /// in all.
    fn next<L: SparseLu>(
        &mut self,
        state: &State,
        together: bool,
        seen: &mut HashSet<Vec<Does>>,
        enough: usize,
    ) -> Option<State> {
        let all = match &state.astray[..] {
            [] => &state.falling[..],
            astray => astray,
        };
        let mut size = if together { all.len() } else { 1 };
        let mut some = Vec::new();
        while size > 1 {
            some.push(&all[..size]);
            size = size.div_ceil(2);
        }
        for rows in some.into_iter().chain(all.chunks(1)) {
            let would = state.changed(rows, |astray| astray.would);
            let or_else = state.changed(rows, |astray| astray.or_else);
            for does in [would, or_else] {
                if self.count < enough
                    && seen.insert(does.clone())
                    && let Some(next) = self.state::<L>(does, Some(&state.solution.voltages))
                {
                    return Some(next);
                }
            }
        }
        None
    }

    /// Has the machines of every row do this.
    fn all_do_as(&mut self, does: &[Does]) {
        self.current.bus_types.clone_from(&self.problem.bus_types);
        self.current.s_sched.clone_from(&self.problem.s_sched);
        self.current.i_sched.clone_from(&self.problem.i_sched);
        for (row, &does) in does.iter().enumerate() {
            if let Some(q_pu) = self.fed_in(row, does) {
                self.hold(row, q_pu);
            } else if does == Does::Droop {
                self.follow(row);
            }
        }
    }

    /// Has the machines of a row give up their voltage and follow it.
    fn follow(&mut self, row: usize) {
        let droop = self.droop(row);
        self.hold(row, droop * self.problem.v_start[row].norm());
        let per_volt = &mut self.current.i_sched;
        per_volt.resize(self.problem.n_bus(), Complex64::ZERO);
        per_volt[row].im -= droop;
    }

    /// The solution with the machines doing this, if one is found: from the
    /// voltages `from`, or from a start of its own.
    fn state<L: SparseLu>(&mut self, does: Vec<Does>, from: Option<&[Complex64]>) -> Option<State> {
        self.all_do_as(&does);
        for (were, does) in self.were_at_limit.iter_mut().zip(&does) {
            *were |= matches!(does, Does::Lowest | Does::Highest);
        }
        let mut starts = vec![self.start_of_its_own::<L>()];
        if let Some(from) = from {
            starts.push(self.carried_on::<L>(from));
            // the better one last
            if self.mismatch(&starts[0]) < self.mismatch(&starts[1]) {
                starts.swap(0, 1);
            }
        }
        let is_enough = |found: &Solution| found.is_normal();
        let mut found: Option<Solution> = None;
        while (self.is_hard || !found.as_ref().is_some_and(is_enough))
            && let Some(start) = starts.pop()
        {
            let another = self.solution::<L>(start);
            found = self.better_of::<L>(&does, found, another);
        }
        if self.is_hard
            && let Some(start) =
                (found.as_ref()).and_then(|found| self.with_the_least::<L>(&does, &found.voltages))
        {
            let another = self.solution::<L>(start);
            found = self.better_of::<L>(&does, found, another);
        }
        let solution = found?;
        Some(self.state_with::<L>(does, solution))
    }

    /// The better one of two solutions with the machines doing this, if there
    /// are any. If the other one suits every controller it is put aside.
    fn better_of<L: SparseLu>(
        &mut self,
        does: &[Does],
        a: Option<Solution>,
        b: Option<Solution>,
    ) -> Option<Solution> {
        let (a, b) = match (a, b) {
            (Some(a), Some(b)) => (a, b),
            (a, b) => return a.or(b),
        };
        let (better, other) = if b.is_better_than(&a) { (b, a) } else { (a, b) };
        if better.loses_less_than(&other) {
            let other = self.state_with::<L>(does.to_vec(), other);
            self.put_aside(other);
        }
        Some(better)
    }

    /// The machines doing this at that solution.
    fn state_with<L: SparseLu>(&mut self, does: Vec<Does>, solution: Solution) -> State {
        State {
            astray: self.astray::<L>(&does, &solution),
            does,
            solution,
            falling: Vec::new(),
        }
    }

    /// If machines that hold their voltage are beyond a limit at `voltages`:
    /// a start from which they come to hold it with less reactive power, if
    /// they can. It is the voltages with the least that they can feed in.
    fn with_the_least<L: SparseLu>(
        &mut self,
        does: &[Does],
        voltages: &[Complex64],
    ) -> Option<Vec<Complex64>> {
        let beyond = self.exceeding(does, voltages);
        if beyond.is_empty() {
            return None;
        }
        let mut least = does.to_vec();
        for (row, ..) in beyond {
            least[row] = Does::Least;
        }
        self.all_do_as(&least);
        let start = self.start_of_its_own::<L>();
        let found = self.solution::<L>(start);
        self.all_do_as(does);
        Some(self.carried_on::<L>(&found?.voltages))
    }

    /// The state with the solution that a continuation in the load level leads
    /// to for the same machines, if that is another one and the network is
    /// rather operated at it.
    ///
    /// If a machine is past the top of its curve in this one, and that is
    /// another one, this one is taken for one beyond two limits of the network.
    /// It can be the one with the smaller losses: along lines with much
    /// resistance the angle can be the smaller one past the top.
    fn continued<L: SparseLu>(&mut self, state: &mut State) -> Option<State> {
        // without one to compare it with, this one stays in doubt
        let solution = self.raised::<L>(&state.does)?;
        let before = &mut state.solution;
        let is_past_a_top = std::mem::take(&mut before.is_past_a_top);
        before.is_beyond |= is_past_a_top && !solution.is_beyond && solution.is_not(before);
        let is_rather = match solution.standing().cmp(&before.standing()) {
            Ordering::Equal => solution.loses_less_than(before),
            standing => standing == Ordering::Greater,
        };
        is_rather.then(|| self.state_with::<L>(state.does.clone(), solution))
    }

    /// The solution that a continuation in the load level leads to with the
    /// machines doing this. It is made once for what they do.
    fn raised<L: SparseLu>(&mut self, does: &[Does]) -> Option<Solution> {
        self.all_do_as(does);
        if !self.continued.contains_key(does) {
            self.current.v_start = self.start_of_its_own::<L>();
            let reached = solve_by_continuation::<L>(&self.current, self.options).ok();
            let reached = reached.and_then(|reached| {
                self.count += reached.solves;
                self.iterations += reached.iterations;
                reached.reached().then(|| Solution {
                    appraisal: self.appraisal::<L>(&reached.voltages),
                    report: NewtonReport {
                        converged: true,
                        iterations: reached.iterations,
                        mismatch_pu: reached.mismatch_pu,
                    },
                    voltages: reached.voltages,
                    is_beyond: reached.is_beyond,
                    // it is what such a machine is compared with
                    is_past_a_top: false,
                })
            });
            self.continued.insert(does.to_vec(), reached);
        }
        self.continued[does].clone()
    }

    /// By how much the powers at these voltages miss what is scheduled now,
    /// all rows together.
    fn mismatch(&self, voltages: &[Complex64]) -> f64 {
        let problem = &self.current;
        let mut flows = vec![Complex64::ZERO; voltages.len()];
        problem.ybus.mul_vec_into(voltages, &mut flows);
        let at = |row: usize| {
            let (v, flow) = (voltages[row], flows[row]);
            let mut left = v * flow.conj() - problem.s_sched[row];
            if let Some(per_volt) = problem.i_sched.get(row) {
                left -= per_volt * v.norm();
            }
            match problem.bus_types[row] {
                BusType::Ref => 0.0,
                BusType::Pv => left.re.abs(),
                BusType::Pq => left.re.abs() + left.im.abs(),
            }
        };
        (0..voltages.len()).map(at).sum()
    }

    fn solution<L: SparseLu>(&mut self, start: Vec<Complex64>) -> Option<Solution> {
        self.current.v_start = start;
        let (solver, report) = self.solve::<L>().ok()?;
        report.converged.then(|| self.ended(&solver, report))
    }

    /// Empty if the voltages at the machines that are at a limit in this
    /// state, or were since the search began, rise with the reactive power
    /// they feed in, whatever the others among them do. Otherwise those at
    /// which they fall, the fastest first; or all of them, if no voltage falls
    /// unless the others do something else.
    ///
    /// The machines that hold their voltage count too where much of the power
    /// is lost. They do not elsewhere: in large networks there are nearly
    /// always some that together lower each other's voltages, and no other
    /// state. And if none is or was at a limit this is the power flow without
    /// limits, and its result is the one.
    fn falling<L: SparseLu>(&mut self, state: &State) -> Vec<Astray> {
        if !self.any_at_a_limit(&state.does) {
            return Vec::new();
        }
        let mut rows: Vec<usize> = (0..state.does.len())
            .filter(|&row| self.has_a_choice(row))
            .collect();
        if !state.solution.loses_much() {
            rows.retain(|&row| self.is_or_was_at_a_limit(row, &state.does));
        }
        if rows.len() > MOST_SLOPES {
            let setpoint = |row: usize| self.problem.v_start[row].norm();
            let off_by = |&row: &usize| (state.solution.voltages[row].norm() - setpoint(row)).abs();
            rows.sort_by(|a, b| off_by(b).total_cmp(&off_by(a)));
            rows.truncate(MOST_SLOPES);
        }
        let slopes = self.slopes::<L>(state, &rows);
        let Some(slopes) = slopes.filter(|slopes| !is_positive_definite(slopes)) else {
            return Vec::new();
        };
        let own = |k: usize| slopes[k][k];
        let mut order: Vec<usize> = (0..rows.len()).filter(|&k| own(k) <= 0.0).collect();
        if order.is_empty() {
            order.extend(0..rows.len());
        }
        order.sort_by(|&a, &b| own(a).total_cmp(&own(b)));
        let with_less = |k: usize| Astray {
            or_else: Does::Least,
            ..Astray::new(rows[k], Does::Hold, 0.0)
        };
        order.into_iter().map(with_less).collect()
    }

    /// Whether the machines of a row can feed in more or less.
    fn has_a_choice(&self, row: usize) -> bool {
        self.range(row).is_some_and(|(low, high)| low < high)
    }

    /// Whether the machines of a row are at a limit, or were since the search
    /// began.
    fn is_or_was_at_a_limit(&self, row: usize, does: &[Does]) -> bool {
        does[row] != Does::Hold || self.were_at_limit[row]
    }

    /// Whether that is so anywhere for machines that can do something else.
    /// If not, this is the power flow without limits.
    fn any_at_a_limit(&self, does: &[Does]) -> bool {
        let mut rows = 0..does.len();
        rows.any(|row| self.has_a_choice(row) && self.is_or_was_at_a_limit(row, does))
    }

    /// By how much the voltages at `rows` rise with the reactive power fed in
    /// at each of them, a column for each, while no other row does anything
    /// else than in `state`. `None` if that is not to be had.
    fn slopes<L: SparseLu>(&mut self, state: &State, rows: &[usize]) -> Option<Vec<Vec<f64>>> {
        self.all_do_as(&state.does);
        for &row in rows {
            self.current.bus_types[row] = BusType::Pq;
        }
        let mut solver: NewtonSolver<L> = NewtonSolver::new(&self.current).ok()?;
        (solver.jacobian_at(&self.current, &state.solution.voltages)).ok()?;
        solver.linearize(&self.current).ok()?;
        let unknown = |&row: &usize| solver.magnitude_unknown(row);
        let unknowns: Vec<usize> = rows.iter().map(unknown).collect::<Option<_>>()?;
        let n = solver.dimension();
        let factors = solver.linear_solver_mut()?;
        let column = |&fed_in: &usize| {
            let mut change = vec![0.0; n];
            change[fed_in] = 1.0;
            factors.solve_in_place(&mut change).ok()?;
            Some(unknowns.iter().map(|&at| change[at]).collect())
        };
        unknowns.iter().map(column).collect()
    }

    /// The magnitudes at all rows if those that hold their voltage have
    /// `at_row`.
    fn spread<L: SparseLu>(&mut self, at_row: impl Fn(usize) -> f64) -> Option<Vec<f64>> {
        let spread = self.spread.as_mut()?;
        for (row, bus_type) in self.current.bus_types.iter().enumerate() {
            spread.reference[row] = (*bus_type != BusType::Pq).then(|| at_row(row));
        }
        solve_dc::<L>(spread).ok()
    }

    /// Where the solve after a change starts: at the voltages from before,
    /// with the rows that take their voltage back at the setpoint and what
    /// lies around them brought along.
    fn carried_on<L: SparseLu>(&mut self, from: &[Complex64]) -> Vec<Complex64> {
        let problem = self.problem;
        let step = |row: usize| problem.v_start[row].norm() - from[row].norm();
        let mut start = from.to_vec();
        let holds = |row: &usize| self.current.bus_types[*row] == BusType::Pv;
        let holding: Vec<usize> = (0..from.len()).filter(holds).collect();
        if (holding.iter()).any(|&row| step(row).abs() > BEYOND_SETPOINT_PU) {
            let steps = self.spread::<L>(step);
            for (v, step) in start.iter_mut().zip(steps.into_iter().flatten()) {
                *v = Complex64::from_polar((v.norm() + step).max(0.1), v.arg());
            }
        }
        for row in holding {
            start[row] = Complex64::from_polar(problem.v_start[row].norm(), start[row].arg());
        }
        start
    }

    /// The start of the problem, with the magnitudes that belong to the rows
    /// that hold their voltage now if those are not all.
    fn start_of_its_own<L: SparseLu>(&mut self) -> Vec<Complex64> {
        let problem = self.problem;
        let mut start = problem.v_start.clone();
        if self.current.bus_types == problem.bus_types {
            return start;
        }
        let magnitudes = self.spread::<L>(|row| problem.v_start[row].norm());
        for (v, magnitude) in start.iter_mut().zip(magnitudes.into_iter().flatten()) {
            *v = Complex64::from_polar(magnitude, v.arg());
        }
        start
    }

    /// The rows that hold their voltage and whose machines feed in more than
    /// their limits allow, with the limit each exceeds and by how much. A
    /// machine at its limit, as one without a task at a limit of zero, does
    /// not exceed it because of how the last digit was rounded.
    fn exceeding(&self, does: &[Does], voltages: &[Complex64]) -> Vec<(usize, Does, f64)> {
        // What the machines of a row feed in: what the network takes there
        // less what is scheduled there.
        let mut flows = vec![Complex64::ZERO; voltages.len()];
        self.problem.ybus.mul_vec_into(voltages, &mut flows);
        let mut out = Vec::new();
        for (row, (&v, flow)) in voltages.iter().zip(&flows).enumerate() {
            let Some((lowest, highest)) = self.range(row).filter(|_| does[row] == Does::Hold)
            else {
                continue;
            };
            let taken = match self.limits.counted.get(row).copied().flatten() {
                Some(demand) => demand.q_pu + demand.q_per_v2_pu * v.norm_sqr(),
                None => {
                    let mut scheduled = self.problem.s_sched[row].im;
                    if let Some(per_volt) = self.problem.i_sched.get(row) {
                        scheduled += per_volt.im * v.norm();
                    }
                    -scheduled
                }
            };
            let q = (v * flow.conj()).im + taken;
            if q > highest {
                out.push((row, Does::Highest, q - highest));
            } else if q < lowest {
                out.push((row, Does::Lowest, lowest - q));
            }
        }
        let largest = round_off::LARGEST_MVA / self.problem.base_mva;
        if out.iter().any(|&(_, _, by)| by < largest) {
            let rounding = round_off::of_powers(&self.problem.ybus, voltages);
            out.retain(|&(row, _, by)| by > rounding[row].min(largest));
        }
        out
    }

    /// The admittance at a row, all of its branches together, per unit.
    fn admittance_at(&self, row: usize) -> f64 {
        let ybus = &self.problem.ybus;
        let mut own = ybus.col_range(row).filter(|&p| ybus.row_idx()[p] == row);
        let own = own.next().map_or(1.0, |p| ybus.values()[p].norm());
        own.max(f64::MIN_POSITIVE)
    }

    /// Whether the reactive power fed in at a row changes by more than
    /// `uncertain_pu` if the voltage there moves by `by_pu`, while the other
    /// rows go on with what they do in [`Self::current`].
    ///
    /// It is the admittance the network has from there to the rows that hold
    /// their voltage that says so. The one of the branches at the row alone
    /// is larger, much so on a busbar that a coupler joins to one without a
    /// machine, and asked first, since it is there already.
    fn changes_much<L: SparseLu>(&mut self, row: usize, by_pu: f64, uncertain_pu: f64) -> bool {
        let at_most = by_pu * self.admittance_at(row);
        if at_most <= uncertain_pu {
            return false;
        }
        let Some(spread) = self.spread.as_mut() else {
            return true;
        };
        for (row, bus_type) in self.current.bus_types.iter().enumerate() {
            spread.reference[row] = (*bus_type != BusType::Pq).then_some(0.0);
        }
        spread.p[row] = 1.0;
        let moved = solve_dc::<L>(spread);
        spread.p[row] = 0.0;
        moved.is_ok_and(|moved| by_pu > uncertain_pu * moved[row])
    }

    /// The rows at which a voltage controller would not leave this state.
    fn astray<L: SparseLu>(&mut self, does: &[Does], solution: &Solution) -> Vec<Astray> {
        let Solution {
            voltages, report, ..
        } = solution;
        let mut astray: Vec<Astray> = Vec::new();
        for (row, would, by) in self.exceeding(does, voltages) {
            // by about how much this moves the voltage there
            let by_pu = by / self.admittance_at(row);
            astray.push(Astray::new(row, would, by_pu));
        }
        // What the solution misses at all rows together may be missing at one.
        let missing = report.mismatch_pu * voltages.len() as f64;
        let missing = missing.max(self.options.tolerance_pu);
        let mut rounding: Option<Vec<f64>> = None;
        for (row, &does) in does.iter().enumerate() {
            let Some((low, high)) = self.range(row).filter(|(low, high)| low < high) else {
                continue;
            };
            let above = voltages[row].norm() - self.problem.v_start[row].norm();
            // the limit that the voltage would have them go to, but for one
            // that nobody means
            let limit = match above {
                above if above > 0.0 && self.is_in_reach(row, low) => Does::Lowest,
                above if above < 0.0 && self.is_in_reach(row, high) => Does::Highest,
                _ => Does::Hold,
            };
            // those that do something to begin with do not stay with it
            let at_least = above.abs().max(2.0 * BEYOND_SETPOINT_PU);
            let (would, or_else, by_pu) = match does {
                Does::Hold => continue,
                Does::Highest => (Does::Hold, Does::Hold, above),
                Does::Lowest => (Does::Hold, Does::Hold, -above),
                Does::Least => (limit, Does::Hold, at_least),
                Does::Droop => match -above * self.droop(row) {
                    q_pu if q_pu > high => (Does::Highest, Does::Hold, at_least),
                    q_pu if q_pu < low => (Does::Lowest, Does::Hold, at_least),
                    _ => (Does::Hold, limit, at_least),
                },
            };
            let is_astray = by_pu > BEYOND_SETPOINT_PU
                || by_pu * self.admittance_at(row) > missing && {
                    let of_powers = || round_off::of_powers(&self.problem.ybus, voltages);
                    let rounding = rounding.get_or_insert_with(of_powers)[row];
                    self.changes_much::<L>(row, by_pu, missing.max(rounding))
                };
            if is_astray {
                astray.push(Astray {
                    row,
                    would,
                    or_else,
                    by_pu,
                });
            }
        }
        astray.sort_by(|a, b| b.by_pu.total_cmp(&a.by_pu));
        astray
    }
}

/// The one of two states that can better stand for a result, if either can:
/// first by [what counts before the losses](Solution::standing), then the one
/// less astray, and of two that are not the one with the smaller losses.
fn better(a: Option<State>, b: Option<State>) -> Option<State> {
    let [a, b] = [a, b].map(|state| state.filter(State::within_limits));
    match (a, b) {
        (Some(a), Some(b)) => {
            let rank = |state: &State| {
                let solution = &state.solution;
                let losses_pu = solution.appraisal.losses_pu;
                (Reverse(solution.standing()), state.off_by(), losses_pu)
            };
            Some(if rank(&b) < rank(&a) { b } else { a })
        }
        (a, b) => a.or(b),
    }
}

/// Whether the symmetric part of a square matrix, given by its columns, is
/// positive definite, but for a millionth of its diagonal: the slopes at the
/// two ends of a bus coupler are the same up to rounding.
fn is_positive_definite(columns: &[Vec<f64>]) -> bool {
    let n = columns.len();
    // elimination, with what is right of the diagonal only
    let twice_symmetric = |i: usize, j: usize| {
        let sum = columns[i][j] + columns[j][i];
        if i == j { sum * (1.0 + 1e-6) } else { sum }
    };
    let mut rows: Vec<Vec<f64>> = (0..n)
        .map(|i| (0..n).map(|j| twice_symmetric(i, j)).collect())
        .collect();
    for k in 0..n {
        let (done, left) = rows.split_at_mut(k + 1);
        let pivot = &done[k];
        if pivot[k].is_nan() || pivot[k] <= 0.0 {
            return false;
        }
        for (i, row) in (k + 1..n).zip(left) {
            let factor = pivot[i] / pivot[k];
            for j in i..n {
                row[j] -= factor * pivot[j];
            }
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    use perunit_numeric::CscMatrix;
    use perunit_solve::linear::DefaultLu;

    /// A power flow, and the limits of the machines at its rows.
    type WithLimits = (PfProblem, Vec<Option<(f64, f64)>>);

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

    fn solve(
        problem: &PfProblem,
        ranges: &[Option<(f64, f64)>],
        held_rows: HeldRows,
        options: &NewtonOptions,
    ) -> LimitedSolution {
        let magnitudes = magnitudes(problem);
        let limits = ReactiveLimits {
            ranges,
            counted: &[],
            magnitudes: Some(&magnitudes),
        };
        let appraise = |v: &[Complex64], rows: &[usize]| appraisal(problem, v, rows);
        solve_with_reactive_limits::<DefaultLu>(problem, &limits, held_rows, options, &appraise)
            .unwrap()
    }

    /// For a network of series impedances.
    fn appraisal(problem: &PfProblem, v: &[Complex64], rows: &[usize]) -> Appraisal {
        let mut into = vec![0.0; v.len()];
        let mut is_odd: Vec<bool> = v.iter().map(|v| v.norm() < 0.5).collect();
        for (row, column, y) in problem.ybus.entries() {
            if row != column && (rows.contains(&row) || rows.contains(&column)) {
                // what flows into the branch at this end of it
                into[row] += (v[row] * (-y * (v[row] - v[column])).conj()).re;
                is_odd[row] |= (v[row] * v[column].conj()).re < 0.0;
            }
        }
        Appraisal {
            odd_rows: rows.iter().copied().filter(|&row| is_odd[row]).collect(),
            losses_pu: into.iter().sum(),
            fed_in_pu: into.iter().filter(|p| **p > 0.0).sum(),
        }
    }

    fn appraisal_of_all(problem: &PfProblem, v: &[Complex64]) -> Appraisal {
        appraisal(problem, v, &(0..v.len()).collect::<Vec<_>>())
    }

    /// Whether no voltage is below 0.5 per unit, and none turns by more than a
    /// quarter across a branch.
    fn is_usual(problem: &PfProblem, v: &[Complex64]) -> bool {
        appraisal_of_all(problem, v).is_normal()
    }

    fn losses(problem: &PfProblem, v: &[Complex64]) -> f64 {
        appraisal_of_all(problem, v).losses_pu
    }

    /// What `perunit_compile::Compiled::magnitude_problem` gives for a
    /// network without transformer ratios.
    fn magnitudes(problem: &PfProblem) -> DcProblem {
        let n = problem.n_bus();
        let mut entries = Vec::new();
        for column in 0..n {
            for p in problem.ybus.col_range(column) {
                let row = problem.ybus.row_idx()[p];
                if row != column {
                    let y = problem.ybus.values()[p].norm();
                    entries.extend([(row, column, -y), (column, column, y)]);
                }
            }
        }
        let holds = |row: usize| problem.bus_types[row] != BusType::Pq;
        DcProblem {
            b: CscMatrix::from_triplets(n, n, &entries),
            p: vec![0.0; n],
            reference: (0..n)
                .map(|row| holds(row).then(|| problem.v_start[row].norm()))
                .collect(),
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
        let solved = solve(
            &problem,
            &limits,
            HeldRows::Return,
            &NewtonOptions::default(),
        );
        assert!(solved.report.converged && solved.limited.is_empty());
        assert!((solved.voltages[2].norm() - 1.03).abs() < 1e-12);
    }

    #[test]
    fn a_generator_at_its_limit_gives_up_its_voltage() {
        let problem = chain(Complex64::new(0.5, 0.2));
        let free = solve(
            &problem,
            &[None; 3],
            HeldRows::Return,
            &NewtonOptions::default(),
        );
        let wanted = fed_in(&problem, &free.voltages, 2).im;
        assert!(wanted > 0.1);

        let limits = [None, None, Some((-0.05, 0.05))];
        let solved = solve(
            &problem,
            &limits,
            HeldRows::Return,
            &NewtonOptions::default(),
        );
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
        let solved = solve(
            &problem,
            &limits,
            HeldRows::Return,
            &NewtonOptions::default(),
        );
        assert!(solved.limited.is_empty());

        // a limit at the reference row is not enforced
        let limits = [Some((0.0, 0.0)), None, None];
        let solved = solve(
            &problem,
            &limits,
            HeldRows::Return,
            &NewtonOptions::default(),
        );
        assert!(solved.limited.is_empty());
    }

    #[test]
    fn a_machine_that_stands_at_a_limit_is_not_beyond_it_by_rounding() {
        // A machine without power behind a line, at the end of which another
        // one holds the same voltage: nothing flows, and that is its lowest
        // or its highest reactive power. Which side of zero the last digit
        // falls on is nothing to hold it for. Held, it would stay so when the
        // other one gives up its voltage.
        let mut draw = Draw(1);
        for _ in 0..200 {
            let mut problem = chain(Complex64::ZERO);
            let y = Complex64::new(draw.between(0.0, 3.0), -draw.between(1.0, 2e4));
            let setpoint = Complex64::new(draw.between(0.95, 1.1), 0.0);
            problem.ybus = CscMatrix::from_triplets(
                3,
                3,
                &[
                    (0, 0, Complex64::new(1.0, -10.0)),
                    (0, 1, Complex64::new(-1.0, 10.0)),
                    (1, 0, Complex64::new(-1.0, 10.0)),
                    (1, 1, Complex64::new(1.0, -10.0) + y),
                    (1, 2, -y),
                    (2, 1, -y),
                    (2, 2, y),
                ],
            );
            problem.bus_types[1] = BusType::Pv;
            problem.s_sched[1].re = draw.between(-1.0, 1.0);
            problem.s_sched[2].re = 0.0;
            problem.v_start[1] = setpoint;
            problem.v_start[2] = setpoint;
            for range in [(0.0, 0.5), (-0.5, 0.0)] {
                let limits = [None, None, Some(range)];
                for held_rows in [HeldRows::Stay, HeldRows::Return] {
                    let solved = solve(&problem, &limits, held_rows, &NewtonOptions::default());
                    assert!(solved.report.converged && solved.limited.is_empty(), "{y}");
                    assert_eq!(solved.solves, 1);
                }
            }
            // and what is more than rounding is beyond it
            problem.v_start[2] *= 1.0 + 1e-9;
            let limits = [None, None, Some((-0.5, 0.0))];
            let solved = solve(&problem, &limits, HeldRows::Stay, &NewtonOptions::default());
            assert_eq!(solved.limited.len(), 1, "{y}");
        }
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
    fn microgrid(seed: u64) -> WithLimits {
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

    /// The solution of that kind, from these voltages, for one combination of
    /// machines that hold their voltage or stand at either limit: a digit to
    /// the base of three for each.
    fn solution_of(
        combination: usize,
        problem: &PfProblem,
        limits: &[Option<(f64, f64)>],
        from: &[Complex64],
    ) -> Option<Vec<Complex64>> {
        let mut tried = problem.clone();
        for (start, v) in tried.v_start.iter_mut().zip(from) {
            *start = Complex64::from_polar(start.norm(), v.arg());
        }
        let machines = (0..limits.len()).filter_map(|row| limits[row].map(|range| (row, range)));
        for (k, (row, (lowest, highest))) in machines.enumerate() {
            let held = match combination / 3usize.pow(k as u32) % 3 {
                0 => continue,
                1 => lowest,
                _ => highest,
            };
            tried.bus_types[row] = BusType::Pq;
            tried.s_sched[row].im += held;
            tried.v_start[row] = from[row];
        }
        let mut solver: NewtonSolver<DefaultLu> = NewtonSolver::new(&tried).unwrap();
        let report = solver.solve(&tried, &NewtonOptions::default()).ok()?;
        let v = solver.voltages();
        (report.converged
            && v.iter().all(|v| v.norm() > 0.6)
            && as_controllers_have_it(problem, limits, v))
        .then(|| v.to_vec())
    }

    /// How many combinations there are.
    fn combinations(limits: &[Option<(f64, f64)>]) -> usize {
        3usize.pow(limits.iter().flatten().count() as u32)
    }

    /// All solutions of that kind, found by trying every combination.
    fn all_solutions(problem: &PfProblem, limits: &[Option<(f64, f64)>]) -> Vec<Vec<Complex64>> {
        let mut found: Vec<Vec<Complex64>> = Vec::new();
        for combination in 0..combinations(limits) {
            let solution = solution_of(combination, problem, limits, &problem.v_start);
            let is_new = |v: &Vec<Complex64>| {
                (found.iter()).all(|other| largest_difference(other, v) > 1e-6)
            };
            found.extend(solution.filter(is_new));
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
            let ours = solve(&problem, &limits, HeldRows::Return, &options);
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
            let stayed = solve(&problem, &limits, HeldRows::Stay, &options);
            assert!(stayed.report.converged);
            if !as_controllers_have_it(&problem, &limits, &stayed.voltages) {
                otherwise += 1;
            } else {
                assert!(largest_difference(&stayed.voltages, only) < 1e-6);
            }
        }
        // the numbers the M2 report gives (difference 19)
        assert_eq!((otherwise, most_steps), (130, 20));
    }

    /// A 110 kV source at 1 p.u., a transformer of 40 MVA with 12 %, and a
    /// 20 kV feeder of 0.16 + 0.12j ohm/km with a machine at the end of
    /// every section: km from the one before, MW, setpoint in p.u. and the
    /// largest reactive power in Mvar. On 1 MVA.
    fn feeder(machines: &[[f64; 4]]) -> WithLimits {
        let n = machines.len() + 2;
        let mut entries = Vec::new();
        let mut branch = |f: usize, t: usize, z: Complex64| {
            let y = Complex64::ONE / z;
            entries.extend([(f, f, y), (t, t, y), (f, t, -y), (t, f, -y)]);
        };
        let r = 0.4 / 100.0 / 40.0;
        let z = 12.0 / 100.0 / 40.0;
        branch(0, 1, Complex64::new(r, f64::sqrt(z * z - r * r)));
        let mut problem = PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(n, n, &[]),
            bus_types: vec![BusType::Pq; n],
            s_sched: vec![Complex64::ZERO; n],
            v_start: vec![Complex64::ONE; n],
            i_sched: Vec::new(),
        };
        problem.bus_types[0] = BusType::Ref;
        let mut limits = vec![None; n];
        for (k, &[km, p_mw, setpoint, q_mvar]) in machines.iter().enumerate() {
            branch(k + 1, k + 2, Complex64::new(0.16, 0.12) * km / 400.0);
            problem.bus_types[k + 2] = BusType::Pv;
            problem.s_sched[k + 2].re = p_mw;
            problem.v_start[k + 2].re = setpoint;
            limits[k + 2] = Some((-q_mvar, q_mvar));
        }
        problem.ybus = CscMatrix::from_triplets(n, n, &entries);
        (problem, limits)
    }

    /// A feeder of `n` machines, close to each other or not, with setpoints
    /// from 0.98 to 1.04 p.u.; the power of each is times `heavier`.
    fn random_feeder(n: usize, seed: u64, heavier: f64) -> Vec<[f64; 4]> {
        let mut draw = Draw(1000 * seed + n as u64);
        let mut one_of = |from: &[f64]| from[draw.below(from.len())];
        (0..n)
            .map(|_| {
                [
                    one_of(&[0.5, 2.0, 3.0, 5.0, 8.0]),
                    one_of(&[0.5, 1.0, 2.0, 3.0, 4.0, 5.0]) * heavier,
                    one_of(&[0.98, 0.99, 1.0, 1.01, 1.02, 1.03, 1.04]),
                    one_of(&[0.2, 0.5, 1.0, 2.0, 3.0]),
                ]
            })
            .collect()
    }

    #[test]
    fn machines_close_to_each_other_find_their_state() {
        // What they would feed in to hold their voltages is a multiple of
        // what they can, so most of them change what they do on the way.
        let options = NewtonOptions::default();
        let (mut solves, mut most) = (0, 0);
        for (n, seeds) in [(2, 50), (4, 50), (6, 50), (8, 50), (12, 25)] {
            for seed in 0..seeds {
                let (problem, limits) = feeder(&random_feeder(n, seed, 1.0));
                let solved = solve(&problem, &limits, HeldRows::Return, &options);
                assert!(solved.report.converged, "{n} machines, {seed}");
                assert!(solved.against_setpoint.is_empty(), "{n} machines, {seed}");
                assert!(as_controllers_have_it(&problem, &limits, &solved.voltages));
                assert!(solved.voltages.iter().all(|v| v.norm() > 0.9));
                solves += solved.solves;
                most = most.max(solved.solves);
            }
        }
        assert!(solves < 225 * 7 && most <= 25, "{solves}, at most {most}");
    }

    #[test]
    fn a_state_is_found_that_only_a_new_start_leads_to() {
        // From the voltages of the state before, one round in each of them
        // does not converge. The reactive powers and voltages come from
        // another program, with the reactive powers given.
        type Case<'a> = (&'a [[f64; 4]], &'a [f64], &'a [f64]);
        let options = NewtonOptions::default();
        let cases: [Case<'_>; 2] = [
            (
                &[
                    [3.0, 2.0, 1.04, 0.5],
                    [3.0, 1.0, 1.03, 1.0],
                    [3.0, 0.5, 0.98, 2.0],
                    [0.5, 3.0, 1.04, 2.0],
                ],
                &[0.5, 1.0, -2.0, 2.0],
                &[1.0137, 1.0198, 1.0239, 1.0248],
            ),
            (
                &[
                    [8.0, 0.5, 0.99, 1.0],
                    [8.0, 5.0, 1.04, 0.5],
                    [5.0, 4.0, 1.0, 2.0],
                    [8.0, 3.0, 0.98, 2.0],
                    [0.5, 3.0, 1.0, 0.5],
                    [0.5, 4.0, 1.01, 0.2],
                    [2.0, 4.0, 1.04, 3.0],
                ],
                &[-1.0, -0.204, -2.0, -2.0, -0.5, -0.2, -3.0],
                &[0.9968, 1.04, 1.0603, 1.0876, 1.0891, 1.0901, 1.0914],
            ),
        ];
        for (machines, q_mvar, vm_pu) in cases {
            let (problem, limits) = feeder(machines);
            let solved = solve(&problem, &limits, HeldRows::Return, &options);
            assert!(solved.report.converged && solved.against_setpoint.is_empty());
            for (k, (q, vm)) in q_mvar.iter().zip(vm_pu).enumerate() {
                let v = &solved.voltages;
                assert!((fed_in(&problem, v, k + 2).im - q).abs() < 5.1e-4);
                assert!((v[k + 2].norm() - vm).abs() < 5.1e-5);
            }
        }
    }

    /// Two busbars of 380 kV that a coupler of `coupler_ohm` (R/X = 2) joins,
    /// with a machine on each that holds 1.02 p.u. within 280 Mvar; the grid
    /// behind 60 km of line, and a plant behind 15 km that would hold
    /// 1.07 p.u. and feeds in at most 70 Mvar.
    fn two_busbars(base_mva: f64, coupler_ohm: f64) -> WithLimits {
        let ohm = base_mva / 380.0 / 380.0;
        let mut entries = Vec::new();
        let mut branch = |f: usize, t: usize, z_ohm: Complex64, charging_mvar: f64| {
            let y = (z_ohm * ohm).inv();
            let at_an_end = y + Complex64::new(0.0, charging_mvar / 2.0 / base_mva);
            entries.extend([(f, f, at_an_end), (t, t, at_an_end), (f, t, -y), (t, f, -y)]);
        };
        let line = |km: f64| (Complex64::new(0.03, 0.27) * km, 0.6124 * km);
        let ((z60, c60), (z15, c15)) = (line(60.0), line(15.0));
        branch(0, 1, z60, c60);
        branch(1, 3, z15, c15);
        let r_over_x = Complex64::new(2.0, 1.0) / 5.0_f64.sqrt();
        branch(1, 2, coupler_ohm * r_over_x, 0.0);
        let mva = |p: f64, q: f64| Complex64::new(p, q) / base_mva;
        let at = |v: f64| Complex64::new(v, 0.0);
        let problem = PfProblem {
            base_mva,
            ybus: CscMatrix::from_triplets(4, 4, &entries),
            bus_types: vec![BusType::Ref, BusType::Pv, BusType::Pv, BusType::Pv],
            s_sched: vec![
                Complex64::ZERO,
                mva(180.0 - 280.0, 0.0),
                mva(220.0 - 140.0, -80.0),
                mva(290.0, 0.0),
            ],
            v_start: vec![at(1.02), at(1.02), at(1.02), at(1.07)],
            i_sched: Vec::new(),
        };
        let within = |mvar: f64| Some((-mvar / base_mva, mvar / base_mva));
        (
            problem,
            vec![None, within(280.0), within(280.0), within(70.0)],
        )
    }

    #[test]
    fn a_machine_beside_a_coupler_holds_its_voltage_if_it_can() {
        // With both busbars at 1.02 p.u. the coupler carries the 80 MW that
        // busbar 2 has too much and, with R/X = 2, twice as many Mvar the
        // other way: machine 2 gives 80 - 160 = -80 Mvar. A voltage that is
        // 1e-7 p.u. off is 180 Mvar over the 80 microohm of the coupler.
        for base_mva in [1.0, 100.0] {
            for coupler_ohm in [1e-5, 8e-5, 2e-4, 8e-3] {
                let (problem, limits) = two_busbars(base_mva, coupler_ohm);
                let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
                let which = format!("{base_mva} MVA, {coupler_ohm} ohm");
                assert!(solved.report.converged, "{which}");
                assert!(solved.against_setpoint.is_empty(), "{which}");
                let [one] = solved.limited[..] else {
                    panic!("{which}: {:?}", solved.limited);
                };
                assert!(one.row == 3 && one.at_highest, "{which}");
                let mvar = |row: usize| {
                    let demand = [0.0, 0.0, 80.0, 0.0][row];
                    fed_in(&problem, &solved.voltages, row).im * base_mva + demand
                };
                assert!((mvar(2) + 80.0).abs() < 2e-3, "{which}: {}", mvar(2));
                assert!((mvar(1) - 37.7433).abs() < 2e-3, "{which}: {}", mvar(1));
            }
        }
    }

    #[test]
    fn a_limit_that_nobody_means_is_none() {
        // 250 kVA, 10/0.4 kV; 50 m of cable to a machine without power that
        // can give 0.5 kvar, 50 m on to one with 10 kW. The first is above
        // its setpoint and gives its lowest, the second holds 1.01 p.u. with
        // 35 kvar. That one has no limit, or one written as 9999 Mvar: it is
        // below its setpoint before it holds it, and at 9999 Mvar nothing is
        // solved.
        let z_ohm = 0.16;
        let zt = Complex64::new(0.012, f64::sqrt(0.04 * 0.04 - 0.012 * 0.012)) / 0.25;
        let cables = [Complex64::new(0.206, 0.08), Complex64::new(0.64, 0.08)];
        let mut entries = Vec::new();
        for (k, z) in [zt, cables[0] * 0.05 / z_ohm, cables[1] * 0.05 / z_ohm]
            .into_iter()
            .enumerate()
        {
            let y = z.inv();
            entries.extend([(k, k, y), (k + 1, k + 1, y), (k, k + 1, -y), (k + 1, k, -y)]);
        }
        let at = |v: f64| Complex64::new(v, 0.0);
        for setpoint in [0.98, 0.99] {
            for largest in [f64::INFINITY, 0.1, 1.0, 20.0, 100.0, 9999.0, 99999.0] {
                let problem = PfProblem {
                    base_mva: 1.0,
                    ybus: CscMatrix::from_triplets(4, 4, &entries),
                    bus_types: vec![BusType::Ref, BusType::Pq, BusType::Pv, BusType::Pv],
                    s_sched: vec![Complex64::ZERO, Complex64::ZERO, Complex64::ZERO, at(0.01)],
                    v_start: vec![Complex64::ONE, Complex64::ONE, at(setpoint), at(1.01)],
                    i_sched: Vec::new(),
                };
                let limits = [None, None, Some((-5e-4, 5e-4)), Some((-largest, largest))];
                let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
                let which = format!("{setpoint}, {largest}");
                assert!(solved.report.converged, "{which}");
                assert!(solved.against_setpoint.is_empty(), "{which}");
                let q = fed_in(&problem, &solved.voltages, 3).im;
                assert!((q - 0.035_062).abs() < 1e-6, "{which}: {q}");
                assert!(
                    (solved.voltages[2].norm() - 1.007_17).abs() < 5e-6,
                    "{which}"
                );
            }
        }
    }

    #[test]
    fn a_feeder_with_one_limit_that_nobody_means_finds_its_state() {
        for n in [5, 8, 12] {
            for seed in 0..100 {
                let mut machines = random_feeder(n, seed, 1.0);
                machines[seed as usize % n][3] = 9999.0;
                let (problem, limits) = feeder(&machines);
                let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
                assert!(solved.report.converged, "{n} machines, {seed}");
                assert!(solved.against_setpoint.is_empty(), "{n} machines, {seed}");
                assert!(as_controllers_have_it(&problem, &limits, &solved.voltages));
            }
        }
    }

    #[test]
    fn a_machine_without_a_range_has_no_voltage_to_hold() {
        // whatever the voltage at it is, it is at its lowest and at its
        // highest reactive power at once
        let mut machines = random_feeder(6, 3, 1.0);
        machines[1][3] = 0.0;
        machines[4][3] = 0.0;
        let (problem, limits) = feeder(&machines);
        let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
        assert!(solved.report.converged && solved.against_setpoint.is_empty());
        let limited: Vec<usize> = solved.limited.iter().map(|limited| limited.row).collect();
        assert!(limited.contains(&3) && limited.contains(&6));
        let beside = |row: usize| solved.voltages[row].norm() - problem.v_start[row].norm();
        assert!(beside(3).abs() > 1e-3 && beside(6).abs() > 1e-3);
    }

    #[test]
    fn a_machine_that_no_state_suits_is_held_and_named() {
        // 20 to 40 MW each on a feeder of 20 kV: at none of the 243
        // combinations of machines that hold their voltage and machines at a
        // limit would every controller leave the others alone
        let machines = random_feeder(5, 5, 8.0);
        let (problem, limits) = feeder(&machines);
        assert!(all_solutions(&problem, &limits).is_empty());
        let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
        assert!(solved.report.converged);
        // those named are at a limit, and none is beyond one
        assert!(!solved.against_setpoint.is_empty());
        for &named in &solved.against_setpoint {
            let held = solved.limited.iter().find(|held| held.row == named);
            let above = solved.voltages[named].norm() - problem.v_start[named].norm();
            assert!(if held.unwrap().at_highest {
                above > 1e-3
            } else {
                above < -1e-3
            });
        }
        for (row, limit) in limits.iter().enumerate() {
            let q = fed_in(&problem, &solved.voltages, row).im;
            assert!(limit.is_none_or(|(low, high)| (low - 1e-6..=high + 1e-6).contains(&q)));
        }
    }

    #[test]
    fn a_machine_that_feeds_in_nothing_is_not_left_at_that() {
        // It is what a machine does at the beginning if the voltages cannot
        // all be held: none that a controller would choose, also where the
        // voltage without it happens to be its setpoint. Reference and
        // machine at 1 p.u., and a line without load between them.
        let problem = PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(
                2,
                2,
                &[(0, 0, 2.0), (1, 1, 2.0), (0, 1, -2.0), (1, 0, -2.0)]
                    .map(|(i, j, b)| (i, j, Complex64::new(0.0, -b))),
            ),
            bus_types: vec![BusType::Ref, BusType::Pv],
            s_sched: vec![Complex64::ZERO; 2],
            v_start: vec![Complex64::ONE; 2],
            i_sched: Vec::new(),
        };
        let options = NewtonOptions::default();
        let limits = ReactiveLimits {
            ranges: &[None, Some((-1.0, 1.0))],
            counted: &[],
            magnitudes: None,
        };
        let appraise = |v: &[Complex64], rows: &[usize]| appraisal(&problem, v, rows);
        let mut solves = Solves::new(&problem, &limits, &options, &appraise);
        for (does, would) in [
            (Does::Hold, None),
            (Does::Lowest, None),
            (Does::Highest, None),
            (Does::Least, Some(Does::Hold)),
        ] {
            let does = vec![Does::Hold, does];
            solves.hold(1, 0.0);
            let start = problem.v_start.clone();
            let solution = solves.solution::<DefaultLu>(start).unwrap();
            assert_eq!(solution.voltages[1], Complex64::ONE);
            let astray = solves.astray::<DefaultLu>(&does, &solution);
            assert_eq!(astray.first().map(|astray| astray.would), would);
            // nor is it a result if nothing better is found
            let state = State {
                does,
                solution,
                astray,
                falling: Vec::new(),
            };
            assert_eq!(better(Some(state), None).is_some(), would.is_none());
        }
    }

    #[test]
    fn a_coupler_alone_does_not_make_a_small_difference_count() {
        // A coupler of 0.1 milliohm joins the busbar of a machine at 380 kV to
        // one without: 1e-9 p.u. between the two would be 1.4 Mvar. But if the
        // voltage of the machine falls by as much the other one follows, and
        // the 60 km of line to the grid take 9e-6 Mvar less.
        let (mut problem, _) = two_busbars(1.0, 1e-4);
        problem.bus_types = vec![BusType::Ref, BusType::Pq, BusType::Pv, BusType::Pq];
        let options = NewtonOptions {
            tolerance_pu: 1e-5,
            ..NewtonOptions::default()
        };
        let magnitudes = magnitudes(&problem);
        let taken_back = |magnitudes: Option<&DcProblem>, above_pu: f64| {
            let limits = ReactiveLimits {
                ranges: &[None, None, Some((-1.0, 1.0)), None],
                counted: &[],
                magnitudes,
            };
            let appraise = |v: &[Complex64], rows: &[usize]| appraisal(&problem, v, rows);
            let mut solves = Solves::new(&problem, &limits, &options, &appraise);
            solves.hold(2, 1.0);
            let mut voltages = problem.v_start.clone();
            voltages[2] += above_pu;
            let solution = Solution {
                appraisal: appraisal_of_all(&problem, &voltages),
                voltages,
                report: NewtonReport {
                    converged: true,
                    iterations: 1,
                    mismatch_pu: 0.0,
                },
                is_beyond: false,
                is_past_a_top: false,
            };
            let does = [Does::Hold, Does::Hold, Does::Highest, Does::Hold];
            let astray = solves.astray::<DefaultLu>(&does, &solution);
            astray.iter().any(|astray| astray.would == Does::Hold)
        };
        // 380^2 / 60 / |0.03 + 0.27j| = 8859 Mvar per unit
        assert!(!taken_back(Some(&magnitudes), 1.0e-9));
        assert!(!taken_back(Some(&magnitudes), 1.1e-9));
        assert!(taken_back(Some(&magnitudes), 1.2e-9));
        // what is not known counts
        assert!(taken_back(None, 1.0e-9));
        assert!(!taken_back(None, -1.0e-9));
    }

    #[test]
    fn a_start_that_leads_to_a_collapsed_network_is_not_the_last_word() {
        // 160 Mvar at the end of 0.1 p.u.: V (1 - V) = 0.16, that is 0.8 or
        // 0.2 p.u., and from 0.3 Newton's method goes to the lower one. From
        // there on no machine can do anything about it, there being none or
        // one on a line of its own; raising the injections does.
        let y = Complex64::new(0.0, -10.0);
        let entries = [1, 2].map(|k| [(0, 0, y), (k, k, y), (0, k, -y), (k, 0, -y)]);
        let mut problem = PfProblem {
            base_mva: 100.0,
            ybus: CscMatrix::from_triplets(3, 3, &entries.concat()),
            bus_types: vec![BusType::Ref, BusType::Pq, BusType::Pv],
            s_sched: vec![Complex64::ZERO; 3],
            v_start: vec![Complex64::ONE; 3],
            i_sched: Vec::new(),
        };
        problem.s_sched[1].im = -1.6;
        problem.v_start[1] = Complex64::new(0.3, 0.0);
        let options = NewtonOptions::default();
        let voltage_with = |range: Option<(f64, f64)>| {
            let solved = solve(&problem, &[None, None, range], HeldRows::Return, &options);
            assert!(solved.report.converged && solved.limited.is_empty());
            solved.voltages[1].norm()
        };
        let mut solver: NewtonSolver<DefaultLu> = NewtonSolver::new(&problem).unwrap();
        assert!(solver.solve(&problem, &options).unwrap().converged);
        assert!((solver.voltages()[1].norm() - 0.2).abs() < 1e-7);
        assert!((voltage_with(None) - 0.8).abs() < 1e-7);
        assert!((voltage_with(Some((-1.0, 1.0))) - 0.8).abs() < 1e-7);
    }

    #[test]
    fn what_no_start_leads_to_is_found_by_raising_the_injections() {
        // 400 km of cable at 20 kV on 1 MVA, at its end 2 kW of a constant
        // current; from every start its voltage goes to nothing. On another
        // feeder a machine that needs 2.5 Mvar for its setpoint.
        let (z, half) = (Complex64::new(0.125, 0.11), Complex64::new(0.0, 7.539_822));
        let short = Complex64::new(1.5625e-3, 1.375e-3);
        let entries = [
            (0, 0, z.inv() + half + short.inv()),
            (1, 1, z.inv() + half),
            (0, 1, -z.inv()),
            (1, 0, -z.inv()),
            (2, 2, short.inv()),
            (0, 2, -short.inv()),
            (2, 0, -short.inv()),
        ];
        let at = |v: f64| Complex64::new(v, 0.0);
        let problem = PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(3, 3, &entries),
            bus_types: vec![BusType::Ref, BusType::Pq, BusType::Pv],
            s_sched: vec![Complex64::ZERO, Complex64::ZERO, at(1.0)],
            v_start: vec![at(1.0), at(1.0), at(1.005)],
            i_sched: vec![
                Complex64::ZERO,
                Complex64::new(-0.002, -0.0004),
                Complex64::ZERO,
            ],
        };
        // with 1 MW and 2 Mvar from the machine
        let mut limited = Complex64::ONE;
        for _ in 0..50 {
            limited = Complex64::ONE + short * (Complex64::new(1.0, 2.0) / limited).conj();
        }
        for (most, is_limited) in [(f64::INFINITY, false), (5.0, false), (2.0, true)] {
            let limits = [None, None, Some((-most, most))];
            let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
            assert!(solved.report.converged && solved.against_setpoint.is_empty());
            assert!((solved.voltages[1].norm() - 1.0438).abs() < 1e-4);
            assert_eq!(solved.limited.len(), usize::from(is_limited));
            let expected = if is_limited { limited.norm() } else { 1.005 };
            assert!((solved.voltages[2].norm() - expected).abs() < 1e-9);
        }
    }

    #[test]
    fn a_state_is_found_without_the_linear_problem_too() {
        let options = NewtonOptions::default();
        for seed in 0..50 {
            let (problem, limits) = microgrid(seed);
            let without = ReactiveLimits {
                ranges: &limits,
                counted: &[],
                magnitudes: None,
            };
            let held_rows = HeldRows::Return;
            let without = solve_with_reactive_limits::<DefaultLu>(
                &problem,
                &without,
                held_rows,
                &options,
                &|v, rows| appraisal(&problem, v, rows),
            );
            let with = solve(&problem, &limits, held_rows, &options);
            assert!(largest_difference(&without.unwrap().voltages, &with.voltages) < 1e-6);
        }
    }

    #[test]
    fn what_is_said_of_a_result_is_so_however_few_steps_a_solve_has() {
        // with few steps allowed some solves end before they converge
        let (mut converged, mut astray) = (0, 0);
        for seed in 0..200 {
            let (problem, limits) = microgrid(seed);
            for max_iterations in 1..=4 {
                let options = NewtonOptions {
                    max_iterations,
                    ..NewtonOptions::default()
                };
                let solved = solve(&problem, &limits, HeldRows::Return, &options);
                if !solved.report.converged {
                    continue;
                }
                converged += 1;
                astray += usize::from(!solved.against_setpoint.is_empty());
                assert_eq!(
                    as_controllers_have_it(&problem, &limits, &solved.voltages),
                    solved.against_setpoint.is_empty(),
                    "network {seed}, {max_iterations} steps"
                );
            }
        }
        assert!(converged > 350 && converged < 800, "{converged}, {astray}");
    }

    /// A stretch of cable, km and ohm per km, and what is at its end: the load
    /// in MW and Mvar, and a machine with its power in MW, its setpoint and
    /// its reactive power in Mvar, from the lowest to the highest.
    type Stretch = ((f64, Complex64), Complex64, Option<([f64; 2], (f64, f64))>);

    /// A feeder behind a transformer of `kv` at its lower voltage, `mva`, and
    /// `z` per unit of that. On 1 MVA.
    fn radial((kv, mva, z): (f64, f64, Complex64), stretches: &[Stretch]) -> WithLimits {
        let n = stretches.len() + 2;
        let mut entries = Vec::new();
        let mut branch = |f: usize, t: usize, z: Complex64| {
            let y = Complex64::ONE / z;
            entries.extend([(f, f, y), (t, t, y), (f, t, -y), (t, f, -y)]);
        };
        branch(0, 1, z / mva);
        let mut problem = PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(n, n, &[]),
            bus_types: vec![BusType::Pq; n],
            s_sched: vec![Complex64::ZERO; n],
            v_start: vec![Complex64::ONE; n],
            i_sched: Vec::new(),
        };
        problem.bus_types[0] = BusType::Ref;
        let mut limits = vec![None; n];
        for (k, &((km, ohm_per_km), load, machine)) in stretches.iter().enumerate() {
            let row = k + 2;
            branch(k + 1, row, ohm_per_km * km / (kv * kv));
            problem.s_sched[row] = -load;
            if let Some(([mw, setpoint], range)) = machine {
                problem.bus_types[row] = BusType::Pv;
                problem.s_sched[row].re += mw;
                problem.v_start[row].re = setpoint;
                limits[row] = Some(range);
            }
        }
        problem.ybus = CscMatrix::from_triplets(n, n, &entries);
        (problem, limits)
    }

    /// Solves a feeder, and checks that no controller would leave the state,
    /// the voltages, and which machines are at their highest.
    fn assert_state((problem, limits): WithLimits, voltages: &[f64], at_highest: &[usize]) {
        let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
        assert!(solved.report.converged);
        let found: Vec<f64> = solved.voltages.iter().map(|v| v.norm()).collect();
        assert_eq!(found.len(), voltages.len());
        for (one, expected) in found.iter().zip(voltages) {
            assert!((one - expected).abs() < 1e-4, "{found:.4?} {voltages:?}");
        }
        assert!(solved.against_setpoint.is_empty());
        assert!(as_controllers_have_it(&problem, &limits, &solved.voltages));
        let highest = solved.limited.iter().filter(|held| held.at_highest);
        let highest: Vec<usize> = highest.map(|held| held.row).collect();
        assert_eq!(highest, at_highest);
    }

    /// Cable from the node before in km, load in kW, and a machine: its power
    /// in kW, its setpoint, and its reactive power in kvar, either way.
    type Section = (f64, f64, Option<[f64; 3]>);

    /// A feeder of 0.4 kV behind 630 kVA with 6 %, of 0.2 + j0.08 ohm per km.
    fn low_feeder(sections: &[Section]) -> WithLimits {
        let stretch = |&(km, load_kw, machine): &Section| -> Stretch {
            let machine = machine.map(|[kw, setpoint, kvar]| {
                let most = kvar / 1e3;
                ([kw / 1e3, setpoint], (-most, most))
            });
            let load = Complex64::new(1.0, 0.25) * load_kw / 1e3;
            ((km, Complex64::new(0.2, 0.08)), load, machine)
        };
        let stretches: Vec<Stretch> = sections.iter().map(stretch).collect();
        radial((0.4, 0.63, Complex64::new(0.0, 0.06)), &stretches)
    }

    #[test]
    fn a_feeder_that_needs_all_there_is_finds_its_state() {
        // Far from the transformer none reaches its setpoint. With all
        // voltages held there is no solution, and with none supported there
        // is none or one from which the search went astray: "not converged"
        // it was for the first, and for the others a machine that took in its
        // most at 0.876 and 0.791 p.u.
        assert_state(
            low_feeder(&[
                (0.4, 150.0, Some([0.0, 1.05, 100.0])),
                (0.2, 200.0, Some([200.0, 1.05, 50.0])),
            ]),
            &[1.0, 1.0052, 0.9363, 0.9363],
            &[2, 3],
        );
        assert_state(
            low_feeder(&[
                (0.1, 150.0, None),
                (0.2, 100.0, Some([0.0, 1.05, 20.0])),
                (0.4, 0.0, Some([0.0, 1.05, 100.0])),
            ]),
            &[1.0, 1.0044, 0.9734, 0.9549, 0.9741],
            &[3, 4],
        );
        assert_state(
            low_feeder(&[
                (0.2, 200.0, Some([50.0, 1.05, 20.0])),
                (0.3, 50.0, Some([0.0, 1.05, 50.0])),
                (0.2, 150.0, Some([100.0, 1.0, 100.0])),
            ]),
            &[1.0, 1.0051, 0.9417, 0.9145, 0.9073],
            &[2, 3, 4],
        );
    }

    #[test]
    fn of_two_solutions_the_one_with_the_smaller_losses_is_taken() {
        // Both look like a network in operation, and the lower one meets the
        // conditions too, with every machine at its highest: 0.505 p.u. for
        // the first, 0.517 for the second.
        assert_state(
            low_feeder(&[
                (0.4, 400.0, Some([200.0, 1.05, 400.0])),
                (0.4, 400.0, Some([200.0, 1.0, 300.0])),
                (0.1, 300.0, Some([600.0, 1.05, 300.0])),
            ]),
            &[1.0, 1.0163, 0.9829, 1.0, 1.0465],
            &[2, 4],
        );
        assert_state(
            low_feeder(&[
                (0.3, 200.0, Some([200.0, 1.05, 400.0])),
                (0.1, 400.0, Some([0.0, 1.02, 300.0])),
                (0.4, 300.0, Some([400.0, 1.05, 400.0])),
            ]),
            &[1.0, 1.0597, 0.9550, 0.9305, 1.0317],
            &[2, 3, 4],
        );
    }

    /// A cable of `km` with so much resistance; in cables of 0.4 kV the
    /// reactance is 0.08 ohm per km, in those of 20 kV 0.11.
    fn cable(km: f64, r: f64, x: f64) -> (f64, Complex64) {
        (km, Complex64::new(r, x))
    }

    #[test]
    fn a_machine_is_not_left_where_less_reactive_power_would_give_more_voltage() {
        // Along 0.64 ohm of resistance and 0.08 ohm of reactance per km the
        // voltage falls with more reactive power, and with all of it a
        // machine stays below a setpoint that it holds with little, or with
        // what it takes in. Both are states that no controller would leave.
        // The voltages, and the limits below, were confirmed with another
        // program, with the reactive powers given.
        let load = Complex64::new;
        let low = (0.4, 0.63, Complex64::new(0.011, 0.058_983_05));
        // 0.8025 and 0.8907 p.u. at the machines, both at their highest
        assert_state(
            radial(
                low,
                &[
                    (cable(0.482, 0.64, 0.08), load(0.0969, 0.0388), None),
                    (cable(0.442, 0.125, 0.08), load(0.0032, 0.0013), None),
                    (
                        cable(0.344, 0.2, 0.08),
                        load(0.0, 0.0),
                        Some(([0.0783, 1.05], (-0.1338, 0.1338))),
                    ),
                    (
                        cable(0.2, 0.125, 0.08),
                        load(0.0, 0.0),
                        Some(([0.0, 1.02], (-0.1021, 0.1021))),
                    ),
                ],
            ),
            &[1.0, 1.0014, 0.9447, 0.9833, 1.0267, 1.02],
            &[4],
        );
        // 0.9168, 0.9073 and 0.9228 p.u., all three at their highest
        assert_state(
            radial(
                low,
                &[
                    (
                        cable(0.068, 0.64, 0.08),
                        load(0.1638, 0.041),
                        Some(([0.0, 1.02], (-0.1788, 0.1788))),
                    ),
                    (cable(0.258, 0.2, 0.08), load(0.085, 0.0213), None),
                    (
                        cable(0.326, 0.64, 0.08),
                        load(0.013, 0.0052),
                        Some(([0.0716, 1.0], (0.0, 0.1923))),
                    ),
                    (
                        cable(0.251, 0.125, 0.08),
                        load(0.0, 0.0),
                        Some(([0.0, 1.02], (0.0, 0.1164))),
                    ),
                ],
            ),
            &[1.0, 1.0073, 0.9552, 0.9426, 1.0186, 1.02],
            &[2],
        );
    }

    /// The voltages at which a machine at the end of `z`, which leads there from
    /// 1 p.u., feeds in `p` and holds `setpoint`, all per unit: the one before
    /// the top of its power-angle curve and the one past it. `None` if `z` cannot
    /// carry that.
    fn at_the_end_of(z: Complex64, setpoint: f64, p: f64) -> Option<[Complex64; 2]> {
        // p = (setpoint^2 r - setpoint |z| cos(angle + arg z)) / |z|^2
        let cos = (setpoint * setpoint * z.re - p * z.norm_sqr()) / (setpoint * z.norm());
        let at = |angle| Complex64::from_polar(setpoint, angle - z.arg());
        (cos.abs() < 1.0).then(|| [at(cos.acos()), at(-cos.acos())])
    }

    /// The voltages that the plain power flow ends at.
    fn plain(problem: &PfProblem) -> Option<Vec<Complex64>> {
        let mut solver: NewtonSolver<DefaultLu> = NewtonSolver::new(problem).unwrap();
        let report = solver.solve(problem, &Default::default()).ok()?;
        report.converged.then(|| solver.voltages().to_vec())
    }

    #[test]
    fn a_machine_that_no_limit_binds_is_before_the_top_of_its_curve() {
        // Along so much resistance Newton's method goes past the top from the
        // usual start for one in five of these. Both angles can be below 90
        // degrees then, and the reactive power is within the limits at both.
        let low = (0.4, 0.63, Complex64::new(0.0, 0.06));
        let (mut some, mut past) = (0, 0);
        for km in [0.2, 0.3, 0.45, 0.7, 1.0, 1.5] {
            for setpoint in [0.95, 1.0, 1.05] {
                for mw in [-0.05, 0.0, 0.05, 0.1, 0.2, 0.3, 0.45] {
                    let of_cable = Complex64::new(0.642, 0.083);
                    let z = low.2 / low.1 + of_cable * km / (low.0 * low.0);
                    let Some([before, after]) = at_the_end_of(z, setpoint, mw) else {
                        continue;
                    };
                    let machine = Some(([mw, setpoint], (-1.0, 1.0)));
                    let stretch = ((km, of_cable), Complex64::ZERO, machine);
                    let (problem, limits) = radial(low, &[stretch]);
                    let went_past = |v: Vec<Complex64>| (v[2] - after).norm() < 1e-6;
                    past += usize::from(plain(&problem).is_some_and(went_past));
                    let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
                    assert!(solved.report.converged && solved.limited.is_empty());
                    let found = solved.voltages[2];
                    assert!(
                        (found - before).norm() < 1e-6,
                        "{km} km, {setpoint} p.u., {mw} MW: {found} instead of {before}"
                    );
                    some += 1;
                }
            }
        }
        assert!(some > 90 && past > 15, "{some} {past}");
    }

    /// Machines one behind the other, beginning at 1 p.u.: the impedance to each
    /// from the one before, its power and its setpoint, and its reactive power
    /// from the lowest to the highest, all per unit.
    fn in_a_row(machines: &[(Complex64, [f64; 2], (f64, f64))]) -> WithLimits {
        let n = machines.len() + 1;
        let mut problem = PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(n, n, &[]),
            bus_types: vec![BusType::Pv; n],
            s_sched: vec![Complex64::ZERO; n],
            v_start: vec![Complex64::ONE; n],
            i_sched: Vec::new(),
        };
        problem.bus_types[0] = BusType::Ref;
        let mut limits = vec![None];
        let mut entries = Vec::new();
        for (from, &(z, [p, setpoint], range)) in machines.iter().enumerate() {
            let (to, y) = (from + 1, z.inv());
            entries.extend([(from, from, y), (to, to, y), (from, to, -y), (to, from, -y)]);
            problem.s_sched[to].re = p;
            problem.v_start[to].re = setpoint;
            limits.push(Some(range));
        }
        problem.ybus = CscMatrix::from_triplets(n, n, &entries);
        (problem, limits)
    }

    #[test]
    fn two_machines_in_a_row_are_before_the_top_of_theirs() {
        // What the second one feeds in goes past the first one. If both are
        // past the top the determinant of the Jacobian has its usual sign.
        let (mut some, mut past) = (0, [0; 2]);
        for z in [Complex64::new(1.0, 0.125), Complex64::new(0.7, 0.7)] {
            for power in 0..18 * 18 {
                let p = [power / 18, power % 18].map(|k| 0.12 * f64::from(k) - 0.3);
                let at = |sides: [usize; 2]| {
                    let across = at_the_end_of(z, 1.0, p[1])?[sides[1]];
                    // from 1 p.u. at the first one into the second line
                    let into = ((1.0 - across) / z).conj().re;
                    let first = at_the_end_of(z, 1.0, p[0] - into)?[sides[0]];
                    Some([first, first * across])
                };
                let Some(before) = at([0, 0]) else {
                    continue;
                };
                let machine = |p| (z, [p, 1.0], (-9.0, 9.0));
                let (problem, limits) = in_a_row(&p.map(machine));
                let is = |v: &[Complex64], at: &[Complex64; 2]| {
                    (v[1] - at[0]).norm() < 1e-6 && (v[2] - at[1]).norm() < 1e-6
                };
                if let Some(v) = plain(&problem) {
                    let one = [[0, 1], [1, 0]].into_iter().filter_map(at);
                    past[0] += usize::from(one.into_iter().any(|at| is(&v, &at)));
                    past[1] += usize::from(at([1, 1]).is_some_and(|at| is(&v, &at)));
                }
                let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
                assert!(solved.report.converged && solved.limited.is_empty());
                let v = &solved.voltages;
                assert!(is(v, &before), "{z} {p:?}: {v:?} {before:?}");
                some += 1;
            }
        }
        assert!(some > 100 && past[0] > 10 && past[1] > 3, "{some} {past:?}");
    }

    #[test]
    fn a_state_that_does_not_suit_is_before_a_limit_of_the_network_if_one_is() {
        // 0.7 km of cable carry 1.9 MW from 0.97 p.u., and here are 2. With all
        // the reactive power that the machine has there are two solutions, on
        // either side of the most that the cable carries then.
        let z = Complex64::new(0.206, 0.083) * 0.7 / 0.16;
        let s = Complex64::new(2.0, 0.316);
        assert!(at_the_end_of(z, 0.97, 1.89).is_some() && at_the_end_of(z, 0.97, s.re).is_none());
        // v = |v|^2 - conj(z) s, and with b = 1/2 + Re(conj(z) s)
        // |v|^2 = b +- sqrt(b^2 - |z s|^2)
        let zs = z.conj() * s;
        let b = 0.5 + zs.re;
        let [before, past] = [1.0, -1.0].map(|sign| b + sign * (b * b - zs.norm_sqr()).sqrt() - zs);
        assert!((before - past).norm() > 2.0);
        let (problem, limits) = in_a_row(&[(z, [s.re, 0.97], (-0.979, s.im))]);
        let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
        assert!(solved.report.converged && !solved.in_doubt);
        assert_eq!(solved.against_setpoint, [1]);
        let found = solved.voltages[1];
        assert!(
            (found - before).norm() < 1e-6,
            "{found} instead of {before}"
        );
        // the power flow that this solves
        let held = solved.of_problem(&problem);
        assert_eq!(held.bus_types, [BusType::Ref, BusType::Pq]);
        assert_eq!(held.s_sched, [Complex64::ZERO, s]);
    }

    /// Networks beside each other: with nothing between them, or with the
    /// reference row in common that is the first of each.
    fn together(parts: &[WithLimits], from_one_busbar: bool) -> WithLimits {
        let common = usize::from(from_one_busbar);
        let (mut all, mut limits) = parts[0].clone();
        let mut entries: Vec<_> = all.ybus.entries().collect();
        for (part, its_limits) in &parts[1..] {
            let before = limits.len() - common;
            let place = |row: usize| if row < common { 0 } else { before + row };
            let its_own = part.ybus.entries();
            entries.extend(its_own.map(|(row, column, y)| (place(row), place(column), y)));
            all.bus_types.extend(&part.bus_types[common..]);
            all.s_sched.extend(&part.s_sched[common..]);
            all.v_start.extend(&part.v_start[common..]);
            limits.extend(&its_limits[common..]);
        }
        all.ybus = CscMatrix::from_triplets(limits.len(), limits.len(), &entries);
        (all, limits)
    }

    #[test]
    fn a_part_in_doubt_is_told_of_whatever_is_beside_it() {
        // With 86 to 99 % of the powers in this row the first line would have
        // to carry more than it can, and nothing leads past that. A solution
        // beyond a limit is taken where no other is found.
        let z = Complex64::new(0.7, 0.7);
        let row = |powers: &[f64]| {
            let machine = |&p| (z, [p, 1.0], (-9.0, 9.0));
            in_a_row(&powers.iter().map(machine).collect::<Vec<_>>())
        };
        let (fine, beyond) = (row(&[0.3]), row(&[1.95, 1.6]));
        for (parts, in_doubt) in [
            ([&fine, &fine], false),
            ([&fine, &beyond], true),
            ([&beyond, &fine], true),
        ] {
            for from_one_busbar in [false, true] {
                let (problem, limits) = together(&parts.map(Clone::clone), from_one_busbar);
                let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
                assert!(solved.report.converged && solved.limited.is_empty());
                assert_eq!(solved.in_doubt, in_doubt);
            }
        }
    }

    /// The same network with its first row, which was a reference row, behind
    /// a reactance from one that is. So it hangs together, and is not taken
    /// apart.
    fn behind(x: f64, (mut problem, mut limits): WithLimits) -> WithLimits {
        let n = limits.len();
        let y = Complex64::new(0.0, x).inv();
        let mut entries: Vec<_> = problem.ybus.entries().collect();
        entries.extend([(0, 0, y), (n, n, y), (0, n, -y), (n, 0, -y)]);
        problem.ybus = CscMatrix::from_triplets(n + 1, n + 1, &entries);
        problem.bus_types[0] = BusType::Pq;
        problem.bus_types.push(BusType::Ref);
        problem.s_sched.push(Complex64::ZERO);
        problem.v_start.push(problem.v_start[0]);
        limits.push(None);
        (problem, limits)
    }

    #[test]
    fn the_one_machine_on_the_wrong_side_is_found_among_hundreds_at_their_limit() {
        // The first feeder of the test before this one, between others whose
        // machine is at its highest too and a little below its setpoint, as
        // it should be. Only so many are looked at, the furthest off first.
        // All hang on one busbar, whose voltage they act on, if by little.
        let load = Complex64::new;
        let low = (0.4, 0.63, Complex64::new(0.011, 0.058_983_05));
        let usual = radial(
            low,
            &[(
                cable(0.2, 0.125, 0.08),
                load(0.1, 0.04),
                Some(([0.0, 1.0], (-0.02, 0.02))),
            )],
        );
        let hard = radial(
            low,
            &[
                (cable(0.482, 0.64, 0.08), load(0.0969, 0.0388), None),
                (cable(0.442, 0.125, 0.08), load(0.0032, 0.0013), None),
                (
                    cable(0.344, 0.2, 0.08),
                    load(0.0, 0.0),
                    Some(([0.0783, 1.05], (-0.1338, 0.1338))),
                ),
                (
                    cable(0.2, 0.125, 0.08),
                    load(0.0, 0.0),
                    Some(([0.0, 1.02], (-0.1021, 0.1021))),
                ),
            ],
        );
        let mut parts = vec![usual; MOST_SLOPES + 50];
        parts.insert(MOST_SLOPES + 10, hard);
        let (problem, limits) = behind(1e-6, together(&parts, true));
        let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
        assert!(solved.report.converged && solved.against_setpoint.is_empty());
        assert_eq!(solved.limited.len(), parts.len());
        let first = 1 + 2 * (MOST_SLOPES + 10);
        let there = &solved.voltages[first..first + 5];
        for (v, expected) in (there.iter()).zip([1.0014, 0.9447, 0.9833, 1.0267, 1.02]) {
            assert!((v.norm() - expected).abs() < 1e-4, "{there:.4?}");
        }
        assert!((solved.voltages[2].norm() - 1.0).abs() < 0.03);
        assert!(solved.voltages[2].norm() < 1.0);
    }

    #[test]
    fn a_machine_holds_its_voltage_with_the_least_reactive_power_that_does() {
        // For the same machines at a limit there are two solutions here in
        // which the last one holds its voltage: with what it has, and with
        // more than it can feed in. Only the second was found, and then none
        // that every controller would leave alone.
        let load = Complex64::new;
        let low = (0.4, 0.63, Complex64::new(0.011, 0.058_983_05));
        assert_state(
            radial(
                low,
                &[
                    (
                        cable(0.423, 0.64, 0.08),
                        load(0.0, 0.0035),
                        Some(([0.0288, 1.05], (-0.0836, 0.0836))),
                    ),
                    (
                        cable(0.453, 0.125, 0.08),
                        load(0.0119, 0.0048),
                        Some(([0.0, 1.05], (0.0, 0.088))),
                    ),
                ],
            ),
            &[1.0, 1.0125, 1.0407, 1.05],
            &[2],
        );
        assert_state(
            radial(
                low,
                &[
                    (
                        cable(0.222, 0.64, 0.08),
                        load(0.0, 0.0),
                        Some(([0.0, 1.05], (-0.051, 0.051))),
                    ),
                    (
                        cable(0.338, 0.64, 0.08),
                        load(0.0356, 0.0089),
                        Some(([0.0889, 1.02], (0.0, 0.0773))),
                    ),
                    (
                        cable(0.333, 0.125, 0.08),
                        load(0.052, 0.013),
                        Some(([0.0, 1.05], (-0.0169, 0.0169))),
                    ),
                ],
            ),
            &[1.0, 1.0084, 1.0137, 1.02, 1.0072],
            &[2, 4],
        );
        // 40 MVA, 13 % with 0.4 % of resistance, and cables of 20 kV
        assert_state(
            radial(
                (20.0, 40.0, Complex64::new(0.004, 0.129_938_4)),
                &[
                    (
                        cable(2.787, 0.32, 0.11),
                        load(2.1849, 0.5462),
                        Some(([10.7152, 1.0], (0.0, 9.5219))),
                    ),
                    (cable(8.209, 0.64, 0.11), load(0.0, 0.0), None),
                    (
                        cable(18.109, 0.64, 0.11),
                        load(0.0, 0.0),
                        Some(([0.0, 1.02], (0.0, 7.8523))),
                    ),
                ],
            ),
            &[1.0, 0.9995, 1.018, 1.0186, 1.02],
            &[],
        );
    }

    #[test]
    fn a_limit_beyond_what_the_branches_can_carry_is_none() {
        // One machine of each feeder has the limits of 9999 that stand for
        // none in many tables. At them the search began and went astray: at
        // more than twice the losses for the first two, at 176 instead of
        // 3.7 MW for the fifth, and at no result for the others, for which
        // "not converged" was said, or that a machine is held at a limit with
        // the voltage on its wrong side. The states were confirmed with
        // another program, with the reactive powers given.
        let load = Complex64::new;
        let nobody_means = (-9999.0, 9999.0);
        let low = (0.4, 0.63, Complex64::new(0.011, 0.058_983_05));
        assert_state(
            radial(
                low,
                &[
                    (
                        cable(0.445, 0.64, 0.08),
                        load(0.0, 0.0),
                        Some(([0.157, 1.02], (0.0, 0.1377))),
                    ),
                    (
                        cable(0.463, 0.2, 0.08),
                        load(0.0, 0.0),
                        Some(([0.1683, 1.0], nobody_means)),
                    ),
                ],
            ),
            &[1.0, 0.9608, 1.02, 1.0],
            &[],
        );
        assert_state(
            radial(
                low,
                &[
                    (
                        cable(0.387, 0.64, 0.08),
                        load(0.0203, 0.0051),
                        Some(([0.1424, 1.0], nobody_means)),
                    ),
                    (cable(0.235, 0.32, 0.08), load(0.0, 0.0), None),
                    (
                        cable(0.376, 0.32, 0.08),
                        load(0.0, 0.0),
                        Some(([0.1628, 1.02], (-0.0499, 0.0499))),
                    ),
                ],
            ),
            &[1.0, 0.9545, 1.0, 1.0582, 1.1545],
            &[],
        );
        assert_state(
            radial(
                low,
                &[
                    (
                        cable(0.2065, 0.2, 0.08),
                        load(0.1199, 0.03),
                        Some(([0.0, 1.02], nobody_means)),
                    ),
                    (
                        cable(0.2622, 0.64, 0.08),
                        load(0.1639, 0.041),
                        Some(([0.0, 1.0], (-0.0247, 0.0247))),
                    ),
                ],
            ),
            &[1.0, 1.051, 1.02, 0.8033],
            &[3],
        );
        assert_state(
            radial(
                low,
                &[
                    (
                        cable(0.1248, 0.32, 0.08),
                        load(0.0, 0.0),
                        Some(([0.0, 1.05], nobody_means)),
                    ),
                    (
                        cable(0.3045, 0.64, 0.08),
                        load(0.1574, 0.063),
                        Some(([0.0, 1.02], (0.0, 0.1554))),
                    ),
                ],
            ),
            &[1.0, 1.0721, 1.05, 0.8201],
            &[3],
        );
        let medium = (20.0, 40.0, Complex64::new(0.004, 0.129_938_4));
        assert_state(
            radial(
                medium,
                &[
                    (
                        cable(9.884, 0.2, 0.11),
                        load(2.0903, 0.5226),
                        Some(([0.0, 1.02], nobody_means)),
                    ),
                    (
                        cable(18.218, 0.64, 0.11),
                        load(6.6464, 1.6616),
                        Some(([0.0, 1.02], (0.0, 2.3635))),
                    ),
                ],
            ),
            &[1.0, 1.0397, 1.02, 0.7708],
            &[3],
        );
        assert_state(
            radial(
                medium,
                &[
                    (
                        cable(10.876, 0.32, 0.11),
                        load(4.403, 0.4403),
                        Some(([9.5768, 1.02], nobody_means)),
                    ),
                    (
                        cable(8.526, 0.64, 0.11),
                        load(10.768, 4.3072),
                        Some(([0.0, 1.02], (-10.4092, 10.4092))),
                    ),
                ],
            ),
            &[1.0, 1.0529, 1.02, 0.8575],
            &[3],
        );
    }

    #[test]
    fn the_voltage_at_the_end_of_a_line_rises_with_reactive_power_up_to_a_point() {
        // Nothing but reactive power Q at the end of r + jx, behind 1 p.u.:
        // |V|^2 = (1 + 2Qx + s) / 2 with s^2 = 1 + 4Qx - 4Q^2 r^2, and that
        // is largest at Q = x / r^2, 0.1 here, with |V|^2 = 1 + x^2 / r^2.
        let (r, x) = (1.0, 0.1);
        let squared = |q: f64| {
            let root = (1.0 + 4.0 * q * x - 4.0 * (q * r).powi(2)).sqrt();
            ((1.0 + 2.0 * q * x + root) / 2.0, root)
        };
        let slope = |q: f64| {
            let (squared, root) = squared(q);
            (x + (x - 2.0 * q * r * r) / root) / (2.0 * squared.sqrt())
        };
        assert!((squared(0.1).0 - 1.01).abs() < 1e-12 && slope(0.1).abs() < 1e-12);
        let y = Complex64::new(r, x).inv();
        let entries = [(0, 0, y), (1, 1, y), (0, 1, -y), (1, 0, -y)];
        let options = NewtonOptions {
            tolerance_pu: 1e-12,
            ..NewtonOptions::default()
        };
        for (q, less) in [(0.05, false), (0.099, false), (0.101, true), (0.3, true)] {
            let problem = PfProblem {
                base_mva: 1.0,
                ybus: CscMatrix::from_triplets(2, 2, &entries),
                bus_types: vec![BusType::Ref, BusType::Pv],
                s_sched: vec![Complex64::ZERO; 2],
                v_start: vec![Complex64::ONE, Complex64::new(1.05, 0.0)],
                i_sched: Vec::new(),
            };
            let limits = ReactiveLimits {
                ranges: &[None, Some((-q, q))],
                counted: &[],
                magnitudes: None,
            };
            let appraise = |v: &[Complex64], rows: &[usize]| appraisal(&problem, v, rows);
            let mut solves = Solves::new(&problem, &limits, &options, &appraise);
            let does = vec![Does::Hold, Does::Highest];
            let state = solves.state::<DefaultLu>(does, None).unwrap();
            let voltage = state.solution.voltages[1].norm();
            assert!((voltage - squared(q).0.sqrt()).abs() < 1e-9);
            // what the cable loses is what the source feeds in
            let current = q / voltage;
            let lost = state.solution.appraisal.losses_pu;
            assert!((lost - r * current * current).abs() < 1e-9);
            let found = solves.slopes::<DefaultLu>(&state, &[1]).unwrap();
            assert!((found[0][0] - slope(q)).abs() < 1e-7, "{found:?}");
            // it is below its setpoint, and would hold it with less
            assert!(state.astray.is_empty());
            let falling = solves.falling::<DefaultLu>(&state);
            let would: Vec<_> = (falling.iter())
                .map(|one| (one.row, one.would, one.or_else))
                .collect();
            let expected = [(1, Does::Hold, Does::Least)];
            assert_eq!(would, if less { &expected[..] } else { &[] }, "{q}");
        }
    }

    #[test]
    fn whether_voltages_rise_together_is_seen_from_all_slopes() {
        let is = |columns: &[&[f64]]| {
            is_positive_definite(&columns.iter().map(|c| c.to_vec()).collect::<Vec<_>>())
        };
        assert!(is(&[]) && is(&[&[1.0]]) && !is(&[&[-1.0]]) && !is(&[&[f64::NAN]]));
        assert!(is(&[&[1.0, 0.9], &[0.9, 1.0]]));
        // each rises with its own reactive power, but if the other one holds
        // its voltage it falls: 1 - 1.1^2 is less than nothing
        assert!(!is(&[&[1.0, 1.1], &[1.1, 1.0]]));
        // here it rises more then
        assert!(is(&[&[1.0, 1.1], &[-1.1, 1.0]]));
        // the two ends of a bus coupler
        assert!(is(&[&[1.0, 1.0], &[1.0, 1.0 - 1e-12]]));
        assert!(!is(&[&[1.0, 1.0], &[1.0, 0.99]]));
        let three = [[2.0, -1.0, 0.0], [-1.0, 2.0, -1.0], [0.0, -1.0, 2.0]];
        let mut three: Vec<&[f64]> = three.iter().map(|column| &column[..]).collect();
        assert!(is(&three));
        three[2] = &[0.0, -1.0, 0.6];
        assert!(!is(&three));
    }

    #[test]
    fn a_bus_without_a_voltage_is_no_result_and_no_error() {
        // What a constant current takes goes to nothing with the voltage, and
        // so do most iterations here, at the end of 1.1 km of cable. That was
        // called a solution. And in a few feeders like it, with ten steps, the
        // voltage got to 1e-170 p.u., from where the next solve cannot start.
        let load = Complex64::new;
        let (mut problem, limits) = radial(
            (0.4, 0.63, Complex64::new(0.011, 0.058_983_05)),
            &[
                (
                    cable(0.297, 0.125, 0.08),
                    load(0.0, 0.0),
                    Some(([0.0, 1.05], (-0.1788, 0.1788))),
                ),
                (
                    cable(0.428, 0.32, 0.08),
                    load(0.005, 0.0013),
                    Some(([0.0413, 1.0], (-0.1417, 0.1417))),
                ),
                (
                    cable(0.387, 0.64, 0.08),
                    load(0.0, 0.0),
                    Some(([0.0, 1.05], (0.0, 0.1519))),
                ),
            ],
        );
        problem.i_sched = vec![Complex64::ZERO; 5];
        problem.i_sched[2] = -load(0.0502, 0.0126);
        problem.i_sched[4] = -load(0.1866, 0.0187);
        let magnitudes = magnitudes(&problem);
        let ranges = ReactiveLimits {
            ranges: &limits,
            counted: &[],
            magnitudes: Some(&magnitudes),
        };
        for max_iterations in 5..40 {
            let options = NewtonOptions {
                max_iterations,
                ..NewtonOptions::default()
            };
            for held in [HeldRows::Stay, HeldRows::Return] {
                let appraise = |v: &[Complex64], rows: &[usize]| appraisal(&problem, v, rows);
                let solved = solve_with_reactive_limits::<DefaultLu>(
                    &problem, &ranges, held, &options, &appraise,
                )
                .unwrap();
                let lowest = solved.voltages.iter().map(|v| v.norm());
                let lowest = lowest.fold(f64::INFINITY, f64::min);
                assert!(
                    lowest > 0.4 || !solved.report.converged,
                    "{max_iterations} {held:?} {solved:?}"
                );
            }
        }
    }

    #[test]
    fn where_much_is_lost_machines_that_hold_their_voltage_count_too() {
        // 2 MW behind 630 kVA, nearly all of it lost in the cables. The
        // machine in the middle held its voltage with 0.37 Mvar taken in,
        // though the voltage there falls the less it takes: 2.05 MW were
        // lost. With its 0.4 Mvar it stands above its setpoint, the one before
        // it holds its own, and 1.73 MW are.
        assert_state(
            low_feeder(&[
                (0.4, 0.0, Some([800.0, 1.02, 100.0])),
                (0.3, 50.0, Some([600.0, 1.05, 400.0])),
                (0.1, 100.0, Some([600.0, 1.05, 300.0])),
            ]),
            &[1.0, 0.8491, 1.02, 1.1802, 1.2170],
            &[],
        );
        // 1.73 MW and 1.42 MW
        assert_state(
            low_feeder(&[
                (0.4, 150.0, Some([800.0, 1.05, 100.0])),
                (0.3, 50.0, Some([600.0, 1.02, 400.0])),
                (0.1, 0.0, Some([400.0, 1.0, 300.0])),
            ]),
            &[1.0, 0.8659, 1.0151, 1.1584, 1.1869],
            &[2],
        );
    }

    #[test]
    fn the_search_goes_past_solutions_at_which_no_network_is_operated() {
        // with more than a quarter of a turn across a cable, or voltages
        // below half the nominal one
        assert_state(
            low_feeder(&[
                (0.3, 100.0, Some([0.0, 1.0, 200.0])),
                (0.4, 200.0, None),
                (0.4, 100.0, Some([800.0, 1.02, 200.0])),
            ]),
            &[1.0, 0.9790, 0.9934, 1.0616, 1.2812],
            &[2],
        );
    }

    #[test]
    fn one_machine_holds_its_voltage_and_the_next_one_takes_in_its_most() {
        // 0.4 kV, 4.5 km from a grid at 1.05 p.u.: there is no solution with
        // the voltage of both held, nor with neither, both at their highest or
        // both at their lowest reactive power. (It did not converge.)
        let load = Complex64::new(0.0528, 0.035);
        let (mut problem, limits) = radial(
            (0.4, 100.0, Complex64::new(0.0, 0.06)),
            &[
                (
                    cable(4.46, 0.642, 0.083),
                    Complex64::ZERO,
                    Some(([0.0528, 1.05], (-0.11, 0.136))),
                ),
                (
                    cable(0.345, 0.32, 0.082),
                    load,
                    Some(([0.0055, 0.98], (-0.0306, 0.075))),
                ),
            ],
        );
        problem.v_start[0].re = 1.05;
        let states = all_solutions(&problem, &limits);
        let of_each = states.iter().map(|v| losses(&problem, v));
        let least = of_each.fold(f64::INFINITY, f64::min);
        assert!((least - 0.005).abs() < 1e-3, "{least}");
        let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
        assert!((losses(&problem, &solved.voltages) - least).abs() < 1e-9);
        assert_state((problem, limits), &[1.05, 1.05, 1.05, 1.0054], &[]);
    }

    #[test]
    fn what_all_combinations_find_on_a_weak_feeder_is_found() {
        let (mut some, mut most) = (0, 0);
        for seed in 0..400 {
            let mut draw = Draw(31_000_000 + 1000 * seed);
            let mut one_of = |from: &[f64]| from[draw.below(from.len())];
            let mut sections = Vec::new();
            for _ in 0..one_of(&[2.0, 3.0]) as usize {
                let km = one_of(&[0.1, 0.2, 0.3, 0.4]);
                let load_kw = one_of(&[0.0, 100.0, 200.0, 300.0, 400.0]);
                let has_machine = one_of(&[0.0, 1.0, 1.0]) > 0.0;
                let mut machine = || {
                    let kw = one_of(&[0.0, 200.0, 400.0, 600.0, 800.0]);
                    let setpoint = one_of(&[1.0, 1.02, 1.05]);
                    [kw, setpoint, one_of(&[100.0, 200.0, 300.0, 400.0])]
                };
                sections.push((km, load_kw, has_machine.then(&mut machine)));
            }
            let (problem, limits) = low_feeder(&sections);
            let lowest = |v: &[Complex64]| v.iter().map(|v| v.norm()).fold(9.0, f64::min);
            let usual = all_solutions(&problem, &limits);
            let usual = usual.iter().filter(|v| is_usual(&problem, v));
            let Some(highest) = usual.map(|v| lowest(v)).max_by(f64::total_cmp) else {
                continue;
            };
            let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
            assert!(solved.report.converged, "{seed} {sections:?}");
            assert!(solved.against_setpoint.is_empty(), "{seed} {sections:?}");
            assert!(is_usual(&problem, &solved.voltages), "{seed} {sections:?}");
            assert!(lowest(&solved.voltages) > highest - 1e-6, "{seed}");
            some += 1;
            most = most.max(solved.solves);
        }
        // the most where a state stays in doubt, from all five beginnings
        assert!(some > 300 && most < 200, "{some} {most}");
    }

    #[test]
    fn feeders_from_one_busbar_are_what_they_are_alone() {
        // The voltage of the busbar is given, so they do not act on each
        // other. Weak ones, near the most that they can carry: a beginning
        // that leads nowhere for one of them led nowhere for all.
        let mut feeders = Vec::new();
        let mut alone = vec![Complex64::ONE];
        let mut solves = 0;
        for seed in 0..60 {
            let mut draw = Draw(47_000_000 + 1000 * seed);
            let mut one_of = |from: &[f64]| from[draw.below(from.len())];
            let mut sections = Vec::new();
            for _ in 0..3 {
                let km = one_of(&[0.1, 0.2, 0.3, 0.4]);
                let load_kw = one_of(&[0.0, 100.0, 200.0, 300.0, 400.0]);
                let kw = one_of(&[0.0, 200.0, 400.0, 600.0, 800.0]);
                let setpoint = one_of(&[1.0, 1.02, 1.05]);
                let machine = [kw, setpoint, one_of(&[100.0, 200.0, 300.0, 400.0])];
                sections.push((km, load_kw, Some(machine)));
            }
            let feeder = low_feeder(&sections);
            let solved = solve(&feeder.0, &feeder.1, HeldRows::Return, &Default::default());
            if solved.report.converged && solved.against_setpoint.is_empty() {
                alone.extend(&solved.voltages[1..]);
                feeders.push(feeder);
                solves += solved.solves;
            }
        }
        assert!(feeders.len() > 30, "{}", feeders.len());
        let (problem, limits) = together(&feeders, true);
        let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
        assert!(solved.report.converged && solved.against_setpoint.is_empty());
        assert!(as_controllers_have_it(&problem, &limits, &solved.voltages));
        assert!(largest_difference(&solved.voltages, &alone) < 1e-7);
        // nor does it take many more solves than all of them do alone
        assert!(solved.solves < solves + 100, "{} {solves}", solved.solves);
    }

    /// Weak feeders of 0.4 kV with a machine at one to three buses, most of
    /// them near the most that they can carry or beyond it.
    fn overloaded_feeder(seed: u64) -> WithLimits {
        let mut draw = Draw(53_000_000 + 1000 * seed);
        let mut one_of = |from: &[f64]| from[draw.below(from.len())];
        let mut sections = Vec::new();
        for _ in 0..one_of(&[2.0, 3.0]) as usize {
            let km = one_of(&[0.2, 0.4, 0.6, 0.8]);
            let load_kw = one_of(&[0.0, 100.0, 200.0, 300.0, 400.0]);
            let kw = one_of(&[0.0, 200.0, 400.0, 600.0, 800.0]);
            let setpoint = one_of(&[0.98, 1.0, 1.02, 1.05]);
            let machine = [kw, setpoint, one_of(&[50.0, 100.0, 200.0, 400.0])];
            sections.push((km, load_kw, Some(machine)));
        }
        low_feeder(&sections)
    }

    /// What a network comes to if everything that is fed in and taken from it
    /// is raised from nothing, and its machines hold their voltages as far as
    /// their limits let them. Between two levels they go on with what they do
    /// where that leads to a state nearby, and else to the nearest one of all.
    /// `None` if there is none nearby any more.
    fn raised_from_nothing((problem, limits): &WithLimits) -> Option<Vec<Complex64>> {
        let (mut last, mut now) = (0, problem.v_start.clone());
        for level in 0..=50 {
            let mut there = problem.clone();
            for s in &mut there.s_sched {
                *s *= f64::from(level) / 50.0;
            }
            let near = |combination| {
                let v = solution_of(combination, &there, limits, &now)?;
                let far = largest_difference(&v, &now);
                (level == 0 || far < 0.1).then_some((far, combination, v))
            };
            let of_all = || {
                let all = (0..combinations(limits)).filter_map(near);
                all.min_by(|a, b| a.0.total_cmp(&b.0))
            };
            (_, last, now) = near(last).or_else(of_all)?;
        }
        Some(now)
    }

    #[test]
    fn a_network_has_the_state_that_it_comes_to_from_no_load() {
        // Some of them come to more than one and a half times the nominal
        // voltage, with more fed in at their end than the cables are made
        // for. The search went past that, to another state with more losses.
        let (mut some, mut high) = (0, 0);
        for seed in 0..150 {
            let network = overloaded_feeder(seed);
            let (problem, limits) = &network;
            let reached = raised_from_nothing(&network);
            let Some(reached) = reached.filter(|v| is_usual(problem, v)) else {
                continue;
            };
            let solved = solve(problem, limits, HeldRows::Return, &Default::default());
            assert!(solved.report.converged && solved.against_setpoint.is_empty());
            let far = largest_difference(&reached, &solved.voltages);
            assert!(far < 1e-6, "{seed} {:?} {reached:?}", solved.voltages);
            some += 1;
            high += usize::from(reached.iter().any(|v| v.norm() > 1.5));
        }
        assert!(some > 70 && high > 3, "{some} {high}");
    }

    /// Two rows: `voltage` is given at the first, and the second takes
    /// `load_mw` from it without losing much.
    fn neighbour(voltage: f64, load_mw: f64) -> WithLimits {
        let y = Complex64::new(1.0, 10.0).inv() * 1e5;
        let entries = [(0, 0, y), (0, 1, -y), (1, 0, -y), (1, 1, y)];
        let problem = PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(2, 2, &entries),
            bus_types: vec![BusType::Ref, BusType::Pq],
            s_sched: vec![Complex64::ZERO, Complex64::new(-load_mw, 0.0)],
            v_start: vec![Complex64::new(voltage, 0.0); 2],
            i_sched: Vec::new(),
        };
        (problem, vec![None; 2])
    }

    #[test]
    fn what_is_beside_a_feeder_does_not_decide_what_becomes_of_it() {
        // One neighbour carries so much that what the feeder loses is next to
        // nothing of it. The other one has a voltage at which no network is
        // operated whatever is taken from it. Beside them these feeders went
        // to another state, or to one where they have none.
        let of = |(problem, limits): &WithLimits| {
            solve(problem, limits, HeldRows::Return, &Default::default())
        };
        let (large, odd) = (neighbour(1.0, 100.0), neighbour(0.4, 0.001));
        // which of them have a state, one but for a machine that should hold
        // its voltage, or no power flow that is solved
        let mut kinds = [0; 3];
        for seed in [4, 2168, 3586, 5825, 6210, 7716, 9756, 14810, 15849] {
            let feeder = overloaded_feeder(seed);
            let n = feeder.1.len();
            let alone = of(&feeder);
            let is_solved = alone.report.converged;
            let kind = match alone.against_setpoint.is_empty() {
                _ if !is_solved => 2,
                has_a_state => usize::from(!has_a_state),
            };
            kinds[kind] += 1;
            for other in [&large, &odd] {
                let both = of(&together(&[feeder.clone(), other.clone()], false));
                assert_eq!(both.report.converged, is_solved, "{seed}");
                if is_solved {
                    assert_eq!(both.limited, alone.limited, "{seed}");
                    assert_eq!(both.against_setpoint, alone.against_setpoint, "{seed}");
                    let there = &both.voltages[..n];
                    assert!(largest_difference(there, &alone.voltages) < 1e-7, "{seed}");
                }
            }
        }
        assert_eq!(kinds, [3, 1, 5]);
    }

    #[test]
    fn all_parts_that_are_not_solved_are_given() {
        // 4525 MW, `1 / (2 (|z| + r))`, are the most that a neighbour can take.
        // It was the first of them that was given, and in pandapower's way
        // none, nor where the numbers overflowed.
        let taking = |loads: [f64; 4]| loads.map(|load_mw| neighbour(1.0, load_mw));
        for held_rows in [HeldRows::Return, HeldRows::Stay] {
            for from_one_busbar in [true, false] {
                let its_own = |k: usize| vec![if from_one_busbar { 1 + k } else { 2 * k + 1 }];
                let came_to = |(problem, limits): &WithLimits| {
                    solve(problem, limits, held_rows, &Default::default())
                };
                let of = |loads| {
                    let parts = taking(loads);
                    let solved = came_to(&together(&parts, from_one_busbar));
                    let (report, steps) = (solved.report, solved.iterations);
                    // Those of all that are solved, or of the others: the most
                    // steps of all were given with a part that took fewer.
                    if held_rows == HeldRows::Return {
                        let mut each: Vec<_> = parts.iter().map(came_to).collect();
                        each.retain(|part| part.report.converged == report.converged);
                        let most = |of: fn(&LimitedSolution) -> f64| {
                            each.iter().map(of).fold(0.0, f64::max)
                        };
                        assert_eq!(steps as f64, most(|part| part.iterations as f64));
                        let last = report.iterations as f64;
                        assert_eq!(last, most(|part| part.report.iterations as f64));
                        assert_eq!(report.mismatch_pu, most(|part| part.report.mismatch_pu));
                    }
                    let unsolved = solved.unsolved.iter().map(Part::its_own);
                    (unsolved.collect::<Vec<_>>(), report)
                };
                let (unsolved, report) = of([100.0, 4500.0, 200.0, 4000.0]);
                assert!(unsolved.is_empty() && report.converged && report.iterations > 4);
                let (unsolved, report) = of([100.0, 5000.0, 200.0, 6000.0]);
                assert_eq!(unsolved, [its_own(1), its_own(3)]);
                assert!(!report.converged && report.mismatch_pu > 1.0);
                let (unsolved, report) = of([100.0, 200.0, 1e200, 300.0]);
                assert_eq!(unsolved, [its_own(2)]);
                assert!(!report.converged && report.mismatch_pu > 1e100);
                // which it does not where the steps are controlled
                let overflows = report.mismatch_pu == f64::INFINITY;
                assert_eq!(overflows, held_rows == HeldRows::Stay);
            }
            // one that does not fall apart has no parts to give
            let (problem, limits) = neighbour(1.0, 5000.0);
            let solved = solve(&problem, &limits, held_rows, &Default::default());
            assert!(!solved.report.converged && solved.unsolved.is_empty());
        }
    }

    #[test]
    fn what_is_wrong_with_a_part_is_said_of_the_rows_of_the_network() {
        let feeder = low_feeder(&[(0.1, 100.0, None)]);
        let error_beside_it = |part: WithLimits| {
            let (problem, ranges) = together(&[feeder.clone(), part], false);
            let limits = ReactiveLimits {
                ranges: &ranges,
                counted: &[],
                magnitudes: None,
            };
            solve_with_reactive_limits::<DefaultLu>(
                &problem,
                &limits,
                HeldRows::Return,
                &Default::default(),
                &|v, rows| appraisal(&problem, v, rows),
            )
            .unwrap_err()
        };
        // two rows without a reference row, and one without a branch
        let (mut problem, limits) = neighbour(1.0, 0.1);
        problem.bus_types[0] = BusType::Pq;
        assert!(matches!(
            error_beside_it((problem.clone(), limits)),
            NewtonError::IslandWithoutReference { bus: 3, buses: 2 }
        ));
        problem.ybus = CscMatrix::from_triplets(1, 1, &[]);
        problem.bus_types.pop();
        problem.s_sched.pop();
        problem.v_start.pop();
        assert!(matches!(
            error_beside_it((problem, vec![None])),
            NewtonError::IsolatedBus { bus: 3 }
        ));
    }

    /// The same network with one more machine behind `z` per unit at a row,
    /// without limits, and with a setpoint of 0.4 p.u.
    fn with_an_odd_setpoint(network: &WithLimits, row: usize, z: Complex64) -> WithLimits {
        let (mut problem, mut limits) = network.clone();
        let n = limits.len();
        let mut entries: Vec<_> = problem.ybus.entries().collect();
        let y = z.inv();
        entries.extend([(row, row, y), (n, n, y), (row, n, -y), (n, row, -y)]);
        problem.ybus = CscMatrix::from_triplets(n + 1, n + 1, &entries);
        problem.bus_types.push(BusType::Pv);
        problem.s_sched.push(Complex64::ZERO);
        problem.v_start.push(Complex64::new(0.4, 0.0));
        limits.push(None);
        (problem, limits)
    }

    #[test]
    fn data_that_make_one_voltage_odd_are_no_excuse_for_another() {
        // A setpoint of 0.4 p.u. behind an impedance so large that it hardly
        // matters to the others. No network is operated at that voltage, and
        // so solutions passed in which none is at the end of the feeder.
        for seed in [1268, 3598, 47598, 56141, 57232, 57240, 75730, 78971] {
            let feeder = overloaded_feeder(seed);
            let n = feeder.1.len();
            let of = |(problem, limits): &WithLimits| {
                solve(problem, limits, HeldRows::Return, &Default::default())
            };
            let alone = of(&feeder);
            assert!(is_usual(&feeder.0, &alone.voltages), "{seed}");
            let both = with_an_odd_setpoint(&feeder, 1, Complex64::new(0.0, 20.0));
            let solved = of(&both);
            assert!(solved.report.converged && solved.against_setpoint.is_empty());
            let there = &solved.voltages[..n];
            assert!(is_usual(&feeder.0, there), "{seed} {there:?}");
            assert!(largest_difference(there, &alone.voltages) < 0.05, "{seed}");
            assert!(!is_usual(&both.0, &solved.voltages), "{seed}");
        }
    }

    #[test]
    fn odd_voltages_that_the_data_make_are_no_reason_to_search_on() {
        // a bus with half its nominal voltage, say, has 2 p.u. in any state
        let mut solves = [0, 0];
        for seed in 0..20 {
            let (problem, ranges) = feeder(&random_feeder(8, seed, 1.0));
            let magnitudes = magnitudes(&problem);
            let limits = ReactiveLimits {
                ranges: &ranges,
                counted: &[],
                magnitudes: Some(&magnitudes),
            };
            let with = |is_odd: bool| {
                let options = NewtonOptions::default();
                solve_with_reactive_limits::<DefaultLu>(
                    &problem,
                    &limits,
                    HeldRows::Return,
                    &options,
                    &|v, rows| Appraisal {
                        odd_rows: if is_odd { rows.to_vec() } else { Vec::new() },
                        ..appraisal(&problem, v, rows)
                    },
                )
                .unwrap()
            };
            let (usual, odd) = (with(false), with(true));
            assert!(largest_difference(&usual.voltages, &odd.voltages) < 1e-7);
            assert!(odd.against_setpoint.is_empty());
            solves[0] += usual.solves;
            solves[1] += odd.solves;
        }
        assert!(solves[1] <= 2 * solves[0], "{solves:?}");
    }
}
