use crate::{Complex64, CscMatrix};

/// A source that feeds a fault with a given current whatever the voltage: a
/// full-size converter, as IEC 60909-0:2016 models it.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct CurrentSource {
    /// The row it is connected to.
    pub row: usize,
    /// Its current, per unit.
    pub magnitude: f64,
    /// The angle of its current in radians, or `None` for the angle that
    /// the network's impedance at its row gives it (the negative of the
    /// angle of that impedance).
    pub angle: Option<f64>,
}

/// The numeric form of a three-phase short-circuit calculation by the
/// equivalent voltage source at the fault location (IEC 60909-0:2016).
///
/// The network is passive: every source that has an impedance is inside the
/// admittance matrix, behind that impedance. A fault at a row is driven by
/// the voltage `voltage_factor[row]` (the factor `c`, in per unit of the
/// nominal voltage) at that row. The solve layer does not know what the rows
/// and the admittances stand for.
#[derive(Clone, Debug, PartialEq)]
pub struct FaultProblem {
    /// System base power in MVA.
    pub base_mva: f64,
    /// Admittance matrix, per-unit, `n x n`.
    pub ybus: CscMatrix<Complex64>,
    /// The admittance matrix of the same network at the equivalent frequency
    /// `fc` of method C for the peak current (IEC 60909-0, 8.1.2), every
    /// reactance scaled by `frequency_ratio`.
    pub ybus_equivalent_frequency: CscMatrix<Complex64>,
    /// `fc / f`: 0.4 at 50 and at 60 Hz.
    pub frequency_ratio: f64,
    /// The voltage factor `c` of every row.
    pub voltage_factor: Vec<f64>,
    /// The impedance of the fault itself at every row, per unit.
    pub fault_impedance: Vec<Complex64>,
    /// Sources of current.
    pub current_sources: Vec<CurrentSource>,
    /// The zero-sequence network, for faults to earth; `None` for faults
    /// that do not involve earth.
    pub zero_sequence: Option<ZeroSequence>,
}

/// The zero-sequence network of a fault problem.
///
/// Parts of it may have no path to earth (behind a transformer whose
/// windings on that side are not earthed, in a network whose star points
/// are isolated): the matrix is singular there, and a fault to earth in
/// such a part draws no current from the equivalent voltage source. The
/// compile layer, which knows what is a path to earth, says which rows are
/// in such a part; the matrix restricted to the other rows is regular.
#[derive(Clone, Debug, PartialEq)]
pub struct ZeroSequence {
    /// Admittance matrix, per unit, `n x n`. No entry couples a row that is
    /// earthed with one that is not.
    pub ybus: CscMatrix<Complex64>,
    /// For every row, whether its part of the zero-sequence network has a
    /// path to earth.
    pub earthed: Vec<bool>,
}

impl FaultProblem {
    /// Number of rows.
    pub fn n_bus(&self) -> usize {
        self.voltage_factor.len()
    }
}
