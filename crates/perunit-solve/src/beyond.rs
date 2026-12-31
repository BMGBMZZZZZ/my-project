//! Whether a solution of a power flow lies beyond a limit of its network.
//!
//! The equations of a power flow have more than one solution, and Newton's
//! method ends at any of them. Two meet where the determinant of the Jacobian
//! is zero: at the largest load that a line can bring, and at the largest
//! angle at which a machine stays in step. While the injections of a network
//! rise from nothing, in whatever order, the determinant keeps its sign
//! unless they pass such a point. So a solution at which it has the other one
//! is none that the network comes to in operation: between the two a voltage
//! gives way or a machine falls out of step.
//!
//! A line between two voltages that are held shows it. A machine at its end
//! can feed in a real power at two angles, and with much resistance both can
//! be below 90 degrees: at the wrong one the machine lags behind the network
//! that it feeds, and what it costs is losses.
//!
//! Beyond two limits the sign is the usual one again. What two machines have
//! in common there is that each is past the top of its own power-angle curve.
//! A machine can be so at a solution that nothing is wrong with, too, so that
//! it is no more than a reason to look: whether a
//! [continuation](crate::continuation) comes to another solution. And of three
//! or more machines each can be before the top of its own curve there, if
//! rarely. Such a solution is not told of.

use perunit_numeric::{BusType, Complex64, PfProblem};

use crate::continuation::{Unloaded, at_level, without_machines};
use crate::linear::SparseLu;
use crate::newton::NewtonSolver;
use crate::parts::{Part, parts};

/// A part of a network that is, or may be, at a solution that the network is
/// not operated at.
#[derive(Debug, Clone, PartialEq)]
pub struct InDoubt {
    /// The part. A network that hangs together is its only one.
    pub part: Part,
    /// Whether it is beyond a limit: the determinant of its Jacobian is
    /// negative, and is not without injections. If not, a machine is past the
    /// top of its own power-angle curve
    /// ([`past_the_top`](NewtonSolver::past_the_top)), and there may be nothing
    /// wrong.
    pub is_beyond: bool,
}

/// The parts of a network ([`parts`](crate::parts)) whose solution is in doubt
/// at these voltages, which solve `problem`.
///
/// Without injections a determinant can only be negative behind more
/// capacitive reactance in series than there is inductive. Of the determinant
/// of such a part nothing is said, whatever its sign is at the solution, and
/// nothing if it cannot be told, by a linear solver that does not tell its
/// pivots or where a Jacobian is singular.
pub fn parts_in_doubt<L: SparseLu>(problem: &PfProblem, voltages: &[Complex64]) -> Vec<InDoubt> {
    let at_solution = |solver: &mut NewtonSolver<L>| {
        solver.jacobian_at(problem, voltages).ok()?;
        let past_the_top = solver.past_the_top(problem);
        solver.linearize(problem).ok()?;
        Some((past_the_top, solver.turned(problem).unwrap_or_default()))
    };
    let mut solver = NewtonSolver::new(problem).ok();
    let Some((past_the_top, turned)) = solver.as_mut().and_then(at_solution) else {
        return Vec::new();
    };
    let beyond = Usual::default().without::<L>(turned, problem);
    if beyond.is_empty() && past_the_top.is_empty() {
        return Vec::new();
    }
    let mut each = parts(problem);
    if each.is_empty() {
        each.push(Part::whole(problem));
    }
    let mut is_in = vec![0; problem.n_bus()];
    for (at, part) in each.iter().enumerate() {
        for row in part.its_own() {
            is_in[row] = at;
        }
    }
    let mut found = vec![None; each.len()];
    for bus in past_the_top {
        found[is_in[bus]] = Some(false);
    }
    for bus in beyond {
        found[is_in[bus]] = Some(true);
    }
    let in_doubt = each.into_iter().zip(found);
    let in_doubt = in_doubt.filter_map(|(part, is_beyond)| {
        let is_beyond = is_beyond?;
        Some(InDoubt { part, is_beyond })
    });
    in_doubt.collect()
}

/// Where the determinant is negative without injections, of one network. It is
/// found out when it is needed, and that is nearly never.
#[derive(Debug, Default)]
pub(crate) struct Usual(Option<Option<Vec<usize>>>);

impl Usual {
    /// What is left of `turned`, where the determinant is negative
    /// ([`NewtonSolver::turned`]), without the parts of the network at which it
    /// is so in any case: those that are beyond a limit. The injections of
    /// `problem` do not matter.
    pub(crate) fn without<L: SparseLu>(
        &mut self,
        mut turned: Vec<usize>,
        problem: &PfProblem,
    ) -> Vec<usize> {
        if turned.is_empty() {
            return turned;
        }
        let usual = (self.0).get_or_insert_with(|| turned_without_injections::<L>(problem));
        match usual {
            Some(usual) => turned.retain(|bus| usual.binary_search(bus).is_err()),
            None => turned.clear(),
        }
        turned
    }
}

/// Where it is negative at the voltages that the network has without
/// injections.
fn turned_without_injections<L: SparseLu>(problem: &PfProblem) -> Option<Vec<usize>> {
    let voltages = without_injections::<L>(problem)?;
    let problem = at_level(problem, 0.0, &voltages);
    let mut solver: NewtonSolver<L> = NewtonSolver::new(&problem).ok()?;
    solver.jacobian_at(&problem, &voltages).ok()?;
    solver.linearize(&problem).ok()?;
    solver.turned(&problem)
}

/// The voltages of a network without injections, whatever the angles of the
/// start are: every machine holds its magnitude at the angle that its bus
/// has with nothing but the reference buses.
fn without_injections<L: SparseLu>(problem: &PfProblem) -> Option<Vec<Complex64>> {
    let alone = without_machines::<L>(problem)?;
    let mut held = problem.clone();
    for (row, bus_type) in problem.bus_types.iter().enumerate() {
        if *bus_type == BusType::Pv {
            held.v_start[row] =
                Complex64::from_polar(problem.v_start[row].norm(), alone[row].arg());
        }
    }
    Unloaded::<L>::new(&held)?.voltages()
}

#[cfg(all(test, feature = "faer"))]
mod tests {
    use std::f64::consts::PI;

    use perunit_numeric::CscMatrix;

    use super::*;
    use crate::continuation::{solve_by_continuation, solve_up_to_a_limit};
    use crate::linear::FaerLu;
    use crate::newton::NewtonOptions;

    /// A reference bus and one more for every branch, which leads there from
    /// the bus given with its admittance. All these have the same type, a power
    /// each, and start at 1 p.u. like the reference bus.
    fn network(branches: &[(usize, Complex64)], bus_type: BusType, s: &[Complex64]) -> PfProblem {
        let mut entries = Vec::new();
        for (at, &(from, y)) in branches.iter().enumerate() {
            let to = at + 1;
            entries.extend([(from, from, y), (to, to, y), (from, to, -y), (to, from, -y)]);
        }
        let n = branches.len() + 1;
        let mut bus_types = vec![bus_type; n];
        bus_types[0] = BusType::Ref;
        PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(n, n, &entries),
            bus_types,
            s_sched: [&[Complex64::ZERO], s].concat(),
            v_start: vec![Complex64::ONE; n],
            i_sched: Vec::new(),
        }
    }

    /// Machines that feed in such powers, behind lines of one admittance.
    fn machines(y: Complex64, from: &[usize], p: &[f64]) -> PfProblem {
        let branches: Vec<_> = from.iter().map(|&from| (from, y)).collect();
        behind(&branches, p)
    }

    /// Machines that feed in such powers at the ends of such branches.
    fn behind(branches: &[(usize, Complex64)], p: &[f64]) -> PfProblem {
        let s: Vec<_> = p.iter().map(|&p| Complex64::from(p)).collect();
        network(branches, BusType::Pv, &s)
    }

    /// By how much a machine at 1 p.u. leads the far end of its line, at 1 p.u.
    /// too, if it feeds `p` into it.
    fn across(y: Complex64, p: f64, sign: f64) -> f64 {
        across_from(1.0, y, 1.0, p, sign)
    }

    /// The same if the far end is at `far`, and the machine at `v`. With
    /// `y = |y| exp(-j zeta)` that power is
    /// `|y| (v^2 cos(zeta) - v far cos(angle + zeta))`, and there are two such
    /// angles.
    fn across_from(far: f64, y: Complex64, v: f64, p: f64, sign: f64) -> f64 {
        let zeta = -y.arg();
        let cos = (v * v * zeta.cos() - p / y.norm()) / (v * far);
        sign * cos.acos() - zeta
    }

    /// What two machines in a row come to, behind lines of these admittances, if
    /// either has one of its two angles.
    fn in_a_row(y: [Complex64; 2], p: [f64; 2], signs: [f64; 2]) -> Vec<Complex64> {
        in_a_row_at([1.0, 1.0], y, p, signs)
    }

    /// The same if they hold these voltages.
    fn in_a_row_at(v: [f64; 2], y: [Complex64; 2], p: [f64; 2], signs: [f64; 2]) -> Vec<Complex64> {
        let second = across_from(v[0], y[1], v[1], p[1], signs[1]);
        let zeta = -y[1].arg();
        let out = v[0] * v[0] * zeta.cos() - v[0] * v[1] * (zeta - second).cos();
        let first = across_from(1.0, y[0], v[0], p[0] - y[1].norm() * out, signs[0]);
        vec![
            Complex64::ONE,
            Complex64::from_polar(v[0], first),
            Complex64::from_polar(v[1], first + second),
        ]
    }

    fn are_the_same(a: &[Complex64], b: &[Complex64]) -> bool {
        a.iter().zip(b).all(|(a, b)| (a - b).norm() < 1e-7)
    }

    /// Of a network that hangs together: whether it is in doubt, and beyond.
    fn doubt(problem: &PfProblem, voltages: &[Complex64]) -> Option<bool> {
        let in_doubt = parts_in_doubt::<FaerLu>(problem, voltages);
        assert!(in_doubt.len() < 2);
        in_doubt.first().map(|found| {
            assert_eq!(found.part.problem, *problem);
            found.is_beyond
        })
    }

    /// Where Newton's method ends from such voltages, with what the solver says
    /// of it itself.
    fn ends_at(problem: &PfProblem, start: &[Complex64]) -> (Vec<Complex64>, bool) {
        let problem = PfProblem {
            v_start: start.to_vec(),
            ..problem.clone()
        };
        let mut solver: NewtonSolver<FaerLu> = NewtonSolver::new(&problem).unwrap();
        let options = NewtonOptions::default();
        assert!(solver.solve(&problem, &options).unwrap().converged);
        (solver.voltages().to_vec(), solver.is_in_doubt(&problem))
    }

    /// The solution next to such voltages, as Newton's method finds it from
    /// beside them, and what is said of it.
    fn said_of(problem: &PfProblem, solution: &[Complex64]) -> Option<bool> {
        let beside = |v: &Complex64| Complex64::from_polar(v.norm(), 1.01 * v.arg());
        let start: Vec<_> = solution.iter().map(beside).collect();
        let (found, is_in_doubt) = ends_at(problem, &start);
        assert!(are_the_same(&found, solution), "{found:?}, {solution:?}");
        let said = doubt(problem, &found);
        assert_eq!(is_in_doubt, said.is_some());
        said
    }

    #[test]
    fn of_the_two_voltages_of_a_load_the_lower_one_is_beyond() {
        // x P / V = sin(angle) and V = cos(angle): V^2 = (1 +- sqrt(1 - 4 (x P)^2)) / 2
        let (x, p) = (0.1, 4.0);
        let y = Complex64::new(0.0, -1.0 / x);
        let problem = network(&[(0, y)], BusType::Pq, &[Complex64::from(-p)]);
        let root = (1.0 - 4.0 * (x * p) * (x * p)).sqrt();
        for (sign, said) in [(1.0, None), (-1.0, Some(true))] {
            let vm = ((1.0 + sign * root) / 2.0).sqrt();
            let v = Complex64::from_polar(vm, -(x * p / vm).asin());
            assert_eq!(said_of(&problem, &[Complex64::ONE, v]), said);
        }
    }

    #[test]
    fn a_machine_that_lags_behind_the_network_that_it_feeds_is_beyond() {
        // behind a cable: both angles are below 90 degrees
        let y = Complex64::from_polar(1.0, -5.0f64.to_radians());
        let problem = machines(y, &[0], &[0.4]);
        for (sign, said) in [(1.0, None), (-1.0, Some(true))] {
            let angle = across(y, 0.4, sign);
            assert!(angle * sign > 0.0 && angle.abs().to_degrees() < 90.0);
            let solution = [Complex64::ONE, Complex64::from_polar(1.0, angle)];
            assert_eq!(said_of(&problem, &solution), said);
        }
    }

    #[test]
    fn two_machines_in_a_row_that_are_both_beyond_have_the_usual_sign() {
        // the determinant is the product of the slopes of the two lines; behind
        // the stronger first one each pivot has the sign of one of them
        let y = Complex64::new(0.5, 0.0625).inv();
        for (y, p) in [([y, y], [1.0, 0.6]), ([4.0 * y, y], [6.0, 0.6])] {
            let problem = behind(&[(0, y[0]), (1, y[1])], &p);
            for (signs, said) in [
                ([1.0, 1.0], None),
                ([1.0, -1.0], Some(true)),
                ([-1.0, 1.0], Some(true)),
                ([-1.0, -1.0], Some(false)),
            ] {
                let solution = in_a_row(y, p, signs);
                assert_eq!(said_of(&problem, &solution), said, "{y:?} {signs:?}");
            }
        }
    }

    #[test]
    fn a_leg_of_a_transformer_with_a_negative_reactance_is_no_reason_to_look() {
        // 220/110/10 kV: a reference bus, the star, a machine at the leg of
        // the middle voltage and nothing at the third one. All that counts is
        // the 14 % between the reference bus and the machine.
        let [high, middle, low] = [0.16, -0.02, 0.30].map(|x| Complex64::new(0.0, x).inv());
        let p = 4.0;
        let powers = [0.0, p, 0.0].map(Complex64::from);
        let mut problem = network(&[(0, high), (1, middle), (1, low)], BusType::Pq, &powers);
        problem.bus_types[2] = BusType::Pv;
        let angle = (0.14f64 * p).asin();
        for (angle, said) in [(angle, None), (PI - angle, Some(true))] {
            let machine = Complex64::from_polar(1.0, angle);
            let star = 1.0 + (machine - 1.0) * (0.16 / 0.14);
            let solution = [Complex64::ONE, star, machine, star];
            assert_eq!(said_of(&problem, &solution), said, "{angle}");
        }
    }

    #[test]
    fn what_shares_only_the_reference_bus_is_judged_by_itself() {
        // from the reference bus lead a line with one machine, one with two in
        // a row and one with one
        let y = Complex64::new(0.5, 0.0625).inv();
        let p = [0.8, 1.0, 0.6, 0.5];
        let problem = machines(y, &[0, 0, 2, 0], &p);
        let single = |p, sign| Complex64::from_polar(1.0, across(y, p, sign));
        let solution = |first, row: [f64; 2], last| {
            let row = in_a_row([y; 2], [p[1], p[2]], row);
            [
                Complex64::ONE,
                single(p[0], first),
                row[1],
                row[2],
                single(p[3], last),
            ]
        };
        let told = |voltages: &[Complex64]| -> Vec<(Vec<usize>, bool)> {
            let (found, _) = ends_at(&problem, voltages);
            assert!(are_the_same(&found, voltages));
            let in_doubt = parts_in_doubt::<FaerLu>(&problem, &found).into_iter();
            in_doubt.map(|it| (it.part.rows, it.is_beyond)).collect()
        };
        assert_eq!(told(&solution(1.0, [1.0, 1.0], 1.0)), []);
        // two that are beyond: the determinant of all has the usual sign
        assert_eq!(
            told(&solution(-1.0, [1.0, 1.0], -1.0)),
            [(vec![0, 1], true), (vec![0, 4], true)]
        );
        assert_eq!(
            told(&solution(1.0, [-1.0, 1.0], 1.0)),
            [(vec![0, 2, 3], true)]
        );
        assert_eq!(
            told(&solution(-1.0, [-1.0, -1.0], 1.0)),
            [(vec![0, 1], true), (vec![0, 2, 3], false)]
        );
    }

    #[test]
    fn a_continuation_goes_past_a_limit_only_if_nothing_is_before_it() {
        let options = NewtonOptions::default();
        // the first step of a quarter leads past the limit
        let y = Complex64::new(1.0, 0.125).inv();
        let p = [2.05, 0.25];
        let problem = machines(y, &[0, 1], &p);
        for solve in [
            solve_by_continuation::<FaerLu>,
            solve_up_to_a_limit::<FaerLu>,
        ] {
            let reached = solve(&problem, &options).unwrap();
            assert!(reached.reached() && !reached.is_beyond);
            assert!(are_the_same(
                &reached.voltages,
                &in_a_row([y; 2], p, [1.0, 1.0])
            ));
        }

        // here there is a gap on the way: at some levels short of 1 the first
        // line would have to carry more than it can, and at 1 the second one
        // loses enough
        let y = Complex64::new(0.7, 0.7).inv();
        let p = [1.95, 1.6];
        let problem = machines(y, &[0, 1], &p);
        let past = solve_by_continuation::<FaerLu>(&problem, &options).unwrap();
        assert!(past.reached() && past.is_beyond);
        assert!(are_the_same(
            &past.voltages,
            &in_a_row([y; 2], p, [-1.0, 1.0])
        ));
        let before = solve_up_to_a_limit::<FaerLu>(&problem, &options).unwrap();
        assert!(!before.reached() && !before.is_beyond && before.solves < past.solves);
        let is_there = |level: f64| {
            let angle = in_a_row([y; 2], p.map(|p| level * p), [1.0, 1.0])[1].arg();
            !angle.is_nan()
        };
        let limit = (0..=10_000).map(|k| f64::from(k) / 1e4);
        let limit = limit.take_while(|&level| is_there(level)).last().unwrap();
        assert!(limit < 1.0 && is_there(1.0));
        assert!((before.level - limit).abs() < 2e-3, "{limit}, {before:?}");
    }

    #[test]
    fn voltages_that_only_real_power_holds_are_reached_before_any_limit() {
        // Without a current neither machine has its voltage, and reactive
        // power alone does not bring it there. Two solutions come into being on
        // the way for either, and at the start of the problem each machine is
        // nearer to the wrong one.
        let y = [(7.64, 0.598), (2.027, 0.159)].map(|(r, x)| Complex64::new(r, x).inv());
        let (v, p) = ([1.004, 1.019], [0.0881, 0.0233]);
        let mut problem = behind(&[(0, y[0]), (1, y[1])], &p);
        for (start, v) in problem.v_start[1..].iter_mut().zip(v) {
            *start = Complex64::from(v);
        }
        for at in 0..2 {
            let from = if at == 0 { 1.0 } else { v[0] };
            assert!(across_from(from, y[at], v[at], 0.0, 1.0).is_nan());
        }
        let options = NewtonOptions::default();
        for solve in [
            solve_by_continuation::<FaerLu>,
            solve_up_to_a_limit::<FaerLu>,
        ] {
            let reached = solve(&problem, &options).unwrap();
            assert!(reached.reached() && !reached.is_beyond, "{reached:?}");
            let expected = in_a_row_at(v, y, p, [1.0, 1.0]);
            assert!(are_the_same(&reached.voltages, &expected), "{reached:?}");
        }
    }

    #[test]
    fn behind_more_capacitors_than_reactance_nothing_is_said() {
        // there a machine that feeds in lags at the solution that it comes to
        // from nothing, where the determinant is negative as it is without load
        let zeta = 5.0f64.to_radians();
        let y = Complex64::from_polar(1.0, zeta);
        let problem = machines(y, &[0], &[0.4]);
        let of = |sign| {
            let angle = across(y, 0.4, sign);
            [Complex64::ONE, Complex64::from_polar(1.0, angle)]
        };
        let options = NewtonOptions::default();
        for reached in [
            solve_by_continuation::<FaerLu>(&problem, &options).unwrap(),
            solve_up_to_a_limit::<FaerLu>(&problem, &options).unwrap(),
        ] {
            assert!(reached.reached() && !reached.is_beyond);
            assert!(are_the_same(&reached.voltages, &of(-1.0)), "{reached:?}");
        }
        for sign in [1.0, -1.0] {
            let (found, _) = ends_at(&problem, &of(sign));
            assert_ne!(doubt(&problem, &found), Some(true));
        }
    }

    #[test]
    fn where_nothing_is_known_without_injections_nothing_is_said() {
        // a line in resonance with the capacitors at its end: without a load
        // there are no voltages
        let y = Complex64::new(0.0, -10.0);
        let with_capacitors = |b: f64| {
            let mut problem = network(&[(0, y)], BusType::Pq, &[Complex64::from(-1.0)]);
            let at = problem.ybus.position(1, 1).unwrap();
            problem.ybus.values_mut()[at].im += b;
            Usual::default().without::<FaerLu>(vec![0], &problem)
        };
        assert_eq!(with_capacitors(1.0), [0]);
        assert_eq!(with_capacitors(10.0), []);
    }

    #[test]
    fn where_the_machine_starts_from_does_not_matter() {
        let y = Complex64::from_polar(1.0, -5.0f64.to_radians());
        let mut problem = machines(y, &[0], &[0.4]);
        for start in [0.0, 1.0, -1.0, 3.0] {
            problem.v_start[1] = Complex64::from_polar(1.0, start);
            for (sign, said) in [(1.0, None), (-1.0, Some(true))] {
                let angle = across(y, 0.4, sign);
                let solution = [Complex64::ONE, Complex64::from_polar(1.0, angle)];
                assert_eq!(doubt(&problem, &solution), said, "{start}");
            }
        }
    }
}
