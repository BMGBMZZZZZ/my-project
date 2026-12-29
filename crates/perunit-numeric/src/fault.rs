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
    /// The impedance of the fault itself at every row, per unit, at the
    /// frequency of the network. Method C sees its reactance scaled by
    /// `frequency_ratio`, like every other.
    pub fault_impedance: Vec<Complex64>,
    /// Sources of current.
    pub current_sources: Vec<CurrentSource>,
}

impl FaultProblem {
    /// Number of rows.
    pub fn n_bus(&self) -> usize {
        self.voltage_factor.len()
    }
}

/// Which conductors a fault joins.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum FaultKind {
    /// All three lines.
    ThreePhase,
    /// One line to earth; the faulted phase is the first.
    LineToEarth,
    /// Two lines; the faulted phases are the second and the third.
    LineToLine,
    /// Two lines and earth; the faulted phases are the second and the third.
    LineToLineToEarth,
}

/// The numeric form of an unbalanced short-circuit calculation by
/// symmetrical components (IEC 60909-0:2016; ADR-0005, amendment 4).
///
/// Three passive networks. The positive-sequence one is that of a
/// three-phase fault, with its current sources: they feed the positive
/// sequence and are open in the two others (amendment 5). No matrix holds
/// the phase shift of a vector group.
#[derive(Clone, Debug, PartialEq)]
pub struct SequenceFaultProblem {
    /// The positive-sequence network, with the voltage factor and the
    /// fault impedance of every row.
    pub positive: FaultProblem,
    /// The admittance matrix of the negative sequence, per-unit, `n x n`.
    pub y2: CscMatrix<Complex64>,
    /// The admittance matrix of the zero sequence, per-unit, `m x m`: of
    /// the rows from which zero-sequence current has a way back.
    pub y0: CscMatrix<Complex64>,
    /// For every row its row in `y0`. `None` where zero-sequence current
    /// has no way back: the zero-sequence impedance there is infinite.
    pub zero_row: Vec<Option<usize>>,
}

impl SequenceFaultProblem {
    /// Number of rows.
    pub fn n_bus(&self) -> usize {
        self.positive.n_bus()
    }
}

/// `R/X` of an impedance of resistances and inductances, from which the
/// factor of the peak current follows; infinite for a pure resistance.
///
/// NaN where either part is negative by more than rounding leaves: behind a
/// series capacitor that outweighs the inductances, or a negative
/// resistance of a network equivalent, the current has no decaying
/// component such as that factor describes.
pub fn r_over_x(z: Complex64) -> f64 {
    let rounding = -1e-9 * z.norm();
    if z.re >= rounding && z.im >= rounding {
        z.re.max(0.0) / z.im.max(0.0)
    } else {
        f64::NAN
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_ratio_of_an_impedance_that_is_none_of_resistances_and_inductances_is_nan() {
        let ratio = |re, im| r_over_x(Complex64::new(re, im));
        assert_eq!(
            (ratio(1.0, 4.0), ratio(0.0, 2.0), ratio(3.0, 0.0)),
            (0.25, 0.0, f64::INFINITY)
        );
        // what is left of nothing after a factorization is nothing
        assert_eq!(
            (ratio(-1e-15, 1.0), ratio(1.0, -1e-15)),
            (0.0, f64::INFINITY)
        );
        for (re, im) in [(-0.1, 1.0), (0.1, -1.0), (0.0, 0.0), (f64::NAN, 1.0)] {
            assert!(ratio(re, im).is_nan(), "{re} {im}");
        }
    }
}
