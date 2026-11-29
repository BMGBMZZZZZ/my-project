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
        if !self.bus_types.contains(&BusType::Ref) {
            return Err(ProblemError::NoReferenceBus);
        }
        if let Some(bus) = self
            .v_start
            .iter()
            .position(|v| !(v.re.is_finite() && v.im.is_finite()) || v.norm_sqr() == 0.0)
        {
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
        }
    }

    #[test]
    fn accepts_a_well_formed_problem() {
        assert_eq!(two_bus().validate(), Ok(()));
    }

    #[test]
    fn reports_what_is_wrong() {
        let mut p = two_bus();
        p.bus_types = vec![BusType::Pq, BusType::Pq];
        assert_eq!(p.validate(), Err(ProblemError::NoReferenceBus));

        let mut p = two_bus();
        p.s_sched.pop();
        assert_eq!(
            p.validate(),
            Err(ProblemError::LengthMismatch {
                field: "s_sched",
                expected: 2,
                found: 1
            })
        );

        let mut p = two_bus();
        p.v_start[1] = Complex64::ZERO;
        assert_eq!(
            p.validate(),
            Err(ProblemError::InvalidStartVoltage { bus: 1 })
        );

        let mut p = two_bus();
        p.s_sched[1].re = f64::NAN;
        assert_eq!(
            p.validate(),
            Err(ProblemError::NonFiniteValue { field: "s_sched" })
        );
    }
}
