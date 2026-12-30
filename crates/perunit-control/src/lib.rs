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
/// held at a limit to take it back: more than the solution is uncertain by.
const BEYOND_SETPOINT_PU: f64 = 1e-7;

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
/// lowest and the voltage not below.
///
/// This is a complementarity problem, and what looks for its solution is
/// block principal pivoting (J. J. Júdice and F. M. Pires, Computers &
/// Operations Research 21, 1994, 587-596), with a power flow where they
/// solve a linear system. After every solve all rows that are astray, beyond
/// a limit or on the wrong side of the setpoint, change at once. If that
/// leaves no fewer of them astray for a while, or leads to no solution, half
/// of them change, and so on down to a single one. No set of held rows is
/// solved twice, so this ends. If no state is found that meets the
/// conditions at every row, the result is one in which no row is beyond a
/// limit, and of those found the one in which the voltages that are on the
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
        current: problem.clone(),
        spread: limits.magnitudes.cloned(),
        iterations: 0,
        count: 0,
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
    /// The problem with the rows held that are held now.
    current: PfProblem,
    /// [`ReactiveLimits::magnitudes`], for the rows that hold their voltage
    /// now.
    spread: Option<DcProblem>,
    iterations: usize,
    count: usize,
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
        let first = match self.first::<L>() {
            Some(first) => first,
            None => {
                let state = self.until_none_exceeds::<L>()?;
                if !state.report.converged {
                    return Ok(state);
                }
                let astray = self.astray(&state.does, &state.voltages);
                State { astray, ..state }
            }
        };
        let mut seen: HashSet<Vec<Does>> = HashSet::from([first.does.clone()]);
        let (mut fewest, mut patience, mut enough) = (usize::MAX, PATIENCE, 0);
        // the states on the way, each with some rows changed in the one before
        let mut way = vec![first];
        // the best of those that can stand for a result if none is without fault
        let mut settled: Option<State> = None;
        while let Some(state) = way.last() {
            if state.astray.is_empty() {
                return Ok(way.pop().expect("it is the last one"));
            }
            if state.astray.len() < fewest {
                (fewest, patience) = (state.astray.len(), PATIENCE);
                enough = SOLVES.min(self.count + WITHOUT_PROGRESS);
            } else {
                patience = patience.saturating_sub(1);
            }
            if self.count >= enough {
                break;
            }
            match self.next::<L>(state, patience > 0, &mut seen, enough) {
                Some(next) => way.push(next),
                // back to the one before, which may have other ways on
                None => settled = better(settled, way.pop()),
            }
        }
        if let Some(settled) = way.into_iter().map(Some).fold(settled, better) {
            return Ok(settled);
        }
        let mut state = self.until_none_exceeds::<L>()?;
        if state.report.converged {
            state.astray = self.astray(&state.does, &state.voltages);
        }
        Ok(state)
    }

    /// A state to begin with: with all voltages held, or, if that has no
    /// solution, with none.
    fn first<L: SparseLu>(&mut self) -> Option<State> {
        let n = self.problem.n_bus();
        let all_with_limits = |does: Does| {
            let does_it = |row| match self.range(row) {
                // nothing to hold a voltage with
                Some((low, high)) if low >= high => Does::Highest,
                Some(_) => does,
                None => Does::Hold,
            };
            (0..n).map(does_it).collect::<Vec<Does>>()
        };
        let (all_hold, none_holds) = (all_with_limits(Does::Hold), all_with_limits(Does::Least));
        let first = self.state::<L>(all_hold, None);
        if first
            .as_ref()
            .is_some_and(|state| !collapsed(&state.voltages))
        {
            return first;
        }
        self.state::<L>(none_holds, None).or(first)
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
        while size > 1 {
            let does = state.changed(&state.astray[..size]);
            if seen.insert(does.clone())
                && let Some(next) = self.state::<L>(does, Some(&state.voltages))
            {
                return Some(next);
            }
            size = size.div_ceil(2);
        }
        for &astray in &state.astray {
            let does = state.changed(&[astray]);
            if self.count < enough
                && seen.insert(does.clone())
                && let Some(next) = self.state::<L>(does, Some(&state.voltages))
            {
                return Some(next);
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
        let mut found = None;
        while let Some(start) = starts.pop() {
            self.current.v_start = start;
            let solution = self.solution::<L>();
            let normal = solution.as_ref().is_some_and(|(v, _)| !collapsed(v));
            if normal || found.is_none() {
                found = solution;
            }
            if normal {
                break;
            }
        }
        let (voltages, report) = found?;
        Some(State {
            astray: self.astray(&does, &voltages),
            does,
            voltages,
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

    /// The rows at which a voltage controller would not leave this state.
    fn astray(&self, does: &[Does], voltages: &[Complex64]) -> Vec<Astray> {
        let mut astray: Vec<Astray> = Vec::new();
        let ybus = &self.problem.ybus;
        for (row, would, by) in self.exceeding(does, voltages) {
            // by about how much this moves the voltage there
            let mut own = ybus.col_range(row).filter(|&p| ybus.row_idx()[p] == row);
            let own = own.next().map_or(1.0, |p| ybus.values()[p].norm());
            let by_pu = by / own.max(f64::MIN_POSITIVE);
            astray.push(Astray { row, would, by_pu });
        }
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
            if by_pu > BEYOND_SETPOINT_PU {
                astray.push(Astray { row, would, by_pu });
            }
        }
        astray.sort_by(|a, b| b.by_pu.total_cmp(&a.by_pu));
        astray
    }
}

/// The one of two states that can better stand for a result, if either can.
fn better(a: Option<State>, b: Option<State>) -> Option<State> {
    let [a, b] = [a, b].map(|state| state.filter(State::within_limits));
    match (a, b) {
        (Some(a), Some(b)) if b.off_by() < a.off_by() => Some(b),
        (Some(a), _) => Some(a),
        (None, b) => b,
    }
}

/// Whether some voltage is so low that this is a solution at which no network
/// is operated.
fn collapsed(voltages: &[Complex64]) -> bool {
    voltages.iter().any(|v| v.norm() < 0.5)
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
        solve_with_reactive_limits::<DefaultLu>(problem, &limits, held_rows, options).unwrap()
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
        let [named] = solved.against_setpoint[..] else {
            panic!("{:?}", solved.against_setpoint);
        };
        // it is at a limit, and none is beyond one
        let held = solved
            .limited
            .iter()
            .find(|held| held.row == named)
            .unwrap();
        let above = solved.voltages[named].norm() - problem.v_start[named].norm();
        assert!(if held.at_highest {
            above > 1e-3
        } else {
            above < -1e-3
        });
        for (row, limit) in limits.iter().enumerate() {
            let q = fed_in(&problem, &solved.voltages, row).im;
            assert!(limit.is_none_or(|(low, high)| (low - 1e-6..=high + 1e-6).contains(&q)));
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
            let without =
                solve_with_reactive_limits::<DefaultLu>(&problem, &without, held_rows, &options);
            let (without, with) = (
                without.unwrap(),
                solve(&problem, &limits, held_rows, &options),
            );
            assert!(largest_difference(&without.voltages, &with.voltages) < 1e-6);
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
}
