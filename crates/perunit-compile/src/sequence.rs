//! The network as three sequence networks, for unbalanced faults
//! (IEC 60909-0:2016; ADR-0005, amendments 4 and 5).
//!
//! * **Positive sequence**: the network of
//!   [`compile_short_circuit`], unchanged, with converters as its current
//!   sources. Vector groups are left out of it, as the standard has it;
//!   [`SequenceNetworks::shift`] says by what angle the positive-sequence
//!   quantities of a row are turned against it, and those of the negative
//!   sequence the other way.
//! * **Negative sequence**: a matrix of its own. Today it is the transposed
//!   one of the positive sequence: the model has no negative-sequence
//!   reactance of machines, and a phase shifter in a loop, whose angle is in
//!   the matrix, turns the phases the other way. Converters are open in it:
//!   what a real one feeds into it is up to its control.
//! * **Zero sequence**: lines with their zero-sequence impedance and
//!   capacitance, transformers by vector group, and what connects the
//!   network to earth: earthed neutrals of transformers, feeders,
//!   generators and earthing transformers (`net.earthing`, ADR-0010).
//!
//! Zero-sequence current needs a way back. A part of the network that is
//! joined to earth by nothing, not even by a capacitance, has no rows in
//! the zero-sequence matrix: its impedance is infinite, and the matrix is
//! not made regular with small numbers. A part that reaches earth through
//! the capacitances of its lines only has rows; a line-to-earth fault there
//! drives the capacitive earth-fault current. Two earthed stars alone are no
//! way to earth: what enters one leaves the other, at the ratio of their
//! turns. Two such transformers in parallel are one if their ratios differ:
//! what enters both does not leave both, and the rest goes through the
//! neutrals.
//!
//! Open in the zero sequence, by assumption: loads, shunts, motors, static
//! generators, ward equivalents, and what a three-winding transformer
//! without a delta lets through its core
//! ([`models::zero_trafo3w`]). Not modelled in it: a zigzag at the
//! low-voltage side or in a three-winding transformer. These and data that
//! are missing are refused by name where the zero sequence of a fault
//! reaches them, and only there: a delta winding keeps the earth faults
//! behind it apart from everything before it.

use std::collections::{HashMap, HashSet};
use std::f64::consts::{PI, TAU};

use perunit_model::{ElementRef, Kind, Network};
use perunit_numeric::{Complex64, CscMatrix, SequenceFaultProblem, SequenceMatrix};

use crate::earthing::{self, Place};
use crate::elements::{Branch, Hanging, finite, transformer_of};
use crate::models::{
    self, Connection, ImpedanceParameters, LineParameters, LineSetting, ZeroTrafo3wParameters,
    ZeroTrafo3wSetting, ZeroTrafoParameters, ZeroTrafoSetting, ZeroWinding,
};
use crate::scalar::Cx;
use crate::short_circuit::{Fault, ShortCircuit, ShortCircuitOptions, compile_short_circuit};
use crate::topology::UnionFind;
use crate::{CompileError, Provenance};

/// How zero-sequence current gets from a row back to the sources.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum ZeroPath {
    /// Not at all: the row is not in the zero-sequence matrix.
    Open,
    /// Through capacitances only, of lines or of impedance elements: an
    /// isolated neutral.
    Capacitive,
    /// Through an earthed neutral, a feeder or an earthing transformer, or
    /// through what an impedance element has to earth besides capacitances.
    Earthed,
}

/// A connection from a row to earth in the zero sequence.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct EarthShunt {
    /// The transformer, feeder or generator, or the row of `net.earthing`.
    pub element: ElementRef,
    /// Of a two-winding transformer the winding: 0 for high, 1 for low
    /// voltage; 0 for all else.
    pub side: usize,
    /// The row of the problem it is at.
    pub row: usize,
    /// Its admittance, per unit.
    pub y: Complex64,
}

/// A network compiled for unbalanced faults.
#[derive(Debug, Clone)]
pub struct SequenceNetworks {
    /// The positive-sequence network: that of a three-phase fault.
    pub positive: ShortCircuit,
    /// The admittance matrix of the negative sequence, with the rows of the
    /// positive one.
    pub y2: CscMatrix<Complex64>,
    /// The admittance matrix of the zero sequence. It has the rows from which
    /// its current has a way back, and those of [`zero_loops`](Self::zero_loops).
    pub zero: SequenceMatrix,
    /// For every row of the problem, how zero-sequence current returns.
    pub zero_path: Vec<ZeroPath>,
    /// For every row of the problem the row that stands for the part of the
    /// zero-sequence network it is in. A fault drives a current and displaces
    /// a neutral in its own part and in no other.
    pub zero_part: Vec<usize>,
    /// For every row its zero-sequence voltage as a multiple of that of the
    /// row that stands for its part, where nothing joins the part to earth
    /// ([`ZeroPath::Open`]) and no zero-sequence current flows in it.
    pub zero_ratio: Vec<Complex64>,
    /// For every row whether one flows in its part all the same, though
    /// nothing joins that to earth: around a line and an impedance element
    /// that makes something else of a voltage and nothing of a current. A
    /// fault draws none, and the voltages are those of the matrix.
    pub zero_loops: Vec<bool>,
    /// For every row the angle in radians by which the vector groups turn
    /// its positive-sequence voltages and currents, against the first row
    /// of the part of the network it is in. The negative sequence is turned
    /// by the opposite angle, the zero sequence not at all.
    pub shift: Vec<f64>,
    /// The branches of the zero sequence between rows of the problem: lines,
    /// impedances, switches with an impedance, transformers with both
    /// neutrals earthed, and the earthed stars of three-winding
    /// transformers.
    pub zero_branches: Vec<Branch>,
    /// For every branch of the positive sequence its position in
    /// `zero_branches`, if it is there.
    pub zero_of: Vec<Option<usize>>,
    /// What connects rows to earth, besides what branches have to earth. A
    /// transformer without a branch in the positive sequence can be in it:
    /// one with a bus out of service.
    pub earth: Vec<EarthShunt>,
    /// Three-winding transformers with an earthed neutral and without a
    /// delta that the faults reach: what their core lets through in the zero
    /// sequence is left out.
    pub without_core: Vec<ElementRef>,
    /// Two-winding transformers whose row stands for several in parallel and
    /// has an impedance at their neutrals that zero-sequence current of the
    /// faults flows through: it is one for all of them.
    pub shared_neutral: Vec<ElementRef>,
    /// The rows of `net.earthing` that the faults reach and that hold nothing
    /// but what lies between the neutral of a generator and earth: the
    /// zero-sequence impedance of the machine is given as zero.
    pub neutral_only: Vec<ElementRef>,
}

impl SequenceNetworks {
    /// The numeric problem for the solve layer. The current sources are
    /// those of the positive sequence; in the two others a converter is
    /// open.
    pub fn problem(&self) -> SequenceFaultProblem {
        SequenceFaultProblem {
            positive: self.positive.problem.clone(),
            y2: self.y2.clone(),
            zero: self.zero.clone(),
        }
    }
}

/// One winding of a transformer as a vector group names it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Winding {
    /// `y`, `d` or `z`.
    letter: char,
    /// Whether an `n` says that its neutral is earthed.
    neutral: bool,
    /// The clock number behind it, if there is one.
    clock: Option<u32>,
}

impl Winding {
    fn connection(self) -> Connection {
        match (self.letter, self.neutral) {
            ('d', _) => Connection::Delta,
            ('y', true) => Connection::StarEarthed,
            ('z', true) => Connection::ZigzagEarthed,
            _ => Connection::Isolated,
        }
    }
}

/// The windings a vector group names, high voltage first, letters in either
/// case. A number behind the first winding is accepted only as the clock
/// number 0 of one with an `n`: `Y0` is an earthed star in the older Chinese
/// and German notation, and must not be read as an isolated one.
fn read_group(vector_group: &str) -> Option<Vec<Winding>> {
    let group = vector_group.trim().to_ascii_lowercase();
    let mut characters = group.chars().peekable();
    let mut windings: Vec<Winding> = Vec::new();
    while let Some(letter) = characters.next() {
        if !matches!(letter, 'y' | 'd' | 'z') {
            return None;
        }
        let neutral = letter != 'd' && characters.next_if_eq(&'n').is_some();
        let mut clock: Option<u32> = None;
        while let Some(digit) = characters.peek().and_then(|c| c.to_digit(10)) {
            characters.next();
            clock = Some(clock.unwrap_or(0).saturating_mul(10).saturating_add(digit));
        }
        if windings.is_empty() && clock.is_some_and(|clock| clock != 0 || !neutral) {
            return None;
        }
        windings.push(Winding {
            letter,
            neutral,
            clock,
        });
    }
    Some(windings)
}

/// The two windings of a vector group such as `Dyn11`.
fn two_windings(vector_group: &str) -> Option<[Winding; 2]> {
    let windings: [Winding; 2] = read_group(vector_group)?.try_into().ok()?;
    windings[0].clock.is_none().then_some(windings)
}

/// The connections of the three windings of a vector group such as `YNynd`,
/// high voltage first.
fn three_windings(vector_group: &str) -> Option<[Connection; 3]> {
    let windings: [Winding; 3] = read_group(vector_group)?.try_into().ok()?;
    Some(windings.map(Winding::connection))
}

/// Of the rows `sides` of the three windings those at an earthed neutral:
/// zero-sequence current enters and leaves there only.
fn earthed_sides(windings: [Connection; 3], sides: [Option<usize>; 3]) -> Vec<usize> {
    let earthed = |winding| matches!(winding, Connection::StarEarthed | Connection::ZigzagEarthed);
    (0..3)
        .filter(|&k| earthed(windings[k]))
        .filter_map(|k| sides[k])
        .collect()
}

/// The connection of the two windings from a vector group such as `"Dyn"`,
/// `"YNd5"` or `"ZNyn"`: letters for the high-voltage side, then for the
/// low-voltage side, in either case, an `n` for a neutral that is earthed;
/// a clock number at the end is not read.
pub fn windings(vector_group: &str) -> Option<(Connection, Connection)> {
    let [hv, lv] = two_windings(vector_group)?;
    Some((hv.connection(), lv.connection()))
}

/// Checks a phase shift of a transformer against its vector group: against
/// the clock number if the group has one, and against the connections. A
/// star has the voltage to neutral of a limb where a delta has that between
/// two lines, and the two halves of a zigzag, on two limbs, make it stand
/// like a delta: exactly one star among the two windings turns by an odd
/// multiple of 30 degrees, any other pair by an even one.
fn check_shift(
    element: ElementRef,
    column: &'static str,
    [hv, other]: [Winding; 2],
    shift_degree: f64,
) -> Result<(), CompileError> {
    let bad = |problem: &'static str| {
        Err(CompileError::BadValue {
            element,
            column,
            problem,
        })
    };
    let hours = shift_degree / 30.0;
    if (hours - hours.round()).abs() > 1e-9 {
        return bad("has to be a multiple of 30 degrees for an unbalanced fault");
    }
    let hours = (hours.round() as i64).rem_euclid(12) as u32;
    if other.clock.is_some_and(|clock| clock % 12 != hours) {
        return bad(
            "contradicts the clock number of vector_group, which stands for 30 degrees an hour: 330, or -30, for 11",
        );
    }
    let odd = (hv.letter == 'y') != (other.letter == 'y');
    if odd != (hours % 2 == 1) {
        return bad(
            "does not fit vector_group: a star against a delta or a zigzag turns by an odd multiple of 30 degrees, any other pair by an even one",
        );
    }
    Ok(())
}

/// Whether two stars are wound against each other if the voltages of one lag
/// those of the other by `shift_degree`, an even multiple of 30 degrees. Four
/// and eight hours are none with the lines of one star renamed in a circle,
/// which three equal currents do not notice; two, six and ten are those with
/// its coils the other way round.
fn inverted(shift_degree: f64) -> bool {
    ((shift_degree / 60.0).round() as i64).rem_euclid(2) == 1
}

/// Compiles `net` into its three sequence networks.
///
/// # Errors
///
/// Whatever [`compile_short_circuit`] reports; zero-sequence data that are
/// missing for an element that takes part, named by element and column;
/// what [`earthing::read`] reports; an element that is not
/// modelled in the zero sequence; transformers in parallel whose phase
/// shifts differ.
pub fn compile_sequence(
    net: &Network,
    options: &ShortCircuitOptions,
) -> Result<SequenceNetworks, CompileError> {
    let everywhere = UnbalancedFaults {
        buses: &net.buses.index,
        with_earth: true,
    };
    compile_sequence_for(net, options, everywhere)
}

/// The faults that sequence networks are compiled for. What is missing, not
/// modelled or contradicts itself matters where their currents flow: vector
/// groups in the parts of the network with one of them, data of the zero
/// sequence where their zero-sequence current gets to.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct UnbalancedFaults<'a> {
    /// The faulted buses.
    pub buses: &'a [i64],
    /// Whether they touch earth. A line-to-line fault drives no zero-sequence
    /// current: that network is then left empty, and none of its data are
    /// read.
    pub with_earth: bool,
}

/// As [`compile_sequence`], for certain faults only.
///
/// # Errors
///
/// Those of [`compile_sequence`], but those about vector groups and about the
/// zero sequence only where these faults drive a current.
pub fn compile_sequence_for(
    net: &Network,
    options: &ShortCircuitOptions,
    faults: UnbalancedFaults<'_>,
) -> Result<SequenceNetworks, CompileError> {
    around(net, compile_short_circuit(net, options)?, faults)
}

impl SequenceNetworks {
    /// The networks for those of the `faults` this one was compiled for that
    /// are inside of a power station unit: see
    /// [`ShortCircuit::inside_units`].
    ///
    /// # Errors
    ///
    /// Those of [`compile_sequence_for`] about the zero sequence.
    pub fn inside_units(
        &self,
        net: &Network,
        faults: UnbalancedFaults<'_>,
    ) -> Result<Vec<Self>, CompileError> {
        let networks = self.positive.inside_units(net, faults.buses).into_iter();
        networks.map(|inside| around(net, inside, faults)).collect()
    }
}

/// The sequence networks with this one as that of the positive sequence.
fn around(
    net: &Network,
    positive: ShortCircuit,
    faults: UnbalancedFaults<'_>,
) -> Result<SequenceNetworks, CompileError> {
    let fault = positive.options.fault;
    let base = Base {
        provenance: &positive.provenance,
        branches: &positive.branches,
        trafo3w_parts: &positive.trafo3w_parts,
        vn_kv: &positive.vn_kv,
        feeders: &positive.feeders,
        generators: &positive.generators,
        trafo_factors: &positive.trafo_factors,
        hanging: &positive.hanging,
        maximum: fault.maximum,
        by_the_standard: Some(fault),
    };
    let n = positive.vn_kv.len();
    let mut parts = UnionFind::new(n);
    for branch in &positive.branches {
        parts.union(branch.from, branch.to);
    }
    let part: Vec<usize> = (0..n).map(|row| parts.find(row)).collect();
    let affected = affected(&part, base.provenance, faults.buses);
    check_vector_groups(net, &base, &affected)?;
    let zero = zero_network(net, &base, faults)?;
    let AnglesOfVectorGroups {
        mut shift,
        contradictions,
    } = angles_of_vector_groups(&positive);
    let here = (contradictions.into_iter()).find(|&(row, _)| affected[row]);
    if let Some((_, elements)) = here {
        return Err(CompileError::UnequalPhaseShifts { elements });
    }
    // beside the faults a phase shift may be missing
    let mut unknown = vec![false; n];
    for turn in turns(net, &base).filter(|turn| !turn.shift_degree.is_finite()) {
        unknown[part[positive.branches[turn.branch].from]] = true;
    }
    for (angle, &part) in shift.iter_mut().zip(&part) {
        if unknown[part] {
            *angle = f64::NAN;
        }
    }
    let y1 = &positive.problem.ybus;
    let y2 = if positive.branches.iter().all(|b| b.y[1] == b.y[2]) {
        y1.clone()
    } else {
        let entries = (0..y1.ncols()).flat_map(|col| {
            let range = y1.col_range(col);
            range.map(move |k| (col, y1.row_idx()[k], y1.values()[k]))
        });
        CscMatrix::from_triplets(y1.ncols(), y1.nrows(), &entries.collect::<Vec<_>>())
    };
    Ok(SequenceNetworks {
        y2,
        zero: zero.matrix,
        zero_path: zero.path,
        zero_part: zero.part,
        zero_ratio: zero.ratio,
        zero_loops: zero.loops,
        shift,
        zero_branches: zero.branches,
        zero_of: zero.of,
        earth: zero.earth,
        without_core: zero.without_core,
        shared_neutral: zero.shared_neutral,
        neutral_only: zero.neutral_only,
        positive,
    })
}

/// What the zero sequence is built from: the network as the positive
/// sequence has it.
pub(crate) struct Base<'a> {
    pub(crate) provenance: &'a Provenance,
    pub(crate) branches: &'a [Branch],
    /// For every three-winding transformer that takes part, the positions
    /// of its branches in `branches`.
    pub(crate) trafo3w_parts: &'a [Option<[Option<usize>; 3]>],
    /// The nominal voltage of the bus behind every row.
    pub(crate) vn_kv: &'a [f64],
    /// For every external grid that feeds a fault, its row and its
    /// positive-sequence impedance, per unit.
    pub(crate) feeders: &'a [Option<(usize, Complex64)>],
    /// For every generator that takes part, its row and the factor on its
    /// own impedance.
    pub(crate) generators: &'a [Option<(usize, f64)>],
    /// For every two-winding transformer the factor on its own impedance.
    pub(crate) trafo_factors: &'a [f64],
    /// The two-winding transformers with one bus out of service.
    pub(crate) hanging: &'a [Hanging],
    /// Whether the data of the feeders for the highest currents are read.
    pub(crate) maximum: bool,
    /// Set where the impedances are those of IEC 60909: hot conductors for
    /// the lowest currents, corrected transformers.
    pub(crate) by_the_standard: Option<Fault>,
}

/// The zero-sequence network.
pub(crate) struct ZeroNetwork {
    /// Its admittance matrix, of the rows that have a path.
    pub(crate) matrix: SequenceMatrix,
    /// For every row of the problem, how zero-sequence current returns.
    pub(crate) path: Vec<ZeroPath>,
    /// See [`SequenceNetworks::zero_part`].
    pub(crate) part: Vec<usize>,
    /// See [`SequenceNetworks::zero_ratio`].
    pub(crate) ratio: Vec<Complex64>,
    /// See [`SequenceNetworks::zero_loops`].
    pub(crate) loops: Vec<bool>,
    /// Its branches between rows of the problem.
    pub(crate) branches: Vec<Branch>,
    /// For each of these whether it is in one of those loops.
    pub(crate) only_around: Vec<bool>,
    /// For every branch of the positive sequence its position in
    /// `branches`, if it is there.
    pub(crate) of: Vec<Option<usize>>,
    /// See [`SequenceNetworks::earth`].
    pub(crate) earth: Vec<EarthShunt>,
    /// See [`SequenceNetworks::without_core`].
    pub(crate) without_core: Vec<ElementRef>,
    /// See [`SequenceNetworks::shared_neutral`].
    pub(crate) shared_neutral: Vec<ElementRef>,
    /// See [`SequenceNetworks::neutral_only`].
    pub(crate) neutral_only: Vec<ElementRef>,
}

/// The admittance matrix of a sequence, from its branches and its connections
/// to earth: of the rows from which something `returns` a current, and of those
/// `with_loops`, in whose part of the network one circulates without that.
pub(crate) fn sequence_matrix(
    returns: impl IntoIterator<Item = bool>,
    with_loops: &[bool],
    branches: &[Branch],
    earth: impl IntoIterator<Item = (usize, Complex64)>,
) -> SequenceMatrix {
    let mut none_returns = Vec::new();
    let row: Vec<Option<usize>> = (returns.into_iter().zip(with_loops))
        .map(|(returns, &with_loop)| {
            (returns || with_loop).then(|| {
                none_returns.push(!returns);
                none_returns.len() - 1
            })
        })
        .collect();
    let m = none_returns.len();
    let mut to_earth = vec![Complex64::ZERO; m];
    // a diagonal entry for every row
    let mut entries: Vec<_> = (0..m).map(|row| (row, row, Complex64::ZERO)).collect();
    let mut unsure = vec![0.0; m];
    for branch in branches {
        let (Some(f), Some(t)) = (row[branch.from], row[branch.to]) else {
            continue;
        };
        let [ff, ft, tf, tt] = branch.y;
        entries.extend([(f, f, ff), (f, t, ft), (t, f, tf), (t, t, tt)]);
        let ends = [(f, ff, ft), (t, tt, tf)];
        for (side, (at, own, other)) in ends.into_iter().enumerate() {
            to_earth[at] += match branch.to_earth {
                Some(legs) => legs[side],
                None => {
                    unsure[at] += 2.0 * f64::EPSILON * (own.norm() + other.norm());
                    own + other
                }
            };
        }
    }
    for (at, y) in earth {
        if let Some(at) = row[at] {
            entries.push((at, at, y));
            to_earth[at] += y;
        }
    }
    SequenceMatrix {
        y: CscMatrix::from_triplets(m, m, &entries),
        row,
        to_earth,
        unsure,
        none_returns,
    }
}

/// For every row whether one of `buses` is in the same part of the network;
/// `part` has the row that stands for the part of every row.
pub(crate) fn affected(part: &[usize], provenance: &Provenance, buses: &[i64]) -> Vec<bool> {
    let mut with_a_fault = vec![false; part.len()];
    for row in buses.iter().filter_map(|&bus| provenance.row_of_bus(bus)) {
        with_a_fault[part[row]] = true;
    }
    part.iter().map(|&part| with_a_fault[part]).collect()
}

/// What a transformer turns between two of its windings.
struct Turn {
    /// The branch with this angle, by position.
    branch: usize,
    element: ElementRef,
    /// The column that says so, and its value.
    column: &'static str,
    shift_degree: f64,
    /// The two windings, if the vector group can be read.
    windings: Option<[Winding; 2]>,
}

/// The phase shifts of the transformers that take part.
fn turns<'a>(net: &'a Network, base: &'a Base<'_>) -> impl Iterator<Item = Turn> + 'a {
    let of_three = base.trafo3w_parts.iter().enumerate();
    let of_three = of_three.flat_map(|(i, parts)| {
        let t = &net.trafo3ws;
        let group: Option<[Winding; 3]> = t.vector_group[i]
            .as_deref()
            .and_then(read_group)
            .and_then(|windings| windings.try_into().ok());
        let [_, medium, low] = parts.unwrap_or_default();
        let sides = [
            (medium, "shift_mv_degree", t.shift_mv_degree[i], 1),
            (low, "shift_lv_degree", t.shift_lv_degree[i], 2),
        ];
        sides
            .into_iter()
            .filter_map(move |(part, column, shift_degree, side)| {
                Some(Turn {
                    branch: part?,
                    element: ElementRef::new(Kind::Trafo3w, t.index[i]),
                    column,
                    shift_degree,
                    windings: group.map(|windings| [windings[0], windings[side]]),
                })
            })
    });
    let trafos: HashMap<i64, usize> = net.trafos.index.iter().copied().zip(0..).collect();
    let of_two = base.branches.iter().enumerate();
    let of_two = of_two.filter(|(_, branch)| branch.element.kind == Kind::Trafo);
    of_three.chain(of_two.map(move |(k, branch)| {
        let i = trafos[&branch.element.index];
        Turn {
            branch: k,
            element: branch.element,
            column: "shift_degree",
            shift_degree: net.trafos.shift_degree[i],
            windings: net.trafos.vector_group[i].as_deref().and_then(two_windings),
        }
    }))
}

/// Checks the phase shifts of the transformers against their vector groups
/// where a fault is in the same part of the network: at the rows that are
/// `affected`.
///
/// # Errors
///
/// A phase shift that is missing or contradicts the vector group.
pub(crate) fn check_vector_groups(
    net: &Network,
    base: &Base<'_>,
    affected: &[bool],
) -> Result<(), CompileError> {
    for turn in turns(net, base).filter(|turn| affected[base.branches[turn.branch].from]) {
        let shift = finite(turn.shift_degree, turn.element, turn.column)?;
        if let Some(windings) = turn.windings {
            check_shift(turn.element, turn.column, windings, shift)?;
        }
    }
    Ok(())
}

/// What an angle in radians is without full turns.
fn without_turns(angle: f64) -> f64 {
    angle - TAU * (angle / TAU).round()
}

/// How the current of a sequence gets back to earth through the branches.
pub(crate) struct WaysBack {
    /// For every row the row that stands for the part of the network it is in.
    pub(crate) part: Vec<usize>,
    /// For every row the best way through one of the branches of its part.
    pub(crate) path: Vec<ZeroPath>,
    /// For every row whether there is a loop in its part around which the
    /// ratios of the transformers do not multiply to one. No voltage goes
    /// without a current there, and that returns through the windings.
    pub(crate) around_a_loop: Vec<bool>,
    /// For every branch whether a current circulates in it that does not
    /// return any. It is in a loop around which the ratios of the voltages do
    /// not multiply to one, but those of the currents do: whatever goes into a
    /// branch comes out of it. That is how an impedance element is in the
    /// negative sequence whose values in its two directions differ.
    pub(crate) only_around: Vec<bool>,
    /// For every row whether there is such a branch in its part. Then the
    /// [`ratio`](Self::ratio) is that along one way of several.
    pub(crate) with_loops: Vec<bool>,
    /// The voltage of every row as a multiple of the one that stands for its
    /// part, if no current flows.
    pub(crate) ratio: Vec<Complex64>,
}

impl WaysBack {
    /// Through `branches` between `n` rows.
    pub(crate) fn through(n: usize, branches: &[Branch]) -> Self {
        let (mut voltages, mut currents) = (Ratios::new(n), Ratios::new(n));
        let mut ways = Vec::with_capacity(branches.len());
        // whether each branch closes a loop of unlike ratios
        let mut unlike = Vec::with_capacity(branches.len());
        for branch in branches {
            let (path, of_voltages, of_currents) = way_to_earth(branch);
            let (from, to) = (branch.from, branch.to);
            ways.push(path);
            unlike.push([
                voltages.join(from, to, of_voltages),
                currents.join(from, to, of_currents),
            ]);
        }
        let part: Vec<usize> = (0..n).map(|row| voltages.find(row).0).collect();
        let mut path = vec![ZeroPath::Open; n];
        for (branch, way) in branches.iter().zip(ways) {
            let at = part[branch.from];
            path[at] = way.max(path[at]);
        }

        // It takes both kinds, but not in one loop: two loops that have a
        // branch in common make a third one, which has what either has. Two
        // that have no more than a row in common do not.
        let (mut around_a_loop, mut with_loops) = (vec![false; n], vec![false; n]);
        let mut only_around = vec![false; branches.len()];
        if unlike.iter().any(|&[of_voltages, _]| of_voltages) {
            let loops = joined_loops(n, branches);
            let mut of_loops = vec![[false; 2]; branches.len()];
            for (&at, unlike) in loops.iter().zip(unlike) {
                of_loops[at] = std::array::from_fn(|k| of_loops[at][k] || unlike[k]);
            }
            for (&at, branch) in loops.iter().zip(branches) {
                around_a_loop[part[branch.from]] |= of_loops[at] == [true; 2];
            }
            for (k, (&at, branch)) in loops.iter().zip(branches).enumerate() {
                let part = part[branch.from];
                only_around[k] = of_loops[at][0] && !around_a_loop[part];
                with_loops[part] |= only_around[k];
            }
        }
        Self {
            path: part.iter().map(|&part| path[part]).collect(),
            around_a_loop: part.iter().map(|&part| around_a_loop[part]).collect(),
            only_around,
            with_loops: part.iter().map(|&part| with_loops[part]).collect(),
            ratio: (0..n).map(|row| voltages.find(row).1).collect(),
            part,
        }
    }
}

/// For each of the `branches` between `n` rows one that stands for all that
/// are in a loop with it, or in one that has a branch in common with such a
/// loop, and so on. For a branch that is in no loop that is itself.
fn joined_loops(n: usize, branches: &[Branch]) -> Vec<usize> {
    let mut at_row = vec![Vec::new(); n];
    for (k, branch) in branches.iter().enumerate() {
        at_row[branch.from].push(k);
        at_row[branch.to].push(k);
    }
    // a tree through every part: the row before each row, the branch from it,
    // and how many there are before that
    let mut before: Vec<Option<(usize, usize)>> = vec![None; n];
    let mut depth = vec![usize::MAX; n];
    let mut rows = Vec::with_capacity(n);
    for first in 0..n {
        if depth[first] != usize::MAX {
            continue;
        }
        depth[first] = 0;
        let mut next = rows.len();
        rows.push(first);
        while let Some(&row) = rows.get(next) {
            for &k in &at_row[row] {
                let other = if branches[k].from == row {
                    branches[k].to
                } else {
                    branches[k].from
                };
                if depth[other] == usize::MAX {
                    depth[other] = depth[row] + 1;
                    before[other] = Some((row, k));
                    rows.push(other);
                }
            }
            next += 1;
        }
    }
    // every other branch closes a loop with those on the ways to where the two
    // from its ends meet
    let mut joined = Joined::new(branches.len());
    for (k, branch) in branches.iter().enumerate() {
        let (mut a, mut b) = (branch.from, branch.to);
        while a != b {
            let deeper = if depth[a] > depth[b] { &mut a } else { &mut b };
            let Some((row, on_the_way)) = before[*deeper] else {
                break;
            };
            joined.join(k, on_the_way, 0.0);
            *deeper = row;
        }
    }
    (0..branches.len()).map(|k| joined.find(k).0).collect()
}

/// Rows of the problem that branches join, and the ratios of what there is at
/// one to what there is at another.
struct Ratios {
    angles: Joined,
    sizes: Joined,
}

impl Ratios {
    fn new(n: usize) -> Self {
        Self {
            angles: Joined::new(n),
            sizes: Joined::new(n),
        }
    }

    /// Joins the row `from` to the row `to`, with this ratio between them.
    /// Whether they have been joined already, and with another one.
    fn join(&mut self, from: usize, to: usize, ratio: Complex64) -> bool {
        let (angle, size) = (ratio.arg(), ratio.norm().ln());
        let turned = without_turns(self.angles.join(from, to, angle) - angle);
        let stretched = self.sizes.join(from, to, size) - size;
        turned.hypot(stretched) > 1e-6
    }

    /// The row that stands for all that are joined to `row`, and the ratio of
    /// `row` to it.
    fn find(&mut self, row: usize) -> (usize, Complex64) {
        // both have joined the same rows in the same order
        let ((at, angle), (_, size)) = (self.angles.find(row), self.sizes.find(row));
        (at, Complex64::from_polar(size.exp(), angle))
    }
}

/// Rows of the problem that branches join, and by how much one is ahead of
/// another: an angle, or the logarithm of a ratio.
struct Joined {
    /// For every row another one it is joined to, or itself.
    towards: Vec<usize>,
    /// By how much it is ahead of that one.
    ahead: Vec<f64>,
}

impl Joined {
    fn new(n: usize) -> Self {
        Self {
            towards: (0..n).collect(),
            ahead: vec![0.0; n],
        }
    }

    /// The row that stands for all that are joined to `row`, and by how much
    /// `row` is ahead of it.
    fn find(&mut self, mut row: usize) -> (usize, f64) {
        let mut sum = 0.0;
        while self.towards[row] != row {
            let next = self.towards[row];
            self.ahead[row] += self.ahead[next];
            self.towards[row] = self.towards[next];
            sum += self.ahead[row];
            row = self.towards[row];
        }
        (row, sum)
    }

    /// By how much the row `from` is ahead of the row `to`; `by`, if nothing
    /// has joined them so far.
    fn join(&mut self, from: usize, to: usize, by: f64) -> f64 {
        let ((from, before), (to, behind)) = (self.find(from), self.find(to));
        if from == to {
            return before - behind;
        }
        self.towards[from] = to;
        self.ahead[from] = by + behind - before;
        by
    }
}

/// For the `branches` of a fault between `n` rows, the angles in radians by
/// which they turn the voltages from the from-side to the to-side and which
/// their two-ports do not have.
///
/// For a transformer this is its vector group. Vector groups add up to nothing
/// around a loop, so that a fault can leave them out; what they make of the
/// currents of the three lines is applied to the results. An impedance element
/// that stands for a transformer has its angle in its two-port. Left there it
/// would be the only one in a loop to turn, and a fault behind a transformer
/// of 30 degrees with such an element of 30 degrees beside it would see an
/// angle of 30 degrees between the two. So it is taken out of the two-port as
/// far as the rest of the network turns by it too. What is left in it is the
/// angle of a phase shifter in a loop, which is there for the fault as well.
pub(crate) fn leave_out_vector_groups(
    net: &Network,
    trafo3w_parts: &[Option<[Option<usize>; 3]>],
    branches: &mut [Branch],
    n: usize,
) -> Vec<f64> {
    // a three-phase fault does not ask for them: what is missing counts as none
    let known = |degrees: f64| match degrees.is_finite() {
        true => degrees.to_radians(),
        false => 0.0,
    };
    let mut left_out = vec![0.0; branches.len()];
    let trafos: HashMap<i64, usize> = net.trafos.index.iter().copied().zip(0..).collect();
    for (angle, branch) in left_out.iter_mut().zip(&*branches) {
        if branch.element.kind == Kind::Trafo {
            *angle = known(net.trafos.shift_degree[trafos[&branch.element.index]]);
        }
    }
    for (i, parts) in trafo3w_parts.iter().enumerate() {
        let Some([_, medium, low]) = *parts else {
            continue;
        };
        let t = &net.trafo3ws;
        for (part, degrees) in [(medium, t.shift_mv_degree[i]), (low, t.shift_lv_degree[i])] {
            if let Some(part) = part {
                left_out[part] = known(degrees);
            }
        }
    }

    // only impedance elements have an angle in the two-port of a fault
    if branches.iter().all(|branch| branch.shift == 0.0) {
        return left_out;
    }
    let mut angles = Joined::new(n);
    for (&angle, branch) in left_out.iter().zip(&*branches) {
        if branch.shift == 0.0 {
            angles.join(branch.from, branch.to, angle);
        }
    }
    for (angle, branch) in left_out.iter_mut().zip(branches) {
        if branch.shift != 0.0 {
            *angle = angles.join(branch.from, branch.to, branch.shift);
            branch.turn_back(*angle);
        }
    }
    left_out
}

/// The zero-sequence network for certain faults.
///
/// # Errors
///
/// Zero-sequence data that are missing, and elements that are not modelled
/// in the zero sequence, where these faults drive a zero-sequence current;
/// what [`earthing::read`] reports.
pub(crate) fn zero_network(
    net: &Network,
    base: &Base<'_>,
    faults: UnbalancedFaults<'_>,
) -> Result<ZeroNetwork, CompileError> {
    let n = base.vn_kv.len();
    if !faults.with_earth {
        return Ok(ZeroNetwork {
            matrix: sequence_matrix(vec![false; n], &vec![false; n], &[], []),
            path: vec![ZeroPath::Open; n],
            part: (0..n).collect(),
            ratio: vec![Complex64::ONE; n],
            loops: vec![false; n],
            branches: Vec::new(),
            only_around: Vec::new(),
            of: vec![None; base.branches.len()],
            earth: Vec::new(),
            without_core: Vec::new(),
            shared_neutral: Vec::new(),
            neutral_only: Vec::new(),
        });
    }
    let sn = net.sn_mva;
    let position =
        |index: &[i64]| -> HashMap<i64, usize> { index.iter().copied().zip(0..).collect() };
    let (lines, trafos) = (position(&net.lines.index), position(&net.trafos.index));
    let impedances = position(&net.impedances.index);
    // for every branch of the positive sequence the same in the zero one
    let mut zero_of: Vec<Option<Branch>> = vec![None; base.branches.len()];
    let mut earth: Vec<EarthShunt> = Vec::new();
    // what is missing or not modelled, and the rows it is at
    let mut unknown: Vec<(Vec<usize>, CompileError)> = Vec::new();
    let mut without_core: Vec<(Vec<usize>, ElementRef)> = Vec::new();
    let table = earthing::read(net)?;
    for (k, branch) in base.branches.iter().enumerate() {
        let element = branch.element;
        let ends = vec![branch.from, branch.to];
        match element.kind {
            Kind::Line => match zero_line(net, lines[&element.index], base, branch) {
                Ok(branch) => zero_of[k] = Some(branch),
                Err(err) => unknown.push((ends, err)),
            },
            Kind::Impedance => match zero_impedance(net, impedances[&element.index], branch) {
                Ok(branch) => zero_of[k] = Some(branch),
                Err(err) => unknown.push((ends, err)),
            },
            Kind::Trafo => {
                let i = trafos[&element.index];
                let ends = [branch.from, branch.to];
                let vn_kv = ends.map(|row| base.vn_kv[row]);
                let y = match zero_trafo(net, i, base, vn_kv, branch.windings) {
                    Ok(y) => y,
                    Err(err) => {
                        unknown.push((ways_in(net, i, ends.map(Some)), err));
                        continue;
                    }
                };
                if y[1] != Complex64::ZERO {
                    let inverted = inverted(net.trafos.shift_degree[i]);
                    zero_of[k] = Some(Branch {
                        y,
                        shift: if inverted { PI } else { 0.0 },
                        ..branch.clone()
                    });
                } else {
                    for (side, y) in [y[0], y[3]].into_iter().enumerate() {
                        if y != Complex64::ZERO {
                            let row = ends[side];
                            earth.push(EarthShunt {
                                element,
                                side,
                                row,
                                y,
                            });
                        }
                    }
                }
            }
            // an impedance of its own, the same in every sequence
            Kind::Switch => zero_of[k] = Some(branch.clone()),
            // three-winding transformers follow, each as a whole
            _ => {}
        }
    }
    // What is left of a transformer whose other bus is out of service.
    let nominal: HashMap<i64, f64> = (net.buses.index.iter().copied())
        .zip(net.buses.vn_kv.iter().copied())
        .collect();
    for hanging in base.hanging {
        let (i, side, row) = (hanging.position, hanging.side, hanging.row);
        let mut ends = [None; 2];
        ends[side] = Some(row);
        let at = ways_in(net, i, ends);
        if at.is_empty() {
            continue;
        }
        let vn_kv = [net.trafos.hv_bus[i], net.trafos.lv_bus[i]].map(|bus| nominal[&bus]);
        let windings = hanging.windings.clone();
        match windings.and_then(|windings| zero_trafo(net, i, base, vn_kv, windings)) {
            Ok([hv, there, back, lv]) => {
                let [own, other] = if side == 0 { [hv, lv] } else { [lv, hv] };
                // nothing is connected to its other winding
                let y = if there == Complex64::ZERO {
                    own
                } else {
                    own - there * back / other
                };
                if y != Complex64::ZERO {
                    earth.push(EarthShunt {
                        element: ElementRef::new(Kind::Trafo, net.trafos.index[i]),
                        side,
                        row,
                        y,
                    });
                }
            }
            Err(err) => unknown.push((at, err)),
        }
    }

    let unusable_neutrals: HashMap<(i64, usize), &CompileError> = table
        .unusable
        .iter()
        .filter_map(|row| match row.place {
            Place::Trafo3w(label, side) => Some(((label, side), &row.error)),
            _ => None,
        })
        .collect();
    'transformers: for (i, parts) in base.trafo3w_parts.iter().enumerate() {
        let Some(parts) = parts else { continue };
        let element = ElementRef::new(Kind::Trafo3w, net.trafo3ws.index[i]);
        // the high-voltage winding is a branch to the star point, the others
        // are branches from it
        let branch = |k: usize| parts[k].map(|part| &base.branches[part]);
        let sides =
            [0, 1, 2].map(|k| branch(k).map(|branch| if k == 0 { branch.from } else { branch.to }));
        let star = [0, 1, 2]
            .iter()
            .find_map(|&k| branch(k).map(|branch| if k == 0 { branch.to } else { branch.from }));
        let Some(star) = star else { continue };
        let named = net.trafo3ws.vector_group[i]
            .as_deref()
            .and_then(three_windings);
        let mut windings = named.unwrap_or([Connection::Isolated; 3]);
        let mut zn_ohm = [Complex64::ZERO; 3];
        for k in 0..3 {
            let Some(neutral) = table.neutrals.get(&(element.index, k)) else {
                continue;
            };
            if named.is_some() && windings[k] != Connection::StarEarthed {
                let error = CompileError::BadValue {
                    element: neutral.element,
                    column: "side",
                    problem: "names a winding that has no neutral to be earthed by the vector_group of its transformer: a star has an n where it is brought out",
                };
                unknown.push((sides.into_iter().flatten().collect(), error));
                continue 'transformers;
            }
            if let Some(&error) = unusable_neutrals.get(&(element.index, k)) {
                unknown.push((earthed_sides(windings, sides), error.clone()));
                continue 'transformers;
            }
            match neutral.zn_ohm {
                Some(zn) => zn_ohm[k] = zn,
                None => windings[k] = Connection::Isolated,
            }
        }
        if !windings.contains(&Connection::Delta) {
            without_core.push((earthed_sides(windings, sides), element));
        }
        let labels = [
            net.trafo3ws.hv_bus[i],
            net.trafo3ws.mv_bus[i],
            net.trafo3ws.lv_bus[i],
        ];
        // of a side at a bus out of service as well
        let vn_kv = labels.map(|bus| nominal[&bus]);
        match zero_trafo3w(net, i, base, vn_kv, *parts, sides, windings, zn_ohm) {
            Ok(windings) => {
                for (part, winding) in parts.iter().zip(windings) {
                    match (winding, part) {
                        (ZeroWinding::Through(y), &Some(part)) => {
                            zero_of[part] = Some(Branch {
                                y: y.map(Cx::value),
                                ..base.branches[part].clone()
                            });
                        }
                        // a delta is closed in itself, whatever its bus is
                        (ZeroWinding::ToEarth(y), _) => earth.push(EarthShunt {
                            element,
                            side: 0,
                            row: star,
                            y: y.value(),
                        }),
                        _ => {}
                    }
                }
            }
            Err((at, err)) => unknown.push((at, err)),
        }
    }
    let mut zero_branches: Vec<Branch> = Vec::new();
    let of = zero_of
        .into_iter()
        .map(|branch| {
            branch.map(|branch| {
                zero_branches.push(branch);
                zero_branches.len() - 1
            })
        })
        .collect();

    for (i, feeder) in base.feeders.iter().enumerate() {
        let Some((row, z1)) = *feeder else {
            continue;
        };
        match zero_feeder(net, i, z1, base.maximum) {
            Ok(Some(y)) => earth.push(EarthShunt {
                element: ElementRef::new(Kind::ExtGrid, net.ext_grids.index[i]),
                side: 0,
                row,
                y,
            }),
            Ok(None) => {}
            Err(err) => unknown.push((vec![row], err)),
        }
    }

    // Earthing transformers and the neutrals of generators. The correction
    // factor of a generator applies to its own impedance, not to what lies
    // between its neutral and earth.
    let gens = position(&net.gens.index);
    let generator = |label: i64| base.generators[gens[&label]];
    let mut neutral_only: Vec<(usize, ElementRef)> = Vec::new();
    for path in table.paths {
        let (row, z_ohm) = match path.generator {
            Some(of) => match generator(of.index) {
                Some((row, k_g)) => (row, path.z0_ohm * k_g + path.zn_ohm * 3.0),
                None => continue,
            },
            None => match base.provenance.row_of_bus(path.bus) {
                Some(row) => (row, path.z_ohm()),
                None => continue,
            },
        };
        let element = path.element;
        if path.generator.is_some() && path.z0_ohm.im == 0.0 {
            neutral_only.push((row, element));
        }
        let vn = base.vn_kv[row];
        let y = (z_ohm * sn / (vn * vn)).inv();
        if usable(y) {
            earth.push(EarthShunt {
                element,
                side: 0,
                row,
                y,
            });
        } else {
            let columns = earthing::IMPEDANCES;
            let err = CompileError::NoZeroSequenceImpedance { element, columns };
            unknown.push((vec![row], err));
        }
    }
    for row in table.unusable {
        let at = match row.place {
            Place::Bus(bus) => base.provenance.row_of_bus(bus),
            Place::Generator(label) => generator(label).map(|(row, _)| row),
            // with its transformer, above
            Place::Trafo3w(..) => None,
        };
        unknown.push((at.into_iter().collect(), row.error));
    }

    // Which rows zero-sequence current can return from, part by part.
    let ways = WaysBack::through(n, &zero_branches);
    let faulted = base.provenance.rows_of(faults.buses);
    let reached: HashSet<usize> = faulted.iter().map(|&row| ways.part[row]).collect();
    let reaches = |rows: &[usize]| rows.iter().any(|&row| reached.contains(&ways.part[row]));
    for (rows, err) in unknown {
        if reaches(&rows) {
            return Err(err);
        }
    }
    without_core.retain(|(rows, _)| reaches(rows));
    let mut shared_neutral = shared_neutrals(net, &zero_branches, &earth, &faulted);
    shared_neutral.retain(|&(row, _)| reaches(&[row]));
    neutral_only.retain(|&(row, _)| reaches(&[row]));
    let earthed: HashSet<usize> = earth.iter().map(|shunt| ways.part[shunt.row]).collect();
    let path = |row: usize| {
        // what circulates in a loop returns through the neutrals
        if ways.around_a_loop[row] || earthed.contains(&ways.part[row]) {
            ZeroPath::Earthed
        } else {
            ways.path[row]
        }
    };
    let zero_path: Vec<ZeroPath> = (0..n).map(path).collect();
    let matrix = sequence_matrix(
        zero_path.iter().map(|&path| path != ZeroPath::Open),
        &ways.with_loops,
        &zero_branches,
        earth.iter().map(|shunt| (shunt.row, shunt.y)),
    );
    let loops = (zero_path.iter().zip(&ways.with_loops))
        .map(|(&path, &with_loops)| with_loops && path == ZeroPath::Open)
        .collect();
    Ok(ZeroNetwork {
        matrix,
        path: zero_path,
        part: ways.part,
        ratio: ways.ratio,
        loops,
        branches: zero_branches,
        only_around: ways.only_around,
        of,
        earth,
        without_core: without_core
            .into_iter()
            .map(|(_, element)| element)
            .collect(),
        shared_neutral: shared_neutral
            .into_iter()
            .map(|(_, element)| element)
            .collect(),
        neutral_only: neutral_only
            .into_iter()
            .map(|(_, element)| element)
            .collect(),
    })
}

/// The two-winding transformers whose row stands for several in parallel,
/// with an impedance at their neutrals that zero-sequence current flows
/// through, each with the row it is at; for faults at the rows `faulted`.
///
/// It is at the neutral of the high-voltage winding if that is earthed. Of
/// two earthed stars the high-voltage one carries a current only if that gets
/// on from its bus: to earth, or into the fault.
fn shared_neutrals(
    net: &Network,
    branches: &[Branch],
    earth: &[EarthShunt],
    faulted: &[usize],
) -> Vec<(usize, ElementRef)> {
    use Connection::{StarEarthed, ZigzagEarthed};
    let t = &net.trafos;
    // for those with a shared impedance the winding it is at
    let winding_of: HashMap<i64, usize> = (0..t.index.len())
        .filter(|&i| t.parallel[i] > 1)
        .filter(|&i| [t.rn_ohm[i], t.xn_ohm[i]].iter().any(|z| z.abs() > 0.0))
        .filter_map(|i| {
            let (hv, _) = t.vector_group[i].as_deref().and_then(windings)?;
            let at_low = !matches!(hv, StarEarthed | ZigzagEarthed);
            Some((t.index[i], usize::from(at_low)))
        })
        .collect();
    let winding = |element: ElementRef| match element.kind {
        Kind::Trafo => winding_of.get(&element.index).copied(),
        _ => None,
    };
    let mut out: Vec<(usize, ElementRef)> = earth
        .iter()
        .filter(|shunt| winding(shunt.element) == Some(shunt.side))
        .map(|shunt| (shunt.row, shunt.element))
        .collect();

    let through: Vec<usize> = (0..branches.len())
        .filter(|&k| winding(branches[k].element).is_some())
        .collect();
    if !through.is_empty() {
        let n = branches.iter().map(|b| b.from.max(b.to) + 1).max();
        let mut next: Vec<Vec<usize>> = vec![Vec::new(); n.unwrap_or(0)];
        let mut ends = vec![false; next.len()];
        for (k, branch) in branches.iter().enumerate() {
            next[branch.from].push(k);
            next[branch.to].push(k);
        }
        for &row in faulted.iter().chain(earth.iter().map(|shunt| &shunt.row)) {
            if let Some(end) = ends.get_mut(row) {
                *end = true;
            }
        }
        for own in through {
            // from its high-voltage bus without itself
            let Branch { element, from, .. } = branches[own];
            let mut seen = HashSet::from([from]);
            let mut stack = vec![from];
            let mut goes_on = false;
            while let Some(row) = stack.pop() {
                goes_on |= ends[row];
                for &k in next[row].iter().filter(|&&k| k != own) {
                    let branch = &branches[k];
                    goes_on |= way_to_earth(branch).0 != ZeroPath::Open;
                    for other in [branch.from, branch.to] {
                        if seen.insert(other) {
                            stack.push(other);
                        }
                    }
                }
                if goes_on {
                    out.push((from, element));
                    break;
                }
            }
        }
    }
    out.sort_unstable_by_key(|(_, element)| element.index);
    out.dedup();
    out
}

/// How the current of a sequence gets to earth through a branch alone; the
/// ratio of the voltage at its from-side to the one at its to-side at which
/// nothing passes from one to the other; and that of the current that comes
/// out of its to-side to the one that goes into its from-side.
fn way_to_earth(branch: &Branch) -> (ZeroPath, Complex64, Complex64) {
    /// The share of what passes from one end to the other up to which what is
    /// left of an ideal transformer is rounding, and the same for an impedance
    /// element whose legs, with the digits of a table, stand for the ratio.
    const ROUNDING: f64 = 1e-12;
    const FEW_DIGITS: f64 = 1e-6;
    const ONE: Complex64 = Complex64::ONE;
    let [ff, ft, tf, tt] = branch.y;
    if branch.element.kind == Kind::Line {
        // the capacitance of a line is its own column, however short it is
        let path = match branch.to_earth {
            Some([Complex64::ZERO, Complex64::ZERO]) => ZeroPath::Open,
            _ => ZeroPath::Capacitive,
        };
        return (path, ONE, ONE);
    }
    // An impedance and an ideal transformer, and nothing to earth: with one
    // ratio of the voltages nothing flows into either end.
    let through = ft * tf;
    if (ff * tt - through).norm() <= ROUNDING * through.norm() {
        return (ZeroPath::Open, -ft / ff, -tf / ff);
    }
    let tap = branch.tap();
    if branch.element.kind == Kind::Trafo {
        // through its core at least
        return (ZeroPath::Earthed, tap, tap.conj());
    }
    let (series, legs) = branch.series_and_earth();
    let nothing = |k: usize| legs[k].norm() <= FEW_DIGITS * series[k].norm();
    if tap != ONE && nothing(0) && nothing(1) {
        return (ZeroPath::Open, tap, tap.conj());
    }
    let capacitive = |leg: Complex64| leg.im >= 0.0 && leg.re.abs() <= leg.im;
    let path = if legs.into_iter().all(capacitive) {
        ZeroPath::Capacitive
    } else {
        ZeroPath::Earthed
    };
    (path, tap, tap.conj())
}

/// What the vector groups make of the angles in a network.
pub(crate) struct AnglesOfVectorGroups {
    /// The angle of every row in radians, against the bus with the highest
    /// nominal voltage in the part of the network it is in, and of several the
    /// one with the lowest label: whatever order the tables have their rows
    /// in. NaN in a part in which the vector groups do not add up.
    pub(crate) shift: Vec<f64>,
    /// One of the rows of every such part, and the transformers of a loop in
    /// it in which they do not.
    pub(crate) contradictions: Vec<(usize, Vec<ElementRef>)>,
}

pub(crate) fn angles_of_vector_groups(network: &ShortCircuit) -> AnglesOfVectorGroups {
    let n = network.vn_kv.len();
    let mut starts: Vec<usize> = (0..n).collect();
    starts.sort_unstable_by(|&a, &b| {
        // a star point has the label of a bus and a row behind those of buses
        let label = |row: usize| (network.provenance.bus_of_row[row], row);
        (network.vn_kv[b].total_cmp(&network.vn_kv[a])).then(label(a).cmp(&label(b)))
    });
    let mut next: Vec<Vec<(usize, f64, usize)>> = vec![Vec::new(); n];
    for (k, (branch, angle)) in network.branches.iter().zip(&network.left_out).enumerate() {
        next[branch.from].push((branch.to, -angle, k));
        next[branch.to].push((branch.from, *angle, k));
    }
    let mut contradictions = Vec::new();
    let mut shift: Vec<Option<f64>> = vec![None; n];
    // the turn and the row that every row was reached by
    let mut before: Vec<Option<(usize, usize)>> = vec![None; n];
    for start in starts {
        if shift[start].is_some() {
            continue;
        }
        shift[start] = Some(0.0);
        let mut stack = vec![start];
        let mut part = vec![start];
        let mut contradiction = None;
        while let Some(row) = stack.pop() {
            let here = shift[row].expect("a row on the stack has its angle");
            for &(other, angle, k) in &next[row] {
                let there = without_turns(here + angle);
                match shift[other] {
                    None => {
                        shift[other] = Some(there);
                        before[other] = Some((k, row));
                        stack.push(other);
                        part.push(other);
                    }
                    Some(known)
                        if contradiction.is_none() && without_turns(known - there).abs() > 1e-9 =>
                    {
                        // the ways of both rows back, less what they share
                        let mut around = HashSet::from([k]);
                        for mut row in [row, other] {
                            while let Some((k, previous)) = before[row] {
                                if !around.remove(&k) {
                                    around.insert(k);
                                }
                                row = previous;
                            }
                        }
                        let mut elements: Vec<ElementRef> = (around.into_iter())
                            .map(|k| (network.branches[k].element, network.left_out[k]))
                            .filter(|&(element, angle)| {
                                angle != 0.0 || matches!(element.kind, Kind::Trafo | Kind::Trafo3w)
                            })
                            .map(|(element, _)| element)
                            .collect();
                        elements.sort_unstable_by_key(|element| {
                            (element.kind.table_name(), element.index)
                        });
                        elements.dedup();
                        contradiction = Some(elements);
                    }
                    Some(_) => {}
                }
            }
        }
        if let Some(elements) = contradiction {
            for row in part {
                shift[row] = Some(f64::NAN);
            }
            contradictions.push((start, elements));
        }
    }
    let shift = shift.into_iter();
    AnglesOfVectorGroups {
        shift: shift.map(|angle| angle.expect("of every row")).collect(),
        contradictions,
    }
}

fn usable(y: Complex64) -> bool {
    y.re.is_finite() && y.im.is_finite()
}

/// The line at table position `i` in the zero sequence; `branch` is the
/// same in the positive one.
fn zero_line(
    net: &Network,
    i: usize,
    base: &Base<'_>,
    branch: &Branch,
) -> Result<Branch, CompileError> {
    let t = &net.lines;
    let element = branch.element;
    let mut parameters = LineParameters {
        length_km: t.length_km[i],
        r_ohm_per_km: finite(t.r0_ohm_per_km[i], element, "r0_ohm_per_km")?,
        x_ohm_per_km: finite(t.x0_ohm_per_km[i], element, "x0_ohm_per_km")?,
        c_nf_per_km: finite(t.c0_nf_per_km[i], element, "c0_nf_per_km")?,
        g_us_per_km: finite(t.g0_us_per_km[i], element, "g0_us_per_km")?,
    };
    for (value, column) in [
        (parameters.r_ohm_per_km, "r0_ohm_per_km"),
        (parameters.c_nf_per_km, "c0_nf_per_km"),
        (parameters.g_us_per_km, "g0_us_per_km"),
    ] {
        if value < 0.0 {
            return Err(CompileError::BadValue {
                element,
                column,
                problem: "has to be zero or positive",
            });
        }
    }
    if base.by_the_standard.is_some_and(|fault| !fault.maximum) {
        // as for the positive sequence, where it was checked
        parameters.r_ohm_per_km *= 1.0 + 0.004 * (t.endtemp_degree[i] - 20.0);
    }
    let setting = LineSetting {
        vn_from_kv: base.vn_kv[branch.from],
        parallel: t.parallel[i] as f64,
        sn_mva: net.sn_mva,
        f_hz: net.f_hz,
    };
    let section = models::line(&parameters, &setting);
    let y = section.y.map(Cx::value);
    if section.z.value() == Complex64::ZERO || !y.iter().all(|&y| usable(y)) {
        let columns = "r0_ohm_per_km and x0_ohm_per_km";
        return Err(CompileError::NoZeroSequenceImpedance { element, columns });
    }
    Ok(Branch {
        y,
        x: section.z.im,
        to_earth: Some(section.to_earth.map(Cx::value)),
        ..branch.clone()
    })
}

/// The impedance at table position `i` in the zero sequence; `branch` is the
/// same in the positive one. The direction from the to-side to the from-side
/// is as the other one where nothing is given for it.
fn zero_impedance(net: &Network, i: usize, branch: &Branch) -> Result<Branch, CompileError> {
    let t = &net.impedances;
    let element = branch.element;
    let (rft_pu, xft_pu) = (
        finite(t.rft0_pu[i], element, "rft0_pu")?,
        finite(t.xft0_pu[i], element, "xft0_pu")?,
    );
    let or = |value: f64, other: f64, column: &'static str| {
        if value.is_nan() {
            Ok(other)
        } else {
            finite(value, element, column)
        }
    };
    let parameters = ImpedanceParameters {
        rft_pu,
        xft_pu,
        rtf_pu: or(t.rtf0_pu[i], rft_pu, "rtf0_pu")?,
        xtf_pu: or(t.xtf0_pu[i], xft_pu, "xtf0_pu")?,
        gf_pu: or(t.gf0_pu[i], 0.0, "gf0_pu")?,
        bf_pu: or(t.bf0_pu[i], 0.0, "bf0_pu")?,
        gt_pu: or(t.gt0_pu[i], 0.0, "gt0_pu")?,
        bt_pu: or(t.bt0_pu[i], 0.0, "bt0_pu")?,
        sn_mva: t.sn_mva[i],
    };
    let section = models::impedance(&parameters, net.sn_mva);
    let y = section.y.map(Cx::value);
    if section.z.value() == Complex64::ZERO || !y.iter().all(|&y| usable(y)) {
        let columns = "rft0_pu, xft0_pu, rtf0_pu and xtf0_pu";
        return Err(CompileError::NoZeroSequenceImpedance { element, columns });
    }
    // it can stand for two earthed stars
    let (ratio, shift) = transformer_of(y).unwrap_or((1.0, 0.0));
    let mut zero = Branch {
        y,
        x: section.z.im,
        ratio,
        shift,
        ..branch.clone()
    };
    zero.to_earth = zero.if_a_pi_section(section.to_earth.map(Cx::value));
    Ok(zero)
}

/// The three windings of the transformer at table position `i` in the zero
/// sequence, between buses of the nominal voltages `vn_bus_kv`. `parts` are the
/// positions of its branches in the positive one, `sides` the rows of its
/// buses, for those that take part; `windings` are their connections as they
/// are switched, and `zn_ohm` is what lies between their neutrals and earth.
/// With an error come the rows at which it matters.
#[allow(clippy::too_many_arguments)]
fn zero_trafo3w(
    net: &Network,
    i: usize,
    base: &Base<'_>,
    vn_bus_kv: [f64; 3],
    parts: [Option<usize>; 3],
    sides: [Option<usize>; 3],
    windings: [Connection; 3],
    zn_ohm: [Complex64; 3],
) -> Result<[ZeroWinding<f64>; 3], (Vec<usize>, CompileError)> {
    let t = &net.trafo3ws;
    let element = ElementRef::new(Kind::Trafo3w, t.index[i]);
    let everywhere = || sides.into_iter().flatten().collect::<Vec<usize>>();
    let Some(group) = t.vector_group[i].as_deref() else {
        return Err((
            everywhere(),
            CompileError::MissingValue {
                element,
                column: "vector_group",
            },
        ));
    };
    if three_windings(group).is_none() {
        return Err((
            everywhere(),
            CompileError::BadValue {
                element,
                column: "vector_group",
                problem: "is not the vector group of three windings: letters for the high-, the medium- and the low-voltage side, such as \"YNynd\"",
            },
        ));
    }
    let at = earthed_sides(windings, sides);
    if windings.contains(&Connection::ZigzagEarthed) {
        return Err((
            at,
            CompileError::Unsupported {
                element,
                what: "an earthed zigzag of a three-winding transformer in the zero-sequence network",
            },
        ));
    }
    let deltas = windings
        .iter()
        .filter(|&&winding| winding == Connection::Delta);
    if at.is_empty() || at.len() + deltas.count() < 2 {
        // no way in, or none out again: no data needed
        return Ok([ZeroWinding::Open; 3]);
    }

    // Two windings that carry zero-sequence current have one short-circuit
    // voltage. For the third there is none to be measured; whatever is put in
    // its place, the two branches add up to that of the two.
    const PAIRS: [[usize; 2]; 3] = [[0, 1], [1, 2], [0, 2]];
    let sn_mva = [t.sn_hv_mva[i], t.sn_mv_mva[i], t.sn_lv_mva[i]];
    let carries = windings.map(|winding| winding != Connection::Isolated);
    let measured = PAIRS.map(|[a, b]| carries[a] && carries[b]);
    let values = || -> Result<([f64; 3], [f64; 3]), CompileError> {
        let vk0 = [
            (t.vk0_hv_percent[i], "vk0_hv_percent"),
            (t.vk0_mv_percent[i], "vk0_mv_percent"),
            (t.vk0_lv_percent[i], "vk0_lv_percent"),
        ];
        let vkr0 = [
            (t.vkr0_hv_percent[i], "vkr0_hv_percent"),
            (t.vkr0_mv_percent[i], "vkr0_mv_percent"),
            (t.vkr0_lv_percent[i], "vkr0_lv_percent"),
        ];
        let (mut z, mut r) = ([0.0; 3], [0.0; 3]);
        for k in (0..3).filter(|&k| measured[k]) {
            let ((vk0, column), (vkr0, resistive)) = (vk0[k], vkr0[k]);
            z[k] = finite(vk0, element, column)?;
            r[k] = finite(vkr0, element, resistive)?;
            if z[k] <= 0.0 {
                return Err(CompileError::BadValue {
                    element,
                    column,
                    problem: "has to be positive",
                });
            }
            if !(0.0..=z[k]).contains(&r[k]) {
                return Err(CompileError::BadValue {
                    element,
                    column: resistive,
                    problem: "has to lie between zero and the short-circuit voltage it is a part of",
                });
            }
        }
        if let Some(fault) = base.by_the_standard {
            // K_T of the rated positive-sequence values of every pair of
            // windings, as for the other sequences
            let pairs = [
                (t.vk_hv_percent[i], t.vkr_hv_percent[i]),
                (t.vk_mv_percent[i], t.vkr_mv_percent[i]),
                (t.vk_lv_percent[i], t.vkr_lv_percent[i]),
            ];
            for (k, ((vk, vkr), [a, b])) in pairs.into_iter().zip(PAIRS).enumerate() {
                let factor = fault.transformer_correction(vk, vkr, vn_bus_kv[a].min(vn_bus_kv[b]));
                z[k] *= factor;
                r[k] *= factor;
            }
        }
        // the same impedance between the third and either of the two
        let power = PAIRS.map(|[a, b]| sn_mva[a].min(sn_mva[b]));
        if let Some(of) = measured.iter().position(|&measured| measured) {
            for k in (0..3).filter(|&k| !measured[k]) {
                let scale = power[k] / power[of];
                (z[k], r[k]) = (z[of] * scale, r[of] * scale);
            }
        }
        Ok((z, r))
    };
    let (vk0_percent, vkr0_percent) = values().map_err(|err| (at.clone(), err))?;
    // Which way an earthed star is wound against the first one: with a
    // difference of 0, 4 or 8 hours its limbs are the same or in another
    // order, which zero-sequence current does not tell apart; with 2, 6 or
    // 10 hours it is wound the other way round.
    let hours = [0.0, t.shift_mv_degree[i], t.shift_lv_degree[i]]
        .map(|degree| (degree / 30.0).round() as i64);
    let first = (0..3)
        .find(|&k| windings[k] == Connection::StarEarthed)
        .map_or(0, |k| hours[k]);
    let parameters = ZeroTrafo3wParameters {
        sn_mva,
        vn_kv: [t.vn_hv_kv[i], t.vn_mv_kv[i], t.vn_lv_kv[i]],
        vk0_percent,
        vkr0_percent,
        zn_ohm: zn_ohm.map(|zn| Cx::new(zn.re, zn.im)),
    };
    let setting = ZeroTrafo3wSetting {
        vn_bus_kv,
        sn_mva: net.sn_mva,
        // where the tap changers are read, at their position
        taps: parts.map(|part| part.map_or([1.0; 2], |part| base.branches[part].windings)),
        windings,
        inverted: [1, 2].map(|k| matches!((hours[k] - first).rem_euclid(12), 2 | 6 | 10)),
    };
    let model = models::zero_trafo3w(&parameters, &setting);
    let bad = |winding: &ZeroWinding<f64>| match winding {
        ZeroWinding::Open => false,
        ZeroWinding::Through(y) => !y.iter().all(|y| usable(y.value())),
        ZeroWinding::ToEarth(y) => !usable(y.value()),
    };
    if model.iter().any(bad) {
        let columns = "vk0_hv_percent, vk0_mv_percent and vk0_lv_percent";
        let err = CompileError::NoZeroSequenceImpedance { element, columns };
        return Err((at, err));
    }
    Ok(model)
}

/// The zero-sequence admittance of the feeder at table position `i` from
/// its positive-sequence impedance: `X0 = x0x X1`, `R0 = r0x0 X0`. An
/// infinite `x0x` is a feeder whose neutral is isolated: `None`.
fn zero_feeder(
    net: &Network,
    i: usize,
    z1: Complex64,
    maximum: bool,
) -> Result<Option<Complex64>, CompileError> {
    let t = &net.ext_grids;
    let element = ElementRef::new(Kind::ExtGrid, t.index[i]);
    let (x0x, r0x0, columns) = if maximum {
        (t.x0x_max[i], t.r0x0_max[i], ["x0x_max", "r0x0_max"])
    } else {
        (t.x0x_min[i], t.r0x0_min[i], ["x0x_min", "r0x0_min"])
    };
    if x0x == f64::INFINITY {
        return Ok(None);
    }
    for (value, column) in [(x0x, columns[0]), (r0x0, columns[1])] {
        if value.is_nan() && column == columns[0] {
            return Err(CompileError::BadValue {
                element,
                column,
                problem: "has no value; an infinite one stands for an isolated neutral, and the JSON files of pandapower lose it: set it again after loading one",
            });
        }
        if value.is_nan() {
            return Err(CompileError::MissingValue { element, column });
        }
        if !(value.is_finite() && value >= 0.0) {
            return Err(CompileError::BadValue {
                element,
                column,
                problem: "has to be zero or positive; an infinite x0x stands for an isolated neutral",
            });
        }
    }
    let x0 = x0x * z1.im;
    let y = Complex64::new(r0x0 * x0, x0).inv();
    if usable(y) {
        Ok(Some(y))
    } else {
        let columns = columns[0];
        Err(CompileError::NoZeroSequenceImpedance { element, columns })
    }
}

/// Of the rows at the two windings of the transformer at table position `i`
/// those at which zero-sequence current can enter it: at an earthed neutral,
/// and at both if its vector group does not say.
fn ways_in(net: &Network, i: usize, ends: [Option<usize>; 2]) -> Vec<usize> {
    let earthed = |side| matches!(side, Connection::StarEarthed | Connection::ZigzagEarthed);
    let group = net.trafos.vector_group[i].as_deref().and_then(windings);
    let enters = group.map_or([true; 2], |(hv, lv)| [earthed(hv), earthed(lv)]);
    (0..2)
        .filter(|&side| enters[side])
        .filter_map(|side| ends[side])
        .collect()
}

/// The zero-sequence two-port of the transformer at table position `i` between
/// buses of the nominal voltages `vn_bus_kv`. `taps` is what tap changers make
/// of the rated voltages of its windings, as factors.
fn zero_trafo(
    net: &Network,
    i: usize,
    base: &Base<'_>,
    vn_bus_kv: [f64; 2],
    taps: [f64; 2],
) -> Result<[Complex64; 4], CompileError> {
    let t = &net.trafos;
    let element = ElementRef::new(Kind::Trafo, t.index[i]);
    let Some(group) = t.vector_group[i].as_deref() else {
        return Err(CompileError::MissingValue {
            element,
            column: "vector_group",
        });
    };
    let Some((hv, lv)) = windings(group) else {
        return Err(CompileError::BadValue {
            element,
            column: "vector_group",
            problem: "is not a vector group: letters for the high- and the low-voltage side, such as \"Dyn\" or \"YNd\"",
        });
    };
    if lv == Connection::ZigzagEarthed {
        return Err(CompileError::Unsupported {
            element,
            what: "an earthed zigzag at the low-voltage side in the zero-sequence network",
        });
    }
    use Connection::{Delta, Isolated, StarEarthed, ZigzagEarthed};
    let (with_magnetising, with_share) = match (hv, lv) {
        (StarEarthed, Delta) | (Delta, StarEarthed) => (false, false),
        (StarEarthed, Isolated) | (Isolated, StarEarthed) => (true, false),
        (StarEarthed, StarEarthed) => (true, true),
        (ZigzagEarthed, StarEarthed) => (true, true),
        (ZigzagEarthed, _) => (false, true),
        // no zero-sequence current on either side: no data needed
        _ => return Ok([Complex64::ZERO; 4]),
    };
    let positive_value = |value: f64, column: &'static str| {
        if value.is_nan() {
            Err(CompileError::MissingValue { element, column })
        } else if value.is_finite() && value > 0.0 {
            Ok(value)
        } else {
            Err(CompileError::BadValue {
                element,
                column,
                problem: "has to be positive",
            })
        }
    };
    let not_negative = |value: f64, column: &'static str| {
        // not given: none
        if value.is_nan() {
            Ok(0.0)
        } else if value.is_finite() && value >= 0.0 {
            Ok(value)
        } else {
            Err(CompileError::BadValue {
                element,
                column,
                problem: "has to be zero or positive",
            })
        }
    };
    for (value, column) in [(t.rn_ohm[i], "rn_ohm"), (t.xn_ohm[i], "xn_ohm")] {
        if value.is_infinite() {
            return Err(CompileError::BadValue {
                element,
                column,
                problem: "is infinite: a neutral that is not earthed is one without an n in vector_group",
            });
        }
    }
    let vk0 = positive_value(t.vk0_percent[i], "vk0_percent")?;
    let vkr0 = finite(t.vkr0_percent[i], element, "vkr0_percent")?;
    if !(0.0..=vk0).contains(&vkr0) {
        return Err(CompileError::BadValue {
            element,
            column: "vkr0_percent",
            problem: "has to lie between zero and vk0_percent",
        });
    }
    let (vm0, mag0_rx) = if with_magnetising {
        let mag0 = positive_value(t.mag0_percent[i], "mag0_percent")?;
        let rx = finite(t.mag0_rx[i], element, "mag0_rx")?;
        if rx < 0.0 {
            return Err(CompileError::BadValue {
                element,
                column: "mag0_rx",
                problem: "has to be zero or positive",
            });
        }
        (vk0 * mag0 / 100.0, rx)
    } else {
        (0.0, 0.0)
    };
    let share = if with_share {
        let share = finite(t.si0_hv_partial[i], element, "si0_hv_partial")?;
        if !(0.0..=1.0).contains(&share) {
            return Err(CompileError::BadValue {
                element,
                column: "si0_hv_partial",
                problem: "has to be a share between 0 and 1",
            });
        }
        share
    } else {
        0.0
    };
    // The factor of the other sequences. What lies between the neutral and
    // earth is not corrected.
    let factor = base.trafo_factors[i];
    let parameters = ZeroTrafoParameters {
        sn_mva: t.sn_mva[i],
        // where the tap changers are read, at their position
        vn_hv_kv: t.vn_hv_kv[i] * taps[0],
        vn_lv_kv: t.vn_lv_kv[i] * taps[1],
        vk0_percent: vk0 * factor,
        vkr0_percent: vkr0 * factor,
        vm0_percent: vm0,
        mag0_rx,
        si0_hv_partial: share,
        rn_ohm: not_negative(t.rn_ohm[i], "rn_ohm")?,
        xn_ohm: if t.xn_ohm[i].is_nan() {
            0.0
        } else {
            t.xn_ohm[i]
        },
    };
    let setting = ZeroTrafoSetting {
        vn_hv_bus_kv: vn_bus_kv[0],
        vn_lv_bus_kv: vn_bus_kv[1],
        parallel: t.parallel[i] as f64,
        sn_mva: net.sn_mva,
        hv,
        lv,
        inverted: inverted(t.shift_degree[i]),
    };
    let y = models::zero_trafo(&parameters, &setting).map(Cx::value);
    if y.iter().all(|&y| usable(y)) {
        Ok(y)
    } else {
        let columns = "vk0_percent, si0_hv_partial, rn_ohm and xn_ohm";
        Err(CompileError::NoZeroSequenceImpedance { element, columns })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use perunit_model::{Bus, Earthing, ExtGrid, Gen, Impedance, Line, Table, Trafo, Trafo3w};

    fn to_earth(buses: &[i64]) -> UnbalancedFaults<'_> {
        UnbalancedFaults {
            buses,
            with_earth: true,
        }
    }

    fn between_lines(buses: &[i64]) -> UnbalancedFaults<'_> {
        UnbalancedFaults {
            buses,
            with_earth: false,
        }
    }
    use std::f64::consts::PI;

    fn filled<T: Table>(mut table: T) -> T {
        let rows = table.len();
        for spec in T::COLUMNS {
            if table
                .column(spec.name)
                .is_some_and(|column| column.len() != rows)
            {
                let column = spec.fill.column(rows).unwrap();
                table.set_column(spec.name, column).unwrap();
            }
        }
        table
    }

    /// An entry of a matrix, if the pattern has it.
    fn entry(m: &CscMatrix<Complex64>, row: usize, col: usize) -> Option<Complex64> {
        m.position(row, col).map(|at| m.values()[at])
    }

    fn close(a: Complex64, b: Complex64) -> bool {
        (a - b).norm() <= 1e-12 * a.norm().max(b.norm()).max(1.0)
    }

    /// A 110 kV feeder at bus 0, a 110/20 kV transformer of 25 MVA in Dyn
    /// with 5 ohm at its neutral to bus 1, and 10 km of cable to bus 2.
    /// 100 MVA base, 50 Hz.
    fn feeder() -> Network {
        Network {
            sn_mva: 100.0,
            buses: filled(Bus {
                index: vec![0, 1, 2],
                vn_kv: vec![110.0, 20.0, 20.0],
                ..Bus::default()
            }),
            ext_grids: filled(ExtGrid {
                index: vec![0],
                bus: vec![0],
                vm_pu: vec![1.0],
                s_sc_max_mva: vec![5000.0],
                rx_max: vec![0.1],
                s_sc_min_mva: vec![3000.0],
                rx_min: vec![0.15],
                x0x_max: vec![2.0],
                r0x0_max: vec![0.2],
                x0x_min: vec![3.0],
                r0x0_min: vec![0.3],
                ..ExtGrid::default()
            }),
            trafos: filled(Trafo {
                index: vec![0],
                hv_bus: vec![0],
                lv_bus: vec![1],
                sn_mva: vec![25.0],
                vn_hv_kv: vec![110.0],
                vn_lv_kv: vec![20.0],
                vk_percent: vec![12.0],
                vkr_percent: vec![0.5],
                pfe_kw: vec![0.0],
                i0_percent: vec![0.0],
                shift_degree: vec![150.0],
                vector_group: vec![Some("Dyn".into())],
                vk0_percent: vec![10.0],
                vkr0_percent: vec![0.4],
                rn_ohm: vec![5.0],
                ..Trafo::default()
            }),
            lines: filled(Line {
                index: vec![7],
                from_bus: vec![1],
                to_bus: vec![2],
                length_km: vec![10.0],
                r_ohm_per_km: vec![0.1],
                x_ohm_per_km: vec![0.4],
                c_nf_per_km: vec![300.0],
                endtemp_degree: vec![80.0],
                r0_ohm_per_km: vec![0.4],
                x0_ohm_per_km: vec![1.6],
                c0_nf_per_km: vec![150.0],
                ..Line::default()
            }),
            ..Network::default()
        }
    }

    fn compiled(net: &Network) -> SequenceNetworks {
        compile_sequence(net, &ShortCircuitOptions::default()).unwrap()
    }

    /// `K_T` of the transformer of [`feeder`] for the highest currents.
    fn k_t() -> f64 {
        0.95 * 1.1 / (1.0 + 0.6 * (0.12_f64 * 0.12 - 0.005 * 0.005).sqrt())
    }

    #[test]
    fn vector_groups_are_read_by_side() {
        use Connection::{Delta, Isolated, StarEarthed, ZigzagEarthed};
        assert_eq!(windings("Dyn"), Some((Delta, StarEarthed)));
        assert_eq!(windings("YNd5"), Some((StarEarthed, Delta)));
        assert_eq!(windings("Yyn"), Some((Isolated, StarEarthed)));
        assert_eq!(windings("YNy"), Some((StarEarthed, Isolated)));
        assert_eq!(windings("ynyn"), Some((StarEarthed, StarEarthed)));
        assert_eq!(windings("ZNd11"), Some((ZigzagEarthed, Delta)));
        assert_eq!(windings("Dzn"), Some((Delta, ZigzagEarthed)));
        assert_eq!(windings("Zd"), Some((Isolated, Delta)));
        assert_eq!(windings("Dd0"), Some((Delta, Delta)));
        assert_eq!(windings("Dn"), None);
        assert_eq!(windings(""), None);
        assert_eq!(windings("YNdd"), None);
    }

    #[test]
    fn positive_and_negative_sequence_are_the_three_phase_network() {
        let net = feeder();
        let options = ShortCircuitOptions::default();
        let three_phase = compile_short_circuit(&net, &options).unwrap();
        let seq = compile_sequence(&net, &options).unwrap();
        assert_eq!(seq.positive.problem, three_phase.problem);
        assert_eq!(seq.y2, three_phase.problem.ybus);
    }

    #[test]
    fn the_zero_sequence_of_a_feeder_by_hand() {
        let seq = compiled(&feeder());
        assert_eq!(seq.zero.row, [Some(0), Some(1), Some(2)]);
        assert_eq!(seq.zero_path, [ZeroPath::Earthed; 3]);

        // Feeder: Z1 = c Sb / S"k = 1.1 * 100 / 5000 at R/X = 0.1; X0 = 2 X1, R0 = 0.2 X0.
        let x1 = 0.022 / 1.01_f64.sqrt();
        let y_feeder = Complex64::new(0.2 * 2.0 * x1, 2.0 * x1).inv();
        // Transformer, from its low-voltage side: K_T Z0 on 100 MVA plus
        // three times 5 ohm on 20 kV (4 ohm base).
        let z0 = Complex64::new(0.004, (0.1_f64 * 0.1 - 0.004 * 0.004).sqrt()) * 4.0 * k_t();
        let y_trafo = (z0 + Complex64::new(3.0 * 5.0 / 4.0, 0.0)).inv();
        // Line: (0.4 + 1.6j) ohm/km over 10 km on 4 ohm; 150 nF/km.
        let ys = Complex64::new(1.0, 4.0).inv();
        let half = Complex64::new(0.0, 2.0 * PI * 50.0 * 150e-9 * 10.0 * 4.0 / 2.0);

        assert_eq!(seq.earth.len(), 2);
        let at = |kind: Kind| seq.earth.iter().find(|s| s.element.kind == kind).unwrap();
        assert!(at(Kind::Trafo).row == 1 && close(at(Kind::Trafo).y, y_trafo));
        assert!(at(Kind::ExtGrid).row == 0 && close(at(Kind::ExtGrid).y, y_feeder));
        // the delta keeps the two sides apart
        assert_eq!(seq.zero_branches.len(), 1);
        let dense = |r: usize, c: usize| entry(&seq.zero.y, r, c).unwrap_or(Complex64::ZERO);
        assert!(close(dense(0, 0), y_feeder));
        assert_eq!(
            (dense(0, 1), dense(1, 0)),
            (Complex64::ZERO, Complex64::ZERO)
        );
        assert!(close(dense(1, 1), y_trafo + ys + half));
        assert!(close(dense(1, 2), -ys) && close(dense(2, 1), -ys));
        assert!(close(dense(2, 2), ys + half));
    }

    #[test]
    fn the_lowest_currents_take_the_other_columns_and_the_hot_conductor() {
        let net = feeder();
        let mut options = ShortCircuitOptions::default();
        options.fault.maximum = false;
        let seq = compile_sequence(&net, &options).unwrap();
        // c = 1.0, S"k = 3000 MVA, R/X = 0.15; X0 = 3 X1, R0 = 0.3 X0
        let x1 = 100.0 / 3000.0 / (1.0_f64 + 0.15 * 0.15).sqrt();
        let y_feeder = Complex64::new(0.3 * 3.0 * x1, 3.0 * x1).inv();
        assert!(close(
            seq.earth.iter().find(|s| s.row == 0).unwrap().y,
            y_feeder
        ));
        // R0 at 80 degrees: times 1 + 0.004 * 60; no K_T by default
        let ys = Complex64::new(1.0 * 1.24, 4.0).inv();
        assert!(close(entry(&seq.zero.y, 1, 2).unwrap(), -ys));
        let z0 = Complex64::new(0.004, (0.1_f64 * 0.1 - 0.004 * 0.004).sqrt()) * 4.0;
        let y_trafo = (z0 + Complex64::new(3.75, 0.0)).inv();
        assert!(close(
            seq.earth.iter().find(|s| s.row == 1).unwrap().y,
            y_trafo
        ));
    }

    #[test]
    fn a_part_without_an_earthed_neutral_is_capacitive_or_open() {
        // YNd: the 110 kV side is earthed, the 20 kV side is not.
        let mut net = feeder();
        net.trafos.vector_group = vec![Some("YNd".into())];
        let seq = compiled(&net);
        assert_eq!(
            seq.zero_path,
            [
                ZeroPath::Earthed,
                ZeroPath::Capacitive,
                ZeroPath::Capacitive
            ]
        );
        assert_eq!(seq.zero.row, [Some(0), Some(1), Some(2)]);
        // the transformer is at the 110 kV bus now, 5 ohm on 121 ohm
        let z0 = Complex64::new(0.004, (0.1_f64 * 0.1 - 0.004 * 0.004).sqrt()) * 4.0 * k_t();
        let y_trafo = (z0 + Complex64::new(15.0 / 121.0, 0.0)).inv();
        assert!(close(
            seq.earth
                .iter()
                .find(|s| s.element.kind == Kind::Trafo)
                .unwrap()
                .y,
            y_trafo
        ));
        // what an earth fault at 20 kV sees is the capacitance of the cable:
        // 150 nF/km over 10 km, Ic = sqrt(3) w C0 Un = 16.3 A
        let half = Complex64::new(0.0, 2.0 * PI * 50.0 * 150e-9 * 10.0 * 4.0 / 2.0);
        let ys = Complex64::new(1.0, 4.0).inv();
        assert!(close(entry(&seq.zero.y, 1, 1).unwrap(), ys + half));

        // without a capacitance the 20 kV side has no rows at all
        net.lines.c0_nf_per_km = vec![0.0];
        let seq = compiled(&net);
        assert_eq!(
            seq.zero_path,
            [ZeroPath::Earthed, ZeroPath::Open, ZeroPath::Open]
        );
        assert_eq!(seq.zero.row, [Some(0), None, None]);
        assert_eq!((seq.zero.y.nrows(), seq.zero.y.ncols()), (1, 1));

        // an isolated feeder too: nothing is left
        net.ext_grids.x0x_max = vec![f64::INFINITY];
        net.trafos.vector_group = vec![Some("Yd".into())];
        let seq = compiled(&net);
        assert_eq!(seq.zero_path, [ZeroPath::Open; 3]);
        assert_eq!(seq.zero.y.nrows(), 0);
    }

    #[test]
    fn an_earthing_transformer_earths_its_part_while_its_disconnector_is_closed() {
        let mut net = feeder();
        net.trafos.vector_group = vec![Some("YNd".into())];
        net.earthings = filled(Earthing {
            index: vec![3],
            element_type: vec![Some("bus".into())],
            element: vec![2],
            r0_ohm: vec![0.5],
            x0_ohm: vec![6.0],
            rn_ohm: vec![50.5],
            ..Earthing::default()
        });
        let seq = compiled(&net);
        assert_eq!(seq.zero_path, [ZeroPath::Earthed; 3]);
        let shunt = seq
            .earth
            .iter()
            .find(|s| s.element.kind == Kind::Earthing)
            .unwrap();
        // (0.5 + 3 * 50.5 + 6j) ohm on 4 ohm
        assert!(shunt.row == 2 && close(shunt.y, (Complex64::new(152.0, 6.0) / 4.0).inv()));

        net.earthings.closed = vec![false];
        let seq = compiled(&net);
        assert_eq!(seq.zero_path[1..], [ZeroPath::Capacitive; 2]);
        assert!(seq.earth.iter().all(|s| s.element.kind != Kind::Earthing));
    }

    #[test]
    fn a_generator_is_earthed_by_its_row_with_its_correction_factor() {
        let mut net = feeder();
        net.trafos.vector_group = vec![Some("YNd".into())];
        net.gens = filled(Gen {
            index: vec![4],
            bus: vec![2],
            p_mw: vec![5.0],
            vm_pu: vec![1.0],
            vn_kv: vec![21.0],
            sn_mva: vec![10.0],
            xdss_pu: vec![0.2],
            rdss_ohm: vec![0.1],
            cos_phi: vec![0.8],
            ..Gen::default()
        });
        // without a row its neutral is isolated
        assert_eq!(compiled(&net).zero_path[2], ZeroPath::Capacitive);
        net.earthings = filled(Earthing {
            index: vec![0],
            element_type: vec![Some("gen".into())],
            element: vec![4],
            x0_ohm: vec![2.0],
            rn_ohm: vec![15.0],
            ..Earthing::default()
        });
        let seq = compiled(&net);
        assert_eq!(seq.zero_path[2], ZeroPath::Earthed);
        // K_G = Un / UrG * c_max / (1 + x"d sin(phi))
        let k_g = 20.0 / 21.0 * 1.1 / (1.0 + 0.2 * 0.6);
        let z = Complex64::new(45.0, 2.0 * k_g) / 4.0;
        let shunt = seq
            .earth
            .iter()
            .find(|s| s.element.kind == Kind::Earthing)
            .unwrap();
        assert!(shunt.row == 2 && close(shunt.y, z.inv()));

        // for the lowest currents the factor is 1
        let mut options = ShortCircuitOptions::default();
        options.fault.maximum = false;
        let seq = compile_sequence(&net, &options).unwrap();
        let shunt = seq
            .earth
            .iter()
            .find(|s| s.element.kind == Kind::Earthing)
            .unwrap();
        assert!(close(shunt.y, (Complex64::new(45.0, 2.0) / 4.0).inv()));
    }

    #[test]
    fn two_earthed_stars_are_a_t_with_the_magnetising_branch() {
        // rated at 115.5 kV on a 110 kV bus: a ratio of 1.05
        let parameters = ZeroTrafoParameters {
            sn_mva: 25.0,
            vn_hv_kv: 115.5,
            vn_lv_kv: 20.0,
            vk0_percent: 10.0,
            vkr0_percent: 0.4,
            vm0_percent: 50.0,
            mag0_rx: 0.1,
            si0_hv_partial: 0.3,
            rn_ohm: 2.0,
            xn_ohm: 1.0,
        };
        let setting = ZeroTrafoSetting {
            vn_hv_bus_kv: 110.0,
            vn_lv_bus_kv: 20.0,
            parallel: 1.0,
            sn_mva: 100.0,
            hv: Connection::StarEarthed,
            lv: Connection::StarEarthed,
            inverted: false,
        };
        let y = models::zero_trafo(&parameters, &setting).map(Cx::value);
        // The three impedances on the base of the low-voltage bus.
        let zk = Complex64::new(0.004, (0.1_f64 * 0.1 - 0.004 * 0.004).sqrt()) * 4.0;
        let xm = 0.5 * 4.0 / 1.01_f64.sqrt();
        let zm = Complex64::new(0.1 * xm, xm);
        let r2 = 1.05 * 1.05;
        let z1 = zk * 0.3 + Complex64::new(2.0, 1.0) * 3.0 / 121.0 / r2;
        let z2 = zk * 0.7;
        let parallel = |a: Complex64, b: Complex64| a * b / (a + b);
        // low-voltage side short-circuited, seen from the high-voltage bus
        assert!(close(y[0], ((z1 + parallel(zm, z2)) * r2).inv()));
        // high-voltage side short-circuited, seen from the low-voltage bus
        assert!(close(y[3], (z2 + parallel(zm, z1)).inv()));
        // reciprocal, and the transfer admittance of the T behind the ratio
        assert!(close(y[1], y[2]));
        assert!(close(y[1], -zm / (z1 * z2 + z1 * zm + z2 * zm) / 1.05));
        // wound against each other: only the voltage on the other side turns
        let setting = ZeroTrafoSetting {
            inverted: true,
            ..setting
        };
        let turned = models::zero_trafo(&parameters, &setting).map(Cx::value);
        assert_eq!(turned, [y[0], -y[1], -y[2], y[3]]);

        // in the network: one branch between the two sides, both earthed
        let mut net = feeder();
        net.trafos.vector_group = vec![Some("YNyn".into())];
        net.trafos.shift_degree = vec![0.0];
        net.trafos.mag0_percent = vec![500.0];
        net.trafos.mag0_rx = vec![0.1];
        net.trafos.si0_hv_partial = vec![0.3];
        net.trafos.shift_degree = vec![0.0];
        let seq = compiled(&net);
        assert!(
            seq.zero_branches
                .iter()
                .any(|b| b.element.kind == Kind::Trafo)
        );
        assert!(entry(&seq.zero.y, 0, 1).is_some_and(|y| y != Complex64::ZERO));
    }

    #[test]
    fn the_other_vector_groups_by_hand() {
        let parameters = ZeroTrafoParameters {
            sn_mva: 25.0,
            vn_hv_kv: 110.0,
            vn_lv_kv: 20.0,
            vk0_percent: 10.0,
            vkr0_percent: 0.0,
            vm0_percent: 50.0,
            mag0_rx: 0.0,
            si0_hv_partial: 0.3,
            rn_ohm: 4.0,
            xn_ohm: 0.0,
        };
        let model = |hv, lv| {
            let setting = ZeroTrafoSetting {
                vn_hv_bus_kv: 110.0,
                vn_lv_bus_kv: 20.0,
                parallel: 2.0,
                sn_mva: 100.0,
                hv,
                lv,
                inverted: false,
            };
            models::zero_trafo(&parameters, &setting).map(Cx::value)
        };
        use Connection::{Delta, Isolated, StarEarthed, ZigzagEarthed};
        let j = Complex64::new(0.0, 1.0);
        // two in parallel: 10 % on 25 MVA is 0.2 p.u. on 100 MVA; 50 % is 1.0
        let (zk, zm) = (j * 0.2, j * 1.0);
        let (zn_hv, zn_lv) = (12.0 / 121.0, 12.0 / 4.0);
        let none = Complex64::ZERO;
        let y = model(StarEarthed, Isolated);
        assert!(close(y[0], (zk + zm + zn_hv).inv()) && y[1..] == [none; 3]);
        let y = model(Isolated, StarEarthed);
        assert!(close(y[3], (zk + zm + zn_lv).inv()) && y[..3] == [none; 3]);
        let y = model(ZigzagEarthed, Delta);
        assert!(close(y[0], (zk * 0.3 + zn_hv).inv()) && y[1..] == [none; 3]);
        let y = model(ZigzagEarthed, StarEarthed);
        assert!(close(y[0], (zk * 0.3 + zn_hv).inv()) && close(y[3], (zk * 0.7 + zm).inv()));
        assert_eq!((y[1], y[2]), (none, none));
        for (hv, lv) in [
            (Delta, Delta),
            (Delta, Isolated),
            (Isolated, Delta),
            (Isolated, Isolated),
        ] {
            assert_eq!(model(hv, lv), [none; 4]);
        }
    }

    #[test]
    fn vector_groups_turn_the_positive_sequence() {
        let seq = compiled(&feeder());
        let lag = -150.0_f64.to_radians();
        assert_eq!(seq.shift[0], 0.0);
        assert!((seq.shift[1] - lag).abs() < 1e-12 && (seq.shift[2] - lag).abs() < 1e-12);

        // a second transformer in parallel with another clock number
        let mut net = feeder();
        let first = net.trafos.clone();
        let mut double = Trafo::default();
        for spec in Trafo::COLUMNS {
            let column = first.column(spec.name).unwrap();
            let twice = match column {
                perunit_model::Column::Float(v) => {
                    perunit_model::Column::Float([v.clone(), v].concat())
                }
                perunit_model::Column::Int(v) => {
                    perunit_model::Column::Int([v.clone(), v].concat())
                }
                perunit_model::Column::Bool(v) => {
                    perunit_model::Column::Bool([v.clone(), v].concat())
                }
                perunit_model::Column::Text(v) => {
                    perunit_model::Column::Text([v.clone(), v].concat())
                }
            };
            double.set_column(spec.name, twice).unwrap();
        }
        double.index = vec![0, 1];
        net.trafos = double;
        assert_eq!(compiled(&net).shift[1], seq.shift[1]);
        net.trafos.shift_degree[1] = 330.0;
        let error = compile_sequence(&net, &ShortCircuitOptions::default()).unwrap_err();
        let both = [0, 1].map(|index| ElementRef::new(Kind::Trafo, index));
        assert_eq!(
            error,
            CompileError::UnequalPhaseShifts {
                elements: both.to_vec()
            }
        );
    }

    #[test]
    fn a_phase_shift_that_contradicts_the_vector_group_is_refused() {
        let options = ShortCircuitOptions::default();
        let refused = |group: &str, shift: f64| {
            let mut net = feeder();
            net.trafos.vector_group = vec![Some(group.into())];
            net.trafos.shift_degree = vec![shift];
            // also for a line-to-line fault, whose currents behind the
            // transformer depend on the angle as much
            matches!(
                compile_sequence_for(&net, &options, between_lines(&[2])),
                Err(CompileError::BadValue {
                    column: "shift_degree",
                    ..
                })
            )
        };
        // the clock number, where the group has one
        assert!(!refused("Dyn5", 150.0) && !refused("Dyn11", 330.0) && !refused("Dyn11", -30.0));
        assert!(refused("Dyn5", 0.0) && refused("Dyn11", 150.0) && refused("Dyn1", 330.0));
        // without one: a star against a delta is odd, two alike even
        assert!(!refused("Dyn", 30.0) && refused("Dyn", 0.0) && refused("Yd", 60.0));
        assert!(!refused("Dd", 0.0) && !refused("Yy", 180.0) && refused("Yy", 150.0));
        assert!(refused("Dyn", 15.0));
        // also two earthed stars, at any even hour
        assert!(!refused("YNyn", 180.0) && !refused("YNyn", 60.0) && refused("YNyn", 30.0));
        // a zigzag stands like a delta
        for group in ["Dyn", "YNd", "Yd", "ZNyn", "Zy", "Yz", "YNz", "Dy"] {
            assert!(!refused(group, 330.0) && refused(group, 0.0), "{group}");
            assert!(refused(&format!("{group}0"), 0.0), "{group}0");
        }
        for group in ["ZNd", "Zd", "Dz", "Dd", "Yy", "Zz"] {
            assert!(!refused(group, 0.0) && refused(group, 330.0), "{group}");
            assert!(refused(&format!("{group}11"), 330.0), "{group}11");
        }
    }

    #[test]
    fn vector_groups_are_read_winding_by_winding() {
        let letters = |group: &str| {
            read_group(group).map(|windings| {
                windings
                    .iter()
                    .map(|w| (w.letter, w.neutral, w.clock))
                    .collect::<Vec<_>>()
            })
        };
        assert_eq!(
            letters(" YNyn0d11 "),
            Some(vec![
                ('y', true, None),
                ('y', true, Some(0)),
                ('d', false, Some(11))
            ])
        );
        // as pandapower's standard types write it
        assert_eq!(letters("YN0yn0yn0"), Some(vec![('y', true, Some(0)); 3]));
        // an earthed star in the older notation, not an isolated one
        assert_eq!(letters("Y0d11"), None);
        assert_eq!(letters("Y0/d-11"), None);
        assert_eq!(letters("YNa0"), None);
        assert_eq!(letters("dn"), None);
        assert_eq!(windings("YN0d11"), None);
        assert_eq!(windings("YNynd"), None);
        assert_eq!(
            windings("dYN5"),
            Some((Connection::Delta, Connection::StarEarthed))
        );
    }

    #[test]
    fn a_line_to_line_fault_needs_no_zero_sequence_data() {
        let options = ShortCircuitOptions::default();
        let mut net = feeder();
        net.lines.r0_ohm_per_km = vec![f64::NAN];
        net.trafos.vk0_percent = vec![f64::NAN];
        net.trafos.vector_group = vec![None];
        net.ext_grids.x0x_max = vec![f64::NAN];
        assert!(compile_sequence(&net, &options).is_err());
        let seq = compile_sequence_for(&net, &options, between_lines(&[2])).unwrap();
        assert_eq!(seq.zero.y.nrows(), 0);
        assert!(seq.zero.row.iter().all(Option::is_none));
        assert_eq!(seq.shift, compiled(&feeder()).shift);
    }

    #[test]
    fn what_is_missing_or_not_modelled_is_named() {
        let options = ShortCircuitOptions::default();
        let missing = |net: &Network| match compile_sequence(net, &options).unwrap_err() {
            CompileError::MissingValue { element, column } => (element.to_string(), column),
            other => panic!("{other}"),
        };
        let mut net = feeder();
        net.lines.c0_nf_per_km = vec![f64::NAN];
        assert_eq!(missing(&net), ("line[7]".to_owned(), "c0_nf_per_km"));
        let mut net = feeder();
        net.trafos.vector_group = vec![None];
        assert_eq!(missing(&net), ("trafo[0]".to_owned(), "vector_group"));
        let mut net = feeder();
        net.trafos.vk0_percent = vec![f64::NAN];
        assert_eq!(missing(&net), ("trafo[0]".to_owned(), "vk0_percent"));
        let mut net = feeder();
        net.ext_grids.r0x0_max = vec![f64::NAN];
        assert_eq!(missing(&net), ("ext_grid[0]".to_owned(), "r0x0_max"));
        net.ext_grids.x0x_max = vec![f64::NAN];
        let message = compile_sequence(&net, &options).unwrap_err().to_string();
        assert!(message.starts_with("ext_grid[0].x0x_max has no value; an infinite one"));
        // only what a vector group needs: no magnetising branch in Dyn, one in Yyn
        let mut net = feeder();
        net.trafos.vector_group = vec![Some("Yyn".into())];
        net.trafos.shift_degree = vec![0.0];
        assert_eq!(missing(&net), ("trafo[0]".to_owned(), "mag0_percent"));
        // and none of it where no zero-sequence current flows
        net.trafos.vector_group = vec![Some("Dd".into())];
        net.trafos.shift_degree = vec![0.0];
        net.trafos.vk0_percent = vec![f64::NAN];
        assert!(compile_sequence(&net, &options).is_ok());

        let mut net = feeder();
        net.trafos.vector_group = vec![Some("Dzn".into())];
        net.trafos.shift_degree = vec![0.0];
        assert!(matches!(
            compile_sequence(&net, &options),
            Err(CompileError::Unsupported { .. })
        ));
        net.trafos.vector_group = vec![Some("star-delta".into())];
        assert!(matches!(
            compile_sequence(&net, &options),
            Err(CompileError::BadValue {
                column: "vector_group",
                ..
            })
        ));

        let mut net = with_three_windings();
        net.trafo3ws.vector_group = vec![None];
        let named = |net: &Network, faults: UnbalancedFaults<'_>| match compile_sequence_for(
            net, &options, faults,
        ) {
            Ok(_) => None,
            Err(CompileError::Unsupported { element, .. }) => Some(element.to_string()),
            Err(
                CompileError::BadValue { column, .. } | CompileError::MissingValue { column, .. },
            ) => Some(column.to_owned()),
            Err(other) => panic!("{other}"),
        };
        for bus in 0..4 {
            assert_eq!(
                named(&net, to_earth(&[bus])),
                Some("vector_group".to_owned())
            );
        }
        // a line-to-line fault needs the phase shifts, and they have to fit
        assert_eq!(named(&net, between_lines(&[2])), None);
        net.trafo3ws.vector_group = vec![Some("YNdyn".into())];
        assert_eq!(named(&net, between_lines(&[2])), None);
        net.trafo3ws.vector_group = vec![Some("YNdd".into())];
        assert_eq!(
            named(&net, between_lines(&[2])),
            Some("shift_lv_degree".to_owned())
        );
        net.trafo3ws.vector_group = vec![Some("YNynd".into())];
        assert_eq!(
            named(&net, between_lines(&[2])),
            Some("shift_mv_degree".to_owned())
        );
        // of an earthed zigzag there is no model
        net.trafo3ws.vector_group = vec![Some("YNdzn".into())];
        net.trafo3ws.shift_lv_degree = vec![30.0];
        assert_eq!(named(&net, to_earth(&[3])), Some("trafo3w[0]".to_owned()));
    }

    #[test]
    fn where_the_zero_sequence_has_no_impedance_the_columns_are_named() {
        // The transformer in ZNy was said to have no series impedance, and has
        // 12 %.
        let options = ShortCircuitOptions::default();
        let said = |change: &dyn Fn(&mut Network)| {
            let mut net = with_three_windings();
            net.earthings = filled(Earthing {
                index: vec![4],
                element_type: vec![Some("bus".into())],
                element: vec![3],
                x0_ohm: vec![10.0],
                ..Earthing::default()
            });
            change(&mut net);
            let error = compile_sequence(&net, &options).err()?.to_string();
            let what = " has no impedance in the zero sequence: check ";
            let (element, columns) = error.split_once(what).expect(&error);
            Some([element, columns].map(str::to_owned))
        };
        assert_eq!(said(&|_| {}), None);
        let expect = |change: &dyn Fn(&mut Network), element: &str, columns: &str| {
            let expected = [element, columns].map(str::to_owned);
            assert_eq!(said(change), Some(expected));
        };
        expect(
            &|net| {
                net.lines.r0_ohm_per_km[0] = 0.0;
                net.lines.x0_ohm_per_km[0] = 0.0;
            },
            "line[7]",
            "r0_ohm_per_km and x0_ohm_per_km",
        );
        let of_a_transformer = "vk0_percent, si0_hv_partial, rn_ohm and xn_ohm";
        let zigzag = |net: &mut Network| {
            net.trafos.vector_group = vec![Some("ZNy5".into())];
            net.trafos.mag0_percent = vec![100.0];
            net.trafos.mag0_rx = vec![0.0];
            net.trafos.si0_hv_partial = vec![0.0];
            net.trafos.rn_ohm = vec![0.0];
        };
        expect(&zigzag, "trafo[0]", of_a_transformer);
        assert_eq!(
            said(&|net| {
                zigzag(net);
                net.trafos.xn_ohm = vec![1.0];
            }),
            None
        );
        expect(
            &|net| net.ext_grids.x0x_max[0] = 0.0,
            "ext_grid[0]",
            "x0x_max",
        );
        expect(
            &|net| {
                net.impedances = filled(Impedance {
                    index: vec![2],
                    from_bus: vec![1],
                    to_bus: vec![2],
                    rft_pu: vec![0.0],
                    xft_pu: vec![0.1],
                    rtf_pu: vec![0.0],
                    xtf_pu: vec![0.1],
                    rft0_pu: vec![0.0],
                    xft0_pu: vec![0.0],
                    sn_mva: vec![40.0],
                    ..Impedance::default()
                });
            },
            "impedance[2]",
            "rft0_pu, xft0_pu, rtf0_pu and xtf0_pu",
        );
        expect(
            &|net| net.earthings.x0_ohm[0] = 0.0,
            "earthing[4]",
            "r0_ohm, x0_ohm, rn_ohm and xn_ohm",
        );
    }

    /// [`feeder`] with a three-winding transformer in YNdyn beside its
    /// transformer, to 20 kV and to bus 3 at 10 kV.
    fn with_three_windings() -> Network {
        let mut net = feeder();
        net.buses = filled(Bus {
            index: vec![0, 1, 2, 3],
            vn_kv: vec![110.0, 20.0, 20.0, 10.0],
            ..Bus::default()
        });
        net.trafo3ws = filled(Trafo3w {
            index: vec![0],
            hv_bus: vec![0],
            mv_bus: vec![2],
            lv_bus: vec![3],
            sn_hv_mva: vec![40.0],
            sn_mv_mva: vec![40.0],
            sn_lv_mva: vec![10.0],
            vn_hv_kv: vec![110.0],
            vn_mv_kv: vec![20.0],
            vn_lv_kv: vec![10.0],
            vk_hv_percent: vec![10.0],
            vk_mv_percent: vec![11.0],
            vk_lv_percent: vec![12.0],
            vkr_hv_percent: vec![0.3],
            vkr_mv_percent: vec![0.3],
            vkr_lv_percent: vec![0.3],
            pfe_kw: vec![0.0],
            i0_percent: vec![0.0],
            // as the Dyn5 transformer in parallel
            shift_mv_degree: vec![150.0],
            shift_lv_degree: vec![0.0],
            vector_group: vec![Some("YNdyn".into())],
            vk0_hv_percent: vec![9.0],
            vk0_mv_percent: vec![10.0],
            vk0_lv_percent: vec![11.0],
            vkr0_hv_percent: vec![0.2],
            vkr0_mv_percent: vec![0.2],
            vkr0_lv_percent: vec![0.2],
            ..Trafo3w::default()
        });
        net
    }

    #[test]
    fn a_delta_of_three_windings_joins_the_star_point_to_earth() {
        let seq = compiled(&with_three_windings());
        let element = ElementRef::new(Kind::Trafo3w, 0);
        let [Some(hv), Some(mv), Some(lv)] = seq.positive.trafo3w_parts[0].unwrap() else {
            panic!("a winding is missing");
        };
        // the earthed stars are branches to and from the star point, the
        // delta at 20 kV is none
        let star = seq.positive.branches[hv].to;
        assert_eq!(seq.zero_of[mv], None);
        let zero = |k: usize| &seq.zero_branches[seq.zero_of[k].unwrap()];
        assert_eq!(
            (zero(hv).element, zero(hv).from, zero(hv).to),
            (element, 0, star)
        );
        assert_eq!((zero(lv).element, zero(lv).from), (element, star));
        let deltas: Vec<usize> = seq
            .earth
            .iter()
            .filter(|shunt| shunt.element == element)
            .map(|shunt| shunt.row)
            .collect();
        assert_eq!(deltas, [star]);
        assert!(seq.without_core.is_empty());
        // with its bus out of service it is still closed in itself
        let mut net = with_three_windings();
        net.buses.in_service[1] = false;
        let without =
            compile_sequence_for(&net, &ShortCircuitOptions::default(), to_earth(&[3])).unwrap();
        let of = |seq: &SequenceNetworks| {
            let shunt = seq.earth.iter().find(|shunt| shunt.element == element);
            shunt.unwrap().y
        };
        assert!(close(of(&without), of(&seq)));
    }

    #[test]
    fn what_is_at_a_neutral_of_three_windings_is_in_the_zero_sequence() {
        let element = ElementRef::new(Kind::Trafo3w, 0);
        let y_of = |net: &Network, side: usize| {
            let seq = compiled(net);
            let parts = seq.positive.trafo3w_parts[0].unwrap();
            let k = seq.zero_of[parts[side].unwrap()]?;
            assert_eq!(seq.zero_branches[k].element, element);
            Some(seq.zero_branches[k].y)
        };
        let mut net = with_three_windings();
        let direct = y_of(&net, 0).unwrap();
        net.earthings = filled(Earthing {
            index: vec![0],
            element_type: vec![Some("trafo3w".into())],
            element: vec![0],
            side: vec![Some("hv".into())],
            rn_ohm: vec![5.0],
            xn_ohm: vec![40.0],
            ..Earthing::default()
        });
        // three times 5 + j40 ohm at 110 kV, per unit of the network's power
        let base_ohm = 110.0 * 110.0 / net.sn_mva;
        let through = y_of(&net, 0).unwrap();
        let more = through[3].inv() - direct[3].inv();
        assert!(close(more, Complex64::new(15.0, 120.0) / base_ohm));
        // the other winding is as it was
        assert_eq!(y_of(&net, 2), y_of(&with_three_windings(), 2));
        // with the disconnector open the winding is, and only the other is left
        net.earthings.closed[0] = false;
        assert_eq!(y_of(&net, 0), None);
        assert!(y_of(&net, 2).is_some());
        // the delta at 20 kV has no neutral
        net.earthings.side[0] = Some("mv".into());
        let refused = compile_sequence_for(&net, &ShortCircuitOptions::default(), to_earth(&[0]));
        assert!(matches!(
            refused,
            Err(CompileError::BadValue { element, column: "side", .. })
                if element == ElementRef::new(Kind::Earthing, 0)
        ));
    }

    /// Voltages of which none but its own currents know: `None` if there are
    /// none but zero, by elimination with the largest pivots.
    fn without_injections(n: usize, branches: &[Branch]) -> Option<Vec<Complex64>> {
        let mut y = vec![vec![Complex64::ZERO; n]; n];
        for branch in branches {
            let (f, t) = (branch.from, branch.to);
            for (at, value) in [(f, f), (f, t), (t, f), (t, t)].into_iter().zip(branch.y) {
                y[at.0][at.1] += value;
            }
        }
        let mut columns: Vec<usize> = (0..n).collect();
        let mut largest = 0.0;
        for k in 0..n {
            let places = (k..n).flat_map(|row| (k..n).map(move |column| (row, column)));
            let size = |&(row, column): &(usize, usize)| y[row][columns[column]].norm();
            let pivot = places.max_by(|a, b| size(a).total_cmp(&size(b))).unwrap();
            largest = f64::max(largest, size(&pivot));
            if size(&pivot) < 1e-9 * largest {
                // the last voltage is one, and the others go with it
                let mut v = vec![Complex64::ZERO; n];
                v[columns[k]] = Complex64::ONE;
                for row in (0..k).rev() {
                    let others =
                        (row + 1..n).map(|other| y[row][columns[other]] * v[columns[other]]);
                    let sum: Complex64 = others.sum();
                    v[columns[row]] = -sum / y[row][columns[row]];
                }
                return Some(v);
            }
            y.swap(k, pivot.0);
            columns.swap(k, pivot.1);
            for row in k + 1..n {
                let factor = y[row][columns[k]] / y[k][columns[k]];
                for column in k..n {
                    let above = y[k][columns[column]];
                    y[row][columns[column]] -= factor * above;
                }
            }
        }
        None
    }

    #[test]
    fn what_loops_return_is_what_their_admittances_make_of_them() {
        // Impedances behind ideal transformers, whose ratios are those of the
        // rows but for some, of the voltages or of the currents. A voltage goes
        // without a current from outside if the determinant is zero.
        let mut state = 7_u64;
        let mut draw = |n: usize| {
            state = state.wrapping_mul(6_364_136_223_846_793_005);
            state = state.wrapping_add(1_442_695_040_888_963_407);
            (state >> 33) as usize % n
        };
        let mut seen = [0; 4];
        for _ in 0..4000 {
            let n = 2 + draw(6);
            let mut ratio = || Complex64::from_polar(1.0 + 0.1 * draw(5) as f64, draw(4) as f64);
            let of_rows: Vec<[Complex64; 2]> = (0..n).map(|_| [ratio(), ratio()]).collect();
            let count = n - 1 + draw(5);
            let mut branches = Vec::new();
            while branches.len() < count {
                // the first ones join all rows
                let k = branches.len();
                let (from, to) = match k + 1 < n {
                    true => (draw(k + 1), k + 1),
                    false => (draw(n), draw(n)),
                };
                if from == to {
                    continue;
                }
                let [of_voltages, of_currents] = [0, 1].map(|s| {
                    let unlike = [1.0, 1.0, 1.0, 1.0, 1.25, 0.8][draw(6)];
                    of_rows[from][s] / of_rows[to][s] * unlike
                });
                let y = Complex64::new(1.0 + draw(50) as f64, -2.0 - draw(90) as f64);
                branches.push(Branch {
                    element: ElementRef::new(Kind::Impedance, k as i64),
                    from,
                    to,
                    y: [
                        y,
                        -y * of_voltages,
                        -y * of_currents,
                        y * of_voltages * of_currents,
                    ],
                    x: 0.0,
                    ratio: 1.0,
                    shift: 0.0,
                    tap_shift: 0.0,
                    windings: [1.0; 2],
                    to_earth: None,
                });
            }
            let ways = WaysBack::through(n, &branches);
            assert_eq!(ways.path, vec![ZeroPath::Open; n]);
            // all rows are joined
            let any = ways.only_around.contains(&true);
            assert_eq!(ways.with_loops, vec![any; n]);
            let Some(v) = without_injections(n, &branches) else {
                assert_eq!(ways.around_a_loop, vec![true; n], "{branches:?}");
                assert_eq!(ways.only_around, vec![false; count]);
                seen[0] += 1;
                continue;
            };
            assert_eq!(ways.around_a_loop, vec![false; n], "{branches:?}");
            let largest = v.iter().map(|v| v.norm()).fold(0.0, f64::max);
            let flows = |branch: &Branch| {
                let current = branch.currents(&v)[0];
                current.norm() > 1e-9 * largest * branch.y[0].norm()
            };
            let circulates: Vec<bool> = branches.iter().map(flows).collect();
            assert_eq!(ways.only_around, circulates, "{branches:?}");
            // in none, in all or in some of them
            seen[1 + match circulates.iter().filter(|&&flows| flows).count() {
                0 => 0,
                all if all == count => 1,
                _ => 2,
            }] += 1;
        }
        assert!(seen.iter().all(|&seen| seen > 200), "{seen:?}");
    }

    #[test]
    fn a_ratio_is_no_way_to_earth() {
        // three stars, two of them earthed, 121/20/10 kV on a bus of 110 kV,
        // behind a feeder with an isolated neutral: the zero sequence passes
        // and does not come back
        let mut net = with_three_windings();
        net.trafos.in_service = vec![false];
        net.lines.in_service = vec![false];
        net.ext_grids.x0x_max = vec![f64::INFINITY];
        net.trafo3ws.vn_hv_kv = vec![121.0];
        net.trafo3ws.vector_group = vec![Some("YNyyn".into())];
        net.trafo3ws.shift_mv_degree = vec![0.0];
        let seq = compiled(&net);
        assert_eq!(seq.zero_branches.len(), 2);
        assert!(seq.zero_path.iter().all(|&path| path == ZeroPath::Open));
        assert_eq!(seq.zero.y.ncols(), 0);
        // its core would let some through
        assert_eq!(seq.without_core, [ElementRef::new(Kind::Trafo3w, 0)]);
        // one earthed star alone needs no zero-sequence data
        net.trafo3ws.vector_group = vec![Some("YNyy".into())];
        net.trafo3ws.vk0_mv_percent = vec![f64::NAN];
        assert!(compiled(&net).zero_branches.is_empty());
    }

    #[test]
    fn an_impedance_has_values_of_its_own_in_the_zero_sequence() {
        let mut net = feeder();
        net.buses = filled(Bus {
            index: vec![0, 1, 2, 3],
            vn_kv: vec![110.0, 20.0, 20.0, 20.0],
            ..Bus::default()
        });
        net.impedances = filled(Impedance {
            index: vec![4],
            from_bus: vec![2],
            to_bus: vec![3],
            rft_pu: vec![0.0],
            xft_pu: vec![0.05],
            rtf_pu: vec![0.0],
            xtf_pu: vec![0.05],
            sn_mva: vec![20.0],
            ..Impedance::default()
        });
        let missing = compile_sequence(&net, &ShortCircuitOptions::default()).unwrap_err();
        assert!(missing.to_string().starts_with("impedance[4].rft0_pu"));
        net.impedances.rft0_pu = vec![0.01];
        net.impedances.xft0_pu = vec![0.02];
        // from the to-side as from the from-side unless told otherwise
        let seq = compiled(&net);
        let of = |seq: &SequenceNetworks| {
            let element = ElementRef::new(Kind::Impedance, 4);
            let branch = seq.zero_branches.iter().find(|b| b.element == element);
            branch.unwrap().y
        };
        let y = Complex64::new(0.05, 0.1).inv();
        let [ff, ft, tf, tt] = of(&seq);
        assert!(close(ff, y) && close(ft, -y) && close(tf, -y) && close(tt, y));
        net.impedances.rtf0_pu = vec![0.0];
        net.impedances.xtf0_pu = vec![0.04];
        let [ff, _, _, tt] = of(&compiled(&net));
        assert!(close(ff, y) && close(tt, Complex64::new(0.0, 0.2).inv()));
    }

    #[test]
    fn a_fault_asks_only_for_what_its_zero_sequence_reaches() {
        // the feeder's Dyn transformer parts 110 kV from 20 kV
        let options = ShortCircuitOptions::default();
        let compile =
            |net: &Network, bus: i64| compile_sequence_for(net, &options, to_earth(&[bus]));
        let mut net = feeder();
        net.lines.c0_nf_per_km = vec![f64::NAN];
        assert!(compile(&net, 0).is_ok() && compile(&net, 1).is_err() && compile(&net, 2).is_err());
        let mut net = feeder();
        net.trafos.vk0_percent = vec![f64::NAN];
        assert!(compile(&net, 0).is_ok() && compile(&net, 2).is_err());
        let mut net = feeder();
        net.ext_grids.x0x_max = vec![f64::NAN];
        assert!(compile(&net, 0).is_err() && compile(&net, 2).is_ok());
        // without a vector group nothing says that it parts them
        let mut net = feeder();
        net.trafos.vector_group = vec![None];
        assert!(compile(&net, 0).is_err() && compile(&net, 2).is_err());
    }
}
