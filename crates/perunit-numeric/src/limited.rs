use crate::{Complex64, CscMatrix, FaultKind};

/// The admittance matrix of the negative or the zero sequence: of the rows
/// from which its current has a way back to earth. Where a row has none the
/// impedance seen from it is infinite, and it is not in the matrix, which is
/// not made regular with small numbers.
///
/// But a current can circulate that does not return any, around a line and an
/// impedance element whose two directions differ. The rows of such a part of
/// the network are in the matrix, which is singular there: voltages in one
/// proportion go without a current from outside, and drive the one around. How
/// large they are is for the fault to say.
#[derive(Clone, Debug, PartialEq)]
pub struct SequenceMatrix {
    /// The matrix, per unit, `m x m`.
    pub y: CscMatrix<Complex64>,
    /// For every row of the problem its row in the matrix, if it has one.
    pub row: Vec<Option<usize>>,
    /// What goes to earth from every row of the matrix, per unit: its entries
    /// added up. The matrix holds that to 1e-16 of its diagonal entry, which
    /// can be more than all of it: beside a connection of next to no
    /// impedance, where a neutral is isolated or has a coil.
    pub to_earth: Vec<Complex64>,
    /// By how much each of these may be off, per unit. A transformer off its
    /// nominal ratio has something to earth at both ends that is no loss: with
    /// the voltages in its ratio it is made up for by the other end, and that
    /// is so to 1e-16 of its admittance only.
    pub unsure: Vec<f64>,
    /// For every row of the matrix whether nothing returns a current from it,
    /// and it is there for what circulates in its part of the network.
    pub none_returns: Vec<bool>,
}

impl SequenceMatrix {
    /// Whether it is one for a problem of `n` rows: square, and every row of
    /// it that of one row of the problem.
    pub fn fits(&self, n: usize) -> bool {
        let m = self.y.nrows();
        let mut taken = vec![false; m];
        let once = |&row: &usize| row < m && !std::mem::replace(&mut taken[row], true);
        self.y.ncols() == m
            && self.row.len() == n
            && self.row.iter().flatten().all(once)
            && !taken.contains(&false)
            && [self.to_earth.len(), self.unsure.len()] == [m; 2]
            && self.none_returns.len() == m
    }

    /// Whether every number in it is finite.
    pub fn is_finite(&self) -> bool {
        let mut known = self.y.values().iter().chain(&self.to_earth);
        known.all(|y| y.re.is_finite() && y.im.is_finite())
            && self.unsure.iter().all(|unsure| unsure.is_finite())
    }
}

/// The voltage the angle of a source's current refers to.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum AngleReference {
    /// That at its row before the fault.
    Before,
    /// That at its row during the fault; where the fault leaves none, that
    /// before it.
    During,
}

/// What a source of limited current does when the voltage at its row
/// changes.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum SourceLaw {
    /// It holds the voltage it had before the fault behind an impedance: a
    /// grid-forming converter. Where the current would exceed the limit it
    /// is made smaller at the same angle, the positive and the negative
    /// sequence by one factor.
    VoltageBehindImpedance {
        /// The admittance of the positive sequence, per unit. Its
        /// reactance has to be positive: a voltage held at the row itself
        /// could not be given up when the limit is reached.
        y1: Complex64,
        /// The admittance shown to the negative sequence, per unit; zero
        /// for a control that lets no negative-sequence current flow.
        y2: Complex64,
    },
    /// It feeds in a positive-sequence current that follows the magnitude
    /// of the positive-sequence voltage at its row, and shows an admittance
    /// to the negative sequence: a grid-following converter. The reactive
    /// current asked for is at most the limit; where it and the
    /// negative-sequence current together exceed it in a line, both are
    /// made smaller by one factor; the active current gets what they leave.
    VoltageSupport {
        /// The reactive current it feeds in at any voltage, per unit;
        /// positive raises the voltage.
        reactive_current: f64,
        /// The reactive current it adds per unit of voltage below
        /// `support_below`, per unit.
        gain: f64,
        /// The voltage below which it adds reactive current, per unit.
        support_below: f64,
        /// The active power it feeds in as far as the limit allows, per
        /// unit; negative where it takes power. At voltages below 0.01 the
        /// active current is that at 0.01.
        active_power: f64,
        /// The voltage that active and reactive refer to.
        angle: AngleReference,
        /// The admittance shown to the negative sequence, per unit; zero
        /// for a control that lets no negative-sequence current flow.
        y2: Complex64,
    },
}

/// A source whose current is limited, whatever the network asks of it: a
/// converter.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LimitedSource {
    /// The row it is connected to.
    pub row: usize,
    /// The positive-sequence current it feeds in before the fault, per unit.
    pub before: Complex64,
    /// The largest current of a line that it can carry, per unit.
    pub limit: f64,
    /// The positive-sequence voltage at its row, per unit, below which it
    /// feeds in nothing any more; zero for never. All that are below it in
    /// the same state stop at the same instant, and none that has stopped
    /// starts again during the fault. One that follows the angle of the
    /// voltage during the fault stops as well if there is no state in which
    /// it runs and its voltage without it is below this one
    /// ([`SourceState::out_of_step`]).
    pub blocks_below: f64,
    /// What it does within these limits.
    pub law: SourceLaw,
}

/// The numeric form of a fault in a network at a given operating point,
/// with sources whose current is limited (ADR-0005, amendment 6).
///
/// By superposition: what is linear in the network (branches, loads, and
/// machines as the impedance behind which they hold their voltage) changes
/// its currents from those before the fault in proportion to the change of
/// the voltages, so that only admittances are needed of it. The limited
/// sources are not linear, and are not in the matrices.
#[derive(Clone, Debug, PartialEq)]
pub struct LimitedFaultProblem {
    /// System base power in MVA.
    pub base_mva: f64,
    /// The admittance matrix of the positive sequence, per unit, `n x n`.
    pub y1: CscMatrix<Complex64>,
    /// The admittance matrix of the negative sequence. A row is in it if
    /// its current has a way back, the limited sources that have an
    /// admittance there included.
    pub negative: SequenceMatrix,
    /// The admittance matrix of the zero sequence.
    pub zero: SequenceMatrix,
    /// The positive-sequence voltage of every row before the fault, per unit.
    pub before: Vec<Complex64>,
    /// For every row the angle in radians by which its positive-sequence
    /// quantities are turned against the ones of the matrices, and those of
    /// the negative sequence the other way: the vector groups, where the
    /// matrices do not hold them. All zero where they do. Only differences
    /// between rows of one part of the network have a meaning.
    pub shift: Vec<f64>,
    /// The impedance of the fault itself in each faulted line at every row,
    /// per unit.
    pub fault_impedance: Vec<Complex64>,
    /// The sources of limited current.
    pub sources: Vec<LimitedSource>,
    /// For every row whether something else holds the voltage in its part of
    /// the network, which is in the matrices: a machine or a grid. Where
    /// nothing does, no voltage is left when the sources have stopped.
    pub held: Vec<bool>,
}

impl LimitedFaultProblem {
    /// Number of rows.
    pub fn n_bus(&self) -> usize {
        self.before.len()
    }
}

/// What a source does during a fault.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SourceState {
    /// The positive- and the negative-sequence current it feeds in, per unit.
    pub i: [Complex64; 2],
    /// The positive- and the negative-sequence voltage at its row, per unit.
    pub v: [Complex64; 2],
    /// Its largest line current, per unit.
    pub largest: f64,
    /// Whether the limit holds its current down.
    pub limited: bool,
    /// Whether it has stopped feeding in because its voltage is too low.
    pub blocked: bool,
    /// Whether it has stopped, its voltage without it being too low, since
    /// no state was found in which it runs: the network does not take its
    /// current at any angle of the voltage, and a source that looks for one
    /// passes through all of them.
    pub out_of_step: bool,
}

/// A fault at one row.
#[derive(Debug, Clone, PartialEq)]
pub struct LimitedFault {
    /// The row of the fault.
    pub row: usize,
    /// What it joins.
    pub kind: FaultKind,
    /// The currents into the fault in the zero, the positive and the
    /// negative sequence, per unit.
    pub i: [Complex64; 3],
    /// The same in other states that the network can be in during the
    /// fault, as far as they were found. The one that everything else here
    /// belongs to is the one whose voltages at the sources are nearest to
    /// those before the fault, by the sum of the squares of the differences
    /// of their magnitudes. If in the linear network no source that holds a
    /// voltage is at its limit and every other one feeds in what it did
    /// before the fault, it is that network, and no others are looked for.
    /// What stops in another state has stopped in these currents.
    pub others: Vec<[Complex64; 3]>,
    /// The same where of sources that stop at the same instant one stops
    /// later than the rest, and then has no reason to any more: its voltage
    /// has recovered without them. One entry for every source of which that
    /// is so, as far as it was found.
    pub if_one_stays: Vec<[Complex64; 3]>,
    /// The voltages during the fault at every row, in the zero, the
    /// positive and the negative sequence, per unit. Where the current of a
    /// sequence has no way back it is not the network that determines its
    /// voltage but the fault alone, by what it joins, and the entry is zero
    /// without meaning it, unless the matrix has the row for what circulates
    /// there ([`SequenceMatrix`]).
    pub v: [Vec<Complex64>; 3],
    /// Every source, in the order of the problem.
    pub sources: Vec<SourceState>,
    /// Whether a solution was found. If not, the other fields hold the
    /// last iterate and are of no use but to look for the reason.
    pub converged: bool,
    /// Newton iterations used, those of all attempts.
    pub iterations: usize,
    /// The largest mismatch of a voltage at a source, per unit.
    pub mismatch: f64,
}
