//! The fast-decoupled power flow: two constant matrices, factorized once.
//!
//! Angles follow active power, magnitudes follow reactive power, each
//! through a matrix that does not change during the iteration. A step costs
//! two triangular solves instead of a factorization; more steps are needed
//! than with Newton's method, and the convergence is linear. The mismatch is
//! the exact one, so what it converges to is the solution of the power-flow
//! problem, not of an approximation.

use perunit_numeric::{BusType, Complex64, CscMatrix, DecoupledMatrices, PfProblem, ProblemError};

use crate::linear::{LinearError, Pattern, SparseLu};
use crate::newton::{NewtonError, NewtonOptions, NewtonReport};
use crate::round_off::{LARGEST_MVA, RoundOff, at_the_bottom};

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
    ) -> Result<Self, NewtonError> {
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
        let pattern = Pattern {
            n: buses.len(),
            col_ptr: &col_ptr,
            row_idx: &row_idx,
        };
        let factorized = L::analyze(pattern).and_then(|mut lu| {
            lu.factorize(&values)?;
            Ok(lu)
        });
        match factorized {
            Ok(lu) => Ok(Self {
                buses,
                lu: Some(lu),
            }),
            Err(source) => Err(NewtonError::Linear {
                iteration: 0,
                bus: match source {
                    LinearError::Singular { column } => column.map(|column| buses[column]),
                    _ => None,
                },
                source,
            }),
        }
    }

    /// Solves for the step of this part's unknowns; `rhs` is per unknown.
    fn solve(&mut self, rhs: &mut [f64], iteration: usize) -> Result<(), NewtonError> {
        match self.lu.as_mut() {
            Some(lu) => lu
                .solve_in_place(rhs)
                .map_err(|source| NewtonError::Linear {
                    iteration,
                    bus: None,
                    source,
                }),
            None => Ok(()),
        }
    }
}

/// What is scheduled less what flows, per bus, and the largest entry among
/// the equations of the problem of that divided by the voltage magnitude:
/// the quantity the method iterates on, and the one pandapower's test of
/// convergence looks at.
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
        let magnitude = v[bus].norm();
        norm = norm.max(p.abs() / magnitude).max(q.abs() / magnitude);
    }
    norm
}

/// Solves `problem` with the fast-decoupled method, steered by `matrices`.
///
/// Starts from `problem.v_start`. `options.max_iterations` counts pairs of
/// an angle step and a magnitude step; the method needs more of them than
/// Newton's needs steps. It has converged when the largest mismatch divided
/// by the voltage magnitude of its bus is below `options.tolerance_pu`, or
/// where what is above it is rounding ([`round_off`](crate::round_off));
/// `report.mismatch_pu` is that quantity: at voltages near 1 p.u. it is close
/// to the mismatch the Newton solver reports, and not the same.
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
    for (field, matrix) in [("b_p", &matrices.b_p), ("b_q", &matrices.b_q)] {
        for found in [matrix.nrows(), matrix.ncols()] {
            if found != n {
                return Err(NewtonError::Problem(ProblemError::LengthMismatch {
                    field,
                    expected: n,
                    found,
                }));
            }
        }
    }
    let types = &problem.bus_types;
    let mut angles: Part<L> = Part::new(&matrices.b_p, |bus| types[bus] != BusType::Ref)?;
    let mut magnitudes: Part<L> = Part::new(&matrices.b_q, |bus| types[bus] == BusType::Pq)?;

    let mut vm: Vec<f64> = problem.v_start.iter().map(|v| v.norm()).collect();
    let mut va: Vec<f64> = problem.v_start.iter().map(|v| v.arg()).collect();
    let mut v = problem.v_start.clone();
    let mut miss = vec![Complex64::ZERO; n];
    let mut norm = mismatch(problem, &v, &mut miss);
    let mut iterations = 0;
    if !norm.is_finite() {
        return Err(NewtonError::Diverged { iteration: 0 });
    }
    let (mut rhs_p, mut rhs_q) = (
        vec![0.0; angles.buses.len()],
        vec![0.0; magnitudes.buses.len()],
    );
    let rebuild = |v: &mut [Complex64], vm: &[f64], va: &[f64]| {
        for bus in 0..v.len() {
            v[bus] = Complex64::from_polar(vm[bus], va[bus]);
        }
    };
    let mut round_off = RoundOff::new(&problem.ybus);
    let mut history = Vec::new();
    let mut holds = |v: &[Complex64], miss: &[Complex64], norm: f64| {
        history.push(norm);
        let left = |bus: usize| {
            let left = match types[bus] {
                BusType::Ref => 0.0,
                BusType::Pv => miss[bus].re.abs(),
                BusType::Pq => miss[bus].re.abs().max(miss[bus].im.abs()),
            };
            let tolerance = options.tolerance_pu * v[bus].norm();
            if left < tolerance { 0.0 } else { left }
        };
        let largest = LARGEST_MVA / problem.base_mva;
        // an angle step leaves the reactive mismatch, a magnitude step the
        // active one: only the two together bring the largest down
        norm < options.tolerance_pu
            || at_the_bottom(&history, 2) && round_off.explains(problem, v, left, largest)
    };
    let mut converged = holds(&v, &miss, norm);
    while !converged && iterations < options.max_iterations {
        iterations += 1;
        // angles from the active power
        for (k, &bus) in angles.buses.iter().enumerate() {
            rhs_p[k] = miss[bus].re / vm[bus];
        }
        angles.solve(&mut rhs_p, iterations)?;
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
        converged = holds(&v, &miss, norm);
        if converged {
            break;
        }
        // magnitudes from the reactive power
        for (k, &bus) in magnitudes.buses.iter().enumerate() {
            rhs_q[k] = miss[bus].im / vm[bus];
        }
        magnitudes.solve(&mut rhs_q, iterations)?;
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
        converged = holds(&v, &miss, norm);
    }
    Ok(DecoupledSolution {
        voltages: v,
        report: NewtonReport {
            converged,
            iterations,
            mismatch_pu: norm,
        },
    })
}

#[cfg(all(test, any(feature = "faer", feature = "klu")))]
mod tests {
    use super::*;
    use crate::linear::DefaultLu;

    /// A reference bus feeding a load over 0.01 + 0.1i p.u.
    fn feeder() -> (PfProblem, DecoupledMatrices) {
        let ys = Complex64::ONE / Complex64::new(0.01, 0.1);
        let problem = PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(
                2,
                2,
                &[(0, 0, ys), (1, 0, -ys), (0, 1, -ys), (1, 1, ys)],
            ),
            bus_types: vec![BusType::Ref, BusType::Pq],
            s_sched: vec![Complex64::ZERO, Complex64::new(-1.0, -0.3)],
            v_start: vec![Complex64::ONE; 2],
            i_sched: Vec::new(),
        };
        let b = |x: f64| {
            CscMatrix::from_triplets(2, 2, &[(0, 0, x), (1, 0, -x), (0, 1, -x), (1, 1, x)])
        };
        (
            problem,
            DecoupledMatrices {
                b_p: b(10.0),
                b_q: b(-ys.im),
            },
        )
    }

    #[test]
    fn it_converges_on_the_mismatch_per_volt() {
        let (problem, matrices) = feeder();
        let options = NewtonOptions {
            max_iterations: 30,
            ..NewtonOptions::default()
        };
        let solved = solve_decoupled::<DefaultLu>(&problem, &matrices, &options).unwrap();
        assert!(solved.report.converged && solved.report.mismatch_pu < options.tolerance_pu);
        // the voltage is below 1 p.u., so the mismatch itself is smaller still
        let mut miss = vec![Complex64::ZERO; 2];
        problem.ybus.mul_vec_into(&solved.voltages, &mut miss);
        let left = problem.s_sched[1] - solved.voltages[1] * miss[1].conj();
        assert!(solved.voltages[1].norm() < 1.0);
        assert!(left.re.abs().max(left.im.abs()) < solved.report.mismatch_pu * 1.000_001);
    }

    #[test]
    fn what_rounding_leaves_is_enough() {
        // the feeder with a coupler of 0.1 milliohm at 380 kV on 1 MVA before
        // its load: no voltages bring the mismatch below 1e-8 p.u.
        let line = Complex64::new(1e3, -1e4);
        let contact = Complex64::new(0.0, -1.4e9);
        let problem = PfProblem {
            base_mva: 1.0,
            ybus: CscMatrix::from_triplets(
                3,
                3,
                &[
                    (0, 0, line),
                    (1, 0, -line),
                    (0, 1, -line),
                    (1, 1, line + contact),
                    (2, 1, -contact),
                    (1, 2, -contact),
                    (2, 2, contact),
                ],
            ),
            bus_types: vec![BusType::Ref, BusType::Pq, BusType::Pq],
            s_sched: vec![
                Complex64::ZERO,
                Complex64::ZERO,
                Complex64::new(-300.0, -80.0),
            ],
            v_start: vec![Complex64::new(1.02, 0.0); 3],
            i_sched: Vec::new(),
        };
        let [a, c] = [1.0e4, 1.4e9];
        let b = CscMatrix::from_triplets(
            3,
            3,
            &[
                (0, 0, a),
                (1, 0, -a),
                (0, 1, -a),
                (1, 1, a + c),
                (2, 1, -c),
                (1, 2, -c),
                (2, 2, c),
            ],
        );
        let matrices = DecoupledMatrices {
            b_p: b.clone(),
            b_q: b,
        };
        let options = NewtonOptions {
            max_iterations: 30,
            ..NewtonOptions::default()
        };
        let solved = solve_decoupled::<DefaultLu>(&problem, &matrices, &options).unwrap();
        assert!(solved.report.converged && solved.report.iterations < 15);
        assert!(solved.report.mismatch_pu > options.tolerance_pu);
        let mut newton: crate::newton::NewtonSolver =
            crate::newton::NewtonSolver::new(&problem).unwrap();
        assert!(newton.solve(&problem, &options).unwrap().converged);
        for (a, b) in solved.voltages.iter().zip(newton.voltages()) {
            assert!((a - b).norm() < 1e-9, "{a} {b}");
        }
    }

    #[test]
    fn matrices_of_another_size_are_an_error() {
        let (problem, matrices) = feeder();
        let options = NewtonOptions::default();
        let three = CscMatrix::from_triplets(3, 3, &[(0, 0, 1.0), (1, 1, 1.0), (2, 2, 1.0)]);
        let wide = CscMatrix::from_triplets(2, 1, &[(0, 0, 1.0)]);
        for (b_p, b_q, field, found) in [
            (three.clone(), matrices.b_q.clone(), "b_p", 3),
            (matrices.b_p.clone(), three, "b_q", 3),
            (wide, matrices.b_q.clone(), "b_p", 1),
        ] {
            let outcome =
                solve_decoupled::<DefaultLu>(&problem, &DecoupledMatrices { b_p, b_q }, &options);
            assert_eq!(
                outcome.unwrap_err(),
                NewtonError::Problem(ProblemError::LengthMismatch {
                    field,
                    expected: 2,
                    found
                })
            );
        }
    }
}
