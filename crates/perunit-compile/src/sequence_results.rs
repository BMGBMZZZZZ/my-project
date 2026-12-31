//! The result tables of unbalanced faults: phase quantities from the three
//! sequence networks.
//!
//! The currents at the fault take pandapower's names where pandapower has
//! the quantity (`ikss_ka`, `rk0_ohm`, ...). What flows in the branches does
//! not: for an unbalanced fault pandapower writes one current per end,
//! which is not that of any line once a transformer with a delta winding
//! lies between. Here every end has the currents of its three lines, three
//! times the zero-sequence current and the positive- and negative-sequence
//! currents, with the vector groups applied.
//!
//! Phases: a line-to-earth fault is in the first phase (`a`), a fault of
//! two lines in the second and the third (`b`, `c`) at the faulted bus.
//! Behind transformers the phases are those of the network there, turned by
//! the vector groups.

use std::collections::HashMap;

use perunit_model::{ElementRef, Kind, Network, Table};
use perunit_numeric::{Complex64, FaultKind, UnbalancedFault, UnbalancedStudy, phases};

use crate::breaking::Opening;
use crate::earthing::{Earthings, Neutrals, Place};
use crate::elements::Branch;
use crate::lookup::positions;
use crate::sequence::{EarthShunt, SequenceNetworks, ZeroPath};
use crate::shares::{Course, Seen, Shares};
use crate::short_circuit::{Currents, Factors, SourceResults, larger, thermal_of_a_line};
use crate::{ResultTable, earthing};

/// The tables of what flows during one unbalanced fault.
#[derive(Debug, Clone, PartialEq)]
pub struct SequenceBranchResults {
    /// `res_line_sc`.
    pub lines: ResultTable,
    /// `res_trafo_sc`.
    pub trafos: ResultTable,
    /// `res_trafo3w_sc`.
    pub trafo3ws: ResultTable,
    /// `res_earthing_sc`: the current in every row of `net.earthing`.
    pub earthings: ResultTable,
    /// `res_bus_v_sc`: the voltages at every bus during the fault.
    pub voltages: ResultTable,
    /// The currents of the sources.
    pub sources: SourceResults,
}

/// The twelve values of one end of a branch, or of an element at one bus,
/// from its zero-, positive- and negative-sequence currents: magnitudes in
/// kA, then angles in degrees, of the three lines, of three times the
/// zero-sequence current and of the two other sequences; and the largest of
/// the lines.
pub(crate) fn end_values(currents: [Complex64; 3], base_ka: f64) -> ([f64; 12], f64) {
    let small = |i: Complex64| if i.norm() < 1e-10 { Complex64::ZERO } else { i };
    let [i0, i1, i2] = currents.map(small);
    let [a, b, c] = phases([i0, i1, i2]).map(small);
    let mut values = [0.0; 12];
    for (k, current) in [a, b, c, i0 * 3.0, i1, i2].into_iter().enumerate() {
        values[k] = current.norm() * base_ka;
        values[6 + k] = current.arg().to_degrees();
    }
    let largest = values[..3].iter().copied().fold(0.0, larger);
    (values, largest)
}

/// The columns of a three-winding transformer ([`end_columns`]) from those
/// of its branches, which `two_ends` gives by position: the high-voltage
/// winding is a branch to the star point, the others are branches from it.
/// A side at a bus out of service holds NaN.
pub(crate) fn three_ends(
    parts: &[Option<usize>; 3],
    two_ends: &dyn Fn(usize) -> Vec<f64>,
) -> Vec<f64> {
    let mut values = vec![0.0];
    for (side, part) in parts.iter().enumerate() {
        let at = if side == 0 { 1 } else { 13 };
        let Some(k) = *part else {
            values.extend([f64::NAN; 12]);
            continue;
        };
        let end = &two_ends(k)[at..at + 12];
        values[0] = end[..3].iter().copied().fold(values[0], larger);
        values.extend(end);
    }
    values
}

/// What the earthed stars of two-winding transformers join to earth, by the
/// row label of the transformer: at its high- and at its low-voltage side.
/// Which side it is decides, not the row: both can be at one.
pub(crate) fn earthed_stars(earth: &[EarthShunt]) -> HashMap<i64, [Option<EarthShunt>; 2]> {
    let mut stars = HashMap::new();
    for &shunt in earth
        .iter()
        .filter(|shunt| shunt.element.kind == Kind::Trafo)
    {
        stars.entry(shunt.element.index).or_insert([None; 2])[shunt.side] = Some(shunt);
    }
    stars
}

/// The columns of a two-winding transformer with one bus out of service
/// ([`end_columns`]): what its earthed star at the other one takes from the
/// zero sequence, whose voltages are `v0`. The other side holds NaN.
pub(crate) fn one_end(
    stars: &[Option<EarthShunt>; 2],
    v0: &[Complex64],
    base_ka: &dyn Fn(usize) -> f64,
) -> Vec<f64> {
    let none = Complex64::ZERO;
    let mut values = vec![0.0];
    for star in stars {
        let (end, largest) = star.map_or(([f64::NAN; 12], 0.0), |shunt| {
            let i0 = shunt.y * v0[shunt.row];
            end_values([i0, none, none], base_ka(shunt.row))
        });
        values[0] = larger(values[0], largest);
        values.extend(end);
    }
    values
}

/// Enters 0 for every row of `net.earthing` in effect ([`EARTHING_COLUMNS`])
/// at something that takes part, as `live` knows it: no current, unless one
/// is found for it.
pub(crate) fn without_current(
    net: &Network,
    earthings: &Earthings,
    live: &dyn Fn(Place) -> bool,
    table: &mut ResultTable,
) {
    let row_of = positions(&net.earthings.index);
    let paths = earthings.paths.iter().map(|path| match path.generator {
        Some(generator) => (path.element, Place::Generator(generator.index)),
        None => (path.element, Place::Bus(path.bus)),
    });
    let neutrals = (earthings.neutrals.iter())
        .filter(|(_, neutral)| neutral.zn_ohm.is_some())
        .map(|(&(label, side), neutral)| (neutral.element, Place::Trafo3w(label, side)));
    let unusable = (earthings.unusable.iter()).map(|row| (row.element, row.place));
    for (element, place) in paths.chain(neutrals).chain(unusable) {
        if live(place) {
            table.set(row_of[&element.index], &[0.0; 3]);
        }
    }
}

/// The rows of `net.earthing` for `neutrals` of three-winding transformers
/// ([`EARTHING_COLUMNS`]): what flows into such a winding from its three
/// lines goes into earth at its neutral.
pub(crate) fn neutral_currents(
    net: &Network,
    neutrals: &Neutrals,
    parts_of: &[Option<[Option<usize>; 3]>],
    two_ends: &dyn Fn(usize) -> Vec<f64>,
    table: &mut ResultTable,
) {
    for (&(label, side), neutral) in neutrals {
        let Some(zn) = neutral.zn_ohm else { continue };
        let position = |index: &[i64], label| index.iter().position(|&other| other == label);
        let row = position(&net.earthings.index, neutral.element.index);
        let i = position(&net.trafo3ws.index, label);
        let (Some(row), Some(i)) = (row, i) else {
            continue;
        };
        let Some(part) = parts_of[i].and_then(|parts| parts[side]) else {
            continue;
        };
        let at = if side == 0 { 1 } else { 13 };
        let end = &two_ends(part)[at..at + 12];
        table.set(row, &[end[3], end[9], end[3] * zn.norm()]);
    }
}

/// Whether a fault of this kind has nothing to do with the zero sequence.
pub(crate) fn without_zero(kind: FaultKind) -> bool {
    matches!(kind, FaultKind::ThreePhase | FaultKind::LineToLine)
}

/// The voltages of the zero and the negative sequence at the place of a
/// fault. Those that the network determines are `known`; where it gives the
/// current of a sequence no way back it determines none, and the fault does:
/// it joins lines to each other and to earth, which have one voltage then, but
/// for what the current raises across the impedance of the fault.
///
/// `v1` is the voltage of the positive sequence there, and `raised` what its
/// current into the fault raises across the impedance in each faulted line.
/// With both sequences open a line-to-earth fault leaves the voltages of the
/// two other lines open: it fixes the sum only.
pub(crate) fn at_the_fault(
    kind: FaultKind,
    known: [Option<Complex64>; 2],
    v1: Complex64,
    raised: Complex64,
) -> [Option<Complex64>; 2] {
    let joined = Some(v1 - raised);
    match (kind, known) {
        // no current at all, and the line is at the voltage of the earth
        (FaultKind::LineToEarth, [None, Some(v2)]) => [Some(-v1 - v2), Some(v2)],
        (FaultKind::LineToEarth, [Some(v0), None]) => [Some(v0), Some(-v1 - v0)],
        (FaultKind::LineToLine, [v0, v2]) => [v0, v2.or(joined)],
        (FaultKind::LineToLineToEarth, [v0, v2]) => [v0.or(joined), v2.or(joined)],
        (FaultKind::ThreePhase | FaultKind::LineToEarth, _) => known,
    }
}

fn bus_columns(kind: FaultKind, currents: &Currents) -> Vec<&'static str> {
    let mut columns = vec!["ikss_ka"];
    match kind {
        FaultKind::ThreePhase | FaultKind::LineToLine => columns.push("skss_mw"),
        FaultKind::LineToEarth | FaultKind::LineToLineToEarth => {
            columns.extend(["rk0_ohm", "xk0_ohm"]);
        }
    }
    columns.extend(currents.columns());
    columns.extend([
        "rk_ohm",
        "xk_ohm",
        "ikss_a_ka",
        "ikss_b_ka",
        "ikss_c_ka",
        "ikss_e_ka",
    ]);
    if !without_zero(kind) {
        columns.push("zero_path");
    }
    columns
}

/// The twelve columns of one end of a branch: magnitudes, then angles, of
/// the three lines, of `3 I0` and of the positive and the negative sequence.
macro_rules! end {
    ($side:literal) => {
        [
            concat!("ikss_a_", $side, "_ka"),
            concat!("ikss_b_", $side, "_ka"),
            concat!("ikss_c_", $side, "_ka"),
            concat!("ikss_e_", $side, "_ka"),
            concat!("ikss_1_", $side, "_ka"),
            concat!("ikss_2_", $side, "_ka"),
            concat!("ikss_a_", $side, "_degree"),
            concat!("ikss_b_", $side, "_degree"),
            concat!("ikss_c_", $side, "_degree"),
            concat!("ikss_e_", $side, "_degree"),
            concat!("ikss_1_", $side, "_degree"),
            concat!("ikss_2_", $side, "_degree"),
        ]
    };
}

/// The ends of a branch, as its columns name them.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Sides {
    /// `from`, `to`
    Line,
    /// `hv`, `lv`
    Trafo,
    /// `hv`, `mv`, `lv`
    Trafo3w,
}

/// The columns of a branch: the largest current of a line at any end, and
/// twelve for every end ([`end_values`]).
pub(crate) fn end_columns(sides: Sides) -> Vec<&'static str> {
    let mut columns = vec!["ikss_ka"];
    match sides {
        Sides::Line => columns.extend([end!("from"), end!("to")].concat()),
        Sides::Trafo => columns.extend([end!("hv"), end!("lv")].concat()),
        Sides::Trafo3w => columns.extend([end!("hv"), end!("mv"), end!("lv")].concat()),
    }
    columns
}

/// The columns of what an element at one bus feeds in: the largest current of
/// a line, and the twelve values of [`end_values`].
pub(crate) const SOURCE_COLUMNS: [&str; 13] = [
    "ikss_ka",
    "ikss_a_ka",
    "ikss_b_ka",
    "ikss_c_ka",
    "ikss_e_ka",
    "ikss_1_ka",
    "ikss_2_ka",
    "ikss_a_degree",
    "ikss_b_degree",
    "ikss_c_degree",
    "ikss_e_degree",
    "ikss_1_degree",
    "ikss_2_degree",
];

pub(crate) const EARTHING_COLUMNS: [&str; 3] = ["ikss_e_ka", "ikss_e_degree", "vm_n_kv"];

pub(crate) const VOLTAGE_COLUMNS: [&str; 12] = [
    "vm_a_pu",
    "va_a_degree",
    "vm_b_pu",
    "va_b_degree",
    "vm_c_pu",
    "va_c_degree",
    "vm_0_pu",
    "va_0_degree",
    "vm_1_pu",
    "va_1_degree",
    "vm_2_pu",
    "va_2_degree",
];

impl SequenceNetworks {
    /// The rows to fault for results at `buses`, each once, ascending.
    pub fn rows_of(&self, buses: &[i64]) -> Vec<usize> {
        self.positive.rows_of(buses)
    }

    /// The factors of the peak and of the thermal equivalent current: those
    /// of the three-phase fault at the row, which IEC 60909-0:2016 allows
    /// for unbalanced faults.
    fn factors(&self, net: &Network, fault: &UnbalancedFault) -> Factors {
        let currents = &self.positive.options.currents;
        self.positive
            .factors_at(Seen::from(fault), currents, net.f_hz)
    }

    /// What the equivalent voltage source drives into a fault. A current that
    /// nothing returns is none, also where the matrix has the row of the fault
    /// for what circulates without it: see [`zero_loops`](Self::zero_loops).
    fn drawn(&self, fault: &UnbalancedFault) -> [Complex64; 3] {
        let none = Complex64::ZERO;
        match (self.zero_path[fault.row], fault.kind) {
            (ZeroPath::Open, FaultKind::LineToEarth) => [none; 3],
            (ZeroPath::Open, FaultKind::LineToLineToEarth) => [none, fault.i[1], fault.i[2]],
            _ => fault.i,
        }
    }

    /// `res_bus_sc` of unbalanced faults of one kind at `buses`.
    ///
    /// With pandapower's names: `ikss_ka`, the current of the faulted line
    /// (of two faulted lines the larger); `rk_ohm`, `xk_ohm`, the
    /// positive-sequence impedance at the fault; `rk0_ohm`, `xk0_ohm`, the
    /// zero-sequence one (infinite where zero-sequence current has no way
    /// back), or for a line-to-line fault `skss_mw`; `ip_ka` and `ith_ka`
    /// if asked for, with the factors of the three-phase fault.
    ///
    /// perunit's own: `ib_ka` and `idc_ka` if asked for, the symmetrical
    /// breaking current, which is the initial one (the standard neglects the
    /// decay of the flux of the machines in an unbalanced fault), and the d.c.
    /// component, which decays as that of the three-phase fault; `ikss_a_ka`, `ikss_b_ka`, `ikss_c_ka`, the currents
    /// of the three lines into the fault; `ikss_e_ka`, the current into
    /// earth, three times the zero-sequence current; `zero_path`: 0 if
    /// zero-sequence current has no way back from the bus, 1 if it returns
    /// through capacitances only (an isolated neutral: the
    /// current of a line-to-earth fault is then the capacitive earth-fault
    /// current), 2 if through an earthed neutral; not written for a
    /// line-to-line fault, which the zero sequence has no part in.
    ///
    /// Current sources feed the positive sequence and are open in the two
    /// others. The voltage they raise at the bus, their shares added by
    /// magnitude as for a three-phase fault, adds to the one that drives the
    /// fault, and every current grows in proportion; their part has no peak
    /// factor. A line-to-line fault is then `sqrt(3)/2` of the three-phase
    /// one, with converters as without.
    ///
    /// A bus that has no row, or whose row is not among the faults of
    /// `study`, holds NaN.
    pub fn bus_results(
        &self,
        net: &Network,
        buses: &[i64],
        kind: FaultKind,
        study: &UnbalancedStudy,
    ) -> ResultTable {
        let currents = &self.positive.options.currents;
        let at_row: HashMap<_, _> = study
            .faults
            .iter()
            .map(|fault| (fault.row, fault))
            .collect();
        let columns = bus_columns(kind, currents);
        let opening = Opening::of(&self.positive, net.f_hz);
        let mut table = ResultTable::with_columns("res_bus_sc", buses, &columns);
        let sn = net.sn_mva;
        let sqrt3 = 3.0_f64.sqrt();
        for (k, &bus) in buses.iter().enumerate() {
            let Some(row) = self.positive.provenance.row_of_bus(bus) else {
                continue;
            };
            let Some(fault) = at_row.get(&row) else {
                continue;
            };
            let vn = self.positive.vn_kv[row];
            let base_ka = sn / (sqrt3 * vn);
            let base_z = vn * vn / sn;
            let added = study.sources.magnitudes[row] / self.positive.problem.voltage_factor[row];
            let into_fault = self.drawn(fault);
            let first = phases(into_fault).map(|i| i.norm() * base_ka);
            let lines = first.map(|i| i * (1.0 + added));
            let ikss = kind.largest(lines);
            let Factors { peak: factor, m } = self.factors(net, fault);
            let mut values = vec![ikss];
            match kind {
                FaultKind::ThreePhase => values.push(ikss * vn * sqrt3),
                FaultKind::LineToLine => values.push(ikss * vn / sqrt3),
                FaultKind::LineToEarth | FaultKind::LineToLineToEarth => match fault.z0 {
                    Some(z0) if self.zero_path[row] != ZeroPath::Open => {
                        values.extend([z0.re * base_z, z0.im * base_z]);
                    }
                    _ => values.extend([f64::INFINITY; 2]),
                },
            }
            if currents.peak {
                values.push(2.0_f64.sqrt() * (factor + added) * kind.largest(first));
            }
            if let Some(m) = m {
                values.push(ikss * (m + 1.0).sqrt());
            }
            let z = fault.z[0];
            if let Some(opening) = &opening {
                let left = opening.left(Seen::from(*fault));
                values.extend([ikss, 2.0_f64.sqrt() * left.dc * kind.largest(first)]);
            }
            values.extend([z.re * base_z, z.im * base_z]);
            values.extend(lines);
            values.push(3.0 * into_fault[0].norm() * base_ka * (1.0 + added));
            if !without_zero(kind) {
                values.push(match self.zero_path[row] {
                    ZeroPath::Open => 0.0,
                    ZeroPath::Capacitive => 1.0,
                    ZeroPath::Earthed => 2.0,
                });
            }
            table.set(k, &values);
        }
        table
    }

    /// What flows in the lines, the transformers, the rows of `net.earthing`
    /// and out of the sources during the fault of `study`, the first if there
    /// are several; with none, for a fault at a bus that has no voltage,
    /// every row holds NaN.
    ///
    /// `res_line_sc`, `res_trafo_sc` and `res_trafo3w_sc` hold for each end
    /// (`from`, `to`; `hv`, `lv`; `hv`, `mv`, `lv`) the currents of the
    /// three lines `ikss_a_..`, `ikss_b_..`,
    /// `ikss_c_..`, three times the zero-sequence current `ikss_e_..` (what
    /// a residual connection of current transformers measures; at an
    /// earthed star winding the current in the neutral), and the positive-
    /// and negative-sequence currents `ikss_1_..`, `ikss_2_..`, all in kA;
    /// `ikss_ka` is the largest current of a line at either end, and for
    /// lines `ip_ka`, `ith_ka` are its peak and thermal equivalent.
    ///
    /// Every current has its angle beside it, `.._degree`. A current is
    /// counted into the branch at its end. The angles are against the
    /// equivalent voltage source at the fault: the voltage to earth of
    /// phase `a` there before the fault, as the network at the faulted bus
    /// has its phases; elsewhere the vector groups turn them.
    ///
    /// `res_earthing_sc` holds the current through each row of
    /// `net.earthing` into earth, `ikss_e_ka` and `ikss_e_degree`, and the
    /// voltage it raises across the impedance between neutral and earth,
    /// `vm_n_kv`.
    ///
    /// `res_bus_v_sc` holds for every bus the voltages to earth of the
    /// three lines `vm_a_pu`, .. and their angles `va_a_degree`, .., the
    /// zero-sequence voltage `vm_0_pu` (the displacement of the neutral;
    /// an open delta of voltage transformers measures three times it) and
    /// the positive- and negative-sequence voltages, per unit of the
    /// nominal voltage to earth. Before the fault the voltages are those of
    /// the network without load, with the voltage factor of the method at
    /// the faulted bus, and the ratios of the transformers on the way to
    /// the others: voltages of the method, not of an operating point.
    /// Where these ratios do not allow a state without current the
    /// positive-sequence and line voltages are NaN; the zero- and
    /// negative-sequence ones, which are the fault's alone, are not. Where
    /// zero-sequence current has no way back the neutral floats, and is
    /// where the fault holds it, which joins a line to earth.
    ///
    /// `res_ext_grid_sc`, `res_gen_sc`, `res_motor_sc` and `res_sgen_sc` hold
    /// what every source feeds into the network, counted into it: the largest
    /// current of a line `ikss_ka`, magnitudes and angles as at the end of a
    /// branch, `ip_ka` and `ith_ka`. The current in the neutral of a
    /// generator that a row of `net.earthing` earths is that of the generator.
    /// Converters feed the positive sequence only.
    ///
    /// The currents are those the fault draws, and what current sources feed
    /// in on their way to it and to the other sources, as phasors: loads and
    /// the charging currents before the fault are not in them. A branch or a
    /// source that is not part of the network that was solved holds NaN.
    ///
    /// # Panics
    ///
    /// Panics if the network was not compiled for it, with
    /// [`flows`](crate::short_circuit::ShortCircuitOptions::flows).
    pub fn branch_results(&self, net: &Network, study: &UnbalancedStudy) -> SequenceBranchResults {
        let currents = &self.positive.options.currents;
        let mut line_columns = end_columns(Sides::Line);
        line_columns.extend(currents.columns_of_a_line());
        let mut source_columns = SOURCE_COLUMNS.to_vec();
        source_columns.extend(currents.columns());
        let mut lines = ResultTable::with_columns("res_line_sc", &net.lines.index, &line_columns);
        let mut trafos = ResultTable::with_columns(
            "res_trafo_sc",
            &net.trafos.index,
            &end_columns(Sides::Trafo),
        );
        let mut trafo3ws = ResultTable::with_columns(
            "res_trafo3w_sc",
            &net.trafo3ws.index,
            &end_columns(Sides::Trafo3w),
        );
        let mut earthings =
            ResultTable::with_columns("res_earthing_sc", &net.earthings.index, &EARTHING_COLUMNS);
        let mut voltages =
            ResultTable::with_columns("res_bus_v_sc", &net.buses.index, &VOLTAGE_COLUMNS);
        let mut sources = SourceResults::with_columns(net, &source_columns);
        let Some(fault) = study.faults.first() else {
            return SequenceBranchResults {
                lines,
                trafos,
                trafo3ws,
                earthings,
                voltages,
                sources,
            };
        };
        let n = self.positive.problem.n_bus();
        for column in &fault.transfer {
            assert_eq!(column.len(), n, "every row is to be observed");
        }
        let sn = net.sn_mva;
        let sqrt3 = 3.0_f64.sqrt();
        let small = |v: Complex64| if v.norm() < 1e-10 { Complex64::ZERO } else { v };
        // What changes the voltages, zero, positive, negative: the fault as
        // the equivalent voltage source drives it; and the current sources,
        // with what they add to it. The peak factor applies to the first.
        // What rounding leaves of a zero is cut where it is written, not in
        // the voltages that the currents come from: that of a very strong
        // feeder moves by less.
        let c = self.positive.problem.voltage_factor[fault.row];
        let added = study.sources.voltages[fault.row] / c;
        let first: [Vec<Complex64>; 3] =
            std::array::from_fn(|s| fault.transfer[s].iter().map(|&z| -z * fault.i[s]).collect());
        // what current sources feed in a part of the network that nothing
        // joins to the fault is no matter of the fault
        let joined = self.positive.joined_to(fault.row);
        let second: [Vec<Complex64>; 3] = std::array::from_fn(|s| {
            let raised = |row: usize| match s {
                1 if joined[row] => study.sources.voltages[row],
                _ => Complex64::ZERO,
            };
            fault.transfer[s]
                .iter()
                .enumerate()
                .map(|(row, &z)| raised(row) - z * fault.i[s] * added)
                .collect()
        });
        let v: [Vec<Complex64>; 3] = std::array::from_fn(|s| {
            first[s]
                .iter()
                .zip(&second[s])
                .map(|(a, b)| a + b)
                .collect()
        });
        let ka = |row: usize| sn / (sqrt3 * self.positive.vn_kv[row]);
        let through = |branch: &Branch, y: &[Complex64; 4], v: &[Complex64]| {
            let (f, t) = (branch.from, branch.to);
            [
                small(y[0] * v[f] + y[1] * v[t]),
                small(y[2] * v[f] + y[3] * v[t]),
            ]
        };
        let positive: HashMap<ElementRef, usize> = self
            .positive
            .branches
            .iter()
            .enumerate()
            .map(|(k, branch)| (branch.element, k))
            .collect();
        let degrees = |z: Complex64| z.arg().to_degrees();
        // against the fault, and in a part that nothing joins to it against
        // its bus with the highest nominal voltage
        let turn_at = |row: usize| {
            let from = if joined[row] {
                self.shift[fault.row]
            } else {
                0.0
            };
            Complex64::from_polar(1.0, self.shift[row] - from)
        };
        // the currents are in the frame of the matrices; none flows where
        // nothing joins the fault to, and the angle there may not be known
        let end = |row: usize, i0: Complex64, i1: Complex64, i2: Complex64| {
            let turn = match joined[row] {
                true => turn_at(row),
                false => Complex64::ONE,
            };
            end_values([i0, i1 * turn, i2 * turn.conj()], ka(row))
        };
        let stars = earthed_stars(&self.earth);
        // The sequence currents at both ends of the branch at position `k`
        // for the changes `v` of the voltages: those of the zero sequence
        // from its zero-sequence two-port, or from what it joins to earth.
        let sequences = |k: usize, v: &[Vec<Complex64>; 3]| {
            let branch = &self.positive.branches[k];
            let i1 = through(branch, &branch.y, &v[1]);
            let i2 = through(branch, &branch.negative_sequence().y, &v[2]);
            let i0 = match self.zero_of[k].map(|zero| &self.zero_branches[zero]) {
                Some(zero) => through(zero, &zero.y, &v[0]),
                None if branch.element.kind == Kind::Trafo => {
                    let stars = stars.get(&branch.element.index).copied();
                    stars.unwrap_or_default().map(|star| {
                        star.map_or(Complex64::ZERO, |shunt| small(shunt.y * v[0][shunt.row]))
                    })
                }
                None => [Complex64::ZERO; 2],
            };
            [0, 1].map(|side| [i0[side], i1[side], i2[side]])
        };
        let rows_of_ends = |k: usize| {
            let branch = &self.positive.branches[k];
            [branch.from, branch.to].into_iter().enumerate()
        };
        let two_ends = |k: usize| {
            let i = sequences(k, &v);
            let mut values = vec![0.0];
            for (side, row) in rows_of_ends(k) {
                let [i0, i1, i2] = i[side];
                let (six, largest) = end(row, i0, i1, i2);
                values[0] = larger(values[0], largest);
                values.extend(six);
            }
            values
        };
        let factors = self.factors(net, fault);
        // the largest peak current of a line at either end
        let peak = |k: usize| {
            let (a, b) = (sequences(k, &first), sequences(k, &second));
            let with = |side: usize, row: usize, x: f64| {
                let [i0, i1, i2] = std::array::from_fn(|s| a[side][s] * x + b[side][s]);
                end(row, i0, i1, i2).1
            };
            rows_of_ends(k)
                .map(|(side, row)| factors.peak_of(|x| with(side, row, x)))
                .fold(0.0, larger)
        };
        // and the largest thermal equivalent one, in any phase
        let thermal = |k: usize, m: f64| {
            let (whole, driven) = (sequences(k, &v), sequences(k, &first));
            let in_phases = |(side, row): (usize, usize)| {
                let [whole, driven] = [&whole, &driven].map(|there| {
                    let [i0, i1, i2] = there[side];
                    end(row, i0, i1, i2).0
                });
                [0, 1, 2].map(|phase| thermal_of_a_line(m, whole[phase], driven[phase]))
            };
            rows_of_ends(k).flat_map(in_phases).fold(0.0, larger)
        };

        for i in 0..net.lines.len() {
            let element = ElementRef::new(Kind::Line, net.lines.index[i]);
            let Some(&k) = positive.get(&element) else {
                continue;
            };
            let mut values = two_ends(k);
            if currents.peak {
                values.push(peak(k));
            }
            if let Some(m) = factors.m {
                values.push(thermal(k, m));
            }
            lines.set(i, &values);
        }

        for i in 0..net.trafos.len() {
            let element = ElementRef::new(Kind::Trafo, net.trafos.index[i]);
            if let Some(&k) = positive.get(&element) {
                trafos.set(i, &two_ends(k));
            } else if let Some(stars) = stars.get(&element.index) {
                trafos.set(i, &one_end(stars, &v[0], &ka));
            }
        }

        for (i, parts) in self.positive.trafo3w_parts.iter().enumerate() {
            let Some(parts) = parts else { continue };
            trafo3ws.set(i, &three_ends(parts, &two_ends));
        }

        // the sequence networks could be made of it
        let table = earthing::read(net).unwrap_or_default();
        let position_of_gen = positions(&net.gens.index);
        let position_of_trafo3w = positions(&net.trafo3ws.index);
        let live = |place| match place {
            Place::Bus(bus) => self.positive.provenance.row_of_bus(bus).is_some(),
            Place::Generator(label) => self.positive.generators[position_of_gen[&label]].is_some(),
            Place::Trafo3w(label, side) => {
                let parts = self.positive.trafo3w_parts[position_of_trafo3w[&label]];
                parts.is_some_and(|parts| parts[side].is_some())
            }
        };
        without_current(net, &table, &live, &mut earthings);
        neutral_currents(
            net,
            &table.neutrals,
            &self.positive.trafo3w_parts,
            &two_ends,
            &mut earthings,
        );
        let paths = table.paths;
        let zn: HashMap<ElementRef, f64> = paths
            .iter()
            .map(|path| (path.element, path.zn_ohm.norm()))
            .collect();
        let row_of = positions(&net.earthings.index);
        for shunt in &self.earth {
            if shunt.element.kind != Kind::Earthing {
                continue;
            }
            let Some(&i) = row_of.get(&shunt.element.index) else {
                continue;
            };
            let into_earth = small(shunt.y * v[0][shunt.row]) * 3.0;
            let current = into_earth.norm() * ka(shunt.row);
            let zn = zn.get(&shunt.element).copied().unwrap_or(f64::NAN);
            earthings.set(i, &[current, degrees(into_earth), current * zn]);
        }

        // The voltages: the source voltage of the fault's row before the
        // fault in the positive sequence, and what the fault changes.
        let before = self.positive.voltages_without_load(fault.row);
        // the displacement of a neutral that floats, per unit of what is 1 at
        // the row that stands for its part; with a current that circulates it
        // is that of the matrix
        let floats = !without_zero(fault.kind)
            && self.zero_path[fault.row] == ZeroPath::Open
            && !self.zero_loops[fault.row];
        let displaced = if floats {
            let at = fault.row;
            let i1 = fault.i[1] * (added + 1.0);
            let raised = self.positive.problem.fault_impedance[at] * i1;
            let known = [None, Some(v[2][at])];
            let [v0, _] = at_the_fault(fault.kind, known, c + v[1][at], raised);
            v0.unwrap_or_default() / self.zero_ratio[at]
        } else {
            Complex64::ZERO
        };
        for (k, &bus) in net.buses.index.iter().enumerate() {
            let Some(row) = self.positive.provenance.row_of_bus(bus) else {
                continue;
            };
            let turn = turn_at(row);
            let v1 = small((c * before[row] + v[1][row]) * turn);
            let v2 = match joined[row] {
                true => small(v[2][row] * turn.conj()),
                false => Complex64::ZERO,
            };
            // a fault without earth displaces no neutral, wherever it floats,
            // and one with earth only those it is joined to
            let v0 = match floats && self.zero_part[row] == self.zero_part[fault.row] {
                true => small(displaced * self.zero_ratio[row]),
                false => small(v[0][row]),
            };
            let [a, b, c] = phases([v0, v1, v2]).map(small);
            let values = [a, b, c, v0, v1, v2].map(|z| [z.norm(), degrees(z)]);
            voltages.set(k, values.as_flattened());
        }

        // What a source feeds in: the positive and the negative sequence
        // through its impedance, the zero sequence through its neutral.
        let of_neutral: HashMap<ElementRef, ElementRef> = paths
            .iter()
            .filter_map(|path| Some((path.generator?, path.element)))
            .collect();
        let earth: HashMap<ElementRef, Complex64> = self
            .earth
            .iter()
            .map(|shunt| (shunt.element, shunt.y))
            .collect();
        let shares = Shares::of(&self.positive, Seen::from(fault), net.f_hz);
        let through_impedance = self.positive.feeds.iter().map(|feed| {
            let neutral = of_neutral.get(&feed.element).unwrap_or(&feed.element);
            let y0 = earth.get(neutral).copied().unwrap_or_default();
            let y = [y0, feed.z.inv(), feed.z.inv()];
            let current = |v: &[Vec<Complex64>; 3]| -> [Complex64; 3] {
                std::array::from_fn(|s| small(-y[s] * v[s][feed.row]))
            };
            let parts = [current(&first), current(&second)];
            let place = (feed.element.kind, feed.position);
            (place, feed.row, parts, shares.course(feed, false))
        });
        let none = [Complex64::ZERO; 3];
        let given = &self.positive.problem.current_sources;
        let given = self.positive.converters.iter().zip(given);
        let given = given.zip(&study.sources.currents);
        let given = given.map(|((&place, source), &current)| {
            let mut feeds_in = none;
            if joined[source.row] {
                feeds_in[1] = current;
            }
            let course = Course::of_a_converter(currents);
            (place, source.row, [none, feeds_in], course)
        });
        for ((kind, position), row, [a, b], course) in through_impedance.chain(given) {
            let lines = |times: f64| {
                let [i0, i1, i2] = std::array::from_fn(|s| a[s] * times + b[s]);
                end(row, i0, i1, i2)
            };
            let (twelve, largest) = lines(1.0);
            let mut values = vec![largest];
            values.extend(twelve);
            let [i0, i1, i2] = a;
            let (decaying, _) = end(row, i0, i1, i2);
            let phases = [0, 1, 2].map(|phase| [twelve[phase], decaying[phase]]);
            values.extend(course.values(currents, |times| lines(times).1, &phases));
            sources.set(kind, position, &values);
        }

        SequenceBranchResults {
            lines,
            trafos,
            trafo3ws,
            earthings,
            voltages,
            sources,
        }
    }
}
