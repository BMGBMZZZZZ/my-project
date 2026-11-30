//! The fast-decoupled power flow: two constant matrices, factorized once.
//!
//! Angles follow active power, magnitudes follow reactive power, each
//! through a matrix that does not change during the iteration. A step costs
//! two triangular solves instead of a factorization; more steps are needed
//! than with Newton's method, and the convergence is linear. The mismatch is
//! the exact one, so what it converges to is the solution of the power-flow
//! problem, not of an approximation.

use perunit_numeric::{BusType, Complex64, CscMatrix, DecoupledMatrices, PfProblem};

use crate::linear::{LinearError, Pattern, SparseLu};
use crate::newton::{NewtonError, NewtonOptions, NewtonReport};

/// The outcome of a fast-decoupled power flow.
#[derive(Debug, Clone, PartialEq)]
pub struct DecoupledSolution {
    /// The voltages, per unit: the solution if `report.converged`.
    pub voltages: Vec<Complex64>,
    /// Whether it converged, in how many iterations (one iteration is an
    /// angle step and a magnitude step), and the last mismatch.
    pub report: NewtonReport,
}

/// One of the two matrices, restricted to its unknowns and factorized.
struct Part<L> {
    /// The buses that are unknowns of this part, in order.
    buses: Vec<usize>,
    lu: Option<L>,
}

impl<L: SparseLu> Part<L> {
    fn new(
        matrix: &CscMatrix<f64>,
        is_unknown: impl Fn(usize) -> bool,
    ) -> Result<Self, LinearError> {
        let n = matrix.nrows();
        let buses: Vec<usize> = (0..n).filter(|&bus| is_unknown(bus)).collect();
        let mut position = vec![usize::MAX; n];
        for (k, &bus) in buses.iter().enumerate() {
            position[bus] = k;
        }
        if buses.is_empty() {
            return Ok(Self { buses, lu: None });
        }
        let (mut col_ptr, mut row_idx, mut values) = (vec![0], Vec::new(), Vec::new());
        for &col in &buses {
            for p in matrix.col_range(col) {
                let row = matrix.row_idx()[p];
                if position[row] != usize::MAX {
                    row_idx.push(position[row]);
                    values.push(matrix.values()[p]);
                }
            }
            col_ptr.push(row_idx.len());
        }
        let mut lu = L::analyze(Pattern {
            n: buses.len(),
            col_ptr: &col_ptr,
            row_idx: &row_idx,
        })?;
        lu.factorize(&values)?;
        Ok(Self {
            buses,
            lu: Some(lu),
        })
    }

    /// Solves for the step of this part's unknowns; `rhs` is per unknown.
    fn solve(&mut self, rhs: &mut [f64]) -> Result<(), LinearError> {
        match self.lu.as_mut() {
            Some(lu) => lu.solve_in_place(rhs),
            None => Ok(()),
        }
    }
}

/// What is scheduled less what flows, per bus, and its largest entry among
/// the equations of the problem.
fn mismatch(problem: &PfProblem, v: &[Complex64], out: &mut [Complex64]) -> f64 {
    problem.ybus.mul_vec_into(v, out);
    let mut norm = 0.0f64;
    for bus in 0..v.len() {
        let mut scheduled = problem.s_sched[bus];
        if let Some(&per_volt) = problem.i_sched.get(bus) {
            scheduled += per_volt * v[bus].norm();
        }
        out[bus] = scheduled - v[bus] * out[bus].conj();
        let (p, q) = match problem.bus_types[bus] {
            BusType::Ref => (0.0, 0.0),
            BusType::Pv => (out[bus].re, 0.0),
            BusType::Pq => (out[bus].re, out[bus].im),
        };
        if p.is_nan() || q.is_nan() {
            return f64::NAN;
        }
        norm = norm.max(p.abs()).max(q.abs());
    }
    norm
}

/// Solves `problem` with the fast-decoupled method, steered by `matrices`.
///
/// Starts from `problem.v_start`. `options.max_iterations` counts pairs of
/// an angle step and a magnitude step; the method needs more of them than
/// Newton's needs steps.
///
/// # Errors
///
/// A problem that is not well formed, matrices of another size, a singular
/// matrix, or voltages that stop being finite. Not converging is not an
/// error; see `report.converged`.
pub fn solve_decoupled<L: SparseLu>(
    problem: &PfProblem,
    matrices: &DecoupledMatrices,
    options: &NewtonOptions,
) -> Result<DecoupledSolution, NewtonError> {
    problem.validate()?;
    let n = problem.n_bus();
    assert!(
        matrices.b_p.nrows() == n && matrices.b_q.nrows() == n,
        "the decoupled matrices have one row per bus"
    );
    let linear = |source| NewtonError::Linear {
        iteration: 0,
        source,
    };
    let types = &problem.bus_types;
    let mut angles: Part<L> =
        Part::new(&matrices.b_p, |bus| types[bus] != BusType::Ref).map_err(linear)?;
    let mut magnitudes: Part<L> =
        Part::new(&matrices.b_q, |bus| types[bus] == BusType::Pq).map_err(linear)?;

    let mut vm: Vec<f64> = problem.v_start.iter().map(|v| v.norm()).collect();
    let mut va: Vec<f64> = problem.v_start.iter().map(|v| v.arg()).collect();
    let mut v = problem.v_start.clone();
    let mut miss = vec![Complex64::ZERO; n];
    let mut norm = mismatch(problem, &v, &mut miss);
    let mut iterations = 0;
    let (mut rhs_p, mut rhs_q) = (
        vec![0.0; angles.buses.len()],
        vec![0.0; magnitudes.buses.len()],
    );
    let rebuild = |v: &mut [Complex64], vm: &[f64], va: &[f64]| {
        for bus in 0..v.len() {
            v[bus] = Complex64::from_polar(vm[bus], va[bus]);
        }
    };
    while norm > options.tolerance_pu && iterations < options.max_iterations {
        iterations += 1;
        // angles from the active power
        for (k, &bus) in angles.buses.iter().enumerate() {
            rhs_p[k] = miss[bus].re / vm[bus];
        }
        angles
            .solve(&mut rhs_p)
            .map_err(|source| NewtonError::Linear {
                iteration: iterations,
                source,
            })?;
        for (k, &bus) in angles.buses.iter().enumerate() {
            va[bus] += rhs_p[k];
        }
        rebuild(&mut v, &vm, &va);
        norm = mismatch(problem, &v, &mut miss);
        if !norm.is_finite() {
            return Err(NewtonError::Diverged {
                iteration: iterations,
            });
        }
        if norm <= options.tolerance_pu {
            break;
        }
        // magnitudes from the reactive power
        for (k, &bus) in magnitudes.buses.iter().enumerate() {
            rhs_q[k] = miss[bus].im / vm[bus];
        }
        magnitudes
            .solve(&mut rhs_q)
            .map_err(|source| NewtonError::Linear {
                iteration: iterations,
                source,
            })?;
        for (k, &bus) in magnitudes.buses.iter().enumerate() {
            vm[bus] += rhs_q[k];
        }
        rebuild(&mut v, &vm, &va);
        norm = mismatch(problem, &v, &mut miss);
        if !norm.is_finite() {
            return Err(NewtonError::Diverged {
                iteration: iterations,
            });
        }
    }
    Ok(DecoupledSolution {
        voltages: v,
        report: NewtonReport {
            converged: norm <= options.tolerance_pu,
            iterations,
            mismatch_pu: norm,
        },
    })
}
