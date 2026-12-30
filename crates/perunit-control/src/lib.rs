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

use std::collections::HashSet;

use perunit_numeric::{BusType, Complex64, DcProblem, PfProblem};
use perunit_solve::dc::solve_dc;
use perunit_solve::linear::SparseLu;
use perunit_solve::newton::{NewtonError, NewtonOptions, NewtonReport, NewtonSolver};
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

/// Whether voltages that solve a power flow are such that a network is
/// operated at them: none far below or above the nominal one, and no more than
/// a quarter of a turn across a branch. The equations have other solutions
/// too. The layers below know the branches and what is far.
pub type IsNormal<'a> = &'a dyn Fn(&[Complex64]) -> bool;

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
    /// How many power flows were solved, or tried.
    pub solves: usize,
    /// The rows held at a limit in the end.
    pub limited: Vec<Limited>,
    /// Those among them whose voltage is on the wrong side of the setpoint
    /// for the limit they are held at. With [`HeldRows::Return`] there are
    /// none unless the network has no solution, or none that was found, in
    /// which they hold their voltage; not looked for with
    /// [`HeldRows::Stay`].
    pub against_setpoint: Vec<usize>,
}

/// By how much a voltage has to be beyond its setpoint, per unit, for a row
/// held at a limit to take it back whatever that means for its reactive
/// power. One that is closer takes it back if that changes its reactive power
/// by more than the solution is uncertain by ([`Solves::changes_much`]).
const BEYOND_SETPOINT_PU: f64 = 1e-7;

/// Near the most that lines can carry a power flow has two solutions that both
/// look like a network in operation, and the one with the lower voltages is
/// none. So a solution with a voltage below the first of these, per unit, and
/// by more than the second below the lowest of the state it comes from, is
/// compared with the one from the other start, if there is one. Where a state
/// is hard to find all solutions are: with machines that support the voltage
/// the two can both be close to the nominal one.
const LOW_PU: f64 = 0.9;
const FALLS_PU: f64 = 0.01;

/// How often in a row a change of all rows that are astray may leave no fewer
/// astray than the best state so far, before single rows are changed.
const PATIENCE: usize = 3;

/// After how many solves the search for a state every controller would leave
/// ends, and after how many in a row that left no fewer rows astray.
const SOLVES: usize = 100;
const WITHOUT_PROGRESS: usize = 20;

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
/// they hold their voltage instead, for a limit can be a number that nobody
/// means. Then with all machines at their highest reactive power, which is
/// what a network near the most its lines can carry needs, and with all at
/// their lowest.
///
/// Near that most a power flow has two solutions, and a network is operated
/// at the one with the higher voltages. So where a solution has low ones, and
/// everywhere from the second beginning on, the one from another start is
/// compared with it. A solution at which no network is operated (`is_normal`)
/// is gone past like one that some controller would leave, unless the
/// voltages are as odd before anything is taken from the network: then it is
/// the data that make them so.
///
/// If no state is found that meets the conditions at every row and `is_normal`,
/// the result is one in which no row is beyond a limit: one that is normal if
/// there is any, and of those the one in which the voltages that are on the
/// wrong side of their setpoint are so by the least, all together. Their rows
/// are named in `against_setpoint`.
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
    is_normal: IsNormal<'_>,
) -> Result<LimitedSolution, NewtonError> {
    let n = problem.n_bus();
    assert_eq!(limits.ranges.len(), n, "one entry per row");
    assert!(
        limits.counted.is_empty() || limits.counted.len() == n,
        "no entries or one per row"
    );
    let mut solves = Solves {
        problem,
        limits,
        options,
        is_normal,
        current: problem.clone(),
        spread: limits.magnitudes.cloned(),
        iterations: 0,
        count: 0,
        is_hard: false,
    };
    let state = match held_rows {
        HeldRows::Stay => solves.until_none_exceeds::<L>()?,
        HeldRows::Return => solves.until_none_is_astray::<L>()?,
    };
    Ok(LimitedSolution {
        report: state.report,
        iterations: solves.iterations,
        solves: solves.count,
        limited: solves.limited(&state.does),
        against_setpoint: state.astray.iter().map(|astray| astray.row).collect(),
        voltages: state.voltages,
    })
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
}

/// A solution, and the rows at which a voltage controller would not leave it.
#[derive(Debug)]
struct State {
    /// What the machines do, for every row.
    does: Vec<Does>,
    voltages: Vec<Complex64>,
    /// Whether a network is operated at such voltages ([`IsNormal`]).
    is_normal: bool,
    report: NewtonReport,
    /// The rows furthest from where they would be first.
    astray: Vec<Astray>,
}

/// A row beyond a limit, or held with the voltage on the wrong side.
#[derive(Debug, Clone, Copy)]
struct Astray {
    row: usize,
    /// What its machines would do.
    would: Does,
    /// By how much it is off, as a voltage per unit.
    by_pu: f64,
}

impl State {
    /// What is done when some of the rows astray do what they would.
    fn changed(&self, rows: &[Astray]) -> Vec<Does> {
        let mut does = self.does.clone();
        for astray in rows {
            does[astray.row] = astray.would;
        }
        does
    }

    /// The same, but with those that did nothing yet holding their voltage
    /// instead of going to a limit.
    fn changed_to_hold(&self, rows: &[Astray]) -> Vec<Does> {
        let mut does = self.changed(rows);
        for astray in rows {
            if self.does[astray.row] == Does::Least {
                does[astray.row] = Does::Hold;
            }
        }
        does
    }

    /// Whether every row holds its voltage or is held at a limit, and none
    /// is beyond one.
    fn within_limits(&self) -> bool {
        !self.does.contains(&Does::Least)
            && self.astray.iter().all(|astray| astray.would == Does::Hold)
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
    is_normal: IsNormal<'a>,
    /// The problem with the rows held that are held now.
    current: PfProblem,
    /// [`ReactiveLimits::magnitudes`], for the rows that hold their voltage
    /// now.
    spread: Option<DcProblem>,
    iterations: usize,
    count: usize,
    /// Whether nothing was found from the first beginning.
    is_hard: bool,
}

impl Solves<'_> {
    fn solve<L: SparseLu>(&mut self) -> Result<(Vec<Complex64>, NewtonReport), NewtonError> {
        self.count += 1;
        let mut solver: NewtonSolver<L> = NewtonSolver::new(&self.current)?;
        let report = solver.solve(&self.current, self.options)?;
        self.iterations += report.iterations;
        Ok((solver.voltages().to_vec(), report))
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
    /// voltage.
    fn fed_in(&self, row: usize, does: Does) -> Option<f64> {
        let (low, high) = self.range(row)?;
        match does {
            Does::Hold => None,
            Does::Lowest => Some(low),
            Does::Highest => Some(high),
            Does::Least => Some(high.min(low.max(0.0))),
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
            let (voltages, report) = self.solve::<L>()?;
            let exceeding = self.exceeding(&does, &voltages);
            if exceeding.is_empty() {
                return Ok(State {
                    does,
                    is_normal: (self.is_normal)(&voltages),
                    voltages,
                    report,
                    astray: Vec::new(),
                });
            }
            for (row, limit, _) in exceeding {
                does[row] = limit;
                let q_pu = self.fed_in(row, limit).expect("it has limits");
                self.hold(row, q_pu);
            }
            self.current.v_start = voltages;
        }
    }

    fn until_none_is_astray<L: SparseLu>(&mut self) -> Result<State, NewtonError> {
        let mut seen = HashSet::new();
        let mut beginnings = Vec::new();
        // the best that can stand for a result
        let mut best: Option<State> = None;
        for all in [Does::Hold, Does::Least, Does::Highest, Does::Lowest] {
            let does = self.all_do(all);
            if beginnings.contains(&does) {
                continue;
            }
            beginnings.push(does.clone());
            self.is_hard = beginnings.len() > 1;
            let Some(first) = self.state::<L>(does, None) else {
                continue;
            };
            // With all machines at a limit that many of them would leave there
            // is nearly always a solution. It is a way to look for a state
            // that none would leave, and no result.
            let counts = matches!(all, Does::Hold | Does::Least);
            match self.search::<L>(first, &mut seen) {
                Some(found) if self.suits::<L>(&found) => return Ok(found),
                found => {
                    let found = found.filter(|found| counts || found.astray.is_empty());
                    best = better(best, found);
                }
            }
        }
        if let Some(best) = best {
            return Ok(best);
        }
        let mut last = self.until_none_exceeds::<L>()?;
        if !last.report.converged {
            return Ok(last);
        }
        last.astray = self.astray::<L>(&last.does, &last.voltages, &last.report);
        let found = self.search::<L>(last, &mut seen);
        Ok(found.expect("no row was beyond a limit in the first state"))
    }

    /// Whether a state is what is looked for: no controller would leave it,
    /// and a network is operated at its voltages, or would be but for its
    /// data.
    fn suits<L: SparseLu>(&mut self, state: &State) -> bool {
        state.astray.is_empty() && (state.is_normal || self.is_odd_without_load::<L>())
    }

    /// Whether the voltages are such that no network is operated at them
    /// before anything is taken from it. Then the data make them so, the
    /// nominal voltage of a bus, say, and there are no others to look for.
    fn is_odd_without_load<L: SparseLu>(&mut self) -> bool {
        self.current.bus_types.clone_from(&self.problem.bus_types);
        let magnitudes = self.spread::<L>(|row| self.problem.v_start[row].norm());
        let mut v = self.problem.v_start.clone();
        for (v, magnitude) in v.iter_mut().zip(magnitudes.into_iter().flatten()) {
            *v = Complex64::from_polar(magnitude, v.arg());
        }
        !(self.is_normal)(&v)
    }

    /// Every machine with limits does the same.
    fn all_do(&self, does: Does) -> Vec<Does> {
        let does_it = |row| match self.range(row) {
            // nothing to hold a voltage with
            Some((low, high)) if low >= high => Does::Highest,
            // no limit to be at
            Some((_, high)) if does == Does::Highest && high.is_infinite() => Does::Hold,
            Some((low, _)) if does == Does::Lowest && low.is_infinite() => Does::Hold,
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
        let begun = self.count;
        let (mut fewest, mut patience, mut enough) = (usize::MAX, PATIENCE, 0);
        // From another beginning there may be another solution for what was
        // done at voltages at which no network is operated.
        let mut odd = Vec::new();
        // the states on the way, each with some rows changed in the one before
        let mut way = vec![first];
        let mut best: Option<State> = None;
        let found = loop {
            let Some(state) = way.last() else {
                break best;
            };
            if self.suits::<L>(state) {
                break way.pop();
            }
            if !state.is_normal {
                odd.push(state.does.clone());
            }
            if (1..fewest).contains(&state.astray.len()) {
                (fewest, patience) = (state.astray.len(), PATIENCE);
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

    /// A state in which some of the rows that are astray in `state` do what
    /// they would: all of them if `together`, else half of them, and so on
    /// down to a single one. `None` if that leads to none that was not there
    /// before, with `enough` solves in all.
    fn next<L: SparseLu>(
        &mut self,
        state: &State,
        together: bool,
        seen: &mut HashSet<Vec<Does>>,
        enough: usize,
    ) -> Option<State> {
        let mut size = if together { state.astray.len() } else { 1 };
        let mut some = Vec::new();
        while size > 1 {
            some.push(&state.astray[..size]);
            size = size.div_ceil(2);
        }
        for rows in some.into_iter().chain(state.astray.chunks(1)) {
            for does in [state.changed(rows), state.changed_to_hold(rows)] {
                if self.count < enough
                    && seen.insert(does.clone())
                    && let Some(next) = self.state::<L>(does, Some(&state.voltages))
                {
                    return Some(next);
                }
            }
        }
        None
    }

    /// The solution with the machines doing this, if one is found: from the
    /// voltages `from`, or from a start of its own.
    fn state<L: SparseLu>(&mut self, does: Vec<Does>, from: Option<&[Complex64]>) -> Option<State> {
        self.current.bus_types.clone_from(&self.problem.bus_types);
        self.current.s_sched.clone_from(&self.problem.s_sched);
        for (row, &does) in does.iter().enumerate() {
            if let Some(q_pu) = self.fed_in(row, does) {
                self.hold(row, q_pu);
            }
        }
        let mut starts = vec![self.start_of_its_own::<L>()];
        if let Some(from) = from {
            starts.push(self.carried_on::<L>(from));
            // the better one last
            if self.mismatch(&starts[0]) < self.mismatch(&starts[1]) {
                starts.swap(0, 1);
            }
        }
        let lowest = |v: &[Complex64]| v.iter().map(|v| v.norm()).fold(f64::INFINITY, f64::min);
        let not_low = from.map_or(LOW_PU, |from| LOW_PU.min(lowest(from) - FALLS_PU));
        let mut found = None;
        // the best so far: normal or not, and its lowest voltage
        let mut best = (false, f64::NEG_INFINITY);
        while (self.is_hard || best < (true, not_low))
            && let Some(start) = starts.pop()
        {
            self.current.v_start = start;
            let Some((voltages, report)) = self.solution::<L>() else {
                continue;
            };
            let this = ((self.is_normal)(&voltages), lowest(&voltages));
            if this > best {
                (best, found) = (this, Some((voltages, report)));
            }
        }
        let (voltages, report) = found?;
        let (is_normal, _) = best;
        Some(State {
            astray: self.astray::<L>(&does, &voltages, &report),
            does,
            voltages,
            is_normal,
            report,
        })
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

    fn solution<L: SparseLu>(&mut self) -> Option<(Vec<Complex64>, NewtonReport)> {
        self.solve::<L>()
            .ok()
            .filter(|(_, report)| report.converged)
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
    fn astray<L: SparseLu>(
        &mut self,
        does: &[Does],
        voltages: &[Complex64],
        report: &NewtonReport,
    ) -> Vec<Astray> {
        let mut astray: Vec<Astray> = Vec::new();
        for (row, would, by) in self.exceeding(does, voltages) {
            // by about how much this moves the voltage there
            let by_pu = by / self.admittance_at(row);
            astray.push(Astray { row, would, by_pu });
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
            let (would, by_pu) = match does {
                Does::Hold => continue,
                Does::Highest => (Does::Hold, above),
                Does::Lowest => (Does::Hold, -above),
                Does::Least if above > 0.0 && low.is_finite() => (Does::Lowest, above),
                Does::Least if above < 0.0 && high.is_finite() => (Does::Highest, -above),
                Does::Least => (Does::Hold, above.abs().max(2.0 * BEYOND_SETPOINT_PU)),
            };
            let is_astray = by_pu > BEYOND_SETPOINT_PU
                || by_pu * self.admittance_at(row) > missing && {
                    let of_powers = || round_off::of_powers(&self.problem.ybus, voltages);
                    let rounding = rounding.get_or_insert_with(of_powers)[row];
                    self.changes_much::<L>(row, by_pu, missing.max(rounding))
                };
            if is_astray {
                astray.push(Astray { row, would, by_pu });
            }
        }
        astray.sort_by(|a, b| b.by_pu.total_cmp(&a.by_pu));
        astray
    }
}

/// The one of two states that can better stand for a result, if either can:
/// one at which a network is operated, and then the one less astray.
fn better(a: Option<State>, b: Option<State>) -> Option<State> {
    let [a, b] = [a, b].map(|state| state.filter(State::within_limits));
    match (a, b) {
        (Some(a), Some(b)) => {
            let worse = |state: &State| (!state.is_normal, state.off_by());
            Some(if worse(&b) < worse(&a) { b } else { a })
        }
        (a, b) => a.or(b),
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
        let usual = |v: &[Complex64]| is_usual(problem, v);
        solve_with_reactive_limits::<DefaultLu>(problem, &limits, held_rows, options, &usual)
            .unwrap()
    }

    /// Whether the voltages are between 0.5 and 1.5 per unit, with no more
    /// than a quarter of a turn across a branch.
    fn is_usual(problem: &PfProblem, v: &[Complex64]) -> bool {
        let ybus = &problem.ybus;
        let mut joined = (0..v.len()).flat_map(|column| {
            ybus.col_range(column)
                .map(move |p| (ybus.row_idx()[p], column))
        });
        v.iter().all(|v| (0.5..=1.5).contains(&v.norm()))
            && joined.all(|(row, column)| (v[row] * v[column].conj()).re >= 0.0)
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
    fn feeder(machines: &[[f64; 4]]) -> (PfProblem, Vec<Option<(f64, f64)>>) {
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
        assert!(solves < 225 * 7 && most <= 20, "{solves}, at most {most}");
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
    fn two_busbars(base_mva: f64, coupler_ohm: f64) -> (PfProblem, Vec<Option<(f64, f64)>>) {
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
        let mut solves = Solves {
            problem: &problem,
            limits: &limits,
            options: &options,
            is_normal: &|_| true,
            current: problem.clone(),
            spread: None,
            iterations: 0,
            count: 0,
            is_hard: false,
        };
        for (does, would) in [
            (Does::Hold, None),
            (Does::Lowest, None),
            (Does::Highest, None),
            (Does::Least, Some(Does::Hold)),
        ] {
            let does = vec![Does::Hold, does];
            solves.hold(1, 0.0);
            let (voltages, report) = solves.solve::<DefaultLu>().unwrap();
            assert_eq!(voltages[1], Complex64::ONE);
            let astray = solves.astray::<DefaultLu>(&does, &voltages, &report);
            assert_eq!(astray.first().map(|astray| astray.would), would);
            // nor is it a result if nothing better is found
            let state = State {
                does,
                voltages,
                is_normal: true,
                report,
                astray,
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
            let mut solves = Solves {
                problem: &problem,
                limits: &limits,
                options: &options,
                is_normal: &|_| true,
                current: problem.clone(),
                spread: magnitudes.cloned(),
                iterations: 0,
                count: 0,
                is_hard: false,
            };
            solves.hold(2, 1.0);
            let mut voltages = problem.v_start.clone();
            voltages[2] += above_pu;
            let report = NewtonReport {
                converged: true,
                iterations: 1,
                mismatch_pu: 0.0,
            };
            let does = [Does::Hold, Does::Hold, Does::Highest, Does::Hold];
            let astray = solves.astray::<DefaultLu>(&does, &voltages, &report);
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
        // 0.2 p.u., and from 0.3 Newton's method goes to the lower one. A
        // machine on a line of its own has a voltage to hold, so that there
        // is another start to try.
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
        assert!((voltage_with(None) - 0.2).abs() < 1e-7);
        assert!((voltage_with(Some((-1.0, 1.0))) - 0.8).abs() < 1e-7);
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
                &|v| is_usual(&problem, v),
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

    /// Cable from the node before in km, load in kW, and a machine: its power
    /// in kW, its setpoint, and its reactive power in kvar, either way.
    type Section = (f64, f64, Option<[f64; 3]>);

    /// A feeder of 0.4 kV behind 630 kVA with 6 %, on 1 MVA.
    fn low_feeder(sections: &[Section]) -> (PfProblem, Vec<Option<(f64, f64)>>) {
        let n = sections.len() + 2;
        let mut entries = Vec::new();
        let mut branch = |f: usize, t: usize, z: Complex64| {
            let y = Complex64::ONE / z;
            entries.extend([(f, f, y), (t, t, y), (f, t, -y), (t, f, -y)]);
        };
        branch(0, 1, Complex64::new(0.0, 0.06 / 0.63));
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
        for (k, &(km, load_kw, machine)) in sections.iter().enumerate() {
            let row = k + 2;
            // 0.2 + j0.08 ohm per km, and 0.16 ohm are 1 p.u.
            branch(k + 1, row, Complex64::new(0.2, 0.08) * km / 0.16);
            problem.s_sched[row] = -Complex64::new(1.0, 0.25) * load_kw / 1e3;
            if let Some([kw, setpoint, kvar]) = machine {
                problem.bus_types[row] = BusType::Pv;
                problem.s_sched[row].re += kw / 1e3;
                problem.v_start[row].re = setpoint;
                limits[row] = Some((-kvar / 1e3, kvar / 1e3));
            }
        }
        problem.ybus = CscMatrix::from_triplets(n, n, &entries);
        (problem, limits)
    }

    /// Solves such a feeder, and checks that no controller would leave the
    /// state, the voltages, and which machines are at their highest.
    fn assert_state(sections: &[Section], voltages: &[f64], at_highest: &[usize]) {
        let (problem, limits) = low_feeder(sections);
        let solved = solve(&problem, &limits, HeldRows::Return, &Default::default());
        assert!(solved.report.converged, "{sections:?}");
        let found: Vec<f64> = solved.voltages.iter().map(|v| v.norm()).collect();
        for (found, expected) in found.iter().zip(voltages) {
            assert!((found - expected).abs() < 1e-4, "{found:.4} {expected}");
        }
        assert!(solved.against_setpoint.is_empty(), "{sections:?}");
        assert!(as_controllers_have_it(&problem, &limits, &solved.voltages));
        let highest = solved.limited.iter().filter(|held| held.at_highest);
        let highest: Vec<usize> = highest.map(|held| held.row).collect();
        assert_eq!(highest, at_highest, "{sections:?}");
    }

    #[test]
    fn a_feeder_that_needs_all_there_is_finds_its_state() {
        // Far from the transformer none reaches its setpoint. With all
        // voltages held there is no solution, and with none supported there
        // is none or one from which the search went astray: "not converged"
        // it was for the first, and for the others a machine that took in its
        // most at 0.876 and 0.791 p.u.
        assert_state(
            &[
                (0.4, 150.0, Some([0.0, 1.05, 100.0])),
                (0.2, 200.0, Some([200.0, 1.05, 50.0])),
            ],
            &[1.0, 1.0052, 0.9363, 0.9363],
            &[2, 3],
        );
        assert_state(
            &[
                (0.1, 150.0, None),
                (0.2, 100.0, Some([0.0, 1.05, 20.0])),
                (0.4, 0.0, Some([0.0, 1.05, 100.0])),
            ],
            &[1.0, 1.0044, 0.9734, 0.9549, 0.9741],
            &[3, 4],
        );
        assert_state(
            &[
                (0.2, 200.0, Some([50.0, 1.05, 20.0])),
                (0.3, 50.0, Some([0.0, 1.05, 50.0])),
                (0.2, 150.0, Some([100.0, 1.0, 100.0])),
            ],
            &[1.0, 1.0051, 0.9417, 0.9145, 0.9073],
            &[2, 3, 4],
        );
    }

    #[test]
    fn of_two_solutions_the_one_with_the_higher_voltages_is_taken() {
        // Both look like a network in operation, and the lower one meets the
        // conditions too, with every machine at its highest: 0.505 p.u. for
        // the first, 0.517 for the second.
        assert_state(
            &[
                (0.4, 400.0, Some([200.0, 1.05, 400.0])),
                (0.4, 400.0, Some([200.0, 1.0, 300.0])),
                (0.1, 300.0, Some([600.0, 1.05, 300.0])),
            ],
            &[1.0, 1.0163, 0.9829, 1.0, 1.0465],
            &[2, 4],
        );
        assert_state(
            &[
                (0.3, 200.0, Some([200.0, 1.05, 400.0])),
                (0.1, 400.0, Some([0.0, 1.02, 300.0])),
                (0.4, 300.0, Some([400.0, 1.05, 400.0])),
            ],
            &[1.0, 1.0597, 0.9550, 0.9305, 1.0317],
            &[2, 3, 4],
        );
    }

    #[test]
    fn the_search_goes_past_solutions_at_which_no_network_is_operated() {
        // with more than a quarter of a turn across a cable, or voltages
        // below half the nominal one
        assert_state(
            &[
                (0.3, 100.0, Some([0.0, 1.0, 200.0])),
                (0.4, 200.0, None),
                (0.4, 100.0, Some([800.0, 1.02, 200.0])),
            ],
            &[1.0, 0.9790, 0.9934, 1.0616, 1.2812],
            &[2],
        );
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
        assert!(some > 300 && most < 60, "{some} {most}");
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
            let with = |is_normal: IsNormal<'_>| {
                let options = NewtonOptions::default();
                solve_with_reactive_limits::<DefaultLu>(
                    &problem,
                    &limits,
                    HeldRows::Return,
                    &options,
                    is_normal,
                )
                .unwrap()
            };
            let (usual, odd) = (with(&|_| true), with(&|_| false));
            assert!(largest_difference(&usual.voltages, &odd.voltages) < 1e-7);
            assert!(odd.against_setpoint.is_empty());
            solves[0] += usual.solves;
            solves[1] += odd.solves;
        }
        assert!(solves[1] <= 2 * solves[0], "{solves:?}");
    }
}
