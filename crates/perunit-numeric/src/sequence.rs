use crate::{Complex64, CscMatrix};

/// The kind of an unbalanced or balanced fault at one row.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FaultType {
    /// All three phases.
    ThreePhase,
    /// Two phases, without earth.
    LineToLine,
    /// Two phases and earth.
    LineToLineToEarth,
    /// One phase and earth.
    LineToEarth,
}

/// A fault: where, of which kind, and through which impedance in every
/// phase that it involves (per unit). The impedance is in series with each
/// faulted phase, so that a line-to-line fault sees it twice; the point
/// where the faulted phases meet is earthed directly in a fault to earth.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct SequenceFault {
    /// The row of the fault.
    pub row: usize,
    /// The kind of fault.
    pub kind: FaultType,
    /// The impedance in every faulted phase, per unit.
    pub impedance: Complex64,
}

/// The numeric form of a study of faults in sequence components: the network
/// as it behaves, with every source behind its internal voltage, rather than
/// by an equivalent source at the fault.
///
/// The three networks are decoupled except at the fault. Every linear part
/// is in the matrices: the impedances of the sources with an internal
/// voltage, the internal impedance of every grid-forming converter and the
/// negative-sequence admittance of every converter that has one, loads if
/// they are modelled. What makes a converter nonlinear (its current limit,
/// a current that follows the voltage) is described by [`Converter`] and
/// enters the solution as currents fed in at its row. Zero-sequence
/// currents of converters are none.
#[derive(Clone, Debug, PartialEq)]
pub struct SequenceProblem {
    /// System base power in MVA.
    pub base_mva: f64,
    /// Admittance matrices of the zero, positive and negative sequence, per
    /// unit, `n x n`.
    pub ybus: [CscMatrix<Complex64>; 3],
    /// For every sequence and row, whether the row's part of that network
    /// has a path to the reference: earth in the zero sequence, an
    /// impedance to the neutral (a source's, a load's) in the others. No
    /// entry of a matrix couples a row that has one with a row that has not.
    /// In the zero sequence a part without such a path is joined only by
    /// elements across which no voltage appears without current (lines,
    /// switches): it takes one voltage throughout.
    pub grounded: [Vec<bool>; 3],
    /// The positive-sequence current that the internal voltages feed in at
    /// every row: the sum of `E / Z` over the sources there, the internal
    /// voltage of grid-forming converters included.
    pub injection: Vec<Complex64>,
    /// The converters.
    pub converters: Vec<Converter>,
}

/// A converter: where it is, its current limit and how it behaves.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Converter {
    /// The row it is connected to.
    pub row: usize,
    /// The highest current in a phase, per unit: the magnitudes of the
    /// positive- and the negative-sequence current add up to at most this,
    /// which holds the phase currents below it whatever their angles.
    pub limit: f64,
    /// How its positive-sequence current comes about.
    pub positive: Positive,
    /// How it answers a negative-sequence voltage.
    pub negative: Negative,
}

/// The positive-sequence behaviour of a converter.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Positive {
    /// An internal voltage behind an admittance, both of which are in the
    /// problem: the admittance in the positive-sequence matrix, the current
    /// `admittance * voltage` in [`SequenceProblem::injection`]. Above its
    /// limit the current keeps its angle and is cut to the limit.
    GridForming {
        /// The internal admittance, per unit.
        admittance: Complex64,
        /// The internal voltage, per unit.
        voltage: Complex64,
    },
    /// A current that follows the terminal voltage `V`: the reactive part
    /// `gain (threshold - |V|) rated` below `threshold`, at most the limit,
    /// lagging `V` by 90 degrees; the active part `active * rated`, in phase
    /// with `V` (against it while the converter takes power), as far as the
    /// limit leaves room for it. Where `|V|` is too small to give an angle
    /// the current keeps the angle it had, `angle` to begin with.
    GridFollowing {
        /// The rated current, per unit.
        rated: f64,
        /// The active current before the fault, in units of the rated one;
        /// negative while the converter takes power.
        active: f64,
        /// The reactive current per unit of voltage below the threshold, in
        /// units of the rated current.
        gain: f64,
        /// The voltage below which reactive current is fed in, per unit.
        threshold: f64,
        /// The angle of the voltage before the fault, in radians.
        angle: f64,
    },
    /// A current that does not depend on the voltage, per unit.
    Current {
        /// The current.
        current: Complex64,
    },
}

/// The negative-sequence behaviour of a converter.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Negative {
    /// No negative-sequence current.
    Suppressed,
    /// An admittance, which is in the negative-sequence matrix; its current
    /// is cut to `share * limit`, keeping its angle, and the positive
    /// sequence keeps what it leaves of the limit.
    Admittance {
        /// The admittance, per unit.
        admittance: Complex64,
        /// The part of the limit the negative-sequence current may take,
        /// between 0 and 1.
        share: f64,
    },
}

impl SequenceProblem {
    /// Number of rows.
    pub fn n_bus(&self) -> usize {
        self.injection.len()
    }
}
