use std::fmt;

use crate::{Complex64, CscMatrix};

/// How a bus enters the power-flow equations.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum BusType {
    /// Reference (slack) bus: voltage magnitude and angle are given.
    Ref,
    /// Voltage-controlled bus: active power and voltage magnitude are given.
    Pv,
    /// Load bus: active and reactive power are given.
    Pq,
}

/// A steady-state AC power-flow problem in per-unit, ready to be solved.
///
/// This is all a solver gets to see. It may describe several electrical
/// islands at once, as long as every island contains a reference bus.
///
/// Sign convention: [`PfProblem::s_sched`] is the net power *injected into the
/// network* at each bus (generation minus load), so that at the solution
/// `V[i] * conj((Ybus V)[i]) = s_sched[i]` holds for the equations that apply
/// to bus `i`.
#[derive(Clone, Debug, PartialEq)]
pub struct PfProblem {
    /// System base power in MVA. Not used by the equations; it is what turns
    /// per-unit results back into MW and Mvar.
    pub base_mva: f64,
    /// Bus admittance matrix, per-unit, `n x n`.
    pub ybus: CscMatrix<Complex64>,
    /// Type of every bus.
    pub bus_types: Vec<BusType>,
    /// Scheduled net complex power injection per bus, per-unit. The real part
    /// is used at PV and PQ buses, the imaginary part at PQ buses.
    pub s_sched: Vec<Complex64>,
    /// Start voltages, per-unit. These also carry the setpoints: magnitude and
    /// angle are held at reference buses, the magnitude is held at PV buses.
    pub v_start: Vec<Complex64>,
    /// Scheduled injection that grows with the voltage magnitude, per-unit:
    /// bus `k` injects `i_sched[k] * |V[k]|` on top of `s_sched[k]`. This is
    /// the constant-current share of voltage-dependent loads (the
    /// constant-impedance share is in `ybus`). Empty if there is none.
    pub i_sched: Vec<Complex64>,
}

/// Why a [`PfProblem`] is not well formed.
#[derive(Clone, Debug, PartialEq)]
pub enum ProblemError {
    /// The admittance matrix is not square.
    YbusNotSquare {
        /// Number of rows.
        nrows: usize,
        /// Number of columns.
        ncols: usize,
    },
    /// A per-bus array does not have one entry per bus.
    LengthMismatch {
        /// Name of the offending field.
        field: &'static str,
        /// Number of buses, taken from the admittance matrix.
        expected: usize,
        /// Length that was found.
        found: usize,
    },
    /// The problem has no reference bus, so angles are undetermined.
    NoReferenceBus,
    /// A start voltage is zero or not finite.
    InvalidStartVoltage {
        /// Position of the bus.
        bus: usize,
    },
    /// A scheduled injection or an admittance is not finite.
    NonFiniteValue {
        /// Name of the offending field.
        field: &'static str,
    },
}

impl fmt::Display for ProblemError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match *self {
            Self::YbusNotSquare { nrows, ncols } => {
                write!(
                    f,
                    "the admittance matrix is {nrows} x {ncols}, expected a square matrix"
                )
            }
            Self::LengthMismatch {
                field,
                expected,
                found,
            } => {
                write!(
                    f,
                    "`{field}` has {found} entries, expected one per bus ({expected})"
                )
            }
            Self::NoReferenceBus => write!(f, "the problem has no reference bus"),
            Self::InvalidStartVoltage { bus } => {
                write!(f, "the start voltage of bus {bus} is zero or not finite")
            }
            Self::NonFiniteValue { field } => write!(f, "`{field}` contains a non-finite value"),
        }
    }
}

impl std::error::Error for ProblemError {}

impl PfProblem {
    /// Number of buses.
    pub fn n_bus(&self) -> usize {
        self.ybus.nrows()
    }

    /// Position of the first voltage that is zero or not finite, if there is
    /// one. A power-flow Jacobian cannot be evaluated at such a voltage.
    pub fn first_invalid_voltage(v: &[Complex64]) -> Option<usize> {
        v.iter()
            .position(|v| !(v.re.is_finite() && v.im.is_finite()) || v.norm_sqr() == 0.0)
    }

    /// Checks dimensions and values. Solvers call this before they start, so
    /// they never have to deal with malformed input further down.
    pub fn validate(&self) -> Result<(), ProblemError> {
        let n = self.ybus.nrows();
        if self.ybus.ncols() != n {
            return Err(ProblemError::YbusNotSquare {
                nrows: n,
                ncols: self.ybus.ncols(),
            });
        }
        for (field, found) in [
            ("bus_types", self.bus_types.len()),
            ("s_sched", self.s_sched.len()),
            ("v_start", self.v_start.len()),
        ] {
            if found != n {
                return Err(ProblemError::LengthMismatch {
                    field,
                    expected: n,
                    found,
                });
            }
        }
        if !self.i_sched.is_empty() && self.i_sched.len() != n {
            return Err(ProblemError::LengthMismatch {
                field: "i_sched",
                expected: n,
                found: self.i_sched.len(),
            });
        }
        if self
            .i_sched
            .iter()
            .any(|s| !(s.re.is_finite() && s.im.is_finite()))
        {
            return Err(ProblemError::NonFiniteValue { field: "i_sched" });
        }
        if !self.bus_types.contains(&BusType::Ref) {
            return Err(ProblemError::NoReferenceBus);
        }
        if let Some(bus) = Self::first_invalid_voltage(&self.v_start) {
            return Err(ProblemError::InvalidStartVoltage { bus });
        }
        if self
            .s_sched
            .iter()
            .any(|s| !(s.re.is_finite() && s.im.is_finite()))
        {
            return Err(ProblemError::NonFiniteValue { field: "s_sched" });
        }
        if self
            .ybus
            .values()
            .iter()
            .any(|y| !(y.re.is_finite() && y.im.is_finite()))
        {
            return Err(ProblemError::NonFiniteValue { field: "ybus" });
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn two_bus() -> PfProblem {
        let y = Complex64::new(1.0, -10.0);
        PfProblem {
            base_mva: 100.0,
            ybus: CscMatrix::from_triplets(2, 2, &[(0, 0, y), (0, 1, -y), (1, 0, -y), (1, 1, y)]),
            bus_types: vec![BusType::Ref, BusType::Pq],
            s_sched: vec![Complex64::ZERO, Complex64::new(-0.5, -0.2)],
            v_start: vec![Complex64::ONE; 2],
            i_sched: Vec::new(),
        }
    }

    #[test]
    fn accepts_a_well_formed_problem() {
        assert_eq!(two_bus().validate(), Ok(()));
    }

    #[test]
    fn every_kind_of_malformed_problem_is_reported() {
        let nan = Complex64::new(f64::NAN, 0.0);
        let inf = Complex64::new(0.0, f64::INFINITY);
        let y = Complex64::new(1.0, -10.0);
        type Break = fn(&mut PfProblem, Complex64, Complex64, Complex64);
        let cases: [(&str, Break, ProblemError); 13] = [
            (
                "Ybus not square",
                |p, _, _, y| p.ybus = CscMatrix::from_triplets(2, 3, &[(0, 0, y), (1, 1, y)]),
                ProblemError::YbusNotSquare { nrows: 2, ncols: 3 },
            ),
            (
                "bus_types too short",
                |p, _, _, _| {
                    p.bus_types.pop();
                },
                ProblemError::LengthMismatch {
                    field: "bus_types",
                    expected: 2,
                    found: 1,
                },
            ),
            (
                "s_sched too short",
                |p, _, _, _| {
                    p.s_sched.pop();
                },
                ProblemError::LengthMismatch {
                    field: "s_sched",
                    expected: 2,
                    found: 1,
                },
            ),
            (
                "v_start too long",
                |p, _, _, _| p.v_start.push(Complex64::ONE),
                ProblemError::LengthMismatch {
                    field: "v_start",
                    expected: 2,
                    found: 3,
                },
            ),
            (
                "no reference bus",
                |p, _, _, _| p.bus_types = vec![BusType::Pv, BusType::Pq],
                ProblemError::NoReferenceBus,
            ),
            (
                "zero start voltage",
                |p, _, _, _| p.v_start[1] = Complex64::ZERO,
                ProblemError::InvalidStartVoltage { bus: 1 },
            ),
            (
                "NaN start voltage",
                |p, nan, _, _| p.v_start[0] = nan,
                ProblemError::InvalidStartVoltage { bus: 0 },
            ),
            (
                "infinite start voltage",
                |p, _, inf, _| p.v_start[1] = inf,
                ProblemError::InvalidStartVoltage { bus: 1 },
            ),
            (
                "NaN active injection",
                |p, nan, _, _| p.s_sched[1] = nan,
                ProblemError::NonFiniteValue { field: "s_sched" },
            ),
            (
                "infinite reactive injection",
                |p, _, inf, _| p.s_sched[0] = inf,
                ProblemError::NonFiniteValue { field: "s_sched" },
            ),
            (
                "NaN admittance",
                |p, nan, _, _| p.ybus.values_mut()[0] = nan,
                ProblemError::NonFiniteValue { field: "ybus" },
            ),
            (
                "infinite admittance",
                |p, _, inf, _| p.ybus.values_mut()[3] = inf,
                ProblemError::NonFiniteValue { field: "ybus" },
            ),
            (
                "a start voltage so small that its square underflows",
                |p, _, _, _| p.v_start[1] = Complex64::new(1e-200, 0.0),
                ProblemError::InvalidStartVoltage { bus: 1 },
            ),
        ];
        for (what, break_it, expected) in cases {
            let mut problem = two_bus();
            break_it(&mut problem, nan, inf, y);
            assert_eq!(problem.validate(), Err(expected), "{what}");
        }
        assert_eq!(
            PfProblem::first_invalid_voltage(&[Complex64::ONE, nan, Complex64::ZERO]),
            Some(1)
        );
        assert_eq!(PfProblem::first_invalid_voltage(&[Complex64::ONE; 3]), None);
    }
}
