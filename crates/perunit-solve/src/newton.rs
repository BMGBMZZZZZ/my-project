//! Newton-Raphson power flow in polar coordinates.
//!
//! The unknowns are the voltage angles of all non-reference buses followed by
//! the voltage magnitudes of all PQ buses, each group in bus order. The
//! equations are the active-power mismatches of the non-reference buses
//! followed by the reactive-power mismatches of the PQ buses.
//!
//! Three things are done once per network structure, in [`NewtonSolver::new`],
//! and reused by every later solve: the Jacobian's sparsity pattern, the
//! symbolic analysis of that pattern, and the solver's work arrays. An
//! iteration refills the Jacobian values in place, factorizes and solves.
//!
//! The one piece of memory that can still grow after `new` is the storage of
//! the LU factors, which the backend sizes during the first factorizations of
//! a solver. From then on [`NewtonSolver::solve`] allocates nothing;
//! `tests/allocations.rs` checks that for a repeated solve with the default
//! backend. The iteration with step control keeps a copy of the voltages for
//! every step and does allocate.

use std::fmt;

use perunit_numeric::{BusType, Complex64, CscMatrix, PfProblem, ProblemError};

use crate::beyond::Usual;
use crate::linear::{LinearError, Pattern, SparseLu, cycles_that_turn};
use crate::parts::joined;
use crate::round_off::{LARGEST_MVA, RoundOff, at_the_bottom};

#[cfg(any(feature = "faer", feature = "klu"))]
use crate::linear::DefaultLu;

const NONE: usize = usize::MAX;

/// The voltage magnitude below which the balance of the currents counts, per
/// unit: see [`NewtonReport::mismatch_pu`].
const LOW_PU: f64 = 0.5;

/// The least voltage magnitude an iteration goes to, per unit. No network
/// has one, and the next step is still computed to some digits there.
const LEAST_PU: f64 = 1e-12;

/// Stopping criteria of the Newton iteration.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct NewtonOptions {
    /// The iteration stops as soon as the infinity norm of the power mismatch,
    /// in per-unit of the system base, is *below* this value.
    ///
    /// pandapower's `tolerance_mva` is compared against the per-unit mismatch
    /// in exactly the same way (it is not divided by the base power), so the
    /// same number means the same thing here. Where double precision cannot
    /// bring the mismatch that far down, what it can do is enough
    /// ([`round_off`](crate::round_off)).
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
    /// Whether the mismatch dropped below the tolerance, or to what rounding
    /// leaves of it ([`round_off`](crate::round_off)): then `mismatch_pu` is
    /// above the tolerance.
    pub converged: bool,
    /// Number of Newton steps taken.
    pub iterations: usize,
    /// Infinity norm of the power mismatch at the final voltages, per-unit.
    ///
    /// Where the voltage is below half the nominal one it is what is missing
    /// of the current: the mismatch divided by the voltage. At a bus without
    /// a voltage no power is missing, whatever current flows there, and an
    /// iteration can end at one that is no solution. With loads that take
    /// more of a constant current than the network can bring it does.
    pub mismatch_pu: f64,
}

/// Why a Newton solve could not run or had to stop.
#[derive(Clone, Debug, PartialEq)]
pub enum NewtonError {
    /// The problem is malformed.
    Problem(ProblemError),
    /// A bus that is not a reference bus has no branch to any other bus (no
    /// off-diagonal admittance other than zero). Its voltage is undetermined.
    /// Such buses must be removed before the problem reaches a solver.
    IsolatedBus {
        /// Position of the bus.
        bus: usize,
    },
    /// A group of buses is connected among itself but contains no reference
    /// bus, so its voltage angles are undetermined.
    IslandWithoutReference {
        /// The lowest-numbered bus of the island.
        bus: usize,
        /// Number of buses in the island.
        buses: usize,
    },
    /// The problem handed to [`NewtonSolver::solve`] does not have the bus
    /// types and admittance pattern the solver was built for.
    StructureChanged,
    /// The Jacobian could not be factorized or the linear solve failed.
    Linear {
        /// Number of Newton steps completed before the failure.
        iteration: usize,
        /// The bus whose voltage a singular matrix leaves undetermined, if
        /// the backend says for which column it found no pivot.
        bus: Option<usize>,
        /// What the linear solver reported.
        source: LinearError,
    },
    /// The mismatch became infinite or NaN: the iteration diverged.
    Diverged {
        /// Number of Newton steps completed before the mismatch blew up.
        iteration: usize,
    },
}

impl NewtonError {
    /// The message, with every bus called what `name` makes of its position.
    /// [`Display`](fmt::Display) calls it by the position itself, which means
    /// nothing to whoever knows the network by the labels of its buses.
    pub fn message(&self, name: impl Fn(usize) -> String) -> String {
        match self {
            Self::Problem(err) => format!("invalid power-flow problem: {err}"),
            Self::IsolatedBus { bus } => format!(
                "{} is not connected to any other bus and is not a reference bus",
                name(*bus)
            ),
            Self::IslandWithoutReference { bus, buses } => format!(
                "{} belongs to an island of {buses} buses without a reference bus",
                name(*bus)
            ),
            Self::StructureChanged => "the problem's bus types or admittance pattern differ from \
                                       the ones this solver was built for"
                .to_owned(),
            Self::Linear {
                iteration,
                bus: Some(bus),
                source: LinearError::Singular { .. },
            } => format!(
                "the matrix of the power flow is singular after {iteration} steps: it does not \
                 determine the voltage at {}",
                name(*bus)
            ),
            Self::Linear {
                iteration, source, ..
            } => format!("linear solve failed after {iteration} Newton steps: {source}"),
            Self::Diverged { iteration } => {
                format!("the power mismatch is not finite after {iteration} iterations")
            }
        }
    }
}

impl NewtonError {
    /// The same about a larger problem of which this one is a part: every bus
    /// is where `position` says.
    pub fn at(self, position: impl Fn(usize) -> usize) -> Self {
        match self {
            Self::Problem(ProblemError::InvalidStartVoltage { bus }) => {
                Self::Problem(ProblemError::InvalidStartVoltage { bus: position(bus) })
            }
            Self::IsolatedBus { bus } => Self::IsolatedBus { bus: position(bus) },
            Self::IslandWithoutReference { bus, buses } => Self::IslandWithoutReference {
                bus: position(bus),
                buses,
            },
            Self::Linear {
                iteration,
                bus,
                source,
            } => Self::Linear {
                iteration,
                bus: bus.map(position),
                source,
            },
            Self::Problem(_) | Self::StructureChanged | Self::Diverged { .. } => self,
        }
    }
}

impl fmt::Display for NewtonError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.message(|bus| format!("bus {bus}")))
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

/// What the stored Jacobian and the linear solver currently hold.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Linearization {
    /// Nothing that belongs to the current solve.
    Stale,
    /// The Jacobian values are filled; the factorization is not theirs.
    Filled,
    /// The Jacobian values are filled and the linear solver holds their factors.
    Factorized,
}

/// History entries reserved up front so that ordinary solves do not allocate
/// for them. Longer runs let the buffer grow.
const HISTORY_RESERVE: usize = 64;

#[derive(Debug)]
struct Inner<L> {
    // --- structure ---
    bus_types: Vec<BusType>,
    ybus_col_ptr: Vec<usize>,
    ybus_row_idx: Vec<usize>,
    /// Per bus column `k`: the rows of Ybus column `k` united with `k` itself.
    /// The Jacobian has a diagonal term whether or not Ybus stores `Y[k][k]`.
    merged_col_ptr: Vec<usize>,
    merged_rows: Vec<usize>,
    /// Position of each merged entry among the Ybus values, or `NONE` for a
    /// diagonal that Ybus does not store (and that therefore is zero).
    merged_ypos: Vec<usize>,
    /// Position of each bus's angle among the unknowns, or `NONE`.
    theta_idx: Vec<usize>,
    /// Position of each bus's magnitude among the magnitude unknowns, or `NONE`.
    vm_idx: Vec<usize>,
    n_theta: usize,
    jacobian: CscMatrix<f64>,
    /// `None` only if there are no unknowns at all.
    lu: Option<L>,
    linearization: Linearization,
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
    /// Union-find forest and per-root flag of the connectivity check.
    parent: Vec<usize>,
    has_ref: Vec<bool>,
    round_off: RoundOff,
}

fn find_root(parent: &mut [usize], mut bus: usize) -> usize {
    while parent[bus] != bus {
        parent[bus] = parent[parent[bus]];
        bus = parent[bus];
    }
    bus
}

/// Checks that every group of buses connected through non-zero admittances
/// contains a reference bus. Without one the group's angles are undetermined:
/// the Jacobian is singular, or, worse, a start vector that happens to satisfy
/// the equations is accepted as a solution.
///
/// This looks at admittance *values*, so it is repeated for every solve: a
/// reused solver may be handed a problem in which a branch has been zeroed.
fn check_connectivity(
    problem: &PfProblem,
    parent: &mut [usize],
    has_ref: &mut [bool],
) -> Result<(), NewtonError> {
    let n = problem.n_bus();
    for (bus, slot) in parent.iter_mut().enumerate() {
        *slot = bus;
    }
    let ybus = &problem.ybus;
    let (rows, y) = (ybus.row_idx(), ybus.values());
    for k in 0..n {
        for p in ybus.col_range(k) {
            let i = rows[p];
            if i != k && y[p] != Complex64::ZERO {
                let (a, b) = (find_root(parent, i), find_root(parent, k));
                // The lower-numbered root wins, so that a root is always the
                // lowest bus of its island.
                if a != b {
                    parent[a.max(b)] = a.min(b);
                }
            }
        }
    }
    has_ref.fill(false);
    for bus in 0..n {
        if problem.bus_types[bus] == BusType::Ref {
            has_ref[find_root(parent, bus)] = true;
        }
    }
    for bus in 0..n {
        let root = find_root(parent, bus);
        if !has_ref[root] {
            let buses = (0..n)
                .filter(|&other| find_root(parent, other) == root)
                .count();
            return Err(if buses == 1 {
                NewtonError::IsolatedBus { bus: root }
            } else {
                NewtonError::IslandWithoutReference { bus: root, buses }
            });
        }
    }
    Ok(())
}

/// Whether a problem is well formed and every group of its buses that hang
/// together has a reference bus, which [`NewtonSolver::new`] asks first too.
pub fn check(problem: &PfProblem) -> Result<(), NewtonError> {
    problem.validate()?;
    let n = problem.n_bus();
    check_connectivity(problem, &mut vec![0; n], &mut vec![false; n])
}

impl<L: SparseLu> NewtonSolver<L> {
    /// Analyses the structure of `problem`: which buses carry which unknowns,
    /// the Jacobian's sparsity pattern and its symbolic factorization.
    pub fn new(problem: &PfProblem) -> Result<Self, NewtonError> {
        problem.validate()?;
        let n = problem.n_bus();
        let ybus = &problem.ybus;
        let mut parent = vec![0; n];
        let mut has_ref = vec![false; n];
        check_connectivity(problem, &mut parent, &mut has_ref)?;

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

        // Each Ybus column with its diagonal position added where Ybus does
        // not store one. A bus whose admittances cancel to exactly zero is a
        // legitimate bus, and its Jacobian diagonal is not zero.
        let rows = ybus.row_idx();
        let mut merged_col_ptr = Vec::with_capacity(n + 1);
        let mut merged_rows = Vec::with_capacity(ybus.nnz() + n);
        let mut merged_ypos = Vec::with_capacity(ybus.nnz() + n);
        merged_col_ptr.push(0);
        for k in 0..n {
            let mut has_diagonal = false;
            for p in ybus.col_range(k) {
                let i = rows[p];
                if i > k && !has_diagonal {
                    merged_rows.push(k);
                    merged_ypos.push(NONE);
                    has_diagonal = true;
                }
                has_diagonal |= i == k;
                merged_rows.push(i);
                merged_ypos.push(p);
            }
            if !has_diagonal {
                merged_rows.push(k);
                merged_ypos.push(NONE);
            }
            merged_col_ptr.push(merged_rows.len());
        }

        // Jacobian pattern. Column of an unknown at bus k: one P row for every
        // non-reference bus i in the merged column, then one Q row for every
        // PQ bus in it. `fill_jacobian` walks the same order to write values.
        let mut col_ptr = Vec::with_capacity(dim + 1);
        let mut row_idx = Vec::new();
        col_ptr.push(0);
        for unknown_of in [&theta_idx, &vm_idx] {
            for k in (0..n).filter(|&k| unknown_of[k] != NONE) {
                let column = &merged_rows[merged_col_ptr[k]..merged_col_ptr[k + 1]];
                row_idx.extend(
                    column
                        .iter()
                        .filter(|&&i| theta_idx[i] != NONE)
                        .map(|&i| theta_idx[i]),
                );
                row_idx.extend(
                    column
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
                bus: None,
                source,
            })?)
        };

        Ok(Self {
            inner: Inner {
                bus_types: problem.bus_types.clone(),
                ybus_col_ptr: ybus.col_ptr().to_vec(),
                ybus_row_idx: ybus.row_idx().to_vec(),
                merged_col_ptr,
                merged_rows,
                merged_ypos,
                theta_idx,
                vm_idx,
                n_theta,
                jacobian,
                lu,
                linearization: Linearization::Stale,
                v: vec![Complex64::ZERO; n],
                vm: vec![0.0; n],
                va: vec![0.0; n],
                s_calc: vec![Complex64::ZERO; n],
                ibus: vec![Complex64::ZERO; n],
                branch_terms: vec![Complex64::ZERO; ybus.nnz()],
                mismatch: vec![0.0; dim],
                step: vec![0.0; dim],
                history: Vec::with_capacity(HISTORY_RESERVE + 1),
                parent,
                has_ref,
                round_off: RoundOff::new(ybus),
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
        check_connectivity(problem, &mut s.parent, &mut s.has_ref)?;
        s.linearization = Linearization::Stale;
        s.set_voltages(&problem.v_start);
        s.history.clear();
        // Never sized from the caller's limit alone: "no limit" is a common
        // way to set it, and reserving for it would abort the process.
        s.history.reserve(
            options
                .max_iterations
                .min(HISTORY_RESERVE)
                .saturating_add(1),
        );

        let mut mismatch = s.evaluate(problem);
        s.history.push(mismatch);
        let mut iterations = 0;
        loop {
            if !mismatch.is_finite() {
                return Err(NewtonError::Diverged {
                    iteration: iterations,
                });
            }
            let converged = s.holds(problem, mismatch, options.tolerance_pu);
            if converged || iterations >= options.max_iterations {
                return Ok(NewtonReport {
                    converged,
                    iterations,
                    mismatch_pu: mismatch,
                });
            }
            s.newton_step(problem)
                .map_err(|source| s.linear_error(iterations, source))?;
            iterations += 1;
            mismatch = s.evaluate(problem);
            s.history.push(mismatch);
        }
    }

    /// Like [`Self::solve`], with step control: a Newton step that does not
    /// bring the mismatch down is halved until it does.
    ///
    /// Where every step of the plain iteration brings the mismatch down this
    /// takes the same steps. Where a full step overshoots (a start far from
    /// the solution, a network near its limit) it goes on where the plain
    /// iteration diverges or wanders.
    /// It cannot find a solution that does not exist: if no fraction of a
    /// step down to 1/1024 brings the mismatch down, it stops, and the
    /// report says not converged with fewer steps than the limit.
    pub fn solve_damped(
        &mut self,
        problem: &PfProblem,
        options: &NewtonOptions,
    ) -> Result<NewtonReport, NewtonError> {
        let s = &mut self.inner;
        s.check_structure(problem)?;
        check_connectivity(problem, &mut s.parent, &mut s.has_ref)?;
        s.linearization = Linearization::Stale;
        s.set_voltages(&problem.v_start);
        s.history.clear();
        let mut mismatch = s.evaluate(problem);
        s.history.push(mismatch);
        let mut iterations = 0;
        loop {
            if !mismatch.is_finite() {
                return Err(NewtonError::Diverged {
                    iteration: iterations,
                });
            }
            let converged = s.holds(problem, mismatch, options.tolerance_pu);
            if converged || iterations >= options.max_iterations {
                return Ok(NewtonReport {
                    converged,
                    iterations,
                    mismatch_pu: mismatch,
                });
            }
            let before = s.merit();
            let (va, vm) = (s.va.clone(), s.vm.clone());
            s.newton_step(problem)
                .map_err(|source| s.linear_error(iterations, source))?;
            iterations += 1;
            mismatch = s.evaluate(problem);
            let mut scale = 1.0;
            // "not lower", which a NaN is too. What rounding leaves goes up
            // and down as it likes, and a full step that ends there has
            // solved every equation: half of it would not have.
            while s.merit().partial_cmp(&before) != Some(std::cmp::Ordering::Less)
                && !s.is_rounding(problem, options.tolerance_pu)
            {
                scale *= 0.5;
                if scale < 1.0 / 1024.0 {
                    // No way down along this step: back to where it started,
                    // which is as good as it gets. (Nothing of a step whose
                    // numbers overflowed would be no number.)
                    s.va.copy_from_slice(&va);
                    s.vm.copy_from_slice(&vm);
                    s.step.fill(0.0);
                    s.apply_step(1.0);
                    mismatch = s.evaluate(problem);
                    s.history.push(mismatch);
                    // the step that was taken back does not count
                    return Ok(NewtonReport {
                        converged: s.is_rounding(problem, options.tolerance_pu),
                        iterations: iterations - 1,
                        mismatch_pu: mismatch,
                    });
                }
                s.va.copy_from_slice(&va);
                s.vm.copy_from_slice(&vm);
                s.apply_step(scale);
                mismatch = s.evaluate(problem);
            }
            // the factors belong to the voltages before the step
            s.history.push(mismatch);
        }
    }

    /// One full Newton step from the `v_start` of `problem`, whatever the
    /// mismatch there.
    #[cfg(all(test, any(feature = "faer", feature = "klu")))]
    pub(crate) fn step(&mut self, problem: &PfProblem) -> Result<(), LinearError> {
        self.inner.set_voltages(&problem.v_start);
        self.inner.evaluate(problem);
        self.inner.newton_step(problem)
    }

    /// Evaluates the power-flow Jacobian of `problem` at the voltages `v`
    /// and returns it. The solver's state is left at `v`; the linear solver's
    /// factorization is not updated (see [`Self::linearize`] for that).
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
        if let Some(bus) = PfProblem::first_invalid_voltage(v) {
            return Err(ProblemError::InvalidStartVoltage { bus }.into());
        }
        s.set_voltages(v);
        s.evaluate(problem);
        s.fill_jacobian(problem);
        s.linearization = Linearization::Filled;
        Ok(&s.jacobian)
    }

    /// Fills the Jacobian of `problem` at the current voltages (those returned
    /// by [`Self::voltages`]) and factorizes it.
    ///
    /// [`Self::solve`] leaves the Jacobian and its factors at the iterate one
    /// step *before* the last one, or leaves nothing at all if it took no
    /// step. Call this after a solve to make [`Self::jacobian`] and
    /// [`Self::linear_solver_mut`] describe the final voltages themselves,
    /// which is what sensitivities and diagnostics need. `problem` must be the
    /// one that was solved.
    pub fn linearize(&mut self, problem: &PfProblem) -> Result<(), NewtonError> {
        let s = &mut self.inner;
        s.check_structure(problem)?;
        if let Some(bus) = PfProblem::first_invalid_voltage(&s.v) {
            return Err(ProblemError::InvalidStartVoltage { bus }.into());
        }
        s.evaluate(problem);
        s.fill_jacobian(problem);
        s.linearization = Linearization::Filled;
        if let Some(lu) = s.lu.as_mut() {
            let outcome = lu.factorize(s.jacobian.values());
            outcome.map_err(|source| s.linear_error(0, source))?;
        }
        s.linearization = Linearization::Factorized;
        Ok(())
    }

    /// Where the determinant of the Jacobian is negative: the first bus of every
    /// part of the network whose own is, in ascending order. A part is what
    /// hangs together without the reference buses ([`parts`](crate::parts)); it
    /// shares no unknown with the others. [`beyond`](crate::beyond) says what
    /// the sign is good for.
    ///
    /// It is that of the factorization which the linear solver holds: after
    /// [`Self::linearize`] at the current voltages, after a solve one step
    /// before the end. `None` if there is none, as after a solve that needed no
    /// step, or if the linear solver does not tell its pivots. `problem` must be
    /// the one that was solved.
    pub fn turned(&self, problem: &PfProblem) -> Option<Vec<usize>> {
        let s = &self.inner;
        let is_factorized = s.linearization == Linearization::Factorized;
        let lu = s.lu.as_ref().filter(|_| is_factorized)?;
        let turning = cycles_that_turn(&lu.pivots()?);
        if turning.is_empty() {
            return Some(Vec::new());
        }
        let mut bus_of = vec![NONE; s.jacobian.ncols()];
        for bus in 0..s.v.len() {
            let unknowns = [self.angle_unknown(bus), self.magnitude_unknown(bus)];
            for unknown in unknowns.into_iter().flatten() {
                bus_of[unknown] = bus;
            }
        }
        // whether the sign is turned an odd number of times at a bus
        let mut is_turned = vec![false; s.v.len()];
        for unknown in turning {
            is_turned[bus_of[unknown]] ^= true;
        }
        let odd = |part: &Vec<usize>| part.iter().filter(|&&bus| is_turned[bus]).count() % 2 == 1;
        let parts = joined(problem).into_iter().filter(odd);
        Some(parts.map(|part| part[0]).collect())
    }

    /// The buses with a voltage that is held whose real power falls when their
    /// angle goes ahead and nothing else changes: machines that are past the
    /// top of their own power-angle curve, in ascending order. That is of the
    /// last Jacobian too, and there are none without one.
    ///
    /// Next to a bus with a capacitive reactance to it, as one leg of a
    /// transformer with three windings often has, it is the other way round:
    /// there the power falls from the beginning, and rises past the top.
    pub fn past_the_top(&self, problem: &PfProblem) -> Vec<usize> {
        let s = &self.inner;
        if s.linearization == Linearization::Stale {
            return Vec::new();
        }
        let is_past = |&bus: &usize| {
            let unknown = self.angle_unknown(bus)?;
            let slope = s.jacobian.values()[s.jacobian.position(unknown, unknown)?];
            // what it begins with is `-b v^2`
            let b = problem.ybus.values()[problem.ybus.position(bus, bus)?].im;
            Some(slope * b > 0.0)
        };
        let machines = (0..s.v.len()).filter(|&bus| s.bus_types[bus] == BusType::Pv);
        machines.filter(|bus| is_past(bus) == Some(true)).collect()
    }

    /// Whether what a solve ended at is worth a closer look, for it may be a
    /// solution that the network is not operated at
    /// ([`parts_in_doubt`](crate::beyond::parts_in_doubt)). It takes little time
    /// to tell, from the last Jacobian and its factors.
    pub fn is_in_doubt(&self, problem: &PfProblem) -> bool {
        let is_turned = || self.turned(problem).is_some_and(|parts| !parts.is_empty());
        !self.past_the_top(problem).is_empty() || is_turned()
    }

    /// Whether what a solve ended at is [beyond](crate::beyond) a limit of the
    /// network somewhere. That is of the last Jacobian too; if its determinant
    /// is negative it is compared with the one without injections, which takes
    /// about as long as two steps.
    pub fn is_beyond_a_limit(&self, problem: &PfProblem) -> bool {
        let turned = self.turned(problem).unwrap_or_default();
        !Usual::default().without::<L>(turned, problem).is_empty()
    }

    /// Voltages of the last iterate, per-unit: the solution after a converged
    /// [`Self::solve`].
    pub fn voltages(&self) -> &[Complex64] {
        &self.inner.v
    }

    /// Infinity norm of the mismatch before the first step and after each
    /// step of the last [`Self::solve`], per-unit, as in
    /// [`NewtonReport::mismatch_pu`].
    pub fn mismatch_history(&self) -> &[f64] {
        &self.inner.history
    }

    /// The mismatch vector at the current voltages, per-unit, in the order of
    /// the equations: active power of every non-reference bus, then reactive
    /// power of every PQ bus. [`Self::angle_unknown`] and
    /// [`Self::magnitude_unknown`] give a bus's position in either part.
    pub fn mismatch(&self) -> &[f64] {
        &self.inner.mismatch
    }

    /// What is missing at `bus` at the current voltages, per-unit, of the
    /// larger of its active and reactive power or, where the voltage is low,
    /// current: [`NewtonReport::mismatch_pu`] is the largest.
    pub(crate) fn missing(&self, bus: usize) -> f64 {
        self.inner.missing(bus)
    }

    /// The Jacobian, if it has been filled since the last [`Self::solve`]
    /// began. After a solve that took at least one step it is the Jacobian at
    /// the iterate *before* the final step; after [`Self::jacobian_at`] or
    /// [`Self::linearize`] it is the one they computed. `None` on a new solver
    /// and after a solve that needed no step.
    pub fn jacobian(&self) -> Option<&CscMatrix<f64>> {
        (self.inner.linearization != Linearization::Stale).then_some(&self.inner.jacobian)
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

    /// The linear solver, if it currently holds the factorization of
    /// [`Self::jacobian`]: after a solve that took at least one step, or after
    /// [`Self::linearize`]. `None` otherwise, and always when there are no
    /// unknowns.
    pub fn linear_solver_mut(&mut self) -> Option<&mut L> {
        if self.inner.linearization == Linearization::Factorized {
            self.inner.lu.as_mut()
        } else {
            None
        }
    }
}

/// The larger of two numbers, and a NaN if either is one, which `f64::max`
/// passes over.
pub(crate) fn larger(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() {
        f64::NAN
    } else {
        a.max(b)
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
    /// current voltages. Returns [`NewtonReport::mismatch_pu`].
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
            // What is scheduled: a constant part and one that grows with the
            // voltage magnitude.
            let mut scheduled = problem.s_sched[bus];
            if let Some(&per_volt) = problem.i_sched.get(bus) {
                scheduled += per_volt * self.vm[bus];
            }
            let (theta, vm) = (self.theta_idx[bus], self.vm_idx[bus]);
            if theta != NONE {
                self.mismatch[theta] = s.re - scheduled.re;
            }
            if vm != NONE {
                self.mismatch[self.n_theta + vm] = s.im - scheduled.im;
            }
        }
        (0..self.v.len()).fold(0.0, |norm, bus| larger(norm, self.missing(bus)))
    }

    /// The larger of the mismatches of the active and the reactive power at a
    /// bus.
    fn power_missing(&self, bus: usize) -> f64 {
        let at = |equation: usize| self.mismatch[equation].abs();
        let of = |unknown: usize| Some(unknown).filter(|&k| k != NONE);
        let p = of(self.theta_idx[bus]).map_or(0.0, at);
        let q = of(self.vm_idx[bus]).map_or(0.0, |k| at(self.n_theta + k));
        larger(p, q)
    }

    /// See [`NewtonReport::mismatch_pu`].
    fn missing(&self, bus: usize) -> f64 {
        let (power, vm) = (self.power_missing(bus), self.vm[bus]);
        if vm < LOW_PU { power / vm } else { power }
    }

    /// Whether the equations hold at the current voltages: the largest
    /// `mismatch` is below the tolerance, or rounding explains what is left
    /// and the last step has not brought it down.
    fn holds(&mut self, problem: &PfProblem, mismatch: f64, tolerance: f64) -> bool {
        mismatch < tolerance
            || at_the_bottom(&self.history, 1) && self.is_rounding(problem, tolerance)
    }

    /// Whether rounding explains what is left of the mismatch above the
    /// tolerance, for an iteration that brings it down no further.
    fn is_rounding(&mut self, problem: &PfProblem, tolerance: f64) -> bool {
        let left: Vec<f64> = (0..self.v.len())
            .map(|bus| {
                if self.missing(bus) < tolerance {
                    0.0
                } else {
                    self.power_missing(bus)
                }
            })
            .collect();
        let largest = LARGEST_MVA / problem.base_mva;
        self.round_off
            .explains(problem, &self.v, |bus| left[bus], largest)
    }

    /// The error for a failure of the linear solver, with the bus the column
    /// without a pivot belongs to.
    fn linear_error(&self, iteration: usize, source: LinearError) -> NewtonError {
        let bus_of = |column: usize| {
            let at = |index: &[usize], k: usize| index.iter().position(|&unknown| unknown == k);
            match column.checked_sub(self.n_theta) {
                None => at(&self.theta_idx, column),
                Some(magnitude) => at(&self.vm_idx, magnitude),
            }
        };
        let bus = match source {
            LinearError::Singular {
                column: Some(column),
            } => bus_of(column),
            _ => None,
        };
        NewtonError::Linear {
            iteration,
            bus,
            source,
        }
    }

    /// Writes the Jacobian values for the current voltages. Requires
    /// [`Self::evaluate`] to have run at these voltages.
    ///
    /// With `a = V[i] conj(Y[i][k] V[k])` and `S[i] = P[i] + jQ[i]` the bus power:
    ///
    /// * `dS[i]/dθ[k] = -j a` for `i != k` and `j (S[i] - a)` for `i == k`;
    /// * `dS[i]/d|V[k]| = a / |V[k]|` for `i != k` and `(S[i] + a) / |V[k]|` for `i == k`.
    ///
    /// The P rows take the real part, the Q rows the imaginary part. Where
    /// Ybus stores no diagonal, `a` is zero and the `S[i]` terms remain.
    fn fill_jacobian(&mut self, problem: &PfProblem) {
        let ybus = &problem.ybus;
        let rows = ybus.row_idx();
        for k in 0..self.v.len() {
            for p in ybus.col_range(k) {
                self.branch_terms[p] = self.v[rows[p]] * self.branch_terms[p].conj();
            }
        }

        let (theta_idx, vm_idx, s_calc) = (&self.theta_idx, &self.vm_idx, &self.s_calc);
        // The part of the schedule that grows with the voltage magnitude
        // takes its slope off the diagonal.
        let i_sched = &problem.i_sched;
        let (col_ptr, merged_rows, ypos) =
            (&self.merged_col_ptr, &self.merged_rows, &self.merged_ypos);
        let branch_terms = &self.branch_terms;
        let term = |q: usize| match ypos[q] {
            NONE => Complex64::ZERO,
            p => branch_terms[p],
        };
        let values = self.jacobian.values_mut();
        let mut pos = 0;

        for k in (0..theta_idx.len()).filter(|&k| theta_idx[k] != NONE) {
            let range = col_ptr[k]..col_ptr[k + 1];
            for q in range.clone() {
                let i = merged_rows[q];
                if theta_idx[i] != NONE {
                    let a = term(q);
                    values[pos] = if i == k { a.im - s_calc[i].im } else { a.im };
                    pos += 1;
                }
            }
            for q in range {
                let i = merged_rows[q];
                if vm_idx[i] != NONE {
                    let a = term(q);
                    values[pos] = if i == k { s_calc[i].re - a.re } else { -a.re };
                    pos += 1;
                }
            }
        }

        for k in (0..vm_idx.len()).filter(|&k| vm_idx[k] != NONE) {
            let inv_vm = 1.0 / self.vm[k];
            let range = col_ptr[k]..col_ptr[k + 1];
            for q in range.clone() {
                let i = merged_rows[q];
                if theta_idx[i] != NONE {
                    let a = term(q);
                    values[pos] = inv_vm * if i == k { s_calc[i].re + a.re } else { a.re };
                    if i == k {
                        values[pos] -= i_sched.get(k).map_or(0.0, |per_volt| per_volt.re);
                    }
                    pos += 1;
                }
            }
            for q in range {
                let i = merged_rows[q];
                if vm_idx[i] != NONE {
                    let a = term(q);
                    values[pos] = inv_vm * if i == k { s_calc[i].im + a.im } else { a.im };
                    if i == k {
                        values[pos] -= i_sched.get(k).map_or(0.0, |per_volt| per_volt.im);
                    }
                    pos += 1;
                }
            }
        }
        debug_assert_eq!(pos, values.len());
    }

    /// One Newton step: solve `J dx = -F` and update angles and magnitudes.
    fn newton_step(&mut self, problem: &PfProblem) -> Result<(), LinearError> {
        self.fill_jacobian(problem);
        self.linearization = Linearization::Filled;
        let Some(lu) = self.lu.as_mut() else {
            return Ok(());
        };
        lu.factorize(self.jacobian.values())?;
        self.linearization = Linearization::Factorized;
        for (dx, f) in self.step.iter_mut().zip(&self.mismatch) {
            *dx = -f;
        }
        lu.solve_in_place(&mut self.step)?;
        self.apply_step(1.0);
        Ok(())
    }

    /// Moves the voltages by `scale` times the step last computed.
    fn apply_step(&mut self, scale: f64) {
        for bus in 0..self.v.len() {
            let (theta, vm) = (self.theta_idx[bus], self.vm_idx[bus]);
            if theta == NONE {
                continue;
            }
            self.va[bus] += scale * self.step[theta];
            if vm != NONE {
                self.vm[bus] += scale * self.step[self.n_theta + vm];
                // A step that overshoots through zero would leave a negative
                // magnitude. The same phasor has a positive magnitude and the
                // opposite angle; keep that representation.
                if self.vm[bus] < 0.0 {
                    self.vm[bus] = -self.vm[bus];
                    self.va[bus] += std::f64::consts::PI;
                }
                // An iteration without a solution can end at a bus without a
                // voltage. There is no Jacobian there. (A NaN stays one.)
                if self.vm[bus] < LEAST_PU {
                    self.vm[bus] = LEAST_PU;
                }
            }
            let (sin, cos) = self.va[bus].sin_cos();
            self.v[bus] = Complex64::new(self.vm[bus] * cos, self.vm[bus] * sin);
        }
    }

    /// Sum of the squares of the mismatch at the current voltages.
    fn merit(&self) -> f64 {
        self.mismatch.iter().map(|f| f * f).sum()
    }
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
mod tests {
    use super::*;
    use crate::linear::DefaultLu as Lu;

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

    fn five_bus_branches() -> Vec<(usize, usize, Complex64, f64)> {
        vec![
            (0, 1, y(0.02, 0.06), 0.06),
            (0, 2, y(0.08, 0.24), 0.05),
            (1, 2, y(0.06, 0.18), 0.04),
            (1, 3, y(0.06, 0.18), 0.04),
            (1, 4, y(0.04, 0.12), 0.03),
            (2, 3, y(0.01, 0.03), 0.02),
            (3, 4, y(0.08, 0.24), 0.05),
        ]
    }

    /// Five buses, a mesh, one of each bus type and then some.
    fn five_bus() -> PfProblem {
        let branches = five_bus_branches();
        PfProblem {
            i_sched: Vec::new(),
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
            i_sched: Vec::new(),
        };
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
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
    fn a_step_past_zero_keeps_the_phasor() {
        // Reactive power Q through x: V^2 - V + x Q = 0. From 0.3, below the
        // tip of the curve, the step ends at -0.175: the magnitude is 0.175
        // then, and the angle half a turn.
        let (x, q) = (0.1, 0.2);
        let ys = Complex64::new(0.0, x).inv();
        let problem = PfProblem {
            base_mva: 100.0,
            ybus: CscMatrix::from_triplets(
                2,
                2,
                &[(0, 0, ys), (1, 0, -ys), (0, 1, -ys), (1, 1, ys)],
            ),
            bus_types: vec![BusType::Ref, BusType::Pq],
            s_sched: vec![Complex64::ZERO, Complex64::new(0.0, -q)],
            v_start: vec![Complex64::ONE, Complex64::new(0.3, 0.0)],
            i_sched: Vec::new(),
        };
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
        solver.step(&problem).unwrap();
        let got = solver.voltages()[1];
        assert!((got + 0.175).norm() < 1e-12, "{got}");
    }

    #[test]
    fn solution_satisfies_the_power_flow_equations() {
        let problem = five_bus();
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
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
        // with and without injections that grow with the voltage magnitude
        let mut with_current = five_bus();
        with_current.i_sched = vec![
            Complex64::ZERO,
            Complex64::new(-0.1, 0.05),
            Complex64::new(-0.3, -0.1),
            Complex64::ZERO,
            Complex64::new(0.2, -0.15),
        ];
        for problem in [five_bus(), with_current] {
            let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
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

            let mismatch_at = |solver: &mut NewtonSolver<Lu>, v: &[Complex64]| {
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
    }

    #[test]
    fn solver_is_reusable_for_new_injections_but_not_new_structure() {
        let mut problem = five_bus();
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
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
            NewtonSolver::<Lu>::new(&isolated).err(),
            Some(NewtonError::IsolatedBus { bus: 4 })
        );

        let mut no_ref = five_bus();
        no_ref.bus_types[0] = BusType::Pv;
        assert_eq!(
            NewtonSolver::<Lu>::new(&no_ref).err(),
            Some(NewtonError::Problem(ProblemError::NoReferenceBus))
        );

        // Twenty times the load is far beyond what the network can carry: no
        // solution exists, so the iteration must not report convergence.
        let mut overloaded = five_bus();
        for s in &mut overloaded.s_sched {
            *s *= 20.0;
        }
        let mut solver = NewtonSolver::<Lu>::new(&overloaded).unwrap();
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
            i_sched: Vec::new(),
        };
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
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

    /// A lossless feeder: reference bus 0 at 1.0 p.u., PQ bus 1 behind a
    /// series susceptance `b`, drawing `load` and starting at `start`.
    fn lossless_feeder(b: f64, load: Complex64, start: Complex64) -> PfProblem {
        let ys = Complex64::new(0.0, -b);
        PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(
                2,
                2,
                &[(0, 0, ys), (1, 0, -ys), (0, 1, -ys), (1, 1, ys)],
            ),
            bus_types: vec![BusType::Ref, BusType::Pq],
            s_sched: vec![Complex64::ZERO, -load],
            v_start: vec![Complex64::ONE, start],
            i_sched: Vec::new(),
        }
    }

    #[test]
    fn an_injection_that_grows_with_the_voltage_is_part_of_the_equations() {
        // A load of 0.3 + 0.1j at rated voltage, all of it constant current.
        let mut problem = lossless_feeder(10.0, Complex64::ZERO, Complex64::ONE);
        problem.i_sched = vec![Complex64::ZERO, Complex64::new(-0.3, -0.1)];
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
        let report = solver.solve(&problem, &NewtonOptions::default()).unwrap();
        assert!(report.converged && report.iterations <= 5);
        let v = solver.voltages();
        let ys = Complex64::new(0.0, -10.0);
        let injected = v[1] * ((v[1] - v[0]) * ys).conj();
        let expected = Complex64::new(-0.3, -0.1) * v[1].norm();
        assert!((injected - expected).norm() < 1e-9);
        // less than the same load at constant power would take
        assert!(v[1].norm() < 1.0 && injected.re > -0.3);

        problem.i_sched = vec![Complex64::ZERO];
        assert!(NewtonSolver::<Lu>::new(&problem).is_err());
    }

    /// Infinity norm of the mismatch, computed from the equations alone.
    fn independent_mismatch(problem: &PfProblem, v: &[Complex64]) -> f64 {
        let mut i = vec![Complex64::ZERO; v.len()];
        problem.ybus.mul_vec_into(v, &mut i);
        (0..v.len())
            .map(|bus| {
                let ds = v[bus] * i[bus].conj() - problem.s_sched[bus];
                match problem.bus_types[bus] {
                    BusType::Ref => 0.0,
                    BusType::Pv => ds.re.abs(),
                    BusType::Pq => ds.re.abs().max(ds.im.abs()),
                }
            })
            .fold(0.0, f64::max)
    }

    #[test]
    fn convergence_is_decided_on_the_infinity_norm_of_the_mismatch() {
        let problem = five_bus();
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();

        // With no step allowed the report describes the start vector.
        let none = NewtonOptions {
            tolerance_pu: 1e-8,
            max_iterations: 0,
        };
        let report = solver.solve(&problem, &none).unwrap();
        let at_start = independent_mismatch(&problem, &problem.v_start);
        assert!(at_start > 0.1);
        assert!(!report.converged);
        assert_eq!(report.iterations, 0);
        assert!((report.mismatch_pu - at_start).abs() <= 1e-15);
        assert_eq!(solver.mismatch_history(), &[report.mismatch_pu]);

        // The tolerance is a strict bound, as in pandapower.
        let exactly = NewtonOptions {
            tolerance_pu: report.mismatch_pu,
            max_iterations: 0,
        };
        assert!(!solver.solve(&problem, &exactly).unwrap().converged);
        let just_above = NewtonOptions {
            tolerance_pu: report.mismatch_pu * (1.0 + 1e-12),
            max_iterations: 0,
        };
        assert!(solver.solve(&problem, &just_above).unwrap().converged);

        // After a real solve the report, the history and the equations agree.
        let report = solver.solve(&problem, &NewtonOptions::default()).unwrap();
        assert!(report.converged);
        assert_eq!(solver.mismatch_history().len(), report.iterations + 1);
        assert_eq!(
            report.mismatch_pu,
            *solver.mismatch_history().last().unwrap()
        );
        let truth = independent_mismatch(&problem, solver.voltages());
        assert!((report.mismatch_pu - truth).abs() <= 1e-15);
        assert!(
            solver
                .mismatch()
                .iter()
                .all(|f| f.abs() <= report.mismatch_pu)
        );

        // A surplus counts like a deficit, and reactive power like active power.
        for (load, expected) in [
            (Complex64::new(-0.5, 0.0), 0.5),
            (Complex64::new(0.0, 0.3), 0.3),
            (Complex64::new(0.0, -0.3), 0.3),
        ] {
            let feeder = lossless_feeder(10.0, load, Complex64::ONE);
            let mut solver = NewtonSolver::<Lu>::new(&feeder).unwrap();
            let report = solver.solve(&feeder, &none).unwrap();
            assert!(!report.converged, "load {load}");
            assert!(
                (report.mismatch_pu - expected).abs() <= 1e-15,
                "load {load}"
            );
        }
    }

    #[test]
    fn a_huge_iteration_limit_is_not_a_memory_request() {
        let problem = five_bus();
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
        for max_iterations in [usize::MAX, usize::MAX - 1, 1 << 40] {
            let options = NewtonOptions {
                tolerance_pu: 1e-8,
                max_iterations,
            };
            assert!(solver.solve(&problem, &options).unwrap().converged);
        }
    }

    #[test]
    fn a_singular_jacobian_is_an_error_that_names_the_step_and_the_bus() {
        // At |V| = 0.5 and zero angle the Jacobian of a lossless feeder is
        // diag(b |V|, b (2 |V| - 1)): exactly singular.
        let problem = lossless_feeder(10.0, Complex64::new(0.1, 0.0), Complex64::new(0.5, 0.0));
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
        let err = solver
            .solve(&problem, &NewtonOptions::default())
            .unwrap_err();
        assert!(
            matches!(
                err,
                NewtonError::Linear {
                    iteration: 0,
                    bus: Some(1),
                    source: LinearError::Singular { .. }
                }
            ),
            "{err}"
        );
        assert_eq!(
            err.message(|bus| format!("busbar {}", 10 * bus)),
            "the matrix of the power flow is singular after 0 steps: it does not determine the \
             voltage at busbar 10"
        );
        assert!(solver.linear_solver_mut().is_none());
    }

    /// A source of 1 p.u. that feeds a load of a constant current over a
    /// resistance of 1 p.u.
    fn constant_current(current: f64) -> PfProblem {
        PfProblem {
            i_sched: vec![Complex64::ZERO, Complex64::new(-current, 0.0)],
            base_mva: 100.0,
            ybus: ybus(2, &[(0, 1, y(1.0, 0.0), 0.0)]),
            bus_types: vec![BusType::Ref, BusType::Pq],
            s_sched: vec![Complex64::ZERO; 2],
            v_start: vec![Complex64::ONE; 2],
        }
    }

    #[test]
    fn a_bus_whose_voltage_goes_to_nothing_is_not_solved() {
        type Solve = fn(
            &mut NewtonSolver<Lu>,
            &PfProblem,
            &NewtonOptions,
        ) -> Result<NewtonReport, NewtonError>;
        for solve in [NewtonSolver::solve as Solve, NewtonSolver::solve_damped] {
            // 0.8 p.u. of current leave 0.2 p.u. of the voltage. More than
            // 1 p.u. cannot flow. Yet the less voltage there is the less power
            // is missing, and an iteration goes there.
            for (current, vm, missing) in [(0.8, 0.2, 0.0), (1.2, 0.0, 0.2), (3.0, 0.0, 2.0)] {
                for max_iterations in [10, 11, 12, 40, 1000] {
                    let problem = constant_current(current);
                    let options = NewtonOptions {
                        max_iterations,
                        ..NewtonOptions::default()
                    };
                    let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
                    let report = solve(&mut solver, &problem, &options).unwrap();
                    assert_eq!(report.converged, missing == 0.0, "{current} {report:?}");
                    let found = solver.voltages()[1].norm();
                    assert!((found - vm).abs() < 1e-5, "{current} {found} {report:?}");
                    let left = report.mismatch_pu;
                    assert!((left - missing).abs() < 1e-5, "{current} {report:?}");
                    // another solve can start there
                    assert_eq!(PfProblem::first_invalid_voltage(solver.voltages()), None);
                }
            }
        }
    }

    #[test]
    fn overflow_is_reported_as_divergence() {
        // A reactive demand of 1e300 p.u. makes the first step so large that
        // the bus power at the next iterate is no longer a finite number.
        let problem = lossless_feeder(10.0, Complex64::new(0.0, 1e300), Complex64::ONE);
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
        let err = solver
            .solve(&problem, &NewtonOptions::default())
            .unwrap_err();
        assert_eq!(err, NewtonError::Diverged { iteration: 1 });
    }

    #[test]
    fn step_control_goes_back_from_a_step_that_overflows() {
        // the mismatch at the start is a number, but its square is none, nor
        // is the step
        let problem = lossless_feeder(10.0, Complex64::new(0.0, 1.7e308), Complex64::ONE);
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
        let report = solver.solve_damped(&problem, &NewtonOptions::default());
        let as_at_the_start = NewtonReport {
            converged: false,
            iterations: 0,
            mismatch_pu: 1.7e308,
        };
        assert_eq!(report.unwrap(), as_at_the_start);
        assert_eq!(solver.voltages(), [Complex64::ONE; 2]);
    }

    #[test]
    fn a_reused_solver_honours_new_setpoints_and_admittances() {
        let mut problem = five_bus();
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
        let options = NewtonOptions {
            tolerance_pu: 1e-11,
            max_iterations: 20,
        };
        assert!(solver.solve(&problem, &options).unwrap().converged);

        // New reference and PV setpoints arrive through `v_start`.
        problem.v_start[0] = Complex64::from_polar(1.02, 0.1);
        problem.v_start[1] = Complex64::new(1.01, 0.0);
        assert!(solver.solve(&problem, &options).unwrap().converged);
        assert_eq!(solver.voltages()[0], problem.v_start[0]);
        assert!((solver.voltages()[1].norm() - 1.01).abs() < 1e-12);
        assert!(independent_mismatch(&problem, solver.voltages()) < 1e-10);

        // New admittance values on the same pattern.
        let before = solver.voltages()[4];
        for y in problem.ybus.values_mut() {
            *y *= 0.8;
        }
        assert!(solver.solve(&problem, &options).unwrap().converged);
        assert!(independent_mismatch(&problem, solver.voltages()) < 1e-10);
        assert!((solver.voltages()[4] - before).norm() > 1e-3);

        // A problem that became invalid is refused on a reused solver too.
        let mut invalid = problem.clone();
        invalid.v_start[3] = Complex64::ZERO;
        assert_eq!(
            solver.solve(&invalid, &options),
            Err(NewtonError::Problem(ProblemError::InvalidStartVoltage {
                bus: 3
            }))
        );
    }

    #[test]
    fn a_different_admittance_pattern_is_refused() {
        let problem = five_bus();
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
        let options = NewtonOptions::default();

        // Same number of entries, one branch moved from 0-2 to 0-4.
        let mut branches = five_bus_branches();
        branches[1] = (0, 4, y(0.08, 0.24), 0.05);
        let moved = PfProblem {
            ybus: ybus(5, &branches),
            ..problem.clone()
        };
        assert_eq!(moved.ybus.nnz(), problem.ybus.nnz());
        assert_eq!(
            solver.solve(&moved, &options),
            Err(NewtonError::StructureChanged)
        );

        // One branch more.
        let mut branches = five_bus_branches();
        branches.push((0, 4, y(0.08, 0.24), 0.05));
        let added = PfProblem {
            ybus: ybus(5, &branches),
            ..problem.clone()
        };
        assert_eq!(
            solver.solve(&added, &options),
            Err(NewtonError::StructureChanged)
        );
        assert_eq!(
            solver.jacobian_at(&added, &problem.v_start).err(),
            Some(NewtonError::StructureChanged)
        );
    }

    #[test]
    fn jacobian_and_factors_are_only_offered_when_they_are_current() {
        let problem = five_bus();
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
        assert!(solver.jacobian().is_none() && solver.linear_solver_mut().is_none());
        assert!(solver.linearize(&problem).is_err(), "no voltages yet");

        let options = NewtonOptions::default();
        solver.solve(&problem, &options).unwrap();
        assert!(solver.jacobian().is_some() && solver.linear_solver_mut().is_some());

        // A solve that needs no step fills nothing.
        let mut solved = problem.clone();
        solved.v_start = solver.voltages().to_vec();
        assert_eq!(solver.solve(&solved, &options).unwrap().iterations, 0);
        assert!(solver.jacobian().is_none() && solver.linear_solver_mut().is_none());

        // linearize() gives the Jacobian at the solution together with its
        // factors: solving J x = J 1 has to return ones.
        solver.linearize(&solved).unwrap();
        let jacobian = solver.jacobian().unwrap().clone();
        let n = jacobian.ncols();
        let mut rhs = vec![0.0; n];
        for col in 0..n {
            for p in jacobian.col_range(col) {
                rhs[jacobian.row_idx()[p]] += jacobian.values()[p];
            }
        }
        let lu = solver.linear_solver_mut().unwrap();
        lu.solve_in_place(&mut rhs).unwrap();
        assert!(rhs.iter().all(|x| (x - 1.0).abs() < 1e-10), "{rhs:?}");

        // jacobian_at() refills the matrix but not the factors.
        solver.jacobian_at(&problem, &problem.v_start).unwrap();
        assert!(solver.jacobian().is_some() && solver.linear_solver_mut().is_none());

        // ... and refuses voltages at which the Jacobian does not exist.
        let mut zero = problem.v_start.clone();
        zero[2] = Complex64::ZERO;
        assert_eq!(
            solver.jacobian_at(&problem, &zero).err(),
            Some(NewtonError::Problem(ProblemError::InvalidStartVoltage {
                bus: 2
            }))
        );
    }

    #[test]
    fn a_bus_without_a_stored_diagonal_is_an_ordinary_bus() {
        // Series compensation: reactances of +0.1 and -0.1 p.u. meet at bus 1,
        // so its diagonal admittance cancels to exactly zero. An assembly
        // that drops zeros stores no Y[1][1] at all.
        let (ya, yb) = (Complex64::new(0.0, -10.0), Complex64::new(0.0, 10.0));
        let entries = [
            (0, 0, ya),
            (0, 1, -ya),
            (1, 0, -ya),
            (1, 2, -yb),
            (2, 1, -yb),
            (2, 2, yb),
        ];
        let mut with_zero = entries.to_vec();
        with_zero.push((1, 1, Complex64::ZERO));
        let problem = |triplets: &[(usize, usize, Complex64)]| PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(3, 3, triplets),
            bus_types: vec![BusType::Ref, BusType::Pq, BusType::Pq],
            s_sched: vec![Complex64::ZERO, Complex64::ZERO, Complex64::new(-0.2, -0.1)],
            v_start: vec![Complex64::ONE; 3],
            i_sched: Vec::new(),
        };
        let (stored, dropped) = (problem(&with_zero), problem(&entries));
        assert_eq!(dropped.ybus.position(1, 1), None);

        let options = NewtonOptions {
            tolerance_pu: 1e-12,
            max_iterations: 20,
        };
        let mut voltages = Vec::new();
        for p in [&stored, &dropped] {
            let mut solver = NewtonSolver::<Lu>::new(p).unwrap();
            assert!(solver.solve(p, &options).unwrap().converged);
            assert!(independent_mismatch(p, solver.voltages()) < 1e-11);
            voltages.push(solver.voltages().to_vec());
        }
        for (a, b) in voltages[0].iter().zip(&voltages[1]) {
            assert!((a - b).norm() < 1e-12);
        }
        // The total series reactance is zero, so the load bus sits at the
        // reference voltage and bus 1 at 1 - j0.1 (0.2 - j0.1).
        assert!((voltages[1][2] - Complex64::ONE).norm() < 1e-10);
        assert!((voltages[1][1] - Complex64::new(0.99, -0.02)).norm() < 1e-10);
    }

    #[test]
    fn an_error_about_a_part_is_told_of_the_buses_of_the_whole() {
        let singular = LinearError::Singular { column: Some(5) };
        let linear = |bus| NewtonError::Linear {
            iteration: 3,
            bus,
            source: singular.clone(),
        };
        let start = |bus| NewtonError::Problem(ProblemError::InvalidStartVoltage { bus });
        let island = |bus| NewtonError::IslandWithoutReference { bus, buses: 2 };
        let isolated = |bus| NewtonError::IsolatedBus { bus };
        let unnamed = NewtonError::Diverged { iteration: 4 };
        for (told, expected) in [
            (linear(Some(1)), linear(Some(11))),
            (linear(None), linear(None)),
            (start(1), start(11)),
            (island(1), island(11)),
            (isolated(1), isolated(11)),
            (unnamed.clone(), unnamed),
        ] {
            assert_eq!(told.at(|bus| bus + 10), expected);
        }
    }

    #[test]
    fn islands_without_a_reference_bus_are_named() {
        let line = y(0.01, 0.05);
        let mut problem = PfProblem {
            base_mva: 1.0,
            ybus: ybus(4, &[(0, 1, line, 0.0), (2, 3, line, 0.0)]),
            bus_types: vec![BusType::Ref, BusType::Pq, BusType::Pq, BusType::Pq],
            s_sched: vec![Complex64::ZERO; 4],
            v_start: vec![Complex64::ONE; 4],
            i_sched: Vec::new(),
        };
        // Buses 2 and 3 hang together but not on the reference bus. Their
        // flat start satisfies their equations, so without this check the
        // iteration would report success for an undetermined island.
        assert_eq!(
            NewtonSolver::<Lu>::new(&problem).err(),
            Some(NewtonError::IslandWithoutReference { bus: 2, buses: 2 })
        );

        // With a reference bus of its own the island is fine.
        problem.bus_types[3] = BusType::Ref;
        let mut solver = NewtonSolver::<Lu>::new(&problem).unwrap();
        let options = NewtonOptions::default();
        assert!(solver.solve(&problem, &options).unwrap().converged);

        // A branch whose admittance is set to zero on a reused solver cuts a
        // bus off at solve time. The pattern is unchanged; the values tell.
        let mut cut = problem.clone();
        for col in [0, 1] {
            let p = cut.ybus.position(1 - col, col).unwrap();
            cut.ybus.values_mut()[p] = Complex64::ZERO;
        }
        assert_eq!(
            solver.solve(&cut, &options),
            Err(NewtonError::IsolatedBus { bus: 1 })
        );

        // A stored zero on the diagonal does not make a lone bus connected.
        let lone = PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(2, 2, &[(0, 0, line), (1, 1, Complex64::ZERO)]),
            bus_types: vec![BusType::Ref, BusType::Pq],
            s_sched: vec![Complex64::ZERO; 2],
            v_start: vec![Complex64::ONE; 2],
            i_sched: Vec::new(),
        };
        assert_eq!(
            NewtonSolver::<Lu>::new(&lone).err(),
            Some(NewtonError::IsolatedBus { bus: 1 })
        );
    }
}
