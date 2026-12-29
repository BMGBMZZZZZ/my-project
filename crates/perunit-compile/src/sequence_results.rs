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
use perunit_numeric::{Complex64, FaultKind};

use crate::elements::Branch;
use crate::sequence::{SequenceNetworks, ZeroPath};
use crate::short_circuit::{Currents, Factors, FaultValues, larger};
use crate::{ResultTable, earthing};

/// The values of an unbalanced fault that the result tables are written
/// from: what the solve layer found, copied by whoever calls both.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SequenceFaultValues {
    /// What the fault joins.
    pub kind: FaultKind,
    /// The positive- and the negative-sequence impedance at the fault, each
    /// with that of the fault itself, per unit.
    pub z: [Complex64; 2],
    /// The same of the zero sequence; `None` where zero-sequence current
    /// has no way back.
    pub z0: Option<Complex64>,
    /// The currents into the fault in the zero, the positive and the
    /// negative sequence that the equivalent voltage source drives, per unit.
    pub i: [Complex64; 3],
    /// What the current sources raise at the row of the fault, each counted
    /// by its magnitude, per unit: it adds to the voltage factor that drives
    /// the fault, and every current grows in proportion.
    pub source_voltage: f64,
    /// `R/X` by method C, that of the three-phase fault.
    pub r_over_x_equivalent_frequency: f64,
}

impl SequenceFaultValues {
    /// What the peak factor is found from: the impedances of the
    /// three-phase fault at the same row, without its currents.
    pub(crate) fn three_phase(&self) -> FaultValues {
        FaultValues {
            impedance: self.z[0],
            from_voltage_source: Complex64::ZERO,
            from_current_sources: Complex64::ZERO,
            from_current_sources_by_magnitude: 0.0,
            r_over_x_equivalent_frequency: self.r_over_x_equivalent_frequency,
        }
    }
}

/// An unbalanced fault at one row, with what is needed for the currents in
/// the branches.
#[derive(Debug, Clone, Copy)]
pub struct SequenceBranchFault<'a> {
    /// The row of the fault.
    pub row: usize,
    /// The currents at the fault.
    pub values: SequenceFaultValues,
    /// For the zero, the positive and the negative sequence the column of
    /// the impedance matrix for the row, one entry per row of the problem.
    pub transfer: [&'a [Complex64]; 3],
    /// The positive-sequence voltages the current sources alone raise at
    /// every row, as phasors, per unit.
    pub source_voltages: &'a [Complex64],
}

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
}

/// Phase quantities from the zero, positive and negative sequence
/// components of the first phase.
pub(crate) fn phases([zero, positive, negative]: [Complex64; 3]) -> [Complex64; 3] {
    let a = Complex64::from_polar(1.0, 2.0 * std::f64::consts::FRAC_PI_3);
    let a2 = a.conj();
    [
        zero + positive + negative,
        zero + a2 * positive + a * negative,
        zero + a * positive + a2 * negative,
    ]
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
        let end = part.map_or(vec![f64::NAN; 12], |k| two_ends(k)[at..at + 12].to_vec());
        values[0] = end[..3].iter().copied().fold(values[0], f64::max);
        values.extend(end);
    }
    values
}

/// The rows of `net.earthing` for `neutrals` of three-winding transformers
/// ([`EARTHING_COLUMNS`]): what flows into such a winding from its three
/// lines goes into earth at its neutral.
pub(crate) fn neutral_currents(
    net: &Network,
    neutrals: &earthing::Neutrals,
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

/// The initial short-circuit current of a fault from the currents of its
/// three lines: that of the faulted line, of two faulted lines the larger.
pub(crate) fn initial(kind: FaultKind, [a, b, c]: [f64; 3]) -> f64 {
    match kind {
        FaultKind::ThreePhase | FaultKind::LineToEarth => a,
        FaultKind::LineToLine | FaultKind::LineToLineToEarth => b.max(c),
    }
}

/// Whether a fault of this kind has nothing to do with the zero sequence.
pub(crate) fn without_zero(kind: FaultKind) -> bool {
    matches!(kind, FaultKind::ThreePhase | FaultKind::LineToLine)
}

fn bus_columns(kind: FaultKind, currents: &Currents) -> Vec<&'static str> {
    let mut columns = vec!["ikss_ka"];
    match kind {
        FaultKind::ThreePhase | FaultKind::LineToLine => columns.push("skss_mw"),
        FaultKind::LineToEarth | FaultKind::LineToLineToEarth => {
            columns.extend(["rk0_ohm", "xk0_ohm"]);
        }
    }
    if currents.peak {
        columns.push("ip_ka");
    }
    if currents.thermal_s.is_some() {
        columns.push("ith_ka");
    }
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

fn line_columns(currents: &Currents) -> Vec<&'static str> {
    let mut columns = end_columns(Sides::Line);
    if currents.peak {
        columns.push("ip_ka");
    }
    if currents.thermal_s.is_some() {
        columns.push("ith_ka");
    }
    columns
}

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

impl SequenceBranchResults {
    /// The tables of a fault at a bus that has no voltage: every row NaN.
    pub fn without_fault(net: &Network, currents: &Currents) -> Self {
        Self {
            lines: ResultTable::with_columns(
                "res_line_sc",
                &net.lines.index,
                &line_columns(currents),
            ),
            trafos: ResultTable::with_columns(
                "res_trafo_sc",
                &net.trafos.index,
                &end_columns(Sides::Trafo),
            ),
            trafo3ws: ResultTable::with_columns(
                "res_trafo3w_sc",
                &net.trafo3ws.index,
                &end_columns(Sides::Trafo3w),
            ),
            earthings: ResultTable::with_columns(
                "res_earthing_sc",
                &net.earthings.index,
                &EARTHING_COLUMNS,
            ),
            voltages: ResultTable::with_columns("res_bus_v_sc", &net.buses.index, &VOLTAGE_COLUMNS),
        }
    }
}

impl SequenceNetworks {
    /// The rows to fault for results at `buses`, each once, ascending.
    pub fn rows_of(&self, buses: &[i64]) -> Vec<usize> {
        self.positive.rows_of(buses)
    }

    /// The factors of the peak and of the thermal equivalent current: those
    /// of the three-phase fault at the row, which IEC 60909-0:2016 allows
    /// for unbalanced faults.
    fn factors(
        &self,
        net: &Network,
        row: usize,
        fault: &SequenceFaultValues,
        currents: &Currents,
    ) -> Factors {
        self.positive
            .factors_at(row, &fault.three_phase(), currents, net.f_hz)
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
    /// perunit's own: `ikss_a_ka`, `ikss_b_ka`, `ikss_c_ka`, the currents
    /// of the three lines into the fault; `ikss_e_ka`, the current into
    /// earth, three times the zero-sequence current; `zero_path`: 0 if
    /// zero-sequence current has no way back from the bus, 1 if it returns
    /// through the capacitances of lines only (an isolated neutral: the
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
    /// A bus whose row `at_row` does not know, or that has none, holds NaN.
    pub fn bus_results(
        &self,
        net: &Network,
        buses: &[i64],
        kind: FaultKind,
        at_row: &dyn Fn(usize) -> Option<SequenceFaultValues>,
        currents: &Currents,
    ) -> ResultTable {
        let columns = bus_columns(kind, currents);
        let mut table = ResultTable::with_columns("res_bus_sc", buses, &columns);
        let sn = net.sn_mva;
        let sqrt3 = 3.0_f64.sqrt();
        for (k, &bus) in buses.iter().enumerate() {
            let Some(row) = self.positive.provenance.row_of_bus(bus) else {
                continue;
            };
            let Some(fault) = at_row(row) else { continue };
            let vn = self.positive.vn_kv[row];
            let base_ka = sn / (sqrt3 * vn);
            let base_z = vn * vn / sn;
            let added = fault.source_voltage / self.positive.problem.voltage_factor[row];
            let first = phases(fault.i).map(|i| i.norm() * base_ka);
            let lines = first.map(|i| i * (1.0 + added));
            let ikss = initial(kind, lines);
            let Factors { peak: factor, m } = self.factors(net, row, &fault, currents);
            let mut values = vec![ikss];
            match kind {
                FaultKind::ThreePhase => values.push(ikss * vn * sqrt3),
                FaultKind::LineToLine => values.push(ikss * vn / sqrt3),
                FaultKind::LineToEarth | FaultKind::LineToLineToEarth => match fault.z0 {
                    Some(z0) => values.extend([z0.re * base_z, z0.im * base_z]),
                    None => values.extend([f64::INFINITY; 2]),
                },
            }
            if currents.peak {
                values.push(2.0_f64.sqrt() * (factor + added) * initial(kind, first));
            }
            if let Some(m) = m {
                values.push(ikss * (m + 1.0).sqrt());
            }
            let z = fault.z[0];
            values.extend([z.re * base_z, z.im * base_z]);
            values.extend(lines);
            values.push(3.0 * fault.i[0].norm() * base_ka * (1.0 + added));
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

    /// What flows in the lines, the transformers and the rows of
    /// `net.earthing` during one unbalanced fault.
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
    /// zero-sequence current has no way back the neutral floats, and the
    /// zero-sequence and line voltages are NaN.
    ///
    /// The currents are those the fault draws, and what current sources feed
    /// in on their way to it and to the other sources, as phasors: loads and
    /// the charging currents before the fault are not in them. A branch that
    /// is not part of the network that was solved holds NaN.
    ///
    /// # Panics
    ///
    /// Panics if a column of `transfer` or `source_voltages` does not have
    /// one entry per row.
    pub fn branch_results(
        &self,
        net: &Network,
        fault: &SequenceBranchFault<'_>,
        currents: &Currents,
    ) -> SequenceBranchResults {
        let n = self.positive.problem.n_bus();
        for column in fault.transfer {
            assert_eq!(column.len(), n, "one entry per row");
        }
        assert_eq!(fault.source_voltages.len(), n, "one entry per row");
        let sn = net.sn_mva;
        let sqrt3 = 3.0_f64.sqrt();
        let small = |v: Complex64| if v.norm() < 1e-10 { Complex64::ZERO } else { v };
        // What changes the voltages, zero, positive, negative: the fault as
        // the equivalent voltage source drives it; and the current sources,
        // with what they add to it. The peak factor applies to the first.
        let c = self.positive.problem.voltage_factor[fault.row];
        let added = fault.source_voltages[fault.row] / c;
        let first: [Vec<Complex64>; 3] = std::array::from_fn(|s| {
            fault.transfer[s]
                .iter()
                .map(|&z| small(-z * fault.values.i[s]))
                .collect()
        });
        // what current sources feed in a part of the network that nothing
        // joins to the fault is no matter of the fault
        let joined = self.positive.joined_to(fault.row);
        let second: [Vec<Complex64>; 3] = std::array::from_fn(|s| {
            let raised = |row: usize| match s {
                1 if joined[row] => fault.source_voltages[row],
                _ => Complex64::ZERO,
            };
            fault.transfer[s]
                .iter()
                .enumerate()
                .map(|(row, &z)| small(raised(row) - z * fault.values.i[s] * added))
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
        // the currents are in the frame of the matrices
        let end = |row: usize, i0: Complex64, i1: Complex64, i2: Complex64| {
            let turn = turn_at(row);
            end_values([i0, i1 * turn, i2 * turn.conj()], ka(row))
        };
        // The sequence currents at both ends of the branch at position `k`
        // for the changes `v` of the voltages: those of the zero sequence
        // from its zero-sequence two-port, or from what it joins to earth.
        let sequences = |k: usize, v: &[Vec<Complex64>; 3]| {
            let branch = &self.positive.branches[k];
            let i1 = through(branch, &branch.y, &v[1]);
            let i2 = through(branch, &branch.negative_sequence(), &v[2]);
            let i0 = match self.zero_of[k].map(|zero| &self.zero_branches[zero]) {
                Some(zero) => through(zero, &zero.y, &v[0]),
                None => {
                    let mut i0 = [Complex64::ZERO; 2];
                    for shunt in &self.earth {
                        if shunt.element == branch.element && branch.from != branch.to {
                            let side = usize::from(shunt.row == branch.to);
                            i0[side] += small(shunt.y * v[0][shunt.row]);
                        }
                    }
                    i0
                }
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
        let Factors { peak: factor, m } = self.factors(net, fault.row, &fault.values, currents);
        // the largest peak current of a line at either end
        let peak = |k: usize| {
            let (a, b) = (sequences(k, &first), sequences(k, &second));
            rows_of_ends(k)
                .map(|(side, row)| {
                    let [i0, i1, i2] = std::array::from_fn(|s| a[side][s] * factor + b[side][s]);
                    2.0_f64.sqrt() * end(row, i0, i1, i2).1
                })
                .fold(0.0, larger)
        };

        let mut lines =
            ResultTable::with_columns("res_line_sc", &net.lines.index, &line_columns(currents));
        for i in 0..net.lines.len() {
            let element = ElementRef::new(Kind::Line, net.lines.index[i]);
            let Some(&k) = positive.get(&element) else {
                continue;
            };
            let mut values = two_ends(k);
            let largest = values[0];
            if currents.peak {
                values.push(peak(k));
            }
            if let Some(m) = m {
                values.push(largest * (m + 1.0).sqrt());
            }
            lines.set(i, &values);
        }

        let mut trafos = ResultTable::with_columns(
            "res_trafo_sc",
            &net.trafos.index,
            &end_columns(Sides::Trafo),
        );
        for i in 0..net.trafos.len() {
            let element = ElementRef::new(Kind::Trafo, net.trafos.index[i]);
            let Some(&k) = positive.get(&element) else {
                continue;
            };
            trafos.set(i, &two_ends(k));
        }

        let mut trafo3ws = ResultTable::with_columns(
            "res_trafo3w_sc",
            &net.trafo3ws.index,
            &end_columns(Sides::Trafo3w),
        );
        for (i, parts) in self.positive.trafo3w_parts.iter().enumerate() {
            let Some(parts) = parts else { continue };
            trafo3ws.set(i, &three_ends(parts, &two_ends));
        }

        let mut earthings =
            ResultTable::with_columns("res_earthing_sc", &net.earthings.index, &EARTHING_COLUMNS);
        let (paths, neutrals) = earthing::read(net).unwrap_or_default();
        neutral_currents(
            net,
            &neutrals,
            &self.positive.trafo3w_parts,
            &two_ends,
            &mut earthings,
        );
        let zn: HashMap<ElementRef, f64> = paths
            .iter()
            .map(|path| (path.element, path.zn_ohm.norm()))
            .collect();
        let row_of: HashMap<i64, usize> = net
            .earthings
            .index
            .iter()
            .enumerate()
            .map(|(i, &label)| (label, i))
            .collect();
        if without_zero(fault.values.kind) {
            // there is no zero-sequence network: nothing flows to earth, and
            // no neutral is displaced
            for path in &paths {
                let live = self.positive.provenance.row_of_bus(path.bus).is_some();
                if let (true, Some(&i)) = (live, row_of.get(&path.element.index)) {
                    earthings.set(i, &[0.0; 3]);
                }
            }
        }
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
        let mut voltages =
            ResultTable::with_columns("res_bus_v_sc", &net.buses.index, &VOLTAGE_COLUMNS);
        let before = self.positive.voltages_without_load(fault.row);
        for (k, &bus) in net.buses.index.iter().enumerate() {
            let Some(row) = self.positive.provenance.row_of_bus(bus) else {
                continue;
            };
            let turn = turn_at(row);
            let v1 = small((c * before[row] + v[1][row]) * turn);
            let v2 = small(v[2][row] * turn.conj());
            let polar = |z: Complex64| [z.norm(), degrees(z)];
            let mut values = [f64::NAN; 12];
            // a fault without earth displaces no neutral, wherever it floats
            if without_zero(fault.values.kind) || self.zero_path[row] != ZeroPath::Open {
                let v0 = v[0][row];
                let lines = phases([v0, v1, v2]).map(small);
                for (p, line) in lines.into_iter().enumerate() {
                    values[2 * p..2 * p + 2].copy_from_slice(&polar(line));
                }
                values[6..8].copy_from_slice(&polar(v0));
            }
            values[8..10].copy_from_slice(&polar(v1));
            values[10..12].copy_from_slice(&polar(v2));
            voltages.set(k, &values);
        }

        SequenceBranchResults {
            lines,
            trafos,
            trafo3ws,
            earthings,
            voltages,
        }
    }
}
