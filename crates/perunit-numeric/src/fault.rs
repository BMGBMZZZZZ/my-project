use crate::{Complex64, CscMatrix, SequenceMatrix};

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
    /// The network at the other frequencies at which it is wanted what a
    /// fault sees; none if it is not.
    pub other_frequencies: Vec<OtherFrequency>,
    /// The voltage factor `c` of every row.
    pub voltage_factor: Vec<f64>,
    /// The impedance of the fault itself at every row, per unit, at the
    /// frequency of the network. At another one its reactance is scaled like
    /// every other.
    pub fault_impedance: Vec<Complex64>,
    /// Sources of current.
    pub current_sources: Vec<CurrentSource>,
    /// The rows at which it is wanted what a fault does to the voltage.
    pub observed: Vec<usize>,
    /// The rows at which that is wanted at the other frequencies as well.
    pub observed_at_other_frequencies: Vec<usize>,
}

/// A network at another frequency than its own, from which it follows how the
/// d.c. component of a fault decays: an equivalent frequency of method C of
/// IEC 60909-0:2016 (8.1.2), or a complex one, at which the network is its
/// own Laplace transform.
#[derive(Clone, Debug, PartialEq)]
pub struct OtherFrequency {
    /// The frequency as a multiple of that of the network: 0.4 for the peak
    /// current by method C, `s / (j omega)` for a complex frequency `s`.
    pub ratio: Complex64,
    /// The admittance matrix, per unit, `n x n`: every reactance is scaled by
    /// `ratio`, and a source may have another resistance than in
    /// [`FaultProblem::ybus`].
    pub ybus: CscMatrix<Complex64>,
}

/// What a fault sees at another frequency than that of the network.
#[derive(Clone, Debug, PartialEq)]
pub struct AtOtherFrequency {
    /// The impedance the driving voltage sees there: that of the network at
    /// the row plus that of the fault itself, per unit.
    pub impedance: Complex64,
    /// The entries of the column of the impedance matrix for the row of the
    /// fault at the [rows observed
    /// there](FaultProblem::observed_at_other_frequencies), per unit.
    pub transfer: Vec<Complex64>,
}

impl FaultProblem {
    /// Number of rows.
    pub fn n_bus(&self) -> usize {
        self.voltage_factor.len()
    }
}

/// A three-phase fault at one row.
#[derive(Debug, Clone, PartialEq)]
pub struct FaultCurrent {
    /// The row of the fault.
    pub row: usize,
    /// The impedance the driving voltage sees: that of the network at the
    /// row plus that of the fault itself, per unit.
    pub impedance: Complex64,
    /// The initial symmetrical short-circuit current that the equivalent
    /// voltage source drives, per unit.
    pub from_voltage_source: Complex64,
    /// What the current sources add to the current at the fault, per unit,
    /// as phasors: with the angles they were given or took.
    pub from_current_sources: Complex64,
    /// What they add if the share of every source counts by its magnitude,
    /// per unit: `sum |Z_kj| I_j / |Z_kk|`, the sum of IEC 60909-0, in which
    /// the impedances are absolute values. Never less than the phasors.
    pub from_current_sources_by_magnitude: f64,
    /// What the fault sees at each of the problem's
    /// [`other_frequencies`](FaultProblem::other_frequencies).
    pub at_other_frequencies: Vec<AtOtherFrequency>,
    /// The entries of the column of the impedance matrix for the row of the
    /// fault at the [`observed`](FaultProblem::observed) rows, per unit: the
    /// voltage that a current of 1 p.u. fed in at the fault raises there. A
    /// current `I` drawn by the fault changes the voltages by this times `-I`.
    pub transfer: Vec<Complex64>,
}

/// What the current sources do to the network on their own, before any
/// fault, per unit.
#[derive(Debug, Clone, PartialEq)]
pub struct SourceVoltages {
    /// The current of every source, in the order of
    /// [`current_sources`](FaultProblem::current_sources), with the angle it
    /// was given or took.
    pub currents: Vec<Complex64>,
    /// The voltage those currents raise, one entry per row.
    pub voltages: Vec<Complex64>,
    /// The sum of the magnitudes of what each source raises by itself,
    /// `sum |Z_kj| I_j`, one entry per row: at least the magnitude of the
    /// voltage above.
    pub magnitudes: Vec<f64>,
}

/// The faults of a [`FaultProblem`], and what its current sources do to the
/// network.
#[derive(Debug, Clone, PartialEq)]
pub struct FaultStudy {
    /// One entry per row asked for, in that order.
    pub faults: Vec<FaultCurrent>,
    /// What its current sources do to the network.
    pub sources: SourceVoltages,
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

impl FaultKind {
    /// The initial short-circuit current of a fault of this kind from the
    /// currents of its three lines: that of the faulted line, of two faulted
    /// lines the larger.
    pub fn largest(self, [a, b, c]: [f64; 3]) -> f64 {
        match self {
            FaultKind::ThreePhase | FaultKind::LineToEarth => a,
            FaultKind::LineToLine | FaultKind::LineToLineToEarth => b.max(c),
        }
    }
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
    /// The admittance matrix of the zero sequence. From a row that is not in
    /// it zero-sequence current has no way back: the zero-sequence impedance
    /// there is infinite.
    pub zero: SequenceMatrix,
}

impl SequenceFaultProblem {
    /// Number of rows.
    pub fn n_bus(&self) -> usize {
        self.positive.n_bus()
    }
}

/// One unbalanced fault, in symmetrical components of the first phase.
///
/// Every sequence network is seen through the impedance of the fault
/// itself as well: `Z1 + Zf`, `Z2 + Zf`, `Z0 + Zf`. That is a fault
/// impedance in each faulted line, and what the three-phase calculation
/// does with it.
#[derive(Debug, Clone, PartialEq)]
pub struct UnbalancedFault {
    /// The row of the fault.
    pub row: usize,
    /// What it joins.
    pub kind: FaultKind,
    /// The positive- and the negative-sequence impedance at the row, each
    /// with that of the fault, per unit.
    pub z: [Complex64; 2],
    /// The zero-sequence impedance at the row with that of the fault, per
    /// unit; `None` if zero-sequence current has no way back from the row, or
    /// the fault does not reach earth. If it has none and the matrix has the
    /// row nevertheless ([`SequenceMatrix::none_returns`]) it is a number that
    /// stands for infinity, 1e20.
    pub z0: Option<Complex64>,
    /// The currents into the fault in the zero, the positive and the
    /// negative sequence that the equivalent voltage source drives, per
    /// unit. What the current sources add is in proportion: see
    /// [`UnbalancedStudy`].
    pub i: [Complex64; 3],
    /// What a three-phase fault at the same row sees at the other
    /// frequencies ([`FaultCurrent::at_other_frequencies`]).
    pub at_other_frequencies: Vec<AtOtherFrequency>,
    /// For the zero, the positive and the negative sequence the entries of
    /// the column of the impedance matrix for the row of the fault at the
    /// observed rows, per unit. The sequence current `I` into the fault
    /// changes the sequence voltages by this times `-I`. Where zero-sequence
    /// current has no way back the entry is zero.
    pub transfer: [Vec<Complex64>; 3],
}

/// Phase quantities from their zero, positive and negative sequence
/// components of the first phase.
pub fn phases([zero, positive, negative]: [Complex64; 3]) -> [Complex64; 3] {
    let a = Complex64::from_polar(1.0, 2.0 * std::f64::consts::FRAC_PI_3);
    let a2 = a.conj();
    [
        zero + positive + negative,
        zero + a2 * positive + a * negative,
        zero + a * positive + a2 * negative,
    ]
}

impl UnbalancedFault {
    /// The currents into the fault in the three phases that the equivalent
    /// voltage source drives, per unit of the base current.
    pub fn phase_currents(&self) -> [Complex64; 3] {
        phases(self.i)
    }

    /// The current into earth, per unit: three times the zero-sequence one.
    pub fn earth_current(&self) -> Complex64 {
        self.i[0] * 3.0
    }

    /// The initial symmetrical short-circuit current of the fault, per
    /// unit: that of the faulted line, and for two faulted lines the larger.
    pub fn initial_current(&self) -> f64 {
        self.kind
            .largest(self.phase_currents().map(|current| current.norm()))
    }
}

/// The unbalanced faults of a problem, and what its current sources do to
/// the positive-sequence network.
///
/// A current source feeds the positive sequence and is open in the two
/// others. The voltage it raises at the row of a fault adds to the one that
/// drives the fault, `c`, and every sequence current of the fault grows in
/// proportion: by `1 + voltages[row] / c` as phasors, and by
/// `1 + magnitudes[row] / c` where the shares of the sources count by their
/// magnitude, as IEC 60909-0 adds them.
#[derive(Debug, Clone, PartialEq)]
pub struct UnbalancedStudy {
    /// One entry per row asked for, in that order.
    pub faults: Vec<UnbalancedFault>,
    /// What the current sources do to the positive-sequence network.
    pub sources: SourceVoltages,
}

/// An impedance of resistance and inductance at `ratio` times the frequency
/// it is given for: its reactance is scaled. A complex `ratio` stands for a
/// complex frequency ([`OtherFrequency::ratio`]).
pub fn at_frequency(z: Complex64, ratio: Complex64) -> Complex64 {
    z.re + Complex64::I * z.im * ratio
}

/// The share of an impedance of a network that rounding may make up.
///
/// On the diagonal of an admittance matrix stands the sum of what is
/// connected to a row, known to about 1e-16 of itself. Beside an impedance
/// of next to nothing what the others add to it is lost in that. Solvers
/// refuse a network in which this comes to more than a thousandth, and a
/// part of an impedance that is no larger may be nothing.
pub const LARGEST_ROUNDING: f64 = 1e-3;

/// `R/X` of an impedance of resistances and inductances, from which the
/// factor of the peak current follows; infinite for a pure resistance.
///
/// NaN where either part is negative by more than rounding may leave
/// ([`LARGEST_ROUNDING`]): behind a series capacitor that outweighs the
/// inductances, or a negative resistance of a network equivalent, the
/// current has no decaying component such as that factor describes.
pub fn r_over_x(z: Complex64) -> f64 {
    let rounding = -LARGEST_ROUNDING * z.norm();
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
    fn an_impedance_at_another_frequency_has_its_reactance_scaled() {
        let z = Complex64::new(0.3, 2.0);
        assert_eq!(at_frequency(z, 0.4.into()), Complex64::new(0.3, 0.8));
        // R + s L at s = (-2 + 3j) omega
        let ratio = Complex64::new(-2.0, 3.0) / Complex64::I;
        assert_eq!(at_frequency(z, ratio), Complex64::new(-3.7, 6.0));
    }

    #[test]
    fn the_ratio_of_an_impedance_that_is_none_of_resistances_and_inductances_is_nan() {
        let ratio = |re, im| r_over_x(Complex64::new(re, im));
        assert_eq!(
            (ratio(1.0, 4.0), ratio(0.0, 2.0), ratio(3.0, 0.0)),
            (0.25, 0.0, f64::INFINITY)
        );
        // what is left of nothing after a factorization is nothing, also
        // beside an impedance that is all but too small
        for nothing in [-1e-15, -1e-6, -9e-4] {
            assert_eq!(
                (ratio(nothing, 1.0), ratio(1.0, nothing)),
                (0.0, f64::INFINITY)
            );
        }
        for (re, im) in [
            (-0.1, 1.0),
            (-2e-3, 1.0),
            (0.1, -1.0),
            (0.0, 0.0),
            (f64::NAN, 1.0),
        ] {
            assert!(ratio(re, im).is_nan(), "{re} {im}");
        }
    }
}
