//! Newton-Raphson power flow in polar coordinates.
//!
//! The unknowns are the voltage angles of all non-reference buses followed by
//! the voltage magnitudes of all PQ buses, each group in bus order. The
//! equations are the active-power mismatches of the non-reference buses
//! followed by the reactive-power mismatches of the PQ buses.
//!
//! Three things are done once per network structure, in [`NewtonSolver::new`],
//! and reused by every later solve: the Jacobian's sparsity pattern, the
//! symbolic analysis of that pattern, and all work arrays. An iteration then
//! allocates nothing; it refills the Jacobian values in place, factorizes and
//! solves.

use std::fmt;

use perunit_numeric::{BusType, Complex64, CscMatrix, PfProblem, ProblemError};

use crate::linear::{LinearError, Pattern, SparseLu};

#[cfg(any(feature = "faer", feature = "klu"))]
use crate::linear::DefaultLu;

const NONE: usize = usize::MAX;

/// Stopping criteria of the Newton iteration.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct NewtonOptions {
    /// The iteration stops as soon as the infinity norm of the power mismatch,
    /// in per-unit of the system base, is *below* this value.
    ///
    /// pandapower's `tolerance_mva` is compared against the per-unit mismatch
    /// in exactly the same way (it is not divided by the base power), so the
    /// same number means the same thing here.
    pub tolerance_pu: f64,
    /// Maximum number of Newton steps.
    pub max_iterations: usize,
}

impl Default for NewtonOptions {
    /// The defaults of `pandapower.runpp`: `1e-8` and 10 iterations.
    fn default() -> Self {
        Self {
            tolerance_pu: 1e-8,
            max_iterations: 10,
        }
    }
}

/// Outcome of a Newton solve that ran without an error.
///
/// Not converging within the iteration limit is an outcome, not an error: the
/// voltages of the last iterate stay available for inspection.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct NewtonReport {
    /// Whether the mismatch dropped below the tolerance.
    pub converged: bool,
    /// Number of Newton steps taken.
    pub iterations: usize,
    /// Infinity norm of the power mismatch at the final voltages, per-unit.
    pub mismatch_pu: f64,
}

/// Why a Newton solve could not run or had to stop.
#[derive(Clone, Debug, PartialEq)]
pub enum NewtonError {
    /// The problem is malformed.
    Problem(ProblemError),
    /// A bus has no stored diagonal entry in the admittance matrix, which
    /// means nothing is connected to it. Such buses must be removed before
    /// the problem reaches a solver.
    IsolatedBus {
        /// Position of the bus.
        bus: usize,
    },
    /// The problem handed to [`NewtonSolver::solve`] does not have the bus
    /// types and admittance pattern the solver was built for.
    StructureChanged,
    /// The Jacobian could not be factorized or the linear solve failed.
    Linear {
        /// Number of Newton steps completed before the failure.
        iteration: usize,
        /// What the linear solver reported.
        source: LinearError,
    },
    /// The mismatch became infinite or NaN: the iteration diverged.
    Diverged {
        /// Number of Newton steps completed before the mismatch blew up.
        iteration: usize,
    },
}

impl fmt::Display for NewtonError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Problem(err) => write!(f, "invalid power-flow problem: {err}"),
            Self::IsolatedBus { bus } => {
                write!(
                    f,
                    "bus {bus} has no admittance connected to it (isolated bus)"
                )
            }
            Self::StructureChanged => write!(
                f,
                "the problem's bus types or admittance pattern differ from the ones this solver was built for"
            ),
            Self::Linear { iteration, source } => {
                write!(
                    f,
                    "linear solve failed after {iteration} Newton steps: {source}"
                )
            }
            Self::Diverged { iteration } => {
                write!(
                    f,
                    "the power mismatch is not finite after {iteration} Newton steps"
                )
            }
        }
    }
}

impl std::error::Error for NewtonError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Problem(err) => Some(err),
            Self::Linear { source, .. } => Some(source),
            _ => None,
        }
    }
}

impl From<ProblemError> for NewtonError {
    fn from(err: ProblemError) -> Self {
        Self::Problem(err)
    }
}

/// A Newton-Raphson solver bound to one network structure.
///
/// Build it once with [`NewtonSolver::new`]; then [`NewtonSolver::solve`] any
/// number of problems that share the bus types and the admittance pattern of
/// the first one (different injections, setpoints or admittance values).
#[cfg(any(feature = "faer", feature = "klu"))]
#[derive(Debug)]
pub struct NewtonSolver<L: SparseLu = DefaultLu> {
    inner: Inner<L>,
}

/// A Newton-Raphson solver bound to one network structure.
#[cfg(not(any(feature = "faer", feature = "klu")))]
#[derive(Debug)]
pub struct NewtonSolver<L: SparseLu> {
    inner: Inner<L>,
}

#[derive(Debug)]
struct Inner<L> {
    // --- structure ---
    bus_types: Vec<BusType>,
    ybus_col_ptr: Vec<usize>,
    ybus_row_idx: Vec<usize>,
    /// Position of each bus's angle among the unknowns, or `NONE`.
    theta_idx: Vec<usize>,
    /// Position of each bus's magnitude among the magnitude unknowns, or `NONE`.
    vm_idx: Vec<usize>,
    n_theta: usize,
    jacobian: CscMatrix<f64>,
    /// `None` only if there are no unknowns at all.
    lu: Option<L>,
    // --- state and work arrays ---
    v: Vec<Complex64>,
    vm: Vec<f64>,
    va: Vec<f64>,
    s_calc: Vec<Complex64>,
    ibus: Vec<Complex64>,
    /// One entry per stored admittance: first `Y[i][k] V[k]`, then (while the
    /// Jacobian is filled) `V[i] conj(Y[i][k] V[k])`.
    branch_terms: Vec<Complex64>,
    mismatch: Vec<f64>,
    step: Vec<f64>,
    history: Vec<f64>,
}

impl<L: SparseLu> NewtonSolver<L> {
    /// Analyses the structure of `problem`: which buses carry which unknowns,
    /// the Jacobian's sparsity pattern and its symbolic factorization.
    pub fn new(problem: &PfProblem) -> Result<Self, NewtonError> {
        problem.validate()?;
        let n = problem.n_bus();
        let ybus = &problem.ybus;
        if let Some(bus) = (0..n).find(|&bus| ybus.position(bus, bus).is_none()) {
            return Err(NewtonError::IsolatedBus { bus });
        }

        let mut theta_idx = vec![NONE; n];
        let mut vm_idx = vec![NONE; n];
        let (mut n_theta, mut n_vm) = (0, 0);
        for (bus, &bus_type) in problem.bus_types.iter().enumerate() {
            if bus_type != BusType::Ref {
                theta_idx[bus] = n_theta;
                n_theta += 1;
            }
            if bus_type == BusType::Pq {
                vm_idx[bus] = n_vm;
                n_vm += 1;
            }
        }
        let dim = n_theta + n_vm;

        // Jacobian pattern. Column of an unknown at bus k: one P row for every
        // non-reference bus i adjacent to k, then one Q row for every adjacent
        // PQ bus. `fill_jacobian` walks the same order to write the values.
        let rows = ybus.row_idx();
        let mut col_ptr = Vec::with_capacity(dim + 1);
        let mut row_idx = Vec::new();
        col_ptr.push(0);
        for unknown_of in [&theta_idx, &vm_idx] {
            for k in (0..n).filter(|&k| unknown_of[k] != NONE) {
                let range = ybus.col_range(k);
                row_idx.extend(
                    rows[range.clone()]
                        .iter()
                        .filter(|&&i| theta_idx[i] != NONE)
                        .map(|&i| theta_idx[i]),
                );
                row_idx.extend(
                    rows[range]
                        .iter()
                        .filter(|&&i| vm_idx[i] != NONE)
                        .map(|&i| n_theta + vm_idx[i]),
                );
                col_ptr.push(row_idx.len());
            }
        }
        let nnz = row_idx.len();
        let jacobian = CscMatrix::try_new(dim, dim, col_ptr, row_idx, vec![0.0; nnz])
            .expect("the Jacobian pattern is valid by construction");

        let lu = if dim == 0 {
            None
        } else {
            let pattern = Pattern {
                n: dim,
                col_ptr: jacobian.col_ptr(),
                row_idx: jacobian.row_idx(),
            };
            Some(L::analyze(pattern).map_err(|source| NewtonError::Linear {
                iteration: 0,
                source,
            })?)
        };

        Ok(Self {
            inner: Inner {
                bus_types: problem.bus_types.clone(),
                ybus_col_ptr: ybus.col_ptr().to_vec(),
                ybus_row_idx: ybus.row_idx().to_vec(),
                theta_idx,
                vm_idx,
                n_theta,
                jacobian,
                lu,
                v: vec![Complex64::ZERO; n],
                vm: vec![0.0; n],
                va: vec![0.0; n],
                s_calc: vec![Complex64::ZERO; n],
                ibus: vec![Complex64::ZERO; n],
                branch_terms: vec![Complex64::ZERO; ybus.nnz()],
                mismatch: vec![0.0; dim],
                step: vec![0.0; dim],
                history: Vec::new(),
            },
        })
    }

    /// Solves `problem`, starting from its `v_start`.
    ///
    /// Returns `Ok` with `converged == false` if the iteration limit is
    /// reached; the last iterate is then available from [`Self::voltages`].
    pub fn solve(
        &mut self,
        problem: &PfProblem,
        options: &NewtonOptions,
    ) -> Result<NewtonReport, NewtonError> {
        let s = &mut self.inner;
        s.check_structure(problem)?;
        s.set_voltages(&problem.v_start);
        s.history.clear();
        s.history.reserve(options.max_iterations + 1);

        let mut mismatch = s.evaluate(problem);
        s.history.push(mismatch);
        let mut iterations = 0;
        loop {
            if !mismatch.is_finite() {
                return Err(NewtonError::Diverged {
                    iteration: iterations,
                });
            }
            let converged = mismatch < options.tolerance_pu;
            if converged || iterations >= options.max_iterations {
                return Ok(NewtonReport {
                    converged,
                    iterations,
                    mismatch_pu: mismatch,
                });
            }
            s.newton_step(problem)
                .map_err(|source| NewtonError::Linear {
                    iteration: iterations,
                    source,
                })?;
            iterations += 1;
            mismatch = s.evaluate(problem);
            s.history.push(mismatch);
        }
    }

    /// Evaluates the power-flow Jacobian of `problem` at the voltages `v`
    /// and returns it. The solver's state is left at `v`.
    ///
    /// Rows and columns follow the ordering described in the module docs.
    pub fn jacobian_at(
        &mut self,
        problem: &PfProblem,
        v: &[Complex64],
    ) -> Result<&CscMatrix<f64>, NewtonError> {
        let s = &mut self.inner;
        s.check_structure(problem)?;
        if v.len() != s.v.len() {
            return Err(ProblemError::LengthMismatch {
                field: "v",
                expected: s.v.len(),
                found: v.len(),
            }
            .into());
        }
        s.set_voltages(v);
        s.evaluate(problem);
        s.fill_jacobian(problem);
        Ok(&s.jacobian)
    }

    /// Voltages of the last iterate, per-unit: the solution after a converged
    /// [`Self::solve`].
    pub fn voltages(&self) -> &[Complex64] {
        &self.inner.v
    }

    /// Infinity norm of the mismatch before the first step and after each
    /// step of the last [`Self::solve`], per-unit.
    pub fn mismatch_history(&self) -> &[f64] {
        &self.inner.history
    }

    /// The Jacobian as it was last filled: at the iterate *before* the final
    /// step of the last [`Self::solve`], or at the point of the last
    /// [`Self::jacobian_at`] call.
    pub fn jacobian(&self) -> &CscMatrix<f64> {
        &self.inner.jacobian
    }

    /// Number of unknowns (and equations).
    pub fn dimension(&self) -> usize {
        self.inner.jacobian.ncols()
    }

    /// Position of bus `bus`'s voltage angle among the unknowns, if it is one.
    pub fn angle_unknown(&self, bus: usize) -> Option<usize> {
        self.inner
            .theta_idx
            .get(bus)
            .copied()
            .filter(|&idx| idx != NONE)
    }

    /// Position of bus `bus`'s voltage magnitude among the unknowns, if it is one.
    pub fn magnitude_unknown(&self, bus: usize) -> Option<usize> {
        let s = &self.inner;
        s.vm_idx
            .get(bus)
            .copied()
            .filter(|&idx| idx != NONE)
            .map(|idx| s.n_theta + idx)
    }

    /// The linear solver, holding the factorization of [`Self::jacobian`] after
    /// a solve that took at least one step. `None` if there are no unknowns.
    pub fn linear_solver_mut(&mut self) -> Option<&mut L> {
        self.inner.lu.as_mut()
    }
}

impl<L: SparseLu> Inner<L> {
    fn check_structure(&self, problem: &PfProblem) -> Result<(), NewtonError> {
        problem.validate()?;
        if problem.bus_types != self.bus_types
            || problem.ybus.col_ptr() != self.ybus_col_ptr
            || problem.ybus.row_idx() != self.ybus_row_idx
        {
            return Err(NewtonError::StructureChanged);
        }
        Ok(())
    }

    fn set_voltages(&mut self, v: &[Complex64]) {
        self.v.copy_from_slice(v);
        for (bus, v) in v.iter().enumerate() {
            self.vm[bus] = v.norm();
            self.va[bus] = v.arg();
        }
    }

    /// Computes bus currents, bus powers and the mismatch vector at the
    /// current voltages. Returns the infinity norm of the mismatch.
    fn evaluate(&mut self, problem: &PfProblem) -> f64 {
        let ybus = &problem.ybus;
        let (rows, y) = (ybus.row_idx(), ybus.values());
        self.ibus.fill(Complex64::ZERO);
        for (k, &vk) in self.v.iter().enumerate() {
            for p in ybus.col_range(k) {
                let term = y[p] * vk;
                self.branch_terms[p] = term;
                self.ibus[rows[p]] += term;
            }
        }

        for bus in 0..self.v.len() {
            let s = self.v[bus] * self.ibus[bus].conj();
            self.s_calc[bus] = s;
            let (theta, vm) = (self.theta_idx[bus], self.vm_idx[bus]);
            if theta != NONE {
                self.mismatch[theta] = s.re - problem.s_sched[bus].re;
            }
            if vm != NONE {
                self.mismatch[self.n_theta + vm] = s.im - problem.s_sched[bus].im;
            }
        }
        // `f64::max` skips NaN, so a NaN mismatch has to be carried explicitly.
        self.mismatch.iter().fold(0.0f64, |norm, &f| {
            if norm.is_nan() || f.is_nan() {
                f64::NAN
            } else {
                norm.max(f.abs())
            }
        })
    }

    /// Writes the Jacobian values for the current voltages. Requires
    /// [`Self::evaluate`] to have run at these voltages.
    ///
    /// With `a = V[i] conj(Y[i][k] V[k])` and `S[i] = P[i] + jQ[i]` the bus power:
    ///
    /// * `dS[i]/dθ[k] = -j a` for `i != k` and `j (S[i] - a)` for `i == k`;
    /// * `dS[i]/d|V[k]| = a / |V[k]|` for `i != k` and `(S[i] + a) / |V[k]|` for `i == k`.
    ///
    /// The P rows take the real part, the Q rows the imaginary part.
    fn fill_jacobian(&mut self, problem: &PfProblem) {
        let ybus = &problem.ybus;
        let rows = ybus.row_idx();
        for k in 0..self.v.len() {
            for p in ybus.col_range(k) {
                self.branch_terms[p] = self.v[rows[p]] * self.branch_terms[p].conj();
            }
        }

        let a = &self.branch_terms;
        let (theta_idx, vm_idx, s_calc) = (&self.theta_idx, &self.vm_idx, &self.s_calc);
        let values = self.jacobian.values_mut();
        let mut pos = 0;

        for k in (0..theta_idx.len()).filter(|&k| theta_idx[k] != NONE) {
            let range = ybus.col_range(k);
            for p in range.clone() {
                let i = rows[p];
                if theta_idx[i] != NONE {
                    values[pos] = if i == k {
                        a[p].im - s_calc[i].im
                    } else {
                        a[p].im
                    };
                    pos += 1;
                }
            }
            for p in range {
                let i = rows[p];
                if vm_idx[i] != NONE {
                    values[pos] = if i == k {
                        s_calc[i].re - a[p].re
                    } else {
                        -a[p].re
                    };
                    pos += 1;
                }
            }
        }

        for k in (0..vm_idx.len()).filter(|&k| vm_idx[k] != NONE) {
            let inv_vm = 1.0 / self.vm[k];
            let range = ybus.col_range(k);
            for p in range.clone() {
                let i = rows[p];
                if theta_idx[i] != NONE {
                    values[pos] = inv_vm
                        * if i == k {
                            s_calc[i].re + a[p].re
                        } else {
                            a[p].re
                        };
                    pos += 1;
                }
            }
            for p in range {
                let i = rows[p];
                if vm_idx[i] != NONE {
                    values[pos] = inv_vm
                        * if i == k {
                            s_calc[i].im + a[p].im
                        } else {
                            a[p].im
                        };
                    pos += 1;
                }
            }
        }
        debug_assert_eq!(pos, values.len());
    }

    /// One Newton step: solve `J dx = -F` and update angles and magnitudes.
    fn newton_step(&mut self, problem: &PfProblem) -> Result<(), LinearError> {
        self.fill_jacobian(problem);
        let Some(lu) = self.lu.as_mut() else {
            return Ok(());
        };
        lu.factorize(self.jacobian.values())?;
        for (dx, f) in self.step.iter_mut().zip(&self.mismatch) {
            *dx = -f;
        }
        lu.solve_in_place(&mut self.step)?;

        for bus in 0..self.v.len() {
            let (theta, vm) = (self.theta_idx[bus], self.vm_idx[bus]);
            if theta == NONE {
                continue;
            }
            self.va[bus] += self.step[theta];
            if vm != NONE {
                self.vm[bus] += self.step[self.n_theta + vm];
                // A step that overshoots through zero would leave a negative
                // magnitude. The same phasor has a positive magnitude and the
                // opposite angle; keep that representation.
                if self.vm[bus] < 0.0 {
                    self.vm[bus] = -self.vm[bus];
                    self.va[bus] += std::f64::consts::PI;
                }
            }
            let (sin, cos) = self.va[bus].sin_cos();
            self.v[bus] = Complex64::new(self.vm[bus] * cos, self.vm[bus] * sin);
        }
        Ok(())
    }
}

#[cfg(all(test, feature = "faer"))]
mod tests {
    use super::*;
    use crate::linear::FaerLu;

    fn y(r: f64, x: f64) -> Complex64 {
        Complex64::new(r, x).inv()
    }

    /// Admittance matrix of a network given as (from, to, series y, total charging b).
    fn ybus(n: usize, branches: &[(usize, usize, Complex64, f64)]) -> CscMatrix<Complex64> {
        let mut triplets = Vec::new();
        for &(f, t, ys, b) in branches {
            let shunt = Complex64::new(0.0, b / 2.0);
            triplets.push((f, f, ys + shunt));
            triplets.push((t, t, ys + shunt));
            triplets.push((f, t, -ys));
            triplets.push((t, f, -ys));
        }
        CscMatrix::from_triplets(n, n, &triplets)
    }

    /// Five buses, a mesh, one of each bus type and then some.
    fn five_bus() -> PfProblem {
        let branches = [
            (0, 1, y(0.02, 0.06), 0.06),
            (0, 2, y(0.08, 0.24), 0.05),
            (1, 2, y(0.06, 0.18), 0.04),
            (1, 3, y(0.06, 0.18), 0.04),
            (1, 4, y(0.04, 0.12), 0.03),
            (2, 3, y(0.01, 0.03), 0.02),
            (3, 4, y(0.08, 0.24), 0.05),
        ];
        PfProblem {
            base_mva: 100.0,
            ybus: ybus(5, &branches),
            bus_types: vec![
                BusType::Ref,
                BusType::Pv,
                BusType::Pq,
                BusType::Pq,
                BusType::Pq,
            ],
            s_sched: vec![
                Complex64::ZERO,
                Complex64::new(0.2, 0.0),
                Complex64::new(-0.45, -0.15),
                Complex64::new(-0.40, -0.05),
                Complex64::new(-0.60, -0.10),
            ],
            v_start: vec![
                Complex64::new(1.06, 0.0),
                Complex64::new(1.045, 0.0),
                Complex64::ONE,
                Complex64::ONE,
                Complex64::ONE,
            ],
        }
    }

    #[test]
    fn solves_two_bus_feeder_like_the_closed_form() {
        // Ref bus at 1.0 p.u. feeding P + jQ through z = r + jx. The receiving
        // voltage magnitude solves a biquadratic equation.
        let (r, x, p, q) = (0.01, 0.05, 0.5, 0.2);
        let ys = y(r, x);
        let problem = PfProblem {
            base_mva: 100.0,
            ybus: CscMatrix::from_triplets(
                2,
                2,
                &[(0, 0, ys), (1, 0, -ys), (0, 1, -ys), (1, 1, ys)],
            ),
            bus_types: vec![BusType::Ref, BusType::Pq],
            s_sched: vec![Complex64::ZERO, Complex64::new(-p, -q)],
            v_start: vec![Complex64::ONE; 2],
        };
        let mut solver = NewtonSolver::<FaerLu>::new(&problem).unwrap();
        let report = solver
            .solve(
                &problem,
                &NewtonOptions {
                    tolerance_pu: 1e-12,
                    max_iterations: 10,
                },
            )
            .unwrap();
        assert!(report.converged);

        // |V|^4 + (2(rp + xq) - 1)|V|^2 + (r^2 + x^2)(p^2 + q^2) = 0, upper root.
        let b = 2.0 * (r * p + x * q) - 1.0;
        let c = (r * r + x * x) * (p * p + q * q);
        let vm = ((-b + (b * b - 4.0 * c).sqrt()) / 2.0).sqrt();
        assert!((solver.voltages()[1].norm() - vm).abs() < 1e-12);
        assert_eq!(solver.voltages()[0], Complex64::ONE);
    }

    #[test]
    fn solution_satisfies_the_power_flow_equations() {
        let problem = five_bus();
        let mut solver = NewtonSolver::<FaerLu>::new(&problem).unwrap();
        let report = solver
            .solve(
                &problem,
                &NewtonOptions {
                    tolerance_pu: 1e-11,
                    max_iterations: 10,
                },
            )
            .unwrap();
        assert!(report.converged, "{report:?}");
        assert!(report.iterations <= 5);
        assert_eq!(solver.mismatch_history().len(), report.iterations + 1);

        // Check against the equations themselves, computed independently.
        let v = solver.voltages();
        let mut i = vec![Complex64::ZERO; 5];
        problem.ybus.mul_vec_into(v, &mut i);
        for bus in 0..5 {
            let s = v[bus] * i[bus].conj();
            match problem.bus_types[bus] {
                BusType::Ref => assert_eq!(v[bus], problem.v_start[bus]),
                BusType::Pv => {
                    assert!((s.re - problem.s_sched[bus].re).abs() < 1e-10);
                    assert!((v[bus].norm() - problem.v_start[bus].norm()).abs() < 1e-12);
                }
                BusType::Pq => assert!((s - problem.s_sched[bus]).norm() < 1e-10),
            }
        }
    }

    #[test]
    fn jacobian_matches_finite_differences() {
        let problem = five_bus();
        let mut solver = NewtonSolver::<FaerLu>::new(&problem).unwrap();
        // An arbitrary operating point away from the flat start.
        let v0: Vec<Complex64> = [
            (1.06, 0.0),
            (1.045, -0.05),
            (0.98, -0.09),
            (0.97, -0.10),
            (0.95, -0.12),
        ]
        .iter()
        .map(|&(m, a)| Complex64::from_polar(m, a))
        .collect();
        let jacobian = solver.jacobian_at(&problem, &v0).unwrap().clone();
        let dim = solver.dimension();
        assert_eq!(dim, 4 + 3);

        let mismatch_at = |solver: &mut NewtonSolver<FaerLu>, v: &[Complex64]| {
            solver.inner.set_voltages(v);
            solver.inner.evaluate(&problem);
            solver.inner.mismatch.clone()
        };

        let h = 1e-6;
        let mut dense = vec![vec![0.0; dim]; dim];
        for col in 0..dim {
            for p in jacobian.col_range(col) {
                dense[jacobian.row_idx()[p]][col] = jacobian.values()[p];
            }
        }
        for bus in 0..5 {
            for (unknown, is_angle) in [
                (solver.angle_unknown(bus), true),
                (solver.magnitude_unknown(bus), false),
            ] {
                let Some(col) = unknown else { continue };
                let perturbed = |sign: f64| {
                    let mut v = v0.clone();
                    let (m, a) = v[bus].to_polar();
                    v[bus] = if is_angle {
                        Complex64::from_polar(m, a + sign * h)
                    } else {
                        Complex64::from_polar(m + sign * h, a)
                    };
                    v
                };
                let plus = mismatch_at(&mut solver, &perturbed(1.0));
                let minus = mismatch_at(&mut solver, &perturbed(-1.0));
                for row in 0..dim {
                    let numeric = (plus[row] - minus[row]) / (2.0 * h);
                    assert!(
                        (numeric - dense[row][col]).abs() < 1e-7,
                        "d F[{row}] / d x[{col}]: analytic {} vs numeric {numeric}",
                        dense[row][col]
                    );
                }
            }
        }
    }

    #[test]
    fn solver_is_reusable_for_new_injections_but_not_new_structure() {
        let mut problem = five_bus();
        let mut solver = NewtonSolver::<FaerLu>::new(&problem).unwrap();
        let options = NewtonOptions::default();
        let first = solver.solve(&problem, &options).unwrap();
        let vm_before = solver.voltages()[4].norm();

        problem.s_sched[4] *= 1.5;
        let second = solver.solve(&problem, &options).unwrap();
        assert!(first.converged && second.converged);
        assert!(
            solver.voltages()[4].norm() < vm_before,
            "more load, lower voltage"
        );

        problem.bus_types[1] = BusType::Pq;
        assert_eq!(
            solver.solve(&problem, &options),
            Err(NewtonError::StructureChanged)
        );
    }

    #[test]
    fn reports_bad_input_and_non_convergence() {
        let mut isolated = five_bus();
        let mut triplets = Vec::new();
        for col in 0..5 {
            for p in isolated.ybus.col_range(col) {
                let row = isolated.ybus.row_idx()[p];
                if row != 4 && col != 4 {
                    triplets.push((row, col, isolated.ybus.values()[p]));
                }
            }
        }
        isolated.ybus = CscMatrix::from_triplets(5, 5, &triplets);
        assert_eq!(
            NewtonSolver::<FaerLu>::new(&isolated).err(),
            Some(NewtonError::IsolatedBus { bus: 4 })
        );

        let mut no_ref = five_bus();
        no_ref.bus_types[0] = BusType::Pv;
        assert_eq!(
            NewtonSolver::<FaerLu>::new(&no_ref).err(),
            Some(NewtonError::Problem(ProblemError::NoReferenceBus))
        );

        // Twenty times the load is far beyond what the network can carry: no
        // solution exists, so the iteration must not report convergence.
        let mut overloaded = five_bus();
        for s in &mut overloaded.s_sched {
            *s *= 20.0;
        }
        let mut solver = NewtonSolver::<FaerLu>::new(&overloaded).unwrap();
        match solver.solve(&overloaded, &NewtonOptions::default()) {
            Ok(report) => {
                assert!(!report.converged);
                assert_eq!(report.iterations, 10);
            }
            Err(err) => assert!(
                matches!(
                    err,
                    NewtonError::Diverged { .. } | NewtonError::Linear { .. }
                ),
                "{err}"
            ),
        }
    }

    #[test]
    fn a_problem_without_unknowns_is_already_solved() {
        let ys = y(0.01, 0.05);
        let problem = PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(1, 1, &[(0, 0, ys)]),
            bus_types: vec![BusType::Ref],
            s_sched: vec![Complex64::ZERO],
            v_start: vec![Complex64::new(1.02, 0.0)],
        };
        let mut solver = NewtonSolver::<FaerLu>::new(&problem).unwrap();
        let report = solver.solve(&problem, &NewtonOptions::default()).unwrap();
        assert_eq!(
            report,
            NewtonReport {
                converged: true,
                iterations: 0,
                mismatch_pu: 0.0
            }
        );
        assert!(solver.linear_solver_mut().is_none());
    }
}
