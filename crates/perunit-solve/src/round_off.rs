//! What double precision leaves of a power mismatch.
//!
//! The power that flows out of a bus is a sum of products
//! `V[i] conj(Y[i][j] V[j])` that all but cancel. Over a bus coupler with the
//! 0.1 milliohm of its contacts, at 380 kV, each of them is 1.4e9 MVA, and
//! what is left of them is the load behind the coupler. Every product is
//! known to about 1e-16 of itself, so whatever the voltages, the sum comes
//! out some 1e-7 MVA off. A network that is solved as well as it can be does
//! not meet a tolerance below that, and on a base of 1 MVA the usual one of
//! 1e-8 per unit is below it.
//!
//! The yardstick for a bus is `eps * sum_j |Y[i][j]| |V[i]| |V[j]|`. In the
//! worst case the sum is off by `(n + 6) / 2` times that, with `n` the number
//! of admittances in the row: half an `eps` for every partial sum, about one
//! for every product, and two for the voltages, which can only be where a
//! magnitude and an angle in double precision put them. A mismatch of up to
//! that passes for rounding, once a step no longer halves it. The tests
//! iterate on stiff networks to the bottom and find less than half of it.

use perunit_numeric::{Complex64, CscMatrix, PfProblem};

/// The largest mismatch that rounding may leave at a bus, in MVA: 100 W. A
/// bus coupler gets there with 2 microohm at 380 kV or 2 nanoohm at 10 kV.
/// What is smaller is not an impedance but a way of writing zero, and the
/// flow found over it would be made of rounding: a load of 50 W behind it is
/// lost in what the voltages cannot express.
pub const LARGEST_MVA: f64 = 1e-4;

/// Whether an iteration is at the bottom: its last `steps` have not even
/// halved the largest mismatch, which `history` holds as it was at the start
/// and after every step. Of a start nothing is known: a load that is small
/// against the rounding there is still to be found.
pub(crate) fn at_the_bottom(history: &[f64], steps: usize) -> bool {
    let before = history.len().checked_sub(steps + 1);
    before.is_some_and(|before| history[history.len() - 1] > 0.5 * history[before])
}

/// By how much rounding may put the power that flows into the network at
/// each bus off, per unit, at the voltages `v`.
///
/// What is computed for a bus and differs from a limit by less says nothing
/// about which side of it the bus is on.
pub fn of_powers(ybus: &CscMatrix<Complex64>, v: &[Complex64]) -> Vec<f64> {
    let mut round_off = RoundOff::new(ybus);
    round_off.sum_up(ybus, v);
    (0..v.len()).map(|bus| round_off.at(bus, v)).collect()
}

/// The yardstick for the buses of one network structure.
#[derive(Debug)]
pub(crate) struct RoundOff {
    /// `(n + 6) / 2` for the `n` admittances in every row.
    factor: Vec<f64>,
    /// Work array: `sum_j |Y[i][j]| |V[j]|`.
    sum: Vec<f64>,
}

impl RoundOff {
    pub(crate) fn new(ybus: &CscMatrix<Complex64>) -> Self {
        let mut entries = vec![0.0f64; ybus.nrows()];
        for &row in ybus.row_idx() {
            entries[row] += 1.0;
        }
        Self {
            sum: vec![0.0; entries.len()],
            factor: entries.into_iter().map(|n| 0.5 * (n + 6.0)).collect(),
        }
    }

    /// Takes one pass over the admittances.
    fn sum_up(&mut self, ybus: &CscMatrix<Complex64>, v: &[Complex64]) {
        let (rows, y) = (ybus.row_idx(), ybus.values());
        self.sum.fill(0.0);
        for (k, vk) in v.iter().enumerate() {
            let magnitude = vk.norm();
            for p in ybus.col_range(k) {
                self.sum[rows[p]] += y[p].norm() * magnitude;
            }
        }
    }

    /// The largest rounding of the power at `bus`, after [`Self::sum_up`].
    fn at(&self, bus: usize, v: &[Complex64]) -> f64 {
        self.factor[bus] * f64::EPSILON * self.sum[bus] * v[bus].norm()
    }

    /// Whether what is `left` of the mismatch at the voltages `v` is
    /// rounding, at every bus, of which there may be `largest_pu`. `left` is
    /// the mismatch at a bus where it is above the tolerance, and zero
    /// elsewhere.
    ///
    /// Takes one pass over the admittances once the mismatch is below
    /// `largest_pu`, and none before.
    pub(crate) fn explains(
        &mut self,
        problem: &PfProblem,
        v: &[Complex64],
        left: impl Fn(usize) -> f64,
        largest_pu: f64,
    ) -> bool {
        // "all below", which a NaN is not
        if !(0..v.len()).all(|bus| left(bus) < largest_pu) {
            return false;
        }
        self.sum_up(&problem.ybus, v);
        (0..v.len()).all(|bus| {
            let (left, rounding) = (left(bus), self.at(bus, v));
            left == 0.0 || left < rounding && rounding < largest_pu
        })
    }
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
mod tests {
    use super::*;
    use crate::newton::{NewtonOptions, NewtonSolver};
    use perunit_numeric::BusType;

    /// Buses in a tree: bus `k + 1` hangs on bus `parent[k]` by the
    /// admittance `y[k]` and takes `load[k]`, all per unit on 1 MVA.
    fn tree(parent: &[usize], y: &[Complex64], load: &[Complex64]) -> PfProblem {
        let n = parent.len() + 1;
        let mut entries = Vec::new();
        for (k, (&from, &y)) in parent.iter().zip(y).enumerate() {
            let to = k + 1;
            entries.extend([(from, from, y), (to, to, y), (from, to, -y), (to, from, -y)]);
        }
        let mut s_sched = vec![Complex64::ZERO; n];
        for (k, &load) in load.iter().enumerate() {
            s_sched[k + 1] = -load;
        }
        let mut bus_types = vec![BusType::Pq; n];
        bus_types[0] = BusType::Ref;
        PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(n, n, &entries),
            bus_types,
            s_sched,
            v_start: vec![Complex64::new(1.02, 0.0); n],
            i_sched: Vec::new(),
        }
    }

    /// Two lines of 0.03 + 0.3j ohm/km at 380 kV with a coupler of `z_ohm`
    /// between them, 500 MW at the end.
    fn coupler(z_ohm: f64) -> PfProblem {
        let base = 380.0 * 380.0;
        let line = |km: f64| base / (Complex64::new(0.03, 0.3) * km);
        let contact = Complex64::new(0.6 * base / z_ohm, -0.8 * base / z_ohm);
        let load = Complex64::new(500.0, 100.0);
        tree(
            &[0, 1, 2],
            &[line(40.0), contact, line(30.0)],
            &[Complex64::ZERO, Complex64::ZERO, load],
        )
    }

    /// The largest mismatch left when Newton's method goes on for as long as
    /// it likes, as a share of what [`RoundOff::explains`] lets pass.
    fn share_left(problem: &PfProblem) -> f64 {
        let mut solver: NewtonSolver = NewtonSolver::new(problem).unwrap();
        let options = |max_iterations| NewtonOptions {
            max_iterations,
            ..NewtonOptions::default()
        };
        assert!(solver.solve(problem, &options(20)).unwrap().converged);
        let mut again = problem.clone();
        let mut worst = 0.0f64;
        for _ in 0..5 {
            again.v_start.copy_from_slice(solver.voltages());
            // one more step from here, wanted or not
            solver.step(&again).unwrap();
            let v = solver.voltages().to_vec();
            let mut flows = vec![Complex64::ZERO; v.len()];
            problem.ybus.mul_vec_into(&v, &mut flows);
            let passes = of_powers(&problem.ybus, &v);
            for bus in 1..v.len() {
                let left = v[bus] * flows[bus].conj() - problem.s_sched[bus];
                worst = worst.max(left.re.abs().max(left.im.abs()) / passes[bus]);
            }
        }
        worst
    }

    #[test]
    fn a_coupler_of_a_tenth_of_a_milliohm_at_380_kv_is_solved() {
        let options = NewtonOptions::default();
        for z_ohm in (0..=3000).map(|k| 10f64.powf(-2.0 - 0.001 * f64::from(k))) {
            let problem = coupler(z_ohm);
            let mut solver: NewtonSolver = NewtonSolver::new(&problem).unwrap();
            let report = solver.solve(&problem, &options).unwrap();
            assert!(report.converged, "{z_ohm}: {report:?}");
            // what is left is above the tolerance, however the factors are
            // rounded, for the stiffest one, and below it for the softest;
            // between them that depends on the linear solver
            let above = report.mismatch_pu > options.tolerance_pu;
            assert!(above || z_ohm > 1e-5, "{report:?}");
            assert!(!above || z_ohm < 1e-2, "{report:?}");
            let damped = solver.solve_damped(&problem, &options).unwrap();
            assert!(damped.converged, "{z_ohm}: {damped:?}");
            // the same on a base where the tolerance is no question
            let mut on_100_mva = problem.clone();
            on_100_mva.base_mva = 100.0;
            on_100_mva
                .ybus
                .values_mut()
                .iter_mut()
                .for_each(|y| *y /= 100.0);
            on_100_mva.s_sched.iter_mut().for_each(|s| *s /= 100.0);
            let mut other: NewtonSolver = NewtonSolver::new(&on_100_mva).unwrap();
            assert!(other.solve(&on_100_mva, &options).unwrap().converged);
            for (a, b) in solver.voltages().iter().zip(other.voltages()) {
                assert!((a - b).norm() < 1e-9, "{z_ohm}: {a} {b}");
            }
        }
    }

    #[test]
    fn what_is_not_rounding_does_not_pass() {
        let options = NewtonOptions::default();
        // more than the line can carry
        let mut overloaded = coupler(1e-4);
        overloaded.s_sched[3] *= 40.0;
        let mut solver: NewtonSolver = NewtonSolver::new(&overloaded).unwrap();
        let outcome = solver.solve_damped(&overloaded, &options);
        assert!(!outcome.is_ok_and(|report| report.converged));
        // a coupler of a nanoohm: the mismatch is rounding, and 1 kW and more
        let absurd = coupler(1e-9);
        let mut solver: NewtonSolver = NewtonSolver::new(&absurd).unwrap();
        let outcome = solver.solve(&absurd, &options);
        assert!(!outcome.is_ok_and(|report| report.converged));
        // the start of a network with a load is not a solution of it
        let none = NewtonOptions {
            max_iterations: 0,
            ..options
        };
        let small = tree(
            &[0],
            &[Complex64::new(1e3, -1e4)],
            &[Complex64::new(1e-5, 0.0)],
        );
        let mut solver: NewtonSolver = NewtonSolver::new(&small).unwrap();
        assert!(!solver.solve(&small, &none).unwrap().converged);
        assert!(solver.solve(&small, &options).unwrap().converged);
    }

    #[test]
    fn small_loads_behind_next_to_no_impedance_are_found_or_refused() {
        // loads at 0.4 kV behind closed switches with an impedance that
        // stands for zero, on 1 MVA: each is less than rounding leaves
        // there, and at the start none of them is supplied
        let options = NewtonOptions::default();
        let (mut found, mut refused) = (0, 0);
        for n in [1, 40] {
            for exponent in 60..140 {
                let z_ohm = 10f64.powf(-0.1 * f64::from(exponent));
                for load_w in [5.0, 60.0, 90.0] {
                    let mut parent = vec![1; n + 1];
                    parent[0] = 0;
                    let mut y = vec![Complex64::new(0.16 / z_ohm, 0.0); n + 1];
                    y[0] = Complex64::new(1.0, -10.0);
                    let mut load = vec![Complex64::new(load_w * 1e-6, 0.0); n + 1];
                    load[0] = Complex64::ZERO;
                    let problem = tree(&parent, &y, &load);
                    let mut solver: NewtonSolver = NewtonSolver::new(&problem).unwrap();
                    for damped in [false, true] {
                        let outcome = if damped {
                            solver.solve_damped(&problem, &options)
                        } else {
                            solver.solve(&problem, &options)
                        };
                        if !outcome.is_ok_and(|report| report.converged) {
                            refused += 1;
                            continue;
                        }
                        found += 1;
                        let v = solver.voltages();
                        let mut flows = vec![Complex64::ZERO; v.len()];
                        problem.ybus.mul_vec_into(v, &mut flows);
                        let fed_in_w = 1e6 * (v[0] * flows[0].conj()).re;
                        let off = (fed_in_w - n as f64 * load_w).abs();
                        assert!(off < 50.0, "{n} of {load_w} W, {z_ohm:.1e} ohm: {off} W");
                    }
                }
            }
        }
        assert!(found > 400 && refused > 400, "{found}, {refused}");
    }

    #[test]
    fn what_newtons_method_leaves_passes_with_a_margin() {
        // stiff and soft branches in any mixture, in chains, trees and stars
        let mut state = 7u64;
        let mut random = || {
            state = state
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            (state >> 33) as f64 / (1u64 << 31) as f64
        };
        let mut worst = 0.0f64;
        for round in 0..150 {
            let n = 2 + (random() * 30.0) as usize;
            let parent: Vec<usize> = (0..n)
                .map(|k| match round % 3 {
                    0 => k,
                    1 => (random() * (k + 1) as f64) as usize,
                    _ => usize::from(k > 0),
                })
                .collect();
            let y: Vec<Complex64> = (0..n)
                .map(|_| Complex64::from_polar(10f64.powf(3.5 + 6.0 * random()), -0.3 - random()))
                .collect();
            let load: Vec<Complex64> = (0..n)
                .map(|_| Complex64::new(random() - 0.3, random() - 0.5) * (50.0 / n as f64))
                .collect();
            worst = worst.max(share_left(&tree(&parent, &y, &load)));
        }
        // many equal feeders, whose errors all have the same sign
        let feeders = 400;
        let mut parent = vec![1; feeders + 1];
        parent[0] = 0;
        let mut y = vec![Complex64::new(3e5, -4e5); feeders + 1];
        y[0] = Complex64::new(1e3, -1e4);
        let load = vec![Complex64::new(0.01, 0.003); feeders + 1];
        worst = worst.max(share_left(&tree(&parent, &y, &load)));
        assert!(worst < 0.5, "{worst}");
    }
}
